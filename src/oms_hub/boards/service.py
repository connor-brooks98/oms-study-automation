"""Level 1 Hub ledger: blocks, weeks and live DOSYS 790 compliance.

Every write is local SQLite only (no network in the save path), and compliance
is recomputed from rows on every read; nothing is cached.
"""

from collections.abc import Callable, Sequence
from datetime import date, datetime
from typing import Any, cast
from uuid import uuid4

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from oms_hub.boards.clock import eastern_date, to_utc_iso
from oms_hub.boards.compliance import (
    BlockFacts,
    TimingMode,
    WeekRule,
    compute_week_compliance,
    week_for_date,
)
from oms_hub.boards.models import QuestionBlockModel, RequirementWeekModel
from oms_hub.boards.schemas import (
    BlockIn,
    BlockOut,
    BlockPage,
    BlockPatch,
    SavedBlock,
    WeekComplianceOut,
    WeekPatch,
)
from oms_hub.db import Database

DUPLICATE_EXTERNAL_TEST_ID = "duplicate_external_test_id"

# The fields a replayed save must match exactly (id aside) to count as the same block.
_BLOCK_FIELDS = (
    "completed_at",
    "week_id",
    "provider",
    "attempted",
    "correct",
    "timing_mode",
    "selection_mode",
    "pass_type",
    "block_topic",
    "review_status",
    "counts_toward_dosys",
    "duration_min",
    "external_test_id",
)


class BoardsNotFound(LookupError):
    """No such block, week or item."""


class BoardsConflict(RuntimeError):
    """The request disagrees with what is already stored."""


class BoardsInvalid(ValueError):
    """The request is well-formed but not acceptable."""


class BoardsService:
    def __init__(self, database: Database, clock: Callable[[], datetime]) -> None:
        self._database = database
        self._clock = clock

    # -- blocks -----------------------------------------------------------

    def save_block(self, payload: BlockIn) -> SavedBlock:
        block_id = str(payload.id or uuid4())
        completed_at = to_utc_iso(payload.completed_at)
        with self._database.session() as session:
            rules = _rules(session)
            week = week_for_date(rules, eastern_date(completed_at))
            derived = week.week_id if week else None
            if payload.week_id is not None and payload.week_id != derived:
                raise BoardsInvalid(
                    f"This block belongs to {derived or 'no DOSYS week'}, not {payload.week_id}."
                )
            values = payload.model_dump(exclude={"id"})
            values.update(completed_at=completed_at, week_id=derived)
            existing = session.get(QuestionBlockModel, block_id)
            if existing is None:
                warnings = _duplicate_warnings(session, block_id, payload.external_test_id)
                session.add(QuestionBlockModel(id=block_id, updated_at=self._stamp(), **values))
                try:
                    session.flush()
                except IntegrityError:
                    # Another save with the same id won the race; treat it as a replay.
                    session.rollback()
                    existing = session.get(QuestionBlockModel, block_id)
                    if existing is None:
                        raise
                else:
                    return self._saved(session, block_id, created=True, warnings=warnings)
            if _row_values(existing) != values:
                raise BoardsConflict(
                    "A different block was already saved with this id. Reload and try again."
                )
            return self._saved(session, block_id, created=False, warnings=[])

    def list_blocks(
        self,
        *,
        week_id: str | None = None,
        provider: str | None = None,
        review_status: str | None = None,
        include_deleted: bool = False,
        limit: int = 50,
        offset: int = 0,
    ) -> BlockPage:
        query = select(QuestionBlockModel)
        if week_id is not None:
            query = query.where(QuestionBlockModel.week_id == week_id)
        if provider is not None:
            query = query.where(QuestionBlockModel.provider == provider)
        if review_status is not None:
            query = query.where(QuestionBlockModel.review_status == review_status)
        if not include_deleted:
            query = query.where(QuestionBlockModel.deleted_at.is_(None))
        with self._database.session() as session:
            total = session.scalar(select(func.count()).select_from(query.subquery())) or 0
            rows = session.scalars(
                query.order_by(QuestionBlockModel.completed_at.desc(), QuestionBlockModel.id)
                .limit(limit)
                .offset(offset)
            ).all()
            return BlockPage(
                items=[_block_out(row) for row in rows], total=total, limit=limit, offset=offset
            )

    def update_block(self, block_id: str, patch: BlockPatch) -> SavedBlock:
        changes = patch.model_dump(exclude_unset=True)
        with self._database.session() as session:
            row = self._live_block(session, block_id)
            for name in ("provider", "attempted", "correct", "timing_mode", "selection_mode"):
                if name in changes and changes[name] is None:
                    raise BoardsInvalid(f"{name} cannot be empty.")
            if "pass_type" in changes and changes["pass_type"] is None:
                raise BoardsInvalid("pass_type cannot be empty.")
            if "review_status" in changes and changes["review_status"] is None:
                raise BoardsInvalid("review_status cannot be empty.")
            if "counts_toward_dosys" in changes and changes["counts_toward_dosys"] is None:
                raise BoardsInvalid("counts_toward_dosys cannot be empty.")
            attempted = changes.get("attempted", row.attempted)
            correct = changes.get("correct", row.correct)
            if correct > attempted:
                raise BoardsInvalid("correct cannot be more than attempted")
            if "completed_at" in changes:
                moment = changes.pop("completed_at")
                if moment is None:
                    raise BoardsInvalid("completed_at cannot be empty.")
                row.completed_at = to_utc_iso(moment)
                week = week_for_date(_rules(session), eastern_date(row.completed_at))
                row.week_id = week.week_id if week else None
            for name, value in changes.items():
                setattr(row, name, value)
            row.updated_at = self._stamp()
            warnings = (
                _duplicate_warnings(session, block_id, row.external_test_id)
                if "external_test_id" in changes
                else []
            )
            session.flush()
            return self._saved(session, block_id, created=False, warnings=warnings)

    def delete_block(self, block_id: str) -> WeekComplianceOut | None:
        """Soft delete (Undo); the block, its QIDs and tags come back with restore."""
        with self._database.session() as session:
            row = _block(session, block_id)
            if row.deleted_at is None:
                row.deleted_at = self._stamp()
                row.updated_at = row.deleted_at
                session.flush()
            return self._week_out(session, row.week_id)

    def restore_block(self, block_id: str) -> SavedBlock:
        with self._database.session() as session:
            row = _block(session, block_id)
            if row.deleted_at is not None:
                row.deleted_at = None
                row.updated_at = self._stamp()
                session.flush()
            return self._saved(session, block_id, created=False, warnings=[])

    # -- weeks ------------------------------------------------------------

    def list_weeks(self) -> list[WeekComplianceOut]:
        with self._database.session() as session:
            rows = session.scalars(
                select(RequirementWeekModel).order_by(RequirementWeekModel.week_number)
            ).all()
            return [self._compliance(session, row) for row in rows]

    def week_compliance(self, week_id: str) -> WeekComplianceOut:
        with self._database.session() as session:
            week = self._week_out(session, week_id)
            if week is None:
                raise BoardsNotFound(week_id)
            return week

    def update_week(self, week_id: str, patch: WeekPatch) -> WeekComplianceOut:
        changes = patch.model_dump(exclude_unset=True)
        if any(value is None for value in changes.values()):
            raise BoardsInvalid("Week fields cannot be empty.")
        with self._database.session() as session:
            row = session.get(RequirementWeekModel, week_id)
            if row is None:
                raise BoardsNotFound(week_id)
            start = changes.get("start_date", date.fromisoformat(row.start_date))
            end = changes.get("end_date", date.fromisoformat(row.end_date))
            if end < start:
                raise BoardsInvalid("The week cannot end before it starts.")
            for other in session.scalars(
                select(RequirementWeekModel).where(RequirementWeekModel.week_id != week_id)
            ):
                if (
                    start <= date.fromisoformat(other.end_date)
                    and date.fromisoformat(other.start_date) <= end
                ):
                    raise BoardsInvalid(f"Those dates overlap week {other.week_number}.")
            dates_changed = "start_date" in changes or "end_date" in changes
            for name, value in changes.items():
                if isinstance(value, datetime):
                    value = value.isoformat()
                elif isinstance(value, date):
                    value = value.isoformat()
                setattr(row, name, value)
            session.flush()
            if dates_changed:
                _reassign_weeks(session)
            return self._compliance(session, row)

    # -- helpers ----------------------------------------------------------

    def _stamp(self) -> str:
        return to_utc_iso(self._clock())

    def _live_block(self, session: Session, block_id: str) -> QuestionBlockModel:
        row = _block(session, block_id)
        if row.deleted_at is not None:
            raise BoardsConflict("This block was undone. Restore it before editing.")
        return row

    def _saved(
        self, session: Session, block_id: str, *, created: bool, warnings: list[str]
    ) -> SavedBlock:
        row = _block(session, block_id)
        return SavedBlock(
            block=_block_out(row),
            created=created,
            week=self._week_out(session, row.week_id),
            warnings=warnings,
        )

    def _week_out(self, session: Session, week_id: str | None) -> WeekComplianceOut | None:
        if week_id is None:
            return None
        row = session.get(RequirementWeekModel, week_id)
        return None if row is None else self._compliance(session, row)

    def _compliance(self, session: Session, row: RequirementWeekModel) -> WeekComplianceOut:
        blocks = session.scalars(
            select(QuestionBlockModel).where(QuestionBlockModel.week_id == row.week_id)
        ).all()
        result = compute_week_compliance(
            _rule(row), [_facts(block) for block in blocks], self._clock()
        )
        return WeekComplianceOut(
            week_id=row.week_id,
            week_number=row.week_number,
            start_date=date.fromisoformat(row.start_date),
            end_date=date.fromisoformat(row.end_date),
            deadline_at=row.deadline_at,
            min_questions=row.min_questions,
            min_truelearn_pct=row.min_truelearn_pct,
            completion_pct=row.completion_pct,
            required_mode=cast(Any, row.required_mode),
            video_required=row.video_required,
            video_completed=row.video_completed,
            rule_status=cast(Any, row.rule_status),
            rule_version=row.rule_version,
            remaining_questions=max(0, row.min_questions - result.completed_questions),
            **vars(result),
        )


def _block(session: Session, block_id: str) -> QuestionBlockModel:
    row = session.get(QuestionBlockModel, block_id)
    if row is None:
        raise BoardsNotFound(block_id)
    return row


def _rule(row: RequirementWeekModel) -> WeekRule:
    return WeekRule(
        week_id=row.week_id,
        week_number=row.week_number,
        start_date=date.fromisoformat(row.start_date),
        end_date=date.fromisoformat(row.end_date),
        deadline_at=datetime.fromisoformat(row.deadline_at),
        min_questions=row.min_questions,
        min_truelearn_pct=row.min_truelearn_pct,
        completion_pct=row.completion_pct,
        required_mode=cast(TimingMode, row.required_mode),
        video_required=row.video_required,
        video_completed=row.video_completed,
        rule_status=row.rule_status,
    )


def _rules(session: Session) -> Sequence[WeekRule]:
    return [_rule(row) for row in session.scalars(select(RequirementWeekModel))]


def _facts(row: QuestionBlockModel) -> BlockFacts:
    return BlockFacts(
        provider=row.provider,
        attempted=row.attempted,
        correct=row.correct,
        timing_mode=row.timing_mode,
        counts_toward_dosys=row.counts_toward_dosys,
        deleted=row.deleted_at is not None,
    )


def _row_values(row: QuestionBlockModel) -> dict[str, object]:
    return {name: getattr(row, name) for name in _BLOCK_FIELDS}


def _block_out(row: QuestionBlockModel) -> BlockOut:
    return BlockOut.model_validate(
        {
            "id": row.id,
            "eastern_date": eastern_date(row.completed_at),
            "deleted_at": row.deleted_at,
            "updated_at": row.updated_at,
            **_row_values(row),
        }
    )


def _duplicate_warnings(session: Session, block_id: str, external_test_id: str | None) -> list[str]:
    if external_test_id is None:
        return []
    clash = session.scalar(
        select(QuestionBlockModel.id).where(
            QuestionBlockModel.external_test_id == external_test_id,
            QuestionBlockModel.id != block_id,
            QuestionBlockModel.deleted_at.is_(None),
        )
    )
    return [DUPLICATE_EXTERNAL_TEST_ID] if clash else []


def _reassign_weeks(session: Session) -> None:
    """Week membership follows the (edited) week dates, from each block's ET date."""
    rules = _rules(session)
    for block in session.scalars(select(QuestionBlockModel)):
        week = week_for_date(rules, eastern_date(block.completed_at))
        block.week_id = week.week_id if week else None
    session.flush()
