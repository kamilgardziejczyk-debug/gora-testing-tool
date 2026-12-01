"""Nordic PPK2 USB CDC command constants, calibration metadata parser, and ADC decoder."""

from __future__ import annotations

import struct
from typing import Any, Iterator

NORDIC_VID = 0x1915
PPK2_PID = 0xC00A

SAMPLE_RATE_HZ = 100_000
SAMPLE_SIZE = 4
VDD_MIN_MV = 800
VDD_MAX_MV = 5000

MODE_AMPERE = 1
MODE_SOURCE = 2

CMD_AVERAGE_START = 0x06
CMD_AVERAGE_STOP = 0x07
CMD_DEVICE_RUNNING_SET = 0x0C
CMD_REGULATOR_SET = 0x0D
CMD_SET_POWER_MODE = 0x11
CMD_SPIKE_FILTERING_ON = 0x15
CMD_GET_META_DATA = 0x19

ADC_MASK, ADC_SHIFT = 0x3FFF, 0
RANGE_MASK, RANGE_SHIFT = 0x7, 14
ADC_MULT = 1.8 / 163840.0


class Ppk2Error(RuntimeError):
    """Raised on PPK2 discovery, serial communication, or protocol errors."""


def default_modifiers() -> dict[str, Any]:
    """Return fallback calibration modifiers before `GET_META_DATA` is read."""
    return {
        "Calibrated": None,
        "R": {0: 1031.64, 1: 101.65, 2: 10.15, 3: 0.94, 4: 0.043},
        "GS": {i: 1.0 for i in range(5)},
        "GI": {i: 1.0 for i in range(5)},
        "O": {i: 0.0 for i in range(5)},
        "S": {i: 0.0 for i in range(5)},
        "I": {i: 0.0 for i in range(5)},
        "UG": {i: 1.0 for i in range(5)},
        "HW": None,
        "IA": None,
        "VDD": None,
        "MODE": None,
    }


def _apply_metadata_line(mods: dict[str, Any], key: str, value: str) -> None:
    """Update `mods` in place from one `key: value` metadata line."""
    base = key.rstrip("0123456789")
    idx = key[len(base):]
    if base in ("R", "GS", "GI", "O", "S", "I", "UG") and idx:
        try:
            fval = float(value)
        except ValueError:
            return
        if base == "R" and fval == 0.0:
            return
        mods[base][int(idx)] = fval
        return

    ukey = key.upper()
    if ukey in ("VDD", "MODE", "HW", "IA", "CALIBRATED"):
        norm = "Calibrated" if ukey == "CALIBRATED" else ukey
        try:
            mods[norm] = int(float(value))
        except ValueError:
            mods[norm] = value


def parse_metadata(text: str) -> dict[str, Any]:
    """Parse the `key: value` calibration block returned by `GET_META_DATA`."""
    mods = default_modifiers()
    for line in text.splitlines():
        if ":" not in line:
            continue
        key, _, value = line.partition(":")
        key, value = key.strip(), value.strip()
        if key:
            _apply_metadata_line(mods, key, value)
    return mods


class SampleConverter:
    """Convert raw 4-byte 100 kSPS PPK2 words into calibrated amps with spike filtering."""

    SPIKE_ALPHA = 0.18
    SPIKE_ALPHA5 = 0.06
    SPIKE_SAMPLES = 3

    def __init__(self, modifiers: dict[str, Any], vdd_mv: float) -> None:
        """Precompute per-range polynomial coefficients for `vdd_mv`."""
        vdd_v = vdd_mv / 1000.0
        self.rolling_avg: float | None = None
        self.rolling_avg4: float | None = None
        self.prev_range: int | None = None
        self.consecutive_range_samples = 0
        self.after_spike = 0
        self._remainder = b""
        self._coeffs = [
            (
                modifiers["O"][r],
                ADC_MULT / modifiers["R"][r],
                modifiers["UG"][r],
                modifiers["GS"][r],
                modifiers["GI"][r],
                modifiers["S"][r] * vdd_v + modifiers["I"][r],
            )
            for r in range(5)
        ]

    def _convert_one(self, rng: int, adc: int) -> float:
        """Convert one `(range, adc)` pair into calibrated current in amperes."""
        offset, mult, ug, gs, gi, si = self._coeffs[rng]
        scaled = (adc - offset) * mult
        val = float(ug * (scaled * (gs * scaled + gi) + si))
        prev_avg, prev_avg4 = self.rolling_avg, self.rolling_avg4
        self.rolling_avg = (
            val
            if self.rolling_avg is None
            else self.SPIKE_ALPHA * val + (1.0 - self.SPIKE_ALPHA) * self.rolling_avg
        )
        self.rolling_avg4 = (
            val
            if self.rolling_avg4 is None
            else self.SPIKE_ALPHA5 * val + (1.0 - self.SPIKE_ALPHA5) * self.rolling_avg4
        )
        if self.prev_range is None:
            self.prev_range = rng
        if self.prev_range != rng or self.after_spike > 0:
            if self.prev_range != rng:
                self.consecutive_range_samples = 0
                self.after_spike = self.SPIKE_SAMPLES
            else:
                self.consecutive_range_samples += 1
            if rng == 4:
                if self.consecutive_range_samples < 2:
                    self.rolling_avg, self.rolling_avg4 = prev_avg, prev_avg4
                val = float(self.rolling_avg4 or val)
            else:
                val = float(self.rolling_avg or val)
            self.after_spike -= 1
        self.prev_range = rng
        return val

    def feed(self, data: bytes) -> Iterator[float]:
        """Yield calibrated current in amperes for each complete 4-byte sample."""
        merged = self._remainder + data
        count = len(merged) // SAMPLE_SIZE
        self._remainder = merged[count * SAMPLE_SIZE:]
        for (word,) in struct.iter_unpack("<I", merged[: count * SAMPLE_SIZE]):
            adc = ((word >> ADC_SHIFT) & ADC_MASK) * 4
            rng = min(4, (word >> RANGE_SHIFT) & RANGE_MASK)
            yield self._convert_one(rng, adc)
