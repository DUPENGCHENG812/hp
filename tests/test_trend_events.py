"""Trend event store and marker rendering."""

from dataclasses import replace

from PySide6.QtWidgets import QApplication

from hp_atp.communication.mock_client import MockClient
from hp_atp.core.config_manager import ConfigManager
from hp_atp.core.simulation_session import SimulationSession
from hp_atp.gui.main_window import MainWindow
from hp_atp.gui.trend_events import TrendEventStore
from hp_atp.simulation.config import SimulationConfig


def test_event_store_deduplicates_limits_and_filters():
    store = TrendEventStore(limit=3)
    assert store.add(1.0, "run", "start")
    assert store.add(1.0, "run", "start") is None
    assert store.add(2.0, "protection", "high") is not None
    assert store.add(3.0, "user", "note", "detail") is not None
    assert store.add(4.0, "actuator", "compressor") is not None
    assert len(store) == 3
    assert [event.label for event in store.events()] == ["high", "note", "compressor"]
    visible = store.visible({"protection", "user"})
    assert [event.label for event in visible] == ["high", "note"]
    assert store.add(5.0, "unknown", "ignored") is None


def test_trend_markers_share_store_and_respect_categories(tmp_path):
    app = QApplication.instance() or QApplication([])
    settings = replace(ConfigManager.defaults(), data_directory=str(tmp_path / "experiments"))
    window = MainWindow(settings, SimulationSession(MockClient(SimulationConfig.load())),
                        tmp_path / "refprop.json")
    try:
        trend = window.trend
        assert window.secondary_trend.events is trend.events
        trend.set_event_category("user", True)
        trend.record_event("user", "marker")
        trend.draw()
        assert len(trend.graph.event_lines) == 1
        assert trend.graph.event_lines[0].value() == trend.events.latest().timestamp
        trend.set_event_category("user", False)
        trend.draw()
        assert not trend.graph.event_lines
        trend.set_event_category("user", True)
        trend.draw()
        assert len(trend.graph.event_lines) == 1
        trend.clear_events()
        trend.draw()
        assert not trend.graph.event_lines
    finally:
        window.close()
        app.processEvents()
