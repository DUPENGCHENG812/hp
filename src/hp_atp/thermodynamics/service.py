"""A bounded, single-worker REFPROP job pipeline."""

import logging
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from functools import cache
from time import monotonic

from hp_atp.thermodynamics.config import PropertyConfig
from hp_atp.acquisition.circuit_readings import flash_points
from hp_atp.thermodynamics.cycle import analyze
from hp_atp.thermodynamics.ph_diagram import diagram_steps
from hp_atp.thermodynamics.refprop_backend import RefpropBackend

logger = logging.getLogger(__name__)


class PropertyService:
    def __init__(self, config: PropertyConfig, factory=RefpropBackend, *, diagnostics=None):
        self.factory = factory
        self.diagnostics = diagnostics
        self.executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="refprop")
        self.cancel = Event()
        self.backend = None
        self.diagram_cache = None
        self.diagram_progress = None
        self.pending = None
        self.settings_request: tuple[str, PropertyConfig] | None = None
        self.result = self.diagram = None
        self.circuit_states = ({}, None)
        self.circuit_result = None
        self.diagram_requested = False
        self._last_job = None
        self.diagram_error = ""
        self.status = "REFPROP pending"
        self.test_status = ""
        self.version: str | None = None
        self.last = float("-inf")
        self.config = config
        self.configure(config)

    @property
    def settings_pending(self) -> bool:
        return self.settings_request is not None or (
            self.pending is not None and self.pending[0] in {"config", "test"}
        )

    def configure(self, config: PropertyConfig) -> bool:
        """Apply settings once the currently running native call has completed."""
        if self.settings_pending:
            return False
        self.settings_request = ("config", config)
        if self.pending is None:
            self._submit_settings()
        return True

    def test_connection(self, config: PropertyConfig) -> bool:
        """Validate draft settings without changing the active calculation settings."""
        if self.settings_pending:
            return False
        self.test_status = "REFPROP test pending"
        self.settings_request = ("test", config)
        if self.pending is None:
            self._submit_settings()
        return True

    def _submit_settings(self) -> None:
        if self.settings_request is None:
            return
        kind, config = self.settings_request
        self.settings_request = None
        if kind == "config":
            self.config = config
            self.result = self.diagram = None
            self.circuit_states = ({}, None)
            self.circuit_result = None
            self.diagram_requested = False
            self.diagram_error = ""
            self.version = None
            self.last = float("-inf")
            self.status = "REFPROP pending"
            self.test_status = ""
            self.pending = (kind, self.executor.submit(self._connect, config))
        else:
            self.pending = (kind, self.executor.submit(self._test, config, self.config))

    def _open(self, config: PropertyConfig):
        try:
            backend = self.factory(config)
        except Exception as exc:
            logger.warning("REFPROP unavailable: %s", exc)
            return None, f"REFPROP unavailable · {exc}"
        return backend, f"REFPROP {backend.version} · {config.fluid}"

    def _connect(self, config: PropertyConfig):
        self.backend, status = self._open(config)
        self.diagram_cache = None
        self.diagram_progress = None
        return status, self.backend.version if self.backend else None

    def _test(self, draft: PropertyConfig, active: PropertyConfig):
        if self.backend is not None and draft == active:
            return f"REFPROP test · {self.backend.version} · {draft.fluid}", None
        _, test_status = self._open(draft)
        failure = None
        if self.backend is not None:
            # ctREFPROP loads the same native module for matching DLL paths. A
            # connection test can change the fluid or path in that module.
            self.backend, active_status = self._open(active)
            if self.backend is None:
                self.diagram_cache = None
                failure = active_status
        return f"REFPROP test · {test_status}", failure

    def _plot(self):
        if self.backend is None or self.diagram_cache is not None:
            return self.diagram_cache
        if self.diagram_progress is None:
            self.diagram_progress = diagram_steps(self.backend, self.cancel)
        for _ in range(16):
            try:
                next(self.diagram_progress)
            except StopIteration as end:
                self.diagram_cache = end.value
                self.diagram_progress = None
                return end.value
        return None

    def _analyze(self, readings, running, approach, flash):
        result = analyze(readings, self.backend, running, approach, flash_state=flash)
        failures = {point.reason for point in result.points.values()
                    if point.reason and point.reason.startswith("REFPROP ") and point.reason != "REFPROP unavailable"}
        for message in sorted(failures):
            logger.warning("%s", message)
        return result

    def _analyze_all(self, readings, running, approach, circuit):
        # Share exact native inputs within this worker job only. Results keep
        # each consumer's own timestamp, validity, and running-state semantics.
        flash = cache(self.backend.flash) if self.backend is not None else None
        legacy = self._analyze(readings, running, approach, flash)
        if circuit is None:
            return legacy, ({}, None), None
        token, definitions, frame, roles, measured_running, *options = circuit
        points = flash_points(definitions, frame, self.backend, flash_state=flash,
                              max_skew=options[0] if options else None)
        cycle = legacy if running == measured_running and readings == roles else self._analyze(
            roles, measured_running, approach, flash)
        return legacy, (points, token), (cycle, token, roles)

    def update(self, readings, running, want_diagram, circuit=None):
        now = monotonic()
        if self.pending:
            kind, future = self.pending
            if not future.done():
                return
            self._last_job = kind
            self.pending = None
            try:
                value = future.result()
            except Exception as exc:
                logger.exception("REFPROP worker job failed (%s)", kind)
                if kind == "diagram":
                    self.diagram_error = f"REFPROP P-h unavailable · {exc}"
                else:
                    self.status = "REFPROP job failed"
                    self.result = self.circuit_result = None
                    self.circuit_states = ({}, None)
            else:
                if kind == "config":
                    self.status, self.version = value
                elif kind == "cycle":
                    self.result, self.circuit_states, self.circuit_result = value
                elif kind == "diagram":
                    self.diagram = value
                elif kind == "test":
                    self.test_status, active_failure = value
                    if active_failure is not None:
                        self.status = active_failure
                        self.version = None
                        self.result = self.diagram = None
        if self.settings_request is not None:
            self._submit_settings()
        elif (want_diagram and self.version is not None and self.diagram is None and not self.diagram_error
              and self.last != float("-inf")
              and (self._last_job != "diagram" or now - self.last < self.config.period_s)):
            # Interleave bounded chart slices with due live calculations on the same DLL worker.
            self.diagram_requested = True
            self.pending = ("diagram", self.executor.submit(self._plot))
        elif now - self.last >= self.config.period_s:
            self.last = now
            args = (dict(readings), running, self.config.approach, circuit)
            if self.diagnostics is not None and self.diagnostics.enabled:
                future = self.executor.submit(self.diagnostics.measure, "refprop", self._analyze_all, *args)
            else:
                future = self.executor.submit(self._analyze_all, *args)
            self.pending = ("cycle", future)

    def close(self):
        self.cancel.set()
        self.executor.shutdown(wait=True, cancel_futures=True)
