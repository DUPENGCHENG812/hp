"""Resolve circuit sensor readings without feeding the equipment control session."""

from bisect import bisect_right
from collections import deque
from collections.abc import Callable
from datetime import datetime, timedelta
from math import isfinite
from operator import itemgetter

from hp_atp.core.control_inputs import SIMULATION_CHANNELS, mapped_samples
from hp_atp.models.circuit_analysis import SENSOR_UNITS, formula_variable, sensor_variable
from hp_atp.models.measurement import DataSource, Measurement, RunOrigin
from hp_atp.thermodynamics.properties import PropertyError

GAUGE_SCALES = {"Pa(g)": 1, "kPa(g)": 1e3, "MPa(g)": 1e6}

UNITS = {
    "Pa(a)": ("Pa", 1, 0), "kPa(a)": ("Pa", 1000, 0),
    "Pa": ("Pa", 1, 0), "kPa": ("Pa", 1000, 0), "MPa": ("Pa", 1e6, 0), "MPa(a)": ("Pa", 1e6, 0),
    "K": ("K", 1, 0), "°C": ("K", 1, 273.15), "degC": ("K", 1, 273.15),
    "kg/s": ("kg/s", 1, 0), "kg/h": ("kg/s", 1 / 3600, 0), "kg/min": ("kg/s", 1 / 60, 0),
    "m³/s": ("m³/s", 1, 0), "m³/h": ("m³/s", 1 / 3600, 0),
    "m3/s": ("m³/s", 1, 0), "m3/h": ("m³/s", 1 / 3600, 0),
    "m/s": ("m/s", 1, 0), "%": ("1", .01, 0), "%RH": ("1", .01, 0), "1": ("1", 1, 0),
}


def converted_value(binding, raw, unit, expected):
    if binding.input_unit:
        return raw * binding.scale + binding.offset if binding.input_unit == unit else None
    conversion = UNITS.get(unit)
    return raw * conversion[1] + conversion[2] if conversion and conversion[0] == expected else None


class CircuitReadings:
    def __init__(self, channels) -> None:
        self.channels = channels
        self.device_samples = {}
        self.device_errors = {}
        self.device_timestamps = {}
        self.history = {}
        self.origin = None

    def set_device_value(self, source, board_id, address, value, unit, stamp, lifetime, *, measured_at=None) -> None:
        key = source, board_id, address
        if (source not in ("logger", "board", "meter") or not address
                or not isinstance(stamp, datetime) or stamp.utcoffset() != timedelta(0)
                or (measured_at is not None and (not isinstance(measured_at, datetime)
                    or measured_at.utcoffset() != timedelta(0) or measured_at > stamp))
                or type(value) not in (float, int) or not isfinite(value) or not isfinite(lifetime)
                or not 0 < lifetime <= 86400):
            self.clear_device_value(source, board_id, address, "sensor")
            return
        previous = self.device_samples.get(key)
        if previous and stamp < previous[2]:
            self.clear_device_value(source, board_id, address, "stale")
            return
        self.device_errors.pop(key, None)
        self.device_timestamps[key] = measured_at
        self.device_samples[key] = (value, unit, stamp, stamp + timedelta(seconds=lifetime))

    def clear_device_value(self, source, board_id, address, reason=None):
        key = source, board_id, address
        self.device_samples.pop(key, None)
        self.device_timestamps.pop(key, None)
        if reason is not None:
            self.device_errors[key] = reason

    def connection_state(self, binding):
        key = binding.source, binding.board_id, binding.input_channel
        return self.device_errors.get(key, "logger_received" if key in self.device_samples else "data_offline")

    def clear_source(self, source: str) -> None:
        self.device_samples = {key: value for key, value in self.device_samples.items() if key[0] != source}
        self.device_errors = {key: value for key, value in self.device_errors.items() if key[0] != source}
        self.device_timestamps = {key: value for key, value in self.device_timestamps.items() if key[0] != source}
        self.history.clear()

    def has_fresh_source(self, source: str, now: datetime) -> bool:
        return any(key[0] == source and isfinite(sample[0]) and now <= sample[3]
                   for key, sample in self.device_samples.items())

    def sensor_unit(self, node):
        channel = self.channels.get(node.sensor.display_channel)
        return getattr(node, "unit", "") or SENSOR_UNITS.get(node.kind) or (channel.unit_si if channel else "")

    def raw_sample(self, node, now):
        binding = node.sensor
        sample = self.device_samples.get((binding.source, binding.board_id, binding.input_channel))
        return sample if sample is not None and sample[2] <= now <= sample[3] else None

    @staticmethod
    def by_role(diagram, frame):
        if diagram is None:
            return {}
        by_channel = {}
        for node in diagram.layout.nodes:
            if node.sensor and node.sensor.display_channel and node.id in frame:
                by_channel.setdefault(node.sensor.display_channel, []).append(node)
        selected = {}
        for role, candidates in by_channel.items():
            canonical = next((frame[node.id] for node in candidates if node.id == role), None)
            aliases = [frame[node.id] for node in candidates if node.id != role and frame[node.id].valid]
            if canonical is not None and canonical.valid:
                selected[role] = canonical
            elif len(aliases) == 1:
                selected[role] = aliases[0]
            elif canonical is not None:
                selected[role] = canonical
            elif len(candidates) == 1:
                selected[role] = frame[candidates[0].id]
        mapping = getattr(diagram, "control_inputs", None)
        if mapping is not None:
            for role in mapping:
                selected.pop(role, None)
            selected.update(mapped_samples(mapping, frame))
        return selected

    def with_test_inputs(self, diagram, actual, overrides):
        if diagram is None:
            return {}
        effective = dict(actual)
        for node in diagram.layout.nodes:
            if node.sensor and node.id in overrides and (unit := self.sensor_unit(node)):
                value, stamp = overrides[node.id]
                effective[node.id] = Measurement(
                    node.id, stamp, value, unit, RunOrigin.HARDWARE, DataSource.TEST_INPUT,
                    "sensor" if value is None else None,
                )
        return effective

    def resolve(self, diagram, simulated, simulation_active: bool, now: datetime) -> dict[str, Measurement]:
        origin = RunOrigin.SIMULATION if simulation_active else RunOrigin.HARDWARE
        if origin != self.origin:
            self.origin = origin
            self.history.clear()
        if diagram is None:
            return {}
        for key, value in tuple(self.device_samples.items()):
            if now > value[3]:
                del self.device_samples[key]
                self.device_timestamps.pop(key, None)
                self.device_errors[key] = "stale"
        frame = {}
        for node in diagram.layout.nodes:
            binding = node.sensor
            if binding is None:
                continue
            expected = self.sensor_unit(node)
            if simulation_active:
                reading = simulated.get(SIMULATION_CHANNELS.get(binding.display_channel, binding.display_channel))
                if (reading is not None and reading.unit_si == expected and reading.origin == origin
                        and reading.source == DataSource.SIMULATED):
                    frame[node.id] = Measurement(node.id, reading.timestamp, reading.value_si, reading.unit_si,
                                                 origin, reading.source, reading.invalid_reason)
                continue
            reading = self.raw_sample(node, now)
            if reading is None:
                if hasattr(node, "period") and expected:
                    frame[node.id] = Measurement(node.id, now, None, expected, origin, DataSource.MEASURED,
                                                 self.connection_state(binding))
                continue
            raw, unit, stamp, _ = reading
            if not expected:
                continue
            value = converted_value(binding, raw, unit, expected)
            valid = value is not None and isfinite(value)
            device_time = self.device_timestamps.get((binding.source, binding.board_id, binding.input_channel))
            frame[node.id] = Measurement(node.id, device_time or stamp, value if valid else None, expected,
                                         origin, DataSource.MEASURED, None if valid else "analysis_units_invalid",
                                         received_at=stamp, device_timestamp=device_time)
        return frame

    def comparison(self, key: str, value: float | None, when: datetime, seconds: int, *,
                   transform: Callable[[float], float] | None = None) -> float | None:
        samples = self.history.setdefault(key, deque(maxlen=10_000))
        if not samples or when > samples[-1][0]:
            samples.append((when, value))
        target = when - timedelta(seconds=seconds)
        # Keep the most recent predecessor of the target and newer samples.
        # Older entries cannot contribute to the currently configured window.
        while len(samples) > 1 and samples[1][0] <= target:
            samples.popleft()
        if value is None:
            return None
        index = bisect_right(samples, target, key=itemgetter(0)) - 1
        if index < 0:
            return None
        stamp, previous = samples[index]
        if previous is None or (target - stamp).total_seconds() > max(2, seconds * .1):
            return None
        if transform is not None:
            try:
                value, previous = transform(value), transform(previous)
            except ValueError:
                return None
        if previous == 0:
            return None
        rate = (value - previous) / previous * 100
        return rate if isfinite(rate) else None


def flash_points(definitions, readings, backend, *, flash_state=None, max_skew=None):
    result = {}
    if backend is None:
        return result
    flash_state = flash_state or backend.flash
    for point in definitions:
        pressure = readings.get(point.pressure)
        temperature = readings.get(point.temperature)
        if (not pressure or not temperature or not pressure.valid or not temperature.valid
                or pressure.unit_si != "Pa" or temperature.unit_si != "K"
                or pressure.value_si <= 0 or temperature.value_si <= 0
                or pressure.origin != temperature.origin
                or (max_skew is not None and DataSource.TEST_INPUT not in (pressure.source, temperature.source)
                    and abs((pressure.timestamp - temperature.timestamp).total_seconds()) >= max_skew)):
            continue
        try:
            properties = flash_state("PT", pressure.value_si, temperature.value_si)
        except (PropertyError, OSError, ValueError):
            continue
        result[point.key] = (properties, max(pressure.timestamp, temperature.timestamp))
    return result


def evaluated_formulas(analysis, readings, points, *, age=None, cycle=None):
    values = {sensor_variable(key): point.value_si for key, point in readings.items() if point.valid}
    stamps = {sensor_variable(key): point.timestamp for key, point in readings.items() if point.valid}
    for key, (properties, stamp) in points.items():
        if age is not None and stamp < age:
            continue
        values["h_" + key] = properties.enthalpy_j_kg
        stamps["h_" + key] = stamp
    if cycle is not None:
        for key, metric in cycle.metrics.items():
            if metric.value is not None and isfinite(metric.value):
                values["m_" + key] = metric.value
                stamps["m_" + key] = cycle.timestamp
    result = {}
    definitions = {formula_variable(item.key): item for item in analysis.formulas}
    for formula in ordered_formulas(analysis.formulas):
        variable = formula_variable(formula.key)
        try:
            value = formula.evaluate(values)
            times = [stamps[name] for name in formula.names if stamps.get(name) is not None]
            stamp = max(times, default=None)
            values[variable], stamps[variable] = value, stamp
            result[formula.key] = value, stamp
        except (ArithmeticError, KeyError, ValueError):
            result[formula.key] = None, None
    return {item.key: result.get(item.key, (None, None)) for item in definitions.values()}


def ordered_formulas(formulas):
    pending = {formula_variable(item.key): item for item in formulas}
    while pending:
        ready = [key for key, item in pending.items() if not item.names.intersection(pending)]
        if not ready:
            return
        for key in ready:
            yield pending.pop(key)
