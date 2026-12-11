"""Explicit retention of verified archive sources and OneDrive evidence."""

import json
import os
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path

from hp_atp.storage.archive import (
    RETENTION_MODES,
    analytics,
    archive_summary,
    atomic_json,
    csv_relation,
    digest,
    sync_directory,
    utc,
    writer_lock,
)
from hp_atp.storage.archive_maintenance import mirror_location, verify_backup_files


def validate_locations(local_roots, sync_directory_path):
    synced = [Path(path).expanduser().resolve() for name in ("OneDrive", "OneDriveCommercial", "OneDriveConsumer")
              if (path := os.environ.get(name))]
    if sync_directory_path:
        synced.append(Path(sync_directory_path).expanduser().resolve())
    for root in local_roots:
        path = Path(root).expanduser().resolve()
        if str(path).startswith(("//", "\\\\")) or any(
            path.is_relative_to(sync) or sync.is_relative_to(path) for sync in synced
        ):
            raise ValueError("実験データと SQLite は同期フォルダー外のローカルディスクに保存してください。")


def onedrive_warning():
    """Windows process/network hints. Neither can attest that a file was uploaded."""
    if os.name != "nt":
        return ""
    from ctypes import WinDLL, byref, c_ulong

    try:
        result = subprocess.run(
            ["tasklist.exe", "/FI", "IMAGENAME eq OneDrive.exe", "/FO", "CSV", "/NH"],
            capture_output=True, check=True, timeout=5, creationflags=subprocess.CREATE_NO_WINDOW,
        )
        if b'"onedrive.exe"' not in result.stdout.lower():
            return "OneDrive が起動していません。"
        flags = c_ulong()
        if not WinDLL("wininet").InternetGetConnectedState(byref(flags), 0):
            return "Windows はネットワーク未接続です。"
    except (OSError, subprocess.SubprocessError):
        return "OneDrive の状態を取得できません。"
    return ""


def cloud_receipt(archive, directory, download, *, check=lambda: None):
    """Accept only the matching snapshot from a separately downloaded directory."""
    target = mirror_location(archive, directory)
    sync_root, download = Path(directory).expanduser().resolve(), Path(download).resolve()
    if (download.is_relative_to(sync_root) or sync_root.is_relative_to(download)
            or download.is_relative_to(archive.root) or archive.root.is_relative_to(download)):
        raise ValueError("Choose a separate local directory downloaded from OneDrive")
    validate_locations((download,), sync_root)
    manifest_path = target / "backup.json"
    manifest_bytes = manifest_path.read_bytes()
    if manifest_bytes != (download / "backup.json").read_bytes():
        raise ValueError("The downloaded manifest must match the current backup generation")
    manifest = json.loads(manifest_bytes)
    if manifest["state"] != "verified" or not manifest.get("catalog_sha256"):
        raise ValueError("Create a current verifiable backup first")
    snapshot = verify_backup_files(download, manifest, check=check)
    if manifest_path.read_bytes() != manifest_bytes:
        raise ValueError("The backup generation changed during verification")
    pairs = {item["id"]: (item["sha256"], item["csv_sha256"]) for item in snapshot.list("segments", status="verified")
             if item.get("csv_sha256") and item["csv"] in manifest["files"]}
    receipt = {"verified_at": utc(), "target": str(target), "catalog_sha256": manifest["catalog_sha256"],
               "segments": pairs}
    receipt_dir = archive.root / "backup-receipts"
    atomic_json(receipt_dir / (manifest["catalog_sha256"] + ".json"), receipt)
    return receipt


def backup_state(archive, directory, *, onedrive):
    target = mirror_location(archive, directory)
    manifest_path = target / "backup.json"
    if not manifest_path.is_file():
        return "pending", target
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if manifest.get("state") != "verified":
        return "pending", target
    if not onedrive:
        return "local", target
    checksum = manifest.get("catalog_sha256")
    if checksum:
        path = archive.root / "backup-receipts" / (checksum + ".json")
        if path.is_file() and json.loads(path.read_text(encoding="utf-8"))["target"] == str(target):
            return "verified", target
    return "cloud_pending", target


def _verified_segments(archive, directory):
    target = mirror_location(archive, directory)
    live = json.loads((target / "backup.json").read_text(encoding="utf-8"))
    confirmed = {}
    for receipt in (archive.root / "backup-receipts").glob("*.json"):
        record = json.loads(receipt.read_text(encoding="utf-8"))
        if record["target"] == str(target):
            confirmed.update(record["segments"])
    return target, live["files"], confirmed


def cleanup_candidates(archive, directory, days, *, mode="full", now=None):
    if mode not in RETENTION_MODES - {"full"} or days is None or not Path(directory).expanduser().is_dir():
        return ()
    if type(days) is not int or days < 1:
        raise ValueError("CSV retention must be at least one day")
    target = mirror_location(archive, directory)
    if not (target / "backup.json").is_file():
        return ()
    _, files, confirmed = _verified_segments(archive, directory)
    cutoff = (now or datetime.now(UTC)) - timedelta(days=days)
    result = []
    for segment in archive.list("segments", status="verified"):
        path = archive.path(segment["csv"])
        proven = confirmed.get(segment["id"])
        if not proven or not path.is_file():
            continue
        if proven != [segment["sha256"], segment.get("csv_sha256")]:
            continue
        if any(files.get(segment[key], [None])[0] != expected
               for key, expected in zip(("parquet", "csv"), proven, strict=True)):
            continue
        sealed = (datetime.fromisoformat(segment["sealed_at"]) if segment.get("sealed_at")
                  else max(datetime.fromisoformat(segment["last_at"]), datetime.fromtimestamp(path.stat().st_mtime, UTC)))
        if sealed <= cutoff:
            result.append(segment)
    return tuple(result)


def cleanup_staging(archive, directory, days, identifiers, *, mode="full",
                    authorized=False, check=lambda: None, now=None):
    """Revalidate one explicitly approved batch under the local writer lease."""
    if mode not in RETENTION_MODES - {"full"} or authorized is not True or not identifiers:
        raise ValueError("Explicit operator authorization is required")
    target = mirror_location(archive, directory)
    with writer_lock(archive.root), writer_lock(target), analytics() as db:
        with archive.connect() as catalog:
            if (catalog.execute("PRAGMA integrity_check").fetchone()[0] != "ok"
                    or catalog.execute("PRAGMA foreign_key_check").fetchone()):
                raise OSError("Local archive catalog failed validation")
        eligible = {item["id"]: item for item in cleanup_candidates(archive, directory, days, mode=mode, now=now)}
        if set(identifiers) - eligible.keys():
            raise ValueError("The approved set changed. Review the cleanup list again.")
        approved = []
        for identifier in dict.fromkeys(identifiers):
            check()
            segment = eligible[identifier]
            csv, parquet = (archive.path(segment[key]) for key in ("csv", "parquet"))
            manifest = archive.path(archive.metadata_path("segments", segment))
            if json.loads(manifest.read_text(encoding="utf-8")) != segment:
                raise OSError(f"Archive index and manifest differ for {identifier}")
            for key, path, expected in (("csv", csv, segment["csv_sha256"]), ("parquet", parquet, segment["sha256"])):
                if digest(path) != expected or digest(target / segment[key]) != expected:
                    raise OSError(f"Archive checksum failed for {identifier}")
            before = archive_summary(db, csv_relation(), csv)
            after = archive_summary(db, "read_parquet(?)", parquet)
            utc_bounds = tuple(utc(stamp.replace(tzinfo=UTC)) for stamp in after[1:3])
            if (before != after or before[0] != before[3] or after[0] != segment["rows"]
                    or utc_bounds != (segment["first_at"], segment["last_at"])):
                raise OSError(f"Archive content differs for {identifier}")
            approved.append((segment, csv))
        for segment, csv in approved:
            # The durable authorization also explains a missing spool after an interrupted cleanup.
            atomic_json(archive.root / "retention" / (segment["id"] + ".json"), {
                "authorized_at": utc(), "action": "remove_verified_local_staging", "target": str(target),
                "csv_sha256": segment["csv_sha256"], "parquet_sha256": segment["sha256"],
            })
            csv.unlink()
            sync_directory(csv.parent)
    return len(approved)
