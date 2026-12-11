"""Offline maintenance, verified backups and non-destructive legacy import."""

import csv
import hashlib
import json
import os
import shutil
import sqlite3
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import NAMESPACE_URL, uuid4, uuid5

from hp_atp.storage.archive import Archive, atomic_json, digest, publish, sync_directory, utc, writer_lock
from hp_atp.storage.archive_writer import DEFAULT_PROJECT, Rotation, Segment

LEGACY = {
    "measurements.csv": "raw", "monitor_data.csv": "raw", "calculated_data.csv": "calculated",
    "control_data.csv": "control", "commands.csv": "control", "alarms.csv": "events",
}


def copy_verified(source, target, expected=None, *, check=lambda: None):
    checksum = hashlib.sha256()
    target.parent.mkdir(parents=True, exist_ok=True)
    with source.open("rb") as origin, target.open("xb") as copy:
        while block := origin.read(1024**2):
            check()
            copy.write(block)
            checksum.update(block)
        copy.flush()
        os.fsync(copy.fileno())
    if expected and checksum.hexdigest() != expected:
        raise OSError(f"Checksum mismatch for {source.name}")
    return checksum.hexdigest()


def recover_archive(root):
    try:
        with writer_lock(root):
            return Archive(root).recover()
    except sqlite3.DatabaseError as exc:
        if getattr(exc, "sqlite_errorcode", None) not in {sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB}:
            raise
        previous = rebuild_archive(root)
        with writer_lock(root):
            archive = Archive(root)
            messages = [f"SQLite index rebuilt. Original retained in {previous.name}", *archive.recover()]
            atomic_json(Path(root) / "recovery.json", {"at": utc(), "messages": messages})
            return messages


def rebuild_archive(root, *, check=lambda: None):
    """Create the replacement catalog separately and retain the old database and WAL files."""
    root = Path(root).resolve()
    with writer_lock(root):
        candidate = root / f".catalog.rebuild.{uuid4().hex}.sqlite"
        stash = root / f"catalog.previous.{uuid4().hex}"
        replacement = Archive(root, database=candidate)
        current = root / "catalog.sqlite"
        return _rebuild(replacement, candidate, current, stash, check)


def _rebuild(replacement, candidate, current, stash, check):
    replacement.rebuild(check=check)
    with replacement.connect() as db:
        if db.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise OSError("Rebuilt index failed integrity verification")
    check()
    stash.mkdir()
    for suffix in ("", "-wal", "-shm"):
        original = current.with_name(current.name + suffix)
        if original.exists():
            shutil.copy2(original, stash / original.name)
    # The application serializes rebuild with GUI queries; a write lease excludes capture.
    for suffix in ("-wal", "-shm"):
        current.with_name(current.name + suffix).unlink(missing_ok=True)
    publish(candidate, current)
    return stash


def backup(archive, directory, run_ids=(), *, check=lambda: None, progress=lambda done, total: None):
    """Make a portable snapshot of finished runs and their verified source files."""
    directory = Path(directory).resolve()
    if directory.is_relative_to(archive.root):
        raise ValueError("Backup destination needs to be outside the active archive")
    directory.mkdir(exist_ok=True, parents=True)
    backup_id = uuid4().hex
    temporary = directory / f".backup-{backup_id}.partial"
    destination = directory / f"ThermoLab_Backup_{backup_id}"
    temporary.mkdir()
    atomic_json(temporary / "backup.json", {"created": utc(), "state": "copying"})
    with TemporaryDirectory(prefix=".backup-catalog-", dir=directory.parent if archive.read_only else archive.root) as local:
        snapshot = Archive(local, database=Path(local) / "catalog.sqlite")
        with archive.connect() as original, snapshot.connect() as copied:
            original.backup(copied)
        check()
        with snapshot.connect() as db:
            finished = [json.loads(row[0]) for row in db.execute("SELECT body FROM runs")]
            keep = {run["id"] for run in finished if run["status"] != "recording" and
                    (not run_ids or run["id"] in run_ids)}
            if not keep or set(run_ids) - keep:
                raise ValueError("Select finished runs for backup")
            for table in ("conditions", "configs", "intervals", "results", "segments", "runs"):
                identifier = "id" if table == "runs" else "run_id"
                db.executemany(f"DELETE FROM {table} WHERE {identifier} = ?",
                               [(run["id"],) for run in finished if run["id"] not in keep])
            db.execute("DELETE FROM projects WHERE id NOT IN (SELECT project_id FROM runs)")
        file_count = 0
        segments = snapshot.list("segments")
        for table in ("projects", "runs", "conditions", "configs", "intervals", "results", "segments"):
            for item in snapshot.list(table):
                check()
                atomic_json(temporary / snapshot.metadata_path(table, item), item)
                if table != "segments":
                    continue
                if item["status"] == "verified":
                    copy_verified(archive.path(item["parquet"]), temporary / item["parquet"], item["sha256"],
                                  check=check)
                if archive.path(item["csv"]).is_file():
                    copy_verified(archive.path(item["csv"]), temporary / item["csv"], item.get("csv_sha256"),
                                  check=check)
                file_count += 1
                progress(file_count, len(segments))
        for run in snapshot.list("runs"):
            originals = archive.path(archive.run_path(run) / "legacy-original")
            if originals.is_dir():
                for origin in originals.iterdir():
                    if origin.is_file():
                        copy_verified(origin, temporary / snapshot.run_path(run) / "legacy-original" / origin.name,
                                      check=check)
        with snapshot.connect() as db:
            if db.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise OSError("Backup database integrity check failed")
        copy_verified(snapshot.database, temporary / "catalog.sqlite", check=check)
    atomic_json(temporary / "backup.json", {"created": utc(), "state": "verified", "runs": sorted(keep)})
    publish(temporary, destination)
    return destination


def restore(source, directory, *, check=lambda: None):
    """Restore to a new local directory. Retains both the snapshot and current archive."""
    source, directory = Path(source).resolve(), Path(directory).resolve()
    if directory.exists() or directory.is_relative_to(source):
        raise ValueError("Choose a new local directory")
    stamp = json.loads((source / "backup.json").read_text(encoding="utf-8"))
    if stamp["state"] != "verified":
        raise ValueError("Backup was not completed")
    catalog = (source / stamp.get("catalog", "catalog.sqlite")).resolve()
    if catalog.parent != source:
        raise ValueError("Invalid backup catalog location")
    restored = backup(Archive(source, database=catalog, read_only=True),
                      directory.parent, tuple(stamp["runs"]), check=check)
    if directory.exists():
        raise FileExistsError(directory)
    publish(restored, directory)
    return directory


def legacy_stamp(value, timezone=None):
    if not value:
        return None
    result = datetime.fromisoformat(value)
    if result.tzinfo is None:
        if timezone is None:
            raise ValueError("Legacy local timestamps require the operator to select their timezone")
        result = result.replace(tzinfo=timezone)
    return utc(result)


def legacy_rows(path, mode, timezone):
    kind = LEGACY[path.name]
    with path.open(encoding="utf-8-sig", newline="") as stream:
        for line_number, row in enumerate(csv.DictReader(stream), start=2):
            if "TEST" in (row.get("origin", ""), row.get("mode", "")) or row.get("source") == "TEST_INPUT":
                raise ValueError("Legacy files contain test input")
            stamp = legacy_stamp(row.get("timestamp"), timezone)
            if stamp is None:
                raise ValueError(f"Missing timestamp in {path.name}, line {line_number}")
            value = row.get("value_si", row.get("value"))
            # monitor_data timestamps represent snapshots; no device timestamp was recorded.
            yield stamp, {
                "kind": kind, "measurement_id": (row.get("key") or row.get("channel") or row.get("metric")
                                                  or row.get("signal") or row.get("actuator") or "legacy_alarm"),
                "observed_at": stamp, "value_si": float(value) if value and kind in {"raw", "calculated"} else None,
                "unit_si": row.get("unit_si", row.get("unit")), "source": row.get("source") or "LEGACY_UNKNOWN",
                "reason": row.get("reason") or ("legacy_invalid" if row.get("valid") == "0" else None),
                "valid": row.get("valid") != "0", "time_basis": "legacy_snapshot" if path.name == "monitor_data.csv"
                else "legacy_unconfirmed", "payload": {**row, "original_file": path.name, "line": line_number},
                "mode": mode,
            }


def import_legacy(archive, source, project_id=DEFAULT_PROJECT, *, timezone=None, check=lambda: None):
    source = Path(source)
    meta = source / "metadata.json"
    files = [source / name for name in LEGACY if (source / name).is_file()]
    if not files:
        raise ValueError("No ThermoLab CSV files found")
    checksums = {path.name: digest(path) for path in files}
    if meta.exists():
        checksums[meta.name] = digest(meta)
    fingerprint = hashlib.sha256(json.dumps(checksums, sort_keys=True).encode()).hexdigest()
    identifier = str(uuid5(NAMESPACE_URL, f"thermolab-legacy-{fingerprint}"))
    if archive.path(f"legacy-imports/{identifier}.json").exists():
        previous = json.loads(archive.path(f"legacy-imports/{identifier}.json").read_text(encoding="utf-8"))
        run = archive.get("runs", previous["run_id"])
        if run["status"] != "closed":
            raise ValueError("An interrupted import exists; inspect it before retrying")
        return run
    metadata = json.loads(meta.read_text(encoding="utf-8")) if meta.exists() else {}
    mode = metadata.get("origin", "LEGACY_UNKNOWN")
    if mode == "TEST":
        raise ValueError("Test runs cannot be imported into the experiment archive")
    if mode not in {"SIMULATION", "HARDWARE"}:
        mode = "LEGACY_UNKNOWN"
    staging = archive.path(f"legacy-imports/{identifier}.originals")
    staging.mkdir(parents=True, exist_ok=True)
    for name, checksum in checksums.items():
        target = staging / name
        if target.exists():
            if digest(target) != checksum:
                raise OSError(f"Incomplete original copy in {target}")
        else:
            tmp = staging / f".{name}.{uuid4().hex}.part"
            copy_verified(source / name, tmp, checksum, check=check)
            publish(tmp, target)
    initial = None
    latest = None
    count = 0
    for path in files:
        for stamp, _ in legacy_rows(staging / path.name, mode, timezone):
            initial = min(initial, stamp) if initial else stamp
            latest = max(latest, stamp) if latest else stamp
            count += 1
            if count % 4096 == 0:
                check()
    if initial is None:
        raise ValueError("No legacy data rows")
    # Import runs outside acquisition and takes the writer lease.
    with writer_lock(archive.root):
        metadata["legacy_fingerprint"] = fingerprint
        try:
            project = archive.get("projects", project_id)
        except KeyError:
            if project_id != DEFAULT_PROJECT:
                raise
            project = archive.project("標準プロジェクト", identifier=project_id)
        run = archive.start_run(project["id"], metadata.get("name", source.name), mode, initial, metadata=metadata)
        atomic_json(archive.path(f"legacy-imports/{identifier}.json"), {"run_id": run["id"]})
        config = archive.config(run, initial, metadata.get("calculation_settings") or {"legacy_configuration": "unknown"})
        condition = archive.condition(run, initial, {"name": "旧記録"})
        destination = archive.path(archive.run_path(run) / "legacy-original")
        sync_directory(staging)
        publish(staging, destination)
        rotation = Rotation()
        sequence = 0
        for path in files:
            segment = None
            try:
                for stamp, row in legacy_rows(destination / path.name, mode, timezone):
                    if sequence % 4096 == 0:
                        check()
                    if segment is None or segment.rotated(stamp, rotation):
                        if segment is not None:
                            archive.seal(segment.pending())
                        segment = Segment(archive, run, row["kind"], stamp)
                    sequence += 1
                    segment.append({
                        "project_id": run["project_id"], "condition_id": condition["id"],
                        "run_id": run["id"], "config_id": config["id"],
                        "sequence": sequence, "sample_id": str(uuid5(NAMESPACE_URL, f"{fingerprint}:{sequence}")), **row,
                    })
                if segment is not None:
                    archive.seal(segment.pending())
            finally:
                if segment is not None and not segment.stream.closed:
                    segment.stream.close()
        verified_count = sum(segment.get("rows", 0) for segment in archive.list("segments", run_id=run["id"])
                             if segment["status"] == "verified")
        if count != verified_count:
            raise OSError("Legacy import row count differs from original")
        end = latest
        archive.save("conditions", {**condition, "end": end})
        return archive.finish_run(run, end)


def mirror_sealed(archive, directory, *, check=lambda: None, progress=lambda done, total: None):
    """Incremental backup of sealed blocks, including blocks from a still-running experiment."""
    target = Path(directory).resolve()
    if target.is_relative_to(archive.root):
        raise ValueError("Backup destination needs to be outside the active archive")
    identity = archive.root / "archive-id.json"
    if not identity.exists():
        atomic_json(identity, {"id": uuid4().hex})
    archive_id = json.loads(identity.read_text(encoding="utf-8"))["id"]
    if len(archive_id) != 32 or any(char not in "0123456789abcdef" for char in archive_id):
        raise ValueError("Invalid archive identifier")
    target /= f"ThermoLab_Backup_auto_{archive_id}"
    target.mkdir(exist_ok=True, parents=True)
    manifest = target / "backup.json"
    with writer_lock(target):
        previous = json.loads(manifest.read_text(encoding="utf-8")) if manifest.exists() else {}
        with TemporaryDirectory(prefix=".mirror-catalog-", dir=archive.root) as folder:
            snapshot = Archive(folder)
            with archive.connect() as original, snapshot.connect() as copied:
                original.backup(copied, pages=128, progress=lambda *_: check())
            segments = snapshot.list("segments", status="verified")
            if not segments:
                return None
            ends = {}
            for item in segments:
                identifier = item["run_id"]
                ends[identifier] = max(ends.get(identifier, item["last_at"]), item["last_at"])
            with snapshot.connect() as db:
                db.execute("DELETE FROM segments WHERE status != 'verified'")
                for table in ("conditions", "configs", "intervals", "results"):
                    db.execute(f"DELETE FROM {table} WHERE run_id NOT IN (SELECT DISTINCT run_id FROM segments)")
                db.execute("DELETE FROM runs WHERE id NOT IN (SELECT DISTINCT run_id FROM segments)")
                db.execute("DELETE FROM projects WHERE id NOT IN (SELECT DISTINCT project_id FROM runs)")
            for run in snapshot.list("runs"):
                if run["status"] == "recording":
                    snapshot.index("runs", {**run, "status": "backup_checkpoint",
                                            "end": max(run["start"], ends[run["id"]])})
            rows = {table: snapshot.list(table) for table in
                    ("projects", "runs", "conditions", "configs", "intervals", "results", "segments")}
            fingerprint = hashlib.sha256(json.dumps(rows, sort_keys=True).encode()).hexdigest()
            if previous.get("fingerprint") == fingerprint:
                return None
            previous_files = previous.get("files", {})
            mirrored_files = {}
            for index, segment in enumerate(segments, 1):
                for path_key, hash_key in (("parquet", "sha256"), ("csv", "csv_sha256")):
                    original = archive.path(segment[path_key])
                    if path_key == "csv" and not original.is_file() and not segment.get("csv_bytes"):
                        continue
                    output = target / segment[path_key]
                    expected = segment.get(hash_key) or digest(original)
                    length = original.stat().st_size
                    relative = segment[path_key]
                    mirrored_files[relative] = [expected, length]
                    if previous_files.get(relative) == [expected, length] and output.is_file():
                        if output.stat().st_size == length:
                            continue
                    temporary = output.with_name(f".{output.name}.{uuid4().hex}.partial")
                    try:
                        copy_verified(original, temporary, expected, check=check)
                        publish(temporary, output)
                    finally:
                        temporary.unlink(missing_ok=True)
                progress(index, len(segments))
            check()
            catalog_name = f"catalog-{uuid4().hex}.sqlite"
            copy_verified(snapshot.database, target / catalog_name, check=check)
            atomic_json(manifest, {"created": utc(), "state": "verified", "fingerprint": fingerprint,
                                   "catalog": catalog_name, "runs": sorted(ends), "files": mirrored_files})
    return target
