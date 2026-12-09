"""DOSYS 790 compliance math (spec §4) and Eastern-time week resolution."""

from datetime import UTC, date, datetime

import pytest

from oms_hub.boards.clock import eastern_date, to_utc_iso
from oms_hub.boards.compliance import (
    BlockFacts,
    WeekRule,
    compute_week_compliance,
    week_for_date,
)
from oms_hub.boards.seed import PROVISIONAL_WEEKS

DURING = datetime(2027, 1, 7, 17, 0, tzinfo=UTC)
AFTER = datetime(2027, 1, 12, 17, 0, tzinfo=UTC)


def _rule(*, mode: str = "untimed", minimum: int = 40, video_completed: bool = True) -> WeekRule:
    return WeekRule(
        week_id="2027-W01",
        week_number=1,
        start_date=date(2027, 1, 5),
        end_date=date(2027, 1, 10),
        deadline_at=datetime.fromisoformat("2027-01-10T23:59:00-05:00"),
        min_questions=minimum,
        min_truelearn_pct=0.50,
        completion_pct=0.90,
        required_mode=mode,  # type: ignore[arg-type]
        video_required=True,
        video_completed=video_completed,
        rule_status="provisional",
    )


def _block(
    attempted: int,
    provider: str = "truelearn",
    *,
    correct: int | None = None,
    timing: str = "untimed",
    counts: bool = True,
    deleted: bool = False,
) -> BlockFacts:
    return BlockFacts(
        provider=provider,
        attempted=attempted,
        correct=attempted if correct is None else correct,
        timing_mode=timing,
        counts_toward_dosys=counts,
        deleted=deleted,
    )


def _rules() -> list[WeekRule]:
    return [
        WeekRule(
            week_id=week.week_id,
            week_number=week.week_number,
            start_date=week.start_date,
            end_date=week.end_date,
            deadline_at=datetime.fromisoformat(week.deadline_at),
            min_questions=week.min_questions,
            min_truelearn_pct=0.5,
            completion_pct=0.9,
            required_mode=week.required_mode,  # type: ignore[arg-type]
            video_required=True,
            video_completed=False,
            rule_status="provisional",
        )
        for week in PROVISIONAL_WEEKS
    ]


def test_ninety_percent_completion_is_the_line():
    met = compute_week_compliance(_rule(), [_block(36)], DURING)
    short = compute_week_compliance(_rule(), [_block(35)], DURING)

    assert met.completed_questions == 36
    assert met.required_questions == 40
    assert met.completion_ratio == pytest.approx(0.90)
    assert met.completion_ok
    assert met.status == "met"
    assert not short.completion_ok
    assert short.status == "in_progress"


def test_truelearn_share_needs_half():
    even = compute_week_compliance(_rule(), [_block(20), _block(20, "uworld")], DURING)
    under = compute_week_compliance(_rule(), [_block(19), _block(21, "uworld")], DURING)
    empty = compute_week_compliance(_rule(), [], DURING)

    assert even.truelearn_share == pytest.approx(0.5)
    assert even.truelearn_ok
    assert even.truelearn_questions == 20
    assert under.truelearn_share == pytest.approx(0.475)
    assert not under.truelearn_ok
    assert under.completion_ok  # UWorld counts toward the total
    assert under.status == "in_progress"
    assert empty.truelearn_share is None
    assert not empty.truelearn_ok
    assert empty.accuracy is None


def test_untimed_block_in_a_timed_week_warns():
    result = compute_week_compliance(
        _rule(mode="timed"),
        [_block(30, timing="timed"), _block(10, timing="untimed")],
        DURING,
    )

    assert result.timing_warning
    assert result.timed_questions == 30
    assert result.untimed_questions == 10
    assert result.completion_ok
    assert result.status == "in_progress"


def test_untimed_week_accepts_timed_blocks_without_warning():
    result = compute_week_compliance(_rule(), [_block(40, timing="timed")], DURING)

    assert not result.timing_warning
    assert result.status == "met"


def test_deleted_and_excluded_blocks_count_nothing():
    result = compute_week_compliance(
        _rule(),
        [_block(40, deleted=True), _block(40, counts=False), _block(4, correct=3)],
        DURING,
    )

    assert result.completed_questions == 4
    assert result.accuracy == pytest.approx(0.75)


def test_missing_video_keeps_week_unmet():
    result = compute_week_compliance(_rule(video_completed=False), [_block(40)], DURING)

    assert not result.video_ok
    assert result.status == "in_progress"


def test_past_deadline_keeps_its_real_deficit():
    result = compute_week_compliance(_rule(), [_block(30)], AFTER)

    assert result.status == "deficit"
    assert result.completed_questions == 30


def test_week_before_its_start_is_upcoming():
    result = compute_week_compliance(_rule(), [], datetime(2027, 1, 5, 4, 0, tzinfo=UTC))

    assert result.status == "upcoming"


def test_deadline_is_sunday_2359_eastern():
    just_before = datetime(2027, 1, 11, 4, 58, tzinfo=UTC)  # Sun 23:58 ET
    just_after = datetime(2027, 1, 11, 5, 0, tzinfo=UTC)  # Mon 00:00 ET

    assert compute_week_compliance(_rule(), [_block(30)], just_before).status == "in_progress"
    assert compute_week_compliance(_rule(), [_block(30)], just_after).status == "deficit"


def test_eastern_date_crosses_midnight_and_dst():
    assert eastern_date("2027-01-11T04:45:00Z") == date(2027, 1, 10)
    assert eastern_date("2027-01-11T05:15:00Z") == date(2027, 1, 11)
    assert eastern_date("2027-03-15T03:30:00Z") == date(2027, 3, 14)
    assert eastern_date("2027-03-15T04:30:00Z") == date(2027, 3, 15)


def test_to_utc_iso_refuses_naive_times():
    assert to_utc_iso(datetime.fromisoformat("2027-01-10T23:45:00-05:00")) == (
        "2027-01-11T04:45:00Z"
    )
    with pytest.raises(ValueError):
        to_utc_iso(datetime(2027, 1, 10, 23, 45))


def test_week_for_date_uses_the_seeded_ranges():
    rules = _rules()

    week = week_for_date(rules, date(2027, 1, 10))
    assert week is not None and week.week_number == 1
    week = week_for_date(rules, date(2027, 1, 11))
    assert week is not None and week.week_number == 2
    week = week_for_date(rules, date(2027, 4, 18))
    assert week is not None and week.week_number == 15
    assert week_for_date(rules, date(2027, 1, 4)) is None
    assert week_for_date(rules, date(2027, 4, 19)) is None
