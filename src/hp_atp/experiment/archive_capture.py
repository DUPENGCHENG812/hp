"""Adapt phase-2 recorder snapshots to long-term archival rows."""

import hashlib
import json
from datetime import UTC, datetime
from functools import lru_cache
from math import isfinite
from uuid import UUID

from hp_atp.acquisition.airflow import AIRFLOW_CHANNELS
from hp_atp.acquisition.circuit_readings import converted_value
from hp_atp.models.circuit_analysis import Formula, sensor_variable
from hp_atp.storage.archive import utc
from hp_atp.storage.archive_writer import ArchiveWriter, Rotation, event
from hp_atp.thermodynamics.cycle import METRICS

DEFAULT_ROTATION = Rotation()
FAN_FEEDBACK = {channel: f"fb_{fan}" for fan, channel in AIRFLOW_CHANNELS.items()}


@lru_cache(maxsize=256)
def formula_channels(expression):
    return Formula("archive", expression).names


def measurement_context(point):
    return {
        "measurement_id": point.channel_id, "observed_at": utc(point.timestamp),
        "device_at": utc(point.device_timestamp) if point.device_timestamp else None,
        "received_at": utc(point.received_at) if point.received_at else None,
        "value_si": point.value_si, "unit_si": point.unit_si, "source": str(point.source),
        "valid": point.valid, "reason": point.invalid_reason,
    }


class ArchiveCapture:
    def __init__(self, root, project_id, metadata, mode, start, *, rotation=DEFAULT_ROTATION):
        self.writer = ArchiveWriter(root, project_id, metadata, mode, start, rotation=rotation)
        self.identities = {}
        self.status = {}
        self.alarm = None
        self.command = None
        self.stable = None
        self.interval_floor = start
        self.calculations = {}
        self.writer.submit("rows", start, [event("start")])

    def row_id(self, *fields):
        values = json.dumps([self.writer.run_id, *fields], ensure_ascii=False)
        return str(UUID(bytes=hashlib.sha256(values.encode()).digest()[:16]))

    def capture(self, frame, monitor, control, now, session, *, bindings, raw_samples, stability, cycle,
                analysis=None, alarms=()):
        writer = self.writer
        writer.check()
        rows = []
        delayed = []
        for key, point in frame.items():
            if point.source == "TEST_INPUT" or point.origin != writer.mode:
                continue
            if key in FAN_FEEDBACK or point.source == "DERIVED":
                delayed.append((key, point))
                continue
            if key.startswith(("set_", "sent_")):
                if point.valid:
                    rows.append({"kind": "control", "measurement_id": key, "value_si": point.value_si,
                                 "unit_si": point.unit_si, "source": str(point.source), "valid": True,
                                 "time_basis": "runtime"})
                continue
            binding = bindings.get(key)
            device = binding.source if binding else ("simulation" if writer.mode == "SIMULATION" else None)
            if binding and binding.board_id:
                device = f"{device}:{binding.board_id}"
            channel = binding.input_channel if binding else key if writer.mode == "SIMULATION" else None
            cached = raw_samples.get((binding.source, binding.board_id, channel)) if binding else None
            received = point.received_at
            device_time = point.device_timestamp
            reason = point.invalid_reason
            received_event = received is not None or writer.mode == "SIMULATION" and point.valid
            if received_event and not (binding and binding.source == "logger" and writer.mode == "HARDWARE"):
                stamp = utc(device_time or received or point.timestamp)
                identity = device, channel, stamp
                # Phase 2 rejects regressing host receipts; repeated device time is the same measurement.
                previous = self.identities.get(key)
                if previous is None or identity[:2] != previous[:2] or stamp > previous[2]:
                    identifier = self.row_id("raw", key, *identity)
                    self.identities[key] = identity
                    if cached and cached[2] != received:
                        cached = None
                    rows.append({
                        "kind": "raw", "sample_id": identifier, "observed_at": stamp,
                        "device_at": utc(device_time) if device_time else None,
                        "received_at": utc(received) if received else None, "measurement_id": key,
                        "device_id": device, "channel": channel,
                        "raw_value": cached[0] if cached else None, "raw_unit": cached[1] if cached else None,
                        "value_si": point.value_si, "unit_si": point.unit_si, "source": str(point.source),
                        "valid": point.valid, "reason": reason,
                        "time_basis": "device" if device_time else "pc_receive" if received else "simulation",
                    })
            if self.status.get(key, (True, None)) != (point.valid, reason) and not point.valid:
                rows.append({
                    "kind": "status", "measurement_id": key, "device_id": device, "channel": channel,
                    "unit_si": point.unit_si, "source": str(point.source), "valid": False,
                    "reason": reason, "time_basis": "runtime",
                })
            self.status[key] = point.valid, reason

        for key, point in delayed:
            feedback = frame.get(FAN_FEEDBACK.get(key))
            details = {"rpm": measurement_context(feedback)} if feedback is not None else {}
            rows.extend(self.calculated(key, point.value_si, point.unit_si, point.timestamp,
                                        str(point.source), point.invalid_reason, inputs=details))
        formula_docs = {f"formula:{entry.key}": entry for entry in analysis.formulas} if analysis else {}
        point_docs = {f"enthalpy:{entry.key}": entry for entry in analysis.points} if analysis else {}
        aliases = {sensor_variable(key): item for key, item in frame.items()} if formula_docs else {}
        for key, point in monitor.items():
            if key.startswith(("measurement:", "metric:")) or point.source == "TEST_INPUT":
                continue
            formula, custom = formula_docs.get(key), point_docs.get(key)
            inputs = {}
            if formula and point.value is not None:
                inputs = {name: measurement_context(aliases[name]) if name in aliases
                          else {"calculated_variable": name} for name in formula_channels(formula.expression)}
            elif custom:
                inputs = {"pressure_id": custom.pressure, "temperature_id": custom.temperature}
            rows.extend(self.calculated(key, point.value, point.unit, point.timestamp, point.source, None,
                                        inputs=inputs))
        if cycle:
            inputs = {role: measurement_context(point) for role, point in cycle.inputs.items()}
            for key, metric in cycle.metrics.items():
                rows.extend(self.calculated(f"metric:{key}", metric.value, METRICS[key],
                                            cycle.timestamp, str(metric.source), metric.reason,
                                            inputs=inputs, computed_at=cycle.computed_at))
        else:
            for key in tuple(self.calculations):
                if key.startswith("metric:") and self.calculations[key][0] is not None:
                    rows.extend(self.calculated(key, None, METRICS[key.removeprefix("metric:")], None,
                                                "DERIVED", "unavailable"))
        if control:
            rows.append({"kind": "control", "measurement_id": "controller", "payload": dict(control),
                         "source": "RUNTIME", "valid": True, "time_basis": "runtime"})
        if writer.mode == "SIMULATION":
            updates = []
            for request, update in reversed(session.history):
                if update == self.command:
                    break
                if update.timestamp < datetime.fromisoformat(writer.start_at):
                    break
                updates.append({
                    "kind": "control", "measurement_id": request.actuator_id, "source": "SIMULATED",
                    "observed_at": utc(update.timestamp), "valid": True, "time_basis": "simulation",
                    "payload": {"request_id": str(request.request_id), "target": request.setpoint,
                                "sent": update.command, "feedback": update.feedback,
                                "ack": str(update.status), "reason": update.reason},
                })
            if session.history:
                self.command = session.history[-1][1]
            rows.extend(reversed(updates))
        state = session.alarm, str(session.state), control.get("protection"), control.get("reason"), alarms
        if state != self.alarm:
            self.alarm = state
            rows.append(event("state_or_protection", state))
        self.update_stability(stability, now)
        if rows:
            writer.submit("rows", now, rows)

    def logger_samples(self, samples, nodes, now):
        by_address = {}
        for node in nodes:
            if node.sensor and node.sensor.source == "logger" and node.sensor.input_channel:
                by_address.setdefault(node.sensor.input_channel, []).append(node)
        rows = []
        for address, sample in samples:
            stamp = utc(sample.measured_at or sample.received_at)
            for node in by_address.get(address, ()):
                identity = "logger", address, stamp
                previous = self.identities.get(node.id)
                if previous is not None and identity[:2] == previous[:2] and stamp <= previous[2]:
                    continue
                identifier = self.row_id("raw", node.id, *identity)
                self.identities[node.id] = identity
                value = (converted_value(node.sensor, sample.value, sample.unit, node.unit_si)
                         if sample.value is not None else None)
                valid = value is not None and isfinite(value) and not sample.reason
                rows.append({
                    "kind": "raw", "sample_id": identifier, "observed_at": stamp,
                    "received_at": utc(sample.received_at),
                    "device_at": utc(sample.measured_at) if sample.measured_at else None,
                    "measurement_id": node.id, "device_id": "logger", "channel": address,
                    "raw_value": sample.value, "raw_unit": sample.unit,
                    "value_si": value if valid else None, "unit_si": node.unit_si,
                    "source": "MEASURED", "valid": valid,
                    "reason": None if valid else (sample.reason or "analysis_units_invalid"),
                    "time_basis": "device" if sample.measured_at else "pc_receive",
                })
        if rows:
            self.writer.submit("rows", now, rows)

    def calculated(self, key, value, unit, stamp, source, reason, *, inputs=None, computed_at=None):
        if value is None and stamp is None and key not in self.calculations:
            return []
        identity = stamp, value, unit, source, reason
        if self.calculations.get(key) == identity:
            return []
        self.calculations[key] = identity
        row = {"kind": "calculated", "measurement_id": key, "value_si": value, "unit_si": unit,
               "source": source, "valid": value is not None, "reason": reason or (None if value is not None else "missing"),
               "payload": {"inputs": inputs or {}, "input_time": utc(stamp) if stamp else None,
                           "computed_at": utc(computed_at) if computed_at else None},
               "time_basis": "runtime"}
        if computed_at:
            row["observed_at"] = utc(computed_at)
        return [row]

    def update_stability(self, stability, now):
        current = None
        if stability is not None and stability[0].stable_since is not None:
            current = (max(datetime.fromtimestamp(stability[0].stable_since, UTC), self.interval_floor), stability[1])
        if self.stable and current != self.stable:
            start, params = self.stable
            if now > start:
                self.writer.submit("interval", now, (utc(start), utc(now), params))
        self.stable = current

    def finish(self, now):
        try:
            self.update_stability(None, now)
        except OSError:
            pass
        return self.writer.finish(now)
