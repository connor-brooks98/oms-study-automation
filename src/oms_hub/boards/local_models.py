"""EmbeddingGemma and Gemma on this computer, through llama.cpp's ``llama-server``.

Card text is AnKing's and topics are TrueLearn's, so both servers must be on
loopback; Settings refuses any other address. A server that is already running
is used as is. Otherwise, when Settings names a model file, one is started for
the work and stopped afterwards, so Gemma's memory is free the rest of the time.

The prompts, truncation and server flags are those of the December 2026 trials.
The score cutoff (``report_match.GREEN_SCORE``) only means something with them:
changing any of it, or the model files, needs the trial run again.
"""

import random
import re
import subprocess
import time
from collections.abc import Iterator, Sequence
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast
from urllib.parse import urlsplit

import httpx
import numpy as np
from numpy.typing import NDArray

if TYPE_CHECKING:
    from oms_hub.config import Settings

EMBED_BATCH = 64
JUDGE_PARALLEL = 4
PICK_LIMIT = 10
PICK_EXTRA_CHARS = 200
QUICK_PASSES = 5
THINKING_TOKENS = 4000
START_TIMEOUT_SECONDS = 120.0
EMBED_FLAGS = ("--embedding", "-np", "16", "-c", "32768", "-b", "2048", "-ub", "2048")
JUDGE_FLAGS = ("-np", str(JUDGE_PARALLEL), "-c", "32768", "-cram", "0", "--reasoning", "off")

PICK_PROMPT = (
    "You match Anki flashcards to one missed board-exam question. The topic is written "
    "'subject / tested point'. Compare the cards with each other. Pick the cards whose main "
    "fact is the tested point itself: best first, two at most. A card about the same disease "
    "that teaches a different fact is not a pick. If no card teaches the tested point, answer "
    "none. Reply with only the letters, or none."
)
_LETTERS = "ABCDEFGHIJ"
_GRAMMAR = 'root ::= "none" | l | l "," l\nl ::= [A-J]'


class LocalModelError(RuntimeError):
    """A local model is not running, could not start, or gave an unusable answer."""


@dataclass(frozen=True)
class Picks:
    """What Gemma chose from one question's cards, by position in the list it was given."""

    # Its choice after thinking, best first; None means the answer was unusable.
    thought: tuple[int, ...] | None
    # For each card, how many quick passes chose it.
    votes: tuple[int, ...]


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
        self._client = client or httpx.Client(timeout=600.0, trust_env=False)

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

    def pick_cards(self, questions: Sequence[tuple[str, Sequence[tuple[str, str]]]]) -> list[Picks]:
        """Gemma's choice for each ``(topic, [(card text, card extra), ...])``.

        Seeing the cards together lets it tell the tested point from its
        neighbours. It answers ``QUICK_PASSES`` times at once, with the cards in a
        different order each time, and then once after thinking it through.
        """
        jobs: list[tuple[int, int | None]] = [
            (question, run) for run in range(QUICK_PASSES) for question in range(len(questions))
        ]
        jobs += [(question, None) for question in range(len(questions))]
        with ThreadPoolExecutor(JUDGE_PARALLEL) as pool:
            answers = list(pool.map(lambda job: self._pick(questions[job[0]], job[1]), jobs))
        votes = [[0] * len(cards) for _, cards in questions]
        thought: list[tuple[int, ...] | None] = [None] * len(questions)
        for (question, run), answer in zip(jobs, answers, strict=True):
            if run is None:
                thought[question] = answer
            else:
                for card in answer or ():
                    votes[question][card] += 1
        return [Picks(best, tuple(row)) for best, row in zip(thought, votes, strict=True)]

    def _pick(
        self, question: tuple[str, Sequence[tuple[str, str]]], run: int | None
    ) -> tuple[int, ...] | None:
        """One answer, best first: quick pass ``run``, or the thinking pass for ``None``."""
        topic, cards = question
        order = list(range(min(len(cards), PICK_LIMIT)))
        if run:
            # Seeded, so the same report always gets the same answer.
            random.Random(f"auto-{topic}-{run}").shuffle(order)
        listed = "\n\n".join(
            f"{letter}. Card: {cards[card][0]}\n"
            f"Extra notes: {cards[card][1][:PICK_EXTRA_CHARS] or 'none'}"
            for letter, card in zip(_LETTERS, order, strict=False)
        )
        thinking = run is None
        request: dict[str, object] = {
            "messages": [
                {"role": "system", "content": PICK_PROMPT},
                {"role": "user", "content": f"Topic: {topic}\n\n{listed}"},
            ],
            "temperature": 0,
            "max_tokens": THINKING_TOKENS if thinking else 10,
            "chat_template_kwargs": {"enable_thinking": thinking},
        }
        if not thinking:
            request["grammar"] = _GRAMMAR
        body = self._request("POST", f"{self._judge_url}/v1/chat/completions", request)
        try:
            answer = str(body["choices"][0]["message"].get("content") or "")
        except (AttributeError, KeyError, IndexError, TypeError) as error:
            raise LocalModelError("Gemma's server gave an unexpected reply.") from error
        letters = re.sub(r"[^A-Za-z]", "", answer)
        if letters.lower() == "none":
            return ()
        # Anything but a few letters is unusable, such as thinking that ran out of room.
        if not re.fullmatch(r"[A-J]{1,3}", letters):
            return None
        # Gemma can name a letter past the end of a short list.
        places = [_LETTERS.index(letter) for letter in dict.fromkeys(letters)]
        return tuple(order[place] for place in places if place < len(order))[:2]

    def _embed(self, texts: list[str]) -> NDArray[np.float32]:
        vectors: list[list[float]] = []
        for start in range(0, len(texts), EMBED_BATCH):
            batch = texts[start : start + EMBED_BATCH]
            body = self._request("POST", f"{self._embedding_url}/v1/embeddings", {"input": batch})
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
