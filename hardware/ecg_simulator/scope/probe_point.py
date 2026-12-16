#!/usr/bin/env python3
"""Quick look at one probe point on CH2 (DHO900): DC level, ECG swing, plot.

    python probe_point.py A --vscale 0.5
"""
import argparse
import time
from pathlib import Path

import numpy as np
from scipy import signal

from ecg_scope_check import open_scope


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("name")
    ap.add_argument("--ch", type=int, default=2)
    ap.add_argument("--vscale", type=float, default=0.5)
    ap.add_argument("--offset", type=float, default=0.0)
    ap.add_argument("--tscale", type=float, default=1.0)
    a = ap.parse_args()

    sc = open_scope()
    w = sc.write
    w(":RUN")
    w(":TIM:MODE MAIN")
    w(f":TIM:SCAL {a.tscale}")
    w(":TIM:ROLL OFF")
    w(":ACQ:MDEP 1M")
    w(f":CHAN{a.ch}:DISP ON")
    w(f":CHAN{a.ch}:COUP DC")
    w(f":CHAN{a.ch}:BWL 20M")
    w(f":CHAN{a.ch}:SCAL {a.vscale}")
    w(f":CHAN{a.ch}:OFFS {a.offset}")
    w(":TRIG:SWE AUTO")
    time.sleep(0.5)
    w(":TRIG:EDGE:SOUR CHAN%d" % a.ch)
    w(":SING")
    time.sleep(1)
    w(":TFOR")  # don't depend on the trigger level
    t_end = time.time() + 12 * a.tscale + 15
    time.sleep(10 * a.tscale)
    while sc.query(":TRIG:STAT?").strip() != "STOP" and time.time() < t_end:
        time.sleep(0.5)

    w(f":WAV:SOUR CHAN{a.ch}")
    w(":WAV:MODE RAW")
    w(":WAV:FORM WORD")
    n = int(float(sc.query(":ACQ:MDEP?")))
    parts = []
    for st in range(1, n + 1, 100_000):
        w(f":WAV:STAR {st}")
        w(f":WAV:STOP {min(st + 99_999, n)}")
        p = [float(x) for x in sc.query(":WAV:PRE?").split(",")]
        parts.append(np.array(sc.query_binary_values(":WAV:DATA?", datatype="H", container=np.array), float))
    w(":RUN")
    raw = np.concatenate(parts)
    v = (raw - p[8] - p[9]) * p[7]
    fs = 1 / p[4]
    clip = np.mean((raw <= 0) | (raw >= 65535))

    sos = signal.butter(8, 40, "low", fs=fs, output="sos")
    q = int(fs // 1000)
    x = signal.sosfiltfilt(sos, v)[::q]
    f2 = fs / q
    core = x[int(0.5 * f2):-int(0.5 * f2)]
    lo, hi = np.percentile(core, [1, 99.9])
    print(f"{a.name}: mean {v.mean() * 1e3:.2f} mV, LP40 p1..p99.9 {lo * 1e3:.2f}..{hi * 1e3:.2f} mV "
          f"(swing {(hi - lo) * 1e3:.2f} mV), raw rms {v.std() * 1e3:.2f} mV, clipped {clip * 100:.2f} %")
    pk, _ = signal.find_peaks(core, prominence=0.5 * (hi - lo), distance=int(0.3 * f2))
    if len(pk) > 1:
        print(f"  {len(pk)} peaks, HR {60 / np.mean(np.diff(pk) / f2):.1f} bpm")

    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    fig, ax = plt.subplots(figsize=(12, 4))
    ax.plot(np.arange(len(x)) / f2, x * 1e3, lw=0.7)
    ax.set(title=f"Point {a.name} (CH{a.ch}, LP 40 Hz)", xlabel="s", ylabel="mV")
    ax.grid(alpha=0.3)
    fig.tight_layout()
    out = Path(__file__).parent / "captures" / f"point_{a.name}.png"
    fig.savefig(out, dpi=85)
    print("Saved", out)


if __name__ == "__main__":
    main()
