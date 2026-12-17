"""Decode HALO (Equihealth) sensor streams received over the Nordic UART Service.

The firmware frames every BLE packet the same way (src/modules/ble/ble_protocol.c):

    0x77 0x77 | packet_id (u16 BE) | payload_len (u16 BE) | payload | crc (u16 BE)

with the CRC computed by Zephyr's `crc16_ccitt(0, ...)` over the header and the
payload. A packet longer than the ATT MTU is split over several notifications,
and the same TX characteristic also carries the firmware log as plain text, so
a capture is treated as one byte stream: frames are found by their SOF and
accepted only when the CRC matches.

Stream payloads (all little endian):

    S1 ECG    int16 samples, uV
    S3 IMU    int16 x, y, z, accelerometer in mg (IMU_BLE_SCALE = 1000 on g)
    S4 BioZ   32 int16 samples (32 Hz), then int32 pressure_pa (Equihealth_App
              PR #137; older firmware sends the 64 B of samples only)
    S5 mag    int16 x, y, z in 0.1 uT

`summarize()` turns one capture into the variables a scenario validates.
Plain Python on purpose: the gora image has no numpy.
"""

from __future__ import annotations

import math
import struct
from typing import Iterable, NamedTuple

SOF = b"\x77\x77"
HEADER_LEN = 6
CRC_LEN = 2
# The firmware's BLE FIFO buffer is 512 B, so no valid frame is longer.
MAX_PAYLOAD_LEN = 512 - HEADER_LEN - CRC_LEN
# High byte of every packet id in ble_protocol.h ('C', 'F', 'I', 'L', 'N', 'S'),
# plus 0x00 for a NAK.
PACKET_ID_PREFIXES = frozenset({0x00, 0x43, 0x46, 0x49, 0x4C, 0x4E, 0x53})

PACKET_IDS = {"S1": 0x5331, "S2": 0x5332, "S3": 0x5333, "S4": 0x5334, "S5": 0x5335}

BIOZ_SAMPLES = 32
BIOZ_PRESSURE_LEN = 4

# Variables every stream offers, then each stream's own.
COMMON_VARIABLES = ("packets", "crc_errors", "payload_bytes", "samples", "duration_s", "rate_hz")
STREAM_VARIABLES = {
    "S1": COMMON_VARIABLES + ("ecg_min_uv", "ecg_max_uv", "ecg_pp_uv", "beats", "hr_bpm"),
    "S3": COMMON_VARIABLES + ("acc_g", "acc_g_min", "acc_g_max", "acc_x_g", "acc_y_g", "acc_z_g"),
    "S4": COMMON_VARIABLES + ("bioz_mean", "bioz_min", "bioz_max", "pressure_pa", "pressure_values"),
    "S5": COMMON_VARIABLES + ("b_ut", "b_std_ut", "mag_x_ut", "mag_y_ut", "mag_z_ut"),
}


class Frame(NamedTuple):
    packet_id: int
    payload: bytes
    time_s: float  # arrival of the notification that completed the frame


def crc16_ccitt(data: bytes, crc: int = 0) -> int:
    """Zephyr `crc16_ccitt()`: reflected polynomial 0x8408, no final XOR."""
    for byte in data:
        e = (crc ^ byte) & 0xFF
        f = (e ^ (e << 4)) & 0xFF
        crc = ((crc >> 8) ^ (f << 8) ^ (f << 3) ^ (f >> 4)) & 0xFFFF
    return crc


def build_frame(packet_id: int, payload: bytes) -> bytes:
    """Frame `payload` the way the firmware does (used by tests and tooling)."""
    head = SOF + struct.pack(">HH", packet_id, len(payload)) + payload
    return head + struct.pack(">H", crc16_ccitt(head))


class FrameParser:
    """Incremental frame finder over a stream of notifications.

    `crc_errors` counts SOF candidates whose header and length looked valid but
    whose CRC did not match; a lone 0x77 0x77 inside log text usually fails the
    length check first and is skipped silently.
    """

    def __init__(self) -> None:
        self._buf = bytearray()
        self.crc_errors = 0

    def feed(self, data: bytes, time_s: float) -> list[Frame]:
        self._buf += data
        return self._parse(time_s, final=False)

    def flush(self, time_s: float) -> list[Frame]:
        """End of capture: a SOF inside log text that announced a long payload
        may still be holding back real frames behind it, so skip past any
        incomplete candidate instead of waiting for more bytes."""
        return self._parse(time_s, final=True)

    def _parse(self, time_s: float, final: bool) -> list[Frame]:
        frames: list[Frame] = []
        while True:
            start = self._buf.find(SOF)
            if start < 0:
                # Keep a trailing 0x77: it may be the first half of a SOF.
                del self._buf[: max(0, len(self._buf) - 1)]
                return frames
            del self._buf[:start]
            if len(self._buf) < HEADER_LEN:
                if final:
                    self._buf.clear()
                return frames
            packet_id, length = struct.unpack_from(">HH", self._buf, 2)
            if length > MAX_PAYLOAD_LEN or (packet_id >> 8) not in PACKET_ID_PREFIXES:
                del self._buf[:1]
                continue
            total = HEADER_LEN + length + CRC_LEN
            if len(self._buf) < total:
                if not final:
                    return frames
                del self._buf[:1]
                continue
            body = bytes(self._buf[: HEADER_LEN + length])
            (crc,) = struct.unpack_from(">H", self._buf, HEADER_LEN + length)
            if crc16_ccitt(body) != crc:
                self.crc_errors += 1
                del self._buf[:1]
                continue
            frames.append(Frame(packet_id, body[HEADER_LEN:], time_s))
            del self._buf[:total]


def _int16s(payload: bytes) -> list[int]:
    n = len(payload) // 2
    return list(struct.unpack(f"<{n}h", payload[: n * 2]))


def _mean(values: list[float]) -> float | None:
    return sum(values) / len(values) if values else None


def _std(values: list[float]) -> float | None:
    if len(values) < 2:
        return None
    m = sum(values) / len(values)
    return math.sqrt(sum((v - m) ** 2 for v in values) / (len(values) - 1))


def _percentile(values: list[float], q: float) -> float:
    s = sorted(values)
    k = (len(s) - 1) * q / 100.0
    lo, hi = math.floor(k), math.ceil(k)
    return s[lo] + (s[hi] - s[lo]) * (k - lo)


def _rnd(value: float | None, digits: int = 3) -> float | None:
    return None if value is None else round(value, digits)


def heart_rate(samples: list[int], fs: float) -> tuple[int, float | None]:
    """R peaks and HR from an ECG trace: baseline removal, then a threshold on
    the dominant polarity with a 0.3 s refractory period (HR up to 200 bpm).

    Returns (beats, bpm); bpm is None with fewer than 3 beats.
    """
    if fs <= 0 or len(samples) < int(2 * fs):
        return 0, None
    half = max(1, int(0.25 * fs))
    # Moving average over +/- 0.25 s as the baseline, from a running sum.
    acc = [0]
    for v in samples:
        acc.append(acc[-1] + v)
    x = []
    for i, v in enumerate(samples):
        a, b = max(0, i - half), min(len(samples), i + half + 1)
        x.append(v - (acc[b] - acc[a]) / (b - a))
    hi, lo = _percentile(x, 99.5), _percentile(x, 0.5)
    sign = 1 if hi >= -lo else -1
    level = 0.5 * (hi if sign > 0 else -lo)
    if level <= 0:
        return 0, None
    refractory = int(0.3 * fs)
    peaks: list[int] = []
    i = 0
    while i < len(x):
        if sign * x[i] >= level:
            end = min(len(x), i + refractory)
            j = max(range(i, end), key=lambda k: sign * x[k])
            if not peaks or j - peaks[-1] >= refractory:
                peaks.append(j)
            i = j + refractory
        else:
            i += 1
    if len(peaks) < 3:
        return len(peaks), None
    rr = sorted(b - a for a, b in zip(peaks, peaks[1:]))
    return len(peaks), 60.0 * fs / rr[len(rr) // 2]


def summarize(stream: str, frames: Iterable[Frame], crc_errors: int = 0) -> dict[str, object]:
    """Validation variables for one capture of `stream` (S1, S3, S4 or S5)."""
    if stream not in STREAM_VARIABLES:
        raise ValueError(f"unknown HALO stream {stream!r}; expected one of {', '.join(STREAM_VARIABLES)}")
    wanted = PACKET_IDS[stream]
    mine = [f for f in frames if f.packet_id == wanted]
    out: dict[str, object] = {name: None for name in STREAM_VARIABLES[stream]}
    out.update(packets=len(mine), crc_errors=crc_errors,
               payload_bytes=sorted({len(f.payload) for f in mine}), samples=0,
               duration_s=0.0, rate_hz=None)
    if not mine:
        return out

    if stream == "S4":
        per_packet = [_int16s(f.payload[: BIOZ_SAMPLES * 2]) for f in mine]
    elif stream in ("S3", "S5"):
        per_packet = [[tuple(v[i:i + 3]) for i in range(0, len(v) - 2, 3)] for v in (_int16s(f.payload) for f in mine)]
    else:
        per_packet = [_int16s(f.payload) for f in mine]
    counts = [len(p) for p in per_packet]
    flat = [s for p in per_packet for s in p]
    span = mine[-1].time_s - mine[0].time_s
    out["samples"] = len(flat)
    out["duration_s"] = round(span, 3)
    # Samples between the first and the last packet's arrival.
    if span > 0:
        out["rate_hz"] = round((sum(counts) - counts[-1]) / span, 2)

    if stream == "S1":
        out.update(ecg_min_uv=min(flat), ecg_max_uv=max(flat),
                   ecg_pp_uv=round(_percentile(flat, 98) - _percentile(flat, 2), 1))
        if out["rate_hz"]:
            beats, bpm = heart_rate(flat, out["rate_hz"])
            out.update(beats=beats, hr_bpm=_rnd(bpm, 1))
    elif stream == "S3":
        mags = [math.sqrt(x * x + y * y + z * z) / 1000.0 for x, y, z in flat]
        out.update(acc_g=_rnd(_mean(mags)), acc_g_min=_rnd(min(mags)), acc_g_max=_rnd(max(mags)),
                   acc_x_g=_rnd(_mean([v[0] / 1000.0 for v in flat])),
                   acc_y_g=_rnd(_mean([v[1] / 1000.0 for v in flat])),
                   acc_z_g=_rnd(_mean([v[2] / 1000.0 for v in flat])))
    elif stream == "S4":
        pressures = [struct.unpack_from("<i", f.payload, BIOZ_SAMPLES * 2)[0]
                     for f in mine if len(f.payload) >= BIOZ_SAMPLES * 2 + BIOZ_PRESSURE_LEN]
        out.update(bioz_mean=_rnd(_mean(flat), 1), bioz_min=min(flat), bioz_max=max(flat),
                   pressure_pa=pressures[-1] if pressures else None,
                   pressure_values=sorted(set(pressures)))
    else:
        mags = [math.sqrt(x * x + y * y + z * z) / 10.0 for x, y, z in flat]
        out.update(b_ut=_rnd(_mean(mags), 2), b_std_ut=_rnd(_std(mags), 3),
                   mag_x_ut=_rnd(_mean([v[0] / 10.0 for v in flat]), 2),
                   mag_y_ut=_rnd(_mean([v[1] / 10.0 for v in flat]), 2),
                   mag_z_ut=_rnd(_mean([v[2] / 10.0 for v in flat]), 2))
    return out
