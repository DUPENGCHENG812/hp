"""Read configured LR8450 bindings without involving the debug window."""

from datetime import UTC, datetime
from time import monotonic

from hp_atp.communication.logger_console import HIOKI_READ_QUERY, LoggerTransport, parse_value, read_command
from hp_atp.core.config_manager import ConfigError


class CircuitLogger:
    def __init__(self, store, readings, parent):
        self.store = store
        self.readings = readings
        self.transport = LoggerTransport(parent)
        self.transport.completed.connect(self.completed)
        self.targets = ()
        self.index = 0
        self.request = None
        self.next_read = 0.0
        self.profile = None
        self.periods = {}
        self.due = {}

    def configure(self, diagram):
        self.cancel()
        self.readings.clear_source("logger")
        units = {}
        self.periods = {}
        self.due.clear()
        if diagram is not None:
            for node in diagram.layout.nodes:
                binding = node.sensor
                if binding and binding.source == "logger" and binding.input_channel and binding.input_unit:
                    units.setdefault(binding.input_channel, set()).add(binding.input_unit)
                    self.periods[binding.input_channel] = getattr(node, "period", 0.0)
        self.targets = tuple((address, next(iter(options))) for address, options in units.items() if len(options) == 1)
        self.index = 0
        self.next_read = 0
        try:
            self.profile = self.store.load().logger
        except ConfigError:
            self.profile = None

    def cancel(self):
        self.transport.cancel()
        self.request = None

    def poll(self):
        now = monotonic()
        profile = self.profile
        if (not profile or profile.protocol != "hioki" or profile.transport != "tcp"
                or not profile.host or not profile.port or not self.targets
                or self.transport.active or now < self.next_read):
            return
        for _ in self.targets:
            target = self.targets[self.index]
            self.index = (self.index + 1) % len(self.targets)
            if now >= self.due.get(target[0], 0):
                self.request = target
                self.due[target[0]] = now + self.periods[target[0]]
                break
        else:
            return
        self.next_read = now + 0.1
        try:
            self.transport.submit(profile, read_command(HIOKI_READ_QUERY, self.request[0]))
        except (ConfigError, ValueError) as exc:
            self.readings.clear_device_value("logger", "", self.request[0], str(exc))
            self.request = None

    def completed(self, status, raw, elapsed):
        request, self.request = self.request, None
        if request is None:
            return
        address, unit = request
        if status == "logger_received":
            try:
                value, unit = parse_value(raw, unit, hioki=True)
            except ValueError as exc:
                status = str(exc)
            else:
                lifetime = max(3, 2 * self.periods[address], 2 * len(self.targets) * self.profile.timeout_ms / 1000)
                self.readings.set_device_value("logger", "", address, value, unit, datetime.now(UTC), lifetime)
                return
        self.readings.clear_device_value("logger", "", address, status)
