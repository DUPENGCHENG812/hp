"""Validate and stage whole application directories from signed offline ZIPs."""

import hashlib
import json
import re
import stat
from pathlib import Path
from zipfile import ZipFile

VERSION = re.compile(r"(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)")
SHA = re.compile(r"[0-9a-f]{64}")
COMMIT = re.compile(r"[0-9a-f]{40}")
COMPATIBILITY = ("protocol", "platform", "python", "lock_sha256", "config_schema", "data_schema")
METADATA_LIMIT = 8 * 1024**2
PAYLOAD_LIMIT = 4 * 1024**3
RSA_SHA256_IDENTIFIER = bytes.fromhex("3031300d060960864801650304020105000420")
DEVICE_NAME = re.compile(r"(CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|COM[0-9¹²³]|LPT[0-9¹²³])", re.IGNORECASE)


def version_id(build):
    version, commit = build["software_version"], build["git_commit"]
    if not VERSION.fullmatch(version) or not COMMIT.fullmatch(commit):
        raise ValueError("Invalid build identity")
    return f"{version}-{commit}"


def compatible(current, target):
    version_id(current)
    version_id(target)
    return all(key in current and key in target and current[key] == target[key] for key in COMPATIBILITY)


def safe_path(name):
    if not isinstance(name, str) or len(name) > 240:
        raise ValueError("Invalid package path")
    parts = name.split("/")
    for part in parts:
        if (not part or part.endswith((".", " "))
                or any(ord(character) < 32 or character in '<>:"\\|?*' for character in part)
                or DEVICE_NAME.fullmatch(part.split(".")[0].rstrip(" "))):
            raise ValueError(f"Invalid package path: {name}")
    if name not in ("ThermLab.exe", "build.json") and not name.startswith("_internal/"):
        raise ValueError(f"Unexpected package path: {name}")
    return parts


def verify_signature(manifest, signature, publisher):
    """Verify RSASSA-PKCS1-v1_5 SHA-256 against an installer-pinned public key."""
    if publisher is None:
        raise ValueError("No trusted publisher is configured. Use a full installer.")
    modulus, exponent = int(publisher["n"], 16), publisher["e"]
    size = (modulus.bit_length() + 7) // 8
    if not 2048 <= modulus.bit_length() <= 4096 or exponent != 65537:
        raise ValueError("Invalid trusted publisher key")
    if len(signature) != size or int.from_bytes(signature) >= modulus:
        raise ValueError("Invalid publisher signature")
    digest = RSA_SHA256_IDENTIFIER + hashlib.sha256(manifest).digest()
    expected = b"\x00\x01" + b"\xff" * (size - len(digest) - 3) + b"\x00" + digest
    actual = pow(int.from_bytes(signature), exponent, modulus).to_bytes(size, "big")
    if actual != expected:
        raise ValueError("Invalid publisher signature")


def _read(package, name, limit):
    info = package.getinfo(name)
    if info.file_size > limit:
        raise ValueError(f"Oversized metadata: {name}")
    return package.read(info)


def check_package(path: Path, current, publisher, destination: Path | None = None):
    with ZipFile(path) as package:
        names = package.namelist()
        if len(names) != len(set(name.casefold() for name in names)):
            raise ValueError("Duplicate ZIP path")
        if "manifest.json" not in names or "manifest.sig" not in names:
            raise ValueError("Signed manifest is required")
        raw = _read(package, "manifest.json", METADATA_LIMIT)
        verify_signature(raw, _read(package, "manifest.sig", 512), publisher)
        manifest = json.loads(raw)
        target, entries = manifest["build"], manifest["files"]
        if not compatible(current, target) or version_id(current) not in manifest["base_builds"]:
            raise ValueError("Incompatible update. Use a full installer.")
        if tuple(map(int, target["software_version"].split("."))) <= tuple(map(int, current["software_version"].split("."))):
            raise ValueError("Target version must be newer")
        if not {"ThermLab.exe", "build.json"} <= entries.keys():
            raise ValueError("Incomplete application directory")
        if set(names) != {"manifest.json", "manifest.sig"} | {f"app/{name}" for name in entries}:
            raise ValueError("ZIP contents differ from signed manifest")
        total = 0
        for name, entry in entries.items():
            parts = safe_path(name)
            info = package.getinfo(f"app/{name}")
            size, digest = entry["size"], entry["sha256"]
            if (type(size) is not int or size < 0 or info.file_size != size or not SHA.fullmatch(digest)
                    or stat.S_IFMT(info.external_attr >> 16) not in (0, stat.S_IFREG)):
                raise ValueError(f"Invalid file metadata: {name}")
            total += size
            if total > PAYLOAD_LIMIT:
                raise ValueError("Application directory is too large")
            if name == "build.json" and json.loads(_read(package, info.filename, METADATA_LIMIT)) != target:
                raise ValueError("Build metadata differs from signed manifest")
            output = destination.joinpath(*parts) if destination else None
            if output:
                output.parent.mkdir(parents=True, exist_ok=True)
            if output:
                sha = hashlib.sha256()
                with package.open(info) as source, output.open("xb") as dest:
                    while chunk := source.read(1024**2):
                        dest.write(chunk)
                        sha.update(chunk)
                checksum = sha.hexdigest()
            else:
                with package.open(info) as source:
                    checksum = hashlib.file_digest(source, "sha256").hexdigest()
            if checksum != digest:
                raise ValueError(f"SHA256 mismatch: {name}")
        return target
