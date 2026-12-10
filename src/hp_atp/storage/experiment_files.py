"""Append-only CSV streams scoped to a single experiment."""

import csv
import json
import logging
import shutil
from collections import deque
from concurrent.futures import Future, ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

FIELDS = {
    "measurements": ("timestamp", "elapsed_s", "channel", "value_si", "unit_si", "origin",
                     "source", "valid", "reason", "state", "alarm"),
    "calculated_data": ("timestamp", "elapsed_s", "metric", "value_si", "unit_si", "origin",
                        "source", "valid", "reason"),
    "commands": ("timestamp", "elapsed_s", "request_id", "actuator", "setpoint", "command",
                 "feedback", "status", "origin", "reason"),
    "alarms": ("timestamp", "elapsed_s", "alarm", "state", "origin"),
}

CONTROL_FIELDS = ("timestamp", "elapsed_s", "signal", "value")

MONITOR_FIELDS = ("timestamp", "elapsed_s", "key", "name", "value", "unit", "sample_time", "source", "valid")


def export_experiment(source: Path, destination: Path) -> Path:
    """Publish a completed export with its calculation provenance."""
    target = destination / source.name
    if target.exists():
        raise FileExistsError(target)
    with TemporaryDirectory(dir=destination) as staging:
        package = Path(staging) / source.name
        package.mkdir()
        for filename in ("metadata.json", *(f"{name}.csv" for name in FIELDS)):
            shutil.copyfile(source / filename, package / filename)
        for name in ("monitor_data.csv", "control_data.csv"):
            if (source / name).is_file():
                shutil.copyfile(source / name, package / name)
        package.rename(target)
    return target


class ExperimentFiles:
    _MAX_PENDING_WRITES = 128

    def __init__(self, root: Path, metadata: dict[str, object], *, origin="SIMULATION", monitor=False) -> None:
        self.directory = root / f"{origin}_Experiment_{datetime.now(UTC):%Y%m%d_%H%M%S}_{uuid4().hex[:8]}"
        self.directory.mkdir(parents=True, exist_ok=False)
        document = {**metadata, "origin": origin, "created_at": datetime.now(UTC).isoformat(),
                    "schema_version": 2}
        (self.directory / "metadata.json").write_text(
            json.dumps(document, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        self.fields = {**FIELDS, "control_data": CONTROL_FIELDS}
        if monitor:
            self.fields["monitor_data"] = MONITOR_FIELDS
        for name, fields in self.fields.items():
            with self.path(name).open("x", encoding="utf-8", newline="") as stream:
                csv.writer(stream).writerow(fields)
        self.logger = logging.getLogger("hp_atp")
        self.handler = logging.FileHandler(self.directory / "experiment.log", encoding="utf-8")
        self.handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
        self.logger.addHandler(self.handler)
        self._writer = ThreadPoolExecutor(max_workers=1, thread_name_prefix="experiment-csv")
        self._pending: deque[Future[None]] = deque()
        self._failure: OSError | None = None

    def path(self, name: str) -> Path:
        return self.directory / f"{name}.csv"

    def append(self, name: str, rows: list[dict]) -> None:
        if rows:
            self.check_writes()
            if len(self._pending) >= self._MAX_PENDING_WRITES:
                raise OSError("Experiment CSV writer queue is full")
            self._pending.append(self._writer.submit(self._write, name, rows))

    def _write(self, name: str, rows: list[dict]) -> None:
        if self._failure:
            raise self._failure
        try:
            with self.path(name).open("a", encoding="utf-8", newline="") as stream:
                csv.DictWriter(stream, fieldnames=self.fields[name]).writerows(rows)
        except (OSError, ValueError, csv.Error) as exc:
            self._failure = OSError(f"Unable to append {name}.csv: {exc}")
            raise self._failure from exc

    def check_writes(self) -> None:
        while self._pending and self._pending[0].done():
            self._pending.popleft().result()

    def close(self) -> None:
        try:
            self._writer.shutdown(wait=True)
            self.check_writes()
        finally:
            self.logger.removeHandler(self.handler)
            self.handler.close()
