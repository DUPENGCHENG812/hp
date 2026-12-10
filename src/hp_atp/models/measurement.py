"""Measurement provenance is independent of the origin of the run."""

from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from math import isfinite


class RunOrigin(StrEnum):
    SIMULATION = "SIMULATION"
    HARDWARE = "HARDWARE"


class DataSource(StrEnum):
    MEASURED = "MEASURED"
    SIMULATED = "SIMULATED"
    REFPROP = "REFPROP"
    MOCK_PROPERTY = "MOCK_PROPERTY"
    DERIVED = "DERIVED"
    TEST_INPUT = "TEST_INPUT"


@dataclass(frozen=True, slots=True)
class Measurement:
    channel_id: str
    timestamp: datetime
    value_si: float | None
    unit_si: str
    origin: RunOrigin
    source: DataSource
    invalid_reason: str | None = None

    def __post_init__(self) -> None:
        if self.timestamp.utcoffset() != timedelta(0):
            raise ValueError("Measurements require a UTC timestamp")
        if self.value_si is not None and not isfinite(self.value_si):
            raise ValueError("Measurement values must be finite")
        if self.value_si is None and not self.invalid_reason:
            raise ValueError("Missing measurements require a reason")
        if self.origin == RunOrigin.SIMULATION and self.source == DataSource.MEASURED:
            raise ValueError("Simulation data cannot have measured provenance")

    @property
    def valid(self) -> bool:
        return self.invalid_reason is None
