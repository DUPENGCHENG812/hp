"""Measurement picker keeps checked items across searches and supports clearing."""

from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

from hp_atp.gui.archive_page import MeasurementPicker


def item_for(picker, identifier):
    for row in range(picker.listing.count()):
        item = picker.listing.item(row)
        if item.data(0x0100) == identifier:
            return item
    raise AssertionError(identifier)


def test_picker_search_checks_favorites_and_clear(tmp_path):
    app = QApplication.instance() or QApplication([])
    metadata = {
        "high": {"name": "高圧", "unit": "MPa(a)", "kind": "pressure"},
        "low": {"name": "低圧", "unit": "MPa(a)", "kind": "pressure"},
        "sa": {"name": "SA 温度", "unit": "°C", "kind": "temperature"},
    }
    picker = MeasurementPicker(None, metadata, set(), tmp_path / "favorites.ini")
    try:
        picker.search.setText("高")
        high = item_for(picker, "high")
        high.setCheckState(Qt.CheckState.Checked)
        picker.search.setText("低")
        low = item_for(picker, "low")
        low.setCheckState(Qt.CheckState.Checked)
        picker.toggle_favorite(low)
        picker.search.setText("")
        assert picker.checked == {"high", "low"}
        assert "low" in picker.favorites
        assert item_for(picker, "low").text().startswith("★ ")
        assert item_for(picker, "high").checkState().value == 2
        picker.clear_selection()
        assert picker.checked == set()
        assert all(item_for(picker, key).checkState().value == 0 for key in metadata)
    finally:
        picker.deleteLater()
        app.processEvents()
