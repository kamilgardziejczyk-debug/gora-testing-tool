"""Tests for the !EcgSim tag and the named `biometrics` Firebase records.

The simulator side runs against a fake serial port that answers like the Pico
firmware (~/Projects/ecg_simulator/software/main.py), so no hardware is needed.

Run with `python3 -m unittest discover tests` from the repository root.
"""

import sys
import unittest
from pathlib import Path
from unittest import mock

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tools.ecg_sim import ecg_sim  # noqa: E402
from tools.firebase_rtdb.client import TimelineRecord  # noqa: E402
from tools.firebase_rtdb.validators import BIOMETRICS_FIELDS, named_records  # noqa: E402
from wrappers.ecg_sim_wrapper import EcgSimWrapper  # noqa: E402


def _node(text: str) -> yaml.MappingNode:
    return yaml.compose(text)


def _wrapper(text: str) -> EcgSimWrapper:
    w = EcgSimWrapper(_node(text))
    w.parse()
    return w


class FakePico:
    """Answers each command line with the config dict, like the Pico firmware."""

    def __init__(self, *args, **kwargs):
        self.cfg = {"on": True, "hrv": 0.03, "amp": 1.0, "noise": 0.0, "inv": False,
                    "hum": 0.0, "wander": 0.0, "hr": 36.0}
        self.lines = []
        self.sent = []

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def reset_input_buffer(self):
        self.lines = []

    def write(self, data: bytes):
        cmd = data.decode().split()
        self.sent.append(" ".join(cmd))
        if cmd[0] in ("hr", "hrv", "amp", "noise", "hum", "wander"):
            self.cfg[cmd[0]] = float(cmd[1])
        elif cmd[0] == "inv":
            self.cfg["inv"] = not self.cfg["inv"]
        elif cmd[0] in ("on", "off"):
            self.cfg["on"] = cmd[0] == "on"
        self.lines.append(repr(self.cfg).encode() + b"\r\n")

    def readline(self) -> bytes:
        return self.lines.pop(0) if self.lines else b""


class EcgSimParseTests(unittest.TestCase):
    def test_settings_are_typed(self):
        w = _wrapper("!EcgSim\nsettings: {hr: 40, inv: true, on: off}\n")
        self.assertEqual(w.settings, {"hr": 40.0, "inv": True, "on": False})

    def test_unknown_setting_rejected(self):
        with self.assertRaises(ValueError):
            _wrapper("!EcgSim\nsettings: {bpm: 40}\n")

    def test_bad_number_rejected(self):
        with self.assertRaises(ValueError):
            _wrapper("!EcgSim\nsettings: {hr: fast}\n")

    def test_needs_settings_or_validation(self):
        with self.assertRaises(ValueError):
            _wrapper("!EcgSim\nname: x\n")


class EcgSimExecuteTests(unittest.TestCase):
    def setUp(self):
        self.pico = FakePico()
        patcher = mock.patch.object(ecg_sim.serial, "Serial", return_value=self.pico)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_apply_and_validate(self):
        w = _wrapper("!EcgSim\nsettings: {hr: 60, amp: 0.5, on: true}\n"
                     "validation: \"{status}['hr'] == 60 and {status}['amp'] == 0.5\"\n")
        w.execute()
        self.assertEqual(w.status["hr"], 60.0)
        self.assertIn("hr 60.0", self.pico.sent)

    def test_inv_only_toggles_when_needed(self):
        _wrapper("!EcgSim\nsettings: {inv: false}\n").execute()
        self.assertNotIn("inv", self.pico.sent)
        _wrapper("!EcgSim\nsettings: {inv: true}\n").execute()
        self.assertIn("inv", self.pico.sent)
        self.assertTrue(self.pico.cfg["inv"])

    def test_failed_validation_raises(self):
        w = _wrapper("!EcgSim\nsettings: {hr: 50}\nvalidation: \"{status}['hr'] == 36\"\n")
        with self.assertRaises(ValueError):
            w.execute()


class BiometricsRecordTests(unittest.TestCase):
    def test_named_fields(self):
        data = [1, 300, 35.9, 35.1, 36.7, 1.0] + [0.0] * 35 + [1] + [0.0] * 9 + [100091]
        self.assertEqual(len(data), len(BIOMETRICS_FIELDS))
        rec = TimelineRecord(key="t_1", ts_ms=1, month="2026-12", payload={"data": data, "rest": [0, 300]})
        row = named_records("biometrics", [rec])[0]
        self.assertEqual(row["hr"], 35.9)
        self.assertEqual(row["hr_max"], 36.7)
        self.assertEqual(row["lead_state"], 1)
        self.assertEqual(row["pressure_pa"], 100091)
        self.assertEqual(row["ts_ms"], 1)


if __name__ == "__main__":
    unittest.main()
