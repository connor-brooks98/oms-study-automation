"""Level 1 Hub ledger: blocks, weeks and live DOSYS 790 compliance.

Every write is local SQLite only (no network in the save path), and compliance
is recomputed from rows on every read; nothing is cached.
"""

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from typing import Any, cast
from uuid import uuid4

from sqlalchemy import delete, func, literal_column, select
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from oms_hub.boards.clock import EASTERN, eastern_date, parse_utc_iso, to_utc_iso
from oms_hub.boards.compliance import (
    BlockFacts,
    TimingMode,
    WeekRule,
    compute_week_compliance,
    week_for_date,
)
from oms_hub.boards.ics import CalendarEvent
from oms_hub.boards.models import (
    BOARDS_MODELS,
    CAPACITY_FLAGS,
    PROVIDER_NAMES,
    AnkingQidIndexModel,
    AnkiQueueItemModel,
    AssessmentModel,
    BoardsConfigModel,
    DedicatedDayOverrideModel,
    MissedQuestionModel,
    QuestionBlockModel,
    RelatedSuggestionModel,
    RequirementWeekModel,
    SchoolEventModel,
)
from oms_hub.boards.pacing import DayOverride, DedicatedPlan, PacingInputs, plan
from oms_hub.boards.schemas import (
    AnkingIndexRow,
    AnkingMatch,
    BlockIn,
    BlockOut,
    BlockPage,
    BlockPatch,
    BoardsSettings,
    CalendarStatus,
    Countdown,
    DayOverrideIn,
    EventIn,
    EventOut,
    EventPatch,
    MissedList,
    MissedOut,
    MissedPatch,
    NextBlockHint,
    PacingPatch,
    PacingSettings,
    QueueCard,
    QueueDecision,
    QueueGroup,
    QueueOut,
    QueueSummary,
    SavedBlock,
    SettingsPatch,
    TodayOut,
    WeekComplianceOut,
    WeekPatch,
)
from oms_hub.boards.seed import DEFAULT_CONFIG
from oms_hub.db import Database
from oms_hub.models import Base

DUPLICATE_EXTERNAL_TEST_ID = "duplicate_external_test_id"
UNDONE_BLOCK = "This block was undone. Restore it before editing."
STALE_AFTER = timedelta(hours=48)
PULL_RETRY_HOURS = 6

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


@dataclass(frozen=True)
class SyncResult:
    """What one calendar sync changed."""

    added: int
    updated: int
    removed: int
    kept: int


class CapExceeded(RuntimeError):
    """Approving these cards would pass today's card cap; nothing was changed."""

    def __init__(self, remaining: int, requested: int) -> None:
        super().__init__(
            f"Only {remaining} more card{'s' if remaining != 1 else ''} can be approved today; "
            f"{requested} {'were' if requested != 1 else 'was'} selected."
        )
        self.remaining = remaining


class BoardsService:
    def __init__(self, database: Database, clock: Callable[[], datetime]) -> None:
        self._database = database
        self._clock = clock

    @property
    def database(self) -> Database:
        return self._database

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

    def find_block(self, block_id: str) -> BlockOut:
        """One block, undone or not."""
        with self._database.session() as session:
            return _block_out(_block(session, block_id))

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
            if "provider" in changes and changes["provider"] != row.provider:
                has_qids = session.scalar(
                    select(MissedQuestionModel.id).where(MissedQuestionModel.block_id == block_id)
                )
                if has_qids is not None:
                    # Its missed QIDs and their AnKing matches belong to the old bank.
                    raise BoardsInvalid(
                        f"This block already has missed QIDs logged as "
                        f"{_provider_name(row.provider)}, so its question bank cannot change. "
                        "Undo it and log the block again instead."
                    )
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

    # -- missed questions -------------------------------------------------

    def add_missed_qids(self, block_id: str, provider: str, qids: Sequence[str]) -> MissedList:
        """Log missed QIDs and queue (pending approval) every exactly matched AnKing note.

        Re-pasting is harmless: a QID already logged on the block is not logged
        twice and a note already in the queue is not queued twice. Pasting it again
        does look it up again, so a match added by a later AnKing export is queued.
        """
        with self._database.session() as session:
            block = self._live_block(session, block_id)
            if provider != block.provider:
                raise BoardsInvalid(
                    f"This block was logged as {_provider_name(block.provider)}; "
                    f"these QIDs are marked {_provider_name(provider)}."
                )
            logged = set(
                session.scalars(
                    select(MissedQuestionModel.raw_qid).where(
                        MissedQuestionModel.block_id == block_id
                    )
                )
            )
            new = [qid for qid in dict.fromkeys(qids) if qid not in logged]
            missed = block.attempted - block.correct
            if len(logged) + len(new) > missed:
                pasted = len(logged) + len(new)
                raise BoardsInvalid(
                    f"This block has {missed} missed question{'s' if missed != 1 else ''}; "
                    f"{pasted} QID{'s' if pasted != 1 else ''} were pasted."
                )
            stamp = self._stamp()
            pasted_again = set(qids) & logged
            if pasted_again:
                for row in session.scalars(
                    select(MissedQuestionModel).where(
                        MissedQuestionModel.block_id == block_id,
                        MissedQuestionModel.raw_qid.in_(pasted_again),
                    )
                ):
                    self._queue_matches(session, row, stamp)
            for qid in new:
                row = MissedQuestionModel(
                    id=str(uuid4()),
                    block_id=block_id,
                    provider=provider,
                    raw_qid=qid,
                    created_at=stamp,
                )
                session.add(row)
                session.flush()
                self._queue_matches(session, row, stamp)
            return self._missed_list(session, block)

    def list_missed(self, block_id: str) -> MissedList:
        with self._database.session() as session:
            return self._missed_list(session, _block(session, block_id))

    def tag_missed(self, missed_id: str, patch: MissedPatch) -> MissedOut:
        changes = patch.model_dump(exclude_unset=True)
        for name in ("system_tag", "discipline_tag", "is_omm"):
            if name in changes and changes[name] is None:
                raise BoardsInvalid(f"{name} cannot be empty.")
        with self._database.session() as session:
            row = session.get(MissedQuestionModel, missed_id)
            if row is None:
                raise BoardsNotFound(missed_id)
            self._live_block(session, row.block_id)
            old_takeaway = (row.takeaway or "").strip()
            takeaway_changed = "takeaway" in changes and (
                (changes["takeaway"] or "").strip() != old_takeaway
            )
            for name, value in changes.items():
                setattr(row, name, value)
            if takeaway_changed:
                # Search again with the new words; decided suggestions stay as they are.
                session.execute(
                    delete(RelatedSuggestionModel).where(
                        RelatedSuggestionModel.missed_q_id == row.id,
                        RelatedSuggestionModel.status == "suggested",
                    )
                )
                row.related_searched_at = None
            session.flush()
            return _missed_out(session, row)

    def upsert_anking_index(self, rows: Sequence[AnkingIndexRow]) -> int:
        if not rows:
            return 0
        with self._database.session() as session:
            for start in range(0, len(rows), 500):
                values = [
                    {**row.model_dump(), "snapshot_date": row.snapshot_date.isoformat()}
                    for row in rows[start : start + 500]
                ]
                statement = insert(AnkingQidIndexModel).values(values)
                session.execute(
                    statement.on_conflict_do_update(
                        index_elements=["provider", "raw_qid", "note_id"],
                        set_={
                            "card_preview": statement.excluded.card_preview,
                            "source_tag": statement.excluded.source_tag,
                            "snapshot_date": statement.excluded.snapshot_date,
                        },
                    )
                )
        return len(rows)

    def anking_index_size(self) -> int:
        with self._database.session() as session:
            return session.scalar(select(func.count()).select_from(AnkingQidIndexModel)) or 0

    def eastern_today(self) -> date:
        return self._today()

    def _queue_matches(self, session: Session, missed: MissedQuestionModel, stamp: str) -> None:
        note_ids = session.scalars(
            select(AnkingQidIndexModel.note_id).where(
                AnkingQidIndexModel.provider == missed.provider,
                AnkingQidIndexModel.raw_qid == missed.raw_qid,
            )
        ).all()
        for note_id in note_ids:
            already = session.scalar(
                select(AnkiQueueItemModel.id).where(
                    AnkiQueueItemModel.note_id == note_id, AnkiQueueItemModel.card_id.is_(None)
                )
            )
            if already is None:
                session.add(
                    AnkiQueueItemModel(
                        id=str(uuid4()),
                        missed_q_id=missed.id,
                        note_id=note_id,
                        status="pending_approval",
                        created_at=stamp,
                    )
                )
                session.flush()

    def _missed_list(self, session: Session, block: QuestionBlockModel) -> MissedList:
        rows = session.scalars(
            select(MissedQuestionModel)
            .where(MissedQuestionModel.block_id == block.id)
            .order_by(
                MissedQuestionModel.created_at, literal_column("boards_missed_question.rowid")
            )
        ).all()
        return MissedList(
            block_id=block.id,
            missed_count=block.attempted - block.correct,
            items=[_missed_out(session, row) for row in rows],
        )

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
            if "end_date" in changes and "deadline_at" not in changes:
                # The deadline follows the last day: 23:59 Eastern.
                changes["deadline_at"] = datetime.combine(end, time(23, 59), tzinfo=EASTERN)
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

    # -- queue ------------------------------------------------------------

    def queue(self) -> QueueOut:
        with self._database.session() as session:
            config = _config(session)
            pending = session.execute(
                select(AnkiQueueItemModel, MissedQuestionModel, QuestionBlockModel)
                .outerjoin(
                    MissedQuestionModel,
                    MissedQuestionModel.id == AnkiQueueItemModel.missed_q_id,
                )
                .outerjoin(
                    QuestionBlockModel, QuestionBlockModel.id == MissedQuestionModel.block_id
                )
                .where(
                    AnkiQueueItemModel.status == "pending_approval",
                    QuestionBlockModel.deleted_at.is_(None),
                )
                .order_by(AnkiQueueItemModel.created_at, AnkiQueueItemModel.note_id)
            ).all()
            groups: dict[str | None, QueueGroup] = {}
            for item, missed, block in pending:
                key = item.missed_q_id
                if key not in groups:
                    groups[key] = QueueGroup(
                        missed_q_id=key,
                        raw_qid=missed.raw_qid if missed else None,
                        provider=cast(Any, missed.provider) if missed else None,
                        block_id=block.id if block else None,
                        block_eastern_date=eastern_date(block.completed_at) if block else None,
                        system_tag=missed.system_tag if missed else None,
                        discipline_tag=missed.discipline_tag if missed else None,
                        items=[],
                    )
                # A related (keyword) card shows its own preview, never another QID's tag.
                related = session.execute(
                    select(RelatedSuggestionModel.card_preview).where(
                        RelatedSuggestionModel.missed_q_id == item.missed_q_id,
                        RelatedSuggestionModel.note_id == item.note_id,
                        RelatedSuggestionModel.status == "queued",
                    )
                ).first()
                preview = None
                if related is None:
                    preview = session.execute(
                        select(AnkingQidIndexModel.card_preview, AnkingQidIndexModel.source_tag)
                        .where(AnkingQidIndexModel.note_id == item.note_id)
                        .limit(1)
                    ).first()
                groups[key].items.append(
                    QueueCard(
                        id=item.id,
                        note_id=item.note_id,
                        card_preview=related[0] if related else preview[0] if preview else None,
                        source_tag=preview[1] if preview else None,
                        related=related is not None,
                        created_at=item.created_at,
                    )
                )
            approved_today = self._approved_today(session)
            cap = int(config["daily_card_cap"])
            return QueueOut(
                groups=list(groups.values()),
                pending_count=len(pending),
                approved_waiting_count=session.scalar(
                    select(func.count()).where(AnkiQueueItemModel.status == "approved")
                )
                or 0,
                approved_today_count=approved_today,
                daily_card_cap=cap,
                remaining_today=max(0, cap - approved_today),
                overdue_paused=_overdue_paused(config),
                overdue_pause_threshold=int(config["overdue_pause_threshold"]),
                last_mac_pull_at=config["last_mac_pull_at"],
                last_mac_overdue_count=int(config["last_mac_overdue_count"]),
            )

    def decide_queue(self, decision: QueueDecision) -> QueueOut:
        """Approve and skip pending cards; approvals past today's cap refuse the whole request."""
        wanted = [*decision.approve_ids, *decision.skip_ids]
        with self._database.session() as session:
            items = {
                item.id: item
                for item in session.scalars(
                    select(AnkiQueueItemModel).where(AnkiQueueItemModel.id.in_(wanted))
                )
            }
            missing = [item_id for item_id in wanted if item_id not in items]
            if missing:
                raise BoardsNotFound(", ".join(missing))
            handled = [item_id for item_id in wanted if items[item_id].status != "pending_approval"]
            if handled:
                raise BoardsConflict("Some cards were already approved or skipped. Reload.")
            cap = int(_config(session)["daily_card_cap"])
            remaining = max(0, cap - self._approved_today(session))
            approving = len(set(decision.approve_ids))
            if approving > remaining:
                raise CapExceeded(remaining, approving)
            stamp = self._stamp()
            for item_id in decision.approve_ids:
                items[item_id].status = "approved"
                items[item_id].approved_at = stamp
            for item_id in decision.skip_ids:
                items[item_id].status = "skipped"
        return self.queue()

    def approve_for_send(self, item_ids: Sequence[str]) -> list[str]:
        """Approve cards the owner is sending now; returns the ids still to unsuspend.

        An explicit send is not held to the daily cap. Cards Anki already handled
        are left out, so a repeated click is harmless.
        """
        wanted = list(dict.fromkeys(item_ids))
        with self._database.session() as session:
            items = {
                item.id: item
                for item in session.scalars(
                    select(AnkiQueueItemModel).where(AnkiQueueItemModel.id.in_(wanted))
                )
            }
            missing = [item_id for item_id in wanted if item_id not in items]
            if missing:
                raise BoardsNotFound(", ".join(missing))
            if any(items[item_id].status == "skipped" for item_id in wanted):
                raise BoardsConflict("Some cards were already skipped. Reload.")
            stamp = self._stamp()
            for item_id in wanted:
                if items[item_id].status == "pending_approval":
                    items[item_id].status = "approved"
                    items[item_id].approved_at = stamp
            return [item_id for item_id in wanted if items[item_id].status == "approved"]

    def waiting_block_items(self, block_id: str) -> list[str]:
        """Queue items not yet in Anki for the notes a block's missed QIDs match."""
        with self._database.session() as session:
            self._live_block(session, block_id)
            notes = (
                select(AnkingQidIndexModel.note_id)
                .join(
                    MissedQuestionModel,
                    (MissedQuestionModel.provider == AnkingQidIndexModel.provider)
                    & (MissedQuestionModel.raw_qid == AnkingQidIndexModel.raw_qid),
                )
                .where(MissedQuestionModel.block_id == block_id)
            )
            return list(
                session.scalars(
                    select(AnkiQueueItemModel.id)
                    .where(
                        AnkiQueueItemModel.note_id.in_(notes),
                        AnkiQueueItemModel.card_id.is_(None),
                        AnkiQueueItemModel.status.in_(("pending_approval", "approved")),
                    )
                    .order_by(AnkiQueueItemModel.created_at, AnkiQueueItemModel.id)
                )
            )

    def _approved_today(self, session: Session) -> int:
        start, end = self._eastern_day_bounds()
        return (
            session.scalar(
                select(func.count()).where(
                    AnkiQueueItemModel.approved_at >= start,
                    AnkiQueueItemModel.approved_at < end,
                )
            )
            or 0
        )

    def _today(self) -> date:
        return self._clock().astimezone(EASTERN).date()

    def _eastern_day_bounds(self) -> tuple[str, str]:
        today = self._today()
        start = datetime.combine(today, time(0), tzinfo=EASTERN)
        end = datetime.combine(today + timedelta(days=1), time(0), tzinfo=EASTERN)
        return to_utc_iso(start), to_utc_iso(end)

    # -- today ------------------------------------------------------------

    def today(self) -> TodayOut:
        today = self._today()
        with self._database.session() as session:
            config = _config(session)
            week_rule = week_for_date(_rules(session), today)
            week = self._week_out(session, week_rule.week_id) if week_rule else None
            todays = session.scalars(
                select(SchoolEventModel.capacity_flag).where(
                    SchoolEventModel.event_date == today.isoformat(), *_ACTIVE
                )
            ).all()
            capacity = max(todays, key=CAPACITY_FLAGS.index, default="normal")
            exam = session.scalar(
                select(SchoolEventModel)
                .where(
                    SchoolEventModel.capacity_flag == "exam",
                    SchoolEventModel.event_date >= today.isoformat(),
                    *_ACTIVE,
                )
                .order_by(SchoolEventModel.event_date, SchoolEventModel.title)
                .limit(1)
            )
            pending = self._pending_count(session)
            approved_today = self._approved_today(session)
            # The COMSAE that can still clear the owner, read from Assessments so
            # the countdown and the dedicated plan's exam days use one date.
            comsae = session.execute(
                select(AssessmentModel.name, AssessmentModel.exam_date)
                .where(
                    AssessmentModel.exam_type == "comsae",
                    AssessmentModel.clearance_status == "pending",
                    AssessmentModel.exam_date != "",
                )
                .order_by(AssessmentModel.exam_date, AssessmentModel.name)
                .limit(1)
            ).first()
        target = date.fromisoformat(config["target_exam_date"])
        countdowns = {"target_exam": Countdown(date=target, days=(target - today).days)}
        if comsae is not None:
            day = date.fromisoformat(comsae.exam_date)
            countdowns["comsa1"] = Countdown(date=day, days=(day - today).days, name=comsae.name)
        return TodayOut(
            today=today,
            countdowns=countdowns,
            current_week=week,
            today_capacity=cast(Any, capacity),
            next_exam=_event_out(exam, today) if exam else None,
            queue_summary=QueueSummary(
                pending=pending,
                approved_today=approved_today,
                cap=int(config["daily_card_cap"]),
                overdue_paused=_overdue_paused(config),
                last_mac_pull_at=config["last_mac_pull_at"],
            ),
            next_block_hint=(
                NextBlockHint(
                    remaining_questions=week.remaining_questions,
                    required_mode=week.required_mode,
                )
                if week
                else None
            ),
        )

    def _pending_count(self, session: Session) -> int:
        return (
            session.scalar(
                select(func.count())
                .select_from(AnkiQueueItemModel)
                .outerjoin(
                    MissedQuestionModel,
                    MissedQuestionModel.id == AnkiQueueItemModel.missed_q_id,
                )
                .outerjoin(
                    QuestionBlockModel, QuestionBlockModel.id == MissedQuestionModel.block_id
                )
                .where(
                    AnkiQueueItemModel.status == "pending_approval",
                    QuestionBlockModel.deleted_at.is_(None),
                )
            )
            or 0
        )

    # -- settings and events ----------------------------------------------

    def settings(self) -> BoardsSettings:
        with self._database.session() as session:
            return _settings_out(_config(session))

    def update_settings(self, patch: SettingsPatch) -> BoardsSettings:
        changes = patch.model_dump(exclude_unset=True)
        # Only the booked date may be cleared: an owner who cancels the booking
        # goes back to "Not booked yet".
        if any(value is None for key, value in changes.items() if key != "booked_exam_date"):
            raise BoardsInvalid("Settings cannot be empty.")
        with self._database.session() as session:
            _check_exam_date(session, changes.get("target_exam_date"))
            stamp = self._stamp()
            for key, value in changes.items():
                if value is None:
                    text_value = ""
                elif isinstance(value, date):
                    text_value = value.isoformat()
                else:
                    text_value = str(value)
                _set_config(session, key, text_value, stamp)
            return _settings_out(_config(session))

    def events(self) -> list[EventOut]:
        today = self._today()
        with self._database.session() as session:
            return [_event_out(row, today) for row in _active_events(session)]

    def add_event(self, event: EventIn) -> EventOut:
        with self._database.session() as session:
            row = SchoolEventModel(
                external_id=f"manual:{uuid4()}",
                source="manual",
                title=event.title,
                event_date=event.event_date.isoformat(),
                capacity_flag=event.capacity_flag,
                manual_override=True,
                last_seen_at=self._stamp(),
            )
            session.add(row)
            session.flush()
            return _event_out(row, self._today())

    def update_event(self, external_id: str, patch: EventPatch) -> EventOut:
        changes = patch.model_dump(exclude_unset=True)
        if any(value is None for value in changes.values()):
            raise BoardsInvalid("Event fields cannot be empty.")
        with self._database.session() as session:
            row = session.get(SchoolEventModel, external_id)
            if row is None:
                raise BoardsNotFound(external_id)
            if not changes:
                # Nothing to change, so a suggested event stays suggested.
                return _event_out(row, self._today())
            for name, value in changes.items():
                setattr(row, name, value.isoformat() if isinstance(value, date) else value)
            if row.source == "ics":
                # An edited calendar event is the owner's now; later syncs leave it alone.
                row.manual_override = True
            row.last_seen_at = self._stamp()
            session.flush()
            return _event_out(row, self._today())

    def delete_event(self, external_id: str) -> None:
        with self._database.session() as session:
            row = session.get(SchoolEventModel, external_id)
            if row is None:
                raise BoardsNotFound(external_id)
            if row.source == "ics":
                # A hard delete would let the next sync add it back as Suggested.
                if row.dismissed_at is None:
                    row.dismissed_at = self._stamp()
            else:
                session.delete(row)

    def keep_event(self, external_id: str) -> EventOut:
        """Accept a suggested calendar event as-is; later syncs never change it."""
        with self._database.session() as session:
            row = _calendar_row(session, external_id)
            row.manual_override = True
            row.removed_at = None
            session.flush()
            return _event_out(row, self._today())

    def dismiss_event(self, external_id: str) -> EventOut:
        """Hide a calendar event for good; later syncs only note that it is still in the feed."""
        with self._database.session() as session:
            row = _calendar_row(session, external_id)
            if row.dismissed_at is None:
                row.dismissed_at = self._stamp()
            session.flush()
            return _event_out(row, self._today())

    # -- calendar sync -----------------------------------------------------

    def sync_calendar(
        self, events: Sequence[CalendarEvent], window_start: date, days: int = 21
    ) -> SyncResult:
        """Apply one read of the school feed, in one transaction.

        Manual events (``source != "ics"``) are never touched. An event the owner
        kept or dismissed only has ``last_seen_at`` refreshed. A feed event missing
        from this batch is marked removed only when it falls in the half-open
        window ``[window_start, window_start + days)``.
        """
        stamp = self._stamp()
        added = updated = removed = kept = 0
        seen: set[str] = set()
        with self._database.session() as session:
            for event in events:
                if event.external_id in seen:
                    # The first copy in this read wins; a repeat is not an update.
                    continue
                seen.add(event.external_id)
                values = {
                    "title": event.title,
                    "event_date": event.event_date.isoformat(),
                    "capacity_flag": event.capacity_flag,
                }
                row = session.get(SchoolEventModel, event.external_id)
                if row is None:
                    session.add(
                        SchoolEventModel(
                            external_id=event.external_id,
                            source="ics",
                            manual_override=False,
                            last_seen_at=stamp,
                            **values,
                        )
                    )
                    session.flush()
                    added += 1
                    continue
                if row.source != "ics":
                    continue
                if row.manual_override or row.dismissed_at is not None:
                    row.last_seen_at = stamp
                    kept += 1
                    continue
                changed = row.removed_at is not None or any(
                    getattr(row, name) != value for name, value in values.items()
                )
                for name, value in values.items():
                    setattr(row, name, value)
                row.removed_at = None
                row.last_seen_at = stamp
                if changed:
                    updated += 1
            window_end = window_start + timedelta(days=days)
            for row in session.scalars(
                select(SchoolEventModel).where(
                    SchoolEventModel.source == "ics",
                    SchoolEventModel.manual_override.is_(False),
                    SchoolEventModel.dismissed_at.is_(None),
                    SchoolEventModel.removed_at.is_(None),
                    SchoolEventModel.event_date >= window_start.isoformat(),
                    SchoolEventModel.event_date < window_end.isoformat(),
                )
            ):
                if row.external_id not in seen:
                    row.removed_at = stamp
                    removed += 1
            _set_config(session, "last_calendar_sync_at", stamp, stamp)
        return SyncResult(added=added, updated=updated, removed=removed, kept=kept)

    def calendar_status(self) -> CalendarStatus:
        with self._database.session() as session:
            value = _config(session)["last_calendar_sync_at"]
        if not value:
            return CalendarStatus(last_calendar_sync_at=None, is_stale=True, never_synced=True)
        synced = parse_utc_iso(value)
        return CalendarStatus(
            last_calendar_sync_at=synced,
            is_stale=self._clock() - synced > STALE_AFTER,
            never_synced=False,
        )

    # -- dedicated plan ----------------------------------------------------

    def dedicated_plan(self) -> DedicatedPlan:
        today = self._today()
        with self._database.session() as session:
            config = _config(session)
            start = date.fromisoformat(config["dedicated_start_date"])
            window_start = to_utc_iso(datetime.combine(start, time(0), tzinfo=EASTERN))
            window_end = to_utc_iso(datetime.combine(today, time(0), tzinfo=EASTERN))
            done = (
                session.scalar(
                    select(func.coalesce(func.sum(QuestionBlockModel.attempted), 0)).where(
                        QuestionBlockModel.deleted_at.is_(None),
                        QuestionBlockModel.completed_at >= window_start,
                        QuestionBlockModel.completed_at < window_end,
                    )
                )
                or 0
            )
            fixed = frozenset(
                date.fromisoformat(value)
                for value in session.scalars(
                    select(AssessmentModel.exam_date).where(
                        AssessmentModel.exam_type == "comsae", AssessmentModel.exam_date != ""
                    )
                )
            )
            flags: dict[date, str] = {}
            for event in _active_events(session):
                day = date.fromisoformat(event.event_date)
                if day not in flags or CAPACITY_FLAGS.index(event.capacity_flag) > (
                    CAPACITY_FLAGS.index(flags[day])
                ):
                    flags[day] = event.capacity_flag
            overrides = {
                date.fromisoformat(row.plan_date): DayOverride(
                    capacity_flag=row.capacity_flag,
                    available_minutes=row.available_minutes,
                    planned_questions=row.planned_questions,
                    is_stamina_day=bool(row.is_stamina_day),
                )
                for row in session.scalars(select(DedicatedDayOverrideModel))
            }
            return plan(
                PacingInputs(
                    today=today,
                    dedicated_start=start,
                    target_exam_date=date.fromisoformat(config["target_exam_date"]),
                    q_target_remaining=max(0, int(config["dedicated_q_target"]) - int(done)),
                    review_min_per_q=float(config["review_min_per_q"]),
                    fixed_exam_dates=fixed,
                    event_flags=flags,
                    overrides=overrides,
                )
            )

    def pacing_settings(self) -> PacingSettings:
        with self._database.session() as session:
            config = _config(session)
        return PacingSettings(
            dedicated_start_date=date.fromisoformat(config["dedicated_start_date"]),
            target_exam_date=date.fromisoformat(config["target_exam_date"]),
            dedicated_q_target=int(config["dedicated_q_target"]),
            review_min_per_q=float(config["review_min_per_q"]),
        )

    def update_pacing(self, patch: PacingPatch) -> DedicatedPlan:
        changes = patch.model_dump(exclude_none=True)
        with self._database.session() as session:
            _check_exam_date(session, changes.get("target_exam_date"))
            stamp = self._stamp()
            for key, value in changes.items():
                text_value = value.isoformat() if isinstance(value, date) else str(value)
                _set_config(session, key, text_value, stamp)
        return self.dedicated_plan()

    def set_day_override(self, day: date, body: DayOverrideIn) -> DedicatedPlan:
        with self._database.session() as session:
            _check_plan_day(session, day)
            row = session.get(DedicatedDayOverrideModel, day.isoformat())
            if row is None:
                row = DedicatedDayOverrideModel(plan_date=day.isoformat())
                session.add(row)
            row.capacity_flag = body.capacity_flag
            row.available_minutes = body.available_minutes
            row.planned_questions = body.planned_questions
            row.is_stamina_day = body.is_stamina_day
            row.updated_at = self._stamp()
        return self.dedicated_plan()

    def clear_day_override(self, day: date) -> DedicatedPlan:
        with self._database.session() as session:
            row = session.get(DedicatedDayOverrideModel, day.isoformat())
            if row is None:
                raise BoardsNotFound(day.isoformat())
            session.delete(row)
        return self.dedicated_plan()

    # -- export -----------------------------------------------------------

    def export_tables(self) -> dict[str, list[dict[str, Any]]]:
        """Every Level 1 Hub table, row for row, for the owner's own backup."""
        tables = [Base.metadata.tables[model.__tablename__] for model in BOARDS_MODELS]
        with self._database.engine.connect() as connection:
            return {
                table.name: [
                    dict(row)
                    for row in connection.execute(
                        select(table).order_by(*table.primary_key.columns)
                    ).mappings()
                ]
                for table in tables
            }

    def export_stamp(self) -> str:
        return self._today().strftime("%Y%m%d")

    # -- local Anki sync --------------------------------------------------

    def approved_queue_items(self) -> list[tuple[str, int, int | None]]:
        """``(item id, note id, card id)`` for approved cards not yet in Anki, oldest first.

        No card id means every card on the note.
        """
        with self._database.session() as session:
            rows = session.execute(
                select(
                    AnkiQueueItemModel.id, AnkiQueueItemModel.note_id, AnkiQueueItemModel.card_id
                )
                .where(AnkiQueueItemModel.status == "approved")
                .order_by(AnkiQueueItemModel.approved_at, AnkiQueueItemModel.id)
            ).all()
            return [(item_id, note_id, card_id) for item_id, note_id, card_id in rows]

    def pull_is_due(self) -> bool:
        """Whether approved cards are worth opening Anki for now.

        Cards that the last run could not do, or that the overdue pause held back, would
        otherwise open Anki every 15 minutes. They wait ``PULL_RETRY_HOURS`` for another try.
        """
        with self._database.session() as session:
            waiting = session.execute(
                select(AnkiQueueItemModel.approved_at, AnkiQueueItemModel.sync_error).where(
                    AnkiQueueItemModel.status == "approved"
                )
            ).all()
            config = _config(session)
            if not waiting:
                return False
            last = config["last_mac_pull_at"]
            retry_from = to_utc_iso(self.now() - timedelta(hours=PULL_RETRY_HOURS))
            if not last or last <= retry_from:
                return True
            paused = _overdue_paused(config)
            return any(
                (approved_at or "") > last or not (paused or error)
                for approved_at, error in waiting
            )

    def record_pull_result(
        self,
        synced_ids: Sequence[str],
        already_active_ids: Sequence[str],
        failed: Sequence[tuple[str, str]],
        overdue_count: int,
    ) -> None:
        """Store one ``anki-pull`` run. Failed cards stay ``approved`` and retry next run."""
        stamp = self._stamp()
        with self._database.session() as session:
            for item_id, status in [
                *((item_id, "synced") for item_id in synced_ids),
                *((item_id, "already_active") for item_id in already_active_ids),
            ]:
                item = session.get(AnkiQueueItemModel, item_id)
                if item is not None and item.status == "approved":
                    item.status = status
                    item.synced_at = stamp
                    item.sync_error = None
            for item_id, error in failed:
                item = session.get(AnkiQueueItemModel, item_id)
                if item is not None and item.status == "approved":
                    item.sync_error = error[:500]
            _set_config(session, "last_mac_pull_at", stamp, stamp)
            _set_config(session, "last_mac_overdue_count", str(overdue_count), stamp)

    # -- helpers ----------------------------------------------------------

    def now(self) -> datetime:
        return self._clock()

    def _stamp(self) -> str:
        return to_utc_iso(self._clock())

    def _live_block(self, session: Session, block_id: str) -> QuestionBlockModel:
        row = _block(session, block_id)
        if row.deleted_at is not None:
            raise BoardsConflict(UNDONE_BLOCK)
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


def _config(session: Session) -> dict[str, str]:
    stored = {row.key: row.value for row in session.scalars(select(BoardsConfigModel))}
    return {**DEFAULT_CONFIG, **stored}


# Calendar events still in force: not removed by a sync and not dismissed by the owner.
_ACTIVE = (SchoolEventModel.removed_at.is_(None), SchoolEventModel.dismissed_at.is_(None))


def _active_events(session: Session) -> Sequence[SchoolEventModel]:
    """Events still in force, by date then title."""
    return session.scalars(
        select(SchoolEventModel)
        .where(*_ACTIVE)
        .order_by(SchoolEventModel.event_date, SchoolEventModel.title)
    ).all()


def _calendar_row(session: Session, external_id: str) -> SchoolEventModel:
    """A feed event, for Keep and Dismiss; manual events are the owner's already."""
    row = session.get(SchoolEventModel, external_id)
    if row is None:
        raise BoardsNotFound(external_id)
    if row.source != "ics":
        raise BoardsInvalid("Only calendar events can be kept or dismissed.")
    return row


def _check_exam_date(session: Session, target: date | None) -> None:
    """R5: a new target exam date may not fall before the dedicated start."""
    if target is None:
        return
    start = date.fromisoformat(_config(session)["dedicated_start_date"])
    if target < start:
        raise BoardsInvalid("The exam date cannot be before the dedicated start.")


def _check_plan_day(session: Session, day: date) -> None:
    config = _config(session)
    start = date.fromisoformat(config["dedicated_start_date"])
    if not start <= day <= date.fromisoformat(config["target_exam_date"]):
        raise BoardsInvalid("Pick a day between the dedicated start and the exam date.")


def _set_config(session: Session, key: str, value: str, stamp: str) -> None:
    row = session.get(BoardsConfigModel, key)
    if row is None:
        session.add(BoardsConfigModel(key=key, value=value, updated_at=stamp))
    else:
        row.value = value
        row.updated_at = stamp
    session.flush()


def _overdue_paused(config: dict[str, str]) -> bool:
    return int(config["last_mac_overdue_count"]) >= int(config["overdue_pause_threshold"])


def _settings_out(config: dict[str, str]) -> BoardsSettings:
    return BoardsSettings(
        target_exam_date=date.fromisoformat(config["target_exam_date"]),
        daily_card_cap=int(config["daily_card_cap"]),
        overdue_pause_threshold=int(config["overdue_pause_threshold"]),
        last_mac_pull_at=config["last_mac_pull_at"],
        last_mac_overdue_count=int(config["last_mac_overdue_count"]),
        booked_exam_date=(
            date.fromisoformat(config["booked_exam_date"]) if config["booked_exam_date"] else None
        ),
    )


def _event_out(row: SchoolEventModel, today: date) -> EventOut:
    day = date.fromisoformat(row.event_date)
    return EventOut(
        external_id=row.external_id,
        source=row.source,
        title=row.title,
        event_date=day,
        capacity_flag=cast(Any, row.capacity_flag),
        manual_override=row.manual_override,
        suggested=row.source == "ics" and not row.manual_override,
        days=(day - today).days,
    )


def _provider_name(provider: str) -> str:
    return PROVIDER_NAMES.get(provider, provider)


def _missed_out(session: Session, row: MissedQuestionModel) -> MissedOut:
    matches = session.scalars(
        select(AnkingQidIndexModel)
        .where(
            AnkingQidIndexModel.provider == row.provider,
            AnkingQidIndexModel.raw_qid == row.raw_qid,
        )
        .order_by(AnkingQidIndexModel.note_id)
    ).all()
    queued = set(
        session.scalars(
            select(AnkiQueueItemModel.note_id).where(
                AnkiQueueItemModel.note_id.in_([match.note_id for match in matches]),
                AnkiQueueItemModel.status != "skipped",
            )
        )
    )
    return MissedOut.model_validate(
        {
            "id": row.id,
            "block_id": row.block_id,
            "provider": row.provider,
            "raw_qid": row.raw_qid,
            "system_tag": row.system_tag,
            "discipline_tag": row.discipline_tag,
            "is_omm": row.is_omm,
            "error_type": row.error_type,
            "error_subtype": row.error_subtype,
            "takeaway": row.takeaway,
            "dim1_competency": row.dim1_competency,
            "dim2_presentation": row.dim2_presentation,
            "created_at": row.created_at,
            "matches": [
                AnkingMatch(
                    note_id=match.note_id,
                    card_preview=match.card_preview,
                    source_tag=match.source_tag,
                    queued=match.note_id in queued,
                )
                for match in matches
            ],
        }
    )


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
