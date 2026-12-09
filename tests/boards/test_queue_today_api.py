"""Capped queue approval, Today summary, settings, events and export (spec §5, Review Focus 1)."""

import csv
import io
import json
import zipfile
from datetime import date

from sqlalchemy import update

from oms_hub.boards.models import BoardsConfigModel
from oms_hub.boards.schemas import AnkingIndexRow
from tests.boards.conftest import block_payload

BOARDS_TABLES = {
    "boards_requirement_week",
    "boards_question_block",
    "boards_missed_question",
    "boards_anking_qid_index",
    "boards_anki_queue_item",
    "boards_schedule_config",
    "boards_school_event_snapshot",
    "boards_assessment",
    "boards_related_suggestion",
    "boards_dedicated_day_plan",
}


def _pending(boards, count, *, provider="truelearn", completed_at=None):
    """A block with ``count`` missed QIDs, each matching one AnKing note (one pending card)."""
    base = 1000 * (len(boards.get("/api/boards/blocks").json()["items"]) + 1)
    qids = [str(base + n) for n in range(count)]
    boards.service.upsert_anking_index(
        [
            AnkingIndexRow(
                provider=provider,
                raw_qid=qid,
                note_id=int(qid) * 10,
                card_preview=f"Front of {qid}",
                source_tag=f"#AK_Step1_v12::#UWorld::{qid}",
                snapshot_date=date(2027, 1, 1),
            )
            for qid in qids
        ]
    )
    overrides = {"provider": provider, "attempted": 40, "correct": 40 - count}
    if completed_at:
        overrides["completed_at"] = completed_at
    block_id = boards.post("/api/boards/blocks", json=block_payload(**overrides)).json()["block"][
        "id"
    ]
    boards.post(
        f"/api/boards/blocks/{block_id}/qids", json={"provider": provider, "raw_qids": qids}
    )
    return block_id


def _ids(boards):
    return [
        item["id"]
        for group in boards.get("/api/boards/queue").json()["groups"]
        for item in group["items"]
    ]


def _approve(boards, approve=(), skip=()):
    return boards.post(
        "/api/boards/queue/approve", json={"approve_ids": list(approve), "skip_ids": list(skip)}
    )


def _set_config(boards, key, value):
    with boards.database.session() as session:
        session.execute(
            update(BoardsConfigModel).where(BoardsConfigModel.key == key).values(value=value)
        )


def test_queue_groups_pending_cards_by_missed_question(boards):
    _pending(boards, 2)

    body = boards.get("/api/boards/queue").json()

    assert body["pending_count"] == 2
    assert body["daily_card_cap"] == 10
    assert body["remaining_today"] == 10
    assert body["approved_today_count"] == 0
    assert body["overdue_paused"] is False
    assert body["last_mac_pull_at"] == ""
    assert [group["raw_qid"] for group in body["groups"]] == ["1000", "1001"]
    card = body["groups"][0]["items"][0]
    assert card["note_id"] == 10000
    assert card["card_preview"] == "Front of 1000"
    assert body["groups"][0]["block_eastern_date"] == "2027-01-06"


def test_cap_rejects_whole_request_when_it_would_exceed(boards):
    _pending(boards, 11)
    ids = _ids(boards)
    assert _approve(boards, ids[:8]).status_code == 200

    response = _approve(boards, ids[8:11])

    assert response.status_code == 409
    assert response.json()["remaining_today"] == 2
    assert "Only 2 more cards" in response.json()["detail"]
    body = boards.get("/api/boards/queue").json()
    assert body["approved_today_count"] == 8
    assert body["pending_count"] == 3
    assert _approve(boards, ids[8:10], skip=ids[10:]).status_code == 200
    after = boards.get("/api/boards/queue").json()
    assert (after["approved_today_count"], after["pending_count"]) == (10, 0)
    assert after["approved_waiting_count"] == 10


def test_cap_resets_at_eastern_midnight(boards, clock):
    _pending(boards, 12)
    ids = _ids(boards)
    clock.set("2027-01-07T23:30:00-05:00")
    assert _approve(boards, ids[:10]).status_code == 200
    assert _approve(boards, ids[10:11]).status_code == 409

    clock.set("2027-01-08T00:30:00-05:00")

    assert boards.get("/api/boards/queue").json()["approved_today_count"] == 0
    assert _approve(boards, ids[10:12]).status_code == 200


def test_skipping_never_counts_against_the_cap(boards):
    _pending(boards, 3)
    ids = _ids(boards)

    assert _approve(boards, skip=ids).status_code == 200
    body = boards.get("/api/boards/queue").json()
    assert (body["pending_count"], body["approved_today_count"]) == (0, 0)


def test_already_handled_or_unknown_items_are_refused(boards):
    _pending(boards, 2)
    ids = _ids(boards)
    _approve(boards, ids[:1])

    assert _approve(boards, ids[:1]).status_code == 409
    assert _approve(boards, ["nope"]).status_code == 404
    assert _approve(boards, ids[1:], skip=ids[1:]).status_code == 422


def test_undone_block_hides_its_pending_cards(boards):
    block_id = _pending(boards, 2)
    boards.delete(f"/api/boards/blocks/{block_id}")

    assert boards.get("/api/boards/queue").json()["pending_count"] == 0
    assert boards.get("/api/boards/today").json()["queue_summary"]["pending"] == 0

    boards.post(f"/api/boards/blocks/{block_id}/restore")
    assert boards.get("/api/boards/queue").json()["pending_count"] == 2


def test_overdue_paused_when_last_count_meets_threshold(boards):
    _set_config(boards, "last_mac_overdue_count", "50")
    assert boards.get("/api/boards/queue").json()["overdue_paused"] is True

    _set_config(boards, "last_mac_overdue_count", "49")
    assert boards.get("/api/boards/queue").json()["overdue_paused"] is False


def test_today_countdowns_and_current_week(boards, clock):
    clock.set("2027-01-07T21:00:00-05:00")  # 02:00Z Jan 8, still Jan 7 in Eastern time
    boards.post("/api/boards/blocks", json=block_payload(attempted=30, correct=20))

    body = boards.get("/api/boards/today").json()

    today = date(2027, 1, 7)
    assert body["today"] == "2027-01-07"
    assert body["countdowns"]["comsa1"] == {
        "date": "2027-05-24",
        "days": (date(2027, 5, 24) - today).days,
        "name": "Benchmark COMSAE #1",
    }
    assert body["countdowns"]["target_exam"]["days"] == (date(2027, 6, 5) - today).days
    assert body["current_week"]["week_id"] == "2027-W01"
    assert body["current_week"]["completed_questions"] == 30
    assert body["next_block_hint"] == {"remaining_questions": 10, "required_mode": "untimed"}
    assert body["today_capacity"] == "normal"
    assert body["next_exam"] is None
    assert body["queue_summary"] == {
        "pending": 0,
        "approved_today": 0,
        "cap": 10,
        "overdue_paused": False,
        "last_mac_pull_at": "",
    }


def test_today_outside_dosys_has_no_current_week(boards, clock):
    clock.set("2026-12-20T12:00:00-05:00")

    body = boards.get("/api/boards/today").json()

    assert body["current_week"] is None
    assert body["next_block_hint"] is None


def test_today_capacity_uses_manual_event(boards):
    boards.post(
        "/api/boards/events",
        json={"title": "Anatomy lab", "event_date": "2027-01-07", "capacity_flag": "light"},
    )
    boards.post(
        "/api/boards/events",
        json={"title": "Renal exam", "event_date": "2027-01-07", "capacity_flag": "exam"},
    )
    boards.post(
        "/api/boards/events",
        json={"title": "Cardio exam", "event_date": "2027-01-21", "capacity_flag": "exam"},
    )
    boards.post(
        "/api/boards/events",
        json={"title": "Old exam", "event_date": "2027-01-02", "capacity_flag": "exam"},
    )

    body = boards.get("/api/boards/today").json()

    assert body["today_capacity"] == "exam"
    assert body["next_exam"]["title"] == "Renal exam"
    assert body["next_exam"]["days"] == 0


def test_events_crud(boards):
    created = boards.post(
        "/api/boards/events", json={"title": "  GI exam ", "event_date": "2027-02-01"}
    )
    assert created.status_code == 201
    event = created.json()
    assert event["external_id"].startswith("manual:")
    assert (event["title"], event["capacity_flag"], event["days"]) == ("GI exam", "heavy", 25)
    url = f"/api/boards/events/{event['external_id']}"

    patched = boards.patch(url, json={"capacity_flag": "exam", "event_date": "2027-02-02"})
    assert patched.json()["capacity_flag"] == "exam"
    assert patched.json()["event_date"] == "2027-02-02"
    assert boards.patch(url, json={"capacity_flag": "huge"}).status_code == 422
    assert (
        boards.post(
            "/api/boards/events", json={"title": " ", "event_date": "2027-02-01"}
        ).status_code
        == 422
    )
    assert [e["title"] for e in boards.get("/api/boards/events").json()["events"]] == ["GI exam"]

    assert boards.delete(url).status_code == 204
    assert boards.get("/api/boards/events").json()["events"] == []
    assert boards.delete(url).status_code == 404


def test_settings_patch_validates_ranges(boards):
    assert boards.get("/api/boards/settings").json() == {
        "target_exam_date": "2027-06-05",
        "daily_card_cap": 10,
        "overdue_pause_threshold": 50,
        "last_mac_pull_at": "",
        "last_mac_overdue_count": 0,
        "booked_exam_date": None,
    }

    saved = boards.patch(
        "/api/boards/settings", json={"daily_card_cap": 5, "target_exam_date": "2027-06-12"}
    )
    assert saved.status_code == 200
    assert saved.json()["daily_card_cap"] == 5
    assert saved.json()["target_exam_date"] == "2027-06-12"
    for bad in (
        {"daily_card_cap": 101},
        {"daily_card_cap": -1},
        {"overdue_pause_threshold": 10001},
        {"target_exam_date": "June"},
        {"last_mac_pull_at": "2027-01-01T00:00:00Z"},
        {"daily_card_cap": None},
    ):
        assert boards.patch("/api/boards/settings", json=bad).status_code == 422, bad
    assert boards.get("/api/boards/queue").json()["daily_card_cap"] == 5


def test_export_json_contains_every_boards_table(boards):
    _pending(boards, 1)

    response = boards.get("/api/boards/export", params={"format": "json"})

    assert response.status_code == 200
    assert (
        response.headers["content-disposition"]
        == 'attachment; filename="study-hub-boards-20270107.json"'
    )
    tables = json.loads(response.content)
    assert set(tables) == BOARDS_TABLES
    assert len(tables["boards_requirement_week"]) == 15
    assert len(tables["boards_question_block"]) == 1
    assert tables["boards_missed_question"][0]["raw_qid"] == "1000"


def test_export_csv_zip_has_one_file_per_table(boards):
    _pending(boards, 1)

    response = boards.get("/api/boards/export", params={"format": "csv"})

    assert response.headers["content-type"] == "application/zip"
    assert response.headers["content-disposition"].endswith('study-hub-boards-20270107.zip"')
    with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
        assert set(archive.namelist()) == {f"{table}.csv" for table in BOARDS_TABLES}
        events = archive.read("boards_school_event_snapshot.csv").decode()
        weeks = archive.read("boards_requirement_week.csv").decode().splitlines()
    assert events.startswith("external_id,source,title")
    assert len(weeks) == 16
    assert boards.get("/api/boards/export", params={"format": "xml"}).status_code == 422


def test_export_csv_neutralizes_formula_cells(boards):
    titles = [
        '=HYPERLINK("https://evil.example/x","click")',
        "+1+1",
        "-2",
        "@SUM(A1)",
        "Renal exam",
    ]
    for title in titles:
        boards.post(
            "/api/boards/events",
            json={"title": title, "event_date": "2027-01-12", "capacity_flag": "exam"},
        )

    response = boards.get("/api/boards/export", params={"format": "csv"})
    with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
        text = archive.read("boards_school_event_snapshot.csv").decode()
    exported = sorted(row["title"] for row in csv.DictReader(io.StringIO(text)))
    assert exported == sorted(
        [
            "'=HYPERLINK(\"https://evil.example/x\",\"click\")",
            "'+1+1",
            "'-2",
            "'@SUM(A1)",
            "Renal exam",
        ]
    )
    # Only the CSV path is changed: JSON keeps the raw titles.
    tables = boards.get("/api/boards/export", params={"format": "json"}).json()
    assert sorted(row["title"] for row in tables["boards_school_event_snapshot"]) == sorted(titles)


def _assessment(boards, name):
    rows = boards.get("/api/boards/assessments").json()["assessments"]
    return next(row for row in rows if row["name"] == name)


def test_comsae_countdown_and_plan_share_the_assessment_date(boards):
    benchmark = _assessment(boards, "Benchmark COMSAE #1")
    moved = boards.patch(
        f"/api/boards/assessments/{benchmark['id']}", json={"exam_date": "2027-05-25"}
    )
    assert moved.status_code == 200

    assert boards.get("/api/boards/today").json()["countdowns"]["comsa1"]["date"] == "2027-05-25"
    days = {day["plan_date"]: day for day in boards.get("/api/boards/plan").json()["days"]}
    assert days["2027-05-25"]["capacity_flag"] == "exam"
    assert days["2027-05-24"]["capacity_flag"] != "exam"
    # The old separate setting is gone, so the two dates cannot drift apart.
    assert "comsa1_date" not in boards.get("/api/boards/settings").json()
    assert (
        boards.patch("/api/boards/settings", json={"comsa1_date": "2027-05-30"}).status_code == 422
    )


def test_comsae_countdown_hidden_once_no_comsae_is_pending(boards):
    benchmark = _assessment(boards, "Benchmark COMSAE #1")
    cleared = boards.patch(
        f"/api/boards/assessments/{benchmark['id']}",
        json={"clearance_status": "cleared", "confirm_school_authorization": True},
    )
    assert cleared.status_code == 200
    countdowns = boards.get("/api/boards/today").json()["countdowns"]
    assert "comsa1" not in countdowns
    assert "target_exam" in countdowns
    assert boards.get("/boards").status_code == 200


def test_booked_exam_date_can_be_cleared(boards):
    assert boards.patch("/api/boards/settings", json={"booked_exam_date": "2027-06-10"}).json()[
        "booked_exam_date"
    ] == "2027-06-10"
    cleared = boards.patch("/api/boards/settings", json={"booked_exam_date": None})
    assert cleared.status_code == 200
    assert cleared.json()["booked_exam_date"] is None
    banner = boards.get("/api/boards/assessments/banner").json()
    assert banner["booked_exam_date"] is None
    # Every other setting still refuses an empty value.
    assert boards.patch("/api/boards/settings", json={"daily_card_cap": None}).status_code == 422
