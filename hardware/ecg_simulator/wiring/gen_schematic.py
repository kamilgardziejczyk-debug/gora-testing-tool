#!/usr/bin/env python3
"""Wiring schematic: Raspberry Pi Pico + Adafruit AD5693R breakout + passive ECG front-end.

Writes schematic.svg next to this file. Render: inkscape schematic.svg --export-type=png
"""
import os

HERE = os.path.dirname(os.path.abspath(__file__))
W, H = 1240, 760
out = []


def add(s):
    out.append(s)


def line(x1, y1, x2, y2, color="#222", w=2.2, dash=None):
    d = f' stroke-dasharray="{dash}"' if dash else ""
    add(f'<line x1="{x1}" y1="{y1}" x2="{x2}" y2="{y2}" stroke="{color}" stroke-width="{w}" stroke-linecap="round"{d}/>')


def poly(pts, color="#222", w=2.2):
    p = " ".join(f"{x},{y}" for x, y in pts)
    add(f'<polyline points="{p}" fill="none" stroke="{color}" stroke-width="{w}" stroke-linejoin="round"/>')


def text(x, y, s, size=14, anchor="middle", color="#222", weight="normal", style="normal"):
    add(f'<text x="{x}" y="{y}" font-family="DejaVu Sans, sans-serif" font-size="{size}" fill="{color}" '
        f'text-anchor="{anchor}" font-weight="{weight}" font-style="{style}">{s}</text>')


def dot(x, y):
    add(f'<circle cx="{x}" cy="{y}" r="4.5" fill="#222"/>')


def box(x, y, w, h, fill="#f4f6f8", stroke="#222", dash=None, rx=6, sw=2):
    d = f' stroke-dasharray="{dash}"' if dash else ""
    add(f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="{rx}" fill="{fill}" stroke="{stroke}" stroke-width="{sw}"{d}/>')


def res_h(x1, x2, y, name, val):
    """Horizontal IEC resistor between x1 and x2 (body 50 px)."""
    c = (x1 + x2) / 2
    line(x1, y, c - 25, y)
    line(c + 25, y, x2, y)
    add(f'<rect x="{c - 25}" y="{y - 9}" width="50" height="18" fill="white" stroke="#222" stroke-width="2.2"/>')
    text(c, y - 16, f"{name}", 13, weight="bold")
    text(c, y + 30, val, 13)


def res_v(x, y1, y2, name, val):
    c = (y1 + y2) / 2
    line(x, y1, x, c - 25)
    line(x, c + 25, x, y2)
    add(f'<rect x="{x - 9}" y="{c - 25}" width="18" height="50" fill="white" stroke="#222" stroke-width="2.2"/>')
    text(x + 16, c - 4, name, 13, anchor="start", weight="bold")
    text(x + 16, c + 14, val, 13, anchor="start")


def cap_h(x1, x2, y, name, val, label_below=False):
    c = (x1 + x2) / 2
    line(x1, y, c - 5, y)
    line(c + 5, y, x2, y)
    line(c - 5, y - 14, c - 5, y + 14, w=3)
    line(c + 5, y - 14, c + 5, y + 14, w=3)
    if label_below:
        text(c, y + 32, name, 13, weight="bold")
        text(c, y + 48, val, 13)
    else:
        text(c, y - 34, name, 13, weight="bold")
        text(c, y - 20, val, 13)


def cap_v(x, y1, y2, name, val):
    c = (y1 + y2) / 2
    line(x, y1, x, c - 5)
    line(x, c + 5, x, y2)
    line(x - 14, c - 5, x + 14, c - 5, w=3)
    line(x - 14, c + 5, x + 14, c + 5, w=3)
    text(x + 20, c - 2, name, 13, anchor="start", weight="bold")
    text(x + 20, c + 15, val, 13, anchor="start")


def gnd(x, y):
    line(x, y, x, y + 8)
    line(x - 13, y + 8, x + 13, y + 8, w=2.5)
    line(x - 8, y + 13, x + 8, y + 13, w=2.5)
    line(x - 3, y + 18, x + 3, y + 18, w=2.5)


# ------------------------------------------------------------------ title
add(f'<rect width="{W}" height="{H}" fill="white"/>')
text(30, 40, "Symulator EKG: Raspberry Pi Pico + Adafruit AD5693R + układ wejściowy", 22, anchor="start", weight="bold")
text(30, 64, "Sygnał EKG ~1 mV na wejściach ECGP/ECGN układu MAX30001 (HALO v2). Napięcie wspólne daje HALO: przewód ECGcm (E3) do węzła N, bez C2.",
     14, anchor="start", color="#555")

# ------------------------------------------------------------------ Pico
box(40, 110, 170, 290)
text(125, 140, "Raspberry Pi", 16, weight="bold")
text(125, 160, "Pico / Pico 2", 16, weight="bold")
pico_pins = [(200, "3V3(OUT)", "pin 36"), (240, "GND", "pin 38"), (300, "GP4 (SDA)", "pin 6"), (340, "GP5 (SCL)", "pin 7")]
for y, name, pin in pico_pins:
    text(200, y + 5, name, 13, anchor="end")
    text(200, y + 20, pin, 11, anchor="end", color="#777")
text(125, 372, "USB → PC", 11, color="#555")
text(125, 387, "(zasilanie i komendy)", 11, color="#555")

# ------------------------------------------------------------------ DAC breakout
box(360, 110, 170, 290, fill="#eef3fb")
text(445, 140, "Adafruit", 16, weight="bold")
text(445, 160, "AD5693R", 16, weight="bold")
dac_pins = [(200, "VIN"), (240, "GND"), (300, "SDA"), (340, "SCL")]
for y, name in dac_pins:
    text(368, y + 5, name, 13, anchor="start")
text(445, 372, "A0, LDAC, VREF:", 11, color="#555")
text(445, 388, "niepodłączone (0x4C)", 11, color="#555")
text(522, 195, "+ (VOUT)", 13, anchor="end")

# wires Pico -> DAC, STEMMA QT colours
wires = [(200, "#d62728", "czerwony"), (240, "#111111", "czarny"), (300, "#1f77b4", "niebieski"), (340, "#e6b800", "żółty")]
for y, col, name in wires:
    line(210, y, 360, y, color=col, w=3.2)
    dot(210, y)
    dot(360, y)
    text(285, y - 7, name, 11, color=col if col != "#111111" else "#111")
text(285, 385, "kabel STEMMA QT", 12, weight="bold", color="#444")
text(285, 101, "rezystory podciągające I²C 10 kΩ są na module", 11, color="#555")

# ------------------------------------------------------------------ front-end
box(560, 110, 480, 362, fill="none", stroke="#8a8a8a", dash="8,6", sw=1.5)
text(800, 462, "układ wejściowy: sprzężenie AC, dzielnik 1001:1, napięcie wspólne z ECGcm", 12, color="#666", style="italic")

Y_P, Y_N = 200, 370
dot(530, Y_P)
# VOUT -> R5 -> F
line(530, Y_P, 560, Y_P)
res_h(560, 640, Y_P, "R5", "1 kΩ")
dot(640, Y_P)
cap_v(640, Y_P, Y_P + 70, "C5", "1 µF")
gnd(640, Y_P + 70)
# C1, R1
cap_h(640, 700, Y_P, "C1", "1 µF")
res_h(700, 790, Y_P, "R1", "1 MΩ")
dot(820, Y_P)
line(790, Y_P, 820, Y_P)
text(820, Y_P - 14, "P", 14, weight="bold", color="#b03030")
# R2 P->N
res_v(820, Y_P, Y_N, "R2", "1 kΩ")
dot(820, Y_N)
text(806, Y_N + 24, "N", 14, weight="bold", color="#b03030")
# C2 (N -> GND) is not fitted on HALO v2: the ECGcm wire sets the common mode
text(745, Y_N + 5, "C2: nie montować", 12, color="#b03030", weight="bold")
text(745, Y_N + 21, "(HALO v2)", 11, color="#b03030")
# N -> ECGcm (E3) on HALO: R33 10 kΩ to MAX30001 VCM (0.65 V)
Y_CM = 412
line(820, Y_N, 820, Y_CM, color="#2e8b57", w=3)
line(820, Y_CM, 1060, Y_CM, color="#2e8b57", w=3)
text(835, Y_CM + 18, "ECGcm (E3)", 13, anchor="start", weight="bold", color="#2e8b57")
text(835, Y_CM + 34, "przewód lutowany do węzła N", 11, anchor="start", color="#2e8b57")

# electrode models
def electrode(y, rname, cname, cy_off):
    x1, x2 = 850, 960
    line(820, y, x1, y)
    dot(x1, y)
    dot(x2, y)
    res_h(x1, x2, y, rname, "51 kΩ")
    poly([(x1, y), (x1, y + cy_off), (x1 + 50, y + cy_off)])
    poly([(x2, y), (x2, y + cy_off), (x2 - 50, y + cy_off)])
    cx = (x1 + x2) / 2
    line(cx - 5, y + cy_off - 12, cx - 5, y + cy_off + 12, w=3)
    line(cx + 5, y + cy_off - 12, cx + 5, y + cy_off + 12, w=3)
    line(cx - 50 + 45, y + cy_off, cx - 5, y + cy_off)
    text(x2 + 8, y + cy_off + 5, f"{cname} 47 nF", 12, anchor="start")


electrode(Y_P, "R3", "C3", 55)
electrode(Y_N, "R4", "C4", -55)
text(893, 140, "model elektrody (wymagany przy HALO:", 12, color="#666", style="italic")
text(893, 156, "C3/C4 przewodzą prąd bioimpedancji 8 kHz)", 12, color="#666", style="italic")
line(960, Y_P, 1060, Y_P, color="#b03030", w=3)
line(960, Y_N, 1060, Y_N, color="#2a6fb0", w=3)
text(1010, Y_P - 8, "ECGP", 13, weight="bold", color="#b03030")
text(1010, Y_N - 8, "ECGN", 13, weight="bold", color="#2a6fb0")

# ------------------------------------------------------------------ DUT
box(1060, 110, 150, 330, fill="#fbf3ee")
text(1135, 138, "Equihealth", 15, weight="bold")
text(1135, 156, "HALO v2", 15, weight="bold")
text(1135, 174, "MAX30001", 13)
dot(1060, Y_P)
dot(1060, Y_N)
text(1070, Y_P + 5, "ECGP", 13, anchor="start")
text(1070, Y_N + 5, "ECGN", 13, anchor="start")
dot(1060, Y_CM)
text(1070, Y_CM + 5, "ECGcm", 13, anchor="start")
text(1070, Y_CM + 20, "R33 10k→VCM", 10, anchor="start", color="#555")
text(1135, 262, "zasilanie: PPK2", 11, color="#555")
text(1135, 278, "masa wspólna z Pico", 11, color="#555")
text(1135, 294, "(oba na USB rpi4)", 11, color="#555")

# ------------------------------------------------------------------ notes
notes = [
    "HALO v2: C1, R1, R2, R3∥C3, R4∥C4 i przewód ECGcm (E3) do węzła N. C2 nie montować. R5/C5 tylko wygładzają schodki przetwornika.",
    "R3∥C3 i R4∥C4 są wymagane: C3/C4 przewodzą prąd bioimpedancji 48 µA, 8 kHz. Bez C4 na N jest ~2 V p-p i HALO zgłasza odłączenie.",
    "ECGcm utrzymuje ECGP/ECGN na ~0,6 V (dopuszczalne okno VMID ± 300 mV). Zmierzono: N 598 mV, P 604 mV, ECGcm 646 mV.",
    "R1/R2 = 1001:1. 1 V na wyjściu przetwornika daje ~1 mV między ECGP a ECGN. Linia bazowa to środek zakresu (1,25 V).",
    "Test odłączenia: wyjmij przewód ECGP albo ECGN. Luźny styk na N spada poniżej ~537 mV i HALO na przemian zgłasza podłączenie i odłączenie.",
    "Rezystory 1% wystarczą (tolerancja wpływa tylko na amplitudę). Na płytce stykowej trzymaj przewody ECGP/ECGN krótkie i skręcone.",
]
text(40, 500, "Uwagi", 16, anchor="start", weight="bold")
for i, n in enumerate(notes):
    text(40, 528 + i * 26, f"{i + 1}. {n}", 13.5, anchor="start")

text(40, 712, "Elementy: R1 1 MΩ · R2 1 kΩ · C1 1 µF ceramiczny · R3, R4 51 kΩ · C3, C4 47 nF · opcjonalnie R5 1 kΩ, C5 1 µF · C2 nie montować",
     13, anchor="start", color="#333", weight="bold")
text(40, 736, "Program Pico: hardware/ecg_simulator/pico/main.py (OUTPUT=\"dac\", I2C0 GP4/GP5, adres 0x4C)", 12, anchor="start", color="#555")

svg = (f'<svg xmlns="http://www.w3.org/2000/svg" width="{W}" height="{H}" viewBox="0 0 {W} {H}">\n'
       + "\n".join(out) + "\n</svg>\n")
open(os.path.join(HERE, "schematic.svg"), "w").write(svg)
print("schematic.svg written")
