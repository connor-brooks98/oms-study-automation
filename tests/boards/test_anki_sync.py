"""Local AnkiConnect export and capped unsuspend (spec §6, Review Focus 4)."""

import json
from datetime import date
from pathlib import Path

import httpx
import pytest

from oms_hub.boards.anki_sync import (
    ANKING_QUERIES,
    OVERDUE_QUERY,
    SafeAnkiConnect,
    card_preview,
    export_anking_index,
    parse_anking_qid_tag,
    pull_approved_queue,
)
from oms_hub.boards.schemas import AnkingIndexRow
from tests.boards.conftest import block_payload

TAG_CASES = json.loads(
    (Path(__file__).parents[1] / "fixtures" / "anking_qid_tags.json").read_text()
)["cases"]


class FakeAnki:
    """AnkiConnect double: records every request; ``drop_after`` simulates Anki closing."""

    def __init__(self, *, overdue: int = 0, closed: bool = False, drop_after: int | None = None):
        self.calls: list[tuple[str, dict]] = []
        self.overdue = overdue
        self.closed = closed
        self.drop_after = drop_after
        self.notes: dict[int, dict] = {}
        self.cards: dict[int, list[int]] = {}
        self.suspended: set[int] = set()
        self.tag_queries: dict[str, list[int]] = {}

    def client(self) -> SafeAnkiConnect:
        return SafeAnkiConnect(client=httpx.Client(transport=httpx.MockTransport(self.handle)))

    def handle(self, request: httpx.Request) -> httpx.Response:
        if self.closed:
            raise httpx.ConnectError("connection refused", request=request)
        body = json.loads(request.content)
        action, params = body["action"], body["params"]
        self.calls.append((action, params))
        if self.drop_after is not None and len(self.calls) > self.drop_after:
            raise httpx.ConnectError("connection reset", request=request)
        return httpx.Response(200, json={"result": self.answer(action, params), "error": None})

    def answer(self, action: str, params: dict):
        if action == "version":
            return 6
        if action == "findCards":
            query = params["query"]
            if query == OVERDUE_QUERY:
                return list(range(self.overdue))
            return self.cards.get(int(query.removeprefix("nid:")), [])
        if action == "areSuspended":
            return [card in self.suspended for card in params["cards"]]
        if action == "unsuspend":
            self.suspended -= set(params["cards"])
            return True
        if action == "findNotes":
            return self.tag_queries.get(params["query"], [])
        if action == "notesInfo":
            return [self.notes[note] for note in params["notes"]]
        raise AssertionError(action)

    def actions(self) -> list[str]:
        return [action for action, _ in self.calls]


@pytest.mark.parametrize("case", TAG_CASES, ids=lambda case: case["tag"])
def test_parse_anking_qid_tag_fixture(case):
    expected = tuple(case["expected"]) if case["expected"] else None
    assert parse_anking_qid_tag(case["tag"]) == expected


def test_card_preview_strips_html_and_shortens():
    fields = {
        "Extra": {"value": "ignored", "order": 1},
        "Text": {
            "value": "<b>Digoxin</b>&nbsp;inhibits {{c1::Na<sup>+</sup>/K+ ATPase}} " + "x" * 200,
            "order": 0,
        },
    }
    preview = card_preview(fields)
    assert preview is not None
    assert preview.startswith("Digoxin inhibits {{c1::Na + /K+ ATPase}}")
    assert len(preview) == 120
    assert card_preview({}) is None


def test_safe_anki_refuses_disallowed_actions():
    fake = FakeAnki()
    anki = fake.client()
    for action in ("forgetCards", "setEaseFactors", "setDueDate", "suspend", "deleteNotes", "sync"):
        with pytest.raises(ValueError, match="not allowed"):
            anki.invoke(action, cards=[1])
    assert fake.calls == []


def test_export_batches_notesinfo_by_500(boards):
    fake = FakeAnki()
    uworld = list(range(1, 701))
    fake.tag_queries[ANKING_QUERIES[0]] = uworld
    fake.tag_queries[ANKING_QUERIES[1]] = [1001, 5]  # note 5 is in both searches
    for note in [*uworld, 1001]:
        tags = [f"#AK_Step1_v12::#UWorld::Step::{note:05d}", "#AK_Step1_v12::#B&B::Cardio"]
        if note == 1001:
            tags = ["#AK_Step1_v12::#COMBANK::1::0042"]
        fake.notes[note] = {
            "noteId": note,
            "tags": tags,
            "fields": {"Text": {"value": f"<i>Front {note}</i>", "order": 0}},
        }

    count = export_anking_index(boards.service, fake.client(), date(2027, 1, 1))

    assert count == 701
    sizes = [len(params["notes"]) for action, params in fake.calls if action == "notesInfo"]
    assert sizes == [500, 201]
    assert set(fake.actions()) == {"findNotes", "notesInfo"}
    exported = boards.get("/api/boards/export").json()["boards_anking_qid_index"]
    combank = next(row for row in exported if row["note_id"] == 1001)
    assert (combank["provider"], combank["raw_qid"], combank["card_preview"]) == (
        "truelearn",
        "0042",
        "Front 1001",
    )
    assert next(row for row in exported if row["note_id"] == 7)["raw_qid"] == "00007"


def _approved(boards, note_ids):
    """Queue one approved card per note id."""
    boards.service.upsert_anking_index(
        [
            AnkingIndexRow(
                provider="truelearn",
                raw_qid=str(note),
                note_id=note,
                source_tag=f"#AK_Step1_v12::#COMBANK::{note}",
                snapshot_date=date(2027, 1, 1),
            )
            for note in note_ids
        ]
    )
    block_id = boards.post(
        "/api/boards/blocks", json=block_payload(attempted=40, correct=40 - len(note_ids))
    ).json()["block"]["id"]
    boards.post(
        f"/api/boards/blocks/{block_id}/qids",
        json={"provider": "truelearn", "raw_qids": [str(note) for note in note_ids]},
    )
    ids = [
        item["id"]
        for group in boards.get("/api/boards/queue").json()["groups"]
        for item in group["items"]
    ]
    boards.post("/api/boards/queue/approve", json={"approve_ids": ids, "skip_ids": []})
    return ids


def _statuses(boards):
    tables = boards.get("/api/boards/export").json()
    return {
        row["note_id"]: (row["status"], row["sync_error"])
        for row in tables["boards_anki_queue_item"]
    }


def test_pull_exits_zero_when_anki_closed(boards):
    _approved(boards, [11])

    result = pull_approved_queue(boards.service, FakeAnki(closed=True).client())

    assert result.exit_code == 0
    assert result.summary() == "anki=closed"
    assert _statuses(boards) == {11: ("approved", None)}
    assert boards.get("/api/boards/settings").json()["last_mac_pull_at"] == ""


def test_pull_pauses_when_overdue_meets_threshold(boards):
    _approved(boards, [11])
    fake = FakeAnki(overdue=50)
    fake.cards[11] = [111]
    fake.suspended = {111}

    result = pull_approved_queue(boards.service, fake.client())

    assert result.paused and result.exit_code == 0
    assert "unsuspend" not in fake.actions()
    assert fake.actions() == ["version", "findCards"]
    assert _statuses(boards) == {11: ("approved", None)}
    settings = boards.get("/api/boards/settings").json()
    assert settings["last_mac_overdue_count"] == 50
    assert settings["last_mac_pull_at"] == "2027-01-07T17:00:00Z"
    assert boards.get("/api/boards/queue").json()["overdue_paused"] is True


def test_pull_marks_already_active_and_unsuspends_suspended(boards):
    _approved(boards, [11, 22, 33])
    fake = FakeAnki(overdue=49)
    fake.cards = {11: [111, 112], 22: [221]}  # note 33 was deleted from Anki
    fake.suspended = {112}

    result = pull_approved_queue(boards.service, fake.client())

    assert result.exit_code == 0
    assert [params for action, params in fake.calls if action == "unsuspend"] == [{"cards": [112]}]
    assert fake.suspended == set()
    statuses = _statuses(boards)
    assert statuses[11] == ("synced", None)
    assert statuses[22] == ("already_active", None)
    assert statuses[33] == ("approved", "This note is no longer in Anki.")
    assert boards.get("/api/boards/settings").json()["last_mac_overdue_count"] == 49
    assert set(fake.actions()) <= {"version", "findCards", "areSuspended", "unsuspend"}


def test_pull_records_only_processed_items_when_anki_drops_midway(boards):
    _approved(boards, [11, 22, 33])
    # version, overdue findCards, then findCards+areSuspended+unsuspend for the first note.
    fake = FakeAnki(drop_after=5)
    fake.cards = {11: [111], 22: [221], 33: [331]}
    fake.suspended = {111, 221, 331}

    result = pull_approved_queue(boards.service, fake.client())

    assert result.exit_code == 1
    assert result.synced and len(result.synced) == 1
    statuses = sorted(_statuses(boards).values())
    assert statuses == [("approved", None), ("approved", None), ("synced", None)]
    assert len(fake.suspended) == 2

    retry = FakeAnki()
    retry.cards = {11: [111], 22: [221], 33: [331]}
    retry.suspended = set(fake.suspended)
    assert pull_approved_queue(boards.service, retry.client()).exit_code == 0
    assert {status for status, _ in _statuses(boards).values()} == {"synced"}


@pytest.mark.parametrize(
    ("label", "command"),
    [("com.omsstudy.boards-pull", "anki-pull"), ("com.omsstudy.boards-export", "anki-export")],
)
def test_boards_launch_agents_run_the_local_commands(label, command):
    import plistlib

    path = Path(__file__).parents[2] / "deploy" / "macos" / f"{label}.plist"
    agent = plistlib.loads(path.read_bytes())

    assert agent["Label"] == label
    assert agent["ProgramArguments"][1:] == ["boards", command]
    assert agent["ProgramArguments"][0] == "@HUB_ROOT@/.venv/bin/oms-hub"
    assert "KeepAlive" not in agent
    if command == "anki-pull":
        assert agent["StartInterval"] == 900
    else:
        assert agent["StartCalendarInterval"] == {"Day": 1, "Hour": 4, "Minute": 0}


def test_export_with_anki_closed_says_so_and_keeps_the_index(boards, monkeypatch, capsys):
    import argparse

    from oms_hub import cli

    boards.service.upsert_anking_index(
        [
            AnkingIndexRow(
                provider="uworld",
                raw_qid="7",
                note_id=1,
                source_tag="#AK_Step1_v12::#UWorld::7",
                snapshot_date=date(2027, 1, 1),
            )
        ]
    )
    monkeypatch.setattr(cli, "Settings", lambda: None)
    monkeypatch.setattr(cli, "_boards_service", lambda settings: boards.service)
    monkeypatch.setattr(cli, "SafeAnkiConnect", lambda: FakeAnki(closed=True).client())

    assert cli.boards_anki_export(argparse.Namespace()) == 1
    assert "Anki is not open" in capsys.readouterr().err
    assert boards.service.anking_index_size() == 1
