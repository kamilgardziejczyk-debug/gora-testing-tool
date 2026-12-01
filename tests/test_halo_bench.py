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
    _check_device_stats_records,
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
