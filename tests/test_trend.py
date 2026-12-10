import os
from threading import Event

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np
import pytest
from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QEnterEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QFileDialog, QInputDialog

from hp_atp.acquisition.trend_buffer import TrendBuffer
from hp_atp.gui import trend


def test_window_decimation_preserves_peaks_gaps_and_ring_order():
    buffer = TrendBuffer(10_000)
    for index in range(15_000):
        value = {10_025: 100, 10_027: -100, 10_030: float("nan")}.get(index, 1)
        buffer.append("high", index, value)
    recent_t, recent_v = buffer.display_data("high", 14_990)
    assert recent_t.tolist() == list(range(14_990, 15_000))
    assert recent_v.tolist() == [1] * 10
    times, values = buffer.display_data("high", float("-inf"), limit=300)
    assert len(times) <= 300
    assert times[[0, -1]].tolist() == [5000, 14_999]
    assert all(np.diff(times) > 0)
    assert np.nanmin(values) == -100 and np.nanmax(values) == 100
    assert np.isnan(values).any()


def test_history_switch_discards_stale_and_failed_reads(monkeypatch, tmp_path):
    app = QApplication.instance() or QApplication([])
    started = Event()
    release = Event()
    calls = []

    def load(path, selected, cancel):
        name = path.parent.name
        calls.append(name)
        if name == "Experiment_B":
            started.set()
            assert release.wait(3)
            assert cancel.is_set()
            return make_trace(200)
        if name == "Experiment_C":
            raise OSError("unreadable")
        return make_trace(100)

    def make_trace(value):
        series = TrendBuffer(8)
        series.append("high", 1_700_000_000, value)
        return series

    monkeypatch.setattr(trend, "read_history", load)
    page = trend.TrendPage(lambda key: key, {"high": ("High", "Pa", float)})

    def select(name):
        page.load(tmp_path / name / "measurements.csv")

    def complete():
        page.pending[1].exception(timeout=3)
        page.poll_history()
        page.draw()

    try:
        select("Experiment_A")
        complete()
        assert page.curves["high"].getData()[1].tolist() == [100]
        assert page.export_button.isEnabled()

        custom = page.span.findData(-1)
        monkeypatch.setattr(QInputDialog, "getInt", lambda *_: (12, True))
        page.span.setCurrentIndex(custom)
        page.select_custom_span(custom)
        page.draw()
        assert page.custom_minutes == 12
        assert page.export_button.isEnabled()

        page.pause.setChecked(True)
        select("Experiment_B")
        assert started.wait(3)
        assert not page.export_button.isEnabled()
        assert page.curves["high"].getData()[1] is None
        select("Discarded")
        select("Experiment_C")
        release.set()
        complete()
        complete()

        assert calls == ["Experiment_A", "Experiment_B", "Experiment_C"]
        assert "Experiment_C" in page.message.text()
        assert not page.export_button.isEnabled()
        assert page.curves["high"].getData()[1] is None
        def reject_picker(*_):
            raise AssertionError("Export picker opened for stale data")

        monkeypatch.setattr(QFileDialog, "getSaveFileName", reject_picker)
        page.export()
    finally:
        release.set()
        page.close_worker()
        app.processEvents()


def test_selected_traces_use_linked_axes_and_show_samples_with_shift():
    app = QApplication.instance() or QApplication([])
    variables = {"high": ("High", "MPa", float), "low": ("Low", "MPa", float),
                 "temp": ("Temperature", "°C", lambda value: value - 273.15),
                 "power": ("Power", "W", float)}
    page = trend.TrendPage(lambda key: key, variables)
    page.resize(850, 530)
    page.show()
    app.processEvents()
    try:
        page.choose_channels()
        assert page.channel_picker.isVisible()
        for index in (2, 3):
            page.list.item(index).setCheckState(Qt.CheckState.Checked)
        page.channel_picker.close()
        start = 1_700_000_000
        for key, values in {"high": (3, 4), "low": (1, 1.5), "temp": (293.15, 303.15), "power": (200, 250)}.items():
            for offset, value in enumerate(values):
                page.buffer.append(key, start + offset, value)
        page.set_y_ranges({"MPa": (0, 10), "°C": (10, 70), "W": (0, 300)})
        page.draw()
        app.processEvents()
        assert set(page.curves) == set(variables)
        assert len(page.plots) == 3
        assert page.plots["MPa"].viewRange()[1] == [0, 10]
        assert page.plots["°C"].viewRange()[1] == [10, 70]
        assert page.plots["W"].viewRange()[1] == [0, 300]
        primary = page.graph.plot.getViewBox()
        assert page.plots["°C"].viewRange()[0] == pytest.approx(primary.viewRange()[0])
        with pytest.raises(ValueError, match="trend_axis_invalid"):
            page.set_y_ranges({"MPa": (10, 2)})

        cursor = primary.mapViewToScene(QPointF(start + 1, 4))
        app.sendEvent(page.graph, QEnterEvent(QPointF(), QPointF(), QPointF()))
        page.graph.move_cursor(cursor)
        assert not page.readout.isVisible()
        QTest.keyPress(page.graph, Qt.Key.Key_Shift)
        assert page.readout.isVisible()
        assert "High  ·  4 MPa" in page.readout.text()
        assert "Temperature  ·  30 °C" in page.readout.text()
        assert "Power  ·  250 W" in page.readout.text()
        QTest.keyRelease(page.graph, Qt.Key.Key_Shift)
        assert not page.readout.isVisible()
        page.set_y_ranges({"MPa": None})
        assert page.plots["MPa"].autoRangeEnabled()[1]

        page.list.item(3).setCheckState(Qt.CheckState.Unchecked)
        page.draw()
        assert "W" not in page.graph.axes
    finally:
        page.close_worker()
        page.close()
        app.processEvents()


def test_custom_axes_convert_units_hide_labels_and_persist(tmp_path, monkeypatch):
    from hp_atp.gui.trend_axes import AxisSpec

    app = QApplication.instance() or QApplication([])
    path = tmp_path / "dashboard.ini"
    variables = {"high": ("High", "MPa", float), "low": ("Low", "kPa", float),
                 "temp": ("Temp", "°C", float), "fan": ("Fan", "rpm", float)}
    page = trend.TrendPage(lambda key: key, variables, preference_path=path)
    page.show()
    try:
        page.set_channels(tuple(variables))
        axes = (AxisSpec("pressure", "kPa", "Pressure", "left", minimum=100, maximum=9000),
                AxisSpec("temperature", "°C", "Temp", "left", visible=False),
                AxisSpec("speed", "rpm", "Speed", "right", minimum=10, maximum=10000, logarithmic=True))
        mapping = {"high": "pressure", "low": "pressure", "temp": "temperature", "fan": "speed"}
        page.set_axis_configuration(axes, mapping)
        stamp = 1_700_000_000
        for key, val in (("high", 6), ("low", 3000), ("temp", 21), ("fan", 100)):
            page.buffer.append(key, stamp, val)
        page.buffer.append("fan", stamp + 1, 0)
        page.draw()
        app.processEvents()
        assert page.curves["high"].getData()[1].tolist() == [6000]
        assert page.curves["fan"].getData()[1][0] == 2
        assert np.isnan(page.curves["fan"].getData()[1][1])
        assert not page.graph.axes["temperature"][0].isVisible()
        assert page.plots["speed"].viewRange()[1] == [1, 4]
        saved = page.profile()
        monkeypatch.setattr(QInputDialog, "getText", lambda *_: ("Mixed units", True))
        page.save_template()
        page.set_axis_configuration(axes[1:], {"temp": "temperature", "fan": "speed"})
        page.draw()
        assert list(page.buffer.series["high"]) == [(stamp, 6)]
        monkeypatch.setattr(QInputDialog, "getText", lambda *_: ("Compact", True))
        page.save_template()
        assert set(page.read_setting("trendTemplates")) == {"Mixed units", "Compact"}
        monkeypatch.setattr(QInputDialog, "getItem", lambda *_, **__: ("Mixed units", True))
        page.load_template()
        assert page.profile() == saved
        with pytest.raises(ValueError, match="trend_axis_invalid"):
            page.set_axis_configuration(axes, {"temp": "pressure"})
    finally:
        page.close_worker()
        page.close()
    reopened = trend.TrendPage(lambda key: key, variables, preference_path=path)
    try:
        assert reopened.axis_specs == axes
        assert reopened.axis_bindings == mapping
        assert set(reopened.selected()) == set(variables)
    finally:
        reopened.close_worker()


def test_live_trend_alias_uses_single_ring_and_stale_frame_inserts_one_gap():
    from datetime import UTC, datetime, timedelta

    from hp_atp.acquisition.trend_buffer import LiveTrendBuffer

    buffer = LiveTrendBuffer(8)
    key = "measurement:pressure_p1"
    buffer.aliases["high"] = key
    stamp = datetime.now(UTC)
    buffer.capture_frame({key: (3e6, stamp)}, stamp, prefixes=("measurement:",))
    buffer.capture_frame({key: (3e6, stamp)}, stamp + timedelta(seconds=1), prefixes=("measurement:",))
    assert list(buffer.series) == [key]
    assert list(buffer.series[key]) == [(stamp.timestamp(), 3e6)]
    buffer.capture_frame({}, stamp + timedelta(seconds=2), prefixes=("measurement:",))
    buffer.capture_frame({}, stamp + timedelta(seconds=3), prefixes=("measurement:",))
    later = stamp + timedelta(seconds=4)
    buffer.capture_frame({key: (4e6, later)}, later, prefixes=("measurement:",))
    x, values = buffer.display_data("high", float("-inf"))
    assert x.tolist() == [stamp.timestamp(), stamp.timestamp() + 2, later.timestamp()]
    assert list(values[::2]) == [3e6, 4e6] and np.isnan(values[1])


def test_live_axis_change_retires_the_old_scene_before_repaint():
    app = QApplication.instance() or QApplication([])
    from hp_atp.gui.trend_axes import AxisSpec

    page = trend.TrendPage(str, {"high": ("High", "Pa", float), "low": ("Low", "Pa", float)}, capacity=16)
    try:
        page.show()
        page.buffer.append("high", 100., 6e6)
        page.buffer.append("low", 100., 3e6)
        page.draw()
        app.processEvents()
        original = page.graph
        axes = (AxisSpec("pressure", unit="Pa"),)
        page.set_axis_configuration(axes, {"high": "pressure", "low": "pressure"})
        page.draw()
        app.processEvents()
        assert page.graph is not original
        assert page.curves["high"].getData()[1].tolist() == [6e6]
    finally:
        page.close_worker()
        page.close()
        app.processEvents()
