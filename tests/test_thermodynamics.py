"""Cycle tests use a deterministic test backend. Native REFPROP checks are separate."""

from datetime import UTC, datetime
import os
from threading import Event

import pytest

from hp_atp.models.measurement import DataSource, Measurement, RunOrigin
from hp_atp.thermodynamics.config import PropertyConfig
from hp_atp.thermodynamics.cycle import analyze
from hp_atp.thermodynamics.ph_diagram import build_diagram
from hp_atp.thermodynamics.properties import Critical, Properties, PropertyError
from hp_atp.thermodynamics.refprop_backend import RefpropBackend


class FixtureProperties:
    source = DataSource.MOCK_PROPERTY
    critical = Critical(304.13, 7.377e6, 467, 216.59)
    version = "fixture"

    def flash(self, pair, a, b):
        if pair == "PQ":
            return Properties(270 if a < 5e6 else 300, a, 250e3, 1100, 40, b, "saturated vapor" if b else "saturated liquid")
        if pair == "TQ":
            return Properties(a, 4e6, 1000 * a + b * 50e3, 1000, 90, b, "two phase")
        if pair == "PH":
            return Properties(270, a, b, 1050, 65, 0.28, "two phase")
        if pair == "PS":
            return Properties(320, a, 440e3, b, 95, None, "vapor")
        if pair == "TD":
            return Properties(a, self.critical.pressure_pa, 400e3, 1100, b, None, "supercritical")
        if b > 310:
            return Properties(b, a, 460e3, 1150, 70, None, "vapor")
        if a >= 5e6:
            return Properties(b, a, 270e3, 1100, 350, None, "liquid")
        return Properties(b, a, 400e3, 1100, 60, None, "vapor")


def samples(high=6.5e6, power=1800):
    values = {
        "low": (3e6, "Pa"), "high": (high, "Pa"), "suction": (278, "K"),
        "discharge": (330, "K"), "hx_out": (290, "K"), "eev_in": (290, "K"),
        "eev_out": (273, "K"), "evap_out": (277, "K"), "flow": (0.02, "kg/s"),
        "power": (power, "W"), "air_in": (282, "K"),
    }
    stamp = datetime.now(UTC)
    return {key: Measurement(key, stamp, value, unit, RunOrigin.SIMULATION, DataSource.SIMULATED)
            for key, (value, unit) in values.items()}


def test_cycle_formulas_and_isenthalpic_expansion():
    result = analyze(samples(), FixtureProperties(), True, ("hx_out", "air_in"))
    values = {key: metric.value for key, metric in result.metrics.items()}
    assert values["sh"] == 8
    assert values["sc"] == 10
    assert values["ratio"] == pytest.approx(6.5 / 3)
    assert values["quality"] == 0.28
    assert values["efficiency"] == pytest.approx(2 / 3)
    assert values["heating_cop"] == pytest.approx(3800 / 1800)
    assert values["cooling_cop"] == pytest.approx(2600 / 1800)
    assert values["balance"] == pytest.approx(0)
    assert values["approach"] == 8
    assert result.points["eev_out"].temperature_k == 273
    assert result.points["eev_out"].properties.temperature_k == 270
    assert result.points["eev_out"].properties.enthalpy_j_kg == result.points["eev_in"].properties.enthalpy_j_kg


def test_transcritical_skips_condensation_and_invalid_power_disables_cop():
    values = analyze(samples(8.5e6, 0), FixtureProperties(), True).metrics
    assert values["tc"].value is None and values["sc"].value is None
    assert values["heating"].value > 0
    assert values["heating_cop"].value is None and values["heating_cop"].reason


def test_unavailable_property_preserves_measured_pressure_ratio():
    result = analyze(samples(), None, True)
    assert result.metrics["ratio"].value > 0
    assert result.metrics["te"].reason == "REFPROP unavailable"
    assert result.points["compressor_in"].properties is None


def test_diagram_has_boundaries_isolines_and_critical_point():
    diagram = build_diagram(FixtureProperties(), Event())
    assert {"x = 0", "x = 1", "x = 0.5"}.issubset(diagram.lines)
    assert any(label.startswith("T =") for label in diagram.lines)
    assert any(label.startswith("s =") for label in diagram.lines)
    assert diagram.critical == (400e3, 7.377e6)


@pytest.mark.skipif(not os.environ.get("RPPREFIX"), reason="Licensed REFPROP not configured (RPPREFIX)")
def test_native_r744_reference_states():
    backend = RefpropBackend(PropertyConfig(library=os.environ.get("HP_ATP_REFPROP_DLL", "")))
    saturation = backend.flash("TQ", 273.15, 0)
    assert saturation.pressure_pa == pytest.approx(3.485e6, rel=0.002)
    assert saturation.temperature_k == pytest.approx(273.15)
    assert saturation.density_kg_m3 == pytest.approx(928, rel=0.015)
    mixed = backend.flash("PQ", saturation.pressure_pa, 0.4)
    assert backend.flash("PH", mixed.pressure_pa, mixed.enthalpy_j_kg).quality == pytest.approx(0.4, abs=1e-6)
    with pytest.raises(PropertyError, match="saturation"):
        backend.flash("PT", saturation.pressure_pa, saturation.temperature_k)
    supercritical = backend.flash("PT", 10e6, 320)
    assert supercritical.phase == "supercritical" and supercritical.quality is None
    assert 1e-6 < supercritical.viscosity_pa_s < 1e-3
    reconstructed = backend.flash("PS", 10e6, supercritical.entropy_j_kg_k)
    assert reconstructed.temperature_k == pytest.approx(320, abs=0.02)


def test_property_worker_schedules_diagram_at_short_period(monkeypatch):
    from hp_atp.thermodynamics import service

    now = [0.]
    monkeypatch.setattr(service, "monotonic", lambda: now[0])
    worker = service.PropertyService(PropertyConfig(period_s=0.1), factory=lambda _: FixtureProperties())
    try:
        jobs = []
        frame = samples()
        for _ in range(100):
            if worker.pending:
                jobs.append(worker.pending[0])
                worker.pending[1].result(timeout=2)
            worker.update(frame, running=True, want_diagram=True)
            now[0] += .5
            if worker.diagram:
                break
        assert worker.diagram == build_diagram(FixtureProperties(), Event())
        assert jobs[:5] == ["config", "cycle", "diagram", "cycle", "diagram"]
        assert jobs.count("cycle") >= jobs.count("diagram")
    finally:
        worker.close()


def test_connection_test_leaves_active_configuration_and_restores_native_fluid(monkeypatch):
    from hp_atp.thermodynamics import service

    initializations = []

    def factory(config):
        initializations.append(config.fluid)
        return FixtureProperties()

    monkeypatch.setattr(service, "monotonic", lambda: 0)
    active = PropertyConfig()
    draft = PropertyConfig(fluid="R134a")
    worker = service.PropertyService(active, factory=factory)
    try:
        worker.pending[1].result(timeout=2)
        worker.update(samples(), running=True, want_diagram=False)
        assert worker.test_connection(draft)
        assert worker.config == active
        worker.pending[1].result(timeout=2)
        worker.update(samples(), running=True, want_diagram=False)
        worker.pending[1].result(timeout=2)
        worker.update(samples(), running=True, want_diagram=False)
        assert worker.config == active
        assert initializations == ["R744", "R134a", "R744"]
        assert "R134a" in worker.test_status and "R744" in worker.status
    finally:
        worker.close()


def test_approach_rejects_pressure_channels(tmp_path):
    file = tmp_path / "refprop.json"
    PropertyConfig(approach=("high", "low")).save(file)
    with pytest.raises(PropertyError, match="temperature channels"):
        PropertyConfig.load(file, temperature_channels={"hx_out", "air_in"})
    result = analyze(samples(), None, True, ("high", "low"))
    assert result.metrics["approach"].value is None
    assert result.metrics["approach"].reason == "Approach requires temperature channels with SI unit K"


def test_applying_settings_waits_for_running_cycle_and_clears_old_result(monkeypatch):
    from hp_atp.thermodynamics import service

    monkeypatch.setattr(service, "monotonic", lambda: 0)
    previous = PropertyConfig()
    updated = PropertyConfig(fluid="R134a", approach=("hx_out", "air_in"))
    worker = service.PropertyService(previous, factory=lambda cfg: FixtureProperties())
    try:
        worker.pending[1].result(timeout=2)
        worker.update(samples(), running=True, want_diagram=False)
        assert worker.pending[0] == "cycle"
        assert worker.configure(updated)
        assert worker.settings_pending and worker.config == previous
        worker.pending[1].result(timeout=2)
        worker.update(samples(), running=True, want_diagram=False)
        assert worker.settings_pending and worker.config == updated
        assert worker.result is None
        worker.pending[1].result(timeout=2)
        worker.update(samples(), running=True, want_diagram=False)
        assert not worker.settings_pending
        worker.pending[1].result(timeout=2)
        worker.update(samples(), running=True, want_diagram=False)
        assert worker.result.metrics["approach"].value == 8
    finally:
        worker.close()


def test_property_job_shares_exact_flashes_without_reusing_old_frames():
    from dataclasses import replace

    from hp_atp.acquisition.circuit_readings import flash_points
    from hp_atp.models.circuit_analysis import PointDefinition
    from hp_atp.thermodynamics.service import PropertyService

    class CountingBackend(FixtureProperties):
        def __init__(self):
            self.calls = []

        def flash(self, pair, a, b):
            self.calls.append((pair, a, b))
            return super().flash(pair, a, b)

    readings = samples()
    points = (PointDefinition("suction", "Compressor inlet", "low", "suction"),)
    baseline = CountingBackend()
    expected_legacy = analyze(readings, baseline, False)
    expected_points = flash_points(points, readings, baseline)
    expected_cycle = analyze(readings, baseline, True)
    backend = CountingBackend()
    worker = PropertyService(PropertyConfig(), factory=lambda _: backend)
    try:
        worker.pending[1].result(timeout=2)
        legacy, (custom, token), (cycle, _, _) = worker._analyze_all(
            readings, False, None, ("first", points, readings, readings, True))
        assert (legacy, custom, cycle, token) == (expected_legacy, expected_points, expected_cycle, "first")
        assert len(backend.calls) == len(set(baseline.calls)) < len(baseline.calls)
        backend.calls.clear()
        invalid = {**readings, "suction": replace(readings["suction"], value_si=None, invalid_reason="stale")}
        _, (custom, _), (cycle, _, _) = worker._analyze_all(invalid, True, None, ("next", points, invalid, invalid, True))
        assert not custom
        assert cycle.metrics["sh"].value is None
        assert backend.calls
    finally:
        worker.close()


def test_live_flash_rejects_cross_device_timestamp_skew():
    from dataclasses import replace
    from datetime import timedelta

    from hp_atp.acquisition.circuit_readings import flash_points
    from hp_atp.models.circuit_analysis import PointDefinition

    pairs = (PointDefinition("example", "Inlet", "low", "suction"),)
    frame = samples()
    frame["suction"] = replace(frame["suction"], timestamp=frame["low"].timestamp - timedelta(seconds=5))
    assert not flash_points(pairs, frame, FixtureProperties(), max_skew=2)
    assert flash_points(pairs, frame, FixtureProperties(), max_skew=6)
