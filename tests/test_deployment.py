import hashlib
import json
import os
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace
from zipfile import ZipFile

import pytest

from hp_atp.core.config_manager import write_json
from hp_atp.core.experiment_runtime import ExperimentRuntime
from hp_atp.core.run_mode import RunMode
from hp_atp.core.runtime_thread import RuntimeThread
from hp_atp.core.state_machine import SystemState
from hp_atp.deployment.install import Installation
from hp_atp.deployment.package import check_package
from hp_atp.deployment.user_files import backup_configuration, import_runtime

BASE = {
    "software_version": "1.0.0", "git_commit": "a" * 40, "protocol": 1,
    "platform": "windows-x64", "python": "3.12.9", "lock_sha256": "e" * 64,
    "config_schema": 2, "data_schema": 1,
}
TARGET = {**BASE, "software_version": "1.0.1", "git_commit": "b" * 40}


@pytest.fixture(scope="module")
def signer(tmp_path_factory):
    openssl = shutil.which("openssl")
    if openssl is None and os.name == "nt":
        openssl = str(Path(os.environ["ProgramFiles"]) / "Git/usr/bin/openssl.exe")
    assert openssl
    root = tmp_path_factory.mktemp("test-publisher")
    key = root / "fixture.pem"
    subprocess.run([openssl, "genrsa", "-out", str(key), "2048"], capture_output=True, check=True)
    modulus = subprocess.check_output([openssl, "rsa", "-in", str(key), "-noout", "-modulus"], text=True)
    return openssl, key, {"n": modulus.strip().split("=")[1], "e": 65537}


def package(tmp_path, signer, *, target=TARGET, rogue=None, corrupt=False, unsigned=False):
    openssl, key, _ = signer
    files = {"ThermLab.exe": b"build fixture", "build.json": json.dumps(target).encode()}
    if rogue:
        files[rogue] = b"unexpected"
    manifest = {
        "build": target, "base_builds": [f"1.0.0-{'a' * 40}"],
        "files": {name: {"size": len(data), "sha256": hashlib.sha256(data).hexdigest()}
                  for name, data in files.items()},
    }
    path = tmp_path / "manifest.json"
    path.write_text(json.dumps(manifest), encoding="utf-8")
    signature = subprocess.check_output([openssl, "dgst", "-sha256", "-sign", str(key), str(path)])
    zip_path = tmp_path / "update.zip"
    with ZipFile(zip_path, "w") as archive:
        archive.write(path, "manifest.json")
        if not unsigned:
            archive.writestr("manifest.sig", signature)
        for name, data in files.items():
            archive.writestr(f"app/{name}", data[::-1] if corrupt and name == "ThermLab.exe" else data)
    return zip_path


@pytest.mark.parametrize(("options", "reason"), [
    ({"target": {**TARGET, "data_schema": 2}}, "Incompatible"),
    ({"corrupt": True}, "SHA256"),
    ({"rogue": "_internal/../../runtime/settings.json"}, "Invalid package path"),
    ({"rogue": "_internal/NUL.txt"}, "Invalid package path"),
    ({"rogue": "settings.json"}, "Unexpected package path"),
    ({"unsigned": True}, "Signed manifest"),
])
def test_reject_package(tmp_path, signer, options, reason):
    update = package(tmp_path, signer, **options)
    with pytest.raises(ValueError, match=reason):
        check_package(update, BASE, signer[2])


def test_reject_untrusted_publisher(tmp_path, signer):
    update = package(tmp_path, signer)
    with pytest.raises(ValueError, match="No trusted publisher"):
        check_package(update, BASE, None)
    other_key = {**signer[2], "n": hex(int(signer[2]["n"], 16) ^ 1)}
    with pytest.raises(ValueError, match="Invalid publisher signature"):
        check_package(update, BASE, other_key)


def test_stage_failure_retry_and_rollback(tmp_path, signer):
    root = tmp_path / "program"
    write_json(root / "factory.json", BASE)
    write_json(root / "publisher.json", signer[2])
    installation = Installation(root)
    directory = installation.version_path(BASE)
    write_json(directory / "build.json", BASE)
    (directory / "ThermLab.exe").write_bytes(b"old executable")
    data = tmp_path / "runtime" / "catalog.sqlite3"
    data.parent.mkdir()
    data.write_bytes(b"existing experiment data")
    update = package(tmp_path, signer)
    before = installation.state()
    with pytest.raises(ValueError, match="health check"):
        installation.update(before, update, lambda _: False)
    assert installation.state() == before
    installation.update(before, update, lambda _: True)
    assert installation.state()["current"] == TARGET
    with pytest.raises(ValueError, match="No compatible"):
        installation.rollback({**installation.state(), "previous": {**BASE, "data_schema": 3}}, lambda _: True)
    installation.rollback(installation.state(), lambda _: True)
    assert installation.state()["current"] == BASE
    assert data.read_bytes() == b"existing experiment data"


def idle_model():
    model = ExperimentRuntime.__new__(ExperimentRuntime)
    model.hardware_observed = model.logger_paused = False
    model.mode = SimpleNamespace(mode=RunMode.SIMULATION)
    model.automatic = None
    model.recording_error = ""
    model.session = SimpleNamespace(
        state=SystemState.IDLE, active=None, queue=[], feedback={"compressor": 0},
        config=SimpleNamespace(actuators={"compressor": object()}),
        arbiter=SimpleNamespace(valid_feedback=lambda _, value: isinstance(value, (int, float))),
    )
    model.recorder = SimpleNamespace(state="idle", files=None, archive=None, finalizing=None, archive_finalizing=None)
    return model


@pytest.mark.parametrize(("object_name", "attribute", "value"), [
    ("model", "hardware_observed", True),
    ("model", "automatic", SimpleNamespace(state="Running")),
    ("session", "state", SystemState.RUNNING),
    ("session", "active", object()),
    ("session", "queue", [object()]),
    ("session", "feedback", {}),
    ("session", "feedback", {"compressor": 10}),
    ("recorder", "finalizing", object()),
    ("recorder", "archive_finalizing", object()),
])
def test_runtime_rejects_unsafe_maintenance(object_name, attribute, value):
    model = idle_model()
    setattr(model if object_name == "model" else getattr(model, object_name), attribute, value)
    with pytest.raises(ValueError):
        model.maintenance_check()


def test_maintenance_reservation_blocks_commands():
    model = idle_model()
    model.snapshot = lambda: {"observed_at": None}
    model.step = lambda: None
    model.close = lambda: None
    runtime = RuntimeThread(model, 0.1)
    try:
        runtime.reserve_maintenance()
        for operation in ("recorder_start", "control_action", "setpoint"):
            with pytest.raises(ValueError, match="runtime_busy"):
                runtime.submit(operation)
        runtime.release_maintenance()
        runtime.invoke("maintenance_check")
    finally:
        runtime.close()


def test_legacy_import_and_backup(tmp_path):
    from hp_atp.core.config_manager import ConfigManager

    source = tmp_path / "旧 runtime"
    source.mkdir()
    ConfigManager(source / "settings.json").restore_defaults()
    for name in ("connections.json", "measurements.json", "circuits.json", "archive.json", "automatic-control.json"):
        write_json(source / name, {"fixture": name})
    destination = tmp_path / "installed" / "runtime"
    import_runtime(source, destination)
    with pytest.raises(ValueError, match="already exists"):
        import_runtime(source, destination)
    backup = backup_configuration(destination, destination.parent / "backups")
    assert {item.name: item.read_bytes() for item in backup.iterdir()} == {
        item.name: item.read_bytes() for item in source.iterdir()
    }
