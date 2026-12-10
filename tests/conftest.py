"""Shared test environment for headless Qt and deterministic runs."""

import os

# Qt must select the platform plugin before any widget is created.
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
