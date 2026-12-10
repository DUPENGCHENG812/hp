"""Own simulated run state, acquisition health, and command scheduling."""

import logging
from collections import deque
from dataclasses import replace
from datetime import datetime
from math import isfinite
from uuid import UUID, uuid4

from hp_atp.communication.base import DeviceClient, FaultInjection
from hp_atp.core.protection import HARD_CEILINGS, REQUIRED_UNITS, evaluate_protection, execute_protection_stop
from hp_atp.core.state_machine import StateEvent, StateMachine, SystemState
from hp_atp.models.command import CommandRequest, CommandStatus, CommandUpdate
from hp_atp.models.measurement import Measurement, RunOrigin

logger = logging.getLogger(__name__)


class SimulationSession:
    def __init__(self, client: DeviceClient) -> None:
        self.client = client
        self.output_allowed = None
        self.config = client.config
        self._state = StateMachine()
        self._connected = False
        self._required_samples: dict[str, tuple[datetime, float]] = {}
        self._frame_issue: str | None = "stale"
        self.queue: deque[CommandRequest] = deque()
        self.active: CommandRequest | None = None
        self.last_sent = float("-inf")
        self.history: deque[tuple[CommandRequest, CommandUpdate]] = deque(maxlen=200)
        self.latest: dict[str, tuple[CommandRequest, CommandUpdate]] = {}
        self.dispatched: dict[str, float | bool] = {}
        self._setpoints: dict[str, float | bool] = {}
        self.measurements: dict[str, Measurement] = {}
        self.started_at: float | None = None
        self.alarm: str | None = None

    @property
    def state(self) -> SystemState:
        return self._state.state

    @property
    def connected(self) -> bool:
        return self._connected and self.client.get_status().connected

    @property
    def measurements_fresh(self) -> bool:
        if not self.connected or self._frame_issue is not None:
            return False
        now = self.client.clock()
        return all(now - received < self.config.stale_after_s for _, received in self._required_samples.values())

    @property
    def elapsed(self) -> float | None:
        return None if self.started_at is None else self.client.clock() - self.started_at

    @property
    def feedback(self) -> dict[str, float]:
        return self.client.get_status().feedback

    @property
    def setpoints(self) -> dict[str, float | bool]:
        """Active targets, separate from a draft or an unacknowledged request."""
        return self._setpoints.copy()

    def connect(self) -> None:
        self.client.connect()
        if not self.client.get_status().connected:
            raise ValueError("Connection unavailable")
        self._state.dispatch(StateEvent.CONNECT)
        self._connected = True
        logger.info("SIMULATION connected")

    def disconnect(self) -> None:
        self._clear_commands()
        self.client.disconnect()
        self._state.dispatch(StateEvent.DISCONNECT)
        self._connected = False
        self.started_at = None
        self.measurements.clear()
        self._required_samples.clear()
        self._frame_issue = "stale"
        logger.warning("SIMULATION disconnected")

    def start(self, *, initial=None) -> None:
        if self.state != SystemState.IDLE or not self.connected or self._alarm_reason():
            raise ValueError("start_unavailable")
        if initial is not None:
            from hp_atp.communication.mock_client import MockClient
            if not isinstance(self.client, MockClient):
                raise ValueError("Automatic output is available only in simulation")
            self.client.model.targets.update(initial)
        self._state.dispatch(StateEvent.PREPARE)
        self._state.dispatch(StateEvent.READY)
        self.client.set_running(True)
        self._state.dispatch(StateEvent.START)
        self._setpoints = {key: spec.initial for key, spec in self.config.actuators.items()}
        self._setpoints.update(initial or {})
        self.started_at = self.client.clock()

    def stop(self) -> None:
        self._state.dispatch(StateEvent.STOP)
        self.client.set_running(False)
        self._clear_commands()
        self.started_at = None

    def emergency_stop(self) -> None:
        self._state.dispatch(StateEvent.EMERGENCY_STOP)
        self.client.set_running(False, immediate=True)
        self._clear_commands()
        self.started_at = None
        self.alarm = "emergency"

    def reset(self) -> None:
        self._state.dispatch(StateEvent.RESET, conditions_clear=self.connected and self._alarm_reason() is None)
        self.alarm = None

    def inject(self, fault: str | None) -> None:
        if not isinstance(self.client, FaultInjection):
            raise ValueError("Fault injection unavailable")
        self.client.inject_fault(fault)

    def submit(self, actuator: str, value: float) -> UUID:
        spec = self.config.actuators[actuator]
        if self.state != SystemState.RUNNING or not self.connected or self._alarm_reason():
            raise ValueError("start_unavailable")
        if (not isfinite(value) or not spec.min <= value <= spec.max
                or (actuator == "relay" and value not in (0, 1))):
            raise ValueError("out_of_range")
        if self.output_allowed and not self.output_allowed(actuator, value):
            raise ValueError("start_unavailable")
        for request in (*self.queue, self.active):
            if request is not None and request.actuator_id == actuator:
                if request.setpoint == value:
                    return request.request_id
                raise ValueError("pending_command")
        previous = self.latest.get(actuator)
        if previous and previous[1].status == CommandStatus.ACKNOWLEDGED and previous[0].setpoint == value:
            return previous[0].request_id
        request = CommandRequest(uuid4(), actuator, value, self.client.utcnow())
        self.queue.append(request)
        self._record(request, CommandStatus.QUEUED)
        return request.request_id

    def tick(self) -> None:
        if not self._connected:
            return
        self.client.advance()
        if not self.connected:
            self.disconnect()
            return
        now = self.client.clock()
        self.measurements = self.client.get_measurements()
        self._frame_issue = self._check_frame(now)
        if self._frame_issue == "stale":
            self.measurements = {
                key: replace(sample, invalid_reason=sample.invalid_reason or "stale")
                for key, sample in self.measurements.items()
            }
        reason = self._alarm_reason()
        if reason and self.state in {SystemState.RUNNING, SystemState.STOPPING}:
            self.alarm = reason
            self._state.dispatch(StateEvent.FAULT)
            execute_protection_stop(self.client)
            self._clear_commands()
            self.started_at = None
            logger.warning("SIMULATION alarm %s", reason)
        if self.state == SystemState.STOPPING and not any(self.feedback.values()):
            self._state.dispatch(StateEvent.STOPPED)
        self._poll_commands(now)

    def _check_frame(self, now: float) -> str | None:
        utc_now = self.client.utcnow()
        for key, unit in REQUIRED_UNITS.items():
            sample = self.measurements.get(key)
            if sample is None:
                return "stale"
            if (not sample.valid or sample.channel_id != key or sample.unit_si != unit
                    or sample.origin != RunOrigin.SIMULATION or sample.value_si is None or sample.value_si <= 0):
                self.measurements[key] = replace(sample, invalid_reason=sample.invalid_reason or "sensor")
                return "sensor"
            if abs((utc_now - sample.timestamp).total_seconds()) >= self.config.stale_after_s:
                return "stale"
            previous = self._required_samples.get(key)
            if previous is None or sample.timestamp > previous[0]:
                self._required_samples[key] = (sample.timestamp, now)
            elif sample.timestamp < previous[0] or now - previous[1] >= self.config.stale_after_s:
                return "stale"
        if any(not sample.valid or sample.origin != RunOrigin.SIMULATION for sample in self.measurements.values()):
            return "sensor"
        return None

    def _alarm_reason(self) -> str | None:
        status_alarm = self.client.get_status().alarm
        if status_alarm or self._frame_issue:
            return status_alarm or self._frame_issue
        if not self.measurements_fresh:
            return "stale"
        for key, ceiling in HARD_CEILINGS.items():
            if self.measurements[key].value_si >= ceiling:
                return "high" if key == "high" else "hot"
        return next((alarm for alarm, triggered in evaluate_protection(
            self.config, self.measurements,
        ).items() if triggered), None)

    def _poll_commands(self, now: float) -> None:
        updates = self.client.poll_updates()
        if self.active:
            request = self.active
            for update in updates:
                if update.request_id == request.request_id:
                    if update.status == CommandStatus.ACKNOWLEDGED:
                        self._setpoints[request.actuator_id] = request.setpoint
                    self._record(request, update.status, command=request.setpoint, ack=update)
                    self.active = None
                    break
        if self.active and now - self.last_sent >= self.config.timeout_s:
            self._record(self.active, CommandStatus.TIMED_OUT, command=self.active.setpoint)
            self.active = None
            self.client.cancel_pending()
        if self.state != SystemState.RUNNING or not self.queue or self.active or now - self.last_sent < self.config.interval_s:
            return
        request = self.queue.popleft()
        if self.output_allowed and not self.output_allowed(request.actuator_id, request.setpoint):
            self._record(request, CommandStatus.REJECTED, reason="Protection output limit")
            return
        self.last_sent = now
        try:
            self.client.send_command(request)
        except (OSError, ValueError) as exc:
            self._record(request, CommandStatus.REJECTED, reason=str(exc))
        else:
            self.active = request
            self.dispatched[request.actuator_id] = request.setpoint
            self._record(request, CommandStatus.SENT, command=request.setpoint)

    def _clear_commands(self) -> None:
        if self.active:
            self._record(self.active, CommandStatus.CANCELLED, command=self.active.setpoint)
            self.active = None
        self.client.cancel_pending()
        while self.queue:
            self._record(self.queue.popleft(), CommandStatus.CANCELLED)
        self.dispatched.clear()
        self.latest.clear()
        self._setpoints.clear()

    def _record(
        self, request: CommandRequest, status: CommandStatus, *,
        command: float | bool | None = None, ack: CommandUpdate | None = None,
        reason: str | None = None,
    ) -> None:
        feedback = ack.feedback if ack and ack.feedback is not None else self.feedback.get(request.actuator_id)
        update = CommandUpdate(
            request.request_id, status, ack.timestamp if ack else self.client.utcnow(),
            command, feedback, ack.reason if ack else reason,
        )
        self.latest[request.actuator_id] = request, update
        self.history.append((request, update))
        level = logging.WARNING if status in {CommandStatus.TIMED_OUT, CommandStatus.REJECTED} else logging.INFO
        logger.log(level, "SIMULATION %s=%s %s id=%s", request.actuator_id, request.setpoint, status, request.request_id)
