"""Back up runtime configuration and import a stopped legacy runtime once."""

import json
import shutil
import sqlite3
from contextlib import closing
from pathlib import Path
from tempfile import mkdtemp
from uuid import uuid4

from hp_atp.core.config_manager import ConfigManager


def backup_configuration(runtime, backup_root):
    backup_root.mkdir(parents=True, exist_ok=True)
    destination = Path(mkdtemp(prefix="configuration-", dir=backup_root))
    try:
        for source in runtime.iterdir():
            if source.is_file() and source.suffix.lower() in (".ini", ".json"):
                shutil.copy2(source, destination / source.name)
        plans = runtime / "experiment-plans.sqlite3"
        if plans.is_file():
            with closing(sqlite3.connect(plans.as_uri() + "?mode=ro", uri=True)) as source:
                with closing(sqlite3.connect(destination / plans.name)) as copy:
                    source.backup(copy)
        return destination
    except BaseException:
        shutil.rmtree(destination)
        raise


def import_runtime(source, destination):
    """Publish a complete copy only when the installed runtime does not exist."""
    source = source.resolve(strict=True)
    if destination.exists():
        raise ValueError("Installed runtime already exists. Import requires an unused installation.")
    if not (source / "settings.json").is_file():
        raise ValueError("Select the legacy runtime directory containing settings.json")
    original = source / "settings.json"
    settings = ConfigManager(original).load()
    source_schema = json.loads(original.read_text(encoding="utf-8"))["schema_version"]
    if any(item.is_symlink() or item.is_junction() for item in source.rglob("*")):
        raise ValueError("Legacy runtime contains a symbolic link or junction")
    destination.parent.mkdir(parents=True, exist_ok=True)
    staging = destination.with_name(f".runtime-import-{uuid4().hex}")
    try:
        shutil.copytree(source, staging)
        if source_schema != settings.schema_version:
            backup_configuration(staging, destination.parent / "backups")
            ConfigManager(staging / "settings.json").save(settings)
        staging.rename(destination)
    finally:
        if staging.exists():
            shutil.rmtree(staging)
