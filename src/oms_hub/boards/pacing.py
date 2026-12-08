"""Dedicated-phase pacing: a day-by-day plan from today to the exam date.

Pure functions: no database, no clock. The engine never shrinks review time to
fit a day; an over-budget day is flagged and the total shortfall is reported.
"""

import math
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, timedelta

from pydantic import BaseModel, ConfigDict

from oms_hub.boards.models import CAPACITY_FLAGS, PLAN_FLAGS

BLOCK_QS = 40
TEST_MIN_PER_Q = 1.5
DEFAULT_MINUTES = 480
HEAVY_EVENT_MINUTES = 240
WEEKLY_STAMINA_QS = 160
ENDURANCE_QS = 240
STAMINA_WEEKDAY = 5  # Saturday

_STUDY_FLAGS = ("normal", "light")
_MONTHS = (
    "January",
    "February",
    "March",
    "April",
    "May",
    "June",
    "July",
    "August",
    "September",
    "October",
    "November",
    "December",
)


@dataclass(frozen=True)
class DayOverride:
    capacity_flag: str
    available_minutes: int
    planned_questions: int
    is_stamina_day: bool


@dataclass(frozen=True)
class PacingInputs:
    today: date
    dedicated_start: date
    target_exam_date: date
    q_target_remaining: int
    review_min_per_q: float
    fixed_exam_dates: frozenset[date]
    event_flags: Mapping[date, str]
    overrides: Mapping[date, DayOverride]


class PlanDay(BaseModel):
    model_config = ConfigDict(frozen=True)

    plan_date: date
    capacity_flag: str
    available_minutes: int
    planned_questions: int
    est_q_minutes: int
    est_review_minutes: int
    carried_review_minutes: int
    is_stamina_day: bool
    has_conflict: bool
    manual_override: bool


class ConflictSummary(BaseModel):
    model_config = ConfigDict(frozen=True)

    deficit_minutes: int
    message: str


class DedicatedPlan(BaseModel):
    model_config = ConfigDict(frozen=True)

    days: list[PlanDay]
    conflict: ConflictSummary | None
    q_target_remaining: int
    planned_total: int


@dataclass
class _Day:
    plan_date: date
    flag: str
    available: int
    planned: int = 0
    stamina: bool = False
    manual: bool = False
    carried: int = 0
    review_moved: bool = False

    @property
    def engine_stamina(self) -> bool:
        return self.stamina and not self.manual


def _round(value: float) -> int:
    """Round half up (minutes are never negative)."""
    return math.floor(value + 0.5)


def _validate(inputs: PacingInputs) -> None:
    for day, flag in inputs.event_flags.items():
        if flag not in CAPACITY_FLAGS:
            raise ValueError(f"unknown event flag {flag!r} on {day.isoformat()}")
    for day, override in inputs.overrides.items():
        if override.capacity_flag not in PLAN_FLAGS:
            raise ValueError(
                f"unknown override flag {override.capacity_flag!r} on {day.isoformat()}"
            )


def _base_day(inputs: PacingInputs, day: date) -> _Day:
    """Rule 2: the day's flag and budget, in priority order."""
    override = inputs.overrides.get(day)
    if override is not None:
        return _Day(
            plan_date=day,
            flag=override.capacity_flag,
            available=override.available_minutes,
            planned=override.planned_questions,
            stamina=override.is_stamina_day,
            manual=True,
        )
    target = inputs.target_exam_date
    event = inputs.event_flags.get(day)
    if day == target:
        return _Day(day, "exam", 0)
    if day == target - timedelta(days=1):
        return _Day(day, "rest", 0)
    if day in inputs.fixed_exam_dates or event == "exam":
        return _Day(day, "exam", 0)
    if event == "heavy":
        return _Day(day, "light", HEAVY_EVENT_MINUTES)
    return _Day(day, "normal", DEFAULT_MINUTES)


def _assign_stamina(days: list[_Day], target: date) -> None:
    """Rules 3 and 4: one endurance day, then weekly Saturday stamina days."""
    window_start = target - timedelta(days=14)
    window_end = target - timedelta(days=10)
    candidates = [
        d
        for d in days
        if not d.manual and d.flag == "normal" and window_start <= d.plan_date <= window_end
    ]
    saturdays = [d for d in candidates if d.plan_date.weekday() == STAMINA_WEEKDAY]
    endurance = (saturdays or candidates)[-1] if candidates else None
    if endurance is not None:
        endurance.planned = ENDURANCE_QS
        endurance.stamina = True

    for d in days:
        if d.manual or d.flag != "normal" or d.plan_date.weekday() != STAMINA_WEEKDAY:
            continue
        if endurance is not None:
            if d is endurance or d.plan_date > endurance.plan_date:
                continue
            if (endurance.plan_date - d.plan_date).days < 7:
                continue
        d.planned = WEEKLY_STAMINA_QS
        d.stamina = True


def _carry_stamina_review(days: list[_Day], review_min_per_q: float) -> None:
    """Rule 5: an engine stamina day's review moves to the next two study days."""
    for index, d in enumerate(days):
        if not d.engine_stamina:
            continue
        targets = [later for later in days[index + 1 :] if later.flag in _STUDY_FLAGS][:2]
        if not targets:
            continue
        review = _round(d.planned * review_min_per_q)
        if len(targets) == 1:
            targets[0].carried += review
        else:
            targets[0].carried += (review + 1) // 2
            targets[1].carried += review // 2
        d.review_moved = True


def _leftover_positions(remainders: list[int], leftover: int) -> list[int]:
    """Indices that get one leftover block each.

    Largest remainder first. Within a group of days tied on remainder (in date
    order) that cannot all get one, the ``k`` blocks go to the evenly spaced
    positions ``floor((i + 0.5) * n / k)`` for ``i`` in ``0..k-1``, in exact
    integer arithmetic, so they are not all front-loaded onto the earliest dates.
    """
    picked: list[int] = []
    for remainder in sorted(set(remainders), reverse=True):
        if leftover <= 0:
            break
        group = [i for i, r in enumerate(remainders) if r == remainder]
        n = len(group)
        if leftover >= n:
            picked.extend(group)
            leftover -= n
            continue
        k = leftover
        picked.extend(group[((2 * i + 1) * n) // (2 * k)] for i in range(k))
        leftover = 0
    return picked


def _allocate_blocks(days: list[_Day], inputs: PacingInputs) -> int:
    """Rule 6: spread the remaining blocks over ``days`` (the horizon, today onward)
    by free minutes. Returns unplaced minutes."""
    override_qs = sum(d.planned for d in days if d.manual)
    stamina_qs = sum(d.planned for d in days if d.engine_stamina)
    remaining = max(0, inputs.q_target_remaining - override_qs - stamina_qs)
    blocks = math.ceil(remaining / BLOCK_QS)
    eligible = [d for d in days if not d.manual and not d.stamina and d.flag in _STUDY_FLAGS]
    free = [max(0, d.available - d.carried) for d in eligible]
    total_free = sum(free)
    if blocks == 0:
        return 0
    if total_free == 0:
        return _round(blocks * BLOCK_QS * (TEST_MIN_PER_Q + inputs.review_min_per_q))

    shares = [blocks * f for f in free]
    counts = [share // total_free for share in shares]
    leftover = blocks - sum(counts)
    for i in _leftover_positions([share % total_free for share in shares], leftover):
        counts[i] += 1
    for d, count in zip(eligible, counts, strict=True):
        d.planned = count * BLOCK_QS
    return 0


def _finish(d: _Day, review_min_per_q: float) -> PlanDay:
    """Rule 7: minutes and the conflict flag for one day."""
    est_q = _round(d.planned * TEST_MIN_PER_Q)
    own_review = 0 if d.review_moved else _round(d.planned * review_min_per_q)
    est_review = own_review + d.carried
    return PlanDay(
        plan_date=d.plan_date,
        capacity_flag=d.flag,
        available_minutes=d.available,
        planned_questions=d.planned,
        est_q_minutes=est_q,
        est_review_minutes=est_review,
        carried_review_minutes=d.carried,
        is_stamina_day=d.stamina,
        has_conflict=est_q + est_review > d.available,
        manual_override=d.manual,
    )


def _conflict(deficit: int, target: date) -> ConflictSummary | None:
    """Rule 8: the exact shortfall message, or None when everything fits."""
    if deficit <= 0:
        return None
    hours = math.ceil(deficit / 60)
    hours_text = "1 hour" if hours == 1 else f"{hours} hours"
    when = f"{_MONTHS[target.month - 1]} {target.day}"
    return ConflictSummary(
        deficit_minutes=deficit,
        message=(
            f"Short by {hours_text} before {when}: "
            "reduce target Qs, adjust review speed, or push target date"
        ),
    )


def plan(inputs: PacingInputs) -> DedicatedPlan:
    """Build the dedicated-phase plan from ``max(today, dedicated_start)`` to the exam.

    Base days, stamina days and stamina review carry are computed over the full
    span ``[dedicated_start, target]``; regular blocks go only to days from today on.
    """
    _validate(inputs)
    target = inputs.target_exam_date
    if inputs.today > target:
        return DedicatedPlan(
            days=[], conflict=None, q_target_remaining=inputs.q_target_remaining, planned_total=0
        )

    # Stamina days and their review carry are fixed over the whole dedicated span,
    # so a stamina day that has passed is not re-planned and its carried review
    # still lands on the days after it. Only today onward is allocated and shown.
    span_start = inputs.dedicated_start
    span = [
        _base_day(inputs, span_start + timedelta(days=offset))
        for offset in range((target - span_start).days + 1)
    ]
    _assign_stamina(span, target)
    _carry_stamina_review(span, inputs.review_min_per_q)
    days = [d for d in span if d.plan_date >= inputs.today]
    unplaced = _allocate_blocks(days, inputs)

    plan_days = [_finish(d, inputs.review_min_per_q) for d in days]
    over = sum(
        max(0, d.est_q_minutes + d.est_review_minutes - d.available_minutes) for d in plan_days
    )
    return DedicatedPlan(
        days=plan_days,
        conflict=_conflict(over + unplaced, target),
        q_target_remaining=inputs.q_target_remaining,
        planned_total=sum(d.planned_questions for d in plan_days),
    )
