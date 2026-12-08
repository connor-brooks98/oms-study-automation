from __future__ import annotations

import argparse
import logging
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
    real_client = cli._calendar_http_client
    monkeypatch.setattr(
        cli, "_calendar_http_client", lambda: real_client(transport=httpx.MockTransport(handle))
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


def test_redirect_to_http_is_refused_before_it_is_sent(wired, capsys):
    seen: list[str] = []

    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.scheme)
        if request.url.scheme == "https":
            return httpx.Response(
                302, headers={"location": "http://calendar.example.test/private/token-abc123/x"}
            )
        return httpx.Response(200, content=_feed("Anatomy exam"))

    wired.state["handler"] = handle
    assert _sync(capsys) == (0, "calendar=error reason=fetch")
    assert seen == ["https"]
    assert wired.service.events() == []


def test_https_redirect_is_still_followed(wired, capsys):
    def handle(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("feed.ics"):
            return httpx.Response(302, headers={"location": "https://cdn.example.test/moved.ics"})
        return httpx.Response(200, content=_feed("Anatomy exam"))

    wired.state["handler"] = handle
    assert _sync(capsys)[1].startswith("calendar=ok events=1")


@pytest.fixture
def quiet_http_loggers():
    names = ("httpx", "httpcore")
    levels = {name: logging.getLogger(name).level for name in names}
    for name in names:
        logging.getLogger(name).setLevel(logging.NOTSET)
    yield
    for name, level in levels.items():
        logging.getLogger(name).setLevel(level)


def test_sync_logs_never_contain_the_url(wired, capsys, caplog, quiet_http_loggers):
    caplog.set_level(logging.INFO)
    assert _sync(capsys)[1].startswith("calendar=ok")
    wired.state["handler"] = lambda request: httpx.Response(500)
    assert _sync(capsys) == (0, "calendar=error reason=fetch")

    for record in caplog.records:
        text = record.getMessage()
        assert SECRET_URL not in text
        assert "token-abc123" not in text


class RaisingStore(FakeStore):
    def get(self, key: str) -> str | None:
        raise RuntimeError(f"keychain locked while reading {SECRET_URL}")


def test_keychain_error_is_reported_without_details(wired, monkeypatch, capsys):
    monkeypatch.setattr(cli, "_calendar_secrets", lambda: RaisingStore())
    assert _sync(capsys) == (0, "calendar=error reason=keychain")
    assert wired.service.calendar_status().never_synced


def test_database_error_is_reported_without_details(wired, monkeypatch, capsys):
    class BrokenService:
        def sync_calendar(self, events: object, start: object) -> object:
            raise RuntimeError(f"database is locked; feed {SECRET_URL}")

    monkeypatch.setattr(cli, "_boards_service", lambda settings: BrokenService())
    assert _sync(capsys) == (0, "calendar=error reason=database")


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
