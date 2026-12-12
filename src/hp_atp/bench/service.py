"""Background device bench session: simulation-first, no real control writes."""

import csv
import json
import logging
import queue
import threading
import time
from math import isfinite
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
    """Target setting, run request, send, ACK and feedback are independent states."""

    def __init__(self, kind: DeviceKind):
        self.kind = kind
        self.connected = False
        self.identified = False
        self.run_requested = False
        self.target = 0.0
        self.sent = None
        self.acknowledged = False
        self.generation = 0
        self.applied_generation = 0
        self.feedback = None
        self.fault = SimFault.NONE
        self.delay_s = 0.8
        self.tau_s = 2.0
        self.pending_since = 0.0
        self.refreshed_at = None
        self.last_success = None
        self.response_ms = None
        self.timeouts = 0
        self.errors = 0
        self.last_error = ""

    def connect(self):
        if self.fault != SimFault.NONE:
            raise OSError("bench_fault_latched")
        self.connected = True
        self.identified = True
        self.run_requested = False
        self.sent = None
        self.acknowledged = False
        self.feedback = None
        self.last_success = datetime.now(UTC)
        self.refreshed_at = self.last_success

    def disconnect(self):
        self.connected = False
        self.identified = False
        self.run_requested = False
        self.sent = None
        self.acknowledged = False
        self.feedback = None
        self.generation += 1

    def set_target(self, rpm):
        if not FAN_MIN <= rpm <= FAN_MAX:
            raise ValueError("bench_target_range")
        self.target = float(rpm)
        self.acknowledged = False
        if self.run_requested:
            self.generation += 1
            self.pending_since = time.monotonic() + self.delay_s
            if self.fault == SimFault.DELAY:
                self.pending_since += 1.5

    def start(self):
        if not self.connected:
            raise OSError("bench_not_connected")
        if self.fault != SimFault.NONE:
            raise OSError("bench_fault_latched")
        if self.run_requested:
            raise ValueError("bench_already_running")
        self.run_requested = True
        self.acknowledged = False
        self.sent = None
        self.generation += 1
        self.pending_since = time.monotonic() + self.delay_s
        self.last_success = datetime.now(UTC)
        return True

    def stop(self):
        self.run_requested = False
        self.sent = None
        self.acknowledged = False
        self.generation += 1
        self.last_success = datetime.now(UTC)

    def inject(self, fault: SimFault):
        if fault == SimFault.NONE:
            self.fault = SimFault.NONE
            self.run_requested = False
            self.sent = None
            self.acknowledged = False
            self.feedback = None
            self.generation += 1
            self.last_error = ""
            if not self.connected:
                self.connect()
            return
        self.fault = fault
        if fault in (SimFault.DISCONNECT, SimFault.TIMEOUT, SimFault.FAULT):
            self.run_requested = False
            self.sent = None
            self.acknowledged = False
            self.feedback = None
            self.connected = False
            self.identified = False
            self.generation += 1
        elif fault == SimFault.FREEZE:
            self.run_requested = False
            self.sent = None
            self.acknowledged = False
            self.generation += 1
        if fault == SimFault.TIMEOUT:
            self.timeouts += 1
            self.last_error = "bench_timeout"
        elif fault == SimFault.FAULT:
            self.errors += 1
            self.last_error = "bench_fan_fault"
        elif fault == SimFault.DISCONNECT:
            self.errors += 1
            self.last_error = "bench_disconnected"
        elif fault == SimFault.FREEZE:
            self.last_error = "bench_feedback_frozen"
        elif fault == SimFault.DEVIATION:
            self.last_error = "bench_deviation"
        elif fault == SimFault.DELAY:
            self.last_error = "bench_response_delay"

    def tick(self, dt, now):
        self.refreshed_at = now
        if self.fault in (SimFault.TIMEOUT, SimFault.FAULT, SimFault.DISCONNECT) or not self.connected:
            self.feedback = None
            return
        if self.fault == SimFault.FREEZE and self.feedback is not None:
            return
        if self.run_requested:
            if time.monotonic() >= self.pending_since and self.applied_generation != self.generation:
                self.sent = self.target
                self.acknowledged = True
                self.applied_generation = self.generation
                self.response_ms = 800.0 + (150.0 if self.fault == SimFault.DELAY else 0.0)
                self.last_success = now
            desired = self.sent if self.sent is not None else 0.0
        else:
            desired = 0.0
        if self.feedback is None and not self.run_requested:
            return
        if self.fault == SimFault.DEVIATION:
            desired *= 1.08
        current = 0.0 if self.feedback is None else self.feedback
        alpha = min(1.0, dt / max(0.1, self.tau_s))
        self.feedback = current + (desired - current) * alpha
        if abs(self.feedback - desired) < 0.5:
            self.feedback = desired

    def reading(self, airflow_m3h=None, reason=""):
        state = BenchState.CONNECTED if self.connected else BenchState.DISCONNECTED
        valid = False
        if self.fault == SimFault.TIMEOUT:
            state, reason = BenchState.COMMUNICATION_ERROR, "bench_timeout"
        elif self.fault == SimFault.FAULT:
            state, reason = BenchState.FAULT, "bench_fan_fault"
        elif self.fault == SimFault.DISCONNECT or not self.connected:
            state, reason = BenchState.DISCONNECTED, "bench_disconnected"
        elif self.fault == SimFault.FREEZE:
            state, reason = BenchState.INVALID, "bench_feedback_frozen"
        elif self.feedback is not None:
            state = BenchState.RUNNING if self.run_requested else BenchState.CONNECTED
            valid = True
        return FanReading(
            target_rpm=self.target if self.connected else None,
            sent_rpm=self.sent if self.connected else None,
            acknowledged=bool(self.acknowledged and self.connected),
            feedback_rpm=self.feedback if self.connected else None,
            airflow_m3h=airflow_m3h if valid else None,
            response_ms=self.response_ms if self.connected else None,
            updated_at=self.refreshed_at,
            refreshed_at=self.refreshed_at,
            last_success_at=self.last_success,
            valid=valid, reason=reason, state=state,
            source="SIMULATED", fault=self.fault,
            run_requested=self.run_requested,
        )


class BenchService:
    """Owns simulation state and records in a worker thread; GUI only reads snapshots."""

    def __init__(self, root: Path, *, airflow_provider=None, profiles=None, logger_status=None):
        self.root = Path(root)
        self.airflow_provider = airflow_provider or (lambda kind: (None, None))
        self.profiles = profiles
        self.logger_status = logger_status or (lambda: {})
        self.fans = {kind: FanSimulator(kind) for kind in FAN_SPECS}
        self.pboard = SimulatedPBoard()
        self.pboard_connected = False
        self.devices = ALL_DEVICES
        self._lock = threading.RLock()
        self._commands = queue.Queue(maxsize=2048)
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
        self._block_epoch = 0
        self._device_epoch = {kind: 0 for kind in ALL_DEVICES}
        self._targets = {}
        self._target_queued = set()
        self._dropped_requests = 0
        self._record_events = []
        self._record_context = {}
        self._record_state = "idle"
        self._record_error = ""
        self._failed_dir = None
        self._last_finished_session = None
        self._closed = False
        self._reads = {kind: {"continuous": False, "period_s": 1.0, "last": 0.0,
                              "interval_s": None, "count": 0, "last_valid_at": None}
                       for kind in FAN_SPECS}
        self._last_sample = 0.0
        self._flow = {"voltage": None, "value": None, "updated": None, "valid": False}
        self._flow_manual_voltage = None
        self._worker_error = ""
        self._meter = {"voltage": None, "current": None, "power": None, "updated": None, "valid": False}

    # -- lifecycle -----------------------------------------------------
    def start(self):
        if self._thread is None:
            self._thread = threading.Thread(target=self._run, name="device-bench", daemon=True)
            self._thread.start()

    def close(self):
        if self._closed:
            return
        self._closed = True
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=2)
            self._thread = None
        self._cmd_record_stop("closed")
        self.pboard.connected = False
        self.pboard_connected = False

    def set_blocked_reason(self, reason):
        reason = str(reason or "")
        if reason != self._blocked_reason:
            self._block_epoch += 1
        self._blocked_reason = reason
        if reason:
            self._targets.clear()
            self._target_queued.clear()
            for state in self._reads.values():
                state["continuous"] = False

    def _submit(self, action, *args, safety=False):
        device = args[0] if args and isinstance(args[0], DeviceKind) else None
        command = (action, args, self._device_epoch.get(device, 0), self._block_epoch)
        try:
            if safety:
                self._commands.put(command, timeout=0.2)
            else:
                self._commands.put_nowait(command)
        except queue.Full:
            self._dropped_requests += 1
            return False
        return True

    # -- commands ------------------------------------------------------
    def connect(self, kind: DeviceKind):
        return self._submit("connect", kind)

    def disconnect(self, kind: DeviceKind):
        return self._submit("disconnect", kind, safety=True)

    def fan_target(self, kind: DeviceKind, rpm: float):
        self._targets[kind] = float(rpm)
        if kind in self._target_queued:
            return True
        self._target_queued.add(kind)
        submitted = self._submit("target", kind)
        if not submitted:
            self._target_queued.discard(kind)
        return submitted

    def fan_start(self, kind: DeviceKind):
        return self._submit("start", kind)

    def fan_stop(self, kind: DeviceKind):
        return self._submit("stop", kind, safety=True)

    def inject(self, kind: DeviceKind, fault: SimFault):
        return self._submit("inject", kind, fault, safety=fault == SimFault.NONE)

    def read_once(self, kind: DeviceKind):
        return self._submit("read_once", kind)

    def pboard_request(self, command: str):
        return self._submit("pboard", command)

    def start_record(self, kind: DeviceKind, note="", parameters=None):
        return self._submit("record_start", kind, note, parameters or {})

    def stop_record(self, reason=""):
        return self._submit("record_stop", reason, safety=True)

    def start_continuous(self, kind: DeviceKind, period_s=1.0):
        return self._submit("continuous_start", kind, float(period_s))

    def stop_continuous(self, kind: DeviceKind):
        return self._submit("continuous_stop", kind)

    # -- snapshots -----------------------------------------------------
    def snapshot(self):
        with self._lock:
            return {kind: value for kind, value in self._snapshots.items()}, tuple(self._logs)

    def session(self):
        return self._session

    def record_directory(self):
        return self._record_dir

    def record_status(self):
        return {"state": self._record_state, "session_id": self._session_id,
                "device": self._session.device.value if self._session else "",
                "error": self._record_error, "directory": str(self._record_dir or self._failed_dir or ""),
                "last_session": self._last_finished_session,
                "events": len(self._record_events), "dropped": self._dropped_requests}

    def _close_record_streams(self):
        for stream in (self._csv, self._json, self._log_stream):
            if stream is not None:
                try:
                    stream.close()
                except OSError:
                    pass
        self._csv = self._json = self._log_stream = None

    def _fail_record(self, exc):
        self._record_state = "failed"
        self._record_error = f"{type(exc).__name__}: {exc}"
        self._failed_dir = self._record_dir
        self._close_record_streams()
        self._record_dir = None
        try:
            self._append_log(LogEntry(datetime.now(UTC), DeviceKind.LOGGER, "ERROR",
                                      "record failed: " + self._record_error, error=True))
        except Exception:
            pass

    def _handle(self, command):
        if not command:
            return
        action, args, device_epoch, block_epoch = command
        safety = action in ("stop", "disconnect", "record_stop") or (
            action == "inject" and len(args) > 1 and args[1] == SimFault.NONE)
        device = args[0] if args and isinstance(args[0], DeviceKind) else None
        if action == "target":
            self._target_queued.discard(device)
        if self._blocked_reason and not safety:
            target = device or DeviceKind.LOGGER
            self._log(target, "ERROR", "blocked: " + self._blocked_reason, error=True)
            return
        if block_epoch != self._block_epoch and not safety:
            self._log(device or DeviceKind.LOGGER, "ERROR", "stale request dropped (block epoch)", error=True)
            return
        if device is not None and not safety and device_epoch != self._device_epoch[device]:
            self._log(device, "ERROR", "stale request dropped (device epoch)", error=True)
            return
        try:
            getattr(self, f"_cmd_{action}")(*args)
        except (OSError, ValueError, TimeoutError) as exc:
            self._log(device or DeviceKind.LOGGER, "ERROR", str(exc), error=True)

    def _process_batch(self, batch):
        stopped = {args[0] for action, args, device_epoch, block_epoch in batch
                   if action in ("stop", "disconnect") and args and isinstance(args[0], DeviceKind)}
        safety, normal = [], []
        for command in batch:
            action, args, device_epoch, block_epoch = command
            is_safety = action in ("stop", "disconnect", "record_stop") or (
                action == "inject" and len(args) > 1 and args[1] == SimFault.NONE)
            if is_safety:
                safety.append(command)
            elif args and isinstance(args[0], DeviceKind) and args[0] in stopped:
                if action == "target":
                    self._target_queued.discard(args[0])
                    self._targets.pop(args[0], None)
                self._log(args[0], "ERROR", "superseded by stop", error=True)
            else:
                normal.append(command)
        for command in safety + normal:
            self._handle(command)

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
        self._device_epoch[kind] += 1
        self._targets.pop(kind, None)
        self._target_queued.discard(kind)
        if kind in self.fans:
            self._fan(kind).disconnect()
            self._log(kind, "INFO", "disconnected")
        elif kind == DeviceKind.PBOARD:
            self.pboard.connected = False
            self.pboard_connected = False
            self._log(kind, "INFO", "disconnected")

    def _cmd_target(self, kind):
        rpm = self._targets.pop(kind, None)
        if rpm is None:
            return
        self._fan(kind).set_target(rpm)
        self._log(kind, "TX", f"target {rpm:g} rpm (simulated)")

    def _cmd_start(self, kind):
        self._fan(kind).start()
        self._log(kind, "INFO", "start (simulated)")

    def _cmd_stop(self, kind):
        self._device_epoch[kind] += 1
        self._targets.pop(kind, None)
        self._target_queued.discard(kind)
        self._fan(kind).stop()
        self._log(kind, "INFO", "stop (simulated)")

    def _cmd_inject(self, kind, fault: SimFault):
        self._device_epoch[kind] += 1
        self._targets.pop(kind, None)
        self._target_queued.discard(kind)
        self._fan(kind).inject(fault)
        self._log(kind, "ERROR" if fault != SimFault.NONE else "INFO", f"fault {fault}", error=fault != SimFault.NONE)

    def _cmd_read_once(self, kind):
        if kind in self.fans:
            fan = self._fan(kind)
            reading = fan.reading()
            self._log(kind, "RX", f"feedback {reading.feedback_rpm if reading.feedback_rpm is not None else '—'} rpm",
                      detail="single read")
            self._record_read(kind, reading)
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

    def _cmd_continuous_start(self, kind, period_s):
        state = self._reads[kind]
        if not 0.1 <= period_s <= 60:
            raise ValueError("bench_read_period_range")
        state.update(continuous=True, period_s=float(period_s), last=time.monotonic(), interval_s=None)
        self._log(kind, "INFO", f"continuous read start ({period_s:g}s)")

    def _cmd_continuous_stop(self, kind):
        self._reads[kind]["continuous"] = False
        self._log(kind, "INFO", "continuous read stop")

    def _record_read(self, kind, reading):
        state = self._reads[kind]
        now = time.monotonic()
        if state["last"]:
            state["interval_s"] = now - state["last"]
        state["last"] = now
        state["count"] += 1
        if reading.valid:
            state["last_valid_at"] = datetime.now(UTC)

    def _cmd_record_start(self, kind, note, parameters=None):
        if self._record_dir is not None:
            self._record_error = "bench_record_active"
            return
        self._record_state = "starting"
        self._record_error = ""
        timestamp = datetime.now(UTC)
        stem = timestamp.strftime("%Y%m%dT%H%M%S%fZ") + "-" + kind.value
        directory = self.root / "bench" / stem
        sequence = 1
        try:
            while directory.exists():
                directory = self.root / "bench" / f"{stem}-{sequence}"
                sequence += 1
            directory.mkdir(parents=True, exist_ok=False)
            self._session_id = directory.name
            self._record_dir = directory
            self._session = SessionInfo(self._session_id, timestamp, kind, note=note)
            self._record_events = []
            self._record_context = dict(parameters or {})
            self._session_data = {"session_id": self._session_id, "device": kind.value,
                                  "device_name": ALL_DEVICES[kind].name, "model": ALL_DEVICES[kind].model,
                                  "mode": "SIMULATION", "config_version": "phase3j-bench-1",
                                  "started_at": timestamp.isoformat(), "note": note,
                                  "parameters": self._record_context, "events": self._record_events}
            self._csv = (directory / "samples.csv").open("w", encoding="utf-8", newline="")
            self._writer = csv.writer(self._csv)
            self._writer.writerow(["timestamp", "session_id", "device", "source", "target", "sent", "ack",
                                   "feedback", "airflow_m3h", "unit", "response_ms", "valid", "reason",
                                   "state", "note"])
            self._json = (directory / "session.json").open("w", encoding="utf-8")
            json.dump(self._session_data, self._json, indent=2)
            self._json.flush()
            self._log_stream = (directory / "comm.log").open("w", encoding="utf-8")
            self._record_state = "recording"
            self._log(kind, "INFO", "record started")
        except Exception as exc:  # record failures are isolated from the device service
            self._fail_record(exc)

    def _cmd_record_stop(self, reason):
        if self._record_dir is None and self._record_state != "failed":
            return
        if self._record_dir is None:
            self._record_state = "idle"
            self._record_error = ""
            return
        self._record_state = "stopping"
        ended = datetime.now(UTC)
        try:
            self._log(self._session.device, "INFO", f"record stopped: {reason or 'stopped'}")
            self._writer.writerow([ended.isoformat(), self._session_id, self._session.device.value,
                                   "SIMULATED", "", "", "", "", "", "", "", False, reason or "stopped",
                                   "STOPPED", ""])
            self._csv.flush()
        except Exception as exc:
            self._record_error = f"{type(exc).__name__}: {exc}"
        try:
            if self._json is not None:
                self._session_data.update(ended_at=ended.isoformat(), stop_reason=reason or "stopped",
                                          events=self._record_events)
                self._json.seek(0)
                self._json.truncate()
                json.dump(self._session_data, self._json, indent=2)
        except Exception as exc:
            self._record_error = f"{type(exc).__name__}: {exc}"
        self._last_finished_session = self._session_id
        self._close_record_streams()
        self._record_dir = None
        self._record_state = "failed" if self._record_error else "stopped"

    # -- worker --------------------------------------------------------
    def _run(self):
        while not self._stop.is_set():
            try:
                self._run_once()
            except Exception as exc:  # keep the device service alive after any single failure
                self._worker_error = f"{type(exc).__name__}: {exc}"
                try:
                    self._append_log(LogEntry(datetime.now(UTC), DeviceKind.LOGGER, "ERROR",
                                              "worker error: " + self._worker_error, error=True))
                except Exception:
                    pass
                time.sleep(0.05)

    def _run_once(self):
        batch = []
        while len(batch) < 128:
            try:
                batch.append(self._commands.get_nowait())
            except queue.Empty:
                break
        if not batch:
            try:
                batch.append(self._commands.get(timeout=0.05))
            except queue.Empty:
                pass
        if batch:
            self._process_batch(batch)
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
                reading = fan.reading(airflow, reason)
                read_state = self._reads[kind]
                if read_state["continuous"] and time.monotonic() - read_state["last"] >= read_state["period_s"]:
                    self._record_read(kind, reading)
                    self._log(kind, "RX",
                              f"continuous read {reading.feedback_rpm if reading.feedback_rpm is not None else '—'} rpm",
                              detail=f"{read_state['period_s']:g}s")
                self._snapshots[kind] = DeviceSnapshot(
                    kind, reading.state, connected=fan.connected,
                    identified=fan.identified, response_ms=fan.response_ms,
                    timeouts=fan.timeouts, errors=fan.errors, last_error=fan.last_error,
                    last_communication=fan.last_success, fan=reading,
                    reads=read_state["count"], last_valid_at=read_state["last_valid_at"],
                    read_period_s=read_state["period_s"], read_interval_s=read_state["interval_s"],
                    continuous=read_state["continuous"], note="シミュレーター")
            self._snapshots[DeviceKind.PBOARD] = DeviceSnapshot(
                DeviceKind.PBOARD, BenchState.IDENTIFIED if self.pboard_connected else BenchState.DISCONNECTED,
                connected=self.pboard_connected, identified=self.pboard_connected,
                note="実プロトコル未確認 · シミュレーターのみ")
            self._update_analog(now)
            self._snapshots[DeviceKind.FLOW] = DeviceSnapshot(
                DeviceKind.FLOW, BenchState.SIMULATION_ONLY if self._flow["valid"] else BenchState.UNCONFIGURED,
                connected=bool(self._flow["valid"]), identified=bool(self._flow["valid"]),
                last_communication=self._flow["updated"], serial=dict(self._flow),
                note="Logger 経由 · シミュレーション値")
            self._snapshots[DeviceKind.METER] = DeviceSnapshot(
                DeviceKind.METER, BenchState.SIMULATION_ONLY,
                serial=dict(self._meter), note="既存 FC04 診断 · 模擬測定値")
            status = dict(self.logger_status() or {})
            self._snapshots[DeviceKind.LOGGER] = DeviceSnapshot(
                DeviceKind.LOGGER, BenchState.CONNECTED if status.get("connected") else BenchState.DISCONNECTED,
                connected=bool(status.get("connected")), identified=bool(status.get("connected")),
                serial=status, note="既存 Logger デバッグ/取得を再利用")
        if time.monotonic() - self._last_sample >= 0.2:
            self._last_sample = time.monotonic()
            self._sample_record(now)

    def _update_analog(self, now):
        flow = getattr(self.profiles, "flow", None) if self.profiles is not None else None
        if flow is not None and flow.channel and flow.low_flow is not None and flow.high_flow is not None:
            voltage = self._flow_manual_voltage
            if voltage is None:
                voltage = flow.low_v + (flow.high_v - flow.low_v) * 0.5
            in_range = flow.low_v <= voltage <= flow.high_v
            ratio = (voltage - flow.low_v) / (flow.high_v - flow.low_v) if flow.high_v != flow.low_v else 0.0
            value = flow.low_flow + (flow.high_flow - flow.low_flow) * ratio if in_range else None
            self._flow.update(voltage=voltage, value=value, updated=now, valid=in_range, unit=flow.unit,
                              low_v=flow.low_v, high_v=flow.high_v, low_flow=flow.low_flow,
                              high_flow=flow.high_flow, channel=flow.channel, source="SIMULATED",
                              calibration_version="phase3j-analog-1",
                              reason="" if in_range else "flow_out_of_range")
        else:
            self._flow.update(voltage=None, value=None, updated=None, valid=False,
                              channel=flow.channel if flow else "", source="SIMULATED",
                              reason="analog_unconfigured")
        if self._meter["updated"] is None:
            self._meter.update(voltage=400.0, current=2.5, power=1000.0, updated=now, valid=True,
                               source="SIMULATED", note="GUI 検証用。正式な連続電力取得は未接続")

    def set_flow_voltage(self, voltage):
        if voltage is None:
            self._flow_manual_voltage = None
            return None
        try:
            value = float(voltage)
        except (TypeError, ValueError) as exc:
            raise ValueError("bench_voltage_invalid") from exc
        if not isfinite(value) or value < 0 or value > 100:
            raise ValueError("bench_voltage_range")
        self._flow_manual_voltage = value
        return value

    def _sample_record(self, now):
        if self._record_state != "recording" or self._csv is None or self._session is None:
            return
        kind = self._session.device
        reading = self._snapshots.get(kind)
        fan = reading.fan if reading else None
        try:
            self._writer.writerow([
                now.isoformat(), self._session_id, kind.value, "SIMULATED",
                fan.target_rpm if fan else "", fan.sent_rpm if fan else "",
                fan.acknowledged if fan else "", fan.feedback_rpm if fan else "",
                fan.airflow_m3h if fan else "", "rpm / m³/h", fan.response_ms if fan else "",
                fan.valid if fan else False, fan.reason if fan else "",
                reading.state.value if reading else "", "",
            ])
            self._csv.flush()
        except Exception as exc:
            self._fail_record(exc)

    def _append_log(self, entry):
        with self._lock:
            self._logs.append(entry)
            if len(self._logs) > 500:
                del self._logs[:100]

    def _log(self, kind, direction, text, detail="", error=False):
        entry = LogEntry(datetime.now(UTC), kind, direction, str(text), detail, error)
        if self._record_dir is not None and self._session is not None and kind == self._session.device:
            if len(self._record_events) < 5000:
                self._record_events.append({"timestamp": entry.timestamp.isoformat(), "device": kind.value,
                                            "scope": "device", "direction": direction, "text": entry.text,
                                            "detail": detail, "error": error})
        elif self._record_dir is not None and kind == DeviceKind.LOGGER:
            if len(self._record_events) < 5000:
                self._record_events.append({"timestamp": entry.timestamp.isoformat(), "device": kind.value,
                                            "scope": "global", "direction": direction, "text": entry.text,
                                            "detail": detail, "error": error})
        self._append_log(entry)
        if self._log_stream is not None and self._session is not None and kind == self._session.device:
            try:
                self._log_stream.write(f"{entry.timestamp.isoformat()} {kind.value} {direction} {text} {detail}\n")
                self._log_stream.flush()
            except Exception as exc:
                self._fail_record(exc)
