"""Generate release metadata from the checkout and the actual build interpreter."""

import hashlib
import json
import platform
import subprocess
import sys
import tomllib
from datetime import UTC, datetime
from pathlib import Path


def main():
    output = Path(sys.argv[1])
    version = tomllib.loads(Path("pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]
    try:
        commit = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True, stderr=subprocess.DEVNULL).strip()
    except (OSError, subprocess.CalledProcessError):
        commit = json.loads(Path("src/hp_atp/defaults/build-revision.json").read_text(encoding="utf-8"))["commit"]
    lock = Path("packaging/windows-py312.lock").read_bytes()
    stamp = {
        "software_version": version,
        "git_commit": commit,
        "built_at": datetime.now(UTC).isoformat(),
        "python": platform.python_version(),
        "platform": "windows-x64",
        "lock_sha256": hashlib.sha256(lock).hexdigest(),
        "config_schema": 2,
        "data_schema": 1,
        "protocol": 1,
    }
    publisher_path = Path("packaging/publisher.json")
    if publisher_path.exists():
        publisher = json.loads(publisher_path.read_text(encoding="utf-8-sig"))
        public_key = json.dumps(publisher, sort_keys=True, separators=(",", ":")).encode("utf-8")
        stamp["publisher_sha256"] = hashlib.sha256(public_key).hexdigest()
    output.write_text(json.dumps(stamp), encoding="utf-8")


if __name__ == "__main__":
    main()
