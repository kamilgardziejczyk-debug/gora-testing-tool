"""Serial client for the Pico ECG simulator (~/Projects/ecg_simulator/software/main.py).

The Pico takes one command per line on USB CDC and answers each with its whole
config printed as a Python dict, e.g.
`{'on': True, 'hrv': 0.03, 'amp': 1.0, 'noise': 0.0, 'inv': False, ...}`.
"""

from __future__ import annotations

import ast
import os
import time
from typing import Any

import serial

PORT_ENV = "ECG_SIM_PORT"
DEFAULT_PORT = "/dev/ecg-sim"

# Setting name -> type. `inv` is a toggle on the Pico, so it is set by reading
# the current state first; `on` maps to the `on`/`off` commands.
SETTINGS: dict[str, type] = {
    "hr": float,
    "hrv": float,
    "amp": float,
    "noise": float,
    "hum": float,
    "wander": float,
    "inv": bool,
    "on": bool,
}


class EcgSim:
    """Sends commands to the simulator and returns its config after each one."""

    def __init__(self, port: str | None = None, timeout_s: float = 2.0) -> None:
        self.port = port or os.environ.get(PORT_ENV) or DEFAULT_PORT
        self.timeout_s = timeout_s

    def _command(self, ser: serial.Serial, line: str) -> dict[str, Any]:
        ser.reset_input_buffer()
        ser.write((line + "\r\n").encode())
        deadline = time.monotonic() + self.timeout_s
        while time.monotonic() < deadline:
            raw = ser.readline().decode(errors="replace").strip()
            if raw.startswith("{") and raw.endswith("}"):
                return ast.literal_eval(raw)
            if raw.startswith("?") or raw == "bad value":
                raise ValueError(f"ECG simulator rejected {line!r}: {raw}")
        raise TimeoutError(f"ECG simulator on {self.port} did not answer {line!r}")

    def apply(self, settings: dict[str, Any]) -> dict[str, Any]:
        """Apply `settings` (names from SETTINGS) and return the resulting config."""
        unknown = set(settings) - set(SETTINGS)
        if unknown:
            raise ValueError(f"ECG simulator: unknown setting(s) {sorted(unknown)}")
        with serial.Serial(self.port, 115200, timeout=0.2) as ser:
            status = self._command(ser, "status")
            for key, value in settings.items():
                if key == "on":
                    status = self._command(ser, "on" if value else "off")
                elif key == "inv":
                    if bool(status.get("inv")) != bool(value):
                        status = self._command(ser, "inv")
                else:
                    status = self._command(ser, f"{key} {float(value)}")
            return status

    def status(self) -> dict[str, Any]:
        with serial.Serial(self.port, 115200, timeout=0.2) as ser:
            return self._command(ser, "status")
