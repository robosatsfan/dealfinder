from __future__ import annotations

from datetime import datetime, timedelta, timezone

from app.web.charts import line_chart


def test_empty_chart():
    assert line_chart([]) is None
    assert line_chart([(datetime.now(timezone.utc), 0)]) is None


def test_single_point_is_centered():
    chart = line_chart([(datetime.now(timezone.utc), 100)])
    assert chart is not None
    assert chart.count == 1
    y = float(chart.polyline.split(",")[1])
    assert chart.padding < y < chart.plot_bottom


def test_prices_map_inverted():
    now = datetime.now(timezone.utc)
    chart = line_chart([(now - timedelta(days=2), 100), (now - timedelta(days=1), 200), (now, 300)])
    assert chart is not None
    ys = [float(pair.split(",")[1]) for pair in chart.polyline.split(" ")]
    assert ys[0] > ys[-1]  # higher price = higher on screen (smaller y)
    assert chart.min_price == 100 and chart.max_price == 300
    assert chart.area.startswith(f"{chart.plot_left:.1f},{chart.plot_bottom:.1f}")


def test_median_line_inside_plot():
    now = datetime.now(timezone.utc)
    chart = line_chart(
        [(now - timedelta(days=3), 400), (now - timedelta(days=2), 500), (now, 600)],
        median=500,
    )
    assert chart is not None
    assert chart.median == 500
    assert chart.median_y is not None
    assert chart.padding <= chart.median_y <= chart.plot_bottom


def test_unsorted_input_is_sorted():
    now = datetime.now(timezone.utc)
    chart = line_chart([(now, 300), (now - timedelta(days=1), 200)])
    assert chart is not None
    assert chart.start < chart.end
