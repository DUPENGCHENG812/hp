"""Record the installed build identity, with a Git fallback for source checkouts."""

import json
import re
import subprocess
from importlib.metadata import PackageNotFoundError, version
from importlib.resources import files
from pathlib import Path


def build_identity():
    try:
        software = version("hp-atp")
    except PackageNotFoundError:
        software = "source"
    commit = None
    stamp = {}
    try:
        commit = files("hp_atp").joinpath("defaults/build-revision.json").read_text(encoding="utf-8")
        stamp = json.loads(commit)
        commit = stamp.get("git_commit", stamp.get("commit"))
    except (OSError, ValueError, KeyError, TypeError):
        checkout = Path(__file__).resolve().parents[3]
        if (checkout / ".git").exists():
            try:
                commit = subprocess.run(["git", "-C", str(checkout), "rev-parse", "HEAD"], capture_output=True,
                                        text=True, check=True, timeout=1).stdout.strip()
            except (OSError, subprocess.SubprocessError):
                pass
    return {**stamp, "software_version": stamp.get("software_version", software),
            "git_commit": commit if isinstance(commit, str) and re.fullmatch("[0-9a-f]{40}", commit) else None}
