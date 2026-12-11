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
    commit = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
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
    output.write_text(json.dumps(stamp), encoding="utf-8")


if __name__ == "__main__":
    main()
