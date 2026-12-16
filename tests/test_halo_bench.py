"""Tests for the HALO bench helpers: PPK2 power sequencing, Firebase checks.

Run with `python3 -m unittest discover tests` from the repository root.
"""

import os
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tools.firebase_rtdb.client import TimelineRecord  # noqa: E402
from tools.firebase_rtdb.validators import (  # noqa: E402
    DEVICE_STATS_FIELDS,
    _check_biometrics_records,
    _check_device_stats_records,
    check_boot_times,
    named_records,
)
from tools.ppk2 import device as ppk2_device  # noqa: E402
from tools.ppk2.protocol import (  # noqa: E402
    CMD_AVERAGE_STOP,
    CMD_DEVICE_RUNNING_SET,
    CMD_SET_POWER_MODE,
)


def stats_record(length, seq=1):
    """Build a `device_stats` record whose data array has `length` elements."""
    data = [0] * length
    data[0], data[1], data[2] = 1, 1200, seq
    if length > 20:
        data[20] = 3700
    return TimelineRecord(key=f"t_{seq}", ts_ms=seq, month="2026-12", payload={"data": data})


class DeviceStatsLengthTests(unittest.TestCase):
    def test_original_32_fields_accepted(self):
        ok, seqs, _, errors = _check_device_stats_records([stats_record(32)])
        self.assertTrue(ok, errors)
        self.assertEqual(seqs, [1])

    def test_appended_fields_accepted(self):
        # HALO 0.7.0 appends charger and connectivity fields (indices 32-39).
        ok, _, _, errors = _check_device_stats_records([stats_record(40)])
        self.assertTrue(ok, errors)

    def test_short_array_rejected(self):
        ok, _, _, errors = _check_device_stats_records([stats_record(31)])
        self.assertFalse(ok)
        self.assertIn(">= 32", errors[0])


def biometrics_record(length, pressure_pa=None):
    """Build a `biometrics` record whose data array has `length` elements."""
    data = [0] * length
    data[0], data[1], data[41] = 1, 600, 1
    if pressure_pa is not None:
        data[51] = pressure_pa
    return TimelineRecord(key="t_1", ts_ms=1, month="2026-12",
                          payload={"data": data, "rest": [0, 600]})


class BiometricsPressureTests(unittest.TestCase):
    def test_without_pressure_accepted(self):
        # Firmware before the BMP581 pressure field.
        ok, errors = _check_biometrics_records([biometrics_record(51)])
        self.assertTrue(ok, errors)

    def test_pressure_accepted(self):
        ok, errors = _check_biometrics_records([biometrics_record(52, 101325)])
        self.assertTrue(ok, errors)

    def test_pressure_not_read_accepted(self):
        ok, errors = _check_biometrics_records([biometrics_record(52, -1)])
        self.assertTrue(ok, errors)

    def test_pressure_out_of_range_rejected(self):
        for bad in (0, 101.325, 200000):
            ok, errors = _check_biometrics_records([biometrics_record(52, bad)])
            self.assertFalse(ok, bad)
            self.assertIn("pressure_pa", errors[0])


class NamedRecordsTests(unittest.TestCase):
    def test_device_stats_fields_named_by_index(self):
        rec = stats_record(40)
        rec.payload["data"][13] = 5
        rec.payload["data"][35] = 26003
        row = named_records("device_stats", [rec])[0]
        self.assertEqual(len(DEVICE_STATS_FIELDS), 40)
        self.assertEqual(row["reg_status"], 5)
        self.assertEqual(row["plmn"], 26003)
        self.assertEqual(row["battery_mv"], 3700)
        self.assertEqual(row["ts_ms"], rec.ts_ms)

    def test_short_device_stats_only_names_present_fields(self):
        row = named_records("device_stats", [stats_record(32)])[0]
        self.assertIn("imu_fifo_overruns", row)
        self.assertNotIn("plmn", row)

    def test_locations_keep_payload_fields(self):
        rec = TimelineRecord(key="t_1", ts_ms=1, month="2026-12",
                             payload={"fix": 1, "latitude": 54.3, "longitude": 18.5})
        self.assertEqual(named_records("locations", [rec])[0]["latitude"], 54.3)

    def test_raw_nodes_have_no_records(self):
        rec = TimelineRecord(key="t_1", ts_ms=1, month="2026-12", payload={"data": "AAAA"})
        self.assertEqual(named_records("raw_ecg", [rec]), [])


def boot_row(reset_count, uptime_s, ts_s):
    """A named `device_stats` row with only the fields the boot-time check reads."""
    return {"reset_count": reset_count, "uptime_s": uptime_s, "ts_ms": ts_s * 1000}


class BootTimesTests(unittest.TestCase):
    """HALO-172: records from before a reset must keep the time of their own boot."""

    BOOT1 = 1_796_131_500  # Unix s when boot reset_count=10 started
    BOOT2 = 1_796_131_900  # boot reset_count=11, after a 400 s boot and a power cut

    def test_records_of_two_boots_with_own_offsets_pass(self):
        rows = [
            boot_row(10, 30, self.BOOT1 + 30),
            boot_row(10, 330, self.BOOT1 + 331),  # 1 s of rounding is fine
            boot_row(11, 28, self.BOOT2 + 28),
        ]
        self.assertEqual(check_boot_times(rows), [])

    def test_previous_boot_record_with_new_offset_fails(self):
        # Old firmware: the cycle 2 record of boot 10 is uploaded after the reset
        # and converted with boot 11's offset.
        rows = [
            boot_row(10, 30, self.BOOT1 + 30),
            boot_row(10, 330, self.BOOT2 + 330),
            boot_row(11, 28, self.BOOT2 + 28),
        ]
        errors = check_boot_times(rows)
        self.assertTrue(any("reset_count=10: records disagree" in e for e in errors), errors)
        self.assertTrue(any("after boot reset_count=11 started" in e for e in errors), errors)

    def test_lone_previous_boot_record_with_new_offset_fails(self):
        # Only the re-sent record of boot 10 is in the window: the order rule catches it.
        rows = [boot_row(10, 330, self.BOOT2 + 330), boot_row(11, 28, self.BOOT2 + 28)]
        errors = check_boot_times(rows)
        self.assertEqual(len(errors), 1, errors)
        self.assertIn("after boot reset_count=11 started", errors[0])

    def test_rows_without_boot_fields_are_skipped(self):
        self.assertEqual(check_boot_times([{"ts_ms": 1000}, boot_row(3, 5, 100)]), [])


class FakeSerial:
    """Records writes; answers the metadata request with a minimal block."""

    def __init__(self):
        self.writes = []
        self.pending = b""
        self.is_open = True
        self.fd = -1

    @property
    def in_waiting(self):
        return len(self.pending)

    def write(self, data):
        self.writes.append(bytes(data))
        if data[0] == 0x19:
            self.pending = b"VDD: 3700\nEND\n"

    def read(self, size=1):
        out, self.pending = self.pending[:size], self.pending[size:]
        return out

    def flush(self):
        return None

    def close(self):
        self.is_open = False


class Ppk2PowerOnTests(unittest.TestCase):
    def open_device(self):
        fake = FakeSerial()
        with mock.patch.object(ppk2_device.serial, "Serial", return_value=fake), \
                mock.patch.object(ppk2_device, "discover_ppk2_port", return_value="/dev/ppk2"), \
                mock.patch.object(ppk2_device, "_clear_hupcl"):
            dev = ppk2_device.Ppk2Device(port="/dev/ppk2")
        return dev, fake

    def test_power_on_sent_separately_after_mode(self):
        # The PPK2 drops a DEVICE_RUNNING_SET sent right behind SET_POWER_MODE.
        dev, fake = self.open_device()
        with mock.patch.object(ppk2_device.time, "sleep") as sleep:
            dev.configure_source(3700, power_on=True)
        cmds = [w[0] for w in fake.writes]
        mode_at = cmds.index(CMD_SET_POWER_MODE)
        run_at = cmds.index(CMD_DEVICE_RUNNING_SET)
        self.assertEqual(cmds[run_at - 1], CMD_AVERAGE_STOP)
        self.assertGreater(run_at, mode_at)
        self.assertEqual(fake.writes[run_at], bytes([CMD_DEVICE_RUNNING_SET, 1]))
        self.assertIn(mock.call(0.1), sleep.call_args_list)


class FirebaseDeviceIdFallbackTests(unittest.TestCase):
    def test_env_used_when_log_has_no_id(self):
        from wrappers.firebase_expect_wrapper import DEVICE_ID_ENV, FirebaseExpectWrapper

        wrapper = FirebaseExpectWrapper(command_node=None)
        wrapper.log_session = None
        with mock.patch.dict(os.environ, {DEVICE_ID_ENV: "halo_0123456789abcdef"}):
            dev_id, _ = wrapper._resolve_identity()
        self.assertEqual(dev_id, "halo_0123456789abcdef")

    def test_missing_everywhere_raises(self):
        from wrappers.firebase_expect_wrapper import DEVICE_ID_ENV, FirebaseExpectWrapper

        wrapper = FirebaseExpectWrapper(command_node=None)
        wrapper.log_session = None
        env = {k: v for k, v in os.environ.items() if k != DEVICE_ID_ENV}
        with mock.patch.dict(os.environ, env, clear=True):
            with self.assertRaises(ValueError):
                wrapper._resolve_identity()


if __name__ == "__main__":
    unittest.main()
