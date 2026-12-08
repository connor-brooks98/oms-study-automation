"""Load the analytics facts from the Hub database (read-only, recomputed on every request)."""

from datetime import date
from typing import cast

from sqlalchemy import select

from oms_hub.boards.analytics import AnalyticsFilters, BlockFact, MissFact
from oms_hub.boards.clock import eastern_date
from oms_hub.boards.models import MissedQuestionModel, QuestionBlockModel
from oms_hub.boards.schemas import (
    DisciplineTag,
    ErrorType,
    PassType,
    Provider,
    SelectionMode,
    SystemTag,
    TimingMode,
)
from oms_hub.db import Database


def load_facts(
    database: Database, filters: AnalyticsFilters, today: date
) -> tuple[list[BlockFact], list[MissFact]]:
    """Every non-deleted block (counted toward DOSYS or not) and the misses of those blocks.

    ``filters`` and ``today`` are accepted per the plan signature; ``summarize`` does all the
    filtering, so the loader never second-guesses it.
    """
    del filters, today
    with database.session() as session:
        blocks = [
            BlockFact(
                id=row.id,
                eastern_date=eastern_date(row.completed_at),
                provider=cast(Provider, row.provider),
                attempted=row.attempted,
                correct=row.correct,
                timing_mode=cast(TimingMode, row.timing_mode),
                selection_mode=cast(SelectionMode, row.selection_mode),
                pass_type=cast(PassType, row.pass_type),
            )
            for row in session.scalars(
                select(QuestionBlockModel).where(QuestionBlockModel.deleted_at.is_(None))
            )
        ]
        misses = [
            MissFact(
                block_id=row.block_id,
                system=cast(SystemTag, row.system_tag),
                discipline=cast(DisciplineTag, row.discipline_tag),
                is_omm=row.is_omm,
                error_type=cast(ErrorType | None, row.error_type),
                dim1_override=row.dim1_competency,
                dim2_override=row.dim2_presentation,
            )
            for row in session.scalars(
                select(MissedQuestionModel)
                .join(QuestionBlockModel, QuestionBlockModel.id == MissedQuestionModel.block_id)
                .where(QuestionBlockModel.deleted_at.is_(None))
            )
        ]
    return blocks, misses
