from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
import subprocess
import sys

import pytest

from hp_atp.core.config_manager import ConfigError, ConfigManager
from hp_atp.core.paths import RuntimePaths
from hp_atp.core.state_machine import InvalidTransition, StateEvent, StateMachine, SystemState
from hp_atp.models.measurement import DataSource, Measurement, RunOrigin


def test_config_round_trip_and_reset(tmp_path):
    manager = ConfigManager(tmp_path / "settings.json")
    defaults = manager.load()
    assert (defaults.mode, defaults.language, defaults.schema_version) == ("SIMULATION", "ja", 2)
    custom = replace(defaults, data_directory="試験")
    manager.save(custom)
    assert manager.load() == custom
    assert manager.restore_defaults() == defaults
    assert manager.load() == defaults


def test_v1_settings_drop_the_unused_theme_field(tmp_path):
    manager = ConfigManager(tmp_path / "settings.json")
    manager.path.write_text(
        '{"schema_version": 1, "mode": "SIMULATION", "language": "ja", "theme": "dark", '
        '"data_directory": "runtime/data", "logging": '
        '{"directory": "runtime/logs", "level": "INFO", "max_bytes": 2097152, "backup_count": 5}}',
        encoding="utf-8",
    )
    migrated = manager.load()
    assert migrated.schema_version == 2
    assert not hasattr(migrated, "theme")


@pytest.mark.parametrize("old,new", [
    ('"SIMULATION"', '"HARDWARE"'),
    ('"schema_version": 2', '"schema_version": 999'),
    ('"max_bytes": 2097152', '"max_bytes": true'),
])
def test_invalid_config_preserved(tmp_path, old, new):
    manager = ConfigManager(tmp_path / "settings.json")
    manager.restore_defaults()
    modified = manager.path.read_text(encoding="utf-8").replace(old, new)
    manager.path.write_text(modified, encoding="utf-8")
    with pytest.raises(ConfigError):
        manager.load()
    assert manager.path.read_text(encoding="utf-8") == modified


def running_machine():
    machine = StateMachine()
    for event in (StateEvent.CONNECT, StateEvent.PREPARE, StateEvent.READY, StateEvent.START):
        machine.dispatch(event)
    assert machine.state == SystemState.RUNNING
    return machine


def test_disconnect_ends_run():
    machine = running_machine()
    assert machine.dispatch(StateEvent.DISCONNECT) == SystemState.DISCONNECTED
    assert machine.dispatch(StateEvent.CONNECT) == SystemState.IDLE
    with pytest.raises(InvalidTransition):
        machine.dispatch(StateEvent.START)


@pytest.mark.parametrize("event,expected", [
    (StateEvent.FAULT, SystemState.FAULT),
    (StateEvent.EMERGENCY_STOP, SystemState.EMERGENCY_STOP),
])
def test_alarm_latch_and_manual_reset(event, expected):
    machine = running_machine()
    assert machine.dispatch(event) == expected
    with pytest.raises(InvalidTransition):
        machine.dispatch(StateEvent.START)
    machine.dispatch(StateEvent.DISCONNECT)
    with pytest.raises(InvalidTransition):
        machine.dispatch(StateEvent.RESET, conditions_clear=True)
    assert machine.dispatch(StateEvent.CONNECT) == expected
    with pytest.raises(InvalidTransition):
        machine.dispatch(StateEvent.RESET)
    assert machine.dispatch(StateEvent.RESET, conditions_clear=True) == SystemState.IDLE


def test_normal_stop():
    machine = running_machine()
    assert machine.dispatch(StateEvent.STOP) == SystemState.STOPPING
    assert machine.dispatch(StateEvent.STOPPED) == SystemState.IDLE


def test_measurement_provenance():
    reading = Measurement("p_high", datetime.now(UTC), 8e6, "Pa",
                          RunOrigin.SIMULATION, DataSource.SIMULATED)
    assert reading.valid
    assert not replace(reading, value_si=None, invalid_reason="stale").valid
    with pytest.raises(ValueError):
        replace(reading, value_si=float("nan"))
    with pytest.raises(ValueError):
        replace(reading, source=DataSource.MEASURED)


def test_startup_writes_lifecycle_log(tmp_path):
    script = Path(__file__).resolve().parents[1] / "main.py"
    result = subprocess.run([sys.executable, str(script), "--check"], cwd=tmp_path,
                            check=True, capture_output=True, text=True)
    assert "SIMULATION | DISCONNECTED" in result.stdout
    log = (tmp_path / "runtime/logs/hp-atp.log").read_text(encoding="utf-8")
    version = result.stdout.split("|", 1)[0].strip()
    assert f"{version} startup" in log
    assert "HP-ATP shutdown" in log


def test_startup_check_rejects_invalid_simulation_config(tmp_path):
    script = Path(__file__).resolve().parents[1] / "main.py"
    config = tmp_path / "invalid-simulation.json"
    config.write_text("{", encoding="utf-8")
    result = subprocess.run(
        [sys.executable, str(script), "--check", "--simulation-config", str(config)],
        cwd=tmp_path, capture_output=True, text=True,
    )
    assert result.returncode == 1
    assert "DISCONNECTED" not in result.stdout
    assert "HP-ATP:" in result.stderr


def test_reset_config_cli_restores_defaults(tmp_path):
    script = Path(__file__).resolve().parents[1] / "main.py"
    config = tmp_path / "settings.json"
    config.write_text("{", encoding="utf-8")
    result = subprocess.run(
        [sys.executable, str(script), "--reset-config", "--config", str(config)],
        cwd=tmp_path, check=True, capture_output=True, text=True,
    )
    assert "default settings" in result.stdout
    assert ConfigManager(config).load() == ConfigManager.defaults()


def test_runtime_paths_share_one_config_folder(tmp_path):
    paths = RuntimePaths.from_config(tmp_path / "refprop.json")
    assert paths.refprop == tmp_path / "refprop.json"
    assert paths.settings == tmp_path / "settings.json"
    assert paths.circuits == tmp_path / "circuits.json"
    assert paths.connections == tmp_path / "connections.json"
    assert paths.plans == tmp_path / "experiment-plans.sqlite3"
    assert paths.dashboard == tmp_path / "dashboard.ini"
