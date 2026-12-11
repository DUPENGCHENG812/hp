"""Portable experiment catalog and verified CSV-to-Parquet storage."""

import csv
import hashlib
import json
import math
import os
import shutil
import sqlite3
from contextlib import contextmanager, nullcontext
from datetime import UTC, datetime
from pathlib import Path
from tempfile import gettempdir
from time import monotonic, sleep
from uuid import UUID, uuid4

import duckdb

COLUMNS = {
    "project_id": "VARCHAR", "run_id": "VARCHAR", "condition_id": "VARCHAR", "segment_id": "VARCHAR",
    "config_id": "VARCHAR", "kind": "VARCHAR", "measurement_id": "VARCHAR", "sample_id": "VARCHAR",
    "sequence": "BIGINT", "observed_at": "TIMESTAMP", "device_at": "TIMESTAMP",
    "received_at": "TIMESTAMP", "device_id": "VARCHAR", "channel": "VARCHAR", "raw_value": "DOUBLE",
    "raw_unit": "VARCHAR", "value_si": "DOUBLE", "unit_si": "VARCHAR", "mode": "VARCHAR",
    "source": "VARCHAR", "valid": "BOOLEAN", "reason": "VARCHAR", "time_basis": "VARCHAR",
    "payload": "VARCHAR",
}
KINDS = {"raw", "status", "calculated", "control", "events"}
MODES = {"SIMULATION", "HARDWARE", "LEGACY_UNKNOWN"}
TABLES = ("projects", "runs", "conditions", "configs", "intervals", "results", "segments")
SCHEMA = """
CREATE TABLE IF NOT EXISTS projects (id TEXT PRIMARY KEY, body TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS runs (
    id TEXT PRIMARY KEY, project_id TEXT NOT NULL REFERENCES projects(id), body TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS runs_project ON runs(project_id);
CREATE TABLE IF NOT EXISTS conditions (id TEXT PRIMARY KEY, run_id TEXT NOT NULL REFERENCES runs(id), body TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS configs (id TEXT PRIMARY KEY, run_id TEXT NOT NULL REFERENCES runs(id), body TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS intervals (id TEXT PRIMARY KEY, run_id TEXT NOT NULL REFERENCES runs(id), body TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS results (id TEXT PRIMARY KEY, run_id TEXT NOT NULL REFERENCES runs(id), body TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS segments (
    id TEXT PRIMARY KEY, run_id TEXT NOT NULL REFERENCES runs(id), body TEXT NOT NULL,
    kind TEXT NOT NULL, first_at TEXT, last_at TEXT, status TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS segment_range ON segments(run_id, kind, first_at, last_at);
CREATE INDEX IF NOT EXISTS segment_status ON segments(status, run_id);
PRAGMA user_version = 1;
"""


# Keep the legacy export knob independent from the archival and retention rules.
RETENTION_MODES = {"full", "parquet", "parquet_csv"}


def archive_summary(db, relation, path):
    fingerprint = f"bit_xor(hash({', '.join(COLUMNS)}))"
    return db.execute("SELECT count(*), min(observed_at), max(observed_at), count(DISTINCT sample_id), "
                      + fingerprint + " FROM " + relation, [str(path)]).fetchone()


def csv_relation():
    types = "{" + ", ".join(f"'{col}': '{typ}'" for col, typ in COLUMNS.items()) + "}"
    return f"read_csv(?, columns={types}, header=true, nullstr='')"


def utc(value=None):
    if value is None:
        value = datetime.now(UTC)
    if isinstance(value, str):
        value = datetime.fromisoformat(value)
    if value.utcoffset() is None:
        raise ValueError("A timezone is required")
    return value.astimezone(UTC).isoformat(timespec="microseconds")


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def sync_directory(path):
    if os.name != "nt":
        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def publish(temporary, destination):
    os.replace(temporary, destination)
    sync_directory(destination.parent)


def atomic_json(path, data):
    path.parent.mkdir(exist_ok=True, parents=True)
    tmp = path.with_name(f".{path.name}.{uuid4().hex}.tmp")
    try:
        with tmp.open("w", encoding="utf-8") as stream:
            json.dump(data, stream, ensure_ascii=False, allow_nan=False, default=str)
            stream.flush()
            os.fsync(stream.fileno())
        publish(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def analytics():
    connection = duckdb.connect(config={
        "threads": 1, "memory_limit": "256MB",
        "temp_directory": str(Path(gettempdir()) / f"thermolab-duckdb-{uuid4().hex}"),
        "max_temp_directory_size": "2GB",
    })
    connection.execute("SET TimeZone = 'UTC'")
    return connection


@contextmanager
def writer_lock(root, *, wait=0):
    """OS releases this lease when its owning process exits, including after a crash."""
    root.mkdir(parents=True, exist_ok=True)
    with (root / ".writer.lock").open("a+b") as stream:
        if stream.tell() == 0:
            stream.write(b"0")
            stream.flush()
        deadline = monotonic() + wait
        while True:
            stream.seek(0)
            try:
                if os.name == "nt":
                    import msvcrt
                    msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except (BlockingIOError, PermissionError):
                if monotonic() >= deadline:
                    raise
                sleep(.05)
        yield


class Archive:
    def __init__(self, root, *, database=None, read_only=False):
        self.root = Path(root).resolve()
        self.read_only = read_only
        if not read_only:
            self.root.mkdir(parents=True, exist_ok=True)
        self.database = self.root / "catalog.sqlite" if database is None else database
        with self.connect() as db:
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if version > 1:
                raise ValueError(f"Unsupported catalog version {version}")
            if not read_only:
                db.execute("PRAGMA journal_mode = WAL")
                db.executescript(SCHEMA)

    @contextmanager
    def connect(self):
        database = self.database.as_uri() + "?mode=ro&immutable=1" if self.read_only else self.database
        db = sqlite3.connect(database, uri=self.read_only, timeout=5)
        try:
            db.execute("PRAGMA foreign_keys = ON")
            with db:
                yield db
        finally:
            db.close()

    def path(self, relative):
        path = (self.root / relative).resolve()
        if not path.is_relative_to(self.root):
            raise ValueError("Storage path escapes the archive")
        return path

    def get(self, table, identifier):
        if table not in TABLES:
            raise ValueError(table)
        with self.connect() as db:
            row = db.execute(f"SELECT body FROM {table} WHERE id = ?", (identifier,)).fetchone()
        if row is None:
            raise KeyError(identifier)
        return json.loads(row[0])

    def list(self, table, *, run_id=None, project_id=None, status=None):
        if table not in TABLES:
            raise ValueError(table)
        filters = {key: value for key, value in
                   (("run_id", run_id), ("project_id", project_id), ("status", status)) if value}
        query = f"SELECT body FROM {table}"
        if filters:
            query += " WHERE " + " AND ".join(f"{key} = ?" for key in filters)
        arguments = tuple(filters.values())
        with self.connect() as db:
            return [json.loads(row[0]) for row in db.execute(query, arguments)]

    def index(self, table, item):
        encoded = json.dumps(item, ensure_ascii=False, allow_nan=False, default=str)
        columns = {"id": item["id"], "body": encoded}
        if table == "runs":
            columns["project_id"] = item["project_id"]
        elif table != "projects":
            columns["run_id"] = item["run_id"]
        if table == "segments":
            columns.update({key: item.get(key) for key in ("kind", "first_at", "last_at", "status")})
        fields = ", ".join(columns)
        placeholders = ", ".join("?" for _ in columns)
        updates = ", ".join(f"{field} = excluded.{field}" for field in columns if field != "id")
        with self.connect() as db:
            db.execute(f"INSERT INTO {table} ({fields}) VALUES ({placeholders}) "
                       f"ON CONFLICT(id) DO UPDATE SET {updates}", tuple(columns.values()))

    def run_path(self, run):
        return Path("projects", run["project_id"], "runs", run["id"])

    def metadata_path(self, table, item):
        if table == "projects":
            return Path("projects", item["id"], "project.json")
        if table == "runs":
            return self.run_path(item) / "metadata.json"
        run = self.get("runs", item["run_id"])
        if table == "segments":
            return Path(item["parquet"]).with_suffix(".segment.json")
        return self.run_path(run) / table / (item["id"] + ".json")

    def save(self, table, item):
        UUID(item["id"])
        atomic_json(self.path(self.metadata_path(table, item)), item)
        self.index(table, item)
        return item

    def project(self, name, notes="", *, identifier=None):
        if not name.strip():
            raise ValueError("Project name is required")
        return self.save("projects", dict(id=identifier or str(uuid4()), name=name, notes=notes, created=utc()))

    def rename_project(self, identifier, name, notes):
        if not name.strip():
            raise ValueError("Project name is required")
        return self.save("projects", {**self.get("projects", identifier), "name": name, "notes": notes})

    def start_run(self, project_id, name, mode, start, *, metadata=None, identifier=None):
        self.get("projects", project_id)
        if mode not in MODES:
            raise ValueError("Run mode cannot be archived")
        return self.save("runs", dict(id=identifier or str(uuid4()), project_id=project_id, name=name,
                                      mode=mode, start=utc(start), end=None, status="recording",
                                      metadata=metadata or {}))

    def finish_run(self, run, end=None, *, status="closed"):
        return self.save("runs", {**run, "end": utc(end), "status": status})

    def condition(self, run, start, values, previous=None):
        start = utc(start)
        if previous is not None and start < previous["start"]:
            raise ValueError("Condition cannot end before its start")
        condition = self.save("conditions", dict(id=str(uuid4()), run_id=run["id"], start=start, end=None,
                                                 values=values, previous=previous["id"] if previous else None))
        if previous is not None:
            self.save("conditions", {**previous, "end": start})
        return condition

    def config(self, run, effective, values, previous=None):
        return self.save("configs", dict(id=str(uuid4()), run_id=run["id"], effective=utc(effective),
                                         values=values, previous=previous["id"] if previous else None))

    def interval(self, run, start, end, method, parameters=None, *, revises=None):
        start, end = utc(start), utc(end)
        if not run["start"] <= start < end or (run["end"] and end > run["end"]):
            raise ValueError("Interval lies outside the run")
        if revises and self.get("intervals", revises)["run_id"] != run["id"]:
            raise ValueError("Interval revision belongs to a different run")
        return self.save("intervals", dict(id=str(uuid4()), run_id=run["id"], start=start, end=end,
                                           method=method, parameters=parameters or {}, revises=revises))

    def result(self, run, settings, path=None):
        return self.save("results", dict(id=str(uuid4()), run_id=run["id"], created=utc(),
                                         settings=settings, path=path))

    def register(self, run, identifier, kind, bucket):
        UUID(identifier)
        if kind not in KINDS:
            raise ValueError(kind)
        day = utc(bucket)[:10]
        directory = {"status": "raw"}.get(kind, kind)
        filename = self.run_path(run) / directory / day / (identifier + ".parquet")
        staging = Path("staging", run["id"], f"{identifier}.csv")
        return self.save("segments", dict(id=identifier, run_id=run["id"], kind=kind, opened_at=utc(bucket),
                                          parquet=filename.as_posix(), csv=staging.as_posix(), status="writing"))

    def seal(self, segment, *, connection=None):
        spool = self.path(segment["csv"])
        output = self.path(segment["parquet"])
        partial = output.with_suffix(".part")
        owned = connection is None
        db = analytics() if owned else connection
        try:
            source = csv_relation()
            before = archive_summary(db, source, spool)
            if before[0] != before[3]:
                raise ValueError("Duplicated or missing sample IDs")
            if before[0] == 0:
                return self.save("segments", {**segment, "status": "empty"})
            if segment.get("rows") is not None and segment["rows"] != before[0]:
                raise ValueError("CSV row count differs from the writer checkpoint")
            db.execute(f"COPY (SELECT * FROM {source}) TO ? (FORMAT PARQUET, COMPRESSION ZSTD)",
                       [str(partial), str(spool)])
            after = archive_summary(db, "read_parquet(?)", partial)
            if before != after:
                raise ValueError("Parquet integrity verification failed")
            with partial.open("r+b") as stream:
                os.fsync(stream.fileno())
            publish(partial, output)
            return self.save("segments", {**segment, "status": "verified", "rows": after[0],
                                           "first_at": utc(after[1].replace(tzinfo=UTC)), "last_at": utc(after[2].replace(tzinfo=UTC)),
                                           "sha256": digest(output), "bytes": output.stat().st_size, "sealed_at": utc(),
                                           "csv_bytes": spool.stat().st_size, "csv_sha256": digest(spool)})
        finally:
            partial.unlink(missing_ok=True)
            if owned:
                db.close()

    @staticmethod
    def manifest_patterns():
        return (
            ("projects", "projects/*/project.json"),
            ("runs", "projects/*/runs/*/metadata.json"),
            *((key, f"projects/*/runs/*/{key}/*.json") for key in ("conditions", "configs", "intervals", "results")),
            ("segments", "projects/*/runs/*/*/*/*.segment.json"),
        )

    def rebuild(self, *, check=lambda: None):
        """Re-register portable metadata after a move or restoration of the catalog."""
        for table, pattern in self.manifest_patterns():
            for path in self.root.glob(pattern):
                check()
                item = json.loads(path.read_text(encoding="utf-8"))
                if table == "segments" and item["status"] == "verified":
                    target = self.path(item["parquet"])
                    if not target.is_file() or digest(target) != item["sha256"]:
                        item = {**item, "status": "damaged"}
                self.index(table, item)

    def reconcile(self):
        """Replay portable manifests after an interrupted file/index transaction."""
        for table, pattern in self.manifest_patterns():
            current = {item["id"]: item for item in self.list(table)}
            for manifest in self.root.glob(pattern):
                identifier = manifest.stem.split(".", 1)[0]
                if table in ("projects", "runs"):
                    identifier = manifest.parent.name
                indexed = current.get(identifier)
                if indexed and table == "segments" and indexed["status"] in {"verified", "empty", "damaged", "missing"}:
                    continue
                item = json.loads(manifest.read_text(encoding="utf-8"))
                if indexed != item:
                    self.index(table, item)

    def recover(self):
        """Run under the writer lease, before opening any new CSV spool."""
        self.reconcile()
        messages = []
        segments = []
        for segment in self.list("segments"):
            status = segment["status"]
            if status in {"writing", "pending", "failed", "damaged"}:
                segments.append(segment)
            elif status == "missing" and self.path(segment["csv"]).is_file():
                segments.append(segment)
            elif status == "verified":
                file = self.path(segment["parquet"])
                if not file.is_file() or file.stat().st_size != segment["bytes"]:
                    segments.append(segment)
        with (analytics() if segments else nullcontext()) as connection:
            for segment in segments:
                spool = self.path(segment["csv"])
                if not spool.is_file():
                    messages.append(f'{segment["id"]}: staging file missing')
                    self.save("segments", {**segment, "status": "missing"})
                    continue
                try:
                    with spool.open("rb") as stream:
                        stream.seek(-1, os.SEEK_END) if spool.stat().st_size else None
                        complete = stream.read() == b"\n"
                    if not complete:
                        self.salvage(segment, spool)
                    result = self.seal(segment, connection=connection)
                    messages.append(f'{result["id"]}: {result["status"]}')
                except (OSError, ValueError, duckdb.Error) as exc:
                    self.save("segments", {**segment, "status": "failed", "error": str(exc)})
                    messages.append(f'{segment["id"]}: {exc}')
        for run in self.list("runs"):
            if run["status"] == "recording":
                segments = self.list("segments", run_id=run["id"])
                end = max((item.get("last_at") or run["start"] for item in segments), default=run["start"])
                self.finish_run(run, end, status="interrupted")
                for condition in self.list("conditions", run_id=run["id"]):
                    if condition["end"] is None:
                        self.save("conditions", {**condition, "end": max(end, condition["start"])})
        if messages:
            atomic_json(self.root / "recovery.json", {"at": utc(), "messages": messages})
        return messages

    @staticmethod
    def salvage(segment, spool):
        quarantine = spool.with_suffix(".interrupted")
        if not quarantine.exists():
            temporary = quarantine.with_name(f".{quarantine.name}.{uuid4().hex}.tmp")
            try:
                shutil.copyfile(spool, temporary)
                with temporary.open("r+b") as copy:
                    os.fsync(copy.fileno())
                publish(temporary, quarantine)
            finally:
                temporary.unlink(missing_ok=True)
        with spool.open("r+b") as stream:
            end = stream.seek(0, os.SEEK_END)
            while end:
                length = min(end, 65536)
                stream.seek(end - length)
                boundary = stream.read(length).rfind(b"\n")
                if boundary >= 0:
                    stream.truncate(end - length + boundary + 1)
                    stream.flush()
                    os.fsync(stream.fileno())
                    return
                end -= length
        raise ValueError(f'Segment {segment["id"]} has no complete records')

    def capacity(self, *, legacy_root=None, backup_root=None, legacy_output=True):
        def size(file):
            try:
                return file.stat().st_size if file.is_file() else 0
            except FileNotFoundError:
                return 0

        def total(files):
            return sum(size(file) for file in files)

        free = shutil.disk_usage(self.root).free
        segments = self.list("segments")
        staging = sum(size(self.path(segment["csv"])) for segment in segments)
        # Preserve interrupted raw tails in the capacity plan.
        staging += total((self.root / "staging").glob("*/*.interrupted"))
        parquet = sum(size(self.path(segment["parquet"])) for segment in segments)
        exports = (total((self.root / "projects").glob("*/exports/**/*"))
                   + total((self.root / "projects").glob("*/runs/*/results/*.parquet")))
        legacy = total(Path(legacy_root).glob("*_Experiment_*/*.csv")) if legacy_root else 0
        backup = 0
        same_disk = False
        if backup_root:
            backup_root = Path(backup_root)
            if backup_root.is_dir() and not backup_root.is_relative_to(self.root):
                backup = total(backup_root.rglob("*"))
                same_disk = backup_root.stat().st_dev == self.root.stat().st_dev
        runs = self.list("runs")
        seconds = sum(max(0, (datetime.fromisoformat(run["end"]) -
                              datetime.fromisoformat(run["start"])).total_seconds())
                      for run in runs if run["end"])
        produced_csv = sum(segment.get("csv_bytes", 0) for segment in segments
                           if segment["status"] == "verified")
        per_recording_volume = max(staging, produced_csv) + parquet + exports + (legacy if legacy_output else 0)
        if same_disk:
            per_recording_volume += backup
        rate = per_recording_volume / seconds if seconds and per_recording_volume else None
        return {"archived_bytes": staging + parquet, "staging_bytes": staging, "parquet_bytes": parquet,
                "legacy_bytes": legacy, "export_bytes": exports, "backup_bytes": backup,
                "backup_shares_disk": same_disk, "free_bytes": free,
                "remaining_hours": free / rate / 3600 if rate else None}


def write_row(writer, row):
    for key in ("value_si", "raw_value"):
        value = row.get(key)
        if value is not None and not math.isfinite(value):
            raise ValueError(f"Non-finite {key}")
    if row.get("payload") is not None:
        # JSON escapes line breaks so interrupted staging recovery can find complete records.
        row = {**row, "payload": json.dumps(row["payload"], allow_nan=False, default=str, ensure_ascii=False)}
    for item in row.values():
        if isinstance(item, str) and ("\n" in item or "\r" in item):
            raise ValueError("Archive fields with line breaks must be encoded in payload")
    writer.writerow(row)


def csv_writer(stream):
    return csv.DictWriter(stream, COLUMNS, lineterminator="\n")
