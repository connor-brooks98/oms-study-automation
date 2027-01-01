from datetime import UTC, datetime

import httpx
import pytest
from fastapi.testclient import TestClient

from oms_hub.app import create_app
from oms_hub.boards.anki_sync import AnkiSender, SafeAnkiConnect
from oms_hub.boards.service import BoardsService
from oms_hub.config import Settings


class FakeClock:
    def __init__(self, now: datetime) -> None:
        self.now = now

    def __call__(self) -> datetime:
        return self.now

    def set(self, iso: str) -> None:
        self.now = datetime.fromisoformat(iso).astimezone(UTC)


def closed_sender() -> AnkiSender:
    """Anki never opens, so an approval only saves the cards. It never asks the owner's Anki."""

    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("closed", request=request)

    now = [0.0]
    return AnkiSender(
        SafeAnkiConnect(client=httpx.Client(transport=httpx.MockTransport(refuse))),
        launch=lambda: None,
        sleep=lambda seconds: now.__setitem__(0, now[0] + seconds),
        monotonic=lambda: now[0],
        running=lambda: False,
    )


@pytest.fixture
def clock() -> FakeClock:
    # Thursday of DOSYS week 1, noon Eastern.
    return FakeClock(datetime(2027, 1, 7, 17, 0, tzinfo=UTC))


@pytest.fixture
def boards(tmp_path, clock):
    app = create_app(
        Settings(
            _env_file=None,
            data_dir=tmp_path / "data",
            database_url=f"sqlite:///{tmp_path / 'hub.db'}",
            study_root=tmp_path / "OMS-II",
        )
    )
    app.state.boards_service = BoardsService(app.state.database, clock=clock)
    app.state.boards_sender = closed_sender()
    with TestClient(app) as client:
        client.get("/health/live")
        client.headers["X-CSRF-Token"] = client.cookies["study_hub_csrf"]
        client.service = app.state.boards_service  # type: ignore[attr-defined]
        client.database = app.state.database  # type: ignore[attr-defined]
        yield client
    app.state.database.close()


def block_payload(**overrides: object) -> dict[str, object]:
    payload: dict[str, object] = {
        "completed_at": "2027-01-06T10:00:00-05:00",
        "provider": "truelearn",
        "attempted": 40,
        "correct": 31,
        "timing_mode": "timed",
        "selection_mode": "mixed",
    }
    payload.update(overrides)
    return payload
