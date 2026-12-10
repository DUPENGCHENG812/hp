"""Non-blocking endpoint checks independent of live acquisition and control."""

from dataclasses import dataclass
from struct import pack, unpack

from PySide6.QtCore import QObject, QTimer, Signal
from PySide6.QtNetwork import QTcpSocket

from hp_atp.communication.profiles import InstrumentProfile


@dataclass(frozen=True, slots=True)
class SerialPort:
    device: str
    description: str


def serial_ports() -> list[SerialPort]:
    from serial.tools.list_ports import comports

    return [SerialPort(item.device, item.description or "") for item in sorted(comports())]


def wt_update_counter_request(unit_id: int) -> bytes:
    # IM WT1801R-17EN §7.2–7.3. Function 04, input register H No. 0000.
    return pack(">HHHBBHH", 1, 0, 6, unit_id, 4, 0, 1)


def wt_update_counter_response(frame: bytes, unit_id: int) -> int:
    if len(frame) < 9:
        raise ValueError("device_modbus_invalid")
    transaction, protocol, length, unit = unpack(">HHHB", frame[:7])
    if (transaction, protocol, unit) != (1, 0, unit_id) or length + 6 != len(frame):
        raise ValueError("device_modbus_invalid")
    if frame[7] == 0x84 and length == 3:
        raise ValueError(f"Modbus exception 0x{frame[8]:02X}")
    if length != 5 or frame[7:9] != b"\x04\x02":
        raise ValueError("device_modbus_invalid")
    return int.from_bytes(frame[9:], "big")


class InstrumentCheck(QObject):
    finished = Signal(str, str)

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.socket = QTcpSocket(self)
        self.socket.setReadBufferSize(32)
        self.socket.connected.connect(self._on_connected)
        self.socket.readyRead.connect(self._on_data)
        self.socket.errorOccurred.connect(self._on_error)
        self.deadline = QTimer(self, singleShot=True)
        self.deadline.timeout.connect(lambda: self._finish("device_timeout"))
        self.profile: InstrumentProfile | None = None
        self.read_wt = False
        self.reply = bytearray()

    def start(self, profile: InstrumentProfile, *, read_wt: bool = False) -> None:
        profile.require_tcp_endpoint()
        if read_wt and profile.protocol != "modbus_tcp":
            raise ValueError("device_invalid_profile")
        self.cancel()
        self.profile = profile
        self.read_wt = read_wt
        self.deadline.start(profile.timeout_ms)
        self.socket.connectToHost(profile.host, profile.port)

    def cancel(self) -> None:
        self.profile = None
        self.deadline.stop()
        self.socket.abort()
        self.reply.clear()

    def _finish(self, key: str, detail: str = "") -> None:
        if self.profile is None:
            return
        self.cancel()
        self.finished.emit(key, detail)

    def _on_connected(self) -> None:
        if self.profile is None:
            return
        if not self.read_wt:
            self._finish("device_tcp_ok")
        else:
            self.socket.write(wt_update_counter_request(self.profile.unit_id))

    def _on_data(self) -> None:
        if self.profile is None or not self.read_wt:
            return
        self.reply.extend(bytes(self.socket.readAll()))
        if len(self.reply) < 6:
            return
        length = int.from_bytes(self.reply[4:6], "big")
        if length not in (3, 5) or len(self.reply) > 6 + length:
            self._finish("device_modbus_invalid")
        elif len(self.reply) == 6 + length:
            try:
                count = wt_update_counter_response(bytes(self.reply), self.profile.unit_id)
            except ValueError as exc:
                self._finish("device_check_failed", str(exc))
            else:
                self._finish("device_read_ok", str(count))

    def _on_error(self, _error) -> None:
        self._finish("device_check_failed", self.socket.errorString())
