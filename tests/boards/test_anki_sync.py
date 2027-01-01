"""Local AnkiConnect export and capped unsuspend (spec §6, Review Focus 4)."""

import json
import threading
import time
from datetime import date
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from oms_hub.boards import anki_sync
from oms_hub.boards.anki_sync import (
    ANKING_QUERIES,
    OVERDUE_QUERY,
    AnkiSender,
    SafeAnkiConnect,
    anki_kept_open,
    card_preview,
    export_anking_index,
    parse_anking_qid_tag,
    pull_approved_queue,
    wait_for_anki,
)
from oms_hub.boards.models import AnkiQueueItemModel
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
            note, _, card = query.removeprefix("nid:").partition(" cid:")
            cards = self.cards.get(int(note), [])
            return [c for c in cards if not card or c == int(card)]
        if action == "sync":
            return None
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
    for action in ("forgetCards", "setEaseFactors", "setDueDate", "suspend", "deleteNotes"):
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
            tags = ["#AK_Step2_v12::#COMBANK::0042"]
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

    result = pull_approved_queue(boards.service, FakeAnki(closed=True).client(), lambda anki: None)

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
    assert fake.actions() == ["findCards"]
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
    assert set(fake.actions()) <= {"version", "findCards", "areSuspended", "unsuspend", "sync"}
    assert fake.actions()[-1] == "sync"


def test_pull_records_only_processed_items_when_anki_drops_midway(boards):
    _approved(boards, [11, 22, 33])
    # overdue findCards, then findCards+areSuspended+unsuspend for the first note.
    fake = FakeAnki(drop_after=4)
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
    [
        ("com.omsstudy.boards-export", "anki-export"),
        ("com.omsstudy.boards-cards", "cards-refresh"),
    ],
)
def test_boards_launch_agents_run_the_local_commands(label, command):
    import plistlib

    path = Path(__file__).parents[2] / "deploy" / "macos" / f"{label}.plist"
    agent = plistlib.loads(path.read_bytes())

    assert agent["Label"] == label
    assert agent["ProgramArguments"][1:] == ["boards", command]
    assert agent["ProgramArguments"][0] == "@HUB_ROOT@/.venv/bin/oms-hub"
    assert "KeepAlive" not in agent
    if command == "cards-refresh":
        assert agent["StartCalendarInterval"] == {"Hour": 3, "Minute": 30}
    else:
        assert agent["StartCalendarInterval"] == [
            {"Day": day, "Hour": 4, "Minute": 0} for day in (1, 15)
        ]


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
    monkeypatch.setattr(cli, "wait_for_anki_job", lambda anki: None)

    assert cli.boards_anki_export(argparse.Namespace()) == 1
    assert "Anki is not open" in capsys.readouterr().err
    assert boards.service.anking_index_size() == 1


def _pending_ids(boards):
    return [
        item["id"]
        for group in boards.get("/api/boards/queue").json()["groups"]
        for item in group["items"]
    ]


def _sender(boards, fake, launch=None):
    """The Hub's sender with a fake Anki and a clock that only sleeping advances."""
    now = [0.0]

    def sleep(seconds):
        now[0] += seconds

    boards.app.state.boards_sender = AnkiSender(
        fake.client(), launch=launch or (lambda: None), sleep=sleep, monotonic=lambda: now[0]
    )


def _send(boards, **body):
    response = boards.post("/api/boards/queue/send", json=body)
    assert response.status_code == 200, response.text
    return response.json()


def _block_with_matches(boards, note_ids):
    """Like ``_approved``, but the cards are still waiting for approval."""
    boards.patch("/api/boards/settings", json={"daily_card_cap": 0})
    _approved(boards, note_ids)
    return boards.get("/api/boards/blocks").json()["items"][0]["id"]


def test_send_block_unsuspends_now_past_the_cap_and_pause_then_syncs(boards):
    block_id = _block_with_matches(boards, [11, 22])
    fake = FakeAnki(overdue=80)  # the background job would pause
    fake.cards = {11: [111, 112], 22: [221]}
    fake.suspended = {111, 112}
    _sender(boards, fake)

    result = _send(boards, block_id=block_id)

    assert fake.suspended == set()
    assert fake.actions()[-1] == "sync"
    assert result["cards_unsuspended"] == 2 and result["already_active"] == 1
    assert result["waiting"] == 0 and result["sync_started"] is True
    assert "2 cards unsuspended" in result["message"]
    assert _statuses(boards) == {11: ("synced", None), 22: ("already_active", None)}

    calls = len(fake.calls)
    assert "Nothing left to send" in _send(boards, block_id=block_id)["message"]
    assert len(fake.calls) == calls


def test_send_one_card_leaves_the_rest_of_its_note_suspended(boards):
    _block_with_matches(boards, [11])
    (item_id,) = _pending_ids(boards)
    with boards.database.session() as session:
        session.get(AnkiQueueItemModel, item_id).card_id = 112
    fake = FakeAnki()
    fake.cards = {11: [111, 112]}
    fake.suspended = {111, 112}
    _sender(boards, fake)

    assert _send(boards, item_ids=[item_id])["cards_unsuspended"] == 1
    assert fake.suspended == {111}


def test_send_starts_a_closed_anki(boards):
    block_id = _block_with_matches(boards, [11])
    fake = FakeAnki(closed=True)
    fake.cards = {11: [111]}
    fake.suspended = {111}
    launches = []

    def launch():
        launches.append(1)
        fake.closed = False

    _sender(boards, fake, launch)

    assert _send(boards, block_id=block_id)["cards_unsuspended"] == 1
    assert launches == [1]


def test_send_keeps_the_cards_when_anki_never_opens(boards):
    block_id = _block_with_matches(boards, [11])
    fake = FakeAnki(closed=True)
    fake.cards = {11: [111]}
    fake.suspended = {111}
    _sender(boards, fake)

    result = _send(boards, block_id=block_id)

    assert result["anki_open"] is False and result["waiting"] == 1
    assert _statuses(boards) == {11: ("approved", None)}
    fake.closed = False
    assert len(pull_approved_queue(boards.service, fake.client()).synced) == 1


def test_send_refuses_skipped_unknown_and_ambiguous_requests(boards):
    _block_with_matches(boards, [11])
    ids = _pending_ids(boards)
    boards.post("/api/boards/queue/approve", json={"approve_ids": [], "skip_ids": ids})
    _sender(boards, FakeAnki())

    def status(body):
        return boards.post("/api/boards/queue/send", json=body).status_code

    assert status({"item_ids": ids}) == 409
    assert status({"item_ids": ["nope"]}) == 404
    assert status({}) == 422
    assert status({"item_ids": ids, "block_id": "b"}) == 422


def test_pull_leaves_anki_alone_when_no_card_waits(boards):
    fake = FakeAnki()

    result = pull_approved_queue(boards.service, fake.client(), pytest.fail)

    assert (result.exit_code, result.summary()) == (0, "waiting=0")
    assert fake.calls == []


def test_pull_opens_anki_for_a_waiting_card(boards):
    _approved(boards, [11])
    fake = FakeAnki(closed=True)
    fake.cards, fake.suspended = {11: [111]}, {111}

    def opened(anki):
        fake.closed = False
        return 0

    assert len(pull_approved_queue(boards.service, fake.client(), opened).synced) == 1
    assert fake.suspended == set()


def _approve(boards, ids):
    response = boards.post("/api/boards/queue/approve", json={"approve_ids": ids, "skip_ids": []})
    assert response.status_code == 200, response.text
    return response.json()


def _pending(boards, note_ids):
    _block_with_matches(boards, note_ids)
    boards.patch("/api/boards/settings", json={"daily_card_cap": 10})
    return _pending_ids(boards)


def test_approving_sends_the_cards_at_once_and_opens_anki(boards):
    ids = _pending(boards, [11, 22])
    fake = FakeAnki(closed=True)
    fake.cards, fake.suspended = {11: [111], 22: [221]}, {111, 221}
    launches = []

    def launch():
        launches.append(1)
        fake.closed = False

    _sender(boards, fake, launch)

    body = _approve(boards, ids)

    assert launches == [1] and fake.suspended == set()
    assert body["sent"]["cards_unsuspended"] == 2 and body["sent"]["waiting"] == 0
    assert body["approved_waiting_count"] == 0 and body["pending_count"] == 0
    assert fake.actions().count("sync") == 1


def test_skipping_leaves_anki_alone(boards):
    ids = _pending(boards, [11])
    fake = FakeAnki()
    _sender(boards, fake)

    response = boards.post("/api/boards/queue/approve", json={"approve_ids": [], "skip_ids": ids})

    assert response.json()["sent"] is None and fake.calls == []


def test_an_approval_waits_during_the_backlog_pause_and_can_be_sent_anyway(boards):
    ids = _pending(boards, [11])
    fake = FakeAnki(overdue=50)
    fake.cards, fake.suspended = {11: [111]}, {111}
    _sender(boards, fake)

    body = _approve(boards, ids)

    assert fake.suspended == {111} and body["overdue_paused"] is True
    assert body["sent"]["waiting"] == 1 and "50 overdue reviews" in body["sent"]["message"]
    assert _send(boards, approved=True)["cards_unsuspended"] == 1
    assert _statuses(boards) == {11: ("synced", None)}


def test_an_approval_that_anki_missed_is_kept_shown_and_sent_again(boards):
    ids = _pending(boards, [11])
    fake = FakeAnki(closed=True)
    fake.cards, fake.suspended = {11: [111]}, {111}
    _sender(boards, fake)
    hidden = 'id="l1-unsent" hidden'
    assert hidden in boards.get("/boards/queue").text

    sent = _approve(boards, ids)["sent"]

    assert sent["anki_open"] is False and "3:30 AM" in sent["message"]
    assert "15 minutes" not in sent["message"]
    page = boards.get("/boards/queue").text
    assert hidden not in page and "data-l1-send-again" in page and "15 minutes" not in page
    fake.closed = False
    assert _send(boards, approved=True)["waiting"] == 0
    assert hidden in boards.get("/boards/queue").text
    calls = len(fake.calls)
    assert "Nothing left to send" in _send(boards, approved=True)["message"]
    assert len(fake.calls) == calls


def test_a_card_that_is_gone_says_why_it_was_not_sent(boards):
    ids = _pending(boards, [11])
    _sender(boards, FakeAnki())
    assert "1 match not sent: This note is no longer in Anki." in _approve(boards, ids)["sent"][
        "message"
    ]


def test_two_quick_sends_handle_each_card_once(boards):
    from concurrent.futures import ThreadPoolExecutor

    ids = _pending(boards, [11, 22])
    fake = FakeAnki()
    fake.cards, fake.suspended = {11: [111], 22: [221]}, {111, 221}
    sender = AnkiSender(fake.client(), launch=pytest.fail)

    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(lambda _: sender.send(boards.service, ids), range(2)))

    assert sorted(result.cards_unsuspended for result in results) == [0, 2]
    unsuspended = [card for name, got in fake.calls if name == "unsuspend" for card in got["cards"]]
    assert sorted(unsuspended) == [111, 221]


def test_a_send_behind_a_stuck_one_gives_up_within_the_same_minute(boards):
    ids = _pending(boards, [11])
    now = [0.0]

    class Busy:
        """The lock of a sender whose earlier send took 50 seconds."""

        def __enter__(self):
            now[0] += 50

        def __exit__(self, *_):
            pass

    def sleep(seconds):
        now[0] += seconds

    sender = AnkiSender(
        FakeAnki(closed=True).client(), lambda: None, sleep, lambda: now[0], lambda: False
    )
    sender._lock = Busy()

    assert sender.send(boards.service, ids).anki_open is False
    assert now[0] <= 61


class ClosingAnki(FakeAnki):
    """Anki that is closing: its process goes on for ``exit_at`` seconds, answering nothing."""

    def __init__(self, exit_at, start_seconds=5.0):
        super().__init__(closed=True)
        self.now, self.exit_at, self.start_seconds = 0.0, exit_at, start_seconds
        self.launched_at = None
        self.launches = []

    def running(self):
        return self.now < self.exit_at or self.launched_at is not None

    def launch(self):
        self.launches.append(self.now)
        if not self.running():  # ``open`` does nothing for a process that is still there
            self.launched_at = self.now

    def sleep(self, seconds):
        self.now += seconds
        if self.launched_at is not None and self.now - self.launched_at >= self.start_seconds:
            self.closed = False

    def options(self):
        return {
            "launch": self.launch,
            "sleep": self.sleep,
            "monotonic": lambda: self.now,
            "running": self.running,
        }


def test_a_request_during_closing_waits_for_the_exit_and_reopens_anki():
    anki = ClosingAnki(exit_at=20)
    assert wait_for_anki(anki.client(), **anki.options()) == 0
    assert anki.launches == [20.0]


def test_a_slow_exit_is_outlasted_by_a_job_but_not_by_a_page():
    anki = ClosingAnki(exit_at=120, start_seconds=60)
    assert wait_for_anki(anki.client(), **anki.options()) is None
    assert (anki.now, anki.launches) == (60.0, [])
    assert wait_for_anki(anki.client(), **anki.options(), seconds=300) == 0


def test_a_send_during_closing_loses_no_card(boards):
    block_id = _block_with_matches(boards, [11])
    anki = ClosingAnki(exit_at=10)
    anki.cards, anki.suspended = {11: [111]}, {111}
    boards.app.state.boards_sender = AnkiSender(anki.client(), **anki.options())

    assert _send(boards, block_id=block_id)["cards_unsuspended"] == 1
    assert anki.suspended == set()


def test_a_long_job_keeps_asking_anki():
    asked = threading.Event()
    fake = FakeAnki()
    answer = fake.answer
    fake.answer = lambda action, params: (asked.set(), answer(action, params))[1]
    with anki_kept_open(fake.client(), every=0.01):
        assert asked.wait(5)
    assert set(fake.actions()) == {"version"}
    calls = len(fake.calls)
    assert not any(thread.name == "keep-anki-open" for thread in threading.enumerate())
    assert len(fake.calls) == calls


def test_a_closed_anki_does_not_stop_the_job_that_keeps_it_open():
    with anki_kept_open(FakeAnki(closed=True).client(), every=0.001):
        time.sleep(0.02)


def test_the_shared_worker_waits_less_than_a_job_of_its_own(monkeypatch):
    waited = []
    monkeypatch.setattr(anki_sync, "wait_for_anki", lambda anki, seconds: waited.append(seconds))
    anki_sync.wait_for_anki_worker(None)
    anki_sync.wait_for_anki_job(None)
    assert waited == [90.0, 300.0]


@pytest.mark.parametrize("focus_fails", [False, True])
def test_opening_anki_first_starts_what_gives_the_front_back(monkeypatch, focus_fails):
    calls = []

    def popen(command, **_):
        calls.append(command)
        if focus_fails:
            raise OSError("no osascript")

    stub = SimpleNamespace(
        run=lambda command, **_: calls.append(command),
        Popen=popen,
        DEVNULL=None,
        SubprocessError=RuntimeError,
    )
    monkeypatch.setattr(anki_sync, "subprocess", stub)
    anki_sync.open_anki()
    focus, opened = calls
    assert focus[:3] == ["/usr/bin/osascript", "-l", "JavaScript"]
    assert Path(focus[3]).is_file() and focus[4].isdigit()
    assert opened == ["/usr/bin/open", "-g", "-a", "Anki"]


def test_an_open_anki_is_not_opened_or_moved(monkeypatch):
    monkeypatch.setattr(anki_sync, "open_anki", lambda: pytest.fail("Anki was open"))
    anki = SimpleNamespace(invoke=lambda *_, **__: [])
    assert anki_sync.wait_for_anki(anki) == 0
