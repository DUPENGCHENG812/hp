"""Shared protection conditions and configured limits."""

from dataclasses import dataclass
from math import isfinite

from hp_atp.models.measurement import DataSource

REQUIRED_UNITS = {"high": "Pa", "low": "Pa", "discharge": "K"}
LIMITS = (
    ("high", "high", "high_pressure_pa", ">="),
    ("low", "low", "low_pressure_pa", "<="),
    ("hot", "discharge", "discharge_temperature_k", ">="),
)


HARD_CEILINGS = {"high": 10_500_000., "discharge": 403.15}


def effective_limits(config):
    return {role: min(getattr(config, setting), HARD_CEILINGS.get(role, float("inf")))
            for _, role, setting, _ in LIMITS}


def evaluate_protection(config, samples, issue=None):
    """Return every condition so the caller can report transitions independently."""
    results = {
        "sensor": issue == "sensor",
        "stale": issue == "stale",
    }
    limits = effective_limits(config)
    for alarm, role, _, comparison in LIMITS:
        sample = samples.get(role)
        value = sample.value_si if sample and sample.valid and sample.unit_si == REQUIRED_UNITS[role] else None
        limit = limits[role]
        results[alarm] = value is not None and value > 0 and (value >= limit if comparison == ">=" else value <= limit)
    return results


def circuit_protection(config, roles, frame, now, *, link_fault=False):
    """Evaluate the effective circuit frame using the existing software protection settings."""
    invalid = any(sample.source == DataSource.TEST_INPUT and not sample.valid for sample in frame.values()) or any(
        not sample.valid or sample.value_si is None or sample.value_si <= 0 or sample.unit_si != REQUIRED_UNITS[key]
        for key, sample in roles.items() if key in REQUIRED_UNITS
    )
    missing = link_fault or any(
        (sample := roles.get(key)) is None or (
            sample.source != DataSource.TEST_INPUT
            and abs((now - sample.timestamp).total_seconds()) >= config.stale_after_s
        )
        for key in REQUIRED_UNITS
    )
    states = evaluate_protection(config, roles, "sensor" if invalid else None)
    states["stale"] = missing
    return states


def execute_protection_stop(executor):
    executor.set_running(False, immediate=True)


@dataclass(frozen=True)
class ControlProtection:
    level: str
    reason: str = ""


def control_protection(values, warning, limit, *, healthy):
    if not healthy or any(key not in values or not isfinite(values[key]) or values[key] <= 0
                          for key in HARD_CEILINGS):
        return ControlProtection("stop", "Invalid, missing or stale protection data")
    for level, thresholds in (("stop", HARD_CEILINGS), ("limit", limit), ("warning", warning)):
        for key, threshold in thresholds.items():
            if values[key] >= threshold:
                return ControlProtection(level, key)
    return ControlProtection("clear")
