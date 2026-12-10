"""Explicit control signal definitions and provenance requirements."""

from hp_atp.models.measurement import DataSource, RunOrigin

CONTROL_UNITS = {"high": "Pa", "low": "Pa", "discharge": "K", "sa_temperature": "K", "sh": "K"}
DEFAULT_CONTROL_INPUTS = {
    "high": "high", "low": "low", "discharge": "discharge", "sa_temperature": "sa_temperature",
    "sh": "metric:sh",
}
SIMULATION_CHANNELS = {"sa_temperature": "air_out", "oa_temperature": "ambient"}


def mapped_samples(mapping, frame):
    return {role: frame[key] for role, key in mapping.items() if key in frame and role != "sh"}


def control_values(samples, now, max_age, mode):
    allowed = {
        "Simulation": {(RunOrigin.SIMULATION, DataSource.SIMULATED)},
        "Hardware": {(RunOrigin.HARDWARE, DataSource.MEASURED)},
        "Test": {(RunOrigin.HARDWARE, DataSource.TEST_INPUT), (RunOrigin.HARDWARE, DataSource.MEASURED)},
    }[mode]
    return {role: sample.value_si for role, sample in samples.items()
            if role in CONTROL_UNITS and sample.valid and sample.value_si is not None
            and sample.unit_si == CONTROL_UNITS[role] and (sample.origin, sample.source) in allowed
            and (sample.source == DataSource.TEST_INPUT
                 or (0 <= (now - sample.timestamp).total_seconds() < max_age
                     and (sample.received_at is None or 0 <= (now - sample.received_at).total_seconds() < max_age)))}
