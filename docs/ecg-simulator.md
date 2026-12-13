# ECG simulator for the HALO bench

A Raspberry Pi Pico drives a 16-bit DAC through a passive front-end and feeds a
synthetic ECG (~1 mV) into the MAX30001 inputs of an Equihealth HALO device. With it,
the ECG path can be checked on the bench without electrodes on a horse: the analog
front-end, MAX30001 configuration, filters, R-peak/HR detection, lead-off and the
raw ECG upload.

Everything lives in [`hardware/ecg_simulator/`](../hardware/ecg_simulator/):

| Path | What |
|---|---|
| `pico/main.py` | MicroPython firmware: waveform generator + serial command interface |
| `wiring/schematic.svg` | Breadboard wiring: Pico + Adafruit AD5693R + passives ([PNG](../hardware/ecg_simulator/wiring/schematic.png)) |
| `wiring/resistor_codes.svg` | Colour-band cheat sheet for the resistors |
| `wiring/gen_schematic.py` | Generator for `schematic.svg` |
| `pcb/` | Single-layer SMD base board the Pico plugs into (DAC on board), Gerbers, BOM, generator |

> Status: the design, firmware and PCB are not verified on hardware yet. The PCB passed
> the generator's own connectivity/clearance check and the Gerbers were cross-checked
> with an independent parser (pygerber), but no board has been built.

## 1. Breadboard version

![Wiring](../hardware/ecg_simulator/wiring/schematic.png)

### Parts

| Ref | Value | Notes |
|---|---|---|
| — | Raspberry Pi Pico / Pico 2 (H) | MicroPython |
| — | Adafruit AD5693R breakout (#5811) | 16-bit I²C DAC, 2.5 V internal reference, 10 kΩ I²C pull-ups on board |
| — | STEMMA QT to male-pin cable (#4209) | or four jumper wires |
| R1 | 1 MΩ | divider top |
| R2 | 1 kΩ | divider bottom |
| C1, C2 | 1 µF ceramic, non-polar | Y5V is fine here, X7R is better. Not electrolytic. C2 is left out on HALO v2 (ECGcm wire instead) |
| R5, C5 | 1 kΩ, 1 µF | optional: smooths DAC steps |
| R3, R4 / C3, C4 | 51 kΩ / 47 nF | electrode model (51 kΩ ∥ 47 nF per lead). Required with HALO: C3/C4 carry the 8 kHz BioZ current |

1 % resistors are enough: tolerance only changes the amplitude. Check R1 and R2 with a
multimeter, because their ratio sets the amplitude.

### Pico to DAC

| Pico | AD5693R breakout | STEMMA QT wire |
|---|---|---|
| 3V3(OUT), pin 36 | VIN | red |
| GND, pin 38 | GND | black |
| GP4, pin 6 | SDA | blue |
| GP5, pin 7 | SCL | yellow |

Leave A0, LDAC and VREF unconnected: the address is 0x4C and LDAC is tied low on the module.

### Front-end: how it works

```
DAC + --[R5 1k]--+--||C1 1uF--[R1 1M]--+--[R3 51k || C3 47nF]-- ECGP
              [C5 1uF]                 |
GND -------------+                  [R2 1k]
                                       |
                    (C2 not fitted)    N--[R4 51k || C4 47nF]-- ECGN
                                       |
                                       +------------------------ ECGcm (HALO E3)
```

*   **Divider 1001:1** (R1/R2). The DAC swings volts, the ECG is millivolts: 1 V at the DAC
    is ~1 mV between ECGP and ECGN. The baseline is the DAC mid-scale (1.25 V). Without
    the divider the MAX30001 input (±50 mV full scale at gain 20) saturates.
*   **Common mode.** C1 blocks DC, so the network is not referenced to the DAC. On HALO
    v2 the common mode comes from the board itself: solder a wire from HALO's **ECGcm
    test point (E3)** to the simulator node R2/R4/C4, and leave **C2 out**. E3 goes
    through R33 10 kΩ to the MAX30001 VCM pin (0.65 V), which then holds ECGP and ECGN at
    ~0.6 V, inside the DC lead-off window (VMID ± 300 mV, VMID ≈ 0.84 V). The Pico can then
    share ground with HALO (both on the rpi4 USB). Measured on 2026-12-12: N 598 mV,
    P 606 mV, ECGcm 646 mV.
*   **Without the ECGcm wire** the only bias is the MAX30001 RBIAS (100 MΩ). With C2 to a
    ground shared with HALO, C2 then charges through 100 MΩ (tau ~100 s) and the inputs
    sit below the lead-off window: HALO reports leads off and BioZ over-range (BOVER).
    This only worked with the Pico on a separate host, where its ground floats.
*   **BioZ current goes through the simulator.** HALO's MAX30001 drives its 48 µA,
    8.2 kHz BioZ current into the same electrodes (DRVP/DRVN through 47 nF to E1/E2).
    C3/C4 carry it: each is ~400 Ω at 8 kHz, so the 8 kHz swing on the leads stays
    around 0.2–0.35 V pp. If C3 or C4 is open, the BioZ current sees 51 kΩ and the
    lead swings ~2 V pp at 8 kHz, which trips DC lead-off and BOVER, while the ECG
    itself still looks fine on a scope. So R3/R4/C3/C4 are required on HALO, not optional.
    This happened on the bench on 2026-12-12: C4 was open, ECGN swung −0.25…+1.5 V at
    8.2 kHz, and HALO reported leads off until C4 was fixed.
*   The drawing in `wiring/` shows this HALO v2 wiring. The PCB in `pcb/` still has the C2
    footprint (N to GND): leave it empty on HALO v2 and solder the ECGcm wire to N.
*   **A loose N wire looks like this.** ECGN drops to 0 V, or wanders between 350 and 580 mV,
    while ECGP (~604 mV) and ECGcm (~646 mV) stay put. The lower lead-off limit is
    VMID − 300 mV ≈ 537 mV, so HALO flaps between leads on and off. This happened twice on
    2026-12-13. Check the three levels on a scope before a long run.
*   **Keep the scope off during GNSS tests.** A powered scope lying next to HALO blocked
    every GNSS fix on 2026-12-12/13. With the scope off on the evening of 2026-12-12, fixes came in 8–15 s.
*   **Why ceramic caps.** With 100 MΩ bias resistors, 10 nA of capacitor leakage shifts
    the inputs by ~1 V. Electrolytics leak far more than that, and they are polarised.
*   **High-pass corner.** C1 (and C2 when fitted) with R1+R2 (~1 MΩ) give
    f_low ≈ 0.2–0.3 Hz. With Y5V losing capacitance it ends up around 0.4–0.5 Hz, which is
    fine for horse ECG (HR 0.5–1 Hz). If you use 10 µF caps instead, scale the resistors
    down to R1 = 100 kΩ, R2 = 100 Ω. Keep the 1001:1 ratio.
*   **DC lead-off.** The MAX30001 lead-off current (50 nA) flows through
    R3 + R2 + R4 (~100 kΩ), only ~5 mV, so lead-off stays quiet while both wires are in.
*   **Lead-off test.** Unplug the ECGP or ECGN wire from the DUT.

![Resistor colour codes](../hardware/ecg_simulator/wiring/resistor_codes.png)

## 2. Firmware

`pico/main.py` generates a PQRST beat from Gaussian waves with fixed widths. The QRS is
about 100 ms wide, as in a horse (R wave FWHM ~47 ms), so HALO's 50 Hz raw ECG capture
still gets 2-3 samples of each R wave. Changing the HR changes only the RR interval, and
the T wave moves with `0.3·√RR`. Output rate is
1 kHz. The MAX30001 samples at 128 sps, so the DAC steps are well above its band.

Config at the top of the file:

| Constant | Breadboard (default) | `pcb/` base board |
|---|---|---|
| `OUTPUT` | `"dac"` | `"dac"` |
| `DAC_I2C_ID, DAC_SDA, DAC_SCL, DAC_ADDR` | `0, 4, 5, 0x4C` | `1, 26, 27, 0x4E` |

`OUTPUT = "pwm"` drives GP15 instead, for a build without a DAC. That needs a 2× RC
low-pass (1 kΩ/1 µF twice) in place of R5/C5, and `VREF` becomes 3.3 V. Resolution then
drops to ~0.8 µV per step at the input.

### Install

1.  Flash MicroPython onto the Pico: hold BOOTSEL, plug in USB, copy the `.uf2` for
    Pico or Pico 2.
2.  Copy the firmware so it runs at boot:
    ```bash
    pip install mpremote
    mpremote cp hardware/ecg_simulator/pico/main.py :main.py
    mpremote reset
    ```
3.  Open the console with `mpremote repl` (or any terminal on `/dev/ttyACM*`). The Pico
    enumerates as `ttyACM*`, so it does not collide with the DUT UART on `ttyUSB*`.

### Serial commands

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

### First power-up check

1.  `off`: the DAC `+` pin should read a steady ~1.25 V on a multimeter.
2.  `on` (default `amp 1`): the `+` pin should swing visibly, with R peaks reaching
    ~2.25 V. The divider makes 1 V at the DAC ~1 mV at the input, so `amp 1` already
    uses most of the DAC range; above ~`amp 1.2` the output clips at 2.5 V.
    A multimeter shows a moving value; a scope shows the PQRST shape.
3.  Connect ECGP/ECGN to the DUT and check the ECG stream (BLE or raw ECG upload) for
    the set HR.
4.  Unplug one lead: the DUT should report ECG DC lead-off.

### From a gora scenario: `!EcgSim`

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
Kinetica library enabled (`analyzer.c`), and takes ~15 min. Plot the run afterwards:

```bash
python hardware/ecg_simulator/scope/firebase_ecg_plot.py <device_id> <start_ms> <end_ms> --hr 36 --tag run1
```

## 3. PCB version (`pcb/`)

![Bottom side](../hardware/ecg_simulator/pcb/preview_assembly_bottom.png)

A 25.4 × 66 mm single-layer base board. The Pico (H, male headers) plugs into
2× 1×20 female sockets on top, so USB and BOOTSEL stay reachable. All copper and every
SMD part sit on the **bottom**, so stand the board on 4× M2.5 standoffs (≥ 5 mm). The
output header J2 (ECGP, ECGN) sits below the Pico.

*   **U1** is an AD5693RBRMZ (MSOP-10). VDD, VLOGIC and RESET go to 3V3, LDAC to GND, and
    VREF has 10 nF, as the datasheet recommends. **A0 is tied to 3V3**, so the address is
    **0x4E**. I²C1 uses **GP26 = SDA, GP27 = SCL**.
*   Things that look like mistakes but are intended:
    *   R7 (SDA pull-up, 1206) straddles the SCL track as a jumper.
    *   A0 reaches 3V3 through a track under the chip body.
    *   GND is three islands, each on its own Pico GND pin. They are joined inside the Pico.
*   **SJ1/SJ2** (0805): fit 0 Ω to bypass the electrode model; leave open to use R3∥C3, R4∥C4.
*   The minimum clearance is 0.2 mm (MSOP pitch), so order it (e.g. JLCPCB) rather than
    toner-transfer it. The Gerbers have no silkscreen; use `assembly_bottom.svg` and
    `assembly_top.svg` for placement.

Files: `gerber/` (B_Cu, B_Mask, B_Paste, Edge_Cuts, PTH and NPTH drill), `bom.csv`,
`toner_bottom_copper.svg` (1:1 top view, print unmirrored for toner transfer).

Regenerate after editing positions or values. The script reruns the connectivity and
clearance check, which needs `shapely`:

```bash
python3 -m venv /tmp/pcbenv && /tmp/pcbenv/bin/pip install shapely
/tmp/pcbenv/bin/python hardware/ecg_simulator/pcb/gen_pcb.py
```

## 4. Possible next steps

These are not implemented yet:

*   Run a resting horse HR sweep (e.g. 28 → 44 → 80 bpm) with `!EcgSim`, one biometrics
    window per step (each needs ~5 min plus an upload cycle).
*   Switch lead-off automatically (an analog switch on one lead driven by a Pico GPIO)
    so `halo_fs_08_ble_sensor_streams.yml` can cover lead-off without manual unplugging.
