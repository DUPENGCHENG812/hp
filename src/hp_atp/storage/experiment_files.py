"""Append-only CSV streams scoped to a single experiment."""

import csv
import json
import logging
import shutil
from collections import deque
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import contextmanager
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

    def __init__(self, root: Path, metadata: dict[str, object], *, origin="SIMULATION", monitor=False, diagnostics=None, write_csv=True) -> None:
        self.directory = root / f"{origin}_Experiment_{datetime.now(UTC):%Y%m%d_%H%M%S}_{uuid4().hex[:8]}"
        self.directory.mkdir(parents=True, exist_ok=False)
        document = {**metadata, "origin": origin, "created_at": datetime.now(UTC).isoformat(),
                    "schema_version": 2}
        (self.directory / "metadata.json").write_text(
            json.dumps(document, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        self.fields = {**FIELDS, "control_data": CONTROL_FIELDS} if write_csv else {}
        if monitor and write_csv:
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
        self._completion = None
        self._streams = {}
        self.diagnostics = diagnostics
        self._batch = None
        self.queue_peak = 0

    def path(self, name: str) -> Path:
        return self.directory / f"{name}.csv"

    @property
    def queue_length(self) -> int:
        return sum(not future.done() for future in self._pending)

    @contextmanager
    def batch(self):
        self.check_writes()
        self._batch = {}
        try:
            yield
        finally:
            batch, self._batch = self._batch, None
            self._submit(batch)

    def append(self, name: str, rows: list[dict]) -> None:
        if not rows or not self.fields:
            return
        if self._batch is not None:
            self._batch.setdefault(name, []).extend(rows)
        else:
            self._submit({name: rows})

    def _submit(self, batch):
        if batch:
            self.check_writes()
            if len(self._pending) >= self._MAX_PENDING_WRITES:
                raise OSError("Experiment CSV writer queue is full")
            if self.diagnostics is not None and self.diagnostics.enabled:
                future = self._writer.submit(self.diagnostics.measure, "csv", self._write_batch, batch)
            else:
                future = self._writer.submit(self._write_batch, batch)
            self._pending.append(future)
            self.queue_peak = max(self.queue_peak, len(self._pending))

    def _write_batch(self, batch):
        for name, rows in batch.items():
            self._write(name, rows)

    def _write(self, name: str, rows: list[dict]) -> None:
        if self._failure:
            raise self._failure
        try:
            if name not in self._streams:
                stream = self.path(name).open("a", encoding="utf-8", newline="")
                self._streams[name] = stream, csv.DictWriter(stream, fieldnames=self.fields[name])
            stream, writer = self._streams[name]
            writer.writerows(rows)
            stream.flush()
        except (OSError, ValueError, csv.Error) as exc:
            self._failure = OSError(f"Unable to append {name}.csv: {exc}")
            raise self._failure from exc

    def check_writes(self) -> None:
        while self._pending and self._pending[0].done():
            self._pending.popleft().result()

    def finish(self):
        """Queue a close barrier after every accepted batch and return immediately."""
        if self._completion is None:
            self._completion = self._writer.submit(self._close_outputs)
            self._writer.shutdown(wait=False)
        return self._completion

    def close(self) -> None:
        self.finish().result()

    def _close_outputs(self):
        try:
            self.check_writes()
        finally:
            try:
                for stream, _ in self._streams.values():
                    stream.close()
            finally:
                self._streams.clear()
                self.logger.removeHandler(self.handler)
                self.handler.close()
