"""Dedicated-phase pacing engine: pure day-by-day plan from today to the exam."""

from collections.abc import Mapping
from datetime import date

import pytest

from oms_hub.boards.pacing import DayOverride, DedicatedPlan, PacingInputs, PlanDay, plan

JUN1 = date(2027, 6, 1)
JUN2 = date(2027, 6, 2)
JUN3 = date(2027, 6, 3)
JUN4 = date(2027, 6, 4)
JUN5 = date(2027, 6, 5)


def _plan(
    q: int,
    *,
    today: date = JUN1,
    review_min_per_q: float = 3.0,
    fixed: frozenset[date] = frozenset(),
    events: Mapping[date, str] | None = None,
    overrides: Mapping[date, DayOverride] | None = None,
) -> DedicatedPlan:
    return plan(
        PacingInputs(
            today=today,
            dedicated_start=date(2027, 4, 13),
            target_exam_date=JUN5,
            q_target_remaining=q,
            review_min_per_q=review_min_per_q,
            fixed_exam_dates=fixed,
            event_flags=events or {},
            overrides=overrides or {},
        )
    )


def _days(result: DedicatedPlan) -> dict[date, PlanDay]:
    return {day.plan_date: day for day in result.days}


def test_short_horizon_spreads_blocks_evenly() -> None:
    result = _plan(240)

    shape = [(d.plan_date, d.capacity_flag, d.planned_questions) for d in result.days]
    assert shape == [
        (JUN1, "normal", 80),
        (JUN2, "normal", 80),
        (JUN3, "normal", 80),
        (JUN4, "rest", 0),
        (JUN5, "exam", 0),
    ]
    first = result.days[0]
    assert first.est_q_minutes == 120
    assert first.est_review_minutes == 240
    assert result.conflict is None
    assert result.planned_total == 240
    assert result.q_target_remaining == 240


def test_largest_remainder_goes_to_earlier_days() -> None:
    result = _plan(200)

    assert [d.planned_questions for d in result.days[:3]] == [80, 80, 40]


def test_over_budget_flags_days_and_reports_deficit() -> None:
    result = _plan(1000)

    first_three = result.days[:3]
    assert [d.planned_questions for d in first_three] == [360, 320, 320]
    assert all(d.has_conflict for d in first_three)
    assert result.conflict is not None
    assert result.conflict.deficit_minutes == 3060
    assert result.conflict.message == (
        "Short by 51 hours before June 5: "
        "reduce target Qs, adjust review speed, or push target date"
    )


def test_override_with_small_budget_is_a_conflict_not_compressed() -> None:
    result = _plan(240, overrides={JUN2: DayOverride("normal", 120, 80, False)})

    days = _days(result)
    assert days[JUN1].planned_questions == 80
    assert days[JUN3].planned_questions == 80
    jun2 = days[JUN2]
    assert jun2.planned_questions == 80
    assert jun2.est_review_minutes == 240
    assert jun2.has_conflict
    assert jun2.manual_override
    assert result.conflict is not None
    assert result.conflict.message.startswith("Short by 4 hours")


def test_override_beats_rest_day() -> None:
    result = _plan(240, overrides={JUN4: DayOverride("normal", 480, 40, False)})

    jun4 = _days(result)[JUN4]
    assert jun4.capacity_flag == "normal"
    assert jun4.planned_questions == 40
    assert jun4.manual_override


def test_events_make_exam_and_light_days() -> None:
    result = _plan(240, events={JUN2: "exam", JUN3: "heavy"})

    days = _days(result)
    assert days[JUN2].capacity_flag == "exam"
    assert days[JUN2].planned_questions == 0
    assert days[JUN3].capacity_flag == "light"
    assert days[JUN3].available_minutes == 240
    assert days[JUN3].planned_questions == 80
    assert days[JUN1].planned_questions == 160
    assert result.conflict is not None
    assert result.conflict.deficit_minutes == 360


def test_fixed_comsae_days_and_stamina_schedule() -> None:
    apr26 = date(2027, 4, 26)
    may24 = date(2027, 5, 24)
    result = _plan(1600, today=date(2027, 4, 24), fixed=frozenset({apr26, may24}))

    days = _days(result)
    for exam_day in (apr26, may24):
        assert days[exam_day].capacity_flag == "exam"
        assert days[exam_day].planned_questions == 0
    stamina = {d.plan_date: d.planned_questions for d in result.days if d.is_stamina_day}
    assert stamina == {
        date(2027, 4, 24): 160,
        date(2027, 5, 1): 160,
        date(2027, 5, 8): 160,
        date(2027, 5, 15): 160,
        date(2027, 5, 22): 240,
    }
    assert days[date(2027, 4, 25)].carried_review_minutes == 240
    assert days[date(2027, 4, 27)].carried_review_minutes == 240
    assert days[date(2027, 5, 23)].carried_review_minutes == 360
    assert days[date(2027, 5, 25)].carried_review_minutes == 360
    assert days[date(2027, 4, 24)].est_review_minutes == 0


def test_review_speed_changes_review_minutes() -> None:
    result = _plan(240, review_min_per_q=2.0)

    assert result.days[0].est_review_minutes == 160


def test_after_target_plan_is_empty() -> None:
    result = _plan(240, today=date(2027, 6, 6))

    assert result.days == []
    assert result.conflict is None


def test_no_room_reports_unplaced_minutes() -> None:
    result = _plan(40, today=JUN4)

    assert all(d.planned_questions == 0 for d in result.days)
    assert result.conflict is not None
    assert result.conflict.deficit_minutes == 180
    assert result.conflict.message.startswith("Short by 3 hours")


@pytest.mark.parametrize(
    ("events", "overrides"),
    [
        ({JUN2: "rest"}, None),
        (None, {JUN2: DayOverride("bogus", 480, 40, False)}),
    ],
)
def test_unknown_flags_are_refused(
    events: Mapping[date, str] | None, overrides: Mapping[date, DayOverride] | None
) -> None:
    with pytest.raises(ValueError, match="flag"):
        _plan(240, events=events, overrides=overrides)
