"""Background device bench session: simulation-first, no real control writes."""

import csv
import json
import logging
import queue
import threading
import time
from datetime import UTC, datetime
from pathlib import Path

from hp_atp.acquisition.airflow import airflow_value
from hp_atp.bench.models import (
    BenchDevice,
    BenchState,
    DeviceCapability,
    DeviceKind,
    DeviceSnapshot,
    FanReading,
    LogEntry,
    SessionInfo,
    SimFault,
)
from hp_atp.bench.protocol import SimulatedPBoard

log = logging.getLogger(__name__)

FAN_MIN, FAN_MAX = 0.0, 2000.0
FAN_SPECS = {
    DeviceKind.SA_FAN: BenchDevice(
        DeviceKind.SA_FAN, "SA ファン", "SA supply fan", "SIMULATED",
        DeviceCapability(simulation=True, read_once=True, continuous=True, write=False, identify=True,
                         protocol="bench-sim-fan")),
    DeviceKind.EA_FAN: BenchDevice(
        DeviceKind.EA_FAN, "EA ファン", "EA exhaust fan", "SIMULATED",
        DeviceCapability(simulation=True, read_once=True, continuous=True, write=False, identify=True,
                         protocol="bench-sim-fan")),
}
STATIC_DEVICES = {
    DeviceKind.LOGGER: BenchDevice(
        DeviceKind.LOGGER, "データロガー", "HIOKI LR8450", "LAN/USB",
        DeviceCapability(simulation=False, read_once=True, continuous=True, identify=True, protocol="hioki-lan"),
        note="既存の Logger デバッグ/取得を使用"),
    DeviceKind.METER: BenchDevice(
        DeviceKind.METER, "電力計", "YOKOGAWA WT1806R", "Modbus/TCP",
        DeviceCapability(simulation=False, read_once=True, identify=True, protocol="modbus-tcp-fc04"),
        note="既存の Modbus 読み取り診断のみ"),
    DeviceKind.FLOW: BenchDevice(
        DeviceKind.FLOW, "冷媒流量計", "Micro Motion 1700", "1–5 V → LR8450",
        DeviceCapability(simulation=False, read_once=True, protocol="analog-logger"),
        note="Logger チャンネル経由で読み取り"),
    DeviceKind.PBOARD: BenchDevice(
        DeviceKind.PBOARD, "制御基板", "P board", "Serial (未確認)",
        DeviceCapability(simulation=True, read_once=True, identify=True, protocol="bench-sim-pboard"),
        note="実プロトコル未確認。シミュレーターのみ"),
    DeviceKind.COMPRESSOR: BenchDevice(
        DeviceKind.COMPRESSOR, "圧縮機", "—", "—", DeviceCapability(simulation=False), "読み取り専用予約"),
    DeviceKind.EEV: BenchDevice(
        DeviceKind.EEV, "電子膨張弁", "—", "—", DeviceCapability(simulation=False), "読み取り専用予約"),
    DeviceKind.VALVE: BenchDevice(
        DeviceKind.VALVE, "四方弁", "—", "—", DeviceCapability(simulation=False), "読み取り専用予約"),
    DeviceKind.RELAY: BenchDevice(
        DeviceKind.RELAY, "電源リレー", "—", "—", DeviceCapability(simulation=False), "読み取り専用予約"),
}
ALL_DEVICES = {**FAN_SPECS, **STATIC_DEVICES}


class FanSimulator:
    def __init__(self, kind: DeviceKind):
        self.kind = kind
        self.connected = False
        self.identified = False
        self.running = False
        self.target = 0.0
        self.pending_target = 0.0
        self.sent = None
        self.acknowledged = False
        self.feedback = None
        self.fault = SimFault.NONE
        self.delay_s = 0.8
        self.tau_s = 2.0
        self.pending_since = 0.0
        self.commanded = False
        self.last_update = None
        self.response_ms = None
        self.timeouts = 0
        self.errors = 0
        self.last_error = ""

    def connect(self):
        if self.fault == SimFault.DISCONNECT:
            raise OSError("bench_disconnected")
        self.connected = True
        self.identified = True
        self.last_update = datetime.now(UTC)

    def disconnect(self):
        self.connected = False
        self.identified = False
        self.running = False
        self.sent = None
        self.acknowledged = False
        self.feedback = None

    def set_target(self, rpm):
        if not FAN_MIN <= rpm <= FAN_MAX:
            raise ValueError("bench_target_range")
        self.target = float(rpm)
        self.pending_target = float(rpm)
        self.commanded = True
        self.pending_since = time.monotonic() + self.delay_s
        if self.fault == SimFault.DELAY:
            self.pending_since += 1.5

    def start(self):
        if not self.connected:
            raise OSError("bench_not_connected")
        if self.fault in (SimFault.FAULT, SimFault.TIMEOUT):
            raise OSError(self.last_error or "bench_fault")
        self.running = True
        self.commanded = True
        self.pending_since = time.monotonic() + self.delay_s

    def stop(self):
        self.running = False
        self.target = 0.0
        self.pending_target = 0.0
        self.commanded = True
        self.pending_since = time.monotonic() + self.delay_s

    def inject(self, fault: SimFault):
        self.fault = fault
        if fault == SimFault.DISCONNECT:
            self.errors += 1
            self.connected = False
            self.identified = False
            self.feedback = None
            self.sent = None
            self.acknowledged = False
        if fault == SimFault.TIMEOUT:
            self.timeouts += 1
            self.last_error = "bench_timeout"
        if fault == SimFault.FAULT:
            self.errors += 1
            self.running = False
            self.last_error = "bench_fan_fault"
        if fault == SimFault.NONE:
            self.last_error = ""
            if not self.connected:
                self.connect()

    def tick(self, dt, now):
        if self.fault == SimFault.TIMEOUT:
            self.acknowledged = False
            self.feedback = None
            self.last_update = now
            return
        if self.fault == SimFault.FAULT:
            self.feedback = None
            self.last_update = now
            return
        if not self.connected or not self.commanded:
            return
        if time.monotonic() >= self.pending_since and self.sent != self.pending_target:
            self.sent = self.pending_target
            self.acknowledged = True
            self.response_ms = 800.0 + (150.0 if self.fault == SimFault.DELAY else 0.0)
        if self.fault == SimFault.FREEZE and self.feedback is not None:
            self.last_update = now
            return
        desired = self.sent if self.sent is not None else 0.0
        if self.fault == SimFault.DEVIATION:
            desired *= 1.08
        current = 0.0 if self.feedback is None else self.feedback
        alpha = min(1.0, dt / max(0.1, self.tau_s))
        self.feedback = current + (desired - current) * alpha
        if abs(self.feedback - desired) < 0.5:
            self.feedback = desired
        self.last_update = now

    def reading(self, airflow_m3h=None, reason=""):
        state = BenchState.CONNECTED if self.connected else BenchState.DISCONNECTED
        valid = False
        reason = reason
        if self.fault == SimFault.TIMEOUT:
            state, reason = BenchState.COMMUNICATION_ERROR, "bench_timeout"
        elif self.fault == SimFault.FAULT:
            state, reason = BenchState.FAULT, "bench_fan_fault"
        elif not self.connected:
            state, reason = BenchState.DISCONNECTED, "bench_disconnected"
        elif self.fault == SimFault.FREEZE:
            state, reason = BenchState.INVALID, "bench_feedback_frozen"
        elif self.feedback is not None:
            state, valid = BenchState.RUNNING if self.running else BenchState.CONNECTED, True
        if self.fault == SimFault.FREEZE:
            valid = False
        return FanReading(
            target_rpm=self.target if self.connected else None,
            sent_rpm=self.sent if self.connected else None,
            acknowledged=bool(self.acknowledged and self.connected),
            feedback_rpm=self.feedback if self.connected else None,
            airflow_m3h=airflow_m3h if valid else None,
            response_ms=self.response_ms if self.connected else None,
            updated_at=self.last_update,
            valid=valid, reason=reason, state=state,
            source="SIMULATED", fault=self.fault,
        )


class BenchService:
    """Owns simulation state and records in a worker thread; GUI only reads snapshots."""

    def __init__(self, root: Path, *, airflow_provider=None):
        self.root = Path(root)
        self.airflow_provider = airflow_provider or (lambda kind: (None, None))
        self.fans = {kind: FanSimulator(kind) for kind in FAN_SPECS}
        self.pboard = SimulatedPBoard()
        self.pboard_connected = False
        self.devices = ALL_DEVICES
        self._lock = threading.Lock()
        self._commands = queue.Queue()
        self._snapshots = {kind: DeviceSnapshot(kind, BenchState.DISCONNECTED) for kind in ALL_DEVICES}
        self._logs = []
        self._thread = None
        self._stop = threading.Event()
        self._blocked_reason = ""
        self._session = None
        self._record_dir = None
        self._csv = None
        self._json = None
        self._log_stream = None
        self._last_tick = time.monotonic()
        self._session_id = ""

    # -- lifecycle -----------------------------------------------------
    def start(self):
        if self._thread is None:
            self._thread = threading.Thread(target=self._run, name="device-bench", daemon=True)
            self._thread.start()

    def close(self):
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=2)
            self._thread = None
        self._cmd_record_stop("closed")
        self.pboard.connected = False
        self.pboard_connected = False

    def set_blocked_reason(self, reason):
        self._blocked_reason = str(reason or "")

    def _submit(self, *command):
        self._commands.put(command)
        return True

    # -- commands ------------------------------------------------------
    def connect(self, kind: DeviceKind):
        return self._submit("connect", kind)

    def disconnect(self, kind: DeviceKind):
        return self._submit("disconnect", kind)

    def fan_target(self, kind: DeviceKind, rpm: float):
        return self._submit("target", kind, float(rpm))

    def fan_start(self, kind: DeviceKind):
        return self._submit("start", kind)

    def fan_stop(self, kind: DeviceKind):
        return self._submit("stop", kind)

    def inject(self, kind: DeviceKind, fault: SimFault):
        return self._submit("inject", kind, fault)

    def read_once(self, kind: DeviceKind):
        return self._submit("read_once", kind)

    def pboard_request(self, command: str):
        return self._submit("pboard", command)

    def start_record(self, kind: DeviceKind, note=""):
        return self._submit("record_start", kind, note)

    def stop_record(self, reason=""):
        return self._submit("record_stop", reason)

    # -- snapshots -----------------------------------------------------
    def snapshot(self):
        with self._lock:
            return {kind: value for kind, value in self._snapshots.items()}, tuple(self._logs)

    def session(self):
        return self._session

    def record_directory(self):
        return self._record_dir

    def _handle(self, command):
        if not command:
            return
        action, *args = command
        if self._blocked_reason and action not in ("record_stop",):
            self._log(DeviceKind.LOGGER, "ERROR", self._blocked_reason, error=True)
            return
        try:
            getattr(self, f"_cmd_{action}")(*args)
        except (OSError, ValueError, TimeoutError) as exc:
            device = args[0] if args and isinstance(args[0], DeviceKind) else DeviceKind.LOGGER
            self._log(device, "ERROR", str(exc), error=True)

    def _fan(self, kind):
        if kind not in self.fans:
            raise ValueError("bench_not_fan")
        return self.fans[kind]

    def _cmd_connect(self, kind: DeviceKind):
        if kind in self.fans:
            self._fan(kind).connect()
            self._log(kind, "INFO", "connected (simulated)")
        elif kind == DeviceKind.PBOARD:
            if self._blocked_reason:
                raise OSError(self._blocked_reason)
            self.pboard.connect()
            self.pboard_connected = True
            self._log(kind, "TX", "SIM:CONNECT")
            self._log(kind, "RX", "SIM-PBOARD/0.1")
        else:
            raise ValueError("bench_integration_only")

    def _cmd_disconnect(self, kind: DeviceKind):
        if kind in self.fans:
            self._fan(kind).disconnect()
            self._log(kind, "INFO", "disconnected")
        elif kind == DeviceKind.PBOARD:
            self.pboard.connected = False
            self.pboard_connected = False
            self._log(kind, "INFO", "disconnected")

    def _cmd_target(self, kind, rpm):
        self._fan(kind).set_target(rpm)
        self._log(kind, "TX", f"target {rpm:g} rpm (simulated)")

    def _cmd_start(self, kind):
        self._fan(kind).start()
        self._log(kind, "INFO", "start (simulated)")

    def _cmd_stop(self, kind):
        self._fan(kind).stop()
        self._log(kind, "INFO", "stop (simulated)")

    def _cmd_inject(self, kind, fault: SimFault):
        self._fan(kind).inject(fault)
        self._log(kind, "ERROR" if fault != SimFault.NONE else "INFO", f"fault {fault}", error=fault != SimFault.NONE)

    def _cmd_read_once(self, kind):
        if kind in self.fans:
            fan = self._fan(kind)
            fan.tick(0.2, datetime.now(UTC))
            self._log(kind, "RX", f"feedback {fan.feedback if fan.feedback is not None else '—'} rpm")
        elif kind == DeviceKind.PBOARD:
            reply = self.pboard.request("SIM:READ")
            self._log(kind, "TX", self.pboard.codec.encode("SIM:READ").hex(" "))
            self._log(kind, "RX", reply.payload, detail=f"{reply.response_ms:.0f} ms")
        else:
            raise ValueError("bench_integration_only")

    def _cmd_pboard(self, command):
        reply = self.pboard.request(command)
        self._log(DeviceKind.PBOARD, "TX", self.pboard.codec.encode(command).hex(" "))
        self._log(DeviceKind.PBOARD, "RX", reply.payload, detail=f"{reply.response_ms:.0f} ms")

    def _cmd_record_start(self, kind, note):
        if self._record_dir is not None:
            raise ValueError("bench_record_active")
        timestamp = datetime.now(UTC)
        self._session_id = timestamp.strftime("%Y%m%dT%H%M%SZ") + "-" + kind.value
        directory = self.root / "bench" / self._session_id
        directory.mkdir(parents=True, exist_ok=False)
        self._record_dir = directory
        self._session = SessionInfo(self._session_id, timestamp, kind, note=note)
        self._session_data = {"session_id": self._session_id, "device": kind.value, "mode": "SIMULATION",
                              "started_at": timestamp.isoformat(), "note": note}
        self._csv = (directory / "samples.csv").open("w", encoding="utf-8", newline="")
        self._writer = csv.writer(self._csv)
        self._writer.writerow(["timestamp", "session_id", "device", "source", "target", "sent", "ack",
                               "feedback", "airflow_m3h", "unit", "response_ms", "valid", "reason", "state", "note"])
        self._json = (directory / "session.json").open("w", encoding="utf-8")
        json.dump(self._session_data, self._json, indent=2)
        self._json.flush()
        self._log_stream = (directory / "comm.log").open("w", encoding="utf-8")
        self._log(kind, "INFO", "record started")

    def _cmd_record_stop(self, reason):
        if self._record_dir is None:
            return
        ended = datetime.now(UTC)
        self._writer.writerow([ended.isoformat(), self._session_id, self._session.device.value,
                               "SIMULATED", "", "", "", "", "", "", "", False, reason or "stopped", "STOPPED", ""])
        for stream in (self._csv, self._log_stream):
            if stream is not None:
                stream.close()
        if self._json is not None:
            self._session_data.update(ended_at=ended.isoformat(), stop_reason=reason or "stopped")
            self._json.seek(0)
            self._json.truncate()
            json.dump(self._session_data, self._json, indent=2)
            self._json.close()
        self._csv = self._json = self._log_stream = None
        self._record_dir = None

    # -- worker --------------------------------------------------------
    def _run(self):
        while not self._stop.is_set():
            try:
                command = self._commands.get(timeout=0.05)
            except queue.Empty:
                command = None
            self._handle(command)
            now = datetime.now(UTC)
            dt = max(0.0, time.monotonic() - self._last_tick)
            self._last_tick = time.monotonic()
            with self._lock:
                for kind, fan in self.fans.items():
                    fan.tick(min(dt, 0.2), now)
                    formula, rpm_range = self.airflow_provider(kind)
                    airflow = None
                    reason = ""
                    reading = fan.reading()
                    if reading.valid and formula is not None and reading.feedback_rpm is not None:
                        try:
                            airflow = airflow_value(formula, reading.feedback_rpm, rpm_range)
                        except (ValueError, ArithmeticError) as exc:
                            reason = str(exc) if str(exc).startswith("airflow_") else "airflow_invalid"
                    self._snapshots[kind] = DeviceSnapshot(
                        kind, reading.state, connected=fan.connected,
                        identified=fan.identified, response_ms=fan.response_ms,
                        timeouts=fan.timeouts, errors=fan.errors, last_error=fan.last_error,
                        last_communication=fan.last_update, fan=fan.reading(airflow, reason),
                        note="シミュレーター")
                self._snapshots[DeviceKind.PBOARD] = DeviceSnapshot(
                    DeviceKind.PBOARD, BenchState.IDENTIFIED if self.pboard_connected else BenchState.DISCONNECTED,
                    connected=self.pboard_connected, identified=self.pboard_connected,
                    note="実プロトコル未確認 · シミュレーターのみ")
            self._sample_record(now)

    def _sample_record(self, now):
        if self._csv is None or self._session is None:
            return
        kind = self._session.device
        reading = self._snapshots.get(kind)
        fan = reading.fan if reading else None
        self._writer.writerow([
            now.isoformat(), self._session_id, kind.value, "SIMULATED",
            fan.target_rpm if fan else "", fan.sent_rpm if fan else "",
            fan.acknowledged if fan else "", fan.feedback_rpm if fan else "",
            fan.airflow_m3h if fan else "", "rpm / m³/h", fan.response_ms if fan else "",
            fan.valid if fan else False, fan.reason if fan else "", reading.state.value if reading else "",
            "",
        ])
        self._csv.flush()

    def _log(self, kind, direction, text, detail="", error=False):
        entry = LogEntry(datetime.now(UTC), kind, direction, str(text), detail, error)
        with self._lock:
            self._logs.append(entry)
            if len(self._logs) > 500:
                del self._logs[:100]
        if self._log_stream is not None:
            self._log_stream.write(f"{entry.timestamp.isoformat()} {kind.value} {direction} {text} {detail}\n")
            self._log_stream.flush()
