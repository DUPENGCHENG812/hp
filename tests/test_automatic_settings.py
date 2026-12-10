import json
from dataclasses import asdict
from types import SimpleNamespace

import pytest
from PySide6.QtWidgets import QApplication, QDialog, QWidget

from hp_atp.core.control_settings import ControlSettings
from hp_atp.gui.automatic_settings import AutomaticSettingsDialog, default_document
from hp_atp.simulation.config import SimulationConfig


@pytest.fixture(scope="module")
def actuators():
    return SimulationConfig.load().actuators


@pytest.fixture
def app():
    return QApplication.instance() or QApplication([])


def make_dialog(settings=None, apply=None):
    return AutomaticSettingsDialog(settings, apply or (lambda document: None))


def test_defaults_are_savable_and_show_operator_units(app, actuators):
    dialog = make_dialog()
    ControlSettings.from_document(dialog.form.document(), actuators)
    assert dialog.form.limit_high.value() == pytest.approx(10.0)
    assert dialog.form.limit_discharge.value() == pytest.approx(120.0)
    assert dialog.form.fields["compressor"]["target"].value() == pytest.approx(12.0)
    assert dialog.form.fields["eev"]["target"].value() == pytest.approx(5.0)
    assert dialog.apply_button.isEnabled()


def test_form_edits_become_si_document(app):
    dialog = make_dialog()
    dialog.form.fields["compressor"]["target"].setValue(15.5)
    dialog.form.warning_high.setValue(8.5)
    dialog.form.warning_discharge.setValue(105.0)
    document = dialog.form.document()
    assert document["loops"]["compressor"]["target"] == pytest.approx(288.65)
    assert document["warning"]["high"] == pytest.approx(8.5e6)
    assert document["warning"]["discharge"] == pytest.approx(378.15)


def test_invalid_protection_order_blocks_saving(app):
    dialog = make_dialog()
    dialog.form.warning_high.setValue(10.0)
    assert not dialog.apply_button.isEnabled()
    assert "保護" in dialog.message.text()
    dialog.form.warning_high.setValue(8.0)
    assert dialog.apply_button.isEnabled()


def test_loop_bounds_must_stay_inside_actuator_range(app):
    dialog = make_dialog()
    dialog.form.fields["eev"]["upper"].setValue(400.0)
    dialog.form.startup_eev.setValue(450.0)
    assert not dialog.apply_button.isEnabled()
    assert "範囲" in dialog.message.text()


def test_save_applies_document_and_accepts(app):
    applied = {}
    dialog = make_dialog(apply=lambda document: applied.update(document))
    dialog.form.startup_seconds.setValue(12)
    dialog.save()
    assert applied["startup"]["seconds"] == pytest.approx(12)
    assert dialog.result() == QDialog.DialogCode.Accepted


def test_apply_failure_keeps_dialog_open(app):
    def apply(document):
        raise ValueError("New bounds exclude the current output")

    dialog = make_dialog(apply=apply)
    dialog.save()
    assert dialog.result() != QDialog.DialogCode.Accepted
    assert "現在の出力" in dialog.message.text()


def test_json_tab_round_trip(app):
    dialog = make_dialog()
    document = dialog.form.document()
    document["startup"]["seconds"] = 7.0
    document["loops"]["eev"]["target"] = 6.5
    dialog.json_editor.setPlainText(json.dumps(document))
    dialog.json_to_form()
    assert dialog.form.startup_seconds.value() == pytest.approx(7.0)
    assert dialog.form.fields["eev"]["target"].value() == pytest.approx(6.5)
    dialog.form_to_json()
    assert json.loads(dialog.json_editor.toPlainText())["startup"]["seconds"] == pytest.approx(7.0)


def test_invalid_json_reports_message(app):
    dialog = make_dialog()
    dialog.json_editor.setPlainText("{")
    dialog.json_to_form()
    assert "JSON" in dialog.message.text()


def test_existing_settings_are_reflected_in_the_form(app, actuators):
    document = default_document(actuators)
    document["loops"]["compressor"]["target"] = 290.0
    settings = ControlSettings.from_document(document, actuators)
    dialog = make_dialog(settings)
    assert dialog.form.fields["compressor"]["target"].value() == pytest.approx(290.0 - 273.15)
    assert asdict(settings)["loops"]["compressor"]["target"] == pytest.approx(290.0)


def test_actuator_limits_come_from_the_running_session(app, actuators):
    parent = QWidget()
    parent.session = SimpleNamespace(config=SimpleNamespace(actuators=actuators))
    dialog = AutomaticSettingsDialog(None, lambda document: None, parent)
    assert dialog.form.fields["compressor"]["upper"].maximum() == pytest.approx(actuators["compressor"].max)
    assert dialog.form.fields["eev"]["upper"].maximum() == pytest.approx(actuators["eev"].max)
