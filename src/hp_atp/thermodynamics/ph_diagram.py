from dataclasses import dataclass
from threading import Event

from hp_atp.thermodynamics.properties import Pair, PropertyBackend, PropertyError

Point = tuple[float, float]


@dataclass(frozen=True, slots=True)
class Diagram:
    lines: dict[str, list[Point]]
    critical: Point | None


def build_diagram(backend: PropertyBackend, cancel: Event) -> Diagram:
    steps = diagram_steps(backend, cancel)
    while True:
        try:
            next(steps)
        except StopIteration as end:
            return end.value


def diagram_steps(backend: PropertyBackend, cancel: Event):
    point = backend.critical

    def location(pair: Pair, a: float, b: float) -> Point:
        if cancel.is_set():
            raise InterruptedError
        try:
            state = backend.flash(pair, a, b)
        except PropertyError:
            return float("nan"), float("nan")
        return state.enthalpy_j_kg, state.pressure_pa

    count = 44
    low, high = point.triple_k + 1, point.temperature_k - 0.12
    temps = [low + i * (high - low) / (count - 1) for i in range(count)]
    lines = {}
    for quality in (0.0, 1.0, 0.25, 0.5, 0.75):
        values = lines[f"x = {quality:g}"] = []
        for temperature in temps:
            values.append(location("TQ", temperature, quality))
            yield
    pressures = [point.pressure_pa * 0.1 * 22 ** (i / (count - 1)) for i in range(count)]
    for temperature in (low + 0.5 * (high - low), high + 20, high + 55):
        values = lines[f"T = {temperature:.0f} K"] = []
        for pressure in pressures:
            values.append(location("PT", pressure, temperature))
            yield
    for factor in (0.45, 0.75, 1.12):
        if cancel.is_set():
            raise InterruptedError
        try:
            anchor = backend.flash("PT", point.pressure_pa * factor, high + 25)
        except PropertyError:
            continue
        yield
        entropy = anchor.entropy_j_kg_k
        values = lines[f"s = {entropy / 1000:.2f} kJ/(kg·K)"] = []
        for pressure in pressures:
            values.append(location("PS", pressure, entropy))
            yield
    critical = location("TD", point.temperature_k, point.density_kg_m3)
    if critical[0] != critical[0]:
        critical = None
    return Diagram(lines, critical)
