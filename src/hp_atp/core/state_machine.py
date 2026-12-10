"""Simulation state transitions with fault latching across disconnections."""

import logging
from enum import StrEnum

logger = logging.getLogger(__name__)


class SystemState(StrEnum):
    DISCONNECTED = "DISCONNECTED"
    IDLE = "IDLE"
    INITIALIZING = "INITIALIZING"
    READY = "READY"
    RUNNING = "RUNNING"
    STOPPING = "STOPPING"
    FAULT = "FAULT"
    EMERGENCY_STOP = "EMERGENCY_STOP"


class StateEvent(StrEnum):
    CONNECT = "CONNECT"
    DISCONNECT = "DISCONNECT"
    PREPARE = "PREPARE"
    READY = "READY"
    START = "START"
    STOP = "STOP"
    STOPPED = "STOPPED"
    FAULT = "FAULT"
    EMERGENCY_STOP = "EMERGENCY_STOP"
    RESET = "RESET"


class InvalidTransition(ValueError):
    """The requested event is unavailable in the current state."""


_TRANSITIONS = {
    (SystemState.IDLE, StateEvent.PREPARE): SystemState.INITIALIZING,
    (SystemState.INITIALIZING, StateEvent.READY): SystemState.READY,
    (SystemState.READY, StateEvent.START): SystemState.RUNNING,
    (SystemState.RUNNING, StateEvent.STOP): SystemState.STOPPING,
    (SystemState.STOPPING, StateEvent.STOPPED): SystemState.IDLE,
}


class StateMachine:
    """The application service owns and serializes calls to this instance."""

    def __init__(self) -> None:
        self._connected = False
        self._state = SystemState.DISCONNECTED
        self._latch: SystemState | None = None

    @property
    def state(self) -> SystemState:
        return self._state

    def dispatch(self, event: StateEvent, *, conditions_clear: bool = False) -> SystemState:
        previous = self.state
        target = self._apply(event, conditions_clear)
        self._state = target
        if target != previous:
            logger.info("SIMULATION %s -> %s (%s)", previous, target, event)
        return target

    def _apply(self, event: StateEvent, conditions_clear: bool) -> SystemState:
        if event == StateEvent.EMERGENCY_STOP:
            self._latch = SystemState.EMERGENCY_STOP
            return self._latch
        if event == StateEvent.FAULT:
            if self._latch != SystemState.EMERGENCY_STOP:
                self._latch = SystemState.FAULT
            return self._latch
        if event == StateEvent.CONNECT and not self._connected:
            self._connected = True
            return self._latch or SystemState.IDLE
        if event == StateEvent.DISCONNECT and self._connected:
            self._connected = False
            return self._latch or SystemState.DISCONNECTED
        if event == StateEvent.RESET and self._connected and self._latch and conditions_clear:
            self._latch = None
            return SystemState.IDLE
        target = _TRANSITIONS.get((self.state, event))
        if target is not None:
            return target
        logger.warning("SIMULATION rejected event %s in %s", event, self.state)
        raise InvalidTransition(f"{event} is unavailable in {self.state}")
