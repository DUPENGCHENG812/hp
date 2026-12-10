"""Application log configuration with bounded disk usage."""

import logging
import time
from logging.handlers import RotatingFileHandler
from pathlib import Path

from hp_atp.core.config_manager import LogSettings


def create_log_handler(settings: LogSettings, base_directory: Path) -> RotatingFileHandler:
    directory = base_directory / settings.directory
    directory.mkdir(parents=True, exist_ok=True)
    handler = RotatingFileHandler(
        directory / "hp-atp.log",
        maxBytes=settings.max_bytes,
        backupCount=settings.backup_count,
        encoding="utf-8",
    )
    formatter = logging.Formatter(
        "%(asctime)sZ %(levelname)s %(name)s %(message)s",
        datefmt="%Y-%m-%dT%H:%M:%S",
    )
    formatter.converter = time.gmtime
    handler.setFormatter(formatter)
    handler.setLevel(settings.level_number)
    return handler
