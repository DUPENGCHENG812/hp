"""Pure presentation helpers shared by the main window.

The widgets keep the Qt glue; these classes turn session, recorder and circuit
state into the small view models the widgets render. Keeping the logic here
makes it testable without a running GUI.
"""

from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from hp_atp.acquisition.airflow import AIRFLOW_CHANNELS, with_fan_airflow
from hp_atp.acquisition.circuit_readings import evaluated_formulas
from hp_atp.core.state_machine import SystemState
from hp_atp.models.measurement import DataSource
from hp_atp.thermodynamics.cycle import CycleResult, StatePoint

@dataclass(frozen=True, slots=True)
class StatusSnapshot:
    statuses: dict[str, tuple[str, str]]
    devices: tuple[str, ...]
    logger_live: bool
    mode: str
    mode_tone: str
    data_status: str
    data_tone: str
    duration: str

    @property
    def footer_text(self) -> str:
        return f"{self.mode}  ·  {self.data_status}"


class StatusPresenter:
    """Assemble the header, footer and connection summary for one frame."""

    def __init__(self, tr, startup_checks) -> None:
        self.tr = tr
        self.startup_checks = startup_checks

    def snapshot(
        self, *, session, recorder, recording_error: bool, circuit_readings,
        now: datetime | None = None,
    ) -> StatusSnapshot:
        now = now or datetime.now(UTC)
        connected = session.connected
        state = session.state
        logger_reporting = circuit_readings.has_fresh_source("logger", now)
        logger_live = not connected and logger_reporting
        connection, devices = self.hardware_connection_status(logger_reporting)
        elapsed = session.elapsed
        duration = "—" if elapsed is None else str(timedelta(seconds=int(elapsed)))
        state_tone = {
            SystemState.RUNNING: "simulation", SystemState.FAULT: "danger",
            SystemState.EMERGENCY_STOP: "danger", SystemState.STOPPING: "warning",
        }.get(state, "neutral")
        record_tone = ("danger" if recording_error else
                       {"recording": "simulation", "paused": "warning"}.get(recorder.state, "neutral"))
        statuses = {
            "connection": connection,
            "status": (self.tr(str(state)), state_tone),
            "alarm": (self.tr(session.alarm or "alarm_clear"), "danger" if session.alarm else "success"),
            "record": (self.tr("record_error" if recording_error else recorder.state), record_tone),
            "elapsed": (duration, "neutral"),
        }
        mode = "SIMULATION" if connected else ("LOGGER" if logger_live else self.tr("mode_offline"))
        mode_tone = "simulation" if connected else ("primary" if logger_live else "neutral")
        if connected:
            data_status = "simulated_data" if session.measurements_fresh else "stale"
        else:
            data_status = "analysis_logger_live" if logger_live else "data_offline"
        data_label = self.tr(data_status)
        return StatusSnapshot(
            statuses=statuses,
            devices=tuple(devices),
            logger_live=logger_live,
            mode=mode,
            mode_tone=mode_tone,
            data_status=data_label,
            data_tone="warning" if data_status == "stale" else "neutral",
            duration=duration,
        )

    def hardware_connection_status(self, logger_reporting: bool) -> tuple[tuple[str, str], list[str]]:
        display_keys = {
            "startup_com_unset": "home_device_unconfigured",
            "startup_endpoint_unset": "home_device_unconfigured",
            "startup_com_missing": "offline",
            "device_com_seen": "home_device_com_seen",
            "device_tcp_ok": "home_device_tcp_passed",
        }
        devices = []
        statuses = []
        for device, row in self.startup_checks.device_snapshot():
            state = "home_logger_receiving" if logger_reporting and device == "device_logger" else row.status
            statuses.append(state)
            label = self.tr(display_keys.get(state, state))
            name = self.tr(row.device) if row.device == "device_boards" else row.device
            devices.append(f"{name} · {label}")
        if logger_reporting:
            badge = ("connected", "success")
        elif {"device_com_seen", "device_tcp_ok"}.intersection(statuses):
            badge = ("home_device_detected", "primary")
        elif "device_checking" in statuses:
            badge = ("device_checking", "pending")
        else:
            badge = ("offline", "neutral")
        return (self.tr(badge[0]), badge[1]), devices


@dataclass(frozen=True, slots=True)
class ControlSnapshot:
    modes_enabled: bool
    buttons: dict[str, bool]
    values: dict[str, tuple[str, str, str, str, str]]
    history_rows: tuple[tuple[str, str, str, str, str], ...] | None


class ControlPresenter:
    """Turn command requests into manual-control and history table values."""

    def __init__(self, tr) -> None:
        self.tr = tr
        self._last_history = None

    def snapshot(self, *, session, manual_control: bool) -> ControlSnapshot:
        state, connected = session.state, session.connected
        buttons = {
            "start": manual_control and state == SystemState.IDLE and session.measurements_fresh,
            "stop": connected and state == SystemState.RUNNING,
            "estop": connected,
            "reset": connected and state in (SystemState.FAULT, SystemState.EMERGENCY_STOP),
        }
        feedback, setpoints = session.feedback, session.setpoints
        values = {}
        for key in session.config.actuators:
            latest = session.latest.get(key)
            sent = session.dispatched.get(key)
            target, actual = setpoints.get(key), feedback.get(key)
            values[key] = (
                "—" if target is None else f"{target:g}",
                "—" if sent is None else f"{sent:g}",
                f"{actual:.1f}" if connected and actual is not None else "—",
                str(latest[1].status) if latest else "—",
                latest[1].timestamp.astimezone().strftime("%H:%M:%S") if latest else "—",
            )
        rows = None
        if session.history and session.history[-1] != self._last_history:
            self._last_history = session.history[-1]
            rows = tuple(
                (
                    update.timestamp.astimezone().strftime("%H:%M:%S"), self.tr(request.actuator_id),
                    f"{request.setpoint:g}", str(update.status),
                    f"{update.feedback:g}" if update.feedback is not None else "—",
                )
                for request, update in reversed(session.history)
            )
        return ControlSnapshot(
            modes_enabled=state in (SystemState.DISCONNECTED, SystemState.IDLE),
            buttons=buttons,
            values=values,
            history_rows=rows,
        )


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
               overrides=None, test_generation=None, simulation=False, simulated=None, airflow_formulas=None):
        diagram = self.diagram
        resolved = self.readings.resolve(diagram, simulated or {}, simulation, now)
        self.model.actual = with_fan_airflow(resolved, airflow_formulas or {})
        self.model.frame = self.model.actual
        if overrides is not None:
            overrides = {key: value for key, value in overrides.items()
                         if key not in AIRFLOW_CHANNELS.values()}
            self.model.frame = self.readings.with_test_inputs(diagram, self.model.actual, overrides)
        roles = self.model.roles = self.readings.by_role(diagram, self.model.frame)
        token = (self.model.generation, test_generation)
        property_service.update(
            roles if simulation else {},
            simulation and session.state == SystemState.RUNNING, want_diagram,
            (token, diagram.analysis.points, self.model.frame, roles, bool(roles)) if diagram else None,
        )
        self.model.cycle = None
        if diagram is not None:
            calculated, result_token = property_service.circuit_states
            age = now - timedelta(seconds=max(3, property_service.config.period_s * 2))
            if property_service.circuit_result is not None:
                cycle, cycle_token, inputs = property_service.circuit_result
                if (cycle_token == token and cycle.timestamp and cycle.timestamp >= age
                        and all(key in roles and roles[key].valid for key, item in inputs.items() if item.valid)):
                    self.model.cycle = cycle
            self.model.points = {
                point.key: calculated[point.key] for point in diagram.analysis.points
                if property_service.version and result_token == token and point.key in calculated
                and calculated[point.key][1] >= age
                and all(self.model.frame.get(key) and self.model.frame[key].valid
                        for key in (point.pressure, point.temperature))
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
