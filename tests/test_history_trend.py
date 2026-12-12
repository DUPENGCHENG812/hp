"""History trend unit conversion and invalid-span handling."""

from math import isnan

import pytest

from hp_atp.acquisition.trend_buffer import LiveTrendBuffer
from hp_atp.gui.archive_page import (history_append, history_bucket_ms, history_capacity, history_display,
                                     history_gap_seconds, history_metadata, history_series)
from hp_atp.models.circuit_analysis import Formula


def test_history_display_separates_absolute_temperature_from_difference():
    assert history_display("sa_temperature", "K")[0] == "°C"
    assert history_display("high", "Pa")[0] == "MPa(a)"
    assert history_display("high", "Pa")[1](2_000_000) == 2.0
    assert history_display("sh", "K")[0] == "K"
    assert history_display("sh", "K")[2] is True
    assert history_display("approach", "K")[0] == "K"
    assert history_display("sc", "K")[0] == "K"


def test_history_display_prefers_archived_configuration_metadata():
    unit, transform, delta = history_display(
        "formula:superheat", "K", {"name": "過熱度", "unit": "K", "kind": "formula", "delta": True})
    assert unit == "K" and delta is True and transform(5) == 5
    unit, transform, delta = history_display(
        "formula:absolute", "K", {"name": "Abs", "unit": "K", "kind": "formula", "delta": False})
    assert unit == "K" and delta is False and transform(300.0) == 300.0
    unit, transform, delta = history_display(
        "formula:absolute_c", "K", {"name": "Abs C", "unit": "°C", "kind": "formula", "delta": False})
    assert unit == "°C" and delta is False and transform(300.0) == pytest.approx(26.85)
    unit, transform, delta = history_display(
        "sa_temperature", "K", {"name": "SA 温度", "unit": "°C", "kind": "temperature", "delta": False})
    assert unit == "°C" and delta is False
    assert transform(300.0) == pytest.approx(26.85)
    unit, transform, delta = history_display(
        "high", "Pa", {"name": "高圧", "unit": "MPa(a)", "kind": "pressure", "delta": False})
    assert unit == "MPa(a)" and transform(2e6) == 2.0


def test_history_metadata_reads_configs_and_ignores_legacy_shapes():
    class StubArchive:
        def list(self, table, *, run_id=None):
            assert table == "configs" and run_id == "run-1"
            return [
                {"id": "cfg-1", "values": {"registry": {
                    "items": [{"id": "high", "name": "高圧", "unit": "Pa", "display_unit": "MPa(a)",
                               "kind": "pressure"}],
                    "analysis": {"formulas": [
                        {"key": "superheat", "name": "過熱度", "unit": "K", "difference": True},
                        {"key": "temperature", "name": "温度", "unit": "K", "difference": False},
                    ]},
                }}},
                {"id": "cfg-2", "values": {"registry": {
                    "items": [{"id": "high", "name": "高圧", "unit": "Pa", "display_unit": "kPa",
                               "kind": "pressure"}],
                    "analysis": {},
                }}},
                ["legacy"],
            ]

    metadata = history_metadata(StubArchive(), ["run-1"])
    assert metadata[("run-1", "cfg-1", "high")]["unit"] == "MPa(a)"
    assert metadata[("run-1", "cfg-2", "high")]["unit"] == "kPa"
    assert metadata[("run-1", "cfg-1", "superheat")]["delta"] is True
    assert metadata[("run-1", "cfg-1", "temperature")]["delta"] is False
    assert metadata[("run-1", "cfg-2", "high")]["unit"] == "kPa"


def test_history_series_keeps_invalid_rows_as_nan():
    rows = [
        ("run-1", "cfg-1", "high", "2026-01-01T00:00:00+00:00", 4.5e6, "Pa", 1, None),
        ("run-1", "cfg-1", "high", "2026-01-01T00:00:01+00:00", None, "Pa", 0, "stale"),
        ("run-1", "cfg-1", "high", "2026-01-01T00:00:02+00:00", 4.6e6, "Pa", 1, None),
    ]
    points = history_series(rows)[("run-1", "cfg-1", "high", "Pa")]
    assert len(points) == 3
    assert isnan(points[1][1])
    assert points[0][1] == 4.5e6 and points[2][1] == 4.6e6


def test_unknown_unit_pairs_keep_the_source_label():
    unit, transform, _ = history_display("rpm", "rpm", {"unit": "kg/h"})
    assert unit == "rpm"
    assert transform(950) == 950


def test_formula_difference_is_an_explicit_attribute():
    delta = Formula("過熱度", "a - b", "K", "sh_custom", difference=True)
    absolute = Formula("温度", "a", "K", "absolute", difference=False)
    assert delta.difference is True and absolute.difference is False
    with pytest.raises(Exception):
        Formula("bad", "a", "K", "bad", difference="yes")


def test_history_gap_uses_millisecond_bucket_units():
    assert history_bucket_ms(86_400) == 72_000
    assert history_gap_seconds(72_000) == pytest.approx(216.0)
    assert history_bucket_ms(300) == 1_000
    assert history_gap_seconds(1_000) == pytest.approx(3.0)


def test_history_append_keeps_continuous_data_and_inserts_one_gap():
    points = [(second, 1.0) for second in range(0, 86_400, 60)]
    gap = history_gap_seconds(history_bucket_ms(86_400))
    groups = {("run", "cfg", "high", "Pa"): points}
    capacity = history_capacity(groups, gap)
    buffer = LiveTrendBuffer(capacity)
    history_append(buffer, "high", points, gap)
    assert buffer.series["high"].size == len(points)
    assert not any(isnan(value) for value in buffer.series["high"].window(float("-inf"))[1])

    missing = [(second, value) for second, value in points if not 3000 <= second < 4800]
    groups = {("run", "cfg", "high", "Pa"): missing}
    capacity = history_capacity(groups, gap)
    buffer = LiveTrendBuffer(capacity)
    history_append(buffer, "high", missing, gap)
    _, values = buffer.series["high"].window(float("-inf"))
    assert sum(isnan(value) for value in values) == 1
    assert buffer.series["high"].size == len(missing) + 1
    assert buffer.series["high"].size <= capacity  # no ring overwrite of early points


def test_history_capacity_counts_inserted_nan_gaps():
    groups = {("run", "cfg", "high", "Pa"): [(0.0, 1.0), (1.0, 2.0), (100.0, 3.0)]}
    assert history_capacity(groups, 10.0) == 6  # 3 points + 1 gap row + 2 headroom
