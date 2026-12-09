"""Dedicated-phase pacing engine: pure day-by-day plan from today to the exam."""

from collections.abc import Mapping
from datetime import date, timedelta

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
    target: date = JUN5,
) -> DedicatedPlan:
    return plan(
        PacingInputs(
            today=today,
            dedicated_start=date(2027, 4, 13),
            target_exam_date=target,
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


def test_leftover_blocks_are_spread_evenly() -> None:
    # R9: 5 blocks over 3 equal days leave 2 tied leftovers; they go to evenly
    # spaced positions floor((i + 0.5) * 3 / 2) = 0 and 2.
    result = _plan(200)

    assert [d.planned_questions for d in result.days[:3]] == [80, 40, 80]


def test_over_budget_flags_days_and_reports_deficit() -> None:
    result = _plan(1000)

    first_three = result.days[:3]
    # 25 blocks over 3 equal days: 8 each, and R9 puts the one tied leftover at
    # position floor(0.5 * 3 / 1) = 1 (Jun 2). The deficit is unchanged.
    assert [d.planned_questions for d in first_three] == [320, 360, 320]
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


def _stamina(result: DedicatedPlan) -> dict[date, int]:
    return {d.plan_date: d.planned_questions for d in result.days if d.is_stamina_day}


def test_override_stamina_day_questions_count_once() -> None:
    # R1: an override stamina day's Qs are subtracted once, in the override sum.
    result = _plan(240, overrides={JUN2: DayOverride("normal", 480, 80, True)})

    days = _days(result)
    assert days[JUN2].planned_questions == 80
    assert days[JUN2].is_stamina_day
    assert days[JUN2].manual_override
    assert days[JUN1].planned_questions == 80
    assert days[JUN3].planned_questions == 80
    assert result.planned_total == 240


def test_override_stamina_day_keeps_its_own_review() -> None:
    # R2: overrides are used as-is, so their review is not carried forward.
    result = _plan(240, overrides={JUN2: DayOverride("normal", 480, 80, True)})

    days = _days(result)
    assert days[JUN2].est_review_minutes == 240
    assert days[JUN2].carried_review_minutes == 0
    assert days[JUN3].carried_review_minutes == 0


def test_engine_stamina_carry_lands_on_override_study_day() -> None:
    may15, may16, may17 = date(2027, 5, 15), date(2027, 5, 16), date(2027, 5, 17)
    result = _plan(
        600,
        today=date(2027, 5, 14),
        overrides={may16: DayOverride("light", 240, 0, False)},
    )

    days = _days(result)
    assert days[may15].is_stamina_day
    assert days[may15].est_review_minutes == 0
    assert days[may16].manual_override
    assert days[may16].carried_review_minutes == 240
    assert days[may17].carried_review_minutes == 240


def test_endurance_falls_back_to_latest_day_when_window_saturday_is_taken() -> None:
    # The only Saturday in [target - 14, target - 10] is an exam day.
    result = _plan(1000, today=date(2027, 5, 1), fixed=frozenset({date(2027, 5, 22)}))

    assert _stamina(result) == {
        date(2027, 5, 1): 160,
        date(2027, 5, 8): 160,
        date(2027, 5, 15): 160,
        date(2027, 5, 26): 240,
    }
    assert not _days(result)[date(2027, 5, 29)].is_stamina_day


def test_saturday_less_than_a_week_before_endurance_is_not_stamina() -> None:
    # Target Sunday Jun 6: the window May 23-27 has no Saturday, so endurance is
    # Thu May 27 and Sat May 22 (5 days before it) is skipped.
    result = _plan(1000, today=date(2027, 5, 1), target=date(2027, 6, 6))

    assert _stamina(result) == {
        date(2027, 5, 1): 160,
        date(2027, 5, 8): 160,
        date(2027, 5, 15): 160,
        date(2027, 5, 27): 240,
    }


def test_stamina_review_with_one_following_study_day_moves_whole() -> None:
    may22, may30 = date(2027, 5, 22), date(2027, 5, 30)
    exams = {
        may22 + timedelta(days=offset): "exam"
        for offset in range(1, 13)
        if may22 + timedelta(days=offset) != may30
    }
    result = _plan(240, today=date(2027, 5, 20), events=exams)

    days = _days(result)
    assert days[may22].planned_questions == 240
    assert days[may22].est_review_minutes == 0
    assert days[may30].carried_review_minutes == 720


def test_stamina_review_with_no_following_study_day_stays() -> None:
    may22 = date(2027, 5, 22)
    exams = {may22 + timedelta(days=offset): "exam" for offset in range(1, 13)}
    result = _plan(240, today=date(2027, 5, 20), events=exams)

    days = _days(result)
    assert days[may22].planned_questions == 240
    assert days[may22].est_review_minutes == 720
    assert days[may22].carried_review_minutes == 0
    assert days[may22].has_conflict
    assert all(d.carried_review_minutes == 0 for d in result.days)


def test_today_before_dedicated_start_plans_from_the_start() -> None:
    result = _plan(
        1600,
        today=date(2027, 1, 7),
        fixed=frozenset({date(2027, 4, 26), date(2027, 5, 24)}),
    )

    assert result.days[0].plan_date == date(2027, 4, 13)
    assert result.days[-1].plan_date == JUN5
    assert _days(result)[date(2027, 4, 17)].planned_questions == 160
    assert _days(result)[date(2027, 4, 17)].is_stamina_day
    assert result.planned_total == 1600


COMSAE = frozenset({date(2027, 4, 26), date(2027, 5, 24)})


@pytest.mark.parametrize(
    ("today", "carried"),
    [
        (date(2027, 4, 18), {date(2027, 4, 18): 240, date(2027, 4, 19): 240}),
        (date(2027, 4, 19), {date(2027, 4, 19): 240}),
        (date(2027, 4, 25), {date(2027, 4, 25): 240, date(2027, 4, 27): 240}),
        (date(2027, 4, 27), {date(2027, 4, 27): 240}),
    ],
)
def test_past_stamina_day_keeps_its_carry(today: date, carried: dict[date, int]) -> None:
    # R8: a stamina day that has passed still moves its review to the next two
    # study days, so today and tomorrow keep their carried review.
    result = _plan(1600, today=today, fixed=COMSAE)

    days = _days(result)
    for day, minutes in carried.items():
        assert days[day].carried_review_minutes == minutes
    assert result.days[0].plan_date == today


@pytest.mark.parametrize("offset", range(1, 6))
def test_passed_endurance_day_is_not_planned_again(offset: int) -> None:
    today = date(2027, 5, 22) + timedelta(days=offset)
    result = _plan(600, today=today, fixed=COMSAE)

    assert _stamina(result) == {}
    assert result.conflict is None
    days = _days(result)
    if today <= date(2027, 5, 23):
        assert days[date(2027, 5, 23)].carried_review_minutes == 360
    if today <= date(2027, 5, 25):
        assert days[date(2027, 5, 25)].carried_review_minutes == 360


@pytest.mark.parametrize("today", [date(2027, 5, 28), date(2027, 5, 29)])
def test_no_stamina_day_after_endurance_when_viewed_late(today: date) -> None:
    result = _plan(600, today=today, fixed=COMSAE)

    assert not _days(result)[date(2027, 5, 29)].is_stamina_day
    assert _stamina(result) == {}


def test_default_plan_has_regular_questions_every_week() -> None:
    # R9: with the defaults, leftover blocks are not all front-loaded, so every
    # calendar week of the dedicated phase keeps some regular question days.
    result = _plan(1600, today=date(2027, 4, 13), fixed=COMSAE)

    monday = date(2027, 4, 12)
    while monday <= date(2027, 5, 31):
        week = [
            d
            for d in result.days
            if monday <= d.plan_date < monday + timedelta(days=7) and not d.is_stamina_day
        ]
        assert any(d.planned_questions > 0 for d in week), monday
        monday += timedelta(days=7)
