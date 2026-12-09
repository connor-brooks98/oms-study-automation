from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient

from oms_hub.app import create_app
from oms_hub.boards.service import BoardsService
from oms_hub.config import Settings


class FakeClock:
    def __init__(self, now: datetime) -> None:
        self.now = now

    def __call__(self) -> datetime:
        return self.now

    def set(self, iso: str) -> None:
        self.now = datetime.fromisoformat(iso).astimezone(UTC)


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
