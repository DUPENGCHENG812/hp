"""Cycle analysis for the generic simulated circuit."""

from dataclasses import dataclass, field
from datetime import UTC, datetime

from hp_atp.models.measurement import DataSource, Measurement
from hp_atp.thermodynamics.properties import Pair, Properties, PropertyBackend, PropertyError

POINTS = {
    "compressor_in": ("low", "suction"),
    "compressor_out": ("high", "discharge"),
    "hx_out": ("high", "hx_out"),
    "eev_in": ("high", "eev_in"),
    "eev_out": ("low", "eev_out"),
    "evap_out": ("low", "evap_out"),
    "accumulator_out": ("low", "suction"),
}

METRICS = {
    "te": "K", "tc": "K", "sh": "K", "sc": "K", "ratio": "1",
    "efficiency": "1", "quality": "1", "cooling": "W", "heating": "W",
    "cooling_cop": "1", "heating_cop": "1", "balance": "W", "approach": "K",
}


@dataclass(frozen=True, slots=True)
class StatePoint:
    name: str
    timestamp: datetime | None
    pressure_pa: float | None
    temperature_k: float | None
    properties: Properties | None
    source: DataSource
    reason: str | None


@dataclass(frozen=True, slots=True)
class Metric:
    value: float | None
    reason: str | None = None
    source: DataSource = DataSource.DERIVED


@dataclass(frozen=True, slots=True)
class CycleResult:
    timestamp: datetime | None
    points: dict[str, StatePoint]
    metrics: dict[str, Metric]
    source: DataSource
    inputs: dict[str, Measurement] = field(default_factory=dict, repr=False, compare=False)
    computed_at: datetime | None = field(default=None, compare=False)


def analyze(
    samples: dict[str, Measurement], backend: PropertyBackend | None,
    running: bool, approach: tuple[str, str] | None = None, *, flash_state=None,
) -> CycleResult:
    source = backend.source if backend else DataSource.DERIVED
    flash_state = (flash_state or backend.flash) if backend else None

    def get(key):
        item = samples.get(key)
        return item.value_si if item and item.valid else None

    def flash(pair: Pair, a, b) -> Properties | None:
        if backend and a is not None and b is not None:
            try:
                return flash_state(pair, a, b)
            except PropertyError:
                return None
        return None

    stamp = max((point.timestamp for point in samples.values()), default=None)
    high, low = get("high"), get("low")
    unavailable = "REFPROP unavailable" if backend is None else "Required state or input unavailable"
    points = {}
    for name, (channel_p, channel_t) in POINTS.items():
        pressure, temperature = get(channel_p), get(channel_t)
        state = None
        reason = None
        if name == "eev_out":
            inlet = points["eev_in"].properties
            state = flash("PH", pressure, inlet.enthalpy_j_kg if inlet else None)
            reason = unavailable if state is None else None
        elif backend and pressure is not None and temperature is not None:
            try:
                state = flash_state("PT", pressure, temperature)
            except PropertyError as exc:
                reason = str(exc)
        else:
            reason = unavailable
        points[name] = StatePoint(name, stamp, pressure, temperature, state,
                                  DataSource.DERIVED if name == "eev_out" else source, reason)
    metrics = {key: Metric(None, unavailable) for key in METRICS}

    def put(key, value, reason=unavailable):
        origin = DataSource.DERIVED if key in {"ratio", "approach"} else source
        metrics[key] = Metric(value, reason if value is None else None, origin)

    if high is not None and low is not None and high > 0 and low > 0:
        put("ratio", high / low)

    def sat(pressure, quality):
        if backend and pressure is not None and pressure < backend.critical.pressure_pa * 0.999:
            return flash("PQ", pressure, quality)
        return None

    vapor, liquid = sat(low, 1), sat(high, 0)
    suction = get("suction")
    put("te", vapor.temperature_k if vapor else None, "Evaporating saturation unavailable or near critical" if backend else unavailable)
    if vapor and suction is not None:
        put("sh", suction - vapor.temperature_k if suction >= vapor.temperature_k else None, "Suction is below saturation")
    cycle_out = points["hx_out"].properties
    put("tc", liquid.temperature_k if liquid else None,
        "High side at or near critical pressure" if backend and high is not None and high >= backend.critical.pressure_pa * 0.999 else unavailable)
    if liquid and cycle_out and cycle_out.phase in {"liquid", "saturated liquid"}:
        delta = liquid.temperature_k - cycle_out.temperature_k
        put("sc", delta if delta >= 0 else None, "High-side outlet is above saturation")
    else:
        put("sc", None, "Requires a subcritical liquid outlet" if backend else unavailable)
    expanded = points["eev_out"].properties
    put("quality", expanded.quality if expanded else None,
        "Requires a valid two-phase or saturated valve outlet" if backend else unavailable)
    if approach:
        channels = [samples.get(key) for key in approach]
        if any(item is not None and item.unit_si != "K" for item in channels):
            put("approach", None, "Approach requires temperature channels with SI unit K")
        else:
            left, right = (get(key) for key in approach)
            put("approach", left - right if left is not None and right is not None else None,
                "Configured temperatures unavailable")
    else:
        put("approach", None, "Configure two temperature channels")
    mass, power = get("flow"), get("power")
    compressor_in = points["compressor_in"].properties
    compressor_out = points["compressor_out"].properties
    evaporator_out = points["evap_out"].properties
    if not running:
        for key in ("efficiency", "heating", "cooling", "heating_cop", "cooling_cop", "balance"):
            put(key, None, "System is not running")
        return CycleResult(stamp, points, metrics, source, dict(samples), datetime.now(UTC))
    actual_rise = None
    if compressor_in and compressor_out and high is not None and low is not None and high > low:
        actual_rise = compressor_out.enthalpy_j_kg - compressor_in.enthalpy_j_kg
        ideal = flash("PS", high, compressor_in.entropy_j_kg_k)
        if ideal and actual_rise > 0 and compressor_in.phase in {"vapor", "supercritical"}:
            efficiency = (ideal.enthalpy_j_kg - compressor_in.enthalpy_j_kg) / actual_rise
            put("efficiency", efficiency if 0 < efficiency <= 1 else None, "Isentropic efficiency outside (0, 1]")
    if mass is None or mass <= 0:
        for key in ("heating", "cooling", "heating_cop", "cooling_cop", "balance"):
            put(key, None, "Requires positive refrigerant mass flow")
        return CycleResult(stamp, points, metrics, source, dict(samples), datetime.now(UTC))
    for label, entrance, exit_point in (("heating", compressor_out, cycle_out),
                                        ("cooling", evaporator_out, expanded)):
        if entrance and exit_point:
            duty = mass * (entrance.enthalpy_j_kg - exit_point.enthalpy_j_kg)
            put(label, duty if duty > 0 else None, "Heat duty must be positive")
            put(f"{label}_cop", duty / power if duty > 0 and power is not None and power > 0 else None,
                "Requires positive heat duty and whole-system electric power")
    hot, cold = metrics["heating"].value, metrics["cooling"].value
    if hot is not None and cold is not None and actual_rise is not None and actual_rise > 0:
        put("balance", hot - cold - mass * actual_rise)
    return CycleResult(stamp, points, metrics, source, dict(samples), datetime.now(UTC))
