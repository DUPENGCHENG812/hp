"""Load validated settings and replace the user file atomically."""

import json
import logging
import os
import tempfile
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from importlib.resources import files
from pathlib import Path
from typing import Self


class ConfigError(ValueError):
    """Settings could not be read or are unsupported."""


def write_json(path: Path, document: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary_path = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=path.parent, delete=False
        ) as temporary_file:
            temporary_path = Path(temporary_file.name)
            json.dump(document, temporary_file, indent=2, ensure_ascii=False)
            temporary_file.write("\n")
        os.replace(temporary_path, path)
    finally:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)


def backup_invalid_file(path: Path) -> Path | None:
    """Preserve an unreadable user file before replacing it with defaults."""
    if not path.exists():
        return None
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    candidate = path.with_name(f"{path.name}.invalid-{stamp}")
    suffix = 1
    while candidate.exists():
        candidate = path.with_name(f"{path.name}.invalid-{stamp}-{suffix}")
        suffix += 1
    try:
        path.replace(candidate)
    except OSError:
        return None
    return candidate


@dataclass(frozen=True, slots=True)
class LogSettings:
    directory: str
    level: str
    max_bytes: int
    backup_count: int

    def __post_init__(self) -> None:
        if not isinstance(self.directory, str) or not self.directory.strip():
            raise ConfigError("logging.directory must be a non-empty path")
        if self.level not in ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"):
            raise ConfigError("Unsupported logging level")
        if type(self.max_bytes) is not int or self.max_bytes < 1:
            raise ConfigError("logging.max_bytes must be a positive integer")
        if type(self.backup_count) is not int or self.backup_count < 1:
            raise ConfigError("logging.backup_count must be a positive integer")

    @property
    def level_number(self) -> int:
        return logging.getLevelNamesMapping()[self.level]


@dataclass(frozen=True, slots=True)
class Settings:
    schema_version: int
    mode: str
    language: str
    data_directory: str
    logging: LogSettings

    def __post_init__(self) -> None:
        if type(self.schema_version) is not int or self.schema_version != 2:
            raise ConfigError(f"Unsupported schema version {self.schema_version!r}")
        if self.mode != "SIMULATION":
            raise ConfigError("v0.1 requires SIMULATION mode")
        if self.language not in ("ja", "zh", "en"):
            raise ConfigError("Unsupported language")
        if not isinstance(self.data_directory, str) or not self.data_directory.strip():
            raise ConfigError("data_directory must be a non-empty path")

    @classmethod
    def from_json(cls, content: str) -> Self:
        try:
            raw = json.loads(content)
            if not isinstance(raw, dict) or not isinstance(raw.get("logging"), dict):
                raise ConfigError("Expected settings and logging objects")
            version = raw.get("schema_version")
            if version == 1:
                # v1 stored a theme that the interface never applied.
                raw = {**raw, "schema_version": 2}
            elif version != 2:
                raise ConfigError(f"Unsupported schema version {version!r}")
            raw.pop("theme", None)
            raw["logging"] = LogSettings(**raw["logging"])
            return cls(**raw)
        except (TypeError, json.JSONDecodeError) as exc:
            raise ConfigError(f"Invalid configuration: {exc}") from exc


class ConfigManager:
    def __init__(self, path: Path) -> None:
        self.path = path

    @staticmethod
    def defaults() -> Settings:
        resource = files("hp_atp").joinpath("defaults", "default.json")
        return Settings.from_json(resource.read_text(encoding="utf-8"))

    def load(self) -> Settings:
        try:
            return Settings.from_json(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return self.defaults()
        except (OSError, UnicodeError, ConfigError) as exc:
            raise ConfigError(f"{self.path}: {exc}") from exc

    def save(self, settings: Settings) -> None:
        write_json(self.path, asdict(settings))

    def restore_defaults(self) -> Settings:
        settings = self.defaults()
        self.save(settings)
        return settings
