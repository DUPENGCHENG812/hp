"""Canonical monitor values for threshold evaluation and experiment export."""

from dataclasses import dataclass
from datetime import datetime
from math import isfinite

from hp_atp.thermodynamics.cycle import METRICS


@dataclass(frozen=True, slots=True)
class MonitorValue:
    value: float | None
    unit: str
    timestamp: datetime | None
    source: str


def monitor_values(diagram, model, readings):
    if not diagram:
        return {}
    values = {}
    for node in diagram.layout.nodes:
        if not node.sensor:
            continue
        sample = model.frame.get(node.id)
        values[f"measurement:{node.id}"] = MonitorValue(
            sample.value_si if sample and sample.valid else None, readings.sensor_unit(node),
            sample.timestamp if sample else None, str(sample.source) if sample else "MEASURED",
        )
    for formula in diagram.analysis.formulas:
        value, stamp = model.formulas.get(formula.key, (None, None))
        values[f"formula:{formula.key}"] = MonitorValue(value, formula.unit, stamp, "DERIVED")
    for point in diagram.analysis.points:
        sample = model.points.get(point.key)
        values[f"enthalpy:{point.key}"] = MonitorValue(
            sample[0].enthalpy_j_kg if sample else None, "J/kg", sample[1] if sample else None, "REFPROP",
        )
    for key, unit in METRICS.items():
        result = model.cycle.metrics.get(key) if model.cycle else None
        value = result.value if result else None
        values[f"metric:{key}"] = MonitorValue(
            value if value is not None and isfinite(value) else None, unit,
            model.cycle.timestamp if model.cycle else None, str(result.source) if result else "DERIVED",
        )
    return values
