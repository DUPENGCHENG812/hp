"""Own the experiment pipeline without access to desktop widgets."""

from datetime import UTC, datetime, timedelta
import logging
from math import isfinite
from types import MappingProxyType
from uuid import uuid4

from hp_atp.acquisition.monitor import monitor_values
from hp_atp.acquisition.runtime import simulation_frame
from hp_atp.acquisition.stability import StabilityMonitor
from hp_atp.communication.devices import DeviceSnapshot, LinkState
from hp_atp.core.automatic_control import AutomaticControl, Feedback
from hp_atp.core.control_inputs import control_values
from hp_atp.core.control_runtime import advance_controller
from hp_atp.core.protection import REQUIRED_UNITS, circuit_protection, execute_protection_stop
from hp_atp.core.protection_test import ProtectionTest
from hp_atp.core.run_mode import RunMode, RunModeManager
from hp_atp.core.state_machine import SystemState
from hp_atp.acquisition.processing import CircuitPresenter

log = logging.getLogger(__name__)
ACTIVE = {SystemState.RUNNING, SystemState.STOPPING}


def frozen(values):
    return MappingProxyType(dict(values))


class ExperimentRuntime:
    def __init__(self, session, recorder, properties, readings, logger, diagnostics, stability, tr):
        self.session, self.recorder, self.properties = session, recorder, properties
        self.readings, self.logger, self.diagnostics = readings, logger, diagnostics
        self.presenter = CircuitPresenter(readings, tr)
        self.stability = StabilityMonitor(stability)
        self.mode = RunModeManager()
        self.previous_mode = RunMode.SIMULATION
        self.control_mode = "manual"
        self.automatic = self.test_automatic = None
        self.test = self.test_id = None
        self.test_sh = ""
        self.logger_paused = False
        self.diagram = None
        self.want_diagram = False
        self.airflow = {}
        self.monitor = {}
        self.catalog = {}
        self.monitor_alarms = {}
        self.circuit_alarms = ()
        self.control_status = {}
        self.last_control_event = None
        self.recording_error = ""
        self.closed_recording = False
        self.result_cutoff = datetime.min.replace(tzinfo=UTC)
        self.last_state = session.state
        self.was_connected = session.connected
        self.sequence = 0
        self.epoch = 0
        self.last_protection_tick = self.last_control_tick = None
        self.stale_points = set()

    def configure(self, diagram, catalog, *, reset_logger=True):
        self.diagram, self.catalog = diagram, catalog
        self.presenter.set_diagram(diagram)
        if reset_logger:
            self.logger.configure(diagram)
        self.monitor_alarms = {}
        self.stability.reset()
        self.result_cutoff = datetime.now(UTC)

    def set_options(self, want_diagram, airflow, control_mode, stability):
        self.want_diagram = want_diagram
        self.airflow = airflow
        self.control_mode = control_mode
        if stability != self.stability.settings:
            self.stability = StabilityMonitor(stability)

    def switch(self, mode):
        mode = RunMode(mode)
        if mode == self.mode.mode:
            return
        self.previous_mode = self.mode.mode
        self.mode.switch(mode, stop_recording=lambda: self.recorder.stop(background=True),
                         disconnect=self.disconnect, clear=self.clear)
        self.session.safety.mode = mode
        self.session.safety.monitor_stop = False
        self.session.safety.mapped_inputs = {}
        self.test = ProtectionTest(self.session.config, self.test_path) if mode == RunMode.TEST else None
        self.test_id = uuid4() if self.test is not None else None

    def clear(self):
        self.epoch += 1
        self.logger.cancel()
        for source in ("board", "meter"):
            self.readings.clear_source(source)
        self.presenter.set_diagram(None)
        self.presenter.set_diagram(self.diagram)
        self.monitor = {}
        self.monitor_alarms = {}
        self.circuit_alarms = ()
        self.control_status = {}
        self.automatic = self.test_automatic = None
        self.test_sh = ""
        self.stability.reset()
        self.result_cutoff = datetime.now(UTC)

    def disconnect(self):
        if self.session.connected:
            self.session.disconnect()
        if self.automatic and self.automatic.state != "Fault":
            self.automatic = None

    def toggle(self):
        if self.mode.mode != RunMode.SIMULATION:
            return
        if not self.session.connected:
            self.session.connect()
            self.step()
        else:
            self.disconnect()
            self.epoch += 1
            if self.recorder.monitor_channels is None:
                self.recorder.capture(self.session)
                self.recorder.stop(background=True)

    def configure_controls(self, settings):
        for controller in (self.automatic, self.test_automatic):
            if controller and any(not cfg.lower <= controller.outputs.get(key, cfg.lower) <= cfg.upper
                                  for key, cfg in settings.loops.items()):
                raise ValueError("New bounds exclude the current output")
        self.session.safety.settings = settings
        for controller in (self.automatic, self.test_automatic):
            if controller:
                controller.startup, controller.loops = settings.startup, settings.loops
                if controller.state == "Running FB":
                    controller.feedback = {
                        key: Feedback(cfg, controller.outputs[key], controller.feedback[key].measurement,
                                      self.session.client.clock())
                        for key, cfg in settings.loops.items()
                    }

    def control_action(self, key, mode=None):
        session = self.session
        if self.mode.mode != RunMode.SIMULATION:
            raise ValueError("start_unavailable")
        if mode is not None:
            self.control_mode = mode
        if key == "start":
            if session.safety.monitor_stop:
                raise ValueError("start_unavailable")
            if self.control_mode == "automatic":
                settings = session.safety.settings
                values, decision = self.decision(self.presenter.model.roles, datetime.now(UTC))
                if (not settings or (self.automatic and self.automatic.state != "Standby")
                        or decision.level in ("stop", "limit") or "sa_temperature" not in values
                        or not self.diagram.control_inputs["sh"]):
                    raise ValueError("start_unavailable")
                initial = {actuator: cfg.lower for actuator, cfg in settings.loops.items()}
                session.start(initial=initial)
                self.automatic = AutomaticControl(settings.startup, settings.loops)
                self.automatic.start(session.client.clock(), initial)
            else:
                session.start()
        elif key == "stop":
            if session.state in ACTIVE:
                session.stop()
            if self.automatic:
                self.automatic.stop()
        elif key == "estop":
            session.emergency_stop()
        elif key == "reset":
            if self.automatic and self.automatic.state == "Fault":
                _, decision = self.decision(self.presenter.model.roles, datetime.now(UTC))
                if decision.level not in ("clear", "warning") or self.monitor_alarms:
                    raise ValueError("start_unavailable")
                session.reset()
                self.automatic.reset(True)
            else:
                session.reset()
        else:
            raise ValueError("start_unavailable")

    def emergency_stop(self):
        self.control_action("estop")

    def stop_control(self):
        self.control_action("stop")

    def setpoint(self, actuator, value):
        if self.mode.mode != RunMode.SIMULATION or self.control_mode != "manual":
            raise ValueError("start_unavailable")
        return self.session.submit(actuator, value)

    def inject(self, fault):
        if self.mode.mode == RunMode.SIMULATION:
            self.session.inject(fault)

    def recorder_start(self, metadata, **kwargs):
        if self.mode.mode == RunMode.TEST or kwargs.get("origin") != self.mode.mode.value.upper():
            raise ValueError("recording")
        self.recording_error = ""
        return self.recorder.start(metadata, self.session, **kwargs)

    def recorder_pause(self):
        self.recorder.pause(self.session)

    def recorder_stop(self):
        self.recorder.stop(background=True)

    def property_configure(self, config, *, test=False):
        if self.recorder.state != "idle":
            return False
        return self.properties.test_connection(config) if test else self.properties.configure(config)

    def debug_logger(self, active):
        self.logger_paused = active
        self.logger.cancel()

    def debug_sample(self, address, value, unit, stamp, lifetime, error=None):
        if not self.logger_paused or self.mode.mode == RunMode.TEST:
            return
        if error:
            self.readings.clear_device_value("logger", "", address, error)
        else:
            self.readings.set_device_value("logger", "", address, value, unit, stamp, lifetime)

    def test_input(self, operation, *values):
        if self.test is None:
            return
        if operation == "link":
            self.test.link_fault = values[0]
        elif operation == "sh":
            self.test_sh = values[0]
        elif operation == "start_control":
            settings = self.session.safety.settings
            if not settings or (self.test_automatic and self.test_automatic.state != "Standby"):
                raise ValueError("Configure automatic control or reset the test controller")
            self.test_automatic = AutomaticControl(settings.startup, settings.loops)
            self.test_automatic.start(self.session.client.clock(), {key: cfg.lower for key, cfg in settings.loops.items()})
        elif operation == "stop_control":
            if self.test_automatic and self.test_automatic.state not in ("Standby", "Fault"):
                self.test_automatic.stop()
            elif self.test.active or self.monitor_alarms or self.control_status.get("protection") in ("stop", "limit"):
                raise ValueError("Protection conditions remain active")
            else:
                self.test_automatic = None
                self.control_status = {}
        else:
            getattr(self.test, operation)(*values)

    def decision(self, roles, now):
        session = self.session
        values = control_values(roles, now, session.config.stale_after_s, self.mode.mode)
        healthy = all(key in values for key in REQUIRED_UNITS)
        healthy = healthy and (not self.test.active if self.test else session.measurements_fresh)
        decision = session.safety.evaluate(roles, values, healthy=healthy,
                                           monitor_stop=bool(self.monitor_alarms) if self.test else None)
        return values, decision

    def update_control(self, roles, cycle, now):
        session, test = self.session, self.test
        settings = session.safety.settings
        if not settings or self.diagram is None:
            return
        controller = self.test_automatic if test else self.automatic
        values, decision = self.decision(roles, now)
        inputs = {"compressor": values["sa_temperature"]} if "sa_temperature" in values else {}
        sh_key = self.diagram.control_inputs["sh"]
        if sh_key == "metric:sh":
            if cycle and cycle.timestamp and 0 <= (now - cycle.timestamp).total_seconds() < session.config.stale_after_s:
                if cycle.metrics["sh"].value is not None:
                    inputs["eev"] = cycle.metrics["sh"].value
        elif (point := self.presenter.frame.get(sh_key)) is not None:
            sh = control_values({"sh": point}, now, session.config.stale_after_s, self.mode.mode)
            if "sh" in sh:
                inputs["eev"] = sh["sh"]
        if test and self.test_sh.strip():
            inputs.pop("eev", None)
            try:
                sh_value = float(self.test_sh)
                if isfinite(sh_value):
                    inputs["eev"] = sh_value
            except ValueError:
                pass
        if self.diagnostics.enabled and controller and controller.state == "Running FB":
            tick = session.client.clock()
            self.diagnostics.increment("overruns", sum(
                tick - loop.last > loop.config.period + session.config.sample_ms / 1000
                for loop in controller.feedback.values()))
        mode = "TEST" if test else self.control_mode
        self.control_status = advance_controller(session, controller, settings, decision, inputs, mode, test)
        event = tuple(self.control_status[key] for key in ("mode", "state", "protection", "reason"))
        if event != self.last_control_event:
            log.info("Control %s at %s: %s", event, now.isoformat(), values)
            self.last_control_event = event

    def evaluate_rules(self, now):
        test, previous = self.test, self.monitor_alarms
        active = {}
        for rule in self.diagram.analysis.monitor_limits if self.diagram else ():
            sample = self.monitor.get(rule.key)
            if sample is None or not rule.exceeded(sample.value):
                continue
            name = self.catalog.get(rule.key, rule.key)
            active[rule.key] = name
            if rule.key not in previous:
                if test:
                    stop = rule.action == "stop"
                    if stop:
                        execute_protection_stop(test)
                    test.record(now, "monitor:" + name, True, "test_stop_command" if stop else "alarm",
                                "test_stop_simulated" if stop else "alarm",
                                condition=f"{rule.lower} / {rule.upper} {sample.unit}")
                else:
                    log.warning("Monitor limit %s: %s %s (%s)", name, sample.value, sample.unit, rule.action)
        if test:
            for key in previous.keys() - active.keys():
                test.record(now, "monitor:" + previous[key], False, "", "", condition="")
        else:
            stop = any(rule.action == "stop" and rule.key in active
                       for rule in self.diagram.analysis.monitor_limits) if self.diagram else False
            self.session.safety.monitor_stop = stop
            if stop and self.session.state in ACTIVE:
                self.session.protection_stop("monitor_threshold")
        self.monitor_alarms = active

    def step(self):
        self.diagnostics.sample_started()
        self.diagnostics.measure("sample", self._step)

    def _step(self):
        session, mode, test = self.session, self.mode.mode, self.test
        hardware = mode == RunMode.HARDWARE or (test and self.previous_mode == RunMode.HARDWARE)
        if hardware and not self.logger_paused:
            self.logger.poll()
        if not test:
            self.diagnostics.measure("acquisition", session.tick, dispatch=False)
        self.closed_recording = False
        if self.was_connected and not session.connected and self.recorder.files and self.recorder.monitor_channels is None:
            try:
                self.recorder.capture(session)
                self.recorder.stop(background=True)
                self.closed_recording = True
            except OSError as exc:
                self.record_error(exc)
        self.was_connected = session.connected
        now = datetime.now(UTC)
        if not session.measurements_fresh:
            self.result_cutoff = now
        elif session.state != self.last_state:
            self.result_cutoff = max(point.timestamp for point in session.measurements.values())
        self.last_state = session.state
        model = self.presenter.update(session=session, property_service=self.properties, want_diagram=self.want_diagram,
                                      now=now, overrides=test.inputs if test else None,
                                      test_generation=(self.test_id, test.generation) if test else None,
                                      simulation=mode == RunMode.SIMULATION, simulated=simulation_frame(session, mode),
                                      airflow_formulas=self.airflow, max_skew=session.config.stale_after_s)
        if mode == RunMode.SIMULATION:
            result = self.properties.result
            stamp = result.timestamp if result else None
            valid_roles = all(point.valid for point in model.roles.values())
            model.cycle = (result if session.measurements_fresh and valid_roles and stamp and stamp >= self.result_cutoff
                           and now - stamp <= timedelta(seconds=max(3., self.properties.config.period_s * 2)) else None)
        self.monitor = monitor_values(self.diagram, model, self.readings)
        self.diagnostics.measure("protection", self.evaluate_rules, now)
        if self.diagnostics.enabled:
            tick = session.client.clock()
            if self.last_protection_tick is not None:
                self.diagnostics.add("protection_period", (tick - self.last_protection_tick) * 1000)
            self.last_protection_tick = tick
            stale = {key for key, value in model.frame.items() if value.invalid_reason == "stale"}
            if session.connected and not session.measurements_fresh:
                stale.add("simulation frame")
            self.diagnostics.increment("stale", len(stale - self.stale_points))
            self.stale_points = stale
        stability = self.stability.update(self.monitor.get(self.stability.settings.key), now.timestamp())
        if test:
            test.sample(model.roles, model.frame, now)
            self.update_control(model.roles, model.cycle, now)
        else:
            if mode == RunMode.SIMULATION:
                session.safety.mapped_inputs = model.roles
                if self.diagnostics.enabled:
                    tick = session.client.clock()
                    if self.last_control_tick is not None:
                        self.diagnostics.add("control_period", (tick - self.last_control_tick) * 1000)
                    self.last_control_tick = tick
                self.diagnostics.measure("control", self.update_control, model.roles, model.cycle, now)
                self.diagnostics.measure("dispatch", session.dispatch_commands)
            elif self.diagram and self.diagram.control_inputs:
                self.circuit_alarms = tuple(key for key, active in
                    circuit_protection(session.config, model.roles, model.frame, now).items() if active)
            try:
                self.recorder.capture_frame(session, model.frame, self.monitor, self.control_status, now,
                                            stability=stability if self.stability.settings.key else None, cycle=model.cycle)
            except OSError as exc:
                self.record_error(exc)
        self.sequence += 1
        self.observed_at = now

    def record_error(self, error):
        self.recording_error = str(error)
        log.error("Recording stopped: %s", error)
        try:
            self.recorder.stop(background=True)
        except OSError:
            log.exception("Recording close failed")

    def fail(self, error):
        log.exception("Experiment runtime step failed", exc_info=error)
        if self.mode.mode == RunMode.SIMULATION and self.session.state in ACTIVE:
            self.session.protection_stop("control_exception")

    def close(self):
        self.disconnect()
        self.logger.cancel()
        try:
            self.recorder.stop()
        except OSError as exc:
            self.record_error(exc)
        self.properties.close()

    def snapshot(self):
        session, r, prop, model, test = self.session, self.recorder, self.properties, self.presenter.model, self.test
        connected = session.connected
        link = LinkState.DISCONNECTED if not connected else (
            LinkState.RECEIVING if session.measurements_fresh else LinkState.CONNECTED)
        self.logger.manager.publish("simulation", DeviceSnapshot(link, self.sequence))
        record_path = r.files.directory if r.files else r.finalizing[0] if r.finalizing else None
        return frozen({
            "mode": self.mode.mode, "sequence": self.sequence, "epoch": self.epoch,
            "observed_at": getattr(self, "observed_at", None),
            "session": frozen({"state": session.state, "connected": connected, "alarm": session.alarm,
                               "measurements_fresh": session.measurements_fresh, "elapsed": session.elapsed,
                               "feedback": frozen(session.feedback), "setpoints": frozen(session.setpoints),
                               "dispatched": frozen(session.dispatched), "latest": frozen(session.latest),
                               "measurements": frozen(session.measurements), "history": tuple(session.history),
                               "thresholds": frozen({key: frozen(value) for key, value in session.safety.thresholds.items()}),
                               "automatic": self.automatic.state if self.automatic else None,
                               "queued": len(session.queue), "active_request": session.active is not None}),
            "record": frozen({"state": r.state, "started_at": r.started_at, "duration_since_start": r.duration_since_start,
                              "monitor_channels": frozen(r.monitor_channels) if r.monitor_channels is not None else None,
                              "path": record_path, "queue": r.files.queue_length if r.files else 0,
                              "finalizing": bool(r.finalizing), "error": self.recording_error}),
            "properties": frozen({"config": prop.config, "status": prop.status, "version": prop.version,
                                  "diagram": prop.diagram, "result": prop.result, "diagram_error": prop.diagram_error,
                                  "test_status": prop.test_status, "settings_pending": prop.settings_pending,
                                  "pending": (prop.pending[0],) if prop.pending else None}),
            "diag": self.diagram, "generation": model.generation, "frame": frozen(model.frame),
            "actual": frozen(model.actual), "points": frozen(model.points), "formulas": frozen(model.formulas),
            "roles": frozen(model.roles), "cycle": model.cycle, "monitor": frozen(self.monitor),
            "raw_samples": frozen(self.readings.device_samples), "raw_errors": frozen(self.readings.device_errors),
            "monitor_alarms": frozen(self.monitor_alarms), "circuit_alarms": self.circuit_alarms,
            "stability": self.stability.result, "control_status": frozen(self.control_status),
            "closed_recording": self.closed_recording, "test": None if test is None else frozen({
                "inputs": frozen(test.inputs), "active": frozen(test.active), "error": test.error,
                "link_fault": test.link_fault,
                "events": tuple(frozen(event) for event in test.events), "conditions": frozen(test.conditions()),
                "state": self.test_automatic.state if self.test_automatic else None,
            }),
        })
