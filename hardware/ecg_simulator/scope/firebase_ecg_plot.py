#!/usr/bin/env python3
"""Fetch HALO raw ECG (and biometrics) from Firebase RTDB for a time window and plot it.

raw_ecg/<device>/<YYYY-MM>/t_<ms>: {"data": base64 int16 LE samples in uV, ...},
one chunk per ~5 s. The sample rate is taken from the chunk timestamps.

    python firebase_ecg_plot.py halo_ffb6459eb7b3fab2 START_MS END_MS --hr 36 --tag sim
"""
import argparse
import base64
import json
import struct
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
from scipy import signal

DB = "https://kinetix-cc733-default-rtdb.europe-west1.firebasedatabase.app"


def get(path, start_ms, end_ms):
    """GET one RTDB path restricted to keys t_<start..end>."""
    q = urllib.parse.urlencode({"orderBy": '"$key"', "startAt": f'"t_{start_ms}"', "endAt": f'"t_{end_ms}"'})
    with urllib.request.urlopen(f"{DB}/{path}.json?{q}", timeout=60) as r:
        return json.loads(r.read()) or {}


def months(start_ms, end_ms):
    """Month buckets (YYYY-MM) touched by the window."""
    out, t = [], datetime.fromtimestamp(start_ms / 1000, timezone.utc).replace(day=1)
    end = datetime.fromtimestamp(end_ms / 1000, timezone.utc)
    while t <= end:
        out.append(t.strftime("%Y-%m"))
        t = t.replace(year=t.year + (t.month == 12), month=t.month % 12 + 1)
    return out


def fetch(node, dev, start_ms, end_ms):
    """All records of one node, sorted by key timestamp (both bucket layouts)."""
    recs = {}
    for m in months(start_ms, end_ms):
        for p in (f"{node}/{dev}/{m}", f"{node}/{dev}/timeline/{m}"):
            try:
                recs.update(get(p, start_ms, end_ms))
            except Exception:
                pass
    return sorted(((int(k[2:]), v) for k, v in recs.items() if k.startswith("t_")), key=lambda kv: kv[0])


def decode(payload):
    """int16 LE samples from a raw_ecg chunk."""
    s = payload.get("data", "") if isinstance(payload, dict) else str(payload)
    b = base64.b64decode(s)
    return np.array(struct.unpack(f"<{len(b) // 2}h", b[: len(b) // 2 * 2]), dtype=float)


def captures(recs):
    """Group chunks into captures (gaps > 30 s split them); returns list of (t0_ms, fs, samples)."""
    out, cur = [], []
    for ts, v in recs:
        if cur and ts - cur[-1][0] > 30_000:
            out.append(cur)
            cur = []
        cur.append((ts, v))
    if cur:
        out.append(cur)
    res = []
    for c in out:
        parts = [decode(v) for _, v in c]
        n = sum(len(p) for p in parts)
        span = (c[-1][0] - c[0][0]) / 1000 if len(c) > 1 else 5.0
        fs = (n - len(parts[-1])) / span if len(c) > 1 else len(parts[0]) / 5.0
        res.append((c[0][0], fs, np.concatenate(parts), [v for _, v in c]))
    return res


def analyse(x, fs, hr_set):
    """R peaks on the band-passed signal; returns (filtered, peaks, hr, polarity)."""
    sos = signal.butter(2, [0.5, min(20.0, 0.45 * fs)], "band", fs=fs, output="sos")
    y = signal.sosfiltfilt(sos, x - np.median(x))
    pol = 1 if np.percentile(y, 99.5) >= -np.percentile(y, 0.5) else -1
    min_rr = 0.6 * 60 / hr_set if hr_set else 0.3
    pk, _ = signal.find_peaks(pol * y, height=0.5 * np.percentile(pol * y, 99.5), distance=max(1, int(min_rr * fs)))
    hr = 60 / np.mean(np.diff(pk) / fs) if len(pk) > 1 else float("nan")
    return y, pk, hr, pol


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("device")
    ap.add_argument("start_ms", type=int)
    ap.add_argument("end_ms", type=int)
    ap.add_argument("--hr", type=float, default=None, help="simulator HR [bpm]")
    ap.add_argument("--amp", type=float, default=1.0, help="simulator amplitude [mV]")
    ap.add_argument("--tag", default="fb")
    ap.add_argument("--out", default=str(Path(__file__).parent / "captures"))
    a = ap.parse_args()

    recs = fetch("raw_ecg", a.device, a.start_ms, a.end_ms)
    bio = fetch("biometrics", a.device, a.start_ms, a.end_ms)
    print(f"raw_ecg chunks: {len(recs)}, biometrics records: {len(bio)}")
    caps = captures(recs)

    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    rows = max(1, len(caps)) + (1 if bio else 0)
    fig, axes = plt.subplots(rows, 1, figsize=(13, 3.6 * rows), squeeze=False)
    summary = []
    for ax, (t0, fs, x, _) in zip(axes[:len(caps), 0], caps):
        y, pk, hr, pol = analyse(x, fs, a.hr)
        t = np.arange(len(x)) / fs
        r_amp = np.median(pol * y[pk]) / 1000 if len(pk) else float("nan")
        when = datetime.fromtimestamp(t0 / 1000).strftime("%H:%M:%S")
        line = (f"{when}: {len(x)} samples, fs {fs:.1f} Hz, {len(pk)} R peaks, HR {hr:.1f} bpm"
                + (f" (set {a.hr:g})" if a.hr else "")
                + f", R {r_amp:.2f} mV ({'positive' if pol > 0 else 'negative'}), raw p2p {np.ptp(x) / 1000:.2f} mV")
        print(line)
        summary.append(line)
        ax.plot(t, (x - np.median(x)) / 1000, lw=0.6, color="0.6", label="raw (uV/1000)")
        ax.plot(t, y / 1000, lw=1.0, color="k", label="band-pass 0.5-20 Hz")
        ax.plot(t[pk], y[pk] / 1000, "rv")
        ax.set(title=f"Firebase raw_ecg {a.device} capture {when}: HR {hr:.1f} bpm, R {r_amp:.2f} mV",
               xlabel="s", ylabel="mV")
        ax.grid(alpha=0.3)
        ax.legend(loc="upper right")
    if bio:
        plot_biometrics(axes[-1, 0], bio, caps, a.hr)
    fig.tight_layout()
    Path(a.out).mkdir(parents=True, exist_ok=True)
    png = Path(a.out) / f"firebase_ecg_{a.tag}.png"
    fig.savefig(png, dpi=100)
    print("Saved", png)
    for ts, v in bio:
        d = v.get("data") if isinstance(v, dict) else None
        if isinstance(d, list) and len(d) >= 42:
            print(f"biometrics {datetime.fromtimestamp(ts / 1000):%H:%M:%S}: window {d[1]} s, "
                  f"HR {d[2]:.1f} [{d[3]:.1f}..{d[4]:.1f}] bpm, HR valid {d[5]:.2f}, "
                  f"ECG quality {d[6]:.0f} [{d[7]:.0f}..{d[8]:.0f}], lead {'on' if d[41] == 1 else 'off'}")
        else:
            print("biometrics", datetime.fromtimestamp(ts / 1000).strftime("%H:%M:%S"), json.dumps(v)[:400])


def plot_biometrics(ax, bio, caps, hr_set):
    """HR per biometrics window (mean, min..max) on wall-clock time, raw ECG captures marked."""
    from matplotlib.dates import DateFormatter
    for ts, v in bio:
        d = v.get("data") if isinstance(v, dict) else None
        if not (isinstance(d, list) and len(d) >= 9):
            continue
        # Kinetica stamps a window when it closes it, so the key is the window end.
        t0 = datetime.fromtimestamp((ts - d[1] * 1000) / 1000)
        t1 = datetime.fromtimestamp(ts / 1000)
        ax.fill_between([t0, t1], d[3], d[4], color="tab:blue", alpha=0.25, lw=0)
        ax.plot([t0, t1], [d[2], d[2]], color="tab:blue", lw=2.5)
        ax.text(t0, d[4] + 0.4, f" HR {d[2]:.1f} bpm, ECG quality {d[6]:.0f}", fontsize=9, va="bottom")
    for t0, fs, x, _ in caps:
        c0 = datetime.fromtimestamp(t0 / 1000)
        c1 = datetime.fromtimestamp((t0 + len(x) / fs * 1000) / 1000)
        ax.axvspan(c0, c1, color="tab:orange", alpha=0.3, label="raw ECG capture")
    if hr_set:
        ax.axhline(hr_set, color="tab:red", ls="--", lw=1, label=f"simulator {hr_set:g} bpm")
    if hr_set:
        ax.set_ylim(hr_set * 0.75, hr_set * 1.25)
    ax.xaxis.set_major_formatter(DateFormatter("%H:%M"))
    ax.set(title="Firebase biometrics: HR per window (line = mean, band = min..max)",
           xlabel="local time", ylabel="bpm")
    handles, labels = ax.get_legend_handles_labels()
    uniq = dict(zip(labels, handles))
    ax.legend(uniq.values(), uniq.keys(), loc="lower right")
    ax.grid(alpha=0.3)


if __name__ == "__main__":
    main()
