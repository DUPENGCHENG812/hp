"""Pure presentation helpers shared by the main window.

The widgets keep the Qt glue; these classes turn session, recorder and circuit
state into the small view models the widgets render. Keeping the logic here
makes it testable without a running GUI.
"""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from hp_atp.acquisition.processing import CircuitPresenter as CircuitPresenter
from hp_atp.core.state_machine import SystemState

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
