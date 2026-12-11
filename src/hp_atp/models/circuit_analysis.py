"""Persisted formula and state-point definitions, keyed by circuit sensor IDs."""

import ast
from dataclasses import dataclass
from hashlib import sha256
from math import isfinite
import operator
from typing import Mapping

from hp_atp.core.config_manager import ConfigError

SENSOR_UNITS = {
    "pressure_sensor": "Pa", "temperature_sensor": "K", "flow_meter": "kg/s",
    "air_temperature": "K", "air_humidity": "1", "air_flow": "m³/s", "air_speed": "m/s",
}

_BINARY = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul,
           ast.Div: operator.truediv, ast.Pow: operator.pow}
_UNARY = {ast.UAdd: operator.pos, ast.USub: operator.neg}


def sensor_variable(node_id: str) -> str:
    return "s_" + sha256(node_id.encode()).hexdigest()[:12]


def _formula_ast(expression: str):
    if not isinstance(expression, str) or not expression.strip() or len(expression) > 240:
        raise ConfigError("analysis_formula_invalid")
    try:
        root = ast.parse(expression, mode="eval").body
    except (SyntaxError, RecursionError) as exc:
        raise ConfigError("analysis_formula_invalid") from exc
    for item in ast.walk(root):
        if isinstance(item, (ast.BinOp, ast.UnaryOp, ast.Name, ast.Load)):
            continue
        if type(item) in (*_BINARY, *_UNARY):
            continue
        if isinstance(item, ast.Constant) and type(item.value) in (int, float) and abs(item.value) <= 1e100:
            continue
        raise ConfigError("analysis_formula_invalid")
    return root


@dataclass(frozen=True, slots=True)
class Formula:
    name: str
    expression: str
    unit: str = ""
    key: str = ""
    show_in_measurements: bool = False
    difference: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.name, str) or not self.name.strip() or len(self.name) > 80:
            raise ConfigError("analysis_name_required")
        if not isinstance(self.unit, str) or len(self.unit) > 24 or not isinstance(self.key, str):
            raise ConfigError("analysis_formula_invalid")
        if type(self.show_in_measurements) is not bool or type(self.difference) is not bool:
            raise ConfigError("analysis_formula_invalid")
        _formula_ast(self.expression)

    @property
    def names(self) -> set[str]:
        return {node.id for node in ast.walk(_formula_ast(self.expression)) if isinstance(node, ast.Name)}

    def evaluate(self, values: Mapping[str, float]) -> float:
        def visit(node):
            if isinstance(node, ast.Name):
                return values[node.id]
            if isinstance(node, ast.Constant):
                return float(node.value)
            if isinstance(node, ast.UnaryOp):
                return _UNARY[type(node.op)](visit(node.operand))
            left, right = visit(node.left), visit(node.right)
            if isinstance(node.op, ast.Pow) and abs(right) > 16:
                raise ArithmeticError("Exponent out of range")
            return _BINARY[type(node.op)](left, right)

        result = visit(_formula_ast(self.expression))
        if not isinstance(result, (int, float)) or not isfinite(result):
            raise ArithmeticError("Non-finite result")
        return result


@dataclass(frozen=True, slots=True)
class PointDefinition:
    key: str
    name: str
    pressure: str
    temperature: str
    show_enthalpy: bool = False

    def __post_init__(self) -> None:
        if type(self.show_enthalpy) is not bool:
            raise ConfigError("analysis_point_invalid")
        fields = self.name, self.pressure, self.temperature
        if (not isinstance(self.key, str) or not self.key.isascii() or not self.key.isidentifier()
                or len(self.key) > 24 or any(not isinstance(value, str) or not value.strip() for value in fields)):
            raise ConfigError("analysis_point_invalid")


def formula_variable(key: str) -> str:
    return "f_" + sha256(key.encode()).hexdigest()[:12]


@dataclass(frozen=True, slots=True)
class MonitorLimit:
    key: str
    lower: float | None = None
    upper: float | None = None
    action: str = "alarm"

    def __post_init__(self):
        if (not self.key or self.action not in {"alarm", "stop"}
                or (self.lower is None and self.upper is None)
                or any(type(value) not in (int, float) or not isfinite(value)
                       for value in (self.lower, self.upper) if value is not None)
                or (self.lower is not None and self.upper is not None and self.lower >= self.upper)):
            raise ConfigError("monitor_limit_invalid")

    def exceeded(self, value):
        return value is not None and isfinite(value) and (
            (self.lower is not None and value < self.lower) or
            (self.upper is not None and value > self.upper)
        )


@dataclass(frozen=True, slots=True)
class CircuitAnalysis:
    comparison_seconds: int = 60
    formulas: tuple[Formula, ...] = ()
    points: tuple[PointDefinition, ...] = ()
    displayed_metrics: tuple[str, ...] = ()
    hidden_sensors: tuple[str, ...] = ()
    monitor_limits: tuple[MonitorLimit, ...] = ()

    def __post_init__(self) -> None:
        if type(self.comparison_seconds) is not int or not 1 <= self.comparison_seconds <= 3600:
            raise ConfigError("analysis_time_invalid")
        from hp_atp.thermodynamics.cycle import METRICS

        if any(not isinstance(key, str) or key not in METRICS for key in self.displayed_metrics):
            raise ConfigError("analysis_formula_invalid")
        if (any(not isinstance(key, str) or not key for key in self.hidden_sensors)
                or len({rule.key for rule in self.monitor_limits}) != len(self.monitor_limits)):
            raise ConfigError("monitor_limit_invalid")
        if (len({item.key for item in self.points}) != len(self.points)
                or len({item.key for item in self.formulas}) != len(self.formulas)
                or any(not item.key for item in self.formulas)):
            raise ConfigError("analysis_duplicate")

    @classmethod
    def from_dict(cls, data):
        if not isinstance(data, dict):
            raise ConfigError("analysis_formula_invalid")
        return cls(data.get("comparison_seconds", 60),
                   tuple(Formula(**item) for item in data.get("formulas", [])),
                   tuple(PointDefinition(**item) for item in data.get("points", [])),
                   tuple(data.get("displayed_metrics", [])), tuple(data.get("hidden_sensors", [])),
                   tuple(MonitorLimit(**item) for item in data.get("monitor_limits", [])))
