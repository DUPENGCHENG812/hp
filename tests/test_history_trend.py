"""History trend unit conversion and invalid-span handling."""

from math import isnan

from hp_atp.gui.archive_page import history_display, history_series


def test_history_display_separates_absolute_temperature_from_difference():
    assert history_display("sa_temperature", "K")[0] == "°C"
    assert history_display("high", "Pa")[0] == "MPa(a)"
    assert history_display("high", "Pa")[1](2_000_000) == 2.0
    assert history_display("sh", "K")[0] == "K"
    assert history_display("sh", "K")[2] is True
    assert history_display("approach", "K")[0] == "K"
    assert history_display("sc", "K")[0] == "K"


def test_history_series_keeps_invalid_rows_as_nan():
    rows = [
        ("run-1", "high", "2026-01-01T00:00:00+00:00", 4.5e6, "Pa", 1, None),
        ("run-1", "high", "2026-01-01T00:00:01+00:00", None, "Pa", 0, "stale"),
        ("run-1", "high", "2026-01-01T00:00:02+00:00", 4.6e6, "Pa", 1, None),
    ]
    points = history_series(rows)[("run-1", "high", "Pa")]
    assert len(points) == 3
    assert isnan(points[1][1])
    assert points[0][1] == 4.5e6 and points[2][1] == 4.6e6
