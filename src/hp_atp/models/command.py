"""Request, dispatch and feedback can be tracked independently."""

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from uuid import UUID


class CommandStatus(StrEnum):
    QUEUED = "QUEUED"
    SENT = "SENT"
    ACKNOWLEDGED = "ACKNOWLEDGED"
    REJECTED = "REJECTED"
    TIMED_OUT = "TIMED_OUT"
    CANCELLED = "CANCELLED"


@dataclass(frozen=True, slots=True)
class CommandRequest:
    request_id: UUID
    actuator_id: str
    setpoint: float | bool
    submitted_at: datetime


@dataclass(frozen=True, slots=True)
class CommandUpdate:
    request_id: UUID
    status: CommandStatus
    timestamp: datetime
    command: float | bool | None = None
    feedback: float | bool | None = None
    reason: str | None = None
