"""First-order response for simulation UI and control verification."""

from math import exp, log
from random import Random

from hp_atp.simulation.config import SimulationConfig


class HeatPump:
    def __init__(self, config: SimulationConfig) -> None:
        self.config = config
        self.random = Random(config.seed)
        self.targets = {key: spec.initial for key, spec in config.actuators.items()}
        self.feedback = {key: 0.0 for key in self.targets}
        self.values = self._equilibrium()

    def advance(self, elapsed_s: float, running: bool) -> None:
        for key, spec in self.config.actuators.items():
            target = self.targets[key] if running else 0
            current = self.feedback[key]
            if spec.rate:
                delta = spec.rate * elapsed_s
                target = min(current + delta, max(current - delta, target))
            self.feedback[key] = target
        self.feedback["compressor"] *= self.feedback["relay"]
        alpha = 1 - exp(-elapsed_s / 3)
        for key, value in self._equilibrium().items():
            self.values[key] += alpha * (value - self.values[key])

    def _equilibrium(self) -> dict[str, float]:
        speed = self.feedback["compressor"]
        valve = self.feedback["eev"]
        fans = self.feedback["sa_fan"] + self.feedback["ea_fan"]
        ambient = 280.15
        high = 4.5e6 + speed * (76000 - valve * 45) - fans * 160
        low = 4.5e6 - speed * (36000 - valve * 24)
        # Approximate R744 saturation for mock routing around the 0 °C reference.
        # Blend to equalized line temperatures when refrigerant flow falls to zero.
        saturation = 273.15 + 37 * log(max(5.2e5, low) / 3.485e6)
        flow_fraction = min(1.0, speed / 20)
        superheat = max(2.0, 8.0 - valve * 0.018)
        evap_in = ambient + flow_fraction * (saturation - ambient)
        evap_out = ambient + flow_fraction * (saturation + superheat - ambient)
        discharge = ambient + speed * 1.42
        outlet = ambient + speed * 0.34 - min(speed * 0.12, fans * 0.002)
        return {
            "high": high, "low": low, "suction": evap_out + speed * 0.02,
            "discharge": discharge, "evap_in": evap_in, "evap_out": evap_out,
            "hx_in": discharge, "hx_out": outlet, "eev_in": outlet, "eev_out": evap_in,
            "flow": speed * (0.00022 + valve * 0.0000006),
            "power": speed * (18 + speed * 0.15) + fans * 0.03,
            "ambient": ambient, "air_in": ambient,
            "air_out": ambient + speed * 0.33,
            "airflow": fans * 0.0001,
        }

    def sample(self) -> dict[str, float]:
        return {
            key: value + self.random.gauss(0, 4500 if key in {"high", "low"} else 0.06)
            if key not in {"flow", "power", "airflow"} else value * self.random.uniform(0.99, 1.01)
            for key, value in self.values.items()
        }
