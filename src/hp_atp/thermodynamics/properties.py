"""Mass-based SI interface for pure-fluid property backends."""

from dataclasses import dataclass
from typing import Literal, Protocol

from hp_atp.models.measurement import DataSource

Pair = Literal["PT", "PH", "PS", "PQ", "TQ", "TD"]


class PropertyError(ValueError):
    """The backend is unavailable or the state has no valid solution."""


@dataclass(frozen=True, slots=True)
class Critical:
    temperature_k: float
    pressure_pa: float
    density_kg_m3: float
    triple_k: float


@dataclass(frozen=True, slots=True)
class Properties:
    temperature_k: float
    pressure_pa: float
    enthalpy_j_kg: float
    entropy_j_kg_k: float
    density_kg_m3: float
    quality: float | None
    phase: str
    cp_j_kg_k: float | None = None
    cv_j_kg_k: float | None = None
    viscosity_pa_s: float | None = None
    conductivity_w_m_k: float | None = None


class PropertyBackend(Protocol):
    source: DataSource
    critical: Critical
    version: str

    def flash(self, pair: Pair, first: float, second: float) -> Properties: ...
