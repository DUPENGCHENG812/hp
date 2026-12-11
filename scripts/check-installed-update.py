"""Exercise the real staged binaries through the updater on the Windows runner."""

import os
import runpy
import shutil
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from hp_atp.core.config_manager import write_json
from hp_atp.deployment.install import Installation
from hp_atp.deployment.launcher import health_check
from hp_atp.deployment.user_files import check_user_schema


def capture(installation, stage, package=None):
    if os.environ.get("THERMOLAB_SMOKE_SCREENSHOTS"):
        env = {**os.environ, "THERMOLAB_SMOKE_STAGE": stage}
        if package is not None:
            env["THERMOLAB_SMOKE_PACKAGE"] = str(package)
        subprocess.run([str(installation.root / "Launcher.exe"), "--smoke-test"], env=env, check=True)


def verify(installation, package, user_root):
    before = installation.state()["current"]
    check_user_schema(user_root, before)
    capture(installation, "compatibility", package)
    if os.environ.get("THERMOLAB_SMOKE_SCREENSHOTS"):
        try:
            installation.update(installation.state(), package, lambda _: False)
        except ValueError as error:
            installation.record(installation.state(), "failed", detail=str(error))
        else:
            raise SystemExit("Expected the simulated health check to fail")
        capture(installation, "update-failure")
    installation.update(installation.state(), package, health_check)
    if installation.state()["current"] == before:
        raise SystemExit("Update did not switch the current version")
    if os.environ.get("THERMOLAB_SMOKE_SCREENSHOTS"):
        capture(installation, "update-success")
    else:
        subprocess.run([str(installation.root / "Launcher.exe"), "--smoke-test"], check=True)
    installation.rollback(installation.state(), health_check)
    if installation.state()["current"] != before:
        raise SystemExit("Rollback did not restore the base program")
    capture(installation, "rollback")


def verify_fixture(installation, user_root, openssl):
    """Install a disposable synthetic base that runs the same Windows binary."""
    build_update = runpy.run_path(str(Path(__file__).with_name("build-update.py")))["build_update"]
    target = installation.factory
    base = {**target, "software_version": "0.0.0", "git_commit": "0" * 40}
    target_path = installation.version_path(target)
    with TemporaryDirectory(prefix="thermolab-update-fixture-") as folder:
        folder = Path(folder)
        key = folder / "test-publisher.pem"
        subprocess.run([openssl, "genrsa", "-out", str(key), "2048"], check=True)
        modulus = subprocess.check_output([openssl, "rsa", "-in", str(key), "-noout", "-modulus"], text=True)
        publisher = {"n": modulus.strip().split("=")[1], "e": 65537}
        package = folder / "signed-fixture.zip"
        build_update(target_path, base, publisher, key, package, openssl)
        print(f"Signed simulation update fixture: {package.stat().st_size} bytes.", flush=True)
        shutil.move(target_path, installation.version_path(base))
        write_json(installation.version_path(base) / "build.json", base)
        write_json(installation.root / "factory.json", base)
        write_json(installation.root / "publisher.json", publisher)
        verify(Installation(installation.root), package, user_root)


if __name__ == "__main__":
    installed = Installation(Path(sys.argv[1]))
    user_root = Path(sys.argv[2])
    if sys.argv[3] == "--fixture":
        verify_fixture(installed, user_root, sys.argv[4])
    else:
        verify(installed, Path(sys.argv[3]), user_root)
