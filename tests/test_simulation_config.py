import json
from dataclasses import replace
from importlib.resources import files

import pytest

from hp_atp.simulation.config import SimulationConfig


def test_default_simulation_config_is_valid():
    SimulationConfig.load().validate()


def test_bench_exposes_two_fans_and_no_four_way_valve():
    actuators = SimulationConfig.load().actuators
    assert set(actuators) == {"compressor", "eev", "sa_fan", "ea_fan", "relay"}
    assert actuators["sa_fan"].unit == "rpm" and actuators["ea_fan"].unit == "rpm"


def test_legacy_single_fan_and_valve_config_is_migrated(tmp_path):
    raw = json.loads(files("hp_atp").joinpath("defaults", "simulation.json").read_text(encoding="utf-8"))
    raw["actuators"] = {
        "compressor": raw["actuators"]["compressor"],
        "eev": raw["actuators"]["eev"],
        "fan": {"min": 0, "max": 1800, "initial": 900, "step": 50, "rate": 300, "unit": "rpm"},
        "valve": {"min": 0, "max": 1, "initial": 0, "step": 1, "rate": 0, "unit": ""},
        "relay": raw["actuators"]["relay"],
    }
    path = tmp_path / "simulation.json"
    path.write_text(json.dumps(raw), encoding="utf-8")
    config = SimulationConfig.load(path)
    assert set(config.actuators) == {"compressor", "eev", "sa_fan", "ea_fan", "relay"}
    assert config.actuators["sa_fan"].initial == 900
    assert config.actuators["ea_fan"].max == 1800


@pytest.mark.parametrize("changes", [
    {"execution_delay_s": 3.0},
    {"timeout_s": 0.5},
    {"sample_ms": 5000},
    {"stale_after_s": 0.5},
    {"sample_ms": 700_000},
])
def test_rejects_timing_values_that_break_the_simulation_loop(changes):
    config = replace(SimulationConfig.load(), **changes)
    with pytest.raises(ValueError, match="Simulation|Invalid simulation"):
        config.validate()


def test_accepts_matching_timeout_and_stale_boundaries():
    config = replace(
        SimulationConfig.load(),
        sample_ms=3000,
        stale_after_s=3.1,
        execution_delay_s=0.8,
        timeout_s=3.0,
    )
    config.validate()
