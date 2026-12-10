"""Sampling inputs independent of Qt widgets and experiment records."""

from hp_atp.core.run_mode import RunMode
from hp_atp.models.measurement import DataSource, Measurement, RunOrigin


def poll_inputs(session, logger, mode, previous_mode, *, logger_debug, testing):
    if not logger_debug and (mode == RunMode.HARDWARE or (mode == RunMode.TEST and previous_mode == RunMode.HARDWARE)):
        logger.poll()
    if not testing:
        session.tick(dispatch=False)


def simulation_frame(session, mode):
    if mode != RunMode.SIMULATION or not session.measurements_fresh:
        return {}
    simulated = dict(session.measurements)
    stamp = max(sample.timestamp for sample in simulated.values())
    outputs = (("set", session.setpoints), ("sent", session.dispatched), ("fb", session.feedback))
    for key, spec in session.config.actuators.items():
        for prefix, values in outputs:
            if key in values:
                channel = f"{prefix}_{key}"
                simulated[channel] = Measurement(channel, stamp, float(values[key]), spec.unit or "1",
                                                 RunOrigin.SIMULATION, DataSource.SIMULATED)
    return simulated
