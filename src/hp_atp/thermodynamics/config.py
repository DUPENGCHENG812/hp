import json
import os
from collections.abc import Collection
from dataclasses import asdict, dataclass
from math import isfinite
from pathlib import Path
from tempfile import NamedTemporaryFile

from hp_atp.thermodynamics.properties import PropertyError

FLUID_FILES = {"R744": "CO2", "R134a": "R134A", "R290": "PROPANE", "R32": "R32"}


@dataclass(frozen=True, slots=True)
class PropertyConfig:
    directory: str = ""
    library: str = ""
    fluid: str = "R744"
    period_s: float = 2.0
    approach: tuple[str, str] | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.directory, str) or not isinstance(self.library, str):
            raise PropertyError("REFPROP paths must be strings")
        if not isinstance(self.fluid, str) or self.fluid not in FLUID_FILES:
            raise PropertyError("Unsupported pure refrigerant")
        if (type(self.period_s) not in (int, float) or not isfinite(self.period_s)
                or not 0.1 <= self.period_s <= 3600):
            raise PropertyError("Invalid property calculation interval")
        if self.approach is not None and (
            not isinstance(self.approach, tuple) or len(self.approach) != 2
            or not all(isinstance(key, str) and key.strip() for key in self.approach)
            or self.approach[0] == self.approach[1]
        ):
            raise PropertyError("Approach requires two distinct temperature channel IDs")

    def validate_approach(self, temperature_channels: Collection[str]) -> None:
        if self.approach is not None and not all(key in temperature_channels for key in self.approach):
            raise PropertyError("Approach requires two temperature channels with SI unit K")

    @property
    def prefix(self) -> str:
        return self.directory.strip() or os.environ.get("RPPREFIX", "")

    @classmethod
    def load(cls, path: Path, temperature_channels: Collection[str] | None = None) -> "PropertyConfig":
        if not path.exists():
            return cls()
        try:
            document = json.loads(path.read_text(encoding="utf-8"))
            if document.get("approach") is not None:
                if not isinstance(document["approach"], list):
                    raise PropertyError("Approach requires an array of temperature channel IDs")
                document["approach"] = tuple(document["approach"])
            config = cls(**document)
            if temperature_channels is not None:
                config.validate_approach(temperature_channels)
            return config
        except (TypeError, ValueError, AttributeError) as exc:
            raise PropertyError(f"{path}: {exc}") from exc

    def save(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary_path = None
        try:
            with NamedTemporaryFile(dir=path.parent, encoding="utf-8", mode="w", delete=False) as stream:
                temporary_path = Path(stream.name)
                json.dump(asdict(self), stream, indent=2, ensure_ascii=False)
            os.replace(temporary_path, path)
        finally:
            if temporary_path is not None:
                temporary_path.unlink(missing_ok=True)
