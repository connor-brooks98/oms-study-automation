"""EmbeddingGemma and Gemma on this computer, through llama.cpp's ``llama-server``.

Card text is AnKing's and topics are TrueLearn's, so both servers must be on
loopback; Settings refuses any other address. A server that is already running
is used as is. Otherwise, when Settings names a model file, one is started for
the work and stopped afterwards, so Gemma's memory is free the rest of the time.

The prompts, truncation and server flags are those of the December 2026 trial.
The 0.60 score cutoff (``report_match.GREEN_SCORE``) only means something with
them: changing any of it, or the model files, needs the trial run again.
"""

import subprocess
import time
from collections.abc import Iterator, Sequence
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, cast
from urllib.parse import urlsplit

import httpx
import numpy as np
from numpy.typing import NDArray

if TYPE_CHECKING:
    from oms_hub.config import Settings

Verdict = Literal["directly_teaches", "related", "off_topic"]
VERDICTS: tuple[Verdict, ...] = ("directly_teaches", "related", "off_topic")

EMBED_BATCH = 64
JUDGE_PARALLEL = 4
JUDGE_EXTRA_CHARS = 500
START_TIMEOUT_SECONDS = 120.0
EMBED_FLAGS = ("--embedding", "-np", "16", "-c", "32768", "-b", "2048", "-ub", "2048")
JUDGE_FLAGS = ("-np", str(JUDGE_PARALLEL), "-c", "16384", "-cram", "0", "--reasoning", "off")

JUDGE_PROMPT = (
    "You check whether an Anki flashcard matches a missed board-exam question. You get the "
    "question's topic (sometimes 'subject / tested point') and one card. Choose one verdict.\n"
    "directly_teaches: the card's main fact is the tested point itself, so learning it would "
    "help answer a question on exactly that topic. If the topic is only a broad disease name, a "
    "card about that disease's own cause, presentation, diagnosis, complications or treatment "
    "counts.\n"
    "related: same disease area or organ, but the main fact is a different point.\n"
    "off_topic: a different condition or subject.\n"
    "Be strict. If unsure between two, choose the lower one.\n"
    "Reply with only one of these: directly_teaches, related, off_topic."
)
_GRAMMAR = 'root ::= "directly_teaches" | "related" | "off_topic"'


class LocalModelError(RuntimeError):
    """A local model is not running, could not start, or gave an unusable answer."""


class LocalModels:
    def __init__(
        self,
        *,
        embedding_url: str,
        judge_url: str,
        server_path: Path | None = None,
        embedding_model: Path | None = None,
        judge_model: Path | None = None,
        client: httpx.Client | None = None,
    ) -> None:
        self._embedding_url = embedding_url.rstrip("/")
        self._judge_url = judge_url.rstrip("/")
        self._server_path = server_path
        self._embedding_model = embedding_model
        self._judge_model = judge_model
        # trust_env off: a proxy setting must never carry this text off the computer.
        self._client = client or httpx.Client(timeout=120.0, trust_env=False)

    @contextmanager
    def embedding_server(self) -> Iterator[None]:
        with self._running(
            "EmbeddingGemma", self._embedding_url, self._embedding_model, EMBED_FLAGS
        ):
            yield

    @contextmanager
    def judge_server(self) -> Iterator[None]:
        with self._running("Gemma", self._judge_url, self._judge_model, JUDGE_FLAGS):
            yield

    def embedding_name(self) -> str:
        """Which model the server has loaded, so a change of model re-embeds every card."""
        data = self._request("GET", f"{self._embedding_url}/v1/models").get("data")
        if not isinstance(data, list) or not data or not data[0].get("id"):
            raise LocalModelError("EmbeddingGemma's server did not name its model.")
        return Path(str(data[0]["id"])).name

    def embed_documents(self, texts: Sequence[str]) -> NDArray[np.float32]:
        return self._embed([f"title: none | text: {text}" for text in texts])

    def embed_queries(self, texts: Sequence[str]) -> NDArray[np.float32]:
        return self._embed([f"task: search result | query: {text}" for text in texts])

    def judge(self, pairs: Sequence[tuple[str, str, str]]) -> list[Verdict | None]:
        """One verdict per ``(topic, card text, card extra)``; ``None`` if it was unusable."""
        with ThreadPoolExecutor(JUDGE_PARALLEL) as pool:
            return list(pool.map(self._verdict, pairs))

    def _verdict(self, pair: tuple[str, str, str]) -> Verdict | None:
        topic, text, extra = pair
        body = self._request(
            "POST",
            f"{self._judge_url}/v1/chat/completions",
            {
                "messages": [
                    {"role": "system", "content": JUDGE_PROMPT},
                    {
                        "role": "user",
                        "content": f"Topic: {topic}\n\nCard: {text}\n"
                        f"Extra notes: {extra[:JUDGE_EXTRA_CHARS] or 'none'}",
                    },
                ],
                "temperature": 0,
                "max_tokens": 40,
                "chat_template_kwargs": {"enable_thinking": False},
                "grammar": _GRAMMAR,
            },
        )
        try:
            answer = body["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError) as error:
            raise LocalModelError("Gemma's server gave an unexpected reply.") from error
        return cast(Verdict, answer) if answer in VERDICTS else None

    def _embed(self, texts: list[str]) -> NDArray[np.float32]:
        vectors: list[list[float]] = []
        for start in range(0, len(texts), EMBED_BATCH):
            batch = texts[start : start + EMBED_BATCH]
            body = self._request(
                "POST", f"{self._embedding_url}/v1/embeddings", {"input": batch}
            )
            try:
                rows = sorted(body["data"], key=lambda item: item["index"])
                vectors.extend(row["embedding"] for row in rows)
            except (KeyError, TypeError) as error:
                raise LocalModelError(
                    "EmbeddingGemma's server gave an unexpected reply."
                ) from error
        if len(vectors) != len(texts):
            raise LocalModelError("EmbeddingGemma did not answer for every text.")
        matrix = np.asarray(vectors, dtype=np.float32)
        if texts and (matrix.ndim != 2 or not np.isfinite(matrix).all()):
            raise LocalModelError("EmbeddingGemma's answer was not usable.")
        # The server already normalises; doing it here keeps the score a cosine regardless.
        norms = np.linalg.norm(matrix, axis=1, keepdims=True) if texts else matrix
        if texts and not norms.all():
            raise LocalModelError("EmbeddingGemma's answer was not usable.")
        return cast(NDArray[np.float32], matrix / norms) if texts else matrix

    def _request(self, method: str, url: str, body: object = None) -> dict[str, Any]:
        try:
            response = self._client.request(method, url, json=body)
            response.raise_for_status()
            data = response.json()
        except (httpx.HTTPError, ValueError) as error:
            raise LocalModelError(f"The model server at {url} did not answer.") from error
        if not isinstance(data, dict):
            raise LocalModelError(f"The model server at {url} gave an unexpected reply.")
        return data

    def _healthy(self, url: str) -> bool:
        try:
            return self._client.get(f"{url}/health", timeout=5.0).status_code == 200
        except httpx.HTTPError:
            return False

    @contextmanager
    def _running(
        self, name: str, url: str, model: Path | None, flags: Sequence[str]
    ) -> Iterator[None]:
        if self._healthy(url):
            yield
            return
        if self._server_path is None or model is None:
            raise LocalModelError(f"{name} is not running, and Settings names no model to start.")
        for path in (self._server_path, model):
            if not path.is_file():
                raise LocalModelError(f"{name} could not start: {path.name} was not found.")
        address = urlsplit(url)
        process = subprocess.Popen(
            [
                str(self._server_path),
                "--offline",
                "-m",
                str(model),
                "--host",
                str(address.hostname),
                "--port",
                str(address.port),
                *flags,
            ],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        try:
            deadline = time.monotonic() + START_TIMEOUT_SECONDS
            while not self._healthy(url):
                if process.poll() is not None:
                    raise LocalModelError(f"{name} stopped while it was starting.")
                if time.monotonic() > deadline:
                    raise LocalModelError(f"{name} took too long to start.")
                time.sleep(0.5)
            yield
        finally:
            process.terminate()
            try:
                process.wait(timeout=15)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()


def local_models(settings: "Settings") -> LocalModels:
    return LocalModels(
        embedding_url=settings.embedding_url,
        judge_url=settings.judge_url,
        server_path=settings.llama_server_path,
        embedding_model=settings.embedding_model_path,
        judge_model=settings.judge_model_path,
    )
