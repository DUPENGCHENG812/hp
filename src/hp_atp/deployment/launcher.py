"""Run one installed session and apply explicitly requested maintenance after exit."""

import ctypes
import os
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from hp_atp.core.paths import installed_user_root
from hp_atp.deployment.install import Installation, read_json
from hp_atp.deployment.package import version_id
from hp_atp.deployment.user_files import check_user_schema


def health_check(directory):
    with TemporaryDirectory(prefix="thermolab-health-") as temporary:
        env = {**os.environ, "QT_QPA_PLATFORM": "offscreen", "TEMP": temporary, "TMP": temporary,
               "PYINSTALLER_RESET_ENVIRONMENT": "1"}
        try:
            return subprocess.run([str(directory / "ThermLab.exe"), "--deployment-health"],
                                  cwd=temporary, env=env, timeout=150, check=False).returncode == 0
        except (OSError, subprocess.TimeoutExpired):
            return False


def ensure_user_compatibility(current):
    user_root = installed_user_root()
    if (user_root / "hardware-observed.json").exists():
        raise ValueError("実機の安全状態を確認できません。")
    check_user_schema(user_root, current)


def run(root, args):
    installation = Installation(root)
    state = installation.state()
    installation.save_selection(state)
    token = uuid4().hex
    while True:
        current = state["current"]
        if not installation.available(current):
            ensure_user_compatibility(state["current"])
            installation.rollback(state, health_check, automatic=True)
            state = installation.state()
            current = state["current"]
        installation.request.unlink(missing_ok=True)
        env = {**os.environ, "THERMOLAB_INSTALL": str(root), "THERMOLAB_SESSION": token,
               "PYINSTALLER_RESET_ENVIRONMENT": "1"}
        with TemporaryDirectory(prefix="thermolab-startup-") as startup:
            ready = Path(startup) / "ready"
            env["THERMOLAB_READY"] = str(ready)
            result = subprocess.run([str(installation.version_path(current) / "ThermLab.exe"), *args],
                                    env=env, check=False)
            startup_failed = result.returncode == 72 or (result.returncode and not args and not ready.is_file())
        if startup_failed and state["previous"]:
            ensure_user_compatibility(state["current"])
            installation.rollback(state, health_check, automatic=True)
            state = installation.state()
            env.pop("THERMOLAB_READY", None)
            result = subprocess.run([str(installation.version_path(state["current"]) / "ThermLab.exe"), *args],
                                    env=env, check=False)
            return result.returncode
        if result.returncode or not installation.request.is_file():
            return result.returncode
        try:
            request = read_json(installation.request)
            if request["token"] != token or request["current"] != version_id(current):
                raise ValueError("Stale maintenance request")
            ensure_user_compatibility(current)
            if request["action"] == "update":
                installation.update(state, Path(request["package"]), health_check)
            elif request["action"] == "rollback":
                installation.rollback(state, health_check)
            else:
                raise ValueError("Unknown maintenance action")
        except Exception as error:
            installation.record(state, "failed", detail=str(error))
        finally:
            installation.request.unlink(missing_ok=True)
        state = installation.state()
        token = uuid4().hex


def main():
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateMutexW.restype = ctypes.c_void_p
    kernel.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_wchar_p]
    kernel.CloseHandle.argtypes = [ctypes.c_void_p]
    kernel.OpenMutexW.restype = ctypes.c_void_p
    kernel.OpenMutexW.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_wchar_p]
    handle = kernel.CreateMutexW(None, False, "ThermLab.Deployment.Session")
    already_running = ctypes.get_last_error() == 183
    try:
        if not handle or already_running:
            raise ValueError("ThermoLab は既に起動しています。")
        setup = kernel.OpenMutexW(0x00100000, False, "ThermLab.Deployment.Setup")
        if setup:
            kernel.CloseHandle(setup)
            raise ValueError("ThermoLab のインストール処理中です。")
        return run(Path(sys.executable).parent, sys.argv[1:])
    except Exception as error:
        if "--smoke-test" in sys.argv or "--archive-smoke-test" in sys.argv:
            (Path(os.environ["TEMP"]) / "thermolab-launcher-smoke-error.txt").write_text(str(error), encoding="utf-8")
        else:
            ctypes.windll.user32.MessageBoxW(None, str(error), "ThermoLab", 0x10)
        return 1
    finally:
        if handle:
            kernel.CloseHandle(handle)
