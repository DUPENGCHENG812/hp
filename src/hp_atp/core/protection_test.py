"""Protection-test inputs, isolated stop execution, and transition records."""

from collections import deque
from datetime import UTC, datetime
import json
from math import isfinite

from hp_atp.core.protection import LIMITS, REQUIRED_UNITS, circuit_protection, effective_limits, execute_protection_stop


class ProtectionTest:
    def __init__(self, config, log_path):
        self.config = config
        self.log_path = log_path
        self.inputs = {}
        self.generation = 0
        self.link_fault = False
        self.active = {}
        self.events = deque(maxlen=200)
        self.error = ""
        self.running = True

    def set_input(self, sensor, value):
        if value is not None and not isfinite(value):
            raise ValueError("test_number_required")
        self.inputs[sensor] = (value, datetime.now(UTC))
        self.generation += 1

    def restore(self, sensor=None):
        if sensor is None:
            self.inputs.clear()
            self.link_fault = False
        else:
            self.inputs.pop(sensor, None)
        self.generation += 1

    def conditions(self):
        limits = effective_limits(self.config)
        return {
            **{alarm: f"{role} {op} {limits[role]:g} {REQUIRED_UNITS[role]}"
               for alarm, role, _, op in LIMITS},
            "sensor": "test_sensor_condition",
            "stale": "test_link_condition",
        }

    def sample(self, roles, frame, now):
        states = circuit_protection(self.config, roles, frame, now, link_fault=self.link_fault)
        for alarm, triggered in states.items():
            if triggered and alarm not in self.active:
                self.active[alarm] = now
                execute_protection_stop(self)
                self.record(now, alarm, True, "test_stop_command", "test_stop_simulated")
            elif not triggered and alarm in self.active:
                del self.active[alarm]
                self.record(now, alarm, False, "", "")
        return states

    def set_running(self, running, *, immediate=False):
        self.running = running

    def record(self, now, alarm, triggered, command, result, *, condition=None):
        entry = {"timestamp": now.isoformat(), "protection": alarm, "triggered": triggered,
                 "condition": condition if condition is not None else self.conditions()[alarm], "command": command, "result": result}
        self.events.append(entry)
        try:
            self.log_path.parent.mkdir(parents=True, exist_ok=True)
            with self.log_path.open("a", encoding="utf-8") as stream:
                stream.write(json.dumps(entry, ensure_ascii=False) + "\n")
        except OSError as exc:
            self.error = str(exc)
