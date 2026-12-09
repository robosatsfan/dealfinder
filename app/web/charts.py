"""Tiny server-side SVG chart for price history (no JS, no build step)."""

from __future__ import annotations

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
