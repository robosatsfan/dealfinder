"""Tiny server-side SVG charts (no JS, no build step)."""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime


@dataclass
class Chart:
    width: int
    height: int
    padding: int
    polyline: str
    area: str
    count: int
    min_price: float
    max_price: float
    median: float | None
    median_y: float | None
    start: datetime
    end: datetime

    @property
    def plot_left(self) -> int:
        return self.padding

    @property
    def plot_right(self) -> int:
        return self.width - self.padding

    @property
    def plot_bottom(self) -> int:
        return self.height - self.padding


def line_chart(
    points: list[tuple[datetime, float]],
    *,
    width: int = 680,
    height: int = 220,
    padding: int = 30,
    median: float | None = None,
) -> Chart | None:
    data = sorted((dt, float(price)) for dt, price in points if price and price > 0)
    if not data:
        return None

    left, right = padding, width - padding
    top, bottom = padding, height - padding
    inner_w = max(1, right - left)
    inner_h = max(1, bottom - top)

    times = [dt.timestamp() for dt, _ in data]
    prices = [price for _, price in data]
    t_min, t_max = min(times), max(times)
    p_min, p_max = min(prices), max(prices)

    if t_max == t_min:
        xs = [left + inner_w * (i / max(1, len(data) - 1)) for i in range(len(data))]
    else:
        xs = [left + inner_w * (t - t_min) / (t_max - t_min) for t in times]

    if p_max == p_min:
        ys = [top + inner_h / 2 for _ in prices]
    else:
        pad = (p_max - p_min) * 0.08 or 1
        low, high = p_min - pad, p_max + pad
        ys = [bottom - inner_h * (p - low) / (high - low) for p in prices]

    polyline = " ".join(f"{x:.1f},{y:.1f}" for x, y in zip(xs, ys))
    area = (
        f"{xs[0]:.1f},{bottom:.1f} "
        + polyline
        + f" {xs[-1]:.1f},{bottom:.1f}"
    )

    median_y = None
    if median and p_max != p_min:
        pad = (p_max - p_min) * 0.08 or 1
        low, high = p_min - pad, p_max + pad
        median_y = bottom - inner_h * (median - low) / (high - low)
        median_y = max(top, min(bottom, median_y))

    return Chart(
        width=width,
        height=height,
        padding=padding,
        polyline=polyline,
        area=area,
        count=len(data),
        min_price=round(p_min, 2),
        max_price=round(p_max, 2),
        median=round(median, 2) if median else None,
        median_y=round(median_y, 1) if median_y is not None else None,
        start=data[0][0],
        end=data[-1][0],
    )


@dataclass
class BarRect:
    x: float
    y: float
    width: float
    height: float
    color: str
    title: str


@dataclass
class GroupedBarChart:
    width: int
    height: int
    padding: int
    bars: list[BarRect]
    x_labels: list[tuple[float, str]]
    grid_lines: list[tuple[float, str]]
    max_value: int

    @property
    def plot_bottom(self) -> int:
        return self.height - self.padding

    @property
    def plot_right(self) -> int:
        return self.width - self.padding


def grouped_bar_chart(
    labels: list[str],
    series: list[tuple[str, list[int | float], str]],
    *,
    width: int = 680,
    height: int = 220,
    padding: int = 30,
) -> GroupedBarChart | None:
    """Side-by-side bars, one group per label.

    `series` is a list of ``(name, values, color)`` triples. Values are counts
    (offers, wanted ads, ...) and all series share one y-axis so they can be
    compared directly. Labels are thinned out automatically on small screens.
    """
    if not labels or not series:
        return None

    values = [max(0.0, float(value)) for _, items, _ in series for value in items]
    max_raw = max(values, default=0)
    max_value = max(1, int(math.ceil(max_raw)))
    if max_raw == 0:
        return None

    left, right = padding, width - padding
    top, bottom = padding, height - padding
    inner_w = max(1, right - left)
    inner_h = max(1, bottom - top)

    group_w = inner_w / len(labels)
    group_pad = group_w * 0.12
    slot_w = max(1.0, group_w - group_pad * 2)
    bar_w = max(0.8, slot_w / len(series))

    bars: list[BarRect] = []
    for index, label in enumerate(labels):
        group_x = left + index * group_w + group_pad
        for series_index, (name, items, color) in enumerate(series):
            value = float(items[index]) if index < len(items) else 0.0
            bar_h = inner_h * value / max_value
            bars.append(
                BarRect(
                    x=round(group_x + series_index * bar_w, 1),
                    y=round(bottom - bar_h, 1),
                    width=round(max(0.5, bar_w * 0.88), 1),
                    height=round(bar_h, 1),
                    color=color,
                    title=f"{label} · {name}: {value:g}",
                )
            )

    # Show at most ~12 x labels; always anchor them to the group centre.
    step = max(1, math.ceil(len(labels) / 12))
    x_labels = [
        (round(left + (index + 0.5) * group_w, 1), labels[index])
        for index in range(0, len(labels), step)
    ]

    grid_lines: list[tuple[float, str]] = []
    steps = 4 if max_value >= 4 else max_value
    for tick in range(steps + 1):
        value = max_value * tick / steps
        grid_lines.append(
            (round(bottom - inner_h * tick / steps, 1), f"{value:g}")
        )

    return GroupedBarChart(
        width=width,
        height=height,
        padding=padding,
        bars=bars,
        x_labels=x_labels,
        grid_lines=grid_lines,
        max_value=max_value,
    )
