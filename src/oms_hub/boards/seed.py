"""Provisional DOSYS 790 weeks, default settings and the assessment milestones.

Week 1 is Tue 2027-01-05 → Sun 2027-01-10; weeks 2–15 run Monday→Sunday. Each
deadline is that Sunday 23:59 in America/New_York. The real table replaces this
once the syllabus is published (edited on /boards/plan, which flips rows to
``verified``; rule_version ``2026-11-13-draft``).

The three assessments are the MVP 2 spec's milestones. Only the Benchmark COMSAE
can clear the owner for the exam, so the other two seed as ``not_applicable``.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from types import MappingProxyType
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.dialects.sqlite import insert

from oms_hub.boards.clock import EASTERN, to_utc_iso, utc_now
from oms_hub.boards.models import (
    BLUEPRINT_VERSION,
    AssessmentModel,
    BoardsConfigModel,
    RequirementWeekModel,
)
from oms_hub.db import Database

RULE_VERSION = "2026-11-13-draft"


@dataclass(frozen=True)
class WeekSeed:
    week_number: int
    start_date: date
    end_date: date
    min_questions: int
    required_mode: str

    @property
    def week_id(self) -> str:
        return f"2027-W{self.week_number:02d}"

    @property
    def deadline_at(self) -> str:
        return datetime.combine(self.end_date, time(23, 59), tzinfo=EASTERN).isoformat()


def _provisional_weeks() -> tuple[WeekSeed, ...]:
    weeks = [WeekSeed(1, date(2027, 1, 5), date(2027, 1, 10), 40, "untimed")]
    for number in range(2, 16):
        start = date(2027, 1, 11) + timedelta(weeks=number - 2)
        if number <= 5:
            minimum, mode = 40, "untimed"
        elif number <= 10:
            minimum, mode = 80, "timed"
        else:
            minimum, mode = 120, "timed"
        weeks.append(WeekSeed(number, start, start + timedelta(days=6), minimum, mode))
    return tuple(weeks)


PROVISIONAL_WEEKS = _provisional_weeks()

DEFAULT_CONFIG: Mapping[str, str] = MappingProxyType(
    {
        "target_exam_date": "2027-06-05",
        "comsa1_date": "2027-05-24",
        "daily_card_cap": "10",
        "overdue_pause_threshold": "50",
        "last_mac_pull_at": "",
        "last_mac_overdue_count": "0",
        "booked_exam_date": "",
        "dedicated_start_date": "2027-04-13",
        "review_min_per_q": "3.0",
        "dedicated_q_target": "1600",
        "last_calendar_sync_at": "",
    }
)


@dataclass(frozen=True)
class AssessmentSeed:
    name: str
    exam_type: str
    exam_date: date
    score_unit: str
    target_threshold: float
    clearance_status: str


DEFAULT_ASSESSMENTS = (
    AssessmentSeed(
        "TrueLearn Midterm", "truelearn_midterm", date(2027, 2, 26), "percent", 50, "not_applicable"
    ),
    AssessmentSeed(
        "Baseline COMSAE", "comsae", date(2027, 4, 26), "comsae_3digit", 400, "not_applicable"
    ),
    AssessmentSeed(
        "Benchmark COMSAE #1", "comsae", date(2027, 5, 24), "comsae_3digit", 450, "pending"
    ),
)


def seed_boards(database: Database) -> None:
    """Insert missing weeks, settings and assessments; owner edits are never overwritten.

    Assessments have no natural key, so they are seeded only into an empty table:
    a milestone the owner deleted or renamed does not come back on the next start.
    """
    stamp = to_utc_iso(utc_now())
    with database.session() as session:
        session.execute(
            insert(RequirementWeekModel)
            .values(
                [
                    {
                        "week_id": week.week_id,
                        "week_number": week.week_number,
                        "start_date": week.start_date.isoformat(),
                        "end_date": week.end_date.isoformat(),
                        "deadline_at": week.deadline_at,
                        "min_questions": week.min_questions,
                        "min_truelearn_pct": 0.50,
                        "completion_pct": 0.90,
                        "required_mode": week.required_mode,
                        "video_required": True,
                        "video_completed": False,
                        "rule_status": "provisional",
                        "rule_version": RULE_VERSION,
                    }
                    for week in PROVISIONAL_WEEKS
                ]
            )
            .on_conflict_do_nothing()
        )
        session.execute(
            insert(BoardsConfigModel)
            .values(
                [
                    {"key": key, "value": value, "updated_at": stamp}
                    for key, value in DEFAULT_CONFIG.items()
                ]
            )
            .on_conflict_do_nothing()
        )
        if session.scalar(select(AssessmentModel.id).limit(1)) is not None:
            return
        session.add_all(
            AssessmentModel(
                id=str(uuid4()),
                name=seed.name,
                exam_type=seed.exam_type,
                exam_date=seed.exam_date.isoformat(),
                score_unit=seed.score_unit,
                target_threshold=seed.target_threshold,
                blueprint_version=BLUEPRINT_VERSION,
                clearance_status=seed.clearance_status,
                created_at=stamp,
                updated_at=stamp,
            )
            for seed in DEFAULT_ASSESSMENTS
        )
