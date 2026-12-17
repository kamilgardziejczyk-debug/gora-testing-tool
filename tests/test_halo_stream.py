"""Tests for the HALO BLE stream decoder and the !BleCentral `stream` action.

Frames are built the way the firmware builds them (CRC vectors taken from real
HALO captures), then cut into MTU-sized notifications and mixed with log text,
as they arrive on the NUS TX characteristic.

Run with `python3 -m unittest discover tests` from the repository root.
"""

import math
import struct
import sys
import unittest
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tools.ble_gatt.halo_stream import (  # noqa: E402
    PACKET_IDS,
    FrameParser,
    build_frame,
    crc16_ccitt,
    heart_rate,
    summarize,
)
from wrappers.ble_central_wrapper import BleCentralWrapper  # noqa: E402

LOG_TEXT = b"[00:00:18.148,282] <inf> led: Condition www.x 0x7777 ok\r\n"


def chunks(data: bytes, size: int = 20) -> list[bytes]:
    return [data[i:i + size] for i in range(0, len(data), size)]


def bioz_payload(samples, pressure_pa=None) -> bytes:
    payload = struct.pack("<32h", *samples)
    return payload if pressure_pa is None else payload + struct.pack("<i", pressure_pa)


def feed_all(notifications, period_s: float = 1.0):
    parser = FrameParser()
    frames = []
    for i, data in enumerate(notifications):
        frames += parser.feed(data, i * period_s)
    frames += parser.flush(len(notifications) * period_s)
    return frames, parser.crc_errors


class CrcTests(unittest.TestCase):
    def test_matches_firmware_packets(self):
        # C7 (start BioZ) and an S2 analyzer event captured from HALO v2.
        self.assertEqual(crc16_ccitt(bytes.fromhex("777743370000")), 0xC52E)
        s2 = bytes.fromhex("77775332001012000000" "0c000000" "01000000" "312b0f42")
        self.assertEqual(crc16_ccitt(s2), 0x1B47)

    def test_build_frame(self):
        self.assertEqual(build_frame(0x4337, b"").hex(), "777743370000c52e")


class ParserTests(unittest.TestCase):
    def test_split_frames_among_log_text(self):
        f1 = build_frame(PACKET_IDS["S3"], bytes(300))
        f2 = build_frame(PACKET_IDS["S4"], bioz_payload(range(32), 100091))
        stream = LOG_TEXT + f1 + LOG_TEXT + f2 + LOG_TEXT
        frames, errors = feed_all(chunks(stream, 244))
        self.assertEqual([f.packet_id for f in frames], [PACKET_IDS["S3"], PACKET_IDS["S4"]])
        self.assertEqual(len(frames[0].payload), 300)
        self.assertEqual(errors, 0)

    def test_corrupted_frame_counted_and_skipped(self):
        bad = bytearray(build_frame(PACKET_IDS["S4"], bioz_payload([0] * 32, 1)))
        bad[10] ^= 0xFF
        good = build_frame(PACKET_IDS["S4"], bioz_payload([1] * 32, 2))
        frames, errors = feed_all(chunks(bytes(bad) + good))
        self.assertEqual(len(frames), 1)
        self.assertEqual(errors, 1)

    def test_false_sof_at_the_end_does_not_hide_frames(self):
        # "ww" + an 'S' id + a long length, then a real frame that ends the capture.
        fake = b"ww\x53\x31\x01\x00"
        good = build_frame(PACKET_IDS["S5"], bytes(150))
        frames, _ = feed_all([fake + good])
        self.assertEqual([f.packet_id for f in frames], [PACKET_IDS["S5"]])


class SummaryTests(unittest.TestCase):
    def test_bioz_with_pressure(self):
        notes = [build_frame(PACKET_IDS["S4"], bioz_payload([100 + i] * 32, p))
                 for i, p in enumerate((-1, 99880, 99876))]
        frames, errors = feed_all(notes)
        v = summarize("S4", frames, errors)
        self.assertEqual(v["packets"], 3)
        self.assertEqual(v["payload_bytes"], [68])
        self.assertEqual(v["samples"], 96)
        self.assertEqual(v["rate_hz"], 32.0)
        self.assertEqual(v["pressure_pa"], 99876)
        self.assertEqual(v["pressure_values"], [-1, 99876, 99880])
        self.assertEqual(v["bioz_min"], 100)

    def test_bioz_without_pressure(self):
        frames, _ = feed_all([build_frame(PACKET_IDS["S4"], bioz_payload([5] * 32))] * 2)
        v = summarize("S4", frames)
        self.assertEqual(v["payload_bytes"], [64])
        self.assertIsNone(v["pressure_pa"])

    def test_imu_one_g_at_rest(self):
        xyz = [(10, -20, 1000)] * 50
        frames, _ = feed_all([build_frame(PACKET_IDS["S3"], struct.pack("<150h", *sum(xyz, ())))] * 4)
        v = summarize("S3", frames)
        self.assertAlmostEqual(v["acc_g"], 1.0, places=2)
        self.assertAlmostEqual(v["acc_z_g"], 1.0, places=3)
        self.assertEqual(v["rate_hz"], 50.0)

    def test_mag_field(self):
        xyz = [(1017, 94, 1180)] * 25  # 0.1 uT, |B| ~ 156 uT
        frames, _ = feed_all([build_frame(PACKET_IDS["S5"], struct.pack("<75h", *sum(xyz, ())))] * 3)
        v = summarize("S5", frames)
        self.assertAlmostEqual(v["b_ut"], 156.06, places=1)
        self.assertEqual(v["b_std_ut"], 0.0)

    def test_other_packets_ignored(self):
        frames, _ = feed_all([build_frame(PACKET_IDS["S3"], bytes(300))])
        v = summarize("S4", frames)
        self.assertEqual(v["packets"], 0)
        self.assertIsNone(v["rate_hz"])

    def test_unknown_stream(self):
        with self.assertRaises(ValueError):
            summarize("S9", [])


def synthetic_ecg(bpm: float, fs: float, seconds: float, invert: bool) -> list[int]:
    """Narrow QRS spikes on a slow baseline wander, in uV."""
    rr = 60.0 / bpm
    out = []
    for i in range(int(fs * seconds)):
        t = i / fs
        phase = (t % rr) - 0.2
        qrs = 1000.0 * math.exp(-(phase ** 2) / (2 * 0.012 ** 2))
        wave = 150.0 * math.exp(-((phase - 0.3) ** 2) / (2 * 0.06 ** 2))
        out.append(int((-qrs if invert else qrs) + wave + 300.0 * math.sin(2 * math.pi * 0.2 * t)))
    return out


class HeartRateTests(unittest.TestCase):
    def test_simulator_rate(self):
        for invert in (False, True):
            beats, bpm = heart_rate(synthetic_ecg(36, 128, 15, invert), 128)
            self.assertGreaterEqual(beats, 8)
            self.assertAlmostEqual(bpm, 36.0, delta=0.5)

    def test_too_short(self):
        self.assertEqual(heart_rate([0] * 10, 128), (0, None))

    def test_ecg_stream_summary(self):
        x = synthetic_ecg(60, 125, 10, False)
        notes = [build_frame(PACKET_IDS["S1"], struct.pack(f"<{len(p)}h", *p))
                 for p in (x[i:i + 25] for i in range(0, len(x), 25))]
        frames, _ = feed_all(notes, period_s=0.2)
        v = summarize("S1", frames)
        self.assertEqual(v["rate_hz"], 125.0)
        self.assertAlmostEqual(v["hr_bpm"], 60.0, delta=1.0)


SCENARIO = """
!BleCentral
device: HALO
actions:
  - stream:
      uuid: 6e400003-b5a3-f393-e0a9-e50e24dcca9e
      packet: {packet}
      duration_s: 3
      validation: "{validation}"
"""


def stream_wrapper(packet="S4", validation="{packets} >= 2 and 90000 <= {pressure_pa} <= 110000"):
    w = BleCentralWrapper(yaml.compose(SCENARIO.replace("{packet}", packet).replace("{validation}", validation)))
    w.parse()
    return w


class StubCentral:
    is_connected = True

    def __init__(self, notifications):
        self.notifications = notifications

    def stream_notifications(self, uuid, service_uuid, duration_s):
        yield from self.notifications


class StreamActionTests(unittest.TestCase):
    def test_parse(self):
        action = stream_wrapper().actions[0]
        self.assertEqual(action.packet, "S4")
        self.assertEqual(action.duration_s, 3.0)

    def test_unknown_packet_rejected(self):
        with self.assertRaises(ValueError):
            stream_wrapper(packet="S7")

    def test_variable_of_another_stream_rejected(self):
        with self.assertRaises(ValueError):
            stream_wrapper(validation="{acc_g} > 0.9")

    def test_execute(self):
        w = stream_wrapper()
        notes = chunks(LOG_TEXT + b"".join(build_frame(PACKET_IDS["S4"], bioz_payload([0] * 32, 100091))
                                           for _ in range(3)), 30)
        w._run_stream(StubCentral(notes), w.actions[0])

    def test_execute_fails_on_old_payload(self):
        w = stream_wrapper(validation="{pressure_pa} != None and {pressure_pa} > 0")
        notes = [build_frame(PACKET_IDS["S4"], bioz_payload([0] * 32))] * 3
        with self.assertRaises(ValueError):
            w._run_stream(StubCentral(notes), w.actions[0])


if __name__ == "__main__":
    unittest.main()
