from datetime import date

from sqlalchemy import select, update

from oms_hub.boards.models import (
    AnkiQueueItemModel,
    MissedQuestionModel,
    RelatedSuggestionModel,
)
from oms_hub.boards.related import (
    search_terms,
    suggest_all_related,
    suggest_related,
    suggestions_for_block,
)
from oms_hub.boards.schemas import AnkingIndexRow
from tests.boards.conftest import block_payload
from tests.boards.test_anki_sync import FakeAnki, _approved

PREFIX = "tag:#AK_Step1_v12::*"


def _add_block(boards, provider, qids, takeaway, topic=None):
    payload = block_payload(provider=provider, attempted=40, correct=40 - len(qids))
    if topic:
        payload["block_topic"] = topic
    block_id = boards.post("/api/boards/blocks", json=payload).json()["block"]["id"]
    boards.post(
        f"/api/boards/blocks/{block_id}/qids", json={"provider": provider, "raw_qids": qids}
    )
    with boards.database.session() as session:
        session.execute(
            update(MissedQuestionModel)
            .where(MissedQuestionModel.block_id == block_id)
            .values(takeaway=takeaway)
        )
    return block_id


def _note(note_id):
    return {
        "noteId": note_id,
        "tags": [],
        "fields": {"Text": {"value": f"Front {note_id}", "order": 0}},
    }


def _suggestions(boards):
    with boards.database.session() as session:
        rows = session.scalars(select(RelatedSuggestionModel)).all()
        return [(r.note_id, r.status, r.search_text, r.card_preview) for r in rows]


def test_terms_drop_stopwords_and_short_words():
    assert search_terms("The patient presents with Nephrotic syndrome, nephrotic!", "Renal") == [
        "nephrotic",
        "syndrome",
        "renal",
    ]
    assert search_terms("a b of the", None) == []
    assert search_terms(None, None) == []
    assert search_terms("alpha beta1 gamma delta epsilon zeta", None) == [
        "alpha",
        "beta",
        "gamma",
        "delta",
    ]


def test_query_backs_off_one_term_at_a_time(boards):
    _add_block(boards, "truelearn", ["900"], "nephrotic syndrome minimal change", "Renal")
    fake = FakeAnki()
    fake.tag_queries[f"{PREFIX} nephrotic syndrome minimal change"] = []
    fake.tag_queries[f"{PREFIX} nephrotic syndrome minimal"] = []
    fake.tag_queries[f"{PREFIX} nephrotic syndrome"] = [12, 11]
    fake.notes = {11: _note(11), 12: _note(12)}

    stored = suggest_related(boards.service, fake.client())

    assert stored == 2
    finds = [p["query"] for a, p in fake.calls if a == "findNotes"]
    assert finds == [
        f"{PREFIX} nephrotic syndrome minimal change",
        f"{PREFIX} nephrotic syndrome minimal",
        f"{PREFIX} nephrotic syndrome",
    ]
    assert sorted(_suggestions(boards)) == [
        (11, "suggested", "nephrotic syndrome", "Front 11"),
        (12, "suggested", "nephrotic syndrome", "Front 12"),
    ]


def test_amboss_and_exactly_matched_misses_get_no_suggestions(boards):
    boards.service.upsert_anking_index(
        [
            AnkingIndexRow(
                provider="truelearn",
                raw_qid="500",
                note_id=500,
                source_tag="#AK_Step1_v12::#COMBANK::500",
                snapshot_date=date(2027, 1, 1),
            )
        ]
    )
    _add_block(boards, "truelearn", ["500"], "exact matched topic")
    _add_block(boards, "amboss", ["a1"], "amboss topic here")
    _add_block(boards, "truelearn", ["600"], "")
    fake = FakeAnki()

    assert suggest_related(boards.service, fake.client()) == 0
    assert fake.calls == []


def test_suggestions_are_capped_and_not_repeated_on_the_next_run(boards):
    _add_block(boards, "uworld", ["1"], "glomerulonephritis")
    fake = FakeAnki()
    fake.tag_queries[f"{PREFIX} glomerulonephritis"] = list(range(100, 125))
    fake.notes = {n: _note(n) for n in range(100, 125)}
    with boards.database.session() as session:
        session.add(AnkiQueueItemModel(id="q1", note_id=100, created_at="2027-01-07T00:00:00Z"))

    assert suggest_related(boards.service, fake.client(), per_miss=10) == 10
    assert sorted(note for note, *_ in _suggestions(boards)) == list(range(101, 111))
    assert [len(p["notes"]) for a, p in fake.calls if a == "notesInfo"] == [10]

    fake.calls.clear()
    assert suggest_related(boards.service, fake.client()) == 0
    assert fake.calls == []


def test_only_allowed_actions_are_called_and_closed_anki_stops_quietly(boards):
    _add_block(boards, "truelearn", ["7"], "pyelonephritis")
    fake = FakeAnki()
    fake.tag_queries[f"{PREFIX} pyelonephritis"] = [1]
    fake.notes = {1: _note(1)}
    assert suggest_related(boards.service, fake.client()) == 1
    assert set(fake.actions()) <= {"findNotes", "notesInfo"}

    _add_block(boards, "uworld", ["8"], "cystitis")
    assert suggest_related(boards.service, FakeAnki(closed=True).client()) == 0


def test_old_misses_are_not_searched(boards, clock):
    _add_block(boards, "truelearn", ["7"], "pyelonephritis")
    clock.set("2027-02-01T12:00:00-05:00")
    fake = FakeAnki()
    assert suggest_related(boards.service, fake.client()) == 0
    assert fake.calls == []


def test_anki_pull_prints_suggested_count_only_when_the_pull_ran(boards, monkeypatch, capsys):
    import argparse

    from oms_hub import cli

    _approved(boards, [11])
    _add_block(boards, "truelearn", ["7"], "pyelonephritis")
    fake = FakeAnki()
    fake.tag_queries[f"{PREFIX} pyelonephritis"] = [1]
    fake.notes = {1: _note(1)}
    monkeypatch.setattr(cli, "Settings", lambda: None)
    # A card has to wait, or the pull leaves Anki alone.
    monkeypatch.setattr(cli, "_boards_service", lambda settings: boards.service)
    monkeypatch.setattr(cli, "SafeAnkiConnect", fake.client)

    assert cli.boards_anki_pull(argparse.Namespace()) == 0
    assert capsys.readouterr().out.strip().endswith("suggested=1")

    monkeypatch.setattr("oms_hub.boards.anki_sync.wait_for_anki_job", lambda anki: None)
    _approved(boards, [12])
    monkeypatch.setattr(cli, "SafeAnkiConnect", lambda: FakeAnki(closed=True).client())
    assert cli.boards_anki_pull(argparse.Namespace()) == 0
    assert capsys.readouterr().out.strip() == "anki=closed"


class _ErroringAnki(FakeAnki):
    """AnkiConnect answers an error body for one query."""

    def __init__(self, bad_query: str):
        super().__init__()
        self.bad_query = bad_query

    def answer(self, action, params):
        if action == "findNotes" and params["query"] == self.bad_query:
            raise ValueError("boom")
        return super().answer(action, params)

    def handle(self, request):
        import httpx

        try:
            return super().handle(request)
        except ValueError:
            return httpx.Response(200, json={"result": None, "error": "bad search"})


def test_an_anki_error_skips_that_miss_and_the_cli_still_prints(boards, monkeypatch, capsys):
    import argparse

    from oms_hub import cli

    _add_block(boards, "truelearn", ["1"], "badterm")
    clock_block = _add_block(boards, "uworld", ["2"], "goodterm")
    assert clock_block
    fake = _ErroringAnki(f"{PREFIX} badterm")
    fake.tag_queries[f"{PREFIX} goodterm"] = [5]
    fake.notes = {5: _note(5)}

    assert suggest_related(boards.service, fake.client()) == 1
    assert [row[0] for row in _suggestions(boards)] == [5]

    monkeypatch.setattr(cli, "Settings", lambda: None)
    monkeypatch.setattr(cli, "_boards_service", lambda settings: boards.service)
    monkeypatch.setattr(cli, "SafeAnkiConnect", fake.client)
    _approved(boards, [11])
    assert cli.boards_anki_pull(argparse.Namespace()) == 0
    assert capsys.readouterr().out.strip().endswith("suggested=0")


def test_a_zero_result_miss_is_not_searched_again(boards):
    _add_block(boards, "truelearn", ["1"], "nothingmatches")
    fake = FakeAnki()
    assert suggest_related(boards.service, fake.client()) == 0
    assert len(fake.calls) == 1
    fake.calls.clear()
    assert suggest_related(boards.service, fake.client()) == 0
    assert fake.calls == []


def test_newer_misses_are_reached_behind_a_full_run_of_zero_result_misses(boards, clock):
    for n in range(25):
        _add_block(boards, "truelearn", [f"z{n}"], f"zeroterm{'abcdefghijklmnopqrstuvwxy'[n]}")
        clock.set(f"2027-01-07T12:{n + 1:02d}:00-05:00")
    _add_block(boards, "uworld", ["late"], "latematch")
    fake = FakeAnki()
    fake.tag_queries[f"{PREFIX} latematch"] = [9]
    fake.notes = {9: _note(9)}

    assert suggest_related(boards.service, fake.client()) == 0
    assert suggest_related(boards.service, fake.client()) == 1


def _suggest(boards, qid="900", notes=(11, 12), takeaway="nephrotic syndrome"):
    block_id = _add_block(boards, "truelearn", [qid], takeaway)
    fake = FakeAnki()
    fake.tag_queries[f"{PREFIX} {takeaway}"] = list(notes)
    fake.notes = {n: _note(n) for n in notes}
    suggest_related(boards.service, fake.client())
    with boards.database.session() as session:
        rows = session.scalars(
            select(RelatedSuggestionModel).order_by(RelatedSuggestionModel.note_id)
        ).all()
        return block_id, [r.id for r in rows]


def _queue_items(boards):
    with boards.database.session() as session:
        return [(q.note_id, q.status) for q in session.scalars(select(AnkiQueueItemModel))]


def test_queueing_a_suggestion_creates_one_pending_item(boards):
    _, ids = _suggest(boards)

    first = boards.post(f"/api/boards/related/{ids[0]}/queue")
    again = boards.post(f"/api/boards/related/{ids[0]}/queue")

    assert first.status_code == 200 and first.json() == {"status": "queued"}
    assert again.json() == {"status": "queued"}
    assert _queue_items(boards) == [(11, "pending_approval")]
    assert sorted(s for _, s, *_ in _suggestions(boards)) == ["queued", "suggested"]


def test_queueing_a_note_already_in_the_queue_creates_nothing_new(boards):
    _, ids = _suggest(boards)
    with boards.database.session() as session:
        session.add(
            AnkiQueueItemModel(
                id="q1", note_id=11, status="synced", created_at="2027-01-07T00:00:00Z"
            )
        )

    assert boards.post(f"/api/boards/related/{ids[0]}/queue").json() == {"status": "queued"}
    assert _queue_items(boards) == [(11, "synced")]


def test_dismissed_suggestion_is_hidden(boards):
    block_id, ids = _suggest(boards)

    assert boards.post(f"/api/boards/related/{ids[0]}/dismiss").json() == {"status": "dismissed"}
    assert boards.post(f"/api/boards/related/{ids[0]}/dismiss").json() == {"status": "dismissed"}

    grouped = suggestions_for_block(boards.service, block_id)
    assert [s.note_id for rows in grouped.values() for s in rows] == [12]
    assert _queue_items(boards) == []


def test_unknown_suggestion_is_404_and_mutations_need_csrf(boards):
    assert boards.post("/api/boards/related/nope/queue").status_code == 404
    assert boards.post("/api/boards/related/nope/dismiss").status_code == 404
    boards.headers.pop("X-CSRF-Token", None)
    assert boards.post("/api/boards/related/nope/queue").status_code in (403, 404)


def test_undone_block_refuses_queue_and_dismiss_and_hides_suggestions(boards):
    block_id, ids = _suggest(boards)
    assert boards.delete(f"/api/boards/blocks/{block_id}").status_code == 200

    queued = boards.post(f"/api/boards/related/{ids[0]}/queue")
    dismissed = boards.post(f"/api/boards/related/{ids[1]}/dismiss")
    for response in (queued, dismissed):
        assert response.status_code == 409
        assert response.json()["detail"] == "This block was undone. Restore it before editing."
    assert _queue_items(boards) == []
    assert suggestions_for_block(boards.service, block_id) == {}
    assert sorted(s for _, s, *_ in _suggestions(boards)) == ["suggested", "suggested"]


def _statuses(boards):
    with boards.database.session() as session:
        rows = session.scalars(select(RelatedSuggestionModel)).all()
        return sorted((r.missed_q_id, r.note_id, r.status) for r in rows)


def _missed_ids(boards, block_id):
    items = boards.get(f"/api/boards/blocks/{block_id}/qids").json()["items"]
    return [item["id"] for item in items]


def test_a_new_takeaway_clears_open_suggestions_and_the_next_pull_searches_again(boards):
    block_id = _add_block(boards, "truelearn", ["900"], None, topic="Renal")
    (miss,) = _missed_ids(boards, block_id)
    fake = FakeAnki()
    fake.tag_queries[f"{PREFIX} renal"] = [11, 12, 13]
    fake.notes = {n: _note(n) for n in (11, 12, 13, 14)}
    assert suggest_related(boards.service, fake.client()) == 3
    assert [p["query"] for a, p in fake.calls if a == "findNotes"] == [f"{PREFIX} renal"]
    grouped = suggestions_for_block(boards.service, block_id)
    by_note = {s.note_id: s.id for s in grouped[miss]}
    boards.post(f"/api/boards/related/{by_note[11]}/queue")
    boards.post(f"/api/boards/related/{by_note[12]}/dismiss")

    # Saving the same takeaway, or another field, changes nothing.
    boards.patch(f"/api/boards/missed/{miss}", json={"system_tag": "Renal"})
    assert len(_statuses(boards)) == 3

    saved = boards.patch(f"/api/boards/missed/{miss}", json={"takeaway": "nephrotic syndrome"})
    assert saved.status_code == 200
    assert _statuses(boards) == [(miss, 11, "queued"), (miss, 12, "dismissed")]
    with boards.database.session() as session:
        assert session.get(MissedQuestionModel, miss).related_searched_at is None

    fake.calls.clear()
    fake.tag_queries[f"{PREFIX} nephrotic syndrome renal"] = [11, 12, 14]
    assert suggest_related(boards.service, fake.client()) == 1
    assert [p["query"] for a, p in fake.calls if a == "findNotes"] == [
        f"{PREFIX} nephrotic syndrome renal"
    ]
    assert _statuses(boards) == [
        (miss, 11, "queued"),
        (miss, 12, "dismissed"),
        (miss, 14, "suggested"),
    ]

    fake.calls.clear()
    boards.patch(f"/api/boards/missed/{miss}", json={"takeaway": "  nephrotic syndrome  "})
    assert suggest_related(boards.service, fake.client()) == 0
    assert fake.calls == []


def _two_misses_same_note(boards):
    block_id = _add_block(boards, "truelearn", ["1", "2"], "nephrotic syndrome")
    other_block = _add_block(boards, "uworld", ["3"], "nephrotic syndrome")
    fake = FakeAnki()
    fake.tag_queries[f"{PREFIX} nephrotic syndrome"] = [11, 12]
    fake.notes = {n: _note(n) for n in (11, 12)}
    assert suggest_related(boards.service, fake.client()) == 6
    first, second = _missed_ids(boards, block_id)
    (third,) = _missed_ids(boards, other_block)
    grouped = suggestions_for_block(boards.service, block_id)
    target = next(s.id for s in grouped[first] if s.note_id == 11)
    return block_id, (first, second, third), target


def test_queueing_a_note_under_one_miss_hides_it_under_the_blocks_other_misses(boards):
    block_id, (first, second, third), target = _two_misses_same_note(boards)

    assert boards.post(f"/api/boards/related/{target}/queue").json() == {"status": "queued"}

    grouped = suggestions_for_block(boards.service, block_id)
    assert {miss: [s.note_id for s in rows] for miss, rows in grouped.items()} == {
        first: [12],
        second: [12],
    }
    statuses = _statuses(boards)
    assert (second, 11, "queued") in statuses
    assert (third, 11, "suggested") in statuses
    assert _queue_items(boards) == [(11, "pending_approval")]


def test_dismissing_a_note_under_one_miss_hides_it_under_the_blocks_other_misses(boards):
    block_id, (first, second, third), target = _two_misses_same_note(boards)

    assert boards.post(f"/api/boards/related/{target}/dismiss").json() == {"status": "dismissed"}

    grouped = suggestions_for_block(boards.service, block_id)
    assert {miss: [s.note_id for s in rows] for miss, rows in grouped.items()} == {
        first: [12],
        second: [12],
    }
    statuses = _statuses(boards)
    assert (second, 11, "dismissed") in statuses
    assert (third, 11, "suggested") in statuses
    assert _queue_items(boards) == []


def test_queue_and_dismiss_answer_the_rows_real_status(boards):
    _, ids = _suggest(boards)

    boards.post(f"/api/boards/related/{ids[0]}/dismiss")
    assert boards.post(f"/api/boards/related/{ids[0]}/queue").json() == {"status": "dismissed"}
    boards.post(f"/api/boards/related/{ids[1]}/queue")
    assert boards.post(f"/api/boards/related/{ids[1]}/dismiss").json() == {"status": "queued"}

    assert _queue_items(boards) == [(12, "pending_approval")]
    assert sorted(s for _, s, *_ in _suggestions(boards)) == ["dismissed", "queued"]


def test_anki_pull_still_prints_its_summary_when_suggestions_fail(
    boards, monkeypatch, capsys, caplog
):
    import argparse

    from oms_hub import cli

    def explode(service, anki):
        raise RuntimeError("unexpected")

    monkeypatch.setattr(cli, "Settings", lambda: None)
    monkeypatch.setattr(cli, "_boards_service", lambda settings: boards.service)
    monkeypatch.setattr(cli, "SafeAnkiConnect", FakeAnki().client)
    monkeypatch.setattr(cli, "suggest_related", explode)
    _approved(boards, [11])

    assert cli.boards_anki_pull(argparse.Namespace()) == 0
    assert capsys.readouterr().out.strip().endswith("suggested=error")
    assert "unexpected" in caplog.text


def test_the_nightly_step_reaches_every_waiting_miss(boards):
    for n in range(25):
        _add_block(boards, "truelearn", [f"z{n}"], f"zeroterm{'abcdefghijklmnopqrstuvwxy'[n]}")
    _add_block(boards, "uworld", ["late"], "latematch")
    fake = FakeAnki()
    fake.tag_queries[f"{PREFIX} latematch"] = [9]
    fake.notes = {9: _note(9)}

    assert suggest_all_related(boards.service, fake.client()) == 1
    calls = len(fake.calls)
    assert suggest_all_related(boards.service, fake.client()) == 0
    assert len(fake.calls) == calls
