"""Experiment lifecycle and conversion to persistent records."""

import logging
from dataclasses import asdict
from datetime import UTC, datetime
from math import isfinite
from pathlib import Path
from time import monotonic
from typing import Callable

from hp_atp.acquisition.airflow import AIRFLOW_CHANNELS
from hp_atp.core.simulation_session import SimulationSession
from hp_atp.experiment.archive_capture import ArchiveCapture
from hp_atp.storage.archive_writer import DEFAULT_PROJECT, Rotation, event
from hp_atp.models.command import CommandUpdate
from hp_atp.storage.experiment_files import ExperimentFiles
from hp_atp.thermodynamics.cycle import CycleResult, METRICS

logger = logging.getLogger(__name__)


class Recorder:
    def __init__(self, root: Path, clock: Callable[[], float] = monotonic,
                 utcnow: Callable[[], datetime] | None = None, *, diagnostics=None) -> None:
        self.archive = None
        self.archive_root = None
        self.archive_finalizing = None
        self.archive_project = DEFAULT_PROJECT
        self.archive_rotation = Rotation()
        self.archive_mode = "full"
        self.archive_location_error = ""
        self.root = root
        self.diagnostics = diagnostics
        self.clock = clock
        self.utcnow = utcnow if utcnow is not None else (lambda: datetime.now(UTC))
        self.files: ExperimentFiles | None = None
        self.finalizing = None
        self.state = "idle"
        self.mark = 0.0
        self.accumulated = 0.0
        self.last_command: CommandUpdate | None = None
        self.last_alarm: tuple[str | None, str] | None = None
        self.last_sample: datetime | None = None
        self.monitor_channels = None
        self.sample_elapsed: dict[datetime, float] = {}
        self.window_start = self.utcnow()
        self.started_at: datetime | None = None
        self._started_tick: float | None = None
        self._finished_duration: float | None = None

    @property
    def elapsed(self) -> float:
        return self.accumulated + (self.clock() - self.mark if self.state == "recording" else 0)

    @property
    def duration_since_start(self) -> float | None:
        if self._started_tick is None:
            return None
        if self._finished_duration is not None:
            return self._finished_duration
        return self.clock() - self._started_tick

    def start(
        self,
        metadata: dict[str, str],
        session: SimulationSession,
        *,
        calculation_settings: dict[str, object] | None = None,
        monitor_channels: dict[str, str] | None = None,
        origin: str | None = None,
        archive_configuration=None,
    ) -> Path:
        if origin == "TEST":
            raise ValueError("recording")
        if self.archive_location_error:
            raise ValueError(self.archive_location_error)
        self.poll_stop()
        if self.files or self.finalizing or self.archive_finalizing:
            raise ValueError("recording")
        if not metadata.get("name", "").strip():
            raise ValueError("name_required")
        charge = metadata.get("charge_kg", "").strip()
        if charge:
            amount = float(charge)
            if not isfinite(amount) or amount < 0:
                raise ValueError("invalid_charge")
        if monitor_channels is not None and not monitor_channels:
            raise ValueError("monitor_record_empty")
        mode = self.archive_mode if self.archive_root is not None else "full"
        write_csv = mode != "parquet"
        self.files = ExperimentFiles(self.root, {
            **metadata,
            "simulation_settings": asdict(session.config),
            "legacy_csv": write_csv,
            "calculation_settings": calculation_settings,
            **({"monitor_channels": monitor_channels} if monitor_channels is not None else {}),
        }, origin=origin or ("HARDWARE" if monitor_channels is not None else "SIMULATION"), monitor=monitor_channels is not None,
           diagnostics=self.diagnostics, write_csv=write_csv)
        self.monitor_channels = dict(monitor_channels) if monitor_channels is not None else None
        self.mark = self.clock()
        self.window_start = self.utcnow()
        if self.archive_root is not None:
            self.archive = ArchiveCapture(
                self.archive_root, self.archive_project, {**metadata, "configuration": archive_configuration or {}, "retention_mode": mode,
                                    "legacy_folder": self.files.directory.name if write_csv else None,
                                    "condition": {"name": metadata.get("conditions") or "初期条件",
                                                  "charge_kg": metadata.get("charge_kg"), "notes": metadata.get("notes")}},
                origin or ("HARDWARE" if monitor_channels is not None else "SIMULATION"),
                self.window_start, rotation=self.archive_rotation,
            )
        self.started_at = self.window_start
        self._started_tick = self.mark
        self._finished_duration = None
        self.accumulated = 0
        self.last_command = session.history[-1][1] if session.history else None
        self.last_alarm = None
        self.last_sample = None
        self.sample_elapsed.clear()
        self.state = "recording"
        logger.info("Experiment started %s", self.files.directory.name)
        return self.files.directory

    def pause(self, session: SimulationSession) -> None:
        if self.state == "recording":
            self.accumulated = self.elapsed
            if self.archive:
                self.archive.update_stability(None, self.utcnow())
            self.state = "paused"
            self.archive_action("rows", [event("pause")])
            logger.info("Experiment paused")
        elif self.state == "paused":
            self.mark = self.clock()
            self.window_start = self.utcnow()
            if self.archive:
                self.archive.interval_floor = self.window_start
            self.last_command = session.history[-1][1] if session.history else None
            self.last_alarm = None
            self.sample_elapsed.clear()
            self.state = "recording"
            self.archive_action("rows", [event("resume")])
            logger.info("Experiment resumed")

    def stop(self, *, background=False) -> None:
        if self.files:
            self._finished_duration = self.duration_since_start
            files = self.files
            self.files = None
            self.state = "idle"
            self.monitor_channels = None
            self.sample_elapsed.clear()
            logger.info("Experiment stopped %s", files.directory.name)
            self.finalizing = files.directory, files.finish()
        if self.archive:
            self.archive_finalizing = self.archive.finish(self.utcnow())
            self.archive = None
        self.poll_stop(wait=not background)

    def archive_action(self, action, data):
        if self.archive:
            self.archive.writer.submit(action, self.utcnow(), data)

    def add_mark(self, note):
        """Persist a manual operator mark inside the current archive run."""
        if self.archive is None or self.state not in ("recording", "paused"):
            return False
        self.archive_action("rows", [event("manual", {"note": str(note)})])
        return True

    def archive_capture(self, session, frame, monitor, control, now, **kwargs):
        if self.archive:
            self.archive.writer.check()
            if self.state == "recording":
                self.archive.capture(frame, monitor, control, now, session, **kwargs)

    def poll_stop(self, *, wait=False):
        if self.archive_finalizing and (wait or self.archive_finalizing.done()):
            future, self.archive_finalizing = self.archive_finalizing, None
            future.result()
        if self.finalizing:
            directory, future = self.finalizing
            if wait or future.done():
                self.finalizing = None
                try:
                    future.result()
                except OSError as exc:
                    logger.error("Finalization failed for %s: %s", directory, exc)
                    raise

    def capture_frame(self, session, frame, monitor, control, now, *, stability=None, cycle=None):
        self.poll_stop()
        if self.files is None or not self.files.fields:
            return
        with self.files.batch():
            derived = {key: frame[key] for key in AIRFLOW_CHANNELS.values() if key in frame}
            self.capture(session, derived)
            self.capture_monitor(monitor, now)
            self.capture_control(control, now)
            if stability is not None:
                self.capture_control({
                    "stability_state": stability.status, "stability_range": stability.span,
                    "stability_stddev": stability.stddev, "stability_slope": stability.slope,
                    "stability_valid_since_utc": stability.valid_since,
                    "stability_stable_since_utc": stability.stable_since,
                }, now)
            if cycle is not None:
                self.capture_calculated(cycle)

    def capture(self, session: SimulationSession, derived=None) -> None:
        if self.files is None or not self.files.fields or self.monitor_channels is not None:
            return
        self.files.check_writes()
        if self.state != "recording":
            return
        origin = {"elapsed_s": round(self.elapsed, 3), "origin": "SIMULATION"}
        readings = {
            key: measurement for key, measurement in session.measurements.items()
            if measurement.timestamp >= self.window_start
        }
        stamp = max((item.timestamp for item in readings.values()), default=None)
        if stamp is not None:
            readings.update((key, sample) for key, sample in (derived or {}).items()
                            if sample.timestamp == stamp and sample.origin == "SIMULATION"
                            and sample.source == "SIMULATED")
        if stamp is not None and (self.last_sample is None or stamp > self.last_sample):
            rows = [
                {**origin, "timestamp": m.timestamp.isoformat(), "channel": key, "value_si": m.value_si,
                 "unit_si": m.unit_si, "source": str(m.source), "valid": int(m.valid),
                 "reason": m.invalid_reason, "state": str(session.state), "alarm": session.alarm}
                for key, m in readings.items()
            ]
            feedback, setpoints = session.feedback, session.setpoints
            for key, spec in session.config.actuators.items():
                for prefix, value in (("fb", feedback.get(key)), ("set", setpoints.get(key)), ("sent", session.dispatched.get(key))):
                    rows.append({
                        **origin, "timestamp": stamp.isoformat(), "channel": f"{prefix}_{key}",
                        "value_si": value, "unit_si": spec.unit, "source": "SIMULATED",
                        "valid": int(value is not None), "reason": None if value is not None else "unset",
                        "state": str(session.state), "alarm": session.alarm,
                    })
            self.files.append("measurements", rows)
            self.last_sample = stamp
            self.sample_elapsed[stamp] = origin["elapsed_s"]
            if len(self.sample_elapsed) > 2048:
                del self.sample_elapsed[next(iter(self.sample_elapsed))]
        commands = []
        for request, update in reversed(session.history):
            if update == self.last_command:
                break
            if update.timestamp < self.window_start:
                continue
            commands.append({
                **origin, "timestamp": update.timestamp.isoformat(), "request_id": str(request.request_id),
                "actuator": request.actuator_id, "setpoint": request.setpoint, "command": update.command,
                "feedback": update.feedback, "status": str(update.status), "reason": update.reason,
            })
        self.files.append("commands", commands[::-1])
        if session.history:
            self.last_command = session.history[-1][1]
        alarm = session.alarm, str(session.state)
        if alarm != self.last_alarm:
            self.files.append("alarms", [
                {**origin, "timestamp": self.utcnow().isoformat(), "alarm": alarm[0], "state": alarm[1]}
            ])
            self.last_alarm = alarm

    def capture_calculated(self, result: CycleResult) -> None:
        stamp = result.timestamp
        if self.files is None or self.monitor_channels is not None or self.state != "recording" or stamp is None:
            return
        elapsed_s = self.sample_elapsed.pop(stamp, None)
        if elapsed_s is None:
            return
        self.files.append("calculated_data", [
            {"timestamp": stamp.isoformat(), "elapsed_s": elapsed_s,
             "metric": key, "value_si": metric.value, "unit_si": METRICS[key],
             "origin": "SIMULATION", "source": str(metric.source),
             "valid": int(metric.value is not None), "reason": metric.reason}
            for key, metric in result.metrics.items()
        ])

    def capture_control(self, snapshot, now):
        if self.files is None or self.state != "recording" or snapshot.get("mode") == "TEST":
            return
        timestamp, elapsed = now.isoformat(), round(self.elapsed, 3)
        self.files.append("control_data", [
            {"timestamp": timestamp, "elapsed_s": elapsed,
             "signal": key, "value": value}
            for key, value in snapshot.items()
        ])

    def capture_monitor(self, frame, now):
        if self.files is None or self.monitor_channels is None or self.state != "recording":
            return
        self.files.check_writes()
        timestamp, elapsed = now.isoformat(), round(self.elapsed, 3)
        rows = []
        for key, label in self.monitor_channels.items():
            sample = frame.get(key)
            valid = sample is not None and sample.value is not None and sample.source != "TEST_INPUT"
            rows.append({
                "timestamp": timestamp, "elapsed_s": elapsed, "key": key, "name": label,
                "value": sample.value if valid else None, "unit": sample.unit if sample else "",
                "sample_time": sample.timestamp.isoformat() if sample and sample.timestamp
                and sample.source != "TEST_INPUT" else None,
                "source": sample.source if sample and sample.source != "TEST_INPUT" else "",
                "valid": int(valid),
            })
        self.files.append("monitor_data", rows)

    def history(self) -> list[Path]:
        return sorted((path for path in self.root.glob("*_Experiment_*")
                       if (path / "metadata.json").is_file()), reverse=True)
