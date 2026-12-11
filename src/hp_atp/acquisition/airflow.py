"""Derived airflow channels calibrated against fan feedback in rpm."""

from dataclasses import replace

from hp_atp.models.circuit_analysis import Formula

FANS = ("sa_fan", "ea_fan")
AIRFLOW_CHANNELS = {fan: f"{fan}_airflow" for fan in FANS}
RETIRED_AIRFLOW_CHANNELS = frozenset({"airflow", "sa_airflow", "ea_airflow"})
OUTPUT_UNIT = "m³/h"
SI_UNIT = "m³/s"


def airflow_formula(fan, expression):
    formula = Formula(fan, expression, OUTPUT_UNIT)
    if formula.names != {"rpm"}:
        raise ValueError("home_formula_hint")
    return formula


def airflow_value(formula, rpm, rpm_range=None):
    if rpm < 0:
        raise ValueError("airflow_invalid")
    if rpm_range is not None:
        lower, upper = rpm_range
        if not lower <= rpm <= upper:
            raise ValueError("airflow_out_of_range")
    value = formula.evaluate({"rpm": rpm})
    if value < 0:
        raise ValueError("airflow_invalid")
    return value


def with_fan_airflow(frame, formulas, ranges=None):
    """Keep the source, timestamp and invalidity of the feedback sample."""
    result = dict(frame)
    for fan, channel in AIRFLOW_CHANNELS.items():
        result.pop(channel, None)
        feedback = frame.get(f"fb_{fan}")
        if feedback is None:
            continue
        formula = formulas.get(fan)
        value, reason = None, feedback.invalid_reason
        if not reason:
            if feedback.unit_si != "rpm" or feedback.value_si is None:
                reason = "airflow_invalid"
            elif formula is None:
                reason = "airflow_unconfigured"
            else:
                try:
                    value = airflow_value(formula, feedback.value_si, (ranges or {}).get(fan)) / 3600
                except ValueError as exc:
                    reason = str(exc) if str(exc) in ("airflow_invalid", "airflow_out_of_range") else "airflow_invalid"
                except ArithmeticError:
                    reason = "airflow_invalid"
        result[channel] = replace(feedback, channel_id=channel, value_si=value,
                                  unit_si=SI_UNIT, invalid_reason=reason)
    return result
