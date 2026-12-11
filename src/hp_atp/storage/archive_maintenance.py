"""Offline maintenance, verified backups and non-destructive legacy import."""

import csv
import hashlib
import json
import os
import shutil
import sqlite3
from datetime import datetime
from math import isfinite
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import NAMESPACE_URL, uuid4, uuid5

from hp_atp.storage.archive import Archive, analytics, atomic_json, digest, publish, sync_directory, utc, writer_lock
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


def shared_disk_guard(archive, destination, check):
    """Throttle backup copies before touching the recorder's disk reserve."""
    reserve = Rotation().reserve + 2 * Rotation().bytes
    shared = not archive.read_only and archive.root.stat().st_dev == destination.stat().st_dev
    if not shared:
        return check

    def guarded():
        check()
        if shutil.disk_usage(destination).free <= reserve:
            raise OSError("Backup suspended to preserve free space for local recording")

    return guarded


def retention_record(archive, segment):
    relative = f"retention/{segment['id']}.json"
    path = archive.path(relative)
    if path.is_file():
        record = json.loads(path.read_text(encoding="utf-8"))
        if (record.get("csv_sha256"), record.get("parquet_sha256")) == (
            segment.get("csv_sha256"), segment.get("sha256"),
        ):
            return relative
    return None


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
    check = shared_disk_guard(archive, directory, check)
    check()
    backup_id = uuid4().hex
    temporary = directory / f".backup-{backup_id}.partial"
    destination = directory / f"ThermoLab_Backup_{backup_id}"
    temporary.mkdir()
    atomic_json(temporary / "backup.json", {"created": utc(), "state": "copying"})
    with TemporaryDirectory(prefix=".backup-catalog-", dir=directory.parent if archive.read_only else archive.root) as local:
        snapshot = Archive(local, database=Path(local) / "catalog.sqlite")
        with archive.connect() as original, snapshot.connect() as copied:
            original.backup(copied, pages=128, progress=lambda *_: check())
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
                if table == "results" and result_file(item):
                    relative, expected = result_file(item)
                    copy_verified(archive.path(relative), temporary / relative, expected, check=check)
                if table != "segments":
                    continue
                if item["status"] == "verified":
                    copy_verified(archive.path(item["parquet"]), temporary / item["parquet"], item["sha256"],
                                  check=check)
                if archive.path(item["csv"]).is_file():
                    copy_verified(archive.path(item["csv"]), temporary / item["csv"], item.get("csv_sha256"),
                                  check=check)
                elif item["status"] == "verified" and item.get("csv_bytes"):
                    relative = retention_record(archive, item)
                    if relative is None:
                        raise OSError(f"Missing original staging CSV: {item['id']}")
                    copy_verified(archive.path(relative), temporary / relative, check=check)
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
    if stamp.get("catalog_sha256"):
        verify_backup_files(source, stamp, check=check)
    restored = backup(Archive(source, database=catalog, read_only=True),
                      directory.parent, tuple(stamp["runs"]), check=check)
    if directory.exists():
        raise FileExistsError(directory)
    publish(restored, directory)
    return directory



def verify_backup_files(source, manifest, *, check=lambda: None):
    """Verify actual bytes, including an independently downloaded cloud copy."""
    source = Path(source).resolve()
    catalog = manifest["catalog"]
    if Path(catalog).name != catalog:
        raise ValueError("Invalid backup catalog location")
    signatures = {**manifest["files"], catalog: (manifest["catalog_sha256"], None)}
    for name, (expected, size) in signatures.items():
        check()
        path = (source / name).resolve()
        if not path.is_relative_to(source) or path == source:
            raise ValueError("Invalid backup file location")
        if (size is not None and path.stat().st_size != size
                or digest(path) != expected):
            raise OSError(f"Backup checksum mismatch for {name}")
    snapshot = Archive(source, database=source / catalog, read_only=True)
    with snapshot.connect() as db:
        if db.execute("PRAGMA integrity_check").fetchone()[0] != "ok" or db.execute("PRAGMA foreign_key_check").fetchone():
            raise OSError("Invalid backup catalog")
    if {run["id"] for run in snapshot.list("runs")} != set(manifest["runs"]):
        raise OSError("Backup manifest and catalog cover different experiments")
    for segment in snapshot.list("segments", status="verified"):
        recorded = manifest["files"].get(segment["parquet"])
        if not recorded or recorded[0] != segment["sha256"]:
            raise OSError(f"Parquet backup is not indexed in the manifest: {segment['id']}")
        recorded = manifest["files"].get(segment["csv"])
        if recorded and segment.get("csv_sha256") and recorded[0] != segment["csv_sha256"]:
            raise OSError(f"CSV backup does not match the catalog: {segment['id']}")
        if not recorded and segment.get("csv_bytes"):
            authorization = retention_record(snapshot, segment)
            if authorization is None or authorization not in manifest["files"]:
                raise OSError(f"Backup is missing the original staging CSV: {segment['id']}")
    return snapshot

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
            points = kind in {"raw", "calculated"}
            number = float(value) if value and points else None
            if number is not None and not isfinite(number):
                number = None
            valid = (row.get("valid") or "").lower() not in {"0", "false"} and (number is not None or not points)
            # monitor_data timestamps represent snapshots; no device timestamp was recorded.
            yield stamp, {
                "kind": kind, "measurement_id": (row.get("key") or row.get("channel") or row.get("metric")
                                                  or row.get("signal") or row.get("actuator") or "legacy_alarm"),
                "observed_at": stamp, "value_si": number,
                "unit_si": row.get("unit_si", row.get("unit")), "source": row.get("source") or "LEGACY_UNKNOWN",
                "reason": row.get("reason") or ("legacy_missing_or_invalid" if not valid else None),
                "valid": valid, "time_basis": "legacy_snapshot" if path.name == "monitor_data.csv"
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
    marker = archive.path(f"legacy-imports/{identifier}.json")
    metadata = json.loads(meta.read_text(encoding="utf-8")) if meta.exists() else {}
    mode = metadata.get("origin", "LEGACY_UNKNOWN")
    if mode == "TEST":
        raise ValueError("Test runs cannot be imported into the experiment archive")
    if mode not in {"SIMULATION", "HARDWARE"}:
        mode = "LEGACY_UNKNOWN"
    # Import takes the writer lease. A retry resumes from the verified sequence prefix.
    with writer_lock(archive.root):
        run_id = (json.loads(marker.read_text(encoding="utf-8"))["run_id"] if marker.exists()
                  else str(uuid5(NAMESPACE_URL, f"thermolab-legacy-run-{fingerprint}")))
        archive.recover()
        try:
            run = archive.get("runs", run_id)
        except KeyError:
            run = None
        if run and run["status"] == "closed":
            return run
        zone = str(timezone) if timezone else None
        if run and run["metadata"].get("legacy_naive_timezone") != zone:
            raise ValueError("Use the original timezone to resume the interrupted import")
        staging = archive.path(f"legacy-imports/{identifier}.originals")
        existing = archive.path(archive.run_path(run) / "legacy-original") if run else None
        originals = existing if existing and existing.is_dir() else staging
        originals.mkdir(parents=True, exist_ok=True)
        for name, checksum in checksums.items():
            target = originals / name
            if target.exists():
                if digest(target) != checksum:
                    raise OSError(f"Archived copy checksum differs for {name}")
            else:
                tmp = originals / f".{name}.{uuid4().hex}.part"
                try:
                    copy_verified(source / name, tmp, checksum, check=check)
                    publish(tmp, target)
                finally:
                    tmp.unlink(missing_ok=True)
        initial = latest = None
        count = 0
        for path in files:
            for stamp, _ in legacy_rows(originals / path.name, mode, timezone):
                initial = min(initial, stamp) if initial else stamp
                latest = max(latest, stamp) if latest else stamp
                count += 1
                if count % 4096 == 0:
                    check()
        if initial is None:
            raise ValueError("No legacy data rows")
        if run is None:
            metadata.update(legacy_fingerprint=fingerprint, legacy_naive_timezone=zone)
            try:
                project = archive.get("projects", project_id)
            except KeyError:
                if project_id != DEFAULT_PROJECT:
                    raise
                project = archive.project("標準プロジェクト", identifier=project_id)
            run = archive.start_run(project["id"], metadata.get("name", source.name), mode, initial,
                                    metadata=metadata, identifier=run_id)
            atomic_json(marker, {"run_id": run_id})
        configs = archive.list("configs", run_id=run_id)
        config = configs[0] if configs else archive.config(
            run, initial, metadata.get("calculation_settings") or {"legacy_configuration": "unknown"},
        )
        conditions = archive.list("conditions", run_id=run_id)
        condition = conditions[0] if conditions else archive.condition(run, initial, {"name": "旧記録"})
        destination = archive.path(archive.run_path(run) / "legacy-original")
        if originals != destination:
            sync_directory(originals)
            publish(originals, destination)
        components = archive.list("segments", run_id=run_id)
        if any(item["status"] not in {"verified", "empty"} for item in components):
            raise OSError("Recover incomplete legacy sections before continuing the import")
        archived_rows = sum(item.get("rows", 0) for item in components if item["status"] == "verified")
        if archived_rows:
            outputs = [str(archive.path(item["parquet"])) for item in components if item["status"] == "verified"]
            with analytics() as connection:
                first, last = connection.execute("SELECT min(sequence), max(sequence) FROM read_parquet(?)",
                                                 [outputs]).fetchone()
            if first != 1 or last != archived_rows or last > count:
                raise OSError("Legacy import sequence prefix failed verification")
        rotation = Rotation()
        sequence = 0
        for path in files:
            segment = None
            try:
                for stamp, row in legacy_rows(destination / path.name, mode, timezone):
                    sequence += 1
                    if sequence % 4096 == 0:
                        check()
                    if sequence <= archived_rows:
                        continue
                    if segment is None or segment.rotated(stamp, rotation):
                        if segment is not None:
                            archive.seal(segment.pending())
                        segment = Segment(archive, run, row["kind"], stamp)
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


def result_file(item):
    path = item.get("path")
    expected = item.get("settings", {}).get("sha256")
    if path and expected and Path(path).parts and Path(path).parts[0] == "projects":
        return path, expected
    return None


def mirror_location(archive, directory):
    target = Path(directory).expanduser().resolve()
    if target.is_relative_to(archive.root) or archive.root.is_relative_to(target):
        raise ValueError("Backup destination must be separate from the active archive")
    identity = archive.root / "archive-id.json"
    if not identity.exists():
        atomic_json(identity, {"id": uuid4().hex})
    archive_id = json.loads(identity.read_text(encoding="utf-8"))["id"]
    if len(archive_id) != 32 or any(char not in "0123456789abcdef" for char in archive_id):
        raise ValueError("Invalid archive identifier")
    return target / f"ThermoLab_Backup_auto_{archive_id}"


def mirror_file(source, output, expected, check):
    temporary = output.with_name(f".{output.name}.{uuid4().hex}.partial")
    try:
        checksum = copy_verified(source, temporary, expected, check=check)
        publish(temporary, output)
        return checksum
    finally:
        temporary.unlink(missing_ok=True)


def mirror_sealed(archive, directory, *, check=lambda: None, progress=lambda done, total: None, recheck=False):
    """Incremental backup of sealed blocks, including blocks from a still-running experiment."""
    target = mirror_location(archive, directory)
    target.mkdir(exist_ok=True, parents=True)
    check = shared_disk_guard(archive, target, check)
    check()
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
            if (not recheck and previous.get("fingerprint") == fingerprint and previous.get("catalog_sha256")
                    and (target / previous["catalog"]).is_file()
                    and all((target / name).is_file() and (target / name).stat().st_size == size
                            for name, (_, size) in previous.get("files", {}).items())):
                return None
            previous_files = previous.get("files", {})
            mirrored_files = {}

            def include(relative, source, expected):
                check()
                output = target / relative
                length = source.stat().st_size
                signature = [expected, length]
                mirrored_files[relative] = signature
                if (previous_files.get(relative) == signature and output.is_file()
                        and output.stat().st_size == length and (not recheck or digest(output) == expected)):
                    return
                mirror_file(source, output, expected, check)

            for index, segment in enumerate(segments, 1):
                for path_key, hash_key in (("parquet", "sha256"), ("csv", "csv_sha256")):
                    relative = segment[path_key]
                    original = archive.path(relative)
                    expected = segment.get(hash_key)
                    if path_key == "csv" and not original.is_file():
                        if not segment.get("csv_bytes"):
                            continue
                        signature = previous_files.get(relative)
                        copy = target / relative
                        if (signature and signature[0] == expected and copy.is_file()
                                and copy.stat().st_size == signature[1] and (not recheck or digest(copy) == expected)):
                            mirrored_files[relative] = signature
                            continue
                        authorization = retention_record(archive, segment)
                        if authorization:
                            journal = archive.path(authorization)
                            include(authorization, journal, digest(journal))
                            continue
                        raise OSError(f"Missing original staging CSV: {segment['id']}")
                    include(relative, original, expected or digest(original))
                progress(index, len(segments))
            for result in rows["results"]:
                artifact = result_file(result)
                if artifact:
                    relative, expected = artifact
                    include(relative, archive.path(relative), expected)
            if (recheck and previous_files == mirrored_files and previous.get("fingerprint") == fingerprint
                    and previous.get("catalog_sha256") and (target / previous["catalog"]).is_file()
                    and digest(target / previous["catalog"]) == previous["catalog_sha256"]):
                return None
            check()
            catalog_name = f"catalog-{uuid4().hex}.sqlite"
            with snapshot.connect() as connection:
                if connection.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                    raise OSError("Backup catalog integrity check failed")
            checksum = mirror_file(snapshot.database, target / catalog_name, None, check)
            atomic_json(manifest, {"created": utc(), "state": "verified", "fingerprint": fingerprint,
                                   "catalog": catalog_name, "catalog_sha256": checksum,
                                   "runs": sorted(ends), "files": mirrored_files})
    return target
