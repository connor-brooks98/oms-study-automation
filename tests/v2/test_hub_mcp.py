"""The MCP server an assistant uses to see what is missing and hand over files."""

import sys
from uuid import uuid4

import anyio
import httpx
import pytest
from fastapi.testclient import TestClient
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.server.fastmcp.exceptions import ToolError
from sqlalchemy import select

from oms_hub.app import create_app
from oms_hub.config import Settings
from oms_hub.hub_mcp import HubClient, build_server
from oms_hub.lecture_materials import REMOVED_DETAIL
from oms_hub.models import LectureModel, LectureStepModel
from oms_hub.repositories import LectureInput

SPEECH = "Today we cover aortic stenosis and its murmur. " * 20


@pytest.fixture
def hub(tmp_path):
    settings = Settings(
        _env_file=None,
        data_dir=tmp_path / "data",
        database_url=f"sqlite:///{tmp_path / 'hub.db'}",
        study_root=tmp_path / "OMS-II",
    )
    app = create_app(settings)
    for number, topic in ((20, "Valves I"), (21, "Valves II"), (22, "Shock")):
        app.state.catalog_repository.upsert_lecture(
            LectureInput("Cardio", 2, number, topic, "Dr. A", None)
        )
    app.state.catalog_repository.upsert_lecture(LectureInput("Renal", 1, 1, "Stones", "", None))
    server = build_server(HubClient("http://testserver", TestClient(app)))
    return app, server


def call(server, tool, **arguments):
    _, structured = anyio.run(server.call_tool, tool, arguments)
    return structured.get("result", structured)


def lecture_id(app, number, subject="Cardio"):
    return next(
        item.id
        for item in app.state.catalog_repository.list_lectures()
        if (item.subject, item.lecture_number) == (subject, number)
    )


def set_steps(app, lecture, prefix, status, detail=""):
    with app.state.database.session() as session:
        for step in session.scalars(
            select(LectureStepModel).where(LectureStepModel.lecture_id == lecture)
        ):
            if step.name.startswith(prefix):
                step.status, step.detail = status, detail


def test_lists_and_filters_lectures(hub):
    app, server = hub
    set_steps(app, lecture_id(app, 22), ("slides_", "pdf_", "transcript_"), "complete")

    assert len(call(server, "list_lectures")) == 4
    rows = call(server, "list_lectures", subject="cardio", exam=2, missing_only=True)
    assert [row["lecture"] for row in rows] == [20, 21]
    assert rows[0]["slides"] == rows[0]["transcript"] == "missing"


def test_too_many_lectures_are_refused_with_the_subjects_to_ask_for(hub, monkeypatch):
    _, server = hub
    monkeypatch.setattr("oms_hub.hub_mcp.MOST_ROWS", 3)

    with pytest.raises(ToolError, match=r"4 lectures .*Cardio \(3\), Renal \(1\)"):
        call(server, "list_lectures")
    assert len(call(server, "list_lectures", subject="Cardio")) == 3


def test_a_later_hour_uses_the_first_hours_slides(hub):
    app, server = hub
    first, second = lecture_id(app, 20), lecture_id(app, 21)
    with app.state.database.session() as session:
        session.get(LectureModel, second).combined_into_id = first
    set_steps(app, first, ("slides_", "pdf_"), "complete")

    row = next(row for row in call(server, "list_lectures") if row["lecture_id"] == second)
    assert (row["slides"], row["transcript"]) == ("filed", "missing")


def test_uploads_once_and_reports_status(hub, tmp_path):
    app, server = hub
    file = tmp_path / "Panopto download.txt"
    file.write_text(SPEECH, encoding="utf-8")
    target = lecture_id(app, 20)

    sent = call(server, "upload_file", lecture_id=target, kind="transcripts", path=str(file))
    assert sent["lecture"] == "Cardio Lecture 20: Valves I"
    status = call(server, "upload_status", upload_id=sent["upload_id"])
    assert (status["done"], status["needs_connor"]) == (False, False)
    assert status["files"][0]["file"] == file.name

    row = next(row for row in call(server, "list_lectures") if row["lecture_id"] == target)
    assert row["transcript"] == "in progress"
    with pytest.raises(ToolError, match="nothing was uploaded"):
        call(server, "upload_file", lecture_id=target, kind="transcripts", path=str(file))


@pytest.mark.parametrize(
    ("status", "detail", "state"),
    [
        ("waiting", REMOVED_DETAIL, "removed by Connor"),
        ("failed", "", "needs Connor"),
        ("complete", "", "filed"),
    ],
)
def test_leaves_lectures_that_are_not_missing_the_file(hub, tmp_path, status, detail, state):
    app, server = hub
    file = tmp_path / "talk.txt"
    file.write_text(SPEECH, encoding="utf-8")
    target = lecture_id(app, 20)
    set_steps(app, target, "transcript_", status, detail)

    with pytest.raises(ToolError, match=state):
        call(server, "upload_file", lecture_id=target, kind="transcripts", path=str(file))


def test_refuses_unusable_files(hub, tmp_path):
    app, server = hub
    target = lecture_id(app, 20)
    fake = tmp_path / "slides.pptx"
    fake.write_bytes(b"not a presentation")

    for kind, path, reason in (
        ("slides", "slides.pptx", "full path"),
        ("slides", str(tmp_path / "gone.pptx"), "no file"),
        ("transcripts", str(tmp_path / "talk.mp4"), "takes transcripts"),
        ("slides", str(fake), "refused"),
    ):
        with pytest.raises(ToolError, match=reason):
            call(server, "upload_file", lecture_id=target, kind=kind, path=path)
    with pytest.raises(ToolError, match="no lecture"):
        call(server, "upload_file", lecture_id=9999, kind="slides", path=str(fake))
    with pytest.raises(ToolError, match="not an upload_id"):
        call(server, "upload_status", upload_id="../lectures")
    with pytest.raises(ToolError, match="not found"):
        call(server, "upload_status", upload_id=str(uuid4()))


def test_says_when_the_hub_is_not_running():
    def refuse(request):
        raise httpx.ConnectError("refused", request=request)

    client = httpx.Client(base_url="http://hub", transport=httpx.MockTransport(refuse))
    with pytest.raises(ToolError, match="may not be running"):
        call(build_server(HubClient("http://hub", client)), "list_lectures")


def test_the_command_speaks_mcp_over_stdio(tmp_path):
    async def tools():
        command = StdioServerParameters(
            command=sys.executable,
            args=["-c", "from oms_hub.cli import main; main()", "mcp"],
            env={"HOME": str(tmp_path)},
        )
        async with stdio_client(command) as streams, ClientSession(*streams) as session:
            await session.initialize()
            return {tool.name for tool in (await session.list_tools()).tools}

    assert anyio.run(tools) == {
        "list_lectures",
        "upload_file",
        "upload_status",
        "waiting_syllabi",
        "read_syllabus",
        "save_syllabus",
    }
