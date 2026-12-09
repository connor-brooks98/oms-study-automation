"""Dedicated plan service and API (Level 1 MVP 3)."""

from sqlalchemy import text

from tests.boards.conftest import block_payload

SNAPSHOT_TABLES = (
    "boards_question_block",
    "boards_requirement_week",
    "boards_dedicated_day_plan",
)


def _snapshot(boards):
    with boards.database.engine.connect() as connection:
        return {
            table: [tuple(row) for row in connection.execute(text(f"SELECT * FROM {table}"))]
            for table in SNAPSHOT_TABLES
        }


def _plan(boards):
    response = boards.get("/api/boards/plan")
    assert response.status_code == 200
    return response.json()


def _day(plan, iso):
    return next(day for day in plan["days"] if day["plan_date"] == iso)


def test_plan_before_dedicated_starts_covers_apr13_to_target(boards):
    plan = _plan(boards)
    assert plan["days"][0]["plan_date"] == "2027-04-13"
    assert plan["days"][-1]["plan_date"] == "2027-06-05"
    assert _day(plan, "2027-04-26")["capacity_flag"] == "exam"
    assert _day(plan, "2027-05-24")["capacity_flag"] == "exam"
    assert plan["q_target_remaining"] == 1600


def test_moving_target_date_changes_only_plan_days(boards):
    for day in ("2027-01-05", "2027-01-06"):
        assert (
            boards.post(
                "/api/boards/blocks", json=block_payload(completed_at=f"{day}T10:00:00-05:00")
            ).status_code
            == 201
        )
    before = _snapshot(boards)
    response = boards.post("/api/boards/plan/recalculate", json={"target_exam_date": "2027-06-18"})
    assert response.status_code == 200
    assert response.json()["days"][-1]["plan_date"] == "2027-06-18"
    assert _snapshot(boards) == before


def test_day_override_conflict_surfaces(boards):
    url = "/api/boards/plan/day/2027-05-04"
    response = boards.patch(
        url, json={"capacity_flag": "normal", "available_minutes": 120, "planned_questions": 80}
    )
    assert response.status_code == 200
    day = _day(response.json(), "2027-05-04")
    assert day["has_conflict"] and day["manual_override"]
    assert "Short by" in response.json()["conflict"]["message"]
    deleted = boards.delete(url)
    assert deleted.status_code == 204
    assert not _day(_plan(boards), "2027-05-04")["manual_override"]


def test_remaining_counts_only_dedicated_days_before_today(boards, clock):
    clock.set("2027-04-16T12:00:00-04:00")
    for day in ("2027-04-12", "2027-04-14", "2027-04-15", "2027-04-16"):
        boards.post("/api/boards/blocks", json=block_payload(completed_at=f"{day}T10:00:00-04:00"))
    undone = boards.post(
        "/api/boards/blocks", json=block_payload(completed_at="2027-04-15T11:00:00-04:00")
    ).json()["block"]["id"]
    assert boards.delete(f"/api/boards/blocks/{undone}").status_code == 200
    assert _plan(boards)["q_target_remaining"] == 1520


def test_plan_validation(boards):
    recalc = "/api/boards/plan/recalculate"
    assert boards.post(recalc, json={}).status_code == 422
    assert boards.post(recalc, json={"review_min_per_q": 0}).status_code == 422
    body = {"capacity_flag": "normal", "available_minutes": 120, "planned_questions": 10}
    assert boards.patch("/api/boards/plan/day/2027-04-12", json=body).status_code == 422
    assert boards.delete("/api/boards/plan/day/2027-05-04").status_code == 404
    assert (
        boards.post(
            recalc, json={"dedicated_q_target": 1000}, headers={"X-CSRF-Token": ""}
        ).status_code
        == 403
    )


EXAM_BEFORE_START = "The exam date cannot be before the dedicated start."


def test_recalculate_rejects_exam_date_before_dedicated_start(boards):
    # R5
    response = boards.post("/api/boards/plan/recalculate", json={"target_exam_date": "2027-04-01"})
    assert response.status_code == 422
    assert response.json()["detail"] == EXAM_BEFORE_START
    assert boards.get("/api/boards/settings").json()["target_exam_date"] == "2027-06-05"


def test_settings_rejects_exam_date_before_dedicated_start(boards):
    # R5 applies to the settings route too, with the same message.
    response = boards.patch("/api/boards/settings", json={"target_exam_date": "2027-04-01"})
    assert response.status_code == 422
    assert response.json()["detail"] == EXAM_BEFORE_START
    assert boards.get("/api/boards/settings").json()["target_exam_date"] == "2027-06-05"

    ok = boards.patch("/api/boards/settings", json={"target_exam_date": "2027-04-13"})
    assert ok.status_code == 200


def _event(boards, external_id, day, flag, **columns):
    from oms_hub.boards.models import SchoolEventModel

    with boards.database.session() as session:
        session.add(
            SchoolEventModel(
                external_id=external_id,
                source="calendar",
                title="Event",
                event_date=day,
                capacity_flag=flag,
                manual_override=False,
                last_seen_at="2027-01-07T17:00:00Z",
                **columns,
            )
        )


def test_active_exam_event_makes_the_day_exam(boards):
    _event(boards, "e1", "2027-05-11", "exam")
    day = _day(_plan(boards), "2027-05-11")
    assert day["capacity_flag"] == "exam"
    assert day["planned_questions"] == 0


def test_dismissed_or_removed_events_do_not_affect_the_plan(boards):
    _event(boards, "e1", "2027-05-11", "exam", dismissed_at="2027-01-07T17:00:00Z")
    _event(boards, "e2", "2027-05-12", "exam", removed_at="2027-01-07T17:00:00Z")
    plan = _plan(boards)
    assert _day(plan, "2027-05-11")["capacity_flag"] == "normal"
    assert _day(plan, "2027-05-12")["capacity_flag"] == "normal"


def test_highest_flag_wins_when_events_share_a_day(boards):
    _event(boards, "e1", "2027-05-11", "heavy")
    _event(boards, "e2", "2027-05-11", "exam")
    _event(boards, "e3", "2027-05-12", "light")
    _event(boards, "e4", "2027-05-12", "heavy")
    # Descending priority: the exam is inserted first, so last-inserted-wins
    # would wrongly make this day light.
    _event(boards, "e5", "2027-05-13", "exam")
    _event(boards, "e6", "2027-05-13", "heavy")
    plan = _plan(boards)
    assert _day(plan, "2027-05-11")["capacity_flag"] == "exam"
    assert _day(plan, "2027-05-13")["capacity_flag"] == "exam"
    light_day = _day(plan, "2027-05-12")
    assert light_day["capacity_flag"] == "light"
    assert light_day["available_minutes"] == 240


def test_comsae_assessments_are_fixed_exam_days_others_are_not(boards):
    from oms_hub.boards.models import AssessmentModel

    with boards.database.session() as session:
        for name, exam_type, day in (
            ("Extra COMSAE", "comsae", "2027-05-11"),
            ("Midterm", "truelearn_midterm", "2027-05-12"),
        ):
            session.add(
                AssessmentModel(
                    id=f"id-{name}",
                    name=name,
                    exam_type=exam_type,
                    exam_date=day,
                    score_unit="comsae_3digit" if exam_type == "comsae" else "percent",
                    target_threshold=60,
                    created_at="2027-01-07T17:00:00Z",
                    updated_at="2027-01-07T17:00:00Z",
                )
            )
    plan = _plan(boards)
    assert _day(plan, "2027-05-11")["capacity_flag"] == "exam"
    assert _day(plan, "2027-05-12")["capacity_flag"] == "normal"
