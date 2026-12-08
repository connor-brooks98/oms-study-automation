"""Chart geometry for the Boards pages, drawn as inline SVG by Jinja macros.

The content security policy allows no chart library, so every coordinate is computed
here (floats rounded to one decimal) and the templates only print what they are given.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date

from oms_hub.boards.analytics import WeekCounts

SERIES: tuple[str, ...] = ("knowledge", "reasoning", "test_taking", "untyped")
_MARGIN_LEFT = 40.0
_MARGIN_RIGHT = 12.0
_MARGIN_TOP = 10.0
_MARGIN_BOTTOM = 28.0
_STEPS = (1, 2, 5, 10, 20, 25, 50, 100, 200, 250, 500, 1000)


@dataclass(frozen=True)
class Tick:
    y: float
    label: str


@dataclass(frozen=True)
class Segment:
    series: str
    y: float
    h: float
    count: int


@dataclass(frozen=True)
class Bar:
    x: float
    w: float
    y: float
    h: float
    total: int
    label: str
    segments: list[Segment]


@dataclass(frozen=True)
class BarChart:
    width: int
    height: int
    baseline: float
    left: float
    right: float
    y_max: int
    y_ticks: list[Tick]
    bars: list[Bar]
    aria_label: str
    table_header: list[str]
    table: list[list[str]]


@dataclass(frozen=True)
class LinePoint:
    x: float
    y: float
    label: str
    value: float


@dataclass(frozen=True)
class ThresholdLine:
    value: float
    y: float
    x1: float
    x2: float
    label: str


@dataclass(frozen=True)
class LineChart:
    width: int
    height: int
    baseline: float
    left: float
    right: float
    y_min: float
    y_max: float
    y_ticks: list[Tick]
    points: list[LinePoint]
    polyline: str
    thresholds: list[ThresholdLine]
    aria_label: str
    table_header: list[str]
    table: list[list[str]]


def _r(value: float) -> float:
    return round(value, 1)


def _day(d: date) -> str:
    return f"{d:%b} {d.day}"


def _num(value: float) -> str:
    return f"{value:g}"


def _step(span: float, max_ticks: int = 5) -> float:
    for step in _STEPS:
        if span / step <= max_ticks:
            return float(step)
    return float(_STEPS[-1])


def stacked_bars(weeks: Sequence[WeekCounts], width: int = 640, height: int = 180) -> BarChart:
    top = _MARGIN_TOP
    baseline = float(height) - _MARGIN_BOTTOM
    plot_h = baseline - top
    left, right = _MARGIN_LEFT, float(width) - _MARGIN_RIGHT
    totals = [w.knowledge + w.reasoning + w.test_taking + w.untyped for w in weeks]
    peak = max([1, *totals])
    step = _step(peak)
    y_max = max(1, math.ceil(peak / step) * int(step))
    ticks = [
        Tick(_r(baseline - v / y_max * plot_h), str(v)) for v in range(0, y_max + 1, int(step))
    ]
    slot = (right - left) / len(weeks) if weeks else 0.0
    bar_w = _r(slot * 0.6)
    bars: list[Bar] = []
    table: list[list[str]] = []
    for i, (week, total) in enumerate(zip(weeks, totals, strict=True)):
        counts = [getattr(week, name) for name in SERIES]
        segments: list[Segment] = []
        cum = 0
        for name, count in zip(SERIES, counts, strict=True):
            if count == 0:
                continue
            lo = _r(cum / y_max * plot_h)
            cum += count
            hi = _r(cum / y_max * plot_h)
            segments.append(Segment(name, _r(baseline - hi), _r(hi - lo), count))
        bar_h = _r(total / y_max * plot_h)
        bars.append(
            Bar(
                x=_r(left + slot * i + (slot - bar_w) / 2),
                w=bar_w,
                y=_r(baseline - bar_h),
                h=bar_h,
                total=total,
                label=_day(week.week_start),
                segments=segments,
            )
        )
        table.append([_day(week.week_start), *(str(c) for c in counts), str(total)])
    if weeks:
        n = len(weeks)
        span = f"{_day(weeks[0].week_start)} to {_day(weeks[-1].week_start)}"
        aria = f"Missed questions by error type for {n} week{'s' if n != 1 else ''}, {span}."
    else:
        aria = "Missed questions by error type: no weeks logged yet."
    return BarChart(
        width=width,
        height=height,
        baseline=_r(baseline),
        left=_r(left),
        right=_r(right),
        y_max=y_max,
        y_ticks=ticks,
        bars=bars,
        aria_label=aria,
        table_header=["Week of", "Knowledge", "Reasoning", "Test-taking", "Untyped", "Total"],
        table=table,
    )


def _auto_range(values: list[float]) -> tuple[float, float]:
    if not values:
        return 0.0, 100.0
    lo, hi = min(values), max(values)
    lo_r = math.floor(lo / 50) * 50
    hi_r = math.ceil(hi / 50) * 50
    if lo_r == lo:
        lo_r -= 50
    if hi_r == hi:
        hi_r += 50
    return float(lo_r), float(hi_r)


def score_line(
    points: Sequence[tuple[date, float]],
    thresholds: tuple[float, ...] = (400, 450),
    y_range: tuple[float, float] | None = None,
    width: int = 640,
    height: int = 200,
    *,
    title: str = "Scores",
) -> LineChart:
    top = _MARGIN_TOP
    baseline = float(height) - _MARGIN_BOTTOM
    plot_h = baseline - top
    left, right = _MARGIN_LEFT, float(width) - _MARGIN_RIGHT
    ordered = sorted(points, key=lambda p: p[0])
    if y_range is not None:
        y_min, y_max = float(y_range[0]), float(y_range[1])
        if y_max <= y_min:
            y_max = y_min + 1.0
    else:
        y_min, y_max = _auto_range([*(v for _, v in ordered), *thresholds])
    span = y_max - y_min

    def y_of(value: float) -> float:
        return _r(baseline - (value - y_min) / span * plot_h)

    step = _step(span)
    first = math.ceil(y_min / step) * step
    ticks: list[Tick] = []
    tick = first
    while tick <= y_max + 1e-9:
        ticks.append(Tick(y_of(tick), _num(tick)))
        tick += step

    def x_of(d: date) -> float:
        first_day, last_day = ordered[0][0], ordered[-1][0]
        if first_day == last_day:
            return _r((left + right) / 2)
        return _r(left + (d - first_day).days / (last_day - first_day).days * (right - left))

    line_points = [LinePoint(x_of(d), y_of(v), _day(d), v) for d, v in ordered]
    polyline = " ".join(f"{p.x},{p.y}" for p in line_points) if len(line_points) > 1 else ""
    lines = [
        ThresholdLine(float(t), y_of(t), _r(left), _r(right), _num(t))
        for t in thresholds
        if y_min <= t <= y_max
    ]
    n = len(ordered)
    if n:
        aria = (
            f"{title} for {n} entr{'ies' if n != 1 else 'y'}, "
            f"{_day(ordered[0][0])} to {_day(ordered[-1][0])}."
        )
    else:
        aria = f"{title}: nothing logged yet."
    return LineChart(
        width=width,
        height=height,
        baseline=_r(baseline),
        left=_r(left),
        right=_r(right),
        y_min=y_min,
        y_max=y_max,
        y_ticks=ticks,
        points=line_points,
        polyline=polyline,
        thresholds=lines,
        aria_label=aria,
        table_header=["Date", "Value"],
        table=[[_day(d), _num(v)] for d, v in ordered],
    )
