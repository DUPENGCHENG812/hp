import json
from dataclasses import dataclass
from importlib.resources import files
from pathlib import Path
from math import isfinite


@dataclass(frozen=True)
class Channel:
    unit_si: str
    display_unit: str
    scale: float
    offset: float
    decimals: int

    def format(self, value_si: float) -> str:
        return f"{value_si * self.scale + self.offset:.{self.decimals}f}"


@dataclass(frozen=True)
class Actuator:
    min: float
    max: float
    initial: float
    step: float
    rate: float
    unit: str


@dataclass(frozen=True)
class SimulationConfig:
    seed: int
    sample_ms: int
    interval_s: float
    execution_delay_s: float
    timeout_s: float
    high_pressure_pa: float
    low_pressure_pa: float
    discharge_temperature_k: float
    actuators: dict[str, Actuator]
    stale_after_s: float = 3.0

    @classmethod
    def load(cls, override: Path | None = None) -> "SimulationConfig":
        resource = files("hp_atp").joinpath("defaults", "simulation.json")
        path = override if override is not None and override.exists() else resource
        raw = json.loads(path.read_text(encoding="utf-8"))
        raw = _migrate_actuators(raw)
        raw["actuators"] = {key: Actuator(**value) for key, value in raw["actuators"].items()}
        config = cls(**raw)
        config.validate()
        return config

    def validate(self) -> None:
        """Reject timing values that make the simulated loop unusable."""
        timing = (self.interval_s, self.execution_delay_s, self.timeout_s)
        limits = (self.low_pressure_pa, self.high_pressure_pa, self.discharge_temperature_k)
        if (type(self.sample_ms) is not int or not 50 <= self.sample_ms <= 600_000
                or not all(isfinite(value) and value >= 0 for value in timing)
                or self.timeout_s <= 0
                or not isfinite(self.stale_after_s) or self.stale_after_s <= 0
                or not all(isfinite(value) and value > 0 for value in limits)
                or self.low_pressure_pa >= self.high_pressure_pa):
            raise ValueError("Invalid simulation timing or alarm limits")
        if self.execution_delay_s >= self.timeout_s:
            raise ValueError("Simulation execution_delay_s must be shorter than timeout_s")
        if self.stale_after_s <= self.sample_ms / 1000:
            raise ValueError("Simulation stale_after_s must exceed the sample interval")
        if set(self.actuators) != {"compressor", "eev", "sa_fan", "ea_fan", "relay"}:
            raise ValueError("Invalid simulation actuator identifiers")
        for key, spec in self.actuators.items():
            values = (spec.min, spec.max, spec.initial, spec.step, spec.rate)
            if (not all(map(isfinite, values)) or not spec.min <= spec.initial <= spec.max
                    or spec.step <= 0 or spec.rate < 0 or spec.min < 0 or spec.min >= spec.max
                    or (key == "relay" and (spec.min, spec.max, spec.step, spec.rate) != (0, 1, 1, 0))):
                raise ValueError(f"Invalid simulation actuator range: {key}")


LEGACY_FAN = "fan"


def _migrate_actuators(raw):
    """Map the earlier single-fan/four-way-valve bench onto the SA/EA fan layout."""
    actuators = raw.get("actuators")
    if not isinstance(actuators, dict):
        return raw
    legacy = actuators.get(LEGACY_FAN)
    if isinstance(legacy, dict):
        if "sa_fan" not in actuators:
            actuators["sa_fan"] = dict(legacy)
        if "ea_fan" not in actuators:
            actuators["ea_fan"] = dict(legacy)
    actuators.pop(LEGACY_FAN, None)
    actuators.pop("valve", None)
    return raw


def load_channels() -> dict[str, Channel]:
    resource = files("hp_atp").joinpath("defaults", "channels.json")
    return {key: Channel(*values) for key, values in json.loads(resource.read_text(encoding="utf-8")).items()}
