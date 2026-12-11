"""Configure background LR8450 acquisition from registry bindings."""

from queue import Empty, Full, Queue
from threading import Event

from hp_atp.communication.devices import DeviceManager, DeviceSnapshot, LinkState
from hp_atp.communication.logger_acquisition import Channel, LoggerAcquisition
from hp_atp.core.config_manager import ConfigError
from hp_atp.core.protection import REQUIRED_UNITS


class CircuitLogger:
    def __init__(self, store, readings, parent=None, *, manager=None, stale_after=3.0):
        self.store, self.readings = store, readings
        self.manager = manager if manager is not None else DeviceManager()
        self.stale_after = stale_after
        self.profile = None
        self.profiles = None
        self.worker = None
        self.targets = ()
        self.revision = -1
        self.latest = {}
        self.seen_fault = None
        self.new_fault = None
        self.recording_samples = None
        self.recording_overflow = Event()

    def configure(self, diagram):
        self.cancel()
        critical_ids = {key for role, key in getattr(diagram, "control_inputs", {}).items() if role in REQUIRED_UNITS}
        targets = {}
        invalid = set()
        for node in diagram.layout.nodes if diagram else ():
            binding = node.sensor
            if not binding or binding.source != "logger" or not binding.input_channel or not binding.input_unit:
                continue
            address = binding.input_channel
            period = max(.1, getattr(node, "period", .1))
            critical = node.id in critical_ids or (not hasattr(diagram, "control_inputs")
                                                    and binding.display_channel in REQUIRED_UNITS)
            lifetime = self.stale_after if critical else max(3., 2 * period)
            previous = targets.get(address)
            if previous and previous.unit != binding.input_unit:
                invalid.add(address)
            targets[address] = (Channel(address, binding.input_unit, period, lifetime, critical) if previous is None else
                                Channel(address, binding.input_unit, min(period, previous.period),
                                        min(lifetime, previous.expires_in), critical or previous.critical))
        self.targets = tuple(target for address, target in targets.items() if address not in invalid)
        try:
            profiles = self.profiles = self.store.load()
            self.profile = profiles.logger
            if hasattr(profiles, "boards"):
                self.manager.configure_passive(profiles)
        except ConfigError:
            self.profile = self.profiles = None
        configured = self.profile and self.profile.host and self.profile.port and self.profile.transport == "tcp"
        self.manager.publish("logger", DeviceSnapshot(LinkState.DISCONNECTED if configured else LinkState.UNCONFIGURED, 0))

    def start(self):
        profile = self.profile
        if (self.worker is None and profile and profile.protocol == "hioki" and profile.transport == "tcp"
                and profile.host and profile.port and self.targets):
            self.revision = -1
            self.worker = LoggerAcquisition(profile, self.targets, lambda data: self.manager.publish("logger", data),
                                            received=self.buffer_sample)
            self.worker.start()

    def cancel(self):
        if self.worker:
            self.worker.close()
            self.worker = None
        self.readings.clear_source("logger")
        self.latest.clear()
        self.seen_fault = self.manager.snapshot("logger").last_fault
        self.new_fault = None
        self.revision = -1

    def poll(self):
        self.start()
        snapshot = self.manager.snapshot("logger")
        self.new_fault = snapshot.last_fault if snapshot.last_fault != self.seen_fault else None
        self.seen_fault = snapshot.last_fault
        if snapshot.revision == self.revision:
            return
        self.revision = snapshot.revision
        for address, sample in snapshot.values:
            if self.latest.get(address) == sample:
                continue
            self.latest[address] = sample
            if sample.reason:
                self.readings.clear_device_value("logger", "", address, sample.reason)
            else:
                self.readings.set_device_value("logger", "", address, sample.value, sample.unit,
                                               sample.received_at, sample.expires_in,
                                               measured_at=sample.measured_at)


    @property
    def critical_link_fault(self):
        return self.new_fault is not None and any(target.critical for target in self.targets)

    def begin_recording(self):
        self.recording_overflow.clear()
        self.recording_samples = Queue(maxsize=4096)

    def end_recording(self):
        self.recording_samples = None

    def buffer_sample(self, address, sample):
        queue = self.recording_samples
        if queue is not None:
            try:
                queue.put_nowait((address, sample))
            except Full:
                self.recording_overflow.set()

    def drain_samples(self):
        queue = self.recording_samples
        if queue is None:
            return ()
        result = []
        for _ in range(queue.qsize()):
            try:
                result.append(queue.get_nowait())
            except Empty:
                break
        if self.recording_overflow.is_set():
            raise OSError("Logger archive input queue overflowed")
        return result
