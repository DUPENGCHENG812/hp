"""Manage private program versions and an atomically replaced selection record."""

import json
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory

from hp_atp.core.config_manager import write_json
from hp_atp.deployment.package import check_package, compatible, version_id


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def history_entry(action, build=None, detail=""):
    return {"at": datetime.now(UTC).isoformat(), "action": action,
            "version": build["software_version"] if build else None, "detail": detail}


class Installation:
    def __init__(self, root: Path):
        self.root = root
        self.factory = read_json(root / "factory.json")
        self.versions = root / "app" / "versions"
        self.pointer = root / "app" / "current.json"
        self.request = root / "app" / "request.json"

    def version_path(self, build):
        version, commit = version_id(build).rsplit("-", 1)
        return self.versions / f"{version}-{commit[:12]}"

    def state(self):
        factory = version_id(self.factory)
        try:
            previous = read_json(self.pointer)
        except FileNotFoundError:
            return {"factory": factory, "current": self.factory, "previous": None, "history": []}
        if previous["factory"] != factory:
            old = previous["current"]
            rollback = old if compatible(self.factory, old) and self.available(old) else None
            return {"factory": factory, "current": self.factory, "previous": rollback,
                    "history": [*previous["history"], history_entry("full install", self.factory)]}
        if version_id(previous["current"]) == factory:
            previous["current"] = self.factory
        return previous

    def available(self, build):
        directory = self.version_path(build)
        try:
            return read_json(directory / "build.json") == build and (directory / "ThermLab.exe").is_file()
        except (OSError, ValueError):
            return False

    def publisher(self):
        path = self.root / "publisher.json"
        return read_json(path) if path.is_file() else None

    def record(self, state, action, target=None, detail=""):
        new_state = {**state, "history": [*state["history"], history_entry(action, target, detail)]}
        if target:
            previous = None if action == "startup recovery" else state["current"]
            new_state.update(current=target, previous=previous)
        write_json(self.pointer, new_state)

    def save_selection(self, state):
        if not self.pointer.exists():
            state["history"] = [*state["history"], history_entry("full install", state["current"])]
        write_json(self.pointer, state)

    def rollback_target(self, state):
        previous = state["previous"]
        if not previous or not compatible(state["current"], previous) or not self.available(previous):
            raise ValueError("No compatible previous program version is available")
        return previous

    def update(self, state, package, health_check):
        self.versions.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(prefix=".staging-", dir=self.versions) as staging:
            application = Path(staging) / "application"
            target = check_package(package, state["current"], self.publisher(), application)
            destination = self.version_path(target)
            if destination.exists():
                # An interrupted transaction may have already staged this immutable version.
                if not self.available(target) or not matching_trees(application, destination):
                    raise ValueError("Existing version differs from signed package")
            else:
                application.rename(destination)
            if not health_check(destination):
                raise ValueError("New application failed its offline health check")
            self.record(state, "update", target)

    def rollback(self, state, health_check, *, automatic=False):
        previous = self.rollback_target(state)
        if not health_check(self.version_path(previous)):
            raise ValueError("Previous application failed its offline health check")
        self.record(state, "startup recovery" if automatic else "rollback", previous)


def matching_trees(left, right):
    import filecmp

    relative = {file.relative_to(left) for file in left.rglob("*") if file.is_file()}
    actual = {file.relative_to(right) for file in right.rglob("*") if file.is_file()}
    return relative == actual and all(filecmp.cmp(left / file, right / file, shallow=False) for file in relative)
