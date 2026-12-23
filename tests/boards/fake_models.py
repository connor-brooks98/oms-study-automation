"""llama-server double: each text's vector is set by its first matching keyword."""

import json
import math
from collections.abc import Callable

import httpx

from oms_hub.boards.local_models import LocalModels


class FakeModels:
    def __init__(self) -> None:
        self.angles: dict[str, float] = {}  # keyword -> angle in degrees from the queries
        self.verdict: Callable[[str], str] = lambda prompt: "directly_teaches"
        self.model = "embeddinggemma-300M-Q8_0.gguf"
        self.embedded: list[str] = []
        self.judged: list[str] = []
        self.down: set[int] = set()

    def client(self) -> LocalModels:
        return LocalModels(
            embedding_url="http://127.0.0.1:18931",
            judge_url="http://127.0.0.1:18932",
            client=httpx.Client(transport=httpx.MockTransport(self.handle)),
        )

    def score_of(self, keyword: str, score: float) -> None:
        self.angles[keyword] = math.degrees(math.acos(score))

    def handle(self, request: httpx.Request) -> httpx.Response:
        if request.url.port in self.down:
            raise httpx.ConnectError("refused", request=request)
        path = request.url.path
        if path == "/health":
            return httpx.Response(200, json={"status": "ok"})
        if path == "/v1/models":
            return httpx.Response(200, json={"data": [{"id": f"/models/{self.model}"}]})
        body = json.loads(request.content)
        if path == "/v1/embeddings":
            self.embedded += body["input"]
            rows = [
                {"index": index, "embedding": self._vector(text)}
                for index, text in enumerate(body["input"])
            ]
            return httpx.Response(200, json={"data": rows[::-1]})
        prompt = body["messages"][1]["content"]
        self.judged.append(prompt)
        return httpx.Response(
            200, json={"choices": [{"message": {"content": self.verdict(prompt)}}]}
        )

    def _vector(self, text: str) -> list[float]:
        if text.startswith("task: search result | query: "):
            return [2.0, 0.0]
        angle = next((a for key, a in self.angles.items() if key in text), 90.0)
        return [math.cos(math.radians(angle)), math.sin(math.radians(angle))]
