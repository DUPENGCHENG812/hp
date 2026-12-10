"""Software protection policy shared by automatic and manual simulation control."""

from math import isfinite

from hp_atp.core.control_inputs import control_values
from hp_atp.core.protection import ControlProtection, REQUIRED_UNITS, control_protection, effective_limits
from hp_atp.core.run_mode import RunMode
from hp_atp.core.state_machine import SystemState


class SafetySupervisor:
    def __init__(self, config):
        self.config = config
        self.mode = RunMode.SIMULATION
        self.settings = None
        self.monitor_stop = False
        self.mapped_inputs = None

    @property
    def thresholds(self):
        stop = effective_limits(self.config)
        thresholds = {"stop": stop}
        for level in ("warning", "limit"):
            configured = getattr(self.settings, level) if self.settings else {}
            thresholds[level] = {key: value for key, value in configured.items() if value < stop[key]}
        return thresholds

    def reason(self, samples, issue=None):
        if issue:
            return issue
        for role, stop in self.thresholds["stop"].items():
            sample = samples.get(role)
            if (not sample or not sample.valid or sample.value_si is None or sample.value_si <= 0
                    or sample.unit_si != REQUIRED_UNITS[role]):
                return "sensor"
            crossed = sample.value_si <= stop if role == "low" else sample.value_si >= stop
            if crossed:
                return "hot" if role == "discharge" else role
        return None

    def evaluate(self, samples, values, *, healthy, monitor_stop=None):
        stop = self.monitor_stop if monitor_stop is None else monitor_stop
        if stop:
            return ControlProtection("stop", "Monitor threshold")
        if not healthy:
            return ControlProtection("stop", "Invalid, missing or stale protection data")
        reason = self.reason(samples)
        if reason:
            return ControlProtection("stop", reason)
        if self.settings:
            thresholds = self.thresholds
            return control_protection(values, thresholds["warning"], thresholds["limit"], healthy=True)
        return ControlProtection("clear")

    def command_decision(self, session):
        samples = session.measurements if self.mapped_inputs is None else self.mapped_inputs
        values = control_values(samples, session.client.utcnow(), self.config.stale_after_s, self.mode)
        healthy = session.measurements_fresh and all(key in values for key in REQUIRED_UNITS)
        return self.evaluate(samples, values, healthy=healthy)

    def output_allowed(self, decision, value, current):
        return (self.mode == RunMode.SIMULATION and decision.level != "stop"
                and (decision.level != "limit" or value <= current))


class CommandArbiter:
    def __init__(self, supervisor):
        self.supervisor = supervisor

    def validate_target(self, actuator, value):
        spec = self.supervisor.config.actuators.get(actuator)
        if (spec is None or type(value) not in (int, float, bool) or not isfinite(value)
                or not spec.min <= value <= spec.max or (actuator == "relay" and value not in (0, 1))):
            raise ValueError("out_of_range")

    def authorize(self, session, actuator, value, reason):
        self.validate_target(actuator, value)
        if session.state != SystemState.RUNNING or reason:
            raise ValueError("start_unavailable")
        decision = self.supervisor.command_decision(session)
        current = session.setpoints.get(actuator, session.feedback.get(actuator, 0.0))
        if not self.supervisor.output_allowed(decision, value, current):
            raise ValueError("start_unavailable")

    def valid_feedback(self, actuator, value):
        spec = self.supervisor.config.actuators.get(actuator)
        return (spec is not None and type(value) in (float, int, bool) and isfinite(value)
                and 0 <= value <= spec.max and (actuator != "relay" or value in (0, 1)))
