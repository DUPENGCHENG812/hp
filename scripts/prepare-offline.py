"""Build the self-contained dependency archive on Windows with Python 3.12 x64."""

import argparse
import json
from pathlib import Path
import subprocess
import sys
import sysconfig
from tempfile import TemporaryDirectory
import tomllib
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile

from offline_wheels import digest, inventory

ROOT = Path(__file__).resolve().parent.parent
SOURCE_FILES = {
    "src": {".py", ".json", ".png"},
    "scripts": {".bat", ".ps1", ".py"},
    "packaging": {".iss", ".lock"},
    "tests": {".py"},
    "docs": {".md", ".png"},
}


def requirements():
    spec = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    project = spec["project"]
    extras = project["optional-dependencies"]
    return [
        *spec["build-system"]["requires"], "wheel",
        *project["dependencies"], *extras["test"], *extras["installer"],
    ]


def source_files():
    for name in ("README.md", "main.py", "launcher.py", "pyproject.toml"):
        yield ROOT / name
    for directory, suffixes in SOURCE_FILES.items():
        for path in sorted((ROOT / directory).rglob("*")):
            if path.suffix in suffixes and path.is_file() and not path.is_symlink():
                yield path


def revision_file():
    try:
        commit = subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True,
                                text=True, check=True, timeout=5).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        bundled = ROOT / "src/hp_atp/defaults/build-revision.json"
        return bundled.read_text(encoding="utf-8") if bundled.exists() else None
    return json.dumps({"commit": commit})


def prepare(output):
    output.parent.mkdir(parents=True, exist_ok=True)
    print("[1/3] Downloading locked Windows x64 wheels", flush=True)
    with TemporaryDirectory(prefix="thermolab-offline-", dir=output.parent) as work:
        staging = Path(work)
        wheelhouse = staging / "wheels"
        wheelhouse.mkdir()
        pins = staging / "requirements.txt"
        lock = ROOT / "packaging/windows-py312.lock"
        pins.write_text("\n".join(requirements()) + "\n", encoding="utf-8")
        subprocess.run([
            sys.executable, "-m", "pip", "--disable-pip-version-check", "download",
            "--only-binary=:all:", "--dest", str(wheelhouse), "--requirement", str(pins),
            "--requirement", str(lock),
        ], cwd=ROOT, check=True)
        pinned = {tuple(line.lower().replace("-", "_").split("==", 1))
                  for line in lock.read_text(encoding="utf-8").splitlines() if "==" in line}
        actual = {tuple(path.name.lower().split("-", 2)[:2]) for path in wheelhouse.glob("*.whl")}
        if pinned != actual:
            raise OSError(f"Windows dependency lock drift: {sorted(pinned ^ actual)}")
        wheels = inventory(wheelhouse)
        print(f"[2/3] Verified {len(wheels)} locked wheels; creating archive", flush=True)
        archive = staging / output.name
        with ZipFile(archive, "w", compression=ZIP_DEFLATED) as package:
            package.writestr("wheels/manifest.json", json.dumps({"lock_sha256": digest(lock), "wheels": wheels}))
            revision = revision_file()
            for path in source_files():
                if path.name != "build-revision.json":
                    package.write(path, path.relative_to(ROOT))
            if revision:
                package.writestr("src/hp_atp/defaults/build-revision.json", revision)
            for path in sorted(wheelhouse.glob("*.whl")):
                package.write(path, Path("wheels") / path.name, compress_type=ZIP_STORED)
        with ZipFile(archive) as package:
            if damaged := package.testzip():
                raise OSError(f"Archive verification failed: {damaged}")
        archive.replace(output)


def main():
    version = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=ROOT / f"dist/ThermoLab_Offline_v{version}.zip")
    args = parser.parse_args()
    if sys.version_info[:2] != (3, 12) or sysconfig.get_platform() != "win-amd64":
        parser.exit(1, "Run this script with Windows x64 Python 3.12 (py -3.12).\n")
    output = args.output.resolve()
    if output.suffix.lower() != ".zip":
        parser.error("--output must end in .zip")
    try:
        prepare(output)
    except (OSError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"Offline package build failed: {error}\n")
    print(f"[3/3] Complete: {output} ({output.stat().st_size:,} bytes)")


if __name__ == "__main__":
    main()
