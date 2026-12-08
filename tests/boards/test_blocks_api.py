"""Block ledger API: idempotent saves, soft delete, live compliance (spec §5, Review Focus 2, 5)."""

import uuid

from tests.boards.conftest import block_payload

BLOCK_ID = "6f1c1f0e-8f5b-4c62-9a55-0d6c0b8f0c11"


def _save(client, **overrides):
    return client.post("/api/boards/blocks", json=block_payload(**overrides))


def test_save_block_returns_block_and_updated_week(boards):
    response = _save(boards, id=BLOCK_ID)

    assert response.status_code == 201
    body = response.json()
    assert body["created"] is True
    assert body["warnings"] == []
    assert body["block"]["id"] == BLOCK_ID
    assert body["block"]["completed_at"] == "2027-01-06T15:00:00Z"
    assert body["block"]["eastern_date"] == "2027-01-06"
    assert body["block"]["week_id"] == "2027-W01"
    assert body["block"]["review_status"] == "not_reviewed"
    assert body["block"]["counts_toward_dosys"] is True
    week = body["week"]
    assert week["week_id"] == "2027-W01"
    assert week["completed_questions"] == 40
    assert week["remaining_questions"] == 0
    assert week["completion_ok"] is True
    assert week["truelearn_share"] == 1.0
    assert week["rule_status"] == "provisional"
    assert week["status"] == "in_progress"  # weekly video not yet ticked


def test_save_without_id_generates_one(boards):
    body = _save(boards).json()

    assert uuid.UUID(body["block"]["id"]).version == 4


def test_replaying_same_uuid_and_payload_does_not_double_count(boards):
    first = _save(boards, id=BLOCK_ID)
    second = _save(boards, id=BLOCK_ID)

    assert first.status_code == 201
    assert second.status_code == 200
    assert second.json()["created"] is False
    assert second.json()["week"]["completed_questions"] == 40
    assert boards.get("/api/boards/blocks").json()["total"] == 1


def test_replaying_uuid_with_different_payload_is_409(boards):
    _save(boards, id=BLOCK_ID)

    response = _save(boards, id=BLOCK_ID, correct=30)

    assert response.status_code == 409
    assert boards.get("/api/boards/blocks").json()["items"][0]["correct"] == 31


def test_replay_after_an_edit_is_409_not_an_overwrite(boards):
    _save(boards, id=BLOCK_ID)
    boards.patch(f"/api/boards/blocks/{BLOCK_ID}", json={"review_status": "reviewed"})

    response = _save(boards, id=BLOCK_ID)

    assert response.status_code == 409
    assert boards.get("/api/boards/blocks").json()["items"][0]["review_status"] == "reviewed"


def test_late_sunday_night_belongs_to_that_sunday_week(boards):
    sunday = _save(boards, completed_at="2027-01-10T23:45:00-05:00").json()
    monday = _save(boards, completed_at="2027-01-11T00:15:00-05:00").json()

    assert sunday["block"]["completed_at"] == "2027-01-11T04:45:00Z"
    assert sunday["block"]["week_id"] == "2027-W01"
    assert monday["block"]["week_id"] == "2027-W02"


def test_block_outside_dosys_window_has_null_week(boards):
    response = _save(boards, completed_at="2027-04-20T09:00:00-04:00")

    assert response.status_code == 201
    assert response.json()["block"]["week_id"] is None
    assert response.json()["week"] is None


def test_client_week_id_mismatch_is_422(boards):
    assert _save(boards, week_id="2027-W02").status_code == 422
    assert _save(boards, week_id="2027-W01").status_code == 201


def test_correct_above_attempted_is_422(boards):
    assert _save(boards, attempted=10, correct=11).status_code == 422
    assert _save(boards, attempted=0, correct=0).status_code == 422
    assert _save(boards, attempted=501, correct=0).status_code == 422
    assert _save(boards, provider="kaplan").status_code == 422
    assert _save(boards, completed_at="2027-01-06T10:00:00").status_code == 422
    assert _save(boards, stem="copied question text").status_code == 422
    assert boards.get("/api/boards/blocks").json()["total"] == 0


def test_delete_then_restore_recomputes_compliance(boards):
    _save(boards, id=BLOCK_ID)

    deleted = boards.delete(f"/api/boards/blocks/{BLOCK_ID}")
    assert deleted.status_code == 200
    assert deleted.json()["week"]["completed_questions"] == 0
    assert boards.get("/api/boards/blocks").json()["total"] == 0
    history = boards.get("/api/boards/blocks", params={"include_deleted": "true"}).json()
    assert history["items"][0]["deleted_at"] is not None
    assert boards.patch(f"/api/boards/blocks/{BLOCK_ID}", json={"correct": 1}).status_code == 409

    restored = boards.post(f"/api/boards/blocks/{BLOCK_ID}/restore")
    assert restored.status_code == 200
    assert restored.json()["week"]["completed_questions"] == 40
    assert restored.json()["block"]["deleted_at"] is None


def test_patch_moves_block_between_weeks_and_validates(boards):
    _save(boards, id=BLOCK_ID)

    moved = boards.patch(
        f"/api/boards/blocks/{BLOCK_ID}", json={"completed_at": "2027-01-12T08:00:00-05:00"}
    )
    assert moved.status_code == 200
    assert moved.json()["block"]["week_id"] == "2027-W02"
    assert moved.json()["week"]["completed_questions"] == 40
    week1 = boards.get("/api/boards/weeks").json()["weeks"][0]
    assert week1["completed_questions"] == 0

    assert boards.patch(f"/api/boards/blocks/{BLOCK_ID}", json={"correct": 41}).status_code == 422
    assert boards.patch(f"/api/boards/blocks/{BLOCK_ID}", json={"provider": None}).status_code == (
        422
    )
    assert boards.patch("/api/boards/blocks/nope", json={"correct": 1}).status_code == 404


def test_editing_week_minimum_recomputes_past_status(boards, clock):
    _save(boards, attempted=38, correct=30)
    boards.patch("/api/boards/weeks/2027-W01", json={"video_completed": True})
    clock.set("2027-01-12T12:00:00-05:00")
    assert boards.get("/api/boards/weeks").json()["weeks"][0]["status"] == "met"

    edited = boards.patch("/api/boards/weeks/2027-W01", json={"min_questions": 60})

    assert edited.status_code == 200
    assert edited.json()["min_questions"] == 60
    assert edited.json()["status"] == "deficit"
    assert edited.json()["completed_questions"] == 38


def test_editing_week_dates_moves_blocks_and_refuses_overlap(boards):
    _save(boards, completed_at="2027-01-11T09:00:00-05:00")  # Monday → week 2

    overlap = boards.patch("/api/boards/weeks/2027-W01", json={"end_date": "2027-01-11"})
    assert overlap.status_code == 422
    assert "overlap" in overlap.json()["detail"]

    boards.patch("/api/boards/weeks/2027-W02", json={"start_date": "2027-01-12"})
    boards.patch(
        "/api/boards/weeks/2027-W01",
        json={
            "end_date": "2027-01-11",
            "deadline_at": "2027-01-11T23:59:00-05:00",
            "rule_status": "verified",
        },
    )
    weeks = boards.get("/api/boards/weeks").json()["weeks"]
    assert weeks[0]["completed_questions"] == 40
    moved = boards.patch("/api/boards/weeks/2027-W02", json={"end_date": "2027-01-16"}).json()
    assert moved["deadline_at"] == "2027-01-16T23:59:00-05:00"
    assert weeks[0]["rule_status"] == "verified"
    assert weeks[1]["completed_questions"] == 0
    assert boards.patch("/api/boards/weeks/2027-W99", json={"min_questions": 5}).status_code == 404


def test_mutations_require_csrf(boards):
    token = boards.headers.pop("X-CSRF-Token")

    assert _save(boards).status_code == 403
    assert boards.patch(
        "/api/boards/weeks/2027-W01", json={"video_completed": True}
    ).status_code == (403)
    assert boards.get("/api/boards/blocks").status_code == 200

    boards.headers["X-CSRF-Token"] = token
    assert _save(boards).status_code == 201


def test_list_filters_by_week_provider_and_review_status(boards):
    _save(boards)
    _save(boards, provider="uworld", review_status="reviewed")
    _save(boards, completed_at="2027-01-12T09:00:00-05:00", review_status="reviewed")

    def total(**params):
        return boards.get("/api/boards/blocks", params=params).json()["total"]

    assert total() == 3
    assert total(week_id="2027-W01") == 2
    assert total(provider="uworld") == 1
    assert total(review_status="reviewed") == 2
    assert total(week_id="2027-W01", review_status="reviewed") == 1
    page = boards.get("/api/boards/blocks", params={"limit": 1, "offset": 1}).json()
    assert len(page["items"]) == 1
    assert page["total"] == 3
    newest = boards.get("/api/boards/blocks").json()["items"][0]
    assert newest["week_id"] == "2027-W02"


def test_duplicate_external_test_id_saves_with_warning(boards):
    first = _save(boards, external_test_id="TL-123")
    second = _save(boards, external_test_id="TL-123")

    assert first.json()["warnings"] == []
    assert second.status_code == 201
    assert second.json()["warnings"] == ["duplicate_external_test_id"]
    assert second.json()["week"]["completed_questions"] == 80


def test_amboss_block_counts_toward_the_week_but_not_the_truelearn_share(boards):
    _save(boards, attempted=40, correct=31)

    body = _save(boards, provider="amboss", attempted=40, correct=30).json()

    assert body["block"]["provider"] == "amboss"
    assert body["week"]["completed_questions"] == 80
    assert body["week"]["truelearn_share"] == 0.5
    listed = boards.get("/api/boards/blocks", params={"provider": "amboss"}).json()
    assert [item["provider"] for item in listed["items"]] == ["amboss"]
