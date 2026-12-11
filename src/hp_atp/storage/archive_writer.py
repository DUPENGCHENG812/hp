"""Off-thread ingestion and conversion of immutable experiment snapshots."""

import logging
import os
import shutil
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import ExitStack
from dataclasses import dataclass
from datetime import datetime, timedelta
from queue import Empty, Full, Queue
from threading import Event, Thread
from time import monotonic
from uuid import uuid4

from hp_atp.storage.archive import (
    Archive,
    analytics,
    csv_writer,
    sync_directory,
    utc,
    write_row,
    writer_lock,
)

log = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class Rotation:
    seconds: int = 3600
    bytes: int = 128 * 1024 * 1024
    reserve: int = 256 * 1024 * 1024

    def __post_init__(self):
        if self.seconds < 1 or self.bytes < 1024 or self.reserve < 0:
            raise ValueError("Invalid archive rotation or free-space reserve")


class Segment:
    def __init__(self, archive, run, kind, stamp):
        self.archive = archive
        self.meta = archive.register(run, str(uuid4()), kind, stamp)
        path = archive.path(self.meta["csv"])
        path.parent.mkdir(parents=True, exist_ok=True)
        self.stream = path.open("x", newline="", encoding="utf-8")
        self.writer = csv_writer(self.stream)
        self.writer.writeheader()
        self.checkpoint()
        sync_directory(path.parent)
        self.rows = 0

    def checkpoint(self):
        self.stream.flush()
        os.fsync(self.stream.fileno())

    def append(self, content):
        write_row(self.writer, {**content, "segment_id": self.meta["id"]})
        self.rows += 1

    def rotated(self, stamp, limits):
        opened = self.meta["opened_at"]
        return (opened[:10] != stamp[:10] or self.stream.tell() >= limits.bytes
                or (datetime.fromisoformat(stamp) - datetime.fromisoformat(opened)).total_seconds() >= limits.seconds)

    def pending(self):
        self.checkpoint()
        self.stream.close()
        return self.archive.save("segments", {**self.meta, "rows": self.rows, "status": "pending"})


class ArchiveWriter:
    """A bounded queue for snapshots and commands. Durable completion is reported via a future."""

    def __init__(self, root, project_id, metadata, mode, start, *, rotation=Rotation(), capacity=128):
        self.root, self.setting = root, rotation
        self.project_id = project_id
        self.start_at, self.mode, self.metadata = utc(start), mode, metadata
        self.queue = Queue(maxsize=capacity)
        self.stop_signal = Event()
        self.done = Future()
        self.stopped_at = None
        self.run_id = str(uuid4())
        self.peak = 0
        self.failure = None
        self.thread = Thread(target=self._work, name="experiment-archive", daemon=True)
        self.thread.start()

    def submit(self, action, when, data):
        self.check()
        if self.stop_signal.is_set():
            raise OSError("The experiment archive is closed")
        try:
            self.queue.put_nowait((action, utc(when), data))
            self.peak = max(self.peak, self.queue.qsize())
        except Full as exc:
            self.failure = OSError("Experiment archive queue is full. Recording has stopped.")
            raise self.failure from exc

    def check(self):
        if self.failure is not None:
            raise self.failure
        if self.done.done():
            self.done.result()

    def finish(self, when=None):
        self.stopped_at = utc(when)
        self.stop_signal.set()
        return self.done

    def _work(self):
        try:
            with writer_lock(self.root, wait=4):
                self._write()
        except Exception as exc:
            log.exception("Experiment archive error")
            self.done.set_exception(OSError(f"Experiment archive: {exc}"))
        else:
            if self.failure:
                self.done.set_exception(self.failure)
            else:
                self.done.set_result(self.run_id)

    def _write(self):
        archive = Archive(self.root)
        if shutil.disk_usage(archive.root).free < self.setting.reserve:
            raise OSError("Insufficient free space for experimental data")
        archive.recover()
        try:
            project = archive.get("projects", self.project_id)
        except KeyError:
            if self.project_id != DEFAULT_PROJECT:
                raise
            project = archive.project("標準プロジェクト", identifier=DEFAULT_PROJECT)
        run = archive.start_run(project["id"], self.metadata["name"], self.mode, self.start_at,
                                metadata=self.metadata, identifier=self.run_id)
        condition = archive.condition(run, self.start_at, self.metadata.get("condition", {"name": "初期条件"}))
        config = archive.config(run, self.start_at, self.metadata.get("configuration", {}))
        active = {}
        sequence = 0
        last_sync = last_arrival = monotonic()
        last_stamp = self.start_at
        conversion = None

        def drain_sealed():
            pending = archive.list("segments", run_id=run["id"], status="pending")
            if not pending:
                return
            with analytics() as connection:
                for segment in pending:
                    try:
                        archive.seal(segment, connection=connection)
                    except Exception as exc:
                        archive.save("segments", {**segment, "status": "failed", "error": str(exc)})
                        raise

        def write(rows, stamp):
            nonlocal sequence
            checked = set()
            for row in rows:
                kind = row["kind"]
                if row.get("mode", self.mode) != self.mode or row.get("source") == "TEST_INPUT":
                    continue
                segment = active.get(kind)
                if segment is None or kind not in checked and segment.rotated(stamp, self.setting):
                    if segment:
                        segment.pending()
                    segment = active[kind] = Segment(archive, run, kind, stamp)
                checked.add(kind)
                sequence += 1
                segment.append({
                    "project_id": project["id"], "run_id": run["id"], "condition_id": condition["id"],
                    "config_id": config["id"], "mode": self.mode, "sequence": sequence,
                    "sample_id": str(uuid4()), "observed_at": stamp, **row,
                })

        with ExitStack() as stack:
            executor = stack.enter_context(ThreadPoolExecutor(max_workers=1, thread_name_prefix="parquet-seal"))
            stack.callback(lambda: [segment.stream.close() for segment in active.values() if not segment.stream.closed])
            while not self.stop_signal.is_set() or not self.queue.empty():
                if conversion and conversion.done():
                    conversion.result()
                    conversion = None
                try:
                    action, stamp, data = self.queue.get(timeout=0.2)
                except Empty:
                    action = None
                if action:
                    last_arrival = monotonic()
                    last_stamp = max(stamp, last_stamp)
                    if action == "condition":
                        condition = archive.condition(run, stamp, data, previous=condition)
                        write([event("condition_change", condition["id"])], stamp)
                    elif action == "config":
                        config = archive.config(run, stamp, data, previous=config)
                        write([event("configuration_change", config["id"])], stamp)
                    elif action == "interval":
                        start, end, parameters = data
                        archive.interval(run, max(start, run["start"]), end, "automatic", parameters)
                    elif action == "rows":
                        write(data, stamp)
                    else:
                        raise ValueError(action)
                if monotonic() - last_sync >= 1:
                    now = utc(datetime.fromisoformat(last_stamp) + timedelta(seconds=monotonic() - last_arrival))
                    for kind, segment in tuple(active.items()):
                        if segment.rotated(now, self.setting):
                            segment.pending()
                            del active[kind]
                        else:
                            segment.checkpoint()
                    if shutil.disk_usage(archive.root).free < self.setting.reserve:
                        raise OSError("Experimental data disk is below the free-space reserve")
                    if conversion is None:
                        conversion = executor.submit(drain_sealed)
                    last_sync = monotonic()
            end = max(last_stamp, self.stopped_at or utc())
            write([event("stop")], end)
            for segment in active.values():
                segment.pending()
            if conversion:
                conversion.result()
            executor.submit(drain_sealed).result()
            archive.save("conditions", {**condition, "end": end})
            archive.finish_run(run, end, status="incomplete" if self.failure else "closed")


DEFAULT_PROJECT = "70799d83-21dc-47dd-acf4-e1b6c3846b97"


def event(name, details=None):
    return {"kind": "events", "measurement_id": name, "payload": details,
            "source": "RUNTIME", "valid": True, "time_basis": "runtime"}
