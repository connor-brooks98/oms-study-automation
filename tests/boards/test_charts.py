from __future__ import annotations

from datetime import date

from oms_hub.boards.analytics import WeekCounts
from oms_hub.boards.charts import score_line, stacked_bars
from oms_hub.boards.routes import templates


def _week(day: int, k: int = 0, r: int = 0, t: int = 0, u: int = 0, month: int = 11) -> WeekCounts:
    return WeekCounts(
        week_start=date(2026, month, day), knowledge=k, reasoning=r, test_taking=t, untyped=u
    )


def test_stacked_bar_heights_add_up_to_the_week_total() -> None:
    chart = stacked_bars([_week(30, 3, 2, 1, 1), _week(7, 5, 0, 0, 2, month=12)])
    assert [b.total for b in chart.bars] == [7, 7]
    for bar in chart.bars:
        assert abs(sum(s.h for s in bar.segments) - bar.h) < 0.11
    first = chart.bars[0]
    assert [s.series for s in first.segments] == [
        "knowledge",
        "reasoning",
        "test_taking",
        "untyped",
    ]
    # stacked contiguously from the baseline up
    assert abs(first.segments[0].y + first.segments[0].h - chart.baseline) < 0.11
    # zero-count series are omitted from segments but kept in the table
    second = chart.bars[1]
    assert [s.series for s in second.segments] == ["knowledge", "untyped"]
    assert chart.table[1] == ["Dec 7", "5", "0", "0", "2", "7"]
    assert chart.aria_label == "Missed questions by error type for 2 weeks, Nov 30 to Dec 7."


def test_single_week_and_all_zero_weeks_draw_without_dividing_by_zero() -> None:
    single = stacked_bars([_week(30, 4)])
    assert len(single.bars) == 1 and single.bars[0].w > 0
    zero = stacked_bars([_week(30), _week(7, month=12)])
    assert all(b.h == 0 and b.segments == [] for b in zero.bars)
    assert zero.y_max >= 1
    empty = stacked_bars([])
    assert empty.bars == [] and empty.aria_label


def test_score_line_places_400_and_450_threshold_lines() -> None:
    chart = score_line([(date(2026, 11, 1), 380.0), (date(2026, 12, 1), 430.0)])
    by_value = {t.value: t for t in chart.thresholds}
    assert set(by_value) == {400.0, 450.0}
    assert by_value[450.0].y < by_value[400.0].y  # higher score, higher on the page
    assert by_value[400.0].label == "400"
    assert chart.y_min <= 380 and chart.y_max >= 450
    assert len(chart.points) == 2 and chart.points[0].x < chart.points[1].x
    assert chart.table == [["Nov 1", "380"], ["Dec 1", "430"]]


def test_single_score_draws_one_point() -> None:
    chart = score_line([(date(2026, 12, 1), 421.0)])
    assert len(chart.points) == 1
    assert chart.polyline == ""
    assert 0 < chart.points[0].x < chart.width


def test_empty_points_and_explicit_range() -> None:
    chart = score_line([])
    assert chart.points == [] and chart.aria_label and chart.y_ticks
    acc = score_line([(date(2026, 12, 1), 62.5)], thresholds=(), y_range=(0, 100))
    assert acc.thresholds == [] and acc.y_min == 0 and acc.y_max == 100


def test_macros_render_svg_with_aria_label_and_no_inline_style() -> None:
    macros = templates.env.get_template("boards_charts.html").module
    bars = stacked_bars([_week(30, 3, 2, 1, 1)])
    line = score_line([(date(2026, 12, 1), 421.0), (date(2026, 12, 8), 440.0)])
    for html, chart in ((macros.bar_chart(bars), bars), (macros.line_chart(line), line)):
        assert "<svg" in html and 'role="img"' in html
        assert f'aria-label="{chart.aria_label}"' in html
        assert "style=" not in html and "<script" not in html
        assert "<details" in html and "<table" in html
    assert "chart-bar--knowledge" in macros.bar_chart(bars)
    assert "<polyline" in macros.line_chart(line)
