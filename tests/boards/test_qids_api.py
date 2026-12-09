"""Missed-QID paste, tagging and exact AnKing matching (spec §5, Review Focus 3)."""

import json
from datetime import date
from pathlib import Path

import pytest
from sqlalchemy import select

from oms_hub.boards.models import AnkiQueueItemModel, MissedQuestionModel
from oms_hub.boards.qids import InvalidQid, parse_qids
from oms_hub.boards.schemas import AnkingIndexRow
from tests.boards.conftest import block_payload

CASES = json.loads((Path(__file__).parents[1] / "fixtures" / "boards_qid_cases.json").read_text())[
    "cases"
]


@pytest.mark.parametrize("case", CASES, ids=lambda case: repr(case["raw"])[:30])
def test_parse_qids_cases(case):
    if "error" in case:
        with pytest.raises(InvalidQid) as caught:
            parse_qids(case["raw"])
        assert caught.value.token == case["error"]
    else:
        assert parse_qids(case["raw"]) == case["expected"]


def test_parse_qids_handles_five_hundred_ids():
    raw = ", ".join(f"{n:05d}" for n in range(500)) + "\n00000"
    qids = parse_qids(raw)
    assert len(qids) == 500
    assert qids[0] == "00000"


def _index(boards, *rows):
    boards.service.upsert_anking_index(
        [
            AnkingIndexRow(
                provider=provider,
                raw_qid=qid,
                note_id=note_id,
                card_preview=f"Card {note_id}",
                source_tag=f"#AK_Step1_v12::#COMBANK::{qid}",
                snapshot_date=date(2027, 1, 1),
            )
            for provider, qid, note_id in rows
        ]
    )


def _block(boards, **overrides):
    return boards.post("/api/boards/blocks", json=block_payload(**overrides)).json()["block"]["id"]


def _paste(boards, block_id, provider="truelearn", **body):
    return boards.post(f"/api/boards/blocks/{block_id}/qids", json={"provider": provider, **body})


def _queue_rows(boards):
    with boards.database.session() as session:
        return [
            (row.note_id, row.status, row.missed_q_id)
            for row in session.scalars(
                select(AnkiQueueItemModel).order_by(AnkiQueueItemModel.note_id)
            )
        ]


def test_ten_qids_three_matched_creates_three_pending_queue_items(boards):
    _index(
        boards, ("truelearn", "101", 9001), ("truelearn", "105", 9005), ("truelearn", "110", 9010)
    )
    _index(boards, ("uworld", "102", 9902))  # other bank, same-looking id elsewhere
    block_id = _block(boards, attempted=40, correct=30)
    qids = [str(n) for n in range(101, 111)]

    response = _paste(boards, block_id, raw_qids=qids)

    assert response.status_code == 200
    body = response.json()
    assert body["missed_count"] == 10
    assert [item["raw_qid"] for item in body["items"]] == qids
    matched = {item["raw_qid"]: item["matches"] for item in body["items"] if item["matches"]}
    assert set(matched) == {"101", "105", "110"}
    assert matched["101"][0] == {
        "note_id": 9001,
        "card_preview": "Card 9001",
        "source_tag": "#AK_Step1_v12::#COMBANK::101",
        "queued": True,
    }
    assert [(note, status) for note, status, _ in _queue_rows(boards)] == [
        (9001, "pending_approval"),
        (9005, "pending_approval"),
        (9010, "pending_approval"),
    ]
    first = body["items"][0]
    assert (first["system_tag"], first["discipline_tag"], first["is_omm"]) == (
        "Unknown",
        "Unknown",
        False,
    )


def test_raw_text_paste_is_parsed(boards):
    block_id = _block(boards, attempted=40, correct=36)

    body = _paste(boards, block_id, raw_text=" 0123, 0123\n456 ,,QID 789").json()

    assert [item["raw_qid"] for item in body["items"]] == ["0123", "456", "789"]
    assert _paste(boards, block_id, raw_text="1, 2.5").status_code == 422
    assert _paste(boards, block_id, raw_text="1", raw_qids=["1"]).status_code == 422


def test_leading_zero_qid_matches_only_exact_string(boards):
    _index(boards, ("truelearn", "0123", 7001), ("truelearn", "123", 7002))
    block_id = _block(boards, attempted=40, correct=38)

    body = _paste(boards, block_id, raw_qids=["0123"]).json()

    assert [match["note_id"] for match in body["items"][0]["matches"]] == [7001]
    assert [note for note, _, _ in _queue_rows(boards)] == [7001]


def test_repaste_does_not_duplicate_rows_or_queue_items(boards):
    _index(boards, ("truelearn", "101", 9001))
    block_id = _block(boards, attempted=40, correct=37)
    _paste(boards, block_id, raw_qids=["101", "102"])

    again = _paste(boards, block_id, raw_qids=["102", "101", "103"])

    assert again.status_code == 200
    assert [item["raw_qid"] for item in again.json()["items"]] == ["101", "102", "103"]
    assert len(_queue_rows(boards)) == 1
    listed = boards.get(f"/api/boards/blocks/{block_id}/qids").json()
    assert len(listed["items"]) == 3


def test_note_already_queued_from_another_block_is_not_requeued(boards):
    _index(boards, ("truelearn", "101", 9001), ("truelearn", "202", 9001))
    first = _block(boards, attempted=40, correct=39)
    second = _block(boards, attempted=40, correct=39)
    _paste(boards, first, raw_qids=["101"])

    body = _paste(boards, second, raw_qids=["202"]).json()

    rows = _queue_rows(boards)
    assert len(rows) == 1
    assert body["items"][0]["matches"][0]["queued"] is True


def test_unmatched_qids_are_logged_without_queue_items(boards):
    block_id = _block(boards, attempted=40, correct=30)

    body = _paste(boards, block_id, raw_qids=["555", "556"]).json()

    assert [item["matches"] for item in body["items"]] == [[], []]
    assert _queue_rows(boards) == []


def test_qids_above_miss_count_is_422(boards):
    block_id = _block(boards, attempted=40, correct=38)

    response = _paste(boards, block_id, raw_qids=["1", "2", "3"])

    assert response.status_code == 422
    assert response.json()["detail"] == "This block has 2 missed questions; 3 QIDs were pasted."
    assert boards.get(f"/api/boards/blocks/{block_id}/qids").json()["items"] == []


def test_provider_mismatch_with_block_is_422(boards):
    block_id = _block(boards, provider="uworld", attempted=40, correct=30)

    response = _paste(boards, block_id, provider="truelearn", raw_qids=["1"])

    assert response.status_code == 422
    assert "UWorld" in response.json()["detail"]


def test_paste_on_undone_block_is_409_and_unknown_block_404(boards):
    block_id = _block(boards, attempted=40, correct=30)
    boards.delete(f"/api/boards/blocks/{block_id}")

    assert _paste(boards, block_id, raw_qids=["1"]).status_code == 409
    assert _paste(boards, "missing", raw_qids=["1"]).status_code == 404


def test_tag_missed_validates_enums_and_takeaway_length(boards):
    block_id = _block(boards, attempted=40, correct=30)
    missed_id = _paste(boards, block_id, raw_qids=["1"]).json()["items"][0]["id"]
    url = f"/api/boards/missed/{missed_id}"

    tagged = boards.patch(
        url,
        json={
            "system_tag": "Cardio",
            "discipline_tag": "Pharm",
            "is_omm": True,
            "error_type": "reasoning",
            "error_subtype": "premature_closure",
            "takeaway": "  Beta blockers before nitrates in cocaine chest pain? No.  ",
        },
    )

    assert tagged.status_code == 200
    body = tagged.json()
    assert (body["system_tag"], body["discipline_tag"], body["is_omm"]) == ("Cardio", "Pharm", True)
    assert body["error_type"] == "reasoning"
    assert body["takeaway"] == "Beta blockers before nitrates in cocaine chest pain? No."
    assert boards.patch(url, json={"takeaway": "x" * 220}).status_code == 200
    assert boards.patch(url, json={"takeaway": "x" * 221}).status_code == 422
    assert boards.patch(url, json={"system_tag": "Spleen"}).status_code == 422
    assert boards.patch(url, json={"error_type": "careless"}).status_code == 422
    assert boards.patch(url, json={"system_tag": None}).status_code == 422
    assert boards.patch(url, json={"stem": "question text"}).status_code == 422
    cleared = boards.patch(url, json={"error_type": None, "takeaway": ""})
    assert cleared.json()["error_type"] is None
    assert cleared.json()["takeaway"] is None
    assert boards.patch("/api/boards/missed/nope", json={"is_omm": False}).status_code == 404


def test_deleting_a_block_keeps_its_qids_for_restore(boards):
    block_id = _block(boards, attempted=40, correct=30)
    _paste(boards, block_id, raw_qids=["1", "2"])
    boards.delete(f"/api/boards/blocks/{block_id}")
    boards.post(f"/api/boards/blocks/{block_id}/restore")

    with boards.database.session() as session:
        assert len(session.scalars(select(MissedQuestionModel)).all()) == 2


def test_provider_cannot_change_once_qids_are_logged(boards):
    block_id = _block(boards, attempted=40, correct=38)
    _paste(boards, block_id, raw_qids=["101"])

    response = boards.patch(f"/api/boards/blocks/{block_id}", json={"provider": "uworld"})

    assert response.status_code == 422
    assert "missed QIDs" in response.json()["detail"]
    assert boards.get(f"/api/boards/blocks/{block_id}/qids").json()["items"][0]["raw_qid"] == "101"
    other = _block(boards, attempted=40, correct=38)
    changed = boards.patch(f"/api/boards/blocks/{other}", json={"provider": "uworld"})
    assert changed.status_code == 200


def test_lookup_again_queues_a_match_added_after_the_qid_was_logged(boards):
    block_id = _block(boards, attempted=40, correct=38)
    _paste(boards, block_id, raw_qids=["101"])
    assert _queue_rows(boards) == []
    _index(boards, ("truelearn", "101", 9001))

    again = _paste(boards, block_id, raw_qids=["101"])

    assert again.status_code == 200
    assert [note for note, status, _ in _queue_rows(boards)] == [9001]
    assert again.json()["items"][0]["matches"][0]["queued"] is True
    _paste(boards, block_id, raw_qids=["101"])
    assert len(_queue_rows(boards)) == 1


def test_amboss_qids_are_logged_without_anking_matches(boards):
    _index(boards, ("truelearn", "kQ1aBc", 9001))
    block_id = _block(boards, provider="amboss", attempted=40, correct=38)

    response = _paste(boards, block_id, provider="amboss", raw_qids=["kQ1aBc", "zZ9yXw"])

    assert response.status_code == 200
    assert [item["raw_qid"] for item in response.json()["items"]] == ["kQ1aBc", "zZ9yXw"]
    assert [item["matches"] for item in response.json()["items"]] == [[], []]
    assert _queue_rows(boards) == []


def test_tag_missed_sets_and_clears_blueprint_overrides(boards):
    block_id = _block(boards, attempted=40, correct=30)
    missed_id = _paste(boards, block_id, raw_qids=["1"]).json()["items"][0]["id"]
    url = f"/api/boards/missed/{missed_id}"

    tagged = boards.patch(url, json={"dim1_competency": "patient_care", "dim2_presentation": "msk"})

    assert tagged.status_code == 200
    assert (tagged.json()["dim1_competency"], tagged.json()["dim2_presentation"]) == (
        "patient_care",
        "msk",
    )
    kept = boards.patch(url, json={"system_tag": "Cardio"}).json()
    assert (kept["dim1_competency"], kept["dim2_presentation"]) == ("patient_care", "msk")
    cleared = boards.patch(url, json={"dim1_competency": None, "dim2_presentation": None})
    assert (cleared.json()["dim1_competency"], cleared.json()["dim2_presentation"]) == (None, None)
    assert boards.patch(url, json={"dim1_competency": "msk"}).status_code == 422
    assert boards.patch(url, json={"dim2_presentation": "opp_omt"}).status_code == 422
    assert boards.patch(url, json={"dim2_presentation": "cardio"}).status_code == 422
