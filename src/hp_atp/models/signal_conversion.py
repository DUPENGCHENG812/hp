"""Display calibration for raw analog signals and engineering measurements."""

from dataclasses import dataclass
from math import isfinite


@dataclass(frozen=True, slots=True)
class Conversion:
    input_unit: str
    output_unit: str
    input_low: float
    input_high: float
    output_low: float
    output_high: float

    def __post_init__(self) -> None:
        limits = (self.input_low, self.input_high, self.output_low, self.output_high)
        if not self.input_unit.strip() or not self.output_unit.strip():
            raise ValueError("Both units are required")
        if not all(map(isfinite, limits)) or self.input_low >= self.input_high:
            raise ValueError("Input endpoints must be finite and increasing")

    def convert(self, value: float, unit: str) -> float:
        if unit == "A" and self.input_unit == "mA":
            value *= 1000
        elif unit == "mA" and self.input_unit == "A":
            value /= 1000
        elif unit != self.input_unit:
            raise ValueError("Input unit mismatch")
        if not self.input_low <= value <= self.input_high:
            raise ValueError("Signal outside calibrated range")
        result = self.output_low + (
            (value - self.input_low) / (self.input_high - self.input_low)
            * (self.output_high - self.output_low)
        )
        if not isfinite(result):
            raise ValueError("Non-finite converted value")
        return result
