"""Phase 3 dashboard affordances: favorites, layout templates and airflow ranges."""

from dataclasses import replace

import pytest
from PySide6.QtWidgets import QApplication, QInputDialog

from hp_atp.acquisition.airflow import airflow_formula, airflow_value
from hp_atp.communication.mock_client import MockClient
from hp_atp.core.config_manager import ConfigManager
from hp_atp.core.simulation_session import SimulationSession
from hp_atp.gui.channel_table import FAVORITE
from hp_atp.gui.main_window import MainWindow
from hp_atp.simulation.config import SimulationConfig


def test_home_favorites_filter_and_layout_templates(tmp_path, monkeypatch):
    app = QApplication.instance() or QApplication([])
    settings = replace(ConfigManager.defaults(), data_directory=str(tmp_path / "experiments"))
    window = MainWindow(settings, SimulationSession(MockClient(SimulationConfig.load())),
                        tmp_path / "refprop.json")
    try:
        home = window.home
        assert len(home.row_ids) > 2
        key = home.row_ids[0]
        home.toggle_favorite(key)
        row = home.row_ids.index(key)
        assert home.table.source.item(row, 1).data(FAVORITE) is True
        assert key in home.favorites

        home.favorites_action.setChecked(True)
        app.processEvents()
        assert home.summary_model.rowCount() == 1
        home.favorites_action.setChecked(False)
        app.processEvents()
        assert home.summary_model.rowCount() == len(home.row_ids)

        monkeypatch.setattr(QInputDialog, "getText", lambda *args, **kwargs: ("試験配置", True))
        home.section_actions["ph"].setChecked(False)
        home.save_layout_template()
        assert "試験配置" in home.layout_templates()
        home.section_actions["ph"].setChecked(True)
        home.load_layout_template("試験配置")
        assert not home.section_actions["ph"].isChecked()
        assert home.sections["ph"].isHidden()
        home.delete_layout_template("試験配置")
        assert "試験配置" not in home.layout_templates()
    finally:
        window.close()
        app.processEvents()


def test_monitor_tabs_expose_control_protection_and_stability(tmp_path):
    app = QApplication.instance() or QApplication([])
    window = MainWindow(ConfigManager.defaults(), SimulationSession(MockClient(SimulationConfig.load())),
                        tmp_path / "refprop.json")
    try:
        window.show()
        window.render()
        app.processEvents()
        home = window.home
        assert home.monitor_tabs.count() == 3
        stop = window.session.safety.thresholds["stop"]
        assert f"{stop['high'] / 1e6:.2f} MPa(a)" in home.protection_grid.values["high"].text()
        assert f"{stop['low'] / 1e6:.2f} MPa(a)" in home.protection_grid.values["low"].text()
        assert home.protection_grid.values["level"].text()
        assert home.stability_grid.values["status"].text() in ("—",)
        assert home.control_grid.values["mode"].text()
    finally:
        window.close()
        app.processEvents()


def test_legend_click_toggles_curve_visibility(tmp_path):
    from time import time

    app = QApplication.instance() or QApplication([])
    window = MainWindow(ConfigManager.defaults(), SimulationSession(MockClient(SimulationConfig.load())),
                        tmp_path / "refprop.json")
    try:
        trend = window.trend
        trend.buffer.append("high", time(), 1.0)
        trend.draw()
        curve = trend.curves["high"]
        assert curve.isVisible()
        trend.toggle_curve(curve)
        assert not curve.isVisible()
        trend.toggle_curve(curve)
        assert curve.isVisible()
    finally:
        window.close()
        app.processEvents()


def test_airflow_range_marks_out_of_calibration_values():
    formula = airflow_formula("sa_fan", "rpm / 2")
    with pytest.raises(ValueError, match="airflow_out_of_range"):
        airflow_value(formula, 1200, (400, 1000))
    assert airflow_value(formula, 800, (400, 1000)) == 400
