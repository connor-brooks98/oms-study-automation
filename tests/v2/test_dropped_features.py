"""Features retired on Dec 6, 2026 are gone: no routes, no workers, no state."""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from oms_hub.app import create_app
from oms_hub.config import Settings

KEPT_ENDPOINT_MODULES = {
    "oms_hub.app",
    "oms_hub.boards.report_routes",
    "oms_hub.boards.routes",
    "oms_hub.grades.routes",
    "oms_hub.labs.routes",
    "oms_hub.lecture_cards.routes",
    "oms_hub.web.routes",
    "oms_hub.web.artifact_routes",
    "oms_hub.web.material_routes",
    "oms_hub.web.process_routes",
    "oms_hub.web.quarantine_routes",
    "oms_hub.web.settings_routes",
    "oms_hub.web.upload_routes",
}
RETIRED_STATE_WORDS = (
    "anki",
    "chat",
    "clinical",
    "extendlm",
    "generation",
    "gpt_lecture",
    "notebook",
    "practice",
    "question_bank",
    "quiz",
    "studio",
    "study_",
)


def _app(tmp_path: Path):
    return create_app(
        Settings(
            _env_file=None,
            data_dir=tmp_path / "data",
            study_root=tmp_path / "study",
            database_url=f"sqlite:///{tmp_path / 'hub.db'}",
            allow_local_access=True,
        )
    )


def _routes(routes, seen=None):
    seen = set() if seen is None else seen
    for route in routes:
        if id(route) in seen:
            continue
        seen.add(id(route))
        if getattr(route, "endpoint", None) is not None and hasattr(route, "path"):
            yield route
            continue
        for name in ("routes", "router", "original_router", "app"):
            child = getattr(route, name, None)
            if isinstance(child, list):
                yield from _routes(child, seen)
            elif child is not None:
                yield from _routes([child], seen)


def test_only_kept_route_modules_are_served(tmp_path):
    modules = {route.endpoint.__module__ for route in _routes(_app(tmp_path).router.routes)}
    assert modules <= KEPT_ENDPOINT_MODULES, sorted(modules - KEPT_ENDPOINT_MODULES)


def test_no_outline_or_quiz_routes_remain(tmp_path):
    paths = {
        route.path for route in _routes(_app(tmp_path).router.routes) if hasattr(route, "path")
    }
    retired = sorted(
        path for path in paths if any(word in path for word in ("outline", "quiz", "studio"))
    )
    assert retired == []


@pytest.mark.parametrize(
    "path",
    [
        "/anki",
        "/api/anki/jobs",
        "/settings/extendlm",
        "/settings/clinical-notebook",
        "/settings/notebook/status",
        "/study/chat",
        "/study/progress",
        "/study/review",
        "/study/quiz-presets",
        "/question-bank",
        "/studio",
        "/studio/library/quizzes",
        "/public/quizzes",
        "/public/practice-questions",
    ],
)
def test_retired_pages_are_not_found(tmp_path, path):
    with TestClient(_app(tmp_path)) as client:
        assert client.get(path).status_code == 404


@pytest.mark.parametrize(
    "path", ["/", "/lectures", "/processes", "/settings", "/uploads", "/quarantine", "/review"]
)
def test_kept_pages_still_render(tmp_path, path):
    with TestClient(_app(tmp_path)) as client:
        assert client.get(path).status_code == 200


def test_no_retired_services_or_workers_on_app_state(tmp_path):
    state = vars(_app(tmp_path).state)["_state"]
    leftovers = sorted(name for name in state if any(word in name for word in RETIRED_STATE_WORDS))
    assert leftovers == []
