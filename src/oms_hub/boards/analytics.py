"""Honest analytics over logged blocks and missed QIDs (pure: no database, no I/O).

Only counts and ratios of logged rows are reported. Modes are never pooled unless a
filter asks for it, and cells with fewer than 10 logged misses are "Low N" and never
ranked.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Literal
from urllib.parse import quote

from pydantic import BaseModel, ConfigDict

from oms_hub.boards.blueprint import UNKNOWN, Blueprint, Category, dim1_for, dim2_for
from oms_hub.boards.schemas import (
    DisciplineTag,
    ErrorType,
    PassType,
    Provider,
    SelectionMode,
    SystemTag,
    TimingMode,
)

Tier = Literal["low_n", "provisional", "full"]

AMBOSS_SEARCH = "https://next.amboss.com/us/search?q="
PROVISIONAL_MIN = 10
FULL_MIN = 20
TOP_TOPICS = 3
MIN_TOPIC_BLOCKS = 2
UNTYPED = "untyped"
ERROR_KEYS: tuple[str, ...] = ("knowledge", "reasoning", "test_taking", UNTYPED)
_UNKNOWN_TAG = "Unknown"
_TOPIC_SEPARATOR = " · "


# --- inputs -------------------------------------------------------------------------------


@dataclass(frozen=True)
class AnalyticsFilters:
    provider: Provider | None = None
    selection_mode: Literal["mixed", "targeted", "all"] = "mixed"
    timing_mode: Literal["timed", "untimed", "all"] = "timed"
    pass_type: Literal["first_pass", "repeat", "mixed", "all"] = "first_pass"
    days: Literal[14, 30] | None = None


@dataclass(frozen=True)
class BlockFact:
    id: str
    eastern_date: date
    provider: Provider
    attempted: int
    correct: int
    timing_mode: TimingMode
    selection_mode: SelectionMode
    pass_type: PassType


@dataclass(frozen=True)
class MissFact:
    block_id: str
    system: SystemTag
    discipline: DisciplineTag
    is_omm: bool
    error_type: ErrorType | None
    dim1_override: str | None
    dim2_override: str | None


# --- outputs ------------------------------------------------------------------------------


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True)


class OmmRow(_Frozen):
    this_week: int
    total: int
    blocks: int
    error_split: dict[str, int]


class GridCell(_Frozen):
    system: str
    discipline: str
    misses: int
    blocks: int
    tier: Tier


class WeakTopic(_Frozen):
    label: str
    misses: int
    blocks: int
    tier: Tier
    amboss_url: str


class WeekCounts(_Frozen):
    week_start: date
    knowledge: int
    reasoning: int
    test_taking: int
    untyped: int


class WeekAccuracy(_Frozen):
    week_start: date
    correct: int
    attempted: int
    pct: float


class BlueprintRow(_Frozen):
    code: str
    label: str
    min_pct: int | None
    misses: int
    blocks: int
    tier: Tier


class AnalyticsSummary(_Frozen):
    logging_coverage_pct: float | None
    omm_row: OmmRow
    grid: list[GridCell]
    top_weak_topics: list[WeakTopic]
    error_type_trend: list[WeekCounts]
    accuracy_trend: list[WeekAccuracy]
    dim1_table: list[BlueprintRow]
    dim2_table: list[BlueprintRow]


# --- helpers ------------------------------------------------------------------------------


def amboss_search_url(label: str) -> str:
    return AMBOSS_SEARCH + quote(label, safe="")


def tier_for(misses: int) -> Tier:
    if misses < PROVISIONAL_MIN:
        return "low_n"
    if misses < FULL_MIN:
        return "provisional"
    return "full"


def week_start(day: date) -> date:
    """The Monday that starts ``day``'s week (dates are already Eastern)."""
    return day - timedelta(days=day.weekday())


def counts_as_omm(m: MissFact) -> bool:
    return m.is_omm or m.discipline == "OMM"


def _keeps(b: BlockFact, f: AnalyticsFilters, today: date) -> bool:
    if f.provider is not None and b.provider != f.provider:
        return False
    if f.selection_mode != "all" and b.selection_mode != f.selection_mode:
        return False
    if f.timing_mode != "all" and b.timing_mode != f.timing_mode:
        return False
    if f.pass_type != "all" and b.pass_type != f.pass_type:
        return False
    return f.days is None or b.eastern_date >= today - timedelta(days=f.days - 1)


def _topic(m: MissFact) -> str | None:
    if m.system == _UNKNOWN_TAG:
        return None
    if m.discipline == _UNKNOWN_TAG:
        return m.system
    return f"{m.system}{_TOPIC_SEPARATOR}{m.discipline}"


def _error_key(m: MissFact) -> str:
    return m.error_type or UNTYPED


class _Tally[K]:
    """Misses and distinct blocks per key."""

    def __init__(self) -> None:
        self.misses: Counter[K] = Counter()
        self.blocks: defaultdict[K, set[str]] = defaultdict(set)

    def add(self, key: K, m: MissFact) -> None:
        self.misses[key] += 1
        self.blocks[key].add(m.block_id)

    def counts(self, key: K) -> tuple[int, int]:
        return self.misses[key], len(self.blocks.get(key, ()))


# --- sections -----------------------------------------------------------------------------


def _coverage(blocks: Sequence[BlockFact], misses: Sequence[MissFact]) -> float | None:
    with_misses = [b.id for b in blocks if b.correct < b.attempted]
    if not with_misses:
        return None
    logged = {m.block_id for m in misses}
    covered = sum(1 for block_id in with_misses if block_id in logged)
    return round(100 * covered / len(with_misses), 1)


def _omm_row(misses: Sequence[MissFact], day_of: dict[str, date], today: date) -> OmmRow:
    omm = [m for m in misses if counts_as_omm(m)]
    this_week = week_start(today)
    split = Counter(_error_key(m) for m in omm)
    return OmmRow(
        this_week=sum(1 for m in omm if week_start(day_of[m.block_id]) == this_week),
        total=len(omm),
        blocks=len({m.block_id for m in omm}),
        error_split={key: split[key] for key in ERROR_KEYS},
    )


def _grid(misses: Sequence[MissFact]) -> list[GridCell]:
    tally = _Tally[tuple[str, str]]()
    for m in misses:
        tally.add((m.system, m.discipline), m)
    cells = []
    for system, discipline in sorted(tally.misses):
        n, blocks = tally.counts((system, discipline))
        cells.append(
            GridCell(
                system=system, discipline=discipline, misses=n, blocks=blocks, tier=tier_for(n)
            )
        )
    return cells


def _top_weak_topics(misses: Sequence[MissFact]) -> list[WeakTopic]:
    tally = _Tally[str]()
    for m in misses:
        label = _topic(m)
        if label is not None:
            tally.add(label, m)
    ranked: list[tuple[int, int, str]] = []
    for label in tally.misses:
        n, blocks = tally.counts(label)
        if tier_for(n) != "low_n" and blocks >= MIN_TOPIC_BLOCKS:
            ranked.append((n, blocks, label))
    ranked.sort(key=lambda t: (-t[0], -t[1], t[2]))
    return [
        WeakTopic(
            label=label, misses=n, blocks=b, tier=tier_for(n), amboss_url=amboss_search_url(label)
        )
        for n, b, label in ranked[:TOP_TOPICS]
    ]


def _trends(
    blocks: Sequence[BlockFact], misses: Sequence[MissFact], day_of: dict[str, date]
) -> tuple[list[WeekCounts], list[WeekAccuracy]]:
    weeks = sorted({week_start(b.eastern_date) for b in blocks})
    correct: Counter[date] = Counter()
    attempted: Counter[date] = Counter()
    for b in blocks:
        week = week_start(b.eastern_date)
        correct[week] += b.correct
        attempted[week] += b.attempted
    errors: defaultdict[date, Counter[str]] = defaultdict(Counter)
    for m in misses:
        errors[week_start(day_of[m.block_id])][_error_key(m)] += 1
    error_trend = [
        WeekCounts(
            week_start=w,
            knowledge=errors[w]["knowledge"],
            reasoning=errors[w]["reasoning"],
            test_taking=errors[w]["test_taking"],
            untyped=errors[w][UNTYPED],
        )
        for w in weeks
    ]
    accuracy_trend = [
        WeekAccuracy(
            week_start=w,
            correct=correct[w],
            attempted=attempted[w],
            pct=round(100 * correct[w] / attempted[w], 1),
        )
        for w in weeks
    ]
    return error_trend, accuracy_trend


def _blueprint_table(
    categories: Sequence[Category], codes: Iterable[tuple[str, MissFact]]
) -> list[BlueprintRow]:
    known = {c.code for c in categories}
    tally = _Tally[str]()
    for code, m in codes:
        tally.add(code if code in known else UNKNOWN, m)
    rows = []
    for code, label, min_pct in [
        *((c.code, c.label, c.min_pct) for c in categories),
        (UNKNOWN, _UNKNOWN_TAG, None),
    ]:
        n, blocks = tally.counts(code)
        rows.append(
            BlueprintRow(
                code=code, label=label, min_pct=min_pct, misses=n, blocks=blocks, tier=tier_for(n)
            )
        )
    return rows


# --- entry point --------------------------------------------------------------------------


def summarize(
    blocks: Iterable[BlockFact],
    misses: Iterable[MissFact],
    filters: AnalyticsFilters,
    today: date,
    blueprint: Blueprint,
) -> AnalyticsSummary:
    """Summarize the blocks the filters keep, and only the misses of those blocks."""
    kept = [b for b in blocks if _keeps(b, filters, today)]
    day_of = {b.id: b.eastern_date for b in kept}
    kept_misses = [m for m in misses if m.block_id in day_of]
    error_trend, accuracy_trend = _trends(kept, kept_misses, day_of)
    return AnalyticsSummary(
        logging_coverage_pct=_coverage(kept, kept_misses),
        omm_row=_omm_row(kept_misses, day_of, today),
        grid=_grid(kept_misses),
        top_weak_topics=_top_weak_topics(kept_misses),
        error_type_trend=error_trend,
        accuracy_trend=accuracy_trend,
        dim1_table=_blueprint_table(
            blueprint.dim1,
            ((dim1_for(m.is_omm, m.discipline, m.dim1_override), m) for m in kept_misses),
        ),
        dim2_table=_blueprint_table(
            blueprint.dim2, ((dim2_for(m.system, m.dim2_override), m) for m in kept_misses)
        ),
    )
