"""Explicit locations for the runtime configuration documents."""

from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True, slots=True)
class RuntimePaths:
    settings: Path
    simulation: Path
    refprop: Path
    connections: Path
    circuits: Path
    plans: Path
    dashboard: Path

    @classmethod
    def from_config(cls, config_path: Path) -> "RuntimePaths":
        """Derive every config document from the folder holding the REFPROP file."""
        base = config_path.parent
        return cls(
            settings=base / "settings.json",
            simulation=base / "simulation.json",
            refprop=config_path,
            connections=base / "connections.json",
            circuits=base / "circuits.json",
            plans=base / "experiment-plans.sqlite3",
            dashboard=base / "dashboard.ini",
        )


def installed_user_root() -> Path:
    """Keep the installed location used by earlier ThermLab releases."""
    import os

    return Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "ThermLab"


def runtime_location(directory: str, base: Path = Path(".")) -> Path:
    """Resolve relative settings under the session root and keep absolute settings."""
    return base / Path(directory)


def lifecycle_log(directory: str, base: Path = Path(".")) -> Path:
    return runtime_location(directory, base) / "hp-atp.log"
