"""One REFPROP instance, constructed and accessed on the property worker."""

from math import isfinite
from pathlib import Path
from struct import calcsize

from hp_atp.models.measurement import DataSource
from hp_atp.thermodynamics.config import FLUID_FILES, PropertyConfig
from hp_atp.thermodynamics.properties import Critical, Pair, Properties, PropertyError


def check_dll_architecture(path: Path) -> None:
    """Check the COFF machine field before loading a Windows DLL."""
    if path.suffix.lower() != ".dll":
        return
    with path.open("rb") as stream:
        if stream.read(2) != b"MZ":
            raise PropertyError(f"Invalid Windows DLL: {path}")
        stream.seek(60)
        offset = int.from_bytes(stream.read(4), "little")
        stream.seek(offset)
        if stream.read(4) != b"PE\x00\x00":
            raise PropertyError(f"Invalid Windows PE header: {path}")
        machine = int.from_bytes(stream.read(2), "little")
    expected = {0x8664: 8, 0x14c: 4, 0xaa64: 8}.get(machine)
    if expected != calcsize("P"):
        raise PropertyError(f"Python / REFPROP DLL architecture mismatch: {path}")


def optional_value(value: float) -> float | None:
    return value if isfinite(value) and value > -9e6 else None


class RefpropBackend:
    source = DataSource.REFPROP

    def __init__(self, config: PropertyConfig) -> None:
        from ctREFPROP.ctREFPROP import REFPROPFunctionLibrary

        prefix = config.prefix or (str(Path(config.library).parent) if config.library else "")
        if not prefix or not Path(prefix).is_dir():
            raise PropertyError("REFPROP install directory is unavailable")
        native = Path(config.library) if config.library else Path(prefix)
        if config.library and not native.is_file():
            raise PropertyError(f"REFPROP library file is unavailable: {native}")
        if native.is_file():
            check_dll_architecture(native)
        self.library = REFPROPFunctionLibrary(str(native.resolve()))
        self.library.SETPATHdll(str(Path(prefix).resolve()))
        enum = self.library.GETENUMdll(0, "MASS BASE SI")
        self._check(enum)
        self.units = enum.iEnum
        self.fluid = FLUID_FILES[config.fluid] + ".FLD"
        setup = self.library.SETFLUIDSdll(self.fluid)
        if setup != 0:
            raise PropertyError(f"REFPROP SETFLUIDS error {setup} ({self.fluid})")
        self.version = self.library.RPVersion().strip()
        # INFOdll uses K, kPa, mol/L and g/mol independent of iUnits.
        info = self.library.INFOdll(1)
        self.critical = Critical(info.Tc, info.Pc * 1000, info.Dc * info.wmm, info.Ttrp)
        probe_p = 1e6
        probe_t = max(self.critical.temperature_k + 20, 300)
        pressure = self._call("TP", "P", probe_t, probe_p)
        enthalpy = self._call("TP", "H", probe_t, probe_p)
        if (abs(pressure.Output[0] - probe_p) > 1
                or pressure.hUnits.strip().lower() != "pa"
                or enthalpy.hUnits.strip().lower().replace(" ", "") != "j/kg"):
            raise PropertyError("REFPROP MASS BASE SI unit check failed")

    @staticmethod
    def _check(result) -> None:
        if result.ierr != 0:
            raise PropertyError(f"REFPROP {result.ierr}: {result.herr.strip()}")

    def _call(self, pair: str, output: str, first: float, second: float):
        response = self.library.REFPROPdll("", pair, output, self.units, 1, 0, first, second, [1.0])
        self._check(response)
        return response

    def flash(self, pair: Pair, first: float, second: float) -> Properties:
        if pair not in {"PT", "PH", "PS", "PQ", "TQ", "TD"} or not all(map(isfinite, (first, second))):
            raise PropertyError("Invalid flash input")
        if first <= 0 or (pair in {"PT", "TD"} and second <= 0) or (pair.endswith("Q") and not 0 <= second <= 1):
            raise PropertyError("Input outside the physical domain")
        # At saturation pure-fluid PT does not define quality or a unique enthalpy.
        if pair == "PT" and second < self.critical.temperature_k and first < self.critical.pressure_pa:
            try:
                saturation = self._call("PQ", "T", first, 0).Output[0]
            except PropertyError:
                saturation = None
            if saturation is not None and abs(saturation - second) <= 0.03:
                raise PropertyError("P–T lies on the saturation boundary; use a quality or enthalpy pair")
        actual_pair = "TP" if pair == "PT" else pair
        a, b = (second, first) if pair == "PT" else (first, second)
        response = self._call(actual_pair, "T;P;H;S;D", a, b)
        temperature, pressure, enthalpy, entropy, density = response.Output[:5]
        if not all(optional_value(v) is not None for v in (temperature, pressure, enthalpy, entropy, density)) or min(temperature, pressure, density) <= 0:
            raise PropertyError("REFPROP returned incomplete state properties")
        quality = response.q if pair != "PT" and 0 <= response.q <= 1 else None
        cp = cv = eta = conductivity = None
        if quality is not None:
            phase = "saturated liquid" if quality == 0 else "saturated vapor" if quality == 1 else "two phase"
        elif temperature >= self.critical.temperature_k and pressure >= self.critical.pressure_pa:
            phase = "supercritical"
        else:
            phase = "liquid" if response.q < 0 else "vapor"
        if phase != "two phase":
            # Individual calls keep optional transport errors from discarding a valid flash.
            values = []
            for field in ("CP", "CV", "VIS", "TCX"):
                try:
                    response = self._call(actual_pair, field, a, b)
                    value = optional_value(response.Output[0])
                    if field == "VIS" and value is not None:
                        unit = response.hUnits.lower().replace(" ", "").replace("μ", "u").replace("µ", "u")
                        factors = {"pa-s": 1, "pa*s": 1, "pas": 1,
                                   "upa-s": 1e-6, "upa*s": 1e-6, "upas": 1e-6}
                        value = value * factors[unit] if unit in factors else None
                    values.append(value)
                except PropertyError:
                    values.append(None)
            cp, cv, eta, conductivity = values
        return Properties(temperature, pressure, enthalpy, entropy, density, quality, phase, cp, cv, eta, conductivity)
