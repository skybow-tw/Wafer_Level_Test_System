"""Agilent/Keysight E3648A dual-output power supply driver (GPIB via VISA)."""

from __future__ import annotations


class E3648A:
    """Minimal SCPI control of an E3648A. ``output`` is 1 or 2."""

    def __init__(self, resource_name: str, timeout_ms: int = 5000) -> None:
        self.resource_name = resource_name
        self._timeout_ms = timeout_ms
        self._rm = None
        self._inst = None

    @property
    def is_open(self) -> bool:
        return self._inst is not None

    def open(self) -> str:
        """Open the resource and return its ``*IDN?`` string."""
        import pyvisa

        self._rm = pyvisa.ResourceManager()
        self._inst = self._rm.open_resource(self.resource_name)
        self._inst.timeout = self._timeout_ms
        return str(self._inst.query("*IDN?")).strip()

    def close(self) -> None:
        if self._inst is not None:
            self._inst.close()
            self._inst = None
        if self._rm is not None:
            self._rm.close()
            self._rm = None

    def _require(self):
        if self._inst is None:
            raise RuntimeError("E3648A is not open")
        return self._inst

    def _select(self, output: int) -> None:
        if output not in (1, 2):
            raise ValueError("output must be 1 or 2")
        self._require().write(f"INST:SEL OUT{output}")

    def set_voltage(self, output: int, volts: float) -> None:
        self._select(output)
        self._require().write(f"VOLT {volts:.4f}")

    def set_current_limit(self, output: int, amps: float) -> None:
        self._select(output)
        self._require().write(f"CURR {amps:.4f}")

    def measure_voltage(self, output: int) -> float:
        self._select(output)
        return float(self._require().query("MEAS:VOLT?"))

    def measure_current(self, output: int) -> float:
        self._select(output)
        return float(self._require().query("MEAS:CURR?"))

    def get_voltage_setpoint(self, output: int) -> float:
        self._select(output)
        return float(self._require().query("VOLT?"))

    def is_output_enabled(self) -> bool:
        return int(float(self._require().query("OUTP?"))) == 1

    def read_error(self) -> str:
        """Return the oldest SYST:ERR? entry, or an empty string if none."""
        text = str(self._require().query("SYST:ERR?")).strip()
        return "" if text.startswith("+0") or text.startswith("0,") else text

    def set_output_enabled(self, enabled: bool) -> None:
        """Turn both outputs on or off (OUTP applies to the device)."""
        self._require().write("OUTP ON" if enabled else "OUTP OFF")
