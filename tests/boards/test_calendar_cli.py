from __future__ import annotations

import argparse
import plistlib
import shutil
import subprocess
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest

from oms_hub import cli

SECRET_URL = "https://calendar.example.test/private/token-abc123/feed.ics"
STORE_KEY = "oms2-calendar-ics-url"


class FakeStore:
    def __init__(self, values: dict[str, str] | None = None) -> None:
        self.values = dict(values or {})

    def get(self, key: str) -> str | None:
        return self.values.get(key)

    def set(self, key: str, value: str) -> None:
        self.values[key] = value

    def delete(self, key: str) -> None:
        self.values.pop(key, None)


def _feed(*summaries: str) -> bytes:
    events = "".join(
        f"BEGIN:VEVENT\r\nUID:u{i}\r\nDTSTART;VALUE=DATE:202701{10 + i}\r\n"
        f"SUMMARY:{name}\r\nEND:VEVENT\r\n"
        for i, name in enumerate(summaries)
    )
    return (
        "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//test//EN\r\n" + events + "END:VCALENDAR\r\n"
    ).encode()


@pytest.fixture
def wired(boards, monkeypatch):
    store = FakeStore({STORE_KEY: SECRET_URL})
    state = {"handler": lambda request: httpx.Response(200, content=_feed("Anatomy exam"))}

    def handle(request: httpx.Request) -> httpx.Response:
        return state["handler"](request)

    monkeypatch.setattr(cli, "Settings", lambda: None)
    monkeypatch.setattr(cli, "_boards_service", lambda settings: boards.service)
    monkeypatch.setattr(cli, "_calendar_secrets", lambda: store)
    monkeypatch.setattr(
        cli, "_calendar_http_client", lambda: httpx.Client(transport=httpx.MockTransport(handle))
    )
    monkeypatch.setattr(cli, "utc_now", lambda: datetime(2027, 1, 7, 17, 0, tzinfo=UTC))
    boards.store = store
    boards.state = state
    return boards


def _sync(capsys) -> tuple[int, str]:
    code = cli.boards_calendar_sync(argparse.Namespace())
    captured = capsys.readouterr()
    assert SECRET_URL not in captured.out + captured.err
    assert "token-abc123" not in captured.out + captured.err
    return code, captured.out.strip()


def test_sync_not_configured(wired, capsys):
    wired.store.values.clear()
    assert _sync(capsys) == (0, "calendar=not-configured")
    assert wired.service.calendar_status().never_synced


def test_sync_ok_prints_counts_and_records_time(wired, capsys):
    code, out = _sync(capsys)
    assert code == 0
    assert out == "calendar=ok events=1 added=1 updated=0 removed=0 kept=0"
    assert not wired.service.calendar_status().never_synced
    assert [e.title for e in wired.service.events()] == ["Anatomy exam"]


def test_fetch_error_writes_nothing_and_hides_url(wired, capsys):
    def boom(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(f"cannot reach {request.url}", request=request)

    wired.state["handler"] = boom
    assert _sync(capsys) == (0, "calendar=error reason=fetch")
    assert wired.service.calendar_status().never_synced
    assert wired.service.events() == []


def test_http_error_status_is_a_fetch_error(wired, capsys):
    wired.state["handler"] = lambda request: httpx.Response(403)
    assert _sync(capsys) == (0, "calendar=error reason=fetch")
    assert wired.service.calendar_status().never_synced


def test_too_large_feed_is_refused(wired, capsys):
    big = b"x" * (cli.MAX_FEED_BYTES + 1)
    wired.state["handler"] = lambda request: httpx.Response(200, content=big)
    assert _sync(capsys) == (0, "calendar=error reason=too-large")
    assert wired.service.calendar_status().never_synced


def test_too_large_content_length_is_refused_early(wired, capsys):
    wired.state["handler"] = lambda request: httpx.Response(
        200, headers={"content-length": str(cli.MAX_FEED_BYTES + 1)}, content=b"x"
    )
    assert _sync(capsys) == (0, "calendar=error reason=too-large")


def test_invalid_feed(wired, capsys):
    wired.state["handler"] = lambda request: httpx.Response(200, content=b"not a calendar")
    assert _sync(capsys) == (0, "calendar=error reason=invalid")
    assert wired.service.calendar_status().never_synced


def test_failed_sync_keeps_previous_sync_time(wired, capsys):
    assert _sync(capsys)[1].startswith("calendar=ok")
    before = wired.service.calendar_status().last_calendar_sync_at
    wired.state["handler"] = lambda request: httpx.Response(500)
    assert _sync(capsys) == (0, "calendar=error reason=fetch")
    assert wired.service.calendar_status().last_calendar_sync_at == before


def test_calendar_url_rejects_http_and_stores_webcal_as_https(monkeypatch, capsys):
    store = FakeStore()
    monkeypatch.setattr(cli, "_calendar_secrets", lambda: store)

    monkeypatch.setattr(cli.getpass, "getpass", lambda prompt: "http://secret.example.test/a.ics")
    with pytest.raises(SystemExit) as refused:
        cli.boards_calendar_url(argparse.Namespace(clear=False))
    assert "secret.example.test" not in str(refused.value)
    assert store.values == {}

    monkeypatch.setattr(cli.getpass, "getpass", lambda prompt: "ftp://x")
    with pytest.raises(SystemExit):
        cli.boards_calendar_url(argparse.Namespace(clear=False))
    assert store.values == {}

    prompts: list[str] = []

    def ask(prompt: str) -> str:
        prompts.append(prompt)
        return "webcal://secret.example.test/a.ics"

    monkeypatch.setattr(cli.getpass, "getpass", ask)
    assert cli.boards_calendar_url(argparse.Namespace(clear=False)) == 0
    assert prompts == ["OMS-2 calendar feed URL: "]
    assert store.values == {STORE_KEY: "https://secret.example.test/a.ics"}
    out = capsys.readouterr().out
    assert out.strip() == "Calendar feed URL stored in the system keychain"

    assert cli.boards_calendar_url(argparse.Namespace(clear=True)) == 0
    assert store.values == {}


def test_plist_lints():
    path = Path(__file__).parents[2] / "deploy" / "macos" / "com.omsstudy.boards-calendar.plist"
    if shutil.which("plutil"):
        subprocess.run(["plutil", "-lint", str(path)], check=True, capture_output=True)
    agent = plistlib.loads(path.read_bytes())
    assert agent["Label"] == "com.omsstudy.boards-calendar"
    assert agent["StartInterval"] == 21600
    assert agent["ProgramArguments"] == [
        "@HUB_ROOT@/.venv/bin/oms-hub",
        "boards",
        "calendar-sync",
    ]
    assert agent["StandardOutPath"] == "@HOME@/Library/Logs/OMSStudyHub/boards-calendar.out.log"
    assert agent["StandardErrorPath"] == "@HOME@/Library/Logs/OMSStudyHub/boards-calendar.err.log"
    assert "KeepAlive" not in agent
