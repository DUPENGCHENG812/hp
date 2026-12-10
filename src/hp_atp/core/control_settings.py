"""Validate explicit SI/actuator-unit settings without supplying commissioning defaults."""
from dataclasses import dataclass

from hp_atp.core.automatic_control import LoopConfig, Startup
from hp_atp.core.protection import HARD_CEILINGS


@dataclass(frozen=True)
class ControlSettings:
    startup: Startup
    loops: dict
    warning: dict
    limit: dict

    @classmethod
    def from_document(cls, document, actuators):
        startup = Startup(**document["startup"])
        loops = {key: LoopConfig(**document["loops"][key]) for key in ("compressor", "eev")}
        warning, limit = document["warning"], document["limit"]
        if warning.keys() != HARD_CEILINGS.keys() or limit.keys() != HARD_CEILINGS.keys():
            raise ValueError("Warning and limit values are required for high and discharge")
        for key, ceiling in HARD_CEILINGS.items():
            if not 0 < warning[key] < limit[key] < ceiling:
                raise ValueError(f"Invalid protection ordering for {key}")
        for key, loop in loops.items():
            actuator = actuators[key]
            if not actuator.min <= loop.lower <= getattr(startup, key) <= loop.upper <= actuator.max:
                raise ValueError(f"Invalid output bounds for {key}")
        return cls(startup, loops, warning, limit)
