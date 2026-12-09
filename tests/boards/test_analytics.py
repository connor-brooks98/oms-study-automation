from __future__ import annotations

from collections.abc import Sequence
from datetime import date

from oms_hub.boards.analytics import (
    AnalyticsFilters,
    AnalyticsSummary,
    BlockFact,
    MissFact,
    amboss_search_url,
    summarize,
)
from oms_hub.boards.blueprint import load_blueprint
from oms_hub.boards.clock import eastern_date
from oms_hub.boards.schemas import (
    DisciplineTag,
    ErrorType,
    PassType,
    Provider,
    SelectionMode,
    SystemTag,
    TimingMode,
)

TODAY = date(2026, 12, 8)  # a Tuesday; its week starts Monday Dec 7


def block(
    block_id: str,
    *,
    day: date = TODAY,
    provider: Provider = "truelearn",
    attempted: int = 40,
    correct: int = 30,
    timing_mode: TimingMode = "timed",
    selection_mode: SelectionMode = "mixed",
    pass_type: PassType = "first_pass",
) -> BlockFact:
    return BlockFact(
        id=block_id,
        eastern_date=day,
        provider=provider,
        attempted=attempted,
        correct=correct,
        timing_mode=timing_mode,
        selection_mode=selection_mode,
        pass_type=pass_type,
    )


def miss(
    block_id: str,
    system: SystemTag = "Cardio",
    discipline: DisciplineTag = "Unknown",
    *,
    is_omm: bool = False,
    error_type: ErrorType | None = None,
    dim1_override: str | None = None,
    dim2_override: str | None = None,
) -> MissFact:
    return MissFact(
        block_id=block_id,
        system=system,
        discipline=discipline,
        is_omm=is_omm,
        error_type=error_type,
        dim1_override=dim1_override,
        dim2_override=dim2_override,
    )


def run(
    blocks: Sequence[BlockFact],
    misses: Sequence[MissFact],
    filters: AnalyticsFilters | None = None,
    today: date = TODAY,
) -> AnalyticsSummary:
    return summarize(blocks, misses, filters or AnalyticsFilters(), today, load_blueprint())


def spread(
    system: SystemTag, discipline: DisciplineTag, count: int, block_ids: Sequence[str]
) -> list[MissFact]:
    return [miss(block_ids[i % len(block_ids)], system, discipline) for i in range(count)]


def grid_misses(summary: AnalyticsSummary) -> dict[tuple[str, str], int]:
    return {(c.system, c.discipline): c.misses for c in summary.grid}


# --- Review Focus 1: no pooling across modes -------------------------------------------


def test_default_filters_drop_targeted_untimed_and_repeat_blocks() -> None:
    blocks = [
        block("mixed"),
        block("targeted", selection_mode="targeted"),
        block("untimed", timing_mode="untimed"),
        block("repeat", pass_type="repeat"),
        block("mixedpass", pass_type="mixed"),
        block("targeted-unlogged", selection_mode="targeted"),  # has misses, none logged
    ]
    misses = [
        miss("mixed", "Cardio"),
        *spread("Renal", "Path", 12, ["targeted"]),
        miss("untimed", "GI"),
        miss("repeat", "Endo"),
        miss("mixedpass", "Derm"),
    ]
    summary = run(blocks, misses)
    assert grid_misses(summary) == {("Cardio", "Unknown"): 1}
    # Only the mixed block counts: 1 of 1 block with misses is covered.
    assert summary.logging_coverage_pct == 100.0
    assert [(w.correct, w.attempted) for w in summary.accuracy_trend] == [(30, 40)]
    assert summary.error_type_trend[0].untyped == 1

    pooled = run(
        blocks, misses, AnalyticsFilters(selection_mode="all", timing_mode="all", pass_type="all")
    )
    # 5 of 6 blocks with misses have logged QIDs once every mode is let in.
    assert pooled.logging_coverage_pct == 83.3


def test_review_focus_1_targeted_block_hidden_until_the_filter_picks_it() -> None:
    targeted_ids = ["targeted-1", "targeted-2"]
    blocks = [
        block("timed-mixed", day=date(2026, 12, 1)),
        *[block(i, selection_mode="targeted", correct=10) for i in targeted_ids],
        block("targeted-unlogged", selection_mode="targeted", correct=10),  # no QIDs logged
    ]
    misses = [
        miss("timed-mixed", "Cardio", error_type="knowledge"),
        *[miss(targeted_ids[i % 2], "Renal", "Path", error_type="reasoning") for i in range(25)],
    ]
    default = run(blocks, misses)
    assert ("Renal", "Path") not in grid_misses(default)
    assert default.logging_coverage_pct == 100.0
    assert [w.week_start for w in default.accuracy_trend] == [date(2026, 11, 30)]
    assert sum(w.reasoning for w in default.error_type_trend) == 0
    assert all(t.label != "Renal · Path" for t in default.top_weak_topics)

    targeted = run(blocks, misses, AnalyticsFilters(selection_mode="targeted"))
    assert grid_misses(targeted) == {("Renal", "Path"): 25}
    assert [(t.label, t.misses, t.blocks) for t in targeted.top_weak_topics] == [
        ("Renal · Path", 25, 2)
    ]
    assert targeted.logging_coverage_pct == 66.7  # 2 of 3 targeted blocks with misses
    assert [w.week_start for w in targeted.accuracy_trend] == [date(2026, 12, 7)]
    assert targeted.error_type_trend[0].reasoning == 25

    both = run(blocks, misses, AnalyticsFilters(selection_mode="all"))
    assert grid_misses(both) == {("Cardio", "Unknown"): 1, ("Renal", "Path"): 25}
    assert both.logging_coverage_pct == 75.0  # 3 of 4


def test_provider_and_all_filters_widen_the_view() -> None:
    blocks = [
        block("tl"),
        block("uw", provider="uworld"),
        block("rep", provider="uworld", pass_type="repeat", timing_mode="untimed"),
    ]
    misses = [miss("tl", "Cardio"), miss("uw", "GI"), miss("rep", "MSK")]
    uworld = run(blocks, misses, AnalyticsFilters(provider="uworld"))
    assert grid_misses(uworld) == {("GI", "Unknown"): 1}
    everything = run(
        blocks,
        misses,
        AnalyticsFilters(provider="uworld", timing_mode="all", pass_type="all"),
    )
    assert grid_misses(everything) == {("GI", "Unknown"): 1, ("MSK", "Unknown"): 1}


# --- Sample-size tiers and ranking -------------------------------------------------------


def test_tiers_at_9_10_19_and_20_misses() -> None:
    ids = ["b1", "b2"]
    blocks = [block(i, attempted=100, correct=0) for i in ids]
    misses = [
        *spread("Cardio", "Unknown", 9, ids),
        *spread("Resp", "Unknown", 10, ids),
        *spread("Renal", "Unknown", 19, ids),
        *spread("GI", "Unknown", 20, ids),
    ]
    tiers = {c.system: c.tier for c in run(blocks, misses).grid}
    assert tiers == {"Cardio": "low_n", "Resp": "provisional", "Renal": "provisional", "GI": "full"}


def test_low_n_and_single_block_topics_are_never_ranked() -> None:
    ids = ["b1", "b2", "b3"]
    blocks = [block(i, attempted=100, correct=0) for i in ids]
    misses = [
        *spread("Cardio", "Pharm", 9, ids),  # low N, three blocks
        *spread("Renal", "Path", 30, ["b1"]),  # plenty of misses, one block
        *spread("GI", "Unknown", 12, ids),  # ranks: provisional, three blocks
        *spread("Unknown", "Pharm", 40, ids),  # unknown system: never ranked
    ]
    summary = run(blocks, misses)
    assert [t.label for t in summary.top_weak_topics] == ["GI"]
    only = summary.top_weak_topics[0]
    assert (only.misses, only.blocks, only.tier) == (12, 3, "provisional")
    assert only.amboss_url == "https://next.amboss.com/us/search?q=GI"


def test_top_three_are_ranked_by_misses_then_blocks_then_label() -> None:
    ids = ["b1", "b2", "b3"]
    blocks = [block(i, attempted=200, correct=0) for i in ids]
    misses = [
        *spread("Cardio", "Pharm", 15, ["b1", "b2"]),
        *spread("Resp", "Physio", 15, ids),
        *spread("Endo", "Biochem", 25, ids),
        *spread("Neuro", "Path", 11, ids),
        *spread("Derm", "Path", 11, ids),
    ]
    labels = [t.label for t in run(blocks, misses).top_weak_topics]
    assert labels == ["Endo · Biochem", "Resp · Physio", "Cardio · Pharm"]


# --- Review Focus 2: OMM ------------------------------------------------------------------


def test_omm_counts_in_its_row_and_its_system_cell() -> None:
    blocks = [block("b1")]
    misses = [miss("b1", "GI", "Pharm", is_omm=True, error_type="knowledge")]
    summary = run(blocks, misses)
    assert grid_misses(summary) == {("GI", "Pharm"): 1}
    assert (summary.omm_row.total, summary.omm_row.this_week, summary.omm_row.blocks) == (1, 1, 1)
    assert summary.omm_row.error_split == {
        "knowledge": 1,
        "reasoning": 0,
        "test_taking": 0,
        "untyped": 0,
    }
    dim1 = {r.code: r.misses for r in summary.dim1_table}
    dim2 = {r.code: r.misses for r in summary.dim2_table}
    assert dim1["opp_omt"] == 1
    assert dim1["unknown"] == 0
    assert dim2["gi_nutrition"] == 1


def test_discipline_omm_without_flag_counts_as_omm() -> None:
    blocks = [block("b1"), block("b2", day=date(2026, 12, 1))]
    misses = [
        miss("b1", "MSK", "OMM", is_omm=False),
        miss("b2", "Neuro", "OMM", error_type="reasoning"),
        miss("b2", "Cardio", "Pharm"),
    ]
    summary = run(blocks, misses)
    row = summary.omm_row
    assert (row.total, row.this_week, row.blocks) == (2, 1, 2)
    assert row.error_split == {"knowledge": 0, "reasoning": 1, "test_taking": 0, "untyped": 1}
    dim1 = {r.code: r.misses for r in summary.dim1_table}
    assert dim1["opp_omt"] == 2
    assert dim1["unknown"] == 1


# --- Review Focus 4: empty and Low N ----------------------------------------------------


def test_review_focus_4_no_blocks_gives_an_empty_honest_summary() -> None:
    summary = run([], [])
    assert summary.logging_coverage_pct is None
    assert summary.grid == []
    assert summary.top_weak_topics == []
    assert summary.error_type_trend == []
    assert summary.accuracy_trend == []
    assert (summary.omm_row.total, summary.omm_row.this_week, summary.omm_row.blocks) == (0, 0, 0)
    bp = load_blueprint()
    assert len(summary.dim1_table) == len(bp.dim1) + 1
    assert all(r.misses == 0 and r.tier == "low_n" for r in summary.dim1_table)


def test_review_focus_4_only_low_n_cells_leave_top_three_short() -> None:
    blocks = [block("b1", attempted=10, correct=10), block("b2")]
    misses = [miss("b2", "Cardio"), miss("b2", "GI"), miss("b2", "GI")]
    summary = run(blocks, misses)
    assert summary.top_weak_topics == []
    assert {c.tier for c in summary.grid} == {"low_n"}
    assert summary.accuracy_trend[0].pct == 80.0


def test_coverage_ignores_perfect_blocks_and_is_none_without_misses() -> None:
    perfect = [block("p1", attempted=20, correct=20), block("p2", attempted=10, correct=10)]
    assert run(perfect, []).logging_coverage_pct is None

    blocks = [*perfect, block("m1"), block("m2"), block("m3")]
    summary = run(blocks, [miss("m1"), miss("m1"), miss("m3")])
    assert summary.logging_coverage_pct == 66.7  # 2 of 3 blocks with misses, perfect ones left out


# --- Eastern dates and weeks ------------------------------------------------------------


def test_last_30_days_uses_eastern_dates() -> None:
    # 30 days ending Dec 8 starts Nov 9 (Eastern).
    late_evening = eastern_date("2026-11-09T03:30:00Z")  # 22:30 on Nov 8 in New York
    just_after_midnight = eastern_date("2026-11-09T05:30:00Z")  # 00:30 on Nov 9 in New York
    assert (late_evening, just_after_midnight) == (date(2026, 11, 8), date(2026, 11, 9))
    blocks = [block("old", day=late_evening), block("new", day=just_after_midnight)]
    misses = [miss("old", "Cardio"), miss("new", "GI")]

    last_30 = run(blocks, misses, AnalyticsFilters(days=30))
    assert grid_misses(last_30) == {("GI", "Unknown"): 1}
    assert grid_misses(run(blocks, misses)) == {("Cardio", "Unknown"): 1, ("GI", "Unknown"): 1}

    last_14 = run([block("edge", day=date(2026, 11, 25))], [], AnalyticsFilters(days=14))
    assert [w.week_start for w in last_14.accuracy_trend] == [date(2026, 11, 23)]
    outside = run([block("out", day=date(2026, 11, 24))], [], AnalyticsFilters(days=14))
    assert outside.accuracy_trend == []


def test_trends_group_by_eastern_monday_week() -> None:
    sunday_night = eastern_date("2026-12-07T03:00:00Z")  # 22:00 Sunday Dec 6 in New York
    assert sunday_night == date(2026, 12, 6)
    blocks = [
        block("sun", day=sunday_night, attempted=10, correct=5),
        block("mon", day=date(2026, 12, 7), attempted=20, correct=15),
        block("tue", day=TODAY, attempted=30, correct=20),
        block("early", day=date(2026, 11, 16), attempted=3, correct=1),
    ]
    misses = [
        miss("sun", error_type="test_taking"),
        miss("mon", error_type="knowledge"),
        miss("tue", error_type="knowledge"),
        miss("tue"),
    ]
    summary = run(blocks, misses)
    assert [(w.week_start, w.correct, w.attempted, w.pct) for w in summary.accuracy_trend] == [
        (date(2026, 11, 16), 1, 3, 33.3),
        (date(2026, 11, 30), 5, 10, 50.0),
        (date(2026, 12, 7), 35, 50, 70.0),
    ]
    counts = {
        w.week_start: (w.knowledge, w.reasoning, w.test_taking, w.untyped)
        for w in summary.error_type_trend
    }
    assert counts == {
        date(2026, 11, 16): (0, 0, 0, 0),
        date(2026, 11, 30): (0, 0, 1, 0),
        date(2026, 12, 7): (2, 0, 0, 1),
    }


# --- AMBOSS link and blueprint tables -----------------------------------------------------


def test_amboss_url_encodes_the_label() -> None:
    assert (
        amboss_search_url("Heme/Onc · Pharm")
        == "https://next.amboss.com/us/search?q=Heme%2FOnc%20%C2%B7%20Pharm"
    )


def test_dimensions_are_reported_separately_with_unknown_last() -> None:
    bp = load_blueprint()
    blocks = [block("b1"), block("b2")]
    misses = [
        miss("b1", "Cardio", "Path"),
        miss("b2", "Heme/Onc", "Pharm"),
        miss("b1", "Immuno"),
        miss("b2", "Renal", dim1_override="patient_care", dim2_override="community_health"),
    ]
    summary = run(blocks, misses)
    assert [r.code for r in summary.dim1_table] == [c.code for c in bp.dim1] + ["unknown"]
    assert [r.code for r in summary.dim2_table] == [c.code for c in bp.dim2] + ["unknown"]
    unknown2 = summary.dim2_table[-1]
    assert (unknown2.label, unknown2.min_pct) == ("Unknown", None)
    assert summary.dim2_table[0].min_pct == 13  # msk, a minimum, carried as given

    dim1 = {r.code: (r.misses, r.blocks) for r in summary.dim1_table}
    dim2 = {r.code: (r.misses, r.blocks) for r in summary.dim2_table}
    assert dim1["patient_care"] == (1, 1)
    assert dim1["unknown"] == (3, 2)
    assert dim2["cardio_heme"] == (2, 2)
    assert dim2["community_health"] == (1, 1)
    assert dim2["gu_renal_breast"] == (0, 0)
    assert dim2["unknown"] == (1, 1)
    # Each dimension accounts for every miss once; they are never summed together.
    assert sum(m for m, _ in dim1.values()) == len(misses)
    assert sum(m for m, _ in dim2.values()) == len(misses)


def test_summary_serializes_to_json() -> None:
    summary = run([block("b1")], [miss("b1", "GI", "Pharm", is_omm=True)])
    data = summary.model_dump(mode="json")
    assert data["accuracy_trend"][0]["week_start"] == "2026-12-07"
    assert data["grid"][0] == {
        "system": "GI",
        "discipline": "Pharm",
        "misses": 1,
        "blocks": 1,
        "tier": "low_n",
    }
