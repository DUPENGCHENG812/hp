"""Sign and verify a whole-application update for an explicitly selected release."""

import argparse
import hashlib
import json
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile

from hp_atp.deployment.install import read_json
from hp_atp.deployment.package import check_package, compatible, safe_path, version_id


def build_update(application, base, publisher, signing_key, output, openssl):
    target = read_json(application / "build.json")
    if not compatible(base, target):
        raise ValueError("Base release is incompatible")
    paths, files = {}, {}
    for file in sorted(item for item in application.rglob("*") if item.is_file()):
        name = file.relative_to(application).as_posix()
        safe_path(name)
        paths[name] = file
        with file.open("rb") as stream:
            files[name] = {"size": file.stat().st_size, "sha256": hashlib.file_digest(stream, "sha256").hexdigest()}
    manifest = {"build": target, "base_builds": [version_id(base)], "files": files}
    with TemporaryDirectory(dir=output.parent) as folder:
        raw, signature = Path(folder) / "manifest.json", Path(folder) / "manifest.sig"
        candidate = Path(folder) / output.name
        raw.write_text(json.dumps(manifest, sort_keys=True, separators=(",", ":")), encoding="utf-8")
        subprocess.run([openssl, "dgst", "-sha256", "-sign", str(signing_key), "-out", str(signature), str(raw)], check=True)
        with ZipFile(candidate, "w", compression=ZIP_DEFLATED) as archive:
            archive.write(raw, raw.name)
            archive.write(signature, signature.name)
            for name, file in paths.items():
                archive.write(file, f"app/{name}")
        check_package(candidate, base, publisher)
        candidate.replace(output)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("application", type=Path)
    parser.add_argument("base", type=Path)
    parser.add_argument("publisher", type=Path)
    parser.add_argument("signing_key", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--openssl", default="openssl")
    args = parser.parse_args()
    build_update(args.application, read_json(args.base), read_json(args.publisher), args.signing_key,
                 args.output, args.openssl)


if __name__ == "__main__":
    main()
