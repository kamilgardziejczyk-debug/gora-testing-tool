# ECG simulator for the HALO bench

A Raspberry Pi Pico + AD5693R DAC feeds a synthetic ~1 mV horse ECG into the MAX30001
inputs of an Equihealth HALO device, so the ECG path can be tested on the bench without
electrodes.

The hardware (KiCad project), the MicroPython firmware (`software/main.py`) and the
bench scripts live in a separate project:
[`ecg_simulator`](https://github.com/kamilgardziejczyk-debug/ecg_simulator), checked out next to this repo as `~/Projects/ecg_simulator` (see its `README.md`). This repository only holds the host
side that drives the Pico from a scenario:

| Path | What |
|---|---|
| `tools/ecg_sim/ecg_sim.py` | Serial client for the Pico command interface |
| `wrappers/ecg_sim_wrapper.py` | `!EcgSim` YAML tag |
| `tests/test_ecg_sim_wrapper.py` | Tests against a fake Pico serial port |
| `scenarios/halo/halo_ecg_simulator.yml` | HALO ECG scenario with the simulator on ECGP/ECGN |

## Pico serial commands

One command per line. Each reply prints the current settings.

| Command | Effect | Default |
|---|---|---|
| `hr <bpm>` | heart rate (10–240) | 36 (resting horse) |
| `hrv <frac>` | RR standard deviation as a fraction of RR | 0.03 |
| `amp <mV>` | R-wave amplitude at the input | 1.0 |
| `inv` | toggle polarity (base-apex horse lead has a negative QRS) | off |
| `noise <uV>` | white noise, RMS | 0 |
| `hum <uV>` | 50 Hz mains amplitude | 0 |
| `wander <uV>` | 0.3 Hz baseline wander amplitude | 0 |
| `on` / `off` | waveform on, or flat baseline | on |
| `status` | print settings | |

## `!EcgSim`

`!EcgSim` writes the settings to the Pico (`/dev/ecg-sim`, override with `port:` or the
`ECG_SIM_PORT` env) and checks the config it reports back. The Pico keeps running after
the command, so one `!EcgSim` at the start sets the signal for the whole run.

```yaml
- !EcgSim
  name: "Simulator: 36 bpm, 1 mV"
  settings: {hr: 36, hrv: 0.03, amp: 1.0, noise: 0, hum: 0, wander: 0, inv: false, on: true}
  validation: "{status}['on'] and {status}['hr'] == 36"
```

On rpi4 the Pico is `/dev/ecg-sim` through a udev rule on its USB serial number
(`/etc/udev/rules.d/99-equihealth-bench.rules`).

`scenarios/halo/halo_ecg_simulator.yml` uses it: leads on, BLE S1 ECG stream, raw ECG
upload, and one biometrics window whose HR must be 33–39 bpm (`{records}` of
`!FirebaseExpect` has named `biometrics` fields). It needs dev schedule firmware with the
Kinetica library enabled (`analyzer.c`), and takes ~15 min.
