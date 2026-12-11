"""Check the developer bundle's wheel inventory without contacting a package index."""

import hashlib
import json
import sys
from pathlib import Path


def inventory(directory):
    return {file.name: {"size": file.stat().st_size, "sha256": digest(file)}
            for file in sorted(directory.glob("*.whl"))}


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def verify(root):
    directory = root / "wheels"
    stamp = directory / "manifest.json"
    if not stamp.is_file():
        raise ValueError("Wheel manifest missing. Extract the complete ThermoLab_Offline release ZIP or rebuild it.")
    expected = json.loads(stamp.read_text(encoding="utf-8"))
    lock = root / "packaging/windows-py312.lock"
    if digest(lock) != expected["lock_sha256"] or not expected["wheels"] or inventory(directory) != expected["wheels"]:
        raise ValueError("Wheel inventory is missing, damaged, or mismatched. Re-extract the complete release ZIP.")
    return len(expected["wheels"])


if __name__ == "__main__":
    try:
        count = verify(Path(sys.argv[1]))
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise SystemExit(f"Offline dependency verification failed: {error}") from error
    print(f"Verified {count} offline wheels.")
