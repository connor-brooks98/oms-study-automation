"""DOSYS 790 compliance (spec §4), computed from block rows on every request.

Pure functions: no database, no clock. Nothing planned or unfinished counts,
and a past week keeps its real deficit.
"""

import math
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime
from typing import Literal

from oms_hub.boards.clock import EASTERN

TimingMode = Literal["timed", "untimed"]
WeekStatus = Literal["upcoming", "in_progress", "met", "deficit"]
_TOLERANCE = 1e-9


@dataclass(frozen=True)
class WeekRule:
    week_id: str
    week_number: int
    start_date: date
    end_date: date
    deadline_at: datetime
    min_questions: int
    min_truelearn_pct: float
    completion_pct: float
    required_mode: TimingMode
    video_required: bool
    video_completed: bool
    rule_status: str


@dataclass(frozen=True)
class BlockFacts:
    provider: str
    attempted: int
    correct: int
    timing_mode: str
    counts_toward_dosys: bool
    deleted: bool


@dataclass(frozen=True)
class WeekCompliance:
    completed_questions: int
    required_questions: int
    completion_ratio: float
    completion_ok: bool
    truelearn_questions: int
    truelearn_share: float | None
    truelearn_ok: bool
    timed_questions: int
    untimed_questions: int
    timing_warning: bool
    video_ok: bool
    accuracy: float | None
    status: WeekStatus


def compute_week_compliance(
    rule: WeekRule, blocks: Sequence[BlockFacts], now: datetime
) -> WeekCompliance:
    counted = [block for block in blocks if block.counts_toward_dosys and not block.deleted]
    completed = sum(block.attempted for block in counted)
    correct = sum(block.correct for block in counted)
    truelearn = sum(block.attempted for block in counted if block.provider == "truelearn")
    timed = sum(block.attempted for block in counted if block.timing_mode == "timed")
    untimed = completed - timed

    needed = math.ceil(rule.min_questions * rule.completion_pct - _TOLERANCE)
    completion_ok = completed >= needed
    share = truelearn / completed if completed else None
    truelearn_ok = share is not None and share >= rule.min_truelearn_pct - _TOLERANCE
    timing_warning = rule.required_mode == "timed" and untimed > 0
    video_ok = rule.video_completed or not rule.video_required

    status: WeekStatus
    if now.astimezone(EASTERN).date() < rule.start_date:
        status = "upcoming"
    elif completion_ok and truelearn_ok and video_ok and not timing_warning:
        status = "met"
    elif now > rule.deadline_at:
        status = "deficit"
    else:
        status = "in_progress"

    return WeekCompliance(
        completed_questions=completed,
        required_questions=rule.min_questions,
        completion_ratio=completed / rule.min_questions,
        completion_ok=completion_ok,
        truelearn_questions=truelearn,
        truelearn_share=share,
        truelearn_ok=truelearn_ok,
        timed_questions=timed,
        untimed_questions=untimed,
        timing_warning=timing_warning,
        video_ok=video_ok,
        accuracy=correct / completed if completed else None,
        status=status,
    )


def week_for_date(rules: Sequence[WeekRule], day: date) -> WeekRule | None:
    for rule in rules:
        if rule.start_date <= day <= rule.end_date:
            return rule
    return None
