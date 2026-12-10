"""Bounded, event-driven line transport for the LR8450 command LAN interface."""

import csv
import json
from math import isfinite
import re
from time import monotonic

from PySide6.QtCore import QObject, QTimer, Signal
from PySide6.QtNetwork import QTcpSocket

from hp_atp.core.config_manager import ConfigError

MAX_RESPONSE = 65536
CHANNEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,39}\Z")
HIOKI_ID_QUERY = "*IDN?"
HIOKI_CHANNEL_QUERY = ":MEMORY:TARCH? UNIT1"
HIOKI_READ_QUERY = ":MEMORY:VREAL? {channel}"


def response_payload(response: str, header: str) -> str:
    response = response.strip()
    fields = response.split(maxsplit=1)
    if fields and fields[0].upper() == header:
        return fields[1] if len(fields) == 2 else ""
    return response


def parse_identity(response: str) -> str:
    fields = [field.strip() for field in response_payload(response, "*IDN").split(",")]
    if (len(fields) != 4 or not all(fields) or fields[0].upper() != "HIOKI"
            or fields[1].upper() not in {"LR8450", "LR8450-01"}):
        raise ValueError("logger_identity_invalid")
    return " · ".join(fields)


def parse_channels(response: str, *, hioki: bool = False) -> list[str]:
    value = response_payload(response, ":MEMORY:TARCH") if hioki else response.strip()
    if hioki and not value:
        return []
    if value.startswith(("[", "{")):
        raw = json.loads(value)
        channels = raw.get("channels") if isinstance(raw, dict) else raw
        if not isinstance(channels, list):
            raise ValueError("logger_channel_format")
    else:
        channels = [field.strip() for row in csv.reader(value.replace(";", "\n").splitlines()) for field in row]
    if not channels or any(not isinstance(item, str) or not CHANNEL.fullmatch(item) for item in channels):
        raise ValueError("logger_channel_format")
    return list(dict.fromkeys(channels))


def read_command(template: str, channel: str) -> str:
    if not CHANNEL.fullmatch(channel) or "{channel}" not in template:
        raise ValueError("logger_read_template")
    return template.replace("{channel}", channel)


def parse_value(response: str, configured_unit: str, *, hioki: bool = False) -> tuple[float, str]:
    raw = response_payload(response, ":MEMORY:VREAL") if hioki else response.strip()
    if hioki:
        try:
            value = float(raw)
        except ValueError as exc:
            raise ValueError("logger_value_format") from exc
        if value == 9.99999e99:
            raise ValueError("logger_no_sample")
        if not isfinite(value):
            raise ValueError("logger_value_format")
        return value, configured_unit
    if raw.startswith("{"):
        document = json.loads(raw)
        value, unit = document["value"], document.get("unit", "")
    else:
        fields = next(csv.reader([raw]))
        if len(fields) not in (1, 2):
            raise ValueError("logger_value_format")
        value, unit = fields[0], fields[1].strip() if len(fields) == 2 else ""
    value = float(value)
    unit = unit or configured_unit
    if not isfinite(value) or not isinstance(unit, str):
        raise ValueError("logger_value_format")
    return value, unit


class LoggerTransport(QObject):
    completed = Signal(str, str, float)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.socket = QTcpSocket(self)
        self.socket.setReadBufferSize(MAX_RESPONSE + 1)
        self.socket.connected.connect(self._connected)
        self.socket.readyRead.connect(self._receive)
        self.socket.bytesWritten.connect(self._sent)
        self.socket.errorOccurred.connect(self._error)
        self.timer = QTimer(self, singleShot=True)
        self.timer.timeout.connect(lambda: self._finish("device_timeout"))
        self.active = False
        self.buffer = bytearray()

    def submit(self, profile, command=None, expect_reply=True):
        profile.require_tcp_endpoint()
        if profile.protocol != "hioki":
            raise ConfigError("logger_tcp_required")
        if self.active:
            raise ConfigError("busy")
        self.delimiter = b"\r\n" if profile.delimiter == "crlf" else b"\n"
        if command is not None:
            if not command.strip() or len(command) > 1024 or any(ord(char) < 32 or ord(char) > 126 for char in command):
                raise ValueError("logger_invalid_command")
            command = command.encode("ascii")
        self.command = command
        self.expect_reply = expect_reply
        self.active = True
        self.started = monotonic()
        self.timer.start(profile.timeout_ms)
        self.socket.connectToHost(profile.host, profile.port)

    def cancel(self):
        self.active = False
        self.timer.stop()
        self.socket.abort()
        self.buffer.clear()

    def _finish(self, status, data=""):
        if self.active:
            elapsed = (monotonic() - self.started) * 1000
            self.cancel()
            self.completed.emit(status, data, elapsed)

    def _connected(self):
        if not self.active:
            return
        if self.command is None:
            self._finish("device_tcp_ok")
        else:
            request = self.command + self.delimiter
            if self.socket.write(request) != len(request):
                self._finish("device_check_failed", self.socket.errorString())

    def _sent(self, _count):
        if self.active and not self.expect_reply and self.socket.bytesToWrite() == 0:
            self._finish("logger_sent")

    def _receive(self):
        if not self.active:
            return
        self.buffer.extend(bytes(self.socket.readAll()))
        boundary = self.buffer.find(self.delimiter)
        if boundary >= 0:
            end = boundary + len(self.delimiter)
            if end <= MAX_RESPONSE:
                self._finish("logger_received", self.buffer[:end].decode("ascii", errors="backslashreplace"))
                return
        if len(self.buffer) > MAX_RESPONSE:
            self._finish("logger_response_too_long")

    def _error(self, _error):
        if self.active:
            self._finish("device_check_failed", self.socket.errorString())
