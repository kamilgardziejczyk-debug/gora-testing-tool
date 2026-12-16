# ECG simulator for Raspberry Pi Pico (MicroPython) -> MAX30001 ECGP/ECGN.
#
# OUTPUT = "dac": AD5693R, 0..2.5 V, 16 bit. Wiring: hardware/ecg_simulator/wiring/schematic.svg.
#   Adafruit breakout (default): I2C0 GP4=SDA, GP5=SCL, addr 0x4C (pull-ups on the module)
#   pcb/ base board:             I2C1 GP26=SDA, GP27=SCL, addr 0x4E -> change DAC_* below
# OUTPUT = "pwm": no DAC, PWM on GP15 through a 2x RC low-pass (1k/1uF, 1k/1uF) instead.
#
# Front-end (same for both):
#
#   DAC + --[R5 1k]--+--||C1 1uF--[R1 1M]--+--[R3 51k || C3 47nF]-- ECGP
#                 [C5 1uF]                 |
#   GND -------------+                  [R2 1k]
#                                          |
#   GND ------------------||C2 1uF---------+--[R4 51k || C4 47nF]-- ECGN
#                                          |
#                          HALO v2: wire to ECGcm (E3, VCM via 10k), C2 left out
#
# - C1 (ceramic, non-polar) blocks DC. On HALO v2 the common mode comes from the
#   ECGcm wire, so the Pico may share ground with the DUT. Without it, keep the Pico
#   ground separate from the DUT (see docs/ecg-simulator.md).
# - C3/C4 carry HALO's 8 kHz BioZ current (same electrodes); they are not optional.
# - Divider R1/R2 = 1001:1 -> 1 V at the DAC = ~1 mV at the input. f_low ~0.3 Hz.
# - DC lead-off current (50 nA) flows through 51k+1k+51k, so lead-off stays quiet.
#   To simulate lead-off, unplug the ECGP or ECGN wire.
#
# Serial commands (USB CDC, e.g. `mpremote connect /dev/ttyACM0 repl` or screen):
#   hr <bpm>       heart rate (default 36, resting horse)
#   hrv <frac>     RR std as fraction of RR (default 0.03)
#   amp <mV>       R-wave amplitude (default 1.0)
#   inv            invert polarity (base-apex horse lead has negative QRS)
#   noise <uV>     white noise RMS
#   hum <uV>       50 Hz mains amplitude
#   wander <uV>    0.3 Hz baseline wander amplitude
#   on / off       output on/off (off = flat baseline)
#   status

import math
import random
import select
import sys
import time
from machine import I2C, Pin, PWM

OUTPUT = "dac"     # "dac" (AD5693R board) or "pwm"
PWM_PIN = 15
PWM_FREQ = 30_000  # 125 MHz / 30 kHz ~= 4166 steps (~12 bit)
DAC_I2C_ID, DAC_SDA, DAC_SCL, DAC_ADDR = 0, 4, 5, 0x4C   # pcb_smd board: 1, 26, 27, 0x4E
FS = 1000          # Output sample rate [Hz]
VREF = 2.5 if OUTPUT == "dac" else 3.3
DIV = 1001.0       # Divider ratio
VMID = VREF / 2


class DacOut:
    """AD5693R: cmd 0x40 = control reg (0 = normal mode, internal ref on, gain x1),
    cmd 0x30 = write input + DAC register."""

    def __init__(self):
        self.i2c = I2C(DAC_I2C_ID, sda=Pin(DAC_SDA), scl=Pin(DAC_SCL), freq=400_000)
        self.buf = bytearray(3)
        self.buf[0] = 0x30
        self.i2c.writeto(DAC_ADDR, b"\x40\x00\x00")

    def write_u16(self, code):
        self.buf[1] = code >> 8
        self.buf[2] = code & 0xFF
        self.i2c.writeto(DAC_ADDR, self.buf)


class PwmOut:
    def __init__(self):
        self.pwm = PWM(Pin(PWM_PIN))
        self.pwm.freq(PWM_FREQ)

    def write_u16(self, code):
        self.pwm.duty_u16(code)

# Waves relative to R peak: (center [s], sigma [s], relative amplitude).
# T wave position scales with RR (Bazett-like), handled in beat().
# QRS ~100 ms wide, as in a horse (R FWHM ~47 ms), so a 50 Hz raw ECG capture
# (one sample per 20 ms) still holds 2-3 samples of the R wave.
WAVES = (
    ("P", -0.22, 0.025, 0.15),
    ("Q", -0.045, 0.012, -0.12),
    ("R", 0.0, 0.020, 1.0),
    ("S", 0.045, 0.014, -0.25),
    ("T", None, 0.060, 0.30),
)

cfg = {
    "hr": 36.0,
    "hrv": 0.03,
    "amp": 1.0,
    "inv": False,
    "noise": 0.0,
    "hum": 0.0,
    "wander": 0.0,
    "on": True,
}


def beat(t, rr):
    """Single beat value (R = 1.0) at time t [s] relative to its R peak."""
    v = 0.0
    for _, c, s, a in WAVES:
        if c is None:
            c = 0.30 * math.sqrt(rr)
        d = t - c
        if -5 * s < d < 5 * s:
            v += a * math.exp(-d * d / (2 * s * s))
    return v


def gauss():
    # Box-Muller (MicroPython random has no gauss)
    u1 = random.random() or 1e-9
    return math.sqrt(-2 * math.log(u1)) * math.cos(2 * math.pi * random.random())


def handle(line):
    parts = line.split()
    if not parts:
        return
    cmd = parts[0].lower()
    try:
        if cmd in ("hr", "hrv", "amp", "noise", "hum", "wander") and len(parts) > 1:
            cfg[cmd] = float(parts[1])
            if cmd == "hr":
                cfg["hr"] = min(max(cfg["hr"], 10.0), 240.0)
        elif cmd == "inv":
            cfg["inv"] = not cfg["inv"]
        elif cmd in ("on", "off"):
            cfg["on"] = cmd == "on"
        elif cmd != "status":
            print("? hr|hrv|amp|inv|noise|hum|wander|on|off|status")
            return
    except ValueError:
        print("bad value")
        return
    print(cfg)


def main():
    out = DacOut() if OUTPUT == "dac" else PwmOut()
    poll = select.poll()
    poll.register(sys.stdin, select.POLLIN)
    buf = ""

    dt = 1.0 / FS
    period_us = 1_000_000 // FS
    rr = 60.0 / cfg["hr"]
    rr_next = rr
    t = 0.0      # time since last R peak
    tg = 0.0     # global time for hum/wander
    deadline = time.ticks_add(time.ticks_us(), period_us)
    print("ECG sim ready", cfg)

    while True:
        # Signal in mV at MAX30001 input
        v = 0.0
        if cfg["on"]:
            v = beat(t, rr) + beat(t - rr, rr_next)  # current beat + P/Q of the next one
            v *= -cfg["amp"] if cfg["inv"] else cfg["amp"]
        if cfg["noise"]:
            v += cfg["noise"] * 1e-3 * gauss()
        if cfg["hum"]:
            v += cfg["hum"] * 1e-3 * math.sin(2 * math.pi * 50 * tg)
        if cfg["wander"]:
            v += cfg["wander"] * 1e-3 * math.sin(2 * math.pi * 0.3 * tg)

        vout = VMID + v * 1e-3 * DIV
        duty = int(vout / VREF * 65535)
        out.write_u16(0 if duty < 0 else 65535 if duty > 65535 else duty)

        t += dt
        tg += dt
        if t >= rr:
            t -= rr
            rr = rr_next
            base = 60.0 / cfg["hr"]
            rr_next = max(0.25, base * (1 + cfg["hrv"] * gauss()))

        # Non-blocking command input
        while poll.poll(0):
            ch = sys.stdin.read(1)
            if ch in "\r\n":
                handle(buf)
                buf = ""
            else:
                buf += ch

        # Pace to FS
        while time.ticks_diff(deadline, time.ticks_us()) > 0:
            pass
        deadline = time.ticks_add(deadline, period_us)


main()
