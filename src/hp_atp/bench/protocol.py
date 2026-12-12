"""Extensible P-board protocol interfaces with an isolated simulated implementation.

The real board protocol is not confirmed.  Nothing in this module opens a real
serial port or sends guessed commands; the simulator is a separate namespace.
"""

from dataclasses import dataclass
from typing import Protocol


class Checksum(Protocol):
    def compute(self, body: bytes) -> int: ...


class FrameCodec(Protocol):
    def encode(self, command: str) -> bytes: ...

    def decode(self, frame: bytes) -> tuple[str, dict]: ...


class FeedbackParser(Protocol):
    def parse(self, payload: str) -> dict: ...


class XorChecksum:
    def compute(self, body: bytes) -> int:
        value = 0
        for byte in body:
            value ^= byte
        return value


class SimulatedCodec:
    """STX + ASCII + XOR checksum + ETX; deliberately not a real board protocol."""

    STX, ETX = b"\x02", b"\x03"

    def __init__(self, checksum=None):
        self.checksum = checksum or XorChecksum()

    def encode(self, command: str) -> bytes:
        body = command.encode("ascii")
        return self.STX + body + bytes((self.checksum.compute(body),)) + self.ETX

    def decode(self, frame: bytes) -> tuple[str, dict]:
        if len(frame) < 4 or frame[:1] != self.STX or frame[-1:] != self.ETX:
            raise ValueError("bench_pboard_frame_invalid")
        body, checksum = frame[1:-2], frame[-2]
        if self.checksum.compute(body) != checksum:
            raise ValueError("bench_pboard_checksum_mismatch")
        command = body.decode("ascii")
        return command, {"checksum": checksum}


class SimulatedParser:
    def parse(self, payload: str) -> dict:
        if payload.startswith("ERR"):
            raise ValueError("bench_pboard_error_reply")
        if "=" in payload:
            key, value = payload.split("=", 1)
            return {key.strip(): value.strip()}
        return {"value": payload.strip()}


@dataclass(frozen=True, slots=True)
class PBoardReply:
    command: str
    frame: bytes
    payload: str
    response_ms: float
    checksum_ok: bool = True


class SimulatedPBoard:
    """Deterministic virtual board. Real serial I/O is intentionally absent."""

    def __init__(self, codec=None, parser=None):
        self.codec = codec or SimulatedCodec()
        self.parser = parser or SimulatedParser()
        self.connected = False
        self.identified = False
        self.timeout_ms = 2000
        self.delay_ms = 80
        self.fault = "none"
        self.sequence = 0

    def connect(self):
        if self.fault == "disconnect":
            raise OSError("bench_pboard_disconnected")
        self.connected = True
        return True

    def identify(self):
        if not self.connected:
            raise OSError("bench_pboard_not_connected")
        self.identified = True
        return "SIM-PBOARD/0.1"

    def request(self, command: str):
        if not self.connected:
            raise OSError("bench_pboard_not_connected")
        if self.fault == "timeout":
            raise TimeoutError("bench_pboard_timeout")
        self.sequence += 1
        reply = f"ACK={command};SEQ={self.sequence}"
        if self.fault == "invalid":
            frame = self.codec.encode(reply)
            frame = frame[:2] + bytes((frame[2] ^ 0xFF,)) + frame[3:]
            try:
                self.codec.decode(frame)
            except ValueError as exc:
                raise ValueError(str(exc)) from exc
        frame = self.codec.encode(reply)
        payload = self.codec.decode(frame)
        _, details = payload
        return PBoardReply(command, frame, reply, self.delay_ms, details["checksum"] is not None)
