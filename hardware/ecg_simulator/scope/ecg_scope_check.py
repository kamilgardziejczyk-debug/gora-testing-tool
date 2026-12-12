#!/usr/bin/env python3
"""Capture the ECG simulator output on a Rigol DHO900 (USB) and check it.

Probes: CH1 = ECGN, CH2 = ECGP, probe grounds on the Pico/DAC GND, HALO not connected.
The differential signal (CH2 - CH1, ~1 mV) is computed here, filtered (50 Hz notch,
40 Hz low-pass) and compared with the beat model from pico/main.py:
heart rate, HRV, R amplitude and the shape of the averaged beat.

    python ecg_scope_check.py                       # capture with the current Pico settings
    python ecg_scope_check.py --pico /dev/ttyACM0 --cmd "hr 60" --cmd "amp 1"

Needs: pyvisa pyvisa-py pyusb numpy scipy matplotlib pyserial
(udev: SUBSYSTEM=="usb", ATTR{idVendor}=="1ab1", MODE="0666")
"""
import argparse
import ast
import math
import time
from pathlib import Path

import numpy as np
import pyvisa
from scipy import signal

# Beat model read from pico/main.py, so the check always matches what the Pico plays.
_MAIN = (Path(__file__).resolve().parent.parent / "pico" / "main.py").read_text()
WAVES = ast.literal_eval(_MAIN[_MAIN.index("WAVES = (") + len("WAVES = "):_MAIN.index("\n)\n", _MAIN.index("WAVES = (")) + 2])
F_HP_SOURCE = 1 / (2 * math.pi * 0.5e-6 * 1.001e6)  # C1 series C2 (0.5 uF) with R1+R2
FS_ANALYSIS = 1000.0
WIN = (-0.40, 0.80)  # averaged-beat window around R [s]


def beat(t, rr):
    v = np.zeros_like(t)
    for _, c, s, a in WAVES:
        c = 0.30 * math.sqrt(rr) if c is None else c
        v += a * np.exp(-((t - c) ** 2) / (2 * s * s))
    return v


# ------------------------------------------------------------------ Pico
def pico_send(port, cmds):
    import serial

    with serial.Serial(port, 115200, timeout=0.5) as s:
        reply = ""
        for c in cmds:
            s.write((c + "\r\n").encode())
            time.sleep(0.3)
            reply = s.read(4000).decode(errors="replace").strip()
        if not cmds:
            s.write(b"status\r\n")
            time.sleep(0.3)
            reply = s.read(4000).decode(errors="replace").strip()
    line = reply.splitlines()[-1] if reply else ""
    print("Pico:", line)
    try:
        return eval(line, {"__builtins__": {}}, {"True": True, "False": False})
    except Exception:
        return None


# ------------------------------------------------------------------ scope
def open_scope():
    rm = pyvisa.ResourceManager("@py")
    res = [r for r in rm.list_resources() if r.startswith("USB") and r.split("::")[1] in ("6833", "0x1AB1", "0x1ab1") and r.endswith("INSTR")]
    if not res:
        raise SystemExit("No Rigol on USB (check cable / udev rule)")
    sc = rm.open_resource(res[0])
    sc.timeout = 20000
    sc.chunk_size = 1024 * 1024
    print("Scope:", sc.query("*IDN?").strip())
    return sc


def setup(sc, tscale, vscale):
    w = sc.write
    w(":RUN")
    w(":TIM:MODE MAIN")
    w(":TIM:ROLL OFF")  # roll mode never finishes a single capture
    w(f":TIM:SCAL {tscale}")
    w(":TIM:ROLL OFF")
    w(":TIM:OFFS 0")
    for ch in (1, 2):
        w(f":CHAN{ch}:DISP ON")
        w(f":CHAN{ch}:COUP DC")
        w(f":CHAN{ch}:BWL 20M")
        w(f":CHAN{ch}:SCAL {vscale}")
        w(f":CHAN{ch}:OFFS 0")
    w(":ACQ:TYPE NORM")
    w(":ACQ:MDEP 1M")
    w(":TRIG:MODE EDGE")
    w(":TRIG:EDGE:SOUR CHAN2")
    w(":TRIG:SWE AUTO")
    time.sleep(0.5)
    for ch in (1, 2):
        print(f"CH{ch}: {float(sc.query(f':CHAN{ch}:SCAL?')) * 1e3:.3g} mV/div, "
              f"probe x{float(sc.query(f':CHAN{ch}:PROB?')):g}")


def capture(sc, tscale):
    sc.write(":SING")
    time.sleep(1)
    sc.write(":TFOR")  # 1 mV never crosses the trigger level
    t_end = time.time() + 14 * tscale + 10
    time.sleep(12 * tscale)
    while time.time() < t_end:
        if sc.query(":TRIG:STAT?").strip() == "STOP":
            break
        time.sleep(0.5)
    else:
        print("warning: scope did not stop, reading anyway")
    out = {}
    for ch in (1, 2):
        sc.write(f":WAV:SOUR CHAN{ch}")
        sc.write(":WAV:MODE RAW")
        sc.write(":WAV:FORM WORD")
        pre = [float(x) for x in sc.query(":WAV:PRE?").split(",")]
        xinc, xorg, yinc, yorg, yref = pre[4], pre[5], pre[7], pre[8], pre[9]
        npts = int(float(sc.query(":ACQ:MDEP?")))  # PRE's point count is only one read block
        raw = []
        step = 100_000
        for start in range(1, npts + 1, step):
            sc.write(f":WAV:STAR {start}")
            sc.write(f":WAV:STOP {min(start + step - 1, npts)}")
            raw.append(np.array(sc.query_binary_values(":WAV:DATA?", datatype="H",
                                                       container=np.array), dtype=float))
        raw = np.concatenate(raw)
        if not len(raw):
            raise SystemExit(f"CH{ch}: empty waveform (scope not stopped?)")
        clip = np.mean((raw <= 0) | (raw >= 65535))
        out[ch] = (raw - yorg - yref) * yinc
        out["t"] = xorg + np.arange(len(raw)) * xinc
        out[f"clip{ch}"] = clip
    sc.write(":RUN")
    return out


# ------------------------------------------------------------------ analysis
def dsp_chain(x, fs):
    """Same digital processing for the capture and the model."""
    b, a = signal.iirnotch(50.0, 10.0, fs)
    x = signal.filtfilt(b, a, x)
    sos = signal.butter(4, 40.0, "low", fs=fs, output="sos")
    x = signal.sosfiltfilt(sos, x)
    sos = signal.butter(2, 0.5, "high", fs=fs, output="sos")
    return signal.sosfiltfilt(sos, x, padlen=min(len(x) - 1, int(3 * fs)))


def to_fs(t, x, fs):
    fs_in = 1 / (t[1] - t[0])
    q = max(1, int(round(fs_in / fs)))
    if q > 1:
        sos = signal.butter(8, 0.4 * fs_in / q, "low", fs=fs_in, output="sos")
        x = signal.sosfiltfilt(sos, x)[::q]
        t = t[::q]
    return t, x, fs_in / q


def avg_beat(x, peaks, fs):
    i0, i1 = int(WIN[0] * fs), int(WIN[1] * fs)
    segs = [x[p + i0:p + i1] for p in peaks if p + i0 >= 0 and p + i1 <= len(x)]
    return np.arange(i0, i1) / fs, (np.mean(segs, axis=0) if segs else None), len(segs)


def model_beat(rr, fs, amp, inv):
    n_beats = 40
    t = np.arange(int(n_beats * rr * fs)) / fs
    x = np.zeros_like(t)
    for k in range(-1, n_beats + 1):
        x += beat(t - k * rr, rr)
    x *= -amp if inv else amp
    b, a = signal.bilinear([1, 0], [1, 2 * math.pi * F_HP_SOURCE], fs)  # source HPF
    x = signal.lfilter(b, a, x)
    x = dsp_chain(x, fs)
    peaks = [int(k * rr * fs) for k in range(n_beats // 2, n_beats - 2)]
    return avg_beat(x, peaks, fs)[1]


def analyse(d, cfg, outdir, tag):
    t, v1, v2 = d["t"], d[1], d[2]
    fs_in = 1 / (t[1] - t[0])
    print(f"Capture: {len(t)} pts, {t[-1] - t[0]:.2f} s, {fs_in / 1e3:.1f} kSa/s")
    for ch, v in ((1, v1), (2, v2)):
        f = np.fft.rfftfreq(len(v), 1 / fs_in)
        spec = np.abs(np.fft.rfft(v - v.mean())) * 2 / len(v)
        hum = spec[np.argmin(abs(f - 50))]
        print(f"  CH{ch} {'ECGN' if ch == 1 else 'ECGP'}: mean {v.mean() * 1e3:+.3f} mV, "
              f"rms {v.std() * 1e3:.3f} mV, 50 Hz {hum * 1e3:.3f} mV, "
              f"clipped {d[f'clip{ch}'] * 100:.2f} %")

    diff = (v2 - v1) * 1e3  # mV
    td, x, fs = to_fs(t, diff, FS_ANALYSIS)
    x = dsp_chain(x, fs)
    inv = bool(cfg.get("inv")) if cfg else False
    amp = float(cfg.get("amp", 1.0)) if cfg else 1.0
    xs = -x if inv else x

    edge = int(1.5 * fs)  # ignore filter edges
    core = xs[edge:-edge]
    # min distance from the set HR (HRV is a few %), else 0.25 s; threshold well above the noise
    min_rr = 0.6 * 60 / float(cfg["hr"]) if cfg else 0.25
    peaks, _ = signal.find_peaks(core, height=0.6 * np.percentile(core, 99.9), distance=int(min_rr * fs))
    peaks = peaks + edge
    res = {"n_peaks": len(peaks)}
    if len(peaks) < 2:
        print("FAIL: fewer than 2 R peaks found")
    else:
        rr = np.diff(peaks) / fs
        res["hr"] = 60 / rr.mean()
        res["rr_cv"] = rr.std() / rr.mean() if len(rr) > 2 else float("nan")
        tb, ab, n = avg_beat(x, peaks, fs)
        mb = model_beat(rr.mean(), fs, amp, inv)
        base = np.median(ab[: int(0.1 * fs)])  # baseline before P
        res["r_amp"] = (ab[np.argmin(abs(tb))] - base) * (-1 if inv else 1)
        res["r_amp_model"] = (mb[np.argmin(abs(tb))] - np.median(mb[: int(0.1 * fs)])) * (-1 if inv else 1)
        res["corr"] = float(np.corrcoef(ab, mb)[0, 1])
        g = float(np.dot(ab, mb) / np.dot(mb, mb))
        res["gain"] = g
        res["resid_rms"] = float(np.std(ab - g * mb))
        print(f"R peaks: {len(peaks)}, HR {res['hr']:.1f} bpm"
              + (f" (set {cfg['hr']:g})" if cfg else "")
              + f", RR CV {res['rr_cv'] * 100:.1f} %"
              + (f" (set {cfg['hrv'] * 100:g} %)" if cfg else ""))
        print(f"R amplitude {res['r_amp']:.3f} mV (model after HPF {res['r_amp_model']:.3f} mV, "
              f"set amp {amp:g}), gain vs model {g:.3f}")
        print(f"Beat shape vs model: corr {res['corr']:.4f}, residual {res['resid_rms'] * 1e3:.1f} uV rms "
              f"({n} beats averaged)")

    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    fig, ax = plt.subplots(3, 1, figsize=(13, 11))
    m = t < t[0] + 0.2
    ax[0].plot(t[m] - t[0], v1[m] * 1e3, lw=0.6, label="CH1 ECGN")
    ax[0].plot(t[m] - t[0], v2[m] * 1e3, lw=0.6, label="CH2 ECGP")
    ax[0].set(title="Raw channels (first 200 ms)", xlabel="s", ylabel="mV")
    ax[0].legend(loc="upper right")
    ax[1].plot(td - td[0], x, lw=0.8, color="k")
    if len(peaks):
        ax[1].plot(td[peaks] - td[0], x[peaks], "rv")
    ax[1].set(title=f"ECGP - ECGN, filtered (notch 50 Hz, LP 40 Hz)  {tag}", xlabel="s", ylabel="mV")
    if len(peaks) >= 2:
        ax[2].plot(tb * 1e3, ab, color="k", lw=1.5, label=f"measured (avg of {n})")
        ax[2].plot(tb * 1e3, mb, "--", color="tab:red", lw=1.2, label="model (main.py + source HPF)")
        ax[2].set(title=f"Averaged beat: corr {res['corr']:.3f}, gain {res['gain']:.3f}",
                  xlabel="ms from R", ylabel="mV")
        ax[2].legend()
    for a in ax:
        a.grid(alpha=0.3)
    fig.tight_layout()
    outdir.mkdir(parents=True, exist_ok=True)
    png = outdir / f"ecg_scope_{tag}.png"
    fig.savefig(png, dpi=110)
    np.savez_compressed(outdir / f"ecg_scope_{tag}.npz", t=t, ch1=v1, ch2=v2)
    print("Saved", png)
    return res


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--pico", default="/dev/ttyACM0", help="Pico serial port ('' = don't talk to it)")
    ap.add_argument("--cmd", action="append", default=[], help="Pico command before capture (repeatable)")
    ap.add_argument("--settle", type=float, default=5.0, help="wait after Pico commands [s]")
    ap.add_argument("--tscale", type=float, default=2.0, help="scope s/div (10 div)")
    ap.add_argument("--vscale", type=float, default=20e-3, help="scope V/div at the probe tip")
    ap.add_argument("--tag", default=None)
    ap.add_argument("--out", default=str(Path(__file__).parent / "captures"))
    ap.add_argument("--npz", help="re-analyse a saved capture instead of measuring")
    a = ap.parse_args()

    cfg = pico_send(a.pico, a.cmd) if a.pico else None
    if a.npz:
        z = np.load(a.npz)
        d = {"t": z["t"], 1: z["ch1"], 2: z["ch2"], "clip1": 0.0, "clip2": 0.0}
        analyse(d, cfg, Path(a.out), a.tag or Path(a.npz).stem + "_re")
        return
    if a.cmd:
        time.sleep(a.settle)
    sc = open_scope()
    setup(sc, a.tscale, a.vscale)
    d = capture(sc, a.tscale)
    tag = a.tag or time.strftime("%Y%m%d_%H%M%S")
    analyse(d, cfg, Path(a.out), tag)


if __name__ == "__main__":
    main()
