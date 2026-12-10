"""Non-blocking startup diagnostics for the configured laboratory interfaces."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
import os

from PySide6.QtCore import QObject, QTimer, Signal

from hp_atp.communication.link_checks import InstrumentCheck, serial_ports
from hp_atp.core.config_manager import ConfigError


@dataclass(frozen=True, slots=True)
class CheckRow:
    device: str
    status: str
    tone: str
    detail: str = ""


class StartupChecks(QObject):
    changed = Signal()

    def __init__(self, profiles, parent=None, *, logger_busy=lambda: False) -> None:
        super().__init__(parent)
        self.profiles = profiles
        self.logger_busy = logger_busy
        self.worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="startup-com")
        self.future = None
        self.boards = ()
        self.poll = QTimer(self, interval=50)
        self.poll.timeout.connect(self.update_com)
        self.refprop = CheckRow("REFPROP", "device_checking", "pending")
        self.rows = {}
        self.runtime_rows = {}
        self.network = {key: InstrumentCheck(self) for key in ("device_logger", "device_meter")}
        for key, probe in self.network.items():
            probe.finished.connect(lambda status, detail, device=key: self.network_result(device, status, detail))

    def snapshot(self):
        combined = {**self.rows, **self.runtime_rows}
        return (self.refprop, *combined.values())

    def update_runtime(self, devices):
        tones = {"receiving": "success", "connected": "primary", "connecting": "pending",
                 "reconnecting": "warning", "timeout": "danger", "error": "danger"}
        rows = {}
        for key, display in (("logger", "device_logger"), ("meter", "device_meter"), ("simulation", "Simulation")):
            if key in devices and (devices[key].state not in ("disconnected", "unconfigured") or key == "simulation"):
                state = devices[key].state
                rows[display] = CheckRow(display, "link_" + state, tones.get(state, "neutral"))
        if rows != self.runtime_rows:
            self.runtime_rows = rows
            self.changed.emit()

    def device_snapshot(self) -> tuple[tuple[str, CheckRow], ...]:
        boards = tuple((
            "board",
            replace(self.rows[board.identifier], device=f"{board.name} ({board.port})" if board.port else board.name),
        ) for board in self.boards)
        if not boards:
            boards = (("board", CheckRow("device_boards", "home_device_unconfigured", "warning")),)
        instruments = tuple(
            (key, replace(self.runtime_rows.get(key) or self.rows.get(key) or
                          CheckRow(model, "device_check_failed", "warning"), device=model))
            for key, model in (("device_logger", "HIOKI LR8450"), ("device_meter", "YOKOGAWA WT1806R"))
        )
        return boards + instruments

    def start(self) -> None:
        for probe in self.network.values():
            probe.cancel()
        self.rows.clear()
        try:
            profiles = self.profiles.load()
        except ConfigError as exc:
            self.boards = ()
            self.rows["config"] = CheckRow("device_settings", "device_check_failed", "warning", str(exc))
            self.changed.emit()
            return
        self.boards = profiles.boards
        self.rows["serial_ports"] = CheckRow("startup_serial_ports", "device_checking", "pending")
        if not self.boards:
            self.rows["board"] = CheckRow("device_boards", "startup_no_boards", "warning")
        for board in profiles.boards:
            self.rows[board.identifier] = CheckRow(
                board.name, "device_checking" if board.port else "startup_com_unset",
                "pending" if board.port else "warning", board.port,
            )
        if self.future is None:
            self.future = self.worker.submit(serial_ports)
            self.poll.start()
        for key, profile in (("device_logger", profiles.logger), ("device_meter", profiles.meter)):
            if key == "device_logger" and self.logger_busy():
                self.rows[key] = CheckRow(key, "logger_acquisition_busy", "primary")
            elif profile.transport == "tcp" and profile.host and profile.port:
                self.rows[key] = CheckRow(key, "device_checking", "pending", f"{profile.host}:{profile.port}")
                self.network[key].start(replace(profile, timeout_ms=min(profile.timeout_ms, 3000)))
            elif profile.transport == "tcp":
                self.rows[key] = CheckRow(key, "startup_endpoint_unset", "warning")
            else:
                self.rows[key] = CheckRow(key, "startup_resource_manual", "warning", profile.resource)
        self.changed.emit()

    def update_com(self) -> None:
        if self.future is None or not self.future.done():
            return
        self.poll.stop()
        future, self.future = self.future, None
        detail = ""
        try:
            ports = {port.device.casefold() if os.name == "nt" else port.device for port in future.result()}
        except (ImportError, OSError) as exc:
            ports, detail = set(), str(exc)
        if "serial_ports" not in self.rows:
            return
        self.rows["serial_ports"] = CheckRow(
            "startup_serial_ports", "device_check_failed" if detail else "device_ports_found",
            "warning" if detail else "success", detail or str(len(ports)),
        )
        for board in self.boards:
            if not board.port:
                continue
            key = board.port.casefold() if os.name == "nt" else board.port
            present = key in ports
            status = "device_check_failed" if detail else ("device_com_seen" if present else "startup_com_missing")
            self.rows[board.identifier] = CheckRow(board.name, status, "success" if present else "warning",
                                                   f"{board.port} · {detail}" if detail else board.port)
        self.changed.emit()

    def network_result(self, device, status, detail) -> None:
        previous = self.rows[device].detail
        self.rows[device] = CheckRow(device, status, "success" if status == "device_tcp_ok" else "warning",
                                     f"{previous} · {detail}" if detail else previous)
        self.changed.emit()

    def update_refprop(self, service) -> None:
        status = ("device_checking" if service.settings_pending and service.version is None
                  else ("startup_refprop_ready" if service.version else "startup_refprop_missing"))
        tone = {"device_checking": "pending", "startup_refprop_ready": "success", "startup_refprop_missing": "warning"}[status]
        row = CheckRow("REFPROP", status, tone, service.status)
        if row != self.refprop:
            self.refprop = row
            self.changed.emit()

    def close(self) -> None:
        for probe in self.network.values():
            probe.cancel()
        self.poll.stop()
        self.worker.shutdown(wait=False, cancel_futures=True)
