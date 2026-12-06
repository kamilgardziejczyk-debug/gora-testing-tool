"""Schema, completeness, and timestamp validators for HALO Firebase RTDB nodes."""

from __future__ import annotations

import base64
import binascii
import math
import struct
from dataclasses import dataclass, field
from typing import Any

from .client import FirebaseRtdbClient, TimelineRecord
from .dut_context import DutIdentity

NODE_NAMES = (
    "firmware",
    "device_stats",
    "locations",
    "biometrics",
    "raw_ecg",
    "raw_imu",
    "raw_bioz",
    "raw_mag",
)

# Names of the `device_stats` data array, by index. Indices 2-39 are the
# firmware's device_health CSV columns 1-38 (cloud_at.c, device_health_csv_to_telemetry).
# agnss_stage/upload_stage: furthest enum lte_stage reached (6 = PDN up).
# Modem values are raw AT indices: rsrp 0-97 (dBm = rsrp - 140), 256 = not
# read; snr 128 = not read; reg_status is the +CEREG stat (1 home, 5 roaming);
# cell_id/band 0 = unknown.
DEVICE_STATS_FIELDS: tuple[str, ...] = (
    "schema", "window_s", "cycle_seq", "uptime_s", "reset_count", "reset_reason",
    "agnss_stage", "agnss_err", "upload_stage", "upload_err", "upload_reg_ms",
    "rsrp", "snr", "reg_status", "cell_id", "band", "prev_rf_on_s", "prev_http_reqs",
    "prev_http_fails", "modem_power_cycles", "battery_mv", "gnss_attempts", "gnss_fix",
    "gnss_ttff_s", "gnss_agnss", "cereg_seen", "recovery_tried", "recovery_err",
    "cops_mode", "scan_ops", "modem_latch_recoveries", "imu_fifo_overruns",
    "chg_state", "chg_connects", "chg_on_s", "plmn", "emm_cause", "esm_cause",
    "sim_state", "modem_event",
)

# `biometrics` data array, as written by the firmware (cloud_at.c,
# biometrics_stats_csv_to_telemetry). Triples are window mean/min/max.
# `pressure_pa` is missing from records written by older firmware.
BIOMETRICS_FIELDS: tuple[str, ...] = (
    "schema", "window_s",
    "hr", "hr_min", "hr_max", "hr_valid_ratio",
    "ecg_quality", "ecg_quality_min", "ecg_quality_max",
    "resp_rate", "resp_rate_min", "resp_rate_max",
    "resp_conf", "resp_conf_min", "resp_conf_max",
    "calories", "calories_min", "calories_max",
    "speed", "speed_min", "speed_max",
    "pitch", "pitch_min", "pitch_max",
    "roll", "roll_min", "roll_max",
    "accel_mag", "accel_mag_min", "accel_mag_max",
    "accel_x", "accel_x_min", "accel_x_max",
    "accel_y", "accel_y_min", "accel_y_max",
    "accel_z", "accel_z_min", "accel_z_max",
    "skin_temp_c", "transitions", "lead_state",
    "hr_scg", "hr_scg_min", "hr_scg_max",
    "hr_scg_conf", "hr_scg_conf_min", "hr_scg_conf_max",
    "hr_scg_rms_mg", "hrv_rmssd_ms", "hrv_valid_ratio",
    "pressure_pa",
)

RAW_SPECS: dict[str, tuple[int, int, int, int]] = {
    "raw_ecg": (440, 560, 3500, 6500),
    "raw_imu": (440, 560, 3500, 6500),
    "raw_bioz": (420, 540, 24000, 36000),
    # PCB v2 BMM350: 4 s at 25 Hz of int16 x,y,z (6 B per sample) = 600 B.
    # Raw keys and "end" are whole seconds (the firmware drops the ms), so a
    # 4 s batch reads as 3, 4 or 5 s.
    "raw_mag": (540, 660, 2900, 5100),
}

# raw_mag samples are int16 x,y,z in 0.1 uT, little endian, interleaved
RAW_MAG_SAMPLE_BYTES = 6
RAW_MAG_LSB_UT = 0.1


def decode_raw_mag(raw: bytes) -> list[tuple[float, float, float]]:
    """Decode a `raw_mag` payload into (x, y, z) samples in uT."""
    n = len(raw) // RAW_MAG_SAMPLE_BYTES
    vals = struct.unpack(f"<{n * 3}h", raw[: n * RAW_MAG_SAMPLE_BYTES])
    return [
        (vals[i] * RAW_MAG_LSB_UT, vals[i + 1] * RAW_MAG_LSB_UT, vals[i + 2] * RAW_MAG_LSB_UT)
        for i in range(0, len(vals), 3)
    ]


def raw_mag_summary(raw: bytes) -> dict[str, Any]:
    """Sample count, mean x/y/z, mean |B| and its spread, all in uT."""
    samples = decode_raw_mag(raw)
    if not samples:
        return {"samples": 0}
    n = len(samples)
    mags = [math.sqrt(x * x + y * y + z * z) for x, y, z in samples]
    b_mean = sum(mags) / n
    return {
        "samples": n,
        "mean_ut": [round(sum(s[i] for s in samples) / n, 2) for i in range(3)],
        "b_ut": round(b_mean, 2),
        "b_std_ut": round(math.sqrt(sum((m - b_mean) ** 2 for m in mags) / n), 3),
        "all_zero": all(x == 0 and y == 0 and z == 0 for x, y, z in samples),
    }


@dataclass(frozen=True)
class NodeValidationReport:
    """Structured result of validating one Firebase RTDB node for one device."""

    node: str
    device_id: str
    count: int
    payload_valid: bool
    timestamps_valid: bool
    latest_valid: bool
    seq_contiguous: bool
    epoch_leaks: int
    fix_count: int
    boot_times_valid: bool = True
    cycle_seqs: list[int] = field(default_factory=list)
    timestamps_ms: list[int] = field(default_factory=list)
    min_gap_s: float = 0.0
    max_gap_s: float = 0.0
    max_skew_s: float = 0.0
    errors: list[str] = field(default_factory=list)
    records: list[dict[str, Any]] = field(default_factory=list)

    @property
    def valid(self) -> bool:
        """True when both payload schema and timestamps passed without error."""
        return self.payload_valid and self.timestamps_valid


def _is_num(value: Any) -> bool:
    """Return True when `value` is an int or float (excluding bool)."""
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _check_timeline_timestamps(
    records: list[TimelineRecord],
    since_ms: int,
    now_ms: int,
    max_skew_s: float,
    epoch_leaks: int,
) -> tuple[bool, float, float, float, list[str]]:
    """Verify epoch leaks, window bounds, monotonicity, and inter-record gaps."""
    errors: list[str] = []
    if epoch_leaks > 0:
        errors.append(f"found {epoch_leaks} pre-sync record(s) in 1970-01")

    ts_list = [rec.ts_ms for rec in records]
    limit_ms = now_ms + int(max_skew_s * 1000.0)
    max_observed_skew_s = 0.0

    for rec in records:
        if rec.ts_ms > now_ms:
            skew_s = (rec.ts_ms - now_ms) / 1000.0
            max_observed_skew_s = max(max_observed_skew_s, skew_s)
        if rec.ts_ms < since_ms or rec.ts_ms > limit_ms:
            errors.append(f"{rec.key} outside window [{since_ms}, {limit_ms}]")

    gaps_s: list[float] = []
    for prev_ts, next_ts in zip(ts_list, ts_list[1:]):
        if next_ts <= prev_ts:
            errors.append(f"non-monotonic timestamps: {prev_ts} -> {next_ts}")
        gaps_s.append((next_ts - prev_ts) / 1000.0)

    min_gap = min(gaps_s) if gaps_s else 0.0
    max_gap = max(gaps_s) if gaps_s else 0.0
    return (len(errors) == 0, min_gap, max_gap, round(max_observed_skew_s, 3), errors)


def _firmware_errors(fw: dict[str, Any], identity: DutIdentity) -> list[str]:
    """Collect schema and version mismatch errors for `devices/<id>/firmware`."""
    errors: list[str] = []
    for key in ("app_firmware_version", "slm_firmware_version", "modem_firmware_version"):
        if not isinstance(fw.get(key), str) or not fw[key].strip():
            errors.append(f"missing or empty {key}")
    if fw.get("biometrics_schema") != 1:
        errors.append(f"biometrics_schema={fw.get('biometrics_schema')!r} != 1")
    if fw.get("device_stats_schema") != 1:
        errors.append(f"device_stats_schema={fw.get('device_stats_schema')!r} != 1")
    expected = (
        ("app_firmware_version", identity.app_version),
        ("slm_firmware_version", identity.slm_version),
        ("modem_firmware_version", identity.modem_version),
    )
    for field_name, exp_val in expected:
        if exp_val and fw.get(field_name) != exp_val:
            errors.append(f"{field_name}={fw.get(field_name)!r} != DUT {exp_val!r}")
    return errors


def _validate_firmware_node(
    client: FirebaseRtdbClient,
    device_id: str,
    identity: DutIdentity,
) -> NodeValidationReport:
    """Validate `devices/<device_id>/firmware` schema and boot version strings."""
    fw = client.fetch_firmware(device_id)
    if fw is None:
        return NodeValidationReport(
            "firmware", device_id, 0, False, True, False, True, 0, 0,
            errors=["devices/<id>/firmware missing"],
        )
    errors = _firmware_errors(fw, identity)
    ok = len(errors) == 0
    return NodeValidationReport(
        "firmware", device_id, 1, ok, True, ok, True, 0, 0, errors=errors
    )


def _validate_latest_snapshot(
    latest: dict[str, Any] | None,
    expected_ts_ms: int | None,
    max_skew_s: float,
    require_battery: bool,
) -> tuple[bool, list[str]]:
    """Validate `<node>/<id>/latest` cache timestamps (in ms) and required fields."""
    if expected_ts_ms is None:
        return (True, [])
    if latest is None:
        return (False, ["latest snapshot missing"])

    errors: list[str] = []
    cap = latest.get("captured_at")
    upl = latest.get("uploaded_at")
    if not isinstance(cap, int) or not isinstance(upl, int):
        errors.append(f"latest timestamps invalid: captured_at={cap!r}, uploaded_at={upl!r}")
    else:
        if cap != expected_ts_ms:
            errors.append(f"latest.captured_at={cap} != newest record {expected_ts_ms}")
        if cap > upl + int(max_skew_s * 1000.0):
            errors.append(f"latest.captured_at={cap} > uploaded_at={upl}")

    if require_battery:
        bat = latest.get("battery_mv")
        if not _is_num(bat) or not 2500 <= float(bat) <= 4500:
            errors.append(f"latest.battery_mv={bat!r} out of [2500, 4500]")
    else:
        if latest.get("schema_version") != 1 or latest.get("source") != "gnss":
            errors.append("latest location missing schema_version=1 or source='gnss'")
    return (len(errors) == 0, errors)


# How far apart two `device_stats` records of one boot may put that boot's start.
# Firebase keys are whole seconds and uptime_s is truncated, so 1-2 s is normal;
# a CCLK resync can move the clock by a few more. A record converted with the
# wrong boot's offset is off by at least one boot (minutes on the bench).
BOOT_START_TOLERANCE_S = 10.0


def _boot_starts(rows: list[dict[str, Any]]) -> dict[int, list[tuple[float, float]]]:
    """Group `(boot_start_s, ts_s)` per `reset_count`, from rows with numeric fields."""
    boots: dict[int, list[tuple[float, float]]] = {}
    for row in rows:
        rc, up = row.get("reset_count"), row.get("uptime_s")
        if not isinstance(rc, int) or isinstance(rc, bool) or not _is_num(up):
            continue
        ts_s = row["ts_ms"] / 1000.0
        boots.setdefault(rc, []).append((ts_s - float(up), ts_s))
    return boots


def check_boot_times(rows: list[dict[str, Any]]) -> list[str]:
    """Check that `device_stats` timestamps agree with the boot they were recorded in.

    Each record carries `reset_count` (which boot) and `uptime_s` (when in that
    boot), so `ts - uptime_s` is the Unix time that boot started. It must be the
    same for every record of a boot, and a boot's records must all predate the
    start of the next boot. A record stored before a reset and converted to Unix
    time after it with the new boot's offset (HALO-172) breaks both rules."""
    boots = _boot_starts(rows)
    errors: list[str] = []
    for rc in sorted(boots):
        starts = [start for start, _ in boots[rc]]
        spread = max(starts) - min(starts)
        if spread > BOOT_START_TOLERANCE_S:
            errors.append(
                f"reset_count={rc}: records disagree on the boot start by {spread:.0f} s "
                f"(a record converted with another boot's time offset)"
            )
    ordered = sorted(boots)
    for prev, nxt in zip(ordered, ordered[1:]):
        last_ts = max(ts for _, ts in boots[prev])
        next_start = min(start for start, _ in boots[nxt])
        if last_ts > next_start + BOOT_START_TOLERANCE_S:
            errors.append(
                f"reset_count={prev}: record at {last_ts:.0f} is {last_ts - next_start:.0f} s "
                f"after boot reset_count={nxt} started at {next_start:.0f}"
            )
    return errors


def _check_device_stats_records(
    records: list[TimelineRecord],
) -> tuple[bool, list[int], int, list[str]]:
    """Validate `device_stats` arrays (>= 32 elements) and extract `cycle_seq` and fixes.

    Firmware keeps indices 0-31 stable and appends new fields at the end under
    the same schema version (charger 32-34, connectivity 35-39 in 0.7.0), so
    only the stable prefix is checked here."""
    errors: list[str] = []
    seqs: list[int] = []
    fixes = 0
    for rec in records:
        data = rec.payload.get("data") if isinstance(rec.payload, dict) else None
        if not isinstance(data, list) or len(data) < 32:
            errors.append(f"{rec.key}: expected data array with >= 32 elements")
            continue
        if data[0] != 1 or not _is_num(data[1]) or data[1] <= 0:
            errors.append(f"{rec.key}: invalid schema/interval header {data[:2]!r}")
        if not isinstance(data[2], int) or isinstance(data[2], bool) or data[2] < 1:
            errors.append(f"{rec.key}: invalid cycle_seq {data[2]!r}")
        else:
            seqs.append(data[2])
        if not _is_num(data[20]) or not 2500 <= float(data[20]) <= 4500:
            errors.append(f"{rec.key}: battery_mv={data[20]!r} out of range")
        if data[22] == 1:
            fixes += 1
    return (len(errors) == 0, seqs, fixes, errors)


def _check_locations_records(
    records: list[TimelineRecord],
) -> tuple[bool, int, int | None, list[str]]:
    """Validate `locations` timeline objects and track newest fix timestamp."""
    errors: list[str] = []
    fixes = 0
    last_fix_s: int | None = None
    required = ("fix", "latitude", "longitude", "accuracy_m", "altitude_m", "speed_mps", "ttff_s")
    for rec in records:
        obj = rec.payload
        if not isinstance(obj, dict) or any(k not in obj for k in required):
            errors.append(f"{rec.key}: missing required location keys")
            continue
        fix = obj["fix"]
        lat, lon, acc = obj["latitude"], obj["longitude"], obj["accuracy_m"]
        if fix not in (0, 1) or not (_is_num(lat) and _is_num(lon) and _is_num(acc)):
            errors.append(f"{rec.key}: non-numeric or invalid fix/coords")
            continue
        if fix == 1:
            fixes += 1
            last_fix_s = rec.ts_ms
            if not (-90.0 <= float(lat) <= 90.0 and -180.0 <= float(lon) <= 180.0):
                errors.append(f"{rec.key}: coordinates out of range ({lat}, {lon})")
            if abs(float(lat)) < 1e-4 and abs(float(lon)) < 1e-4:
                errors.append(f"{rec.key}: fix=1 with null-island (0, 0) coordinates")
            if not 0.0 < float(acc) < 1000.0:
                errors.append(f"{rec.key}: fix=1 accuracy_m={acc} out of (0, 1000)")
    return (len(errors) == 0, fixes, last_fix_s, errors)


# Index 51 of the `biometrics` array: BMP581 pressure in Pa (PCB v2),
# -1 when not read (PCB v1, barometer off, failed read). Older firmware
# sends 51 elements, without it.
BIOMETRICS_PRESSURE_PA_RANGE = (90_000, 110_000)


def _check_biometrics_records(records: list[TimelineRecord]) -> tuple[bool, list[str]]:
    """Validate 51/52-element `biometrics` window arrays and 2-element `rest` arrays."""
    errors: list[str] = []
    for rec in records:
        if not isinstance(rec.payload, dict):
            errors.append(f"{rec.key}: biometric payload is not an object")
            continue
        data = rec.payload.get("data")
        rest = rec.payload.get("rest")
        if not isinstance(data, list) or len(data) not in (51, 52):
            errors.append(f"{rec.key}: expected 51 or 52-element data array")
            continue
        if data[0] != 1 or not _is_num(data[1]) or data[1] <= 0:
            errors.append(f"{rec.key}: invalid biometric header {data[:2]!r}")
        if data[41] not in (0, 1):
            errors.append(f"{rec.key}: invalid lead_state={data[41]!r}")
        if len(data) == 52:
            lo, hi = BIOMETRICS_PRESSURE_PA_RANGE
            if data[51] != -1 and not (_is_num(data[51]) and lo <= data[51] <= hi):
                errors.append(f"{rec.key}: invalid pressure_pa={data[51]!r}")
        if not isinstance(rest, list) or len(rest) != 2:
            errors.append(f"{rec.key}: expected 2-element rest array")
    return (len(errors) == 0, errors)


def _check_raw_records(
    node: str,
    records: list[TimelineRecord],
) -> tuple[bool, list[str], list[str]]:
    """Validate base64 payload integrity, int16 byte bounds, and `end - start` duration."""
    min_bytes, max_bytes, min_dur_ms, max_dur_ms = RAW_SPECS[node]
    payload_errors: list[str] = []
    ts_errors: list[str] = []
    for rec in records:
        if not isinstance(rec.payload, dict):
            payload_errors.append(f"{rec.key}: raw payload is not an object")
            continue
        raw_b64 = rec.payload.get("data")
        end_ms = rec.payload.get("end")
        if not isinstance(raw_b64, str) or not raw_b64:
            payload_errors.append(f"{rec.key}: missing base64 'data'")
        else:
            try:
                decoded = base64.b64decode(raw_b64, validate=True)
                nbytes = len(decoded)
                if nbytes % 2 != 0 or not min_bytes <= nbytes <= max_bytes:
                    payload_errors.append(
                        f"{rec.key}: decoded {nbytes}B outside even [{min_bytes}, {max_bytes}]B"
                    )
                elif node == "raw_mag":
                    if nbytes % RAW_MAG_SAMPLE_BYTES != 0:
                        payload_errors.append(
                            f"{rec.key}: {nbytes}B is not whole x,y,z int16 samples"
                        )
                    elif raw_mag_summary(decoded)["all_zero"]:
                        payload_errors.append(f"{rec.key}: all samples are zero")
            except (binascii.Error, ValueError) as exc:
                payload_errors.append(f"{rec.key}: invalid base64 ({exc})")
        if not isinstance(end_ms, int) or isinstance(end_ms, bool):
            ts_errors.append(f"{rec.key}: invalid 'end' timestamp {end_ms!r}")
        else:
            dur = end_ms - rec.ts_ms
            if not min_dur_ms <= dur <= max_dur_ms:
                ts_errors.append(
                    f"{rec.key}: duration {dur}ms outside [{min_dur_ms}, {max_dur_ms}]"
                )
    return (len(payload_errors) == 0, payload_errors, ts_errors)


def _dispatch_payload_checks(
    client: FirebaseRtdbClient,
    node: str,
    device_id: str,
    records: list[TimelineRecord],
    max_skew_s: float,
) -> tuple[bool, bool, list[int], int, list[str], list[str]]:
    """Run node-specific schema and `latest` cache checks on `records`."""
    if node == "device_stats":
        pay_ok, seqs, fixes, pay_errs = _check_device_stats_records(records)
        exp_ms = records[-1].ts_ms if records else None
        lat_ok, lat_errs = _validate_latest_snapshot(
            client.fetch_latest(node, device_id), exp_ms, max_skew_s, require_battery=True
        )
        return (pay_ok, lat_ok, seqs, fixes, pay_errs, lat_errs)
    if node == "locations":
        pay_ok, fixes, last_fix_s, pay_errs = _check_locations_records(records)
        lat_ok, lat_errs = _validate_latest_snapshot(
            client.fetch_latest(node, device_id), last_fix_s, max_skew_s, require_battery=False
        )
        return (pay_ok, lat_ok, [], fixes, pay_errs, lat_errs)
    if node == "biometrics":
        pay_ok, pay_errs = _check_biometrics_records(records)
        return (pay_ok, True, [], 0, pay_errs, [])
    pay_ok, pay_errs, raw_ts_errs = _check_raw_records(node, records)
    return (pay_ok, True, [], 0, pay_errs, raw_ts_errs)


def named_records(node: str, records: list[TimelineRecord]) -> list[dict[str, Any]]:
    """Return `device_stats`/`locations`/`biometrics` records as dicts with named fields.

    Every dict carries `ts_ms`. `raw_mag` records are decoded into a summary
    (`samples`, `mean_ut`, `b_ut`, `b_std_ut`, `end`). Other nodes return an
    empty list: their payloads are raw sensor chunks with nothing to assert on
    field by field."""
    named: list[dict[str, Any]] = []
    for rec in records:
        payload = rec.payload if isinstance(rec.payload, dict) else {}
        if node == "device_stats":
            data = payload.get("data")
            if not isinstance(data, list):
                continue
            row: dict[str, Any] = dict(zip(DEVICE_STATS_FIELDS, data))
        elif node == "biometrics":
            data = payload.get("data")
            if not isinstance(data, list):
                continue
            row = dict(zip(BIOMETRICS_FIELDS, data))
        elif node == "locations":
            row = dict(payload)
        elif node == "raw_mag":
            try:
                raw = base64.b64decode(payload.get("data", ""), validate=True)
            except (binascii.Error, ValueError, TypeError):
                continue
            row = raw_mag_summary(raw)
            row["end"] = payload.get("end")
        else:
            continue
        row["ts_ms"] = rec.ts_ms
        named.append(row)
    return named


def validate_node(
    client: FirebaseRtdbClient,
    node: str,
    device_id: str,
    since_ms: int,
    now_ms: int,
    max_skew_s: float = 120.0,
    identity: DutIdentity | None = None,
) -> NodeValidationReport:
    """Fetch and validate one HALO Firebase node against schema and time rules."""
    if node not in NODE_NAMES:
        raise ValueError(f"Unknown Firebase node {node!r}; expected one of {NODE_NAMES}")
    if node == "firmware":
        return _validate_firmware_node(client, device_id, identity or DutIdentity())

    until_ms = now_ms + int(max_skew_s * 1000.0)
    records = client.fetch_timeline(node, device_id, since_ms, until_ms)
    leaks = client.count_epoch_leaks(node, device_id)
    ts_ok, min_gap, max_gap, skew, ts_errs = _check_timeline_timestamps(
        records, since_ms, now_ms, max_skew_s, leaks
    )
    pay_ok, lat_ok, seqs, fixes, pay_errs, extra_ts_errs = _dispatch_payload_checks(
        client, node, device_id, records, max_skew_s
    )
    ts_errs.extend(extra_ts_errs)
    rows = named_records(node, records)
    boot_errs = check_boot_times(rows) if node == "device_stats" else []
    ts_errs.extend(boot_errs)
    contiguous = all(b == a + 1 for a, b in zip(seqs, seqs[1:]))
    return NodeValidationReport(
        node=node,
        device_id=device_id,
        count=len(records),
        payload_valid=pay_ok,
        timestamps_valid=ts_ok and len(ts_errs) == 0,
        latest_valid=lat_ok,
        seq_contiguous=contiguous,
        epoch_leaks=leaks,
        fix_count=fixes,
        boot_times_valid=len(boot_errs) == 0,
        cycle_seqs=seqs,
        timestamps_ms=[rec.ts_ms for rec in records],
        min_gap_s=round(min_gap, 3),
        max_gap_s=round(max_gap, 3),
        max_skew_s=skew,
        errors=pay_errs + ts_errs,
        records=rows,
    )
