"""Resolve immutable input frames and derive monitor, formula and P-h values."""
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from hp_atp.acquisition.airflow import AIRFLOW_CHANNELS, with_fan_airflow
from hp_atp.acquisition.circuit_readings import evaluated_formulas
from hp_atp.core.state_machine import SystemState
from hp_atp.models.measurement import DataSource
from hp_atp.thermodynamics.cycle import POINTS, CycleResult, StatePoint

PHYSICAL_CYCLE_INPUTS = {key for point in POINTS.values() for key in point} | {"flow", "power"}


@dataclass(slots=True)
class CircuitReadModel:
    frame: dict = field(default_factory=dict)
    formulas: dict = field(default_factory=dict)
    points: dict = field(default_factory=dict)
    roles: dict = field(default_factory=dict)
    generation: int = 0
    actual: dict = field(default_factory=dict)
    cycle: CycleResult | None = None


class CircuitPresenter:
    """Resolve circuit sensors, formulas and P-h points for the active diagram."""

    def __init__(self, readings, tr) -> None:
        self.readings = readings
        self.tr = tr
        self.diagram = None
        self.model = CircuitReadModel()
        self._preview_input = None
        self._preview = None

    @property
    def frame(self):
        return self.model.frame

    @property
    def formulas(self):
        return self.model.formulas

    @property
    def points(self):
        return self.model.points

    @property
    def generation(self) -> int:
        return self.model.generation

    def set_diagram(self, diagram) -> bool:
        if diagram == self.diagram:
            return False
        self.diagram = diagram
        self.model = CircuitReadModel(generation=self.model.generation + 1)
        self.readings.history.clear()
        self._preview_input = self._preview = None
        return True

    def update(self, *, session, property_service, want_diagram: bool, now: datetime,
               overrides=None, test_generation=None, simulation=False, simulated=None, airflow_formulas=None,
               airflow_ranges=None, max_skew=None):
        diagram = self.diagram
        resolved = self.readings.resolve(diagram, simulated or {}, simulation, now)
        self.model.actual = with_fan_airflow(resolved, airflow_formulas or {}, airflow_ranges)
        self.model.frame = self.model.actual
        if overrides is not None:
            overrides = {key: value for key, value in overrides.items()
                         if key not in AIRFLOW_CHANNELS.values()}
            self.model.frame = self.readings.with_test_inputs(diagram, self.model.actual, overrides)
        roles = self.model.roles = self.readings.by_role(diagram, self.model.frame)
        token = (self.model.generation, test_generation)
        physical_times = [sample.timestamp for key, sample in roles.items()
                          if key in PHYSICAL_CYCLE_INPUTS and sample.valid and sample.source == DataSource.MEASURED]
        coherent = (max_skew is None or len(physical_times) < 2
                    or (max(physical_times) - min(physical_times)).total_seconds() < max_skew)
        eligible_roles = roles if coherent else {}
        property_service.update(
            eligible_roles if simulation else {},
            simulation and session.state == SystemState.RUNNING, want_diagram,
            (token, diagram.analysis.points, self.model.frame, eligible_roles, bool(eligible_roles), max_skew)
            if diagram else None,
        )
        self.model.cycle = None
        if diagram is not None:
            calculated, result_token = property_service.circuit_states
            age = now - timedelta(seconds=max(3, property_service.config.period_s * 2))
            if property_service.circuit_result is not None:
                cycle, cycle_token, inputs = property_service.circuit_result
                if (coherent and cycle_token == token and cycle.timestamp and cycle.timestamp >= age
                        and all(key in roles and roles[key].valid for key, item in inputs.items() if item.valid)):
                    self.model.cycle = cycle
            self.model.points = {
                point.key: calculated[point.key] for point in diagram.analysis.points
                if property_service.version and result_token == token and point.key in calculated
                and calculated[point.key][1] >= age
                and all(self.model.frame.get(key) and self.model.frame[key].valid
                        for key in (point.pressure, point.temperature))
                and (max_skew is None or any(self.model.frame[key].source == DataSource.TEST_INPUT
                                             for key in (point.pressure, point.temperature))
                     or abs((self.model.frame[point.pressure].timestamp -
                             self.model.frame[point.temperature].timestamp).total_seconds()) < max_skew)
            }
            self.model.formulas = evaluated_formulas(
                diagram.analysis, self.model.frame, self.model.points, age=age, cycle=self.model.cycle,
            )
        return self.model

    def custom_cycle(self, property_service) -> CycleResult | None:
        definitions = self.diagram.analysis.points if self.diagram else ()
        if not definitions:
            return None
        input_state = (definitions, self.model.frame, self.model.points)
        if input_state == self._preview_input:
            return self._preview
        self._preview_input = input_state
        points = {}
        for point in definitions:
            found = self.model.points.get(point.key)
            pressure = self.model.frame.get(point.pressure)
            temperature = self.model.frame.get(point.temperature)
            points[point.key] = StatePoint(
                point.name, found[1] if found else None,
                pressure.value_si if pressure and pressure.valid else None,
                temperature.value_si if temperature and temperature.valid else None,
                found[0] if found else None, DataSource.REFPROP, None if found else self.tr("waiting_data"),
            )
        stamp = max((point.timestamp for point in points.values() if point.timestamp), default=None)
        self._preview = CycleResult(stamp, points, {}, DataSource.REFPROP)
        return self._preview
