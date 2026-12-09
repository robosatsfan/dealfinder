from __future__ import annotations

from datetime import datetime, timedelta, timezone

from app.web.charts import grouped_bar_chart, line_chart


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


def test_grouped_bars_one_per_series_and_label():
    chart = grouped_bar_chart(
        ["a", "b"],
        [("offers", [2, 4], "red"), ("wanted", [1, 0], "gold")],
    )
    assert chart is not None
    assert chart.max_value == 4
    assert len(chart.bars) == 4
    # Taller value -> smaller y and larger height.
    offers = [bar for bar in chart.bars if bar.title.startswith("b · offers")]
    assert offers and offers[0].height > 0
    wanted = [bar for bar in chart.bars if bar.title.startswith("b · wanted")]
    assert wanted and wanted[0].height == 0
    assert chart.bars[0].width >= 0.5


def test_grouped_bars_labels_are_thinned():
    labels = [f"d{i}" for i in range(60)]
    chart = grouped_bar_chart(labels, [("x", [1] * 60, "red")])
    assert chart is not None
    assert len(chart.x_labels) <= 12
    assert chart.x_labels[0][1] == "d0"


def test_grouped_bars_empty_and_all_zero():
    assert grouped_bar_chart([], [("x", [], "red")]) is None
    assert grouped_bar_chart(["a"], [("x", [0], "red")]) is None
