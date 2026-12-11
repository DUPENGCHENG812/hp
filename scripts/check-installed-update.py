"""Exercise the real staged binaries through the updater on the Windows runner."""

import sys
from pathlib import Path

from hp_atp.deployment.install import Installation
from hp_atp.deployment.launcher import health_check


if __name__ == "__main__":
    installation = Installation(Path(sys.argv[1]))
    before = installation.state()["current"]
    installation.update(installation.state(), Path(sys.argv[2]), health_check)
    if installation.state()["current"] == before:
        raise SystemExit("Update did not switch the current version")
    installation.rollback(installation.state(), health_check)
    if installation.state()["current"] != before:
        raise SystemExit("Rollback did not restore the base program")
