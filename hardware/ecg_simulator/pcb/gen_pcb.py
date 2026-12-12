#!/usr/bin/env python3
"""ECG simulator base board for Raspberry Pi Pico / Pico 2 (H) - single layer, SMD.

Stack: this board at the bottom, Pico (H, male headers) plugged on top into
2x20 female sockets. All SMD parts and the only copper layer are on the BOTTOM
side; THT parts (sockets, output header) are inserted from the top and soldered
on the bottom. Stand the board on 4x M2.5 standoffs.

Circuit:
  Pico 3V3(OUT) pin36, GND pin33/28/13, I2C1 SDA=GP26 (pin31), SCL=GP27 (pin32)
  U1 AD5693R (MSOP-10, AD5693RBRMZ): VDD=VLOGIC=RESET=A0=3V3 (I2C addr 0x4E),
     LDAC=GND, VREF 10nF, internal 2.5 V ref, VOUT 0..2.5 V
  VOUT -> R5 1k / C5 1u (smoothing) -> C1 1u -> R1 1M -> P
  P -R2 1k- N ; N -> C2 1u -> GND   (floating 1001:1 divider, f_low ~0.3 Hz)
  P -> R3 51k || C3 47n (SJ1 bypass) -> ECGP
  N -> R4 51k || C4 47n (SJ2 bypass) -> ECGN

Outputs (this directory):
  toner_bottom_copper.svg   1:1, top (x-ray) view; print WITHOUT mirroring for toner transfer
  assembly_bottom.svg       SMD placement as seen when looking at the bottom side
  assembly_top.svg          THT placement (top side)
  gerber/                   B_Cu, B_Mask, B_Paste, Edge_Cuts, drill
Requires shapely (checks only):  python3 -m venv /tmp/pcbenv && /tmp/pcbenv/bin/pip install shapely
"""
import os
from collections import defaultdict

from shapely.geometry import LineString, Point, box
from shapely.ops import unary_union

HERE = os.path.dirname(os.path.abspath(__file__))
BW, BH = 25.4, 66.0
MIN_CLEAR = 0.2
EDGE_CLEAR = 0.4
HOLE_CLEAR = 0.5

PICO_X0 = 2.2                     # Pico outline offset on the board (Pico is 21 x 51 mm)
COL_L = PICO_X0 + 1.61            # 3.81
COL_R = PICO_X0 + 19.39           # 21.59


def pico_xy(pin):
    if pin <= 20:
        return COL_L, 1.37 + 2.54 * (pin - 1)
    return COL_R, 1.37 + 2.54 * (40 - pin)


PADS = []    # dict(ref, pin, net, shape, x, y, w, h, drill)
PARTS = {}   # ref -> dict(value, side, bbox, label_xy)


def add_pad(ref, pin, net, shape, x, y, w, h=None, drill=0.0):
    PADS.append(dict(ref=ref, pin=str(pin), net=net, shape=shape, x=x, y=y,
                     w=w, h=h if h is not None else w, drill=drill))


def two_pad(ref, value, cx, cy, vertical, net_a, net_b, size="0805"):
    """net_a = top/left pad, net_b = bottom/right pad."""
    off, along, across = {"0805": (0.9125, 1.025, 1.4), "1206": (1.4625, 1.125, 1.75)}[size]
    if vertical:
        add_pad(ref, 1, net_a, "rect", cx, cy - off, across, along)
        add_pad(ref, 2, net_b, "rect", cx, cy + off, across, along)
        bb = (cx - across / 2 - 0.15, cy - off - along / 2 - 0.15, cx + across / 2 + 0.15, cy + off + along / 2 + 0.15)
    else:
        add_pad(ref, 1, net_a, "rect", cx - off, cy, along, across)
        add_pad(ref, 2, net_b, "rect", cx + off, cy, along, across)
        bb = (cx - off - along / 2 - 0.15, cy - across / 2 - 0.15, cx + off + along / 2 + 0.15, cy + across / 2 + 0.15)
    PARTS[ref] = dict(value=value, side="bottom", bbox=bb, vertical=vertical)


# ------------------------------------------------------------------ parts
PICO_NETS = {36: "3V3", 33: "GND", 28: "GND", 13: "GND", 31: "SDA", 32: "SCL"}
for p in range(1, 41):
    x, y = pico_xy(p)
    add_pad("J1", p, PICO_NETS.get(p, f"NC{p}"), "circle", x, y, 1.7, drill=1.0)
PARTS["J1"] = dict(value="Pico socket 2x20", side="top", bbox=(PICO_X0, 0, PICO_X0 + 21, 51), vertical=True)

# U1 AD5693R MSOP-10 on bottom side. Top (x-ray) view after mirror + 180 deg:
# left column top->bottom: 5 4 3 2 1, right column top->bottom: 6 7 8 9 10
U1C = (10.5, 24.0)
U1_NETS = {1: "3V3", 2: "3V3", 3: "3V3", 4: "GND", 5: "GND", 6: "3V3",
           7: "SCL", 8: "SDA", 9: "VREF", 10: "VOUT"}
for i, pin in enumerate((5, 4, 3, 2, 1)):
    add_pad("U1", pin, U1_NETS[pin], "rect", U1C[0] - 2.1125, U1C[1] - 1.0 + 0.5 * i, 1.475, 0.3)
for i, pin in enumerate((6, 7, 8, 9, 10)):
    add_pad("U1", pin, U1_NETS[pin], "rect", U1C[0] + 2.1125, U1C[1] - 1.0 + 0.5 * i, 1.475, 0.3)
PARTS["U1"] = dict(value="AD5693R", side="bottom", bbox=(U1C[0] - 1.5, U1C[1] - 1.5, U1C[0] + 1.5, U1C[1] + 1.5),
                   vertical=False, pin1=(U1C[0] - 1.0, U1C[1] + 1.0))

two_pad("C6", "100n", 6.3875, 21.0, False, "3V3", "GND")
two_pad("C7", "1u", 6.3875, 18.8, False, "3V3", "GND")
two_pad("R6", "4k7", 16.5, 19.865 + 0.9125, True, "3V3", "SCL")
two_pad("R7", "4k7", 18.3, 21.69, True, "3V3", "SDA", size="1206")   # straddles SCL track
two_pad("C8", "10n", 16.8, 26.9125, True, "VREF", "GND")
two_pad("R5", "1k", 13.6, 27.9125, True, "VOUT", "F")
two_pad("C5", "1u", 15.8875, 29.6, False, "F", "GND")
two_pad("C1", "1u", 13.6, 32.4125, True, "F", "X")
two_pad("R1", "1M", 13.6, 35.9125, True, "X", "P")
two_pad("C2", "1u", 9.0, 35.9125, True, "GND", "N")
two_pad("R2", "1k", 11.3, 38.5, False, "N", "P")
two_pad("R3", "51k", 13.6, 41.4125, True, "P", "ECGP")
two_pad("C3", "47n", 15.6, 41.4125, True, "P", "ECGP")
two_pad("SJ1", "0R/open", 17.6, 41.4125, True, "P", "ECGP")
two_pad("R4", "51k", 9.0, 41.4125, True, "N", "ECGN")
two_pad("C4", "47n", 11.0, 41.4125, True, "N", "ECGN")
two_pad("SJ2", "0R/open", 7.0, 41.4125, True, "N", "ECGN")

add_pad("J2", 1, "ECGN", "circle", 10.16, 58.42, 1.7, drill=1.0)
add_pad("J2", 2, "ECGP", "circle", 12.70, 58.42, 1.7, drill=1.0)
PARTS["J2"] = dict(value="ECG out", side="top", bbox=(8.89, 57.15, 13.97, 59.69), vertical=False)

MOUNT_HOLES = [(7.6, 4.0), (18.0, 4.0), (3.0, 63.0), (22.4, 63.0)]
MOUNT_DRILL = 2.7

# ------------------------------------------------------------------ tracks
TRACKS = []  # (net, width, [points])


def T(net, w, *pts):
    TRACKS.append((net, w, list(pts)))


# power / ground around the DAC
T("3V3", 0.25, (7.9, 24.0), (7.9, 25.0))                       # pins 1-3
T("3V3", 0.3, (7.9, 25.0), (5.475, 25.0), (5.475, 15.0), (19.0, 15.0), (19.0, 11.53), pico_xy(36))
T("3V3", 0.25, (12.0, 23.0), (10.5, 23.0), (10.5, 24.0), (9.0, 24.0))   # A0 -> pin 3 under the body
T("3V3", 0.25, (13.1, 23.0), (14.2, 23.0), (14.2, 19.865), (18.3, 19.865))  # A0 -> pull-ups
T("GND", 0.25, (7.9, 23.0), (7.9, 23.5))                       # pins 4-5
T("GND", 0.3, (7.9, 23.0), (7.3, 23.0), (7.3, 17.0), (19.8, 17.0), (19.8, 19.15), pico_xy(33))
T("GND", 0.3, (16.8, 27.825), (16.8, 31.85), pico_xy(28))
T("GND", 0.3, pico_xy(13), (9.0, 31.85), (9.0, 35.0))
# I2C
T("SCL", 0.25, (13.1, 23.5), (15.0, 23.5), (15.0, 21.69), pico_xy(32))
T("SDA", 0.25, (13.1, 24.0), (20.0, 24.0), pico_xy(31))
T("SDA", 0.25, (18.3, 24.0), (18.3, 23.1525))
# analog
T("VREF", 0.25, (13.1, 24.5), (16.8, 24.5), (16.8, 26.0))
T("VOUT", 0.25, (13.1, 25.0), (13.6, 25.0), (13.6, 27.0))
T("F", 0.3, (13.6, 28.825), (13.6, 31.5))
T("F", 0.3, (13.6, 29.6), (14.975, 29.6))
T("X", 0.3, (13.6, 33.325), (13.6, 35.0))
T("P", 0.3, (13.6, 36.825), (13.6, 40.5), (17.6, 40.5))
T("P", 0.3, (13.6, 38.5), (12.2125, 38.5))
T("N", 0.3, (9.0, 36.825), (9.0, 40.5))
T("N", 0.3, (7.0, 40.5), (11.0, 40.5))
T("N", 0.3, (9.0, 38.5), (10.3875, 38.5))
T("ECGP", 0.3, (13.6, 42.325), (17.6, 42.325))
T("ECGP", 0.3, (13.6, 42.325), (13.6, 56.5), (12.7, 56.5), (12.7, 58.42))
T("ECGN", 0.3, (7.0, 42.325), (11.0, 42.325))
T("ECGN", 0.3, (9.0, 42.325), (9.0, 56.5), (10.16, 56.5), (10.16, 58.42))


# ------------------------------------------------------------------ checks
def pad_geom(p):
    if p["shape"] == "circle":
        return Point(p["x"], p["y"]).buffer(p["w"] / 2, quad_segs=32)
    return box(p["x"] - p["w"] / 2, p["y"] - p["h"] / 2, p["x"] + p["w"] / 2, p["y"] + p["h"] / 2)


def track_geom(w, pts):
    return LineString(pts).buffer(w / 2, quad_segs=16)


def check():
    by_net = defaultdict(list)
    for p in PADS:
        by_net[p["net"]].append(pad_geom(p))
    for net, w, pts in TRACKS:
        by_net[net].append(track_geom(w, pts))
    copper = {n: unary_union(g) for n, g in by_net.items()}
    errors = []
    pico_pads = defaultdict(list)
    for p in PADS:
        if p["ref"] == "J1":
            pico_pads[p["net"]].append(pad_geom(p))
    for n, g in copper.items():
        if g.geom_type == "Polygon" or n.startswith("NC"):
            continue
        # GND may be split: each island must land on its own Pico GND pin (joined inside the Pico)
        if n == "GND" and all(any(isl.intersects(pp) for pp in pico_pads[n]) for isl in g.geoms):
            continue
        errors.append(f"net {n} is split into {len(g.geoms)} islands")
    # each pad must lie inside its own net's copper island that also holds its tracks
    for p in PADS:
        if p["net"].startswith("NC"):
            continue
        if not any(pad_geom(p).intersects(track_geom(w, pts)) for n, w, pts in TRACKS if n == p["net"]):
            errors.append(f"pad {p['ref']}.{p['pin']} ({p['net']}) not touched by any track")
    nets = list(copper)
    worst = (99, None)
    for i in range(len(nets)):
        for j in range(i + 1, len(nets)):
            d = copper[nets[i]].distance(copper[nets[j]])
            if d < worst[0]:
                worst = (d, (nets[i], nets[j]))
            if d < MIN_CLEAR:
                errors.append(f"clearance {nets[i]}-{nets[j]}: {d:.3f} mm")
    edge = box(0, 0, BW, BH).exterior
    holes = [Point(h).buffer(MOUNT_DRILL / 2) for h in MOUNT_HOLES]
    for n, g in copper.items():
        if g.distance(edge) < EDGE_CLEAR:
            errors.append(f"net {n} too close to board edge")
        for h in holes:
            if g.distance(h) < HOLE_CLEAR:
                errors.append(f"net {n} too close to mount hole")
    # every pad must touch its own net's tracks or pads only (implicit via clearance) and
    # every multi-pad net must be one island (checked above)
    if errors:
        raise SystemExit("DRC FAILED:\n  " + "\n  ".join(errors))
    real = [n for n in nets if not n.startswith("NC")]
    print(f"DRC OK: {len(real)} nets connected, min clearance {worst[0]:.3f} mm ({worst[1][0]}/{worst[1][1]})")


# ------------------------------------------------------------------ SVG
def pad_svg(p, fill, mirror=False):
    x = BW - p["x"] if mirror else p["x"]
    s = ""
    if p["shape"] == "circle":
        s += f'<circle cx="{x:.3f}" cy="{p["y"]:.3f}" r="{p["w"] / 2}" fill="{fill}"/>'
    else:
        s += (f'<rect x="{x - p["w"] / 2:.3f}" y="{p["y"] - p["h"] / 2:.3f}" width="{p["w"]:.3f}" '
              f'height="{p["h"]:.3f}" fill="{fill}"/>')
    return s + "\n"


def tracks_svg(color, mirror=False, opacity=1.0):
    s = ""
    for _, w, pts in TRACKS:
        pp = " ".join(f"{(BW - x) if mirror else x:.3f},{y:.3f}" for x, y in pts)
        s += (f'<polyline points="{pp}" fill="none" stroke="{color}" stroke-opacity="{opacity}" '
              f'stroke-width="{w}" stroke-linecap="round" stroke-linejoin="round"/>\n')
    return s


def drills_svg(color, mirror=False):
    s = ""
    for p in PADS:
        if p["drill"]:
            x = BW - p["x"] if mirror else p["x"]
            s += f'<circle cx="{x:.3f}" cy="{p["y"]:.3f}" r="{min(p["drill"], 0.7) / 2}" fill="{color}"/>\n'
    for hx, hy in MOUNT_HOLES:
        x = BW - hx if mirror else hx
        s += f'<circle cx="{x}" cy="{hy}" r="{MOUNT_DRILL / 2}" fill="{color}" stroke="black" stroke-width="0.15"/>\n'
    return s


def svg_open(extra=0):
    return (f'<svg xmlns="http://www.w3.org/2000/svg" width="{BW}mm" height="{BH + extra}mm" '
            f'viewBox="0 0 {BW} {BH + extra}">\n<rect width="{BW}" height="{BH + extra}" fill="white"/>\n')


def write_toner():
    s = svg_open()
    s += f'<rect x="0.05" y="0.05" width="{BW - 0.1}" height="{BH - 0.1}" fill="none" stroke="black" stroke-width="0.1"/>\n'
    s += tracks_svg("black")
    for p in PADS:
        s += pad_svg(p, "black")
    s += drills_svg("white")
    s += "</svg>\n"
    open(os.path.join(HERE, "toner_bottom_copper.svg"), "w").write(s)


def label(x, y, text, size=0.9, color="white", rot=0, anchor="middle"):
    r = f' transform="rotate({rot} {x:.2f} {y:.2f})"' if rot else ""
    return (f'<text x="{x:.2f}" y="{y:.2f}" font-family="sans-serif" font-size="{size}" fill="{color}" '
            f'text-anchor="{anchor}" dominant-baseline="middle"{r}>{text}</text>\n')


# (x, y, anchor) in top-view coords for labels that would collide
LABEL_AT = {"C7": (6.39, 17.6, "middle"), "R6": (16.5, 18.4, "middle"), "R7": (18.3, 24.6, "middle"),
            "R2": (11.3, 37.25, "middle"), "C5": (15.9, 30.9, "middle")}


def write_assembly_bottom():
    """View from the bottom (mirrored), as the person soldering sees it."""
    s = svg_open(extra=6)
    s += f'<rect width="{BW}" height="{BH}" fill="#1f5f3a"/>\n'
    s += tracks_svg("#c8a24a", mirror=True, opacity=0.5)
    for p in PADS:
        s += pad_svg(p, "#d9b25a", mirror=True)
    s += drills_svg("#1f5f3a", mirror=True)
    for ref, part in PARTS.items():
        if part["side"] != "bottom":
            continue
        x0, y0, x1, y1 = part["bbox"]
        mx0, mx1 = BW - x1, BW - x0
        s += (f'<rect x="{mx0:.2f}" y="{y0:.2f}" width="{mx1 - mx0:.2f}" height="{y1 - y0:.2f}" '
              f'fill="none" stroke="white" stroke-width="0.12"/>\n')
        cx, cy = (mx0 + mx1) / 2, (y0 + y1) / 2
        if ref == "U1":
            px, py = part["pin1"]
            s += f'<circle cx="{BW - px:.2f}" cy="{py:.2f}" r="0.25" fill="white"/>\n'
            s += label(cx, cy, "U1", 0.8)
            continue
        txt = f"{ref} {part['value']}"
        if ref in LABEL_AT:
            lx, ly, anc = LABEL_AT[ref]
            s += label(BW - lx, ly, txt, 0.55, anchor=anc)
        elif part["vertical"]:
            # label beside the part
            s += label(mx1 + 0.25, cy, txt, 0.55, anchor="start", rot=0) if ref not in ("R4", "C4", "SJ2", "R3", "C3", "SJ1") else ""
        else:
            s += label(cx, y1 + 0.55, txt, 0.55)
    # electrode-model column labels (crowded area)
    s += label(BW - 15.6, 43.9, "R3 51k  C3 47n  SJ1", 0.5)
    s += label(BW - 9.0, 43.9, "SJ2  C4 47n  R4 51k", 0.5)
    for p in PADS:
        if p["ref"] == "J2":
            s += label(BW - p["x"], p["y"] + 1.6, p["net"], 0.7, "#ffe08a")
    s += label(BW / 2, BH + 1.6, "BOTTOM side (SMD) - view from below", 1.0, "black")
    s += label(BW / 2, BH + 3.4, "U1 0x4E, I2C1 GP26=SDA GP27=SCL", 0.9, "#333")
    s += "</svg>\n"
    open(os.path.join(HERE, "assembly_bottom.svg"), "w").write(s)


def write_assembly_top():
    s = svg_open(extra=6)
    s += f'<rect width="{BW}" height="{BH}" fill="#1f5f3a"/>\n'
    for p in PADS:
        if p["drill"]:
            s += pad_svg(p, "#d9b25a")
    s += drills_svg("#1f5f3a")
    s += (f'<rect x="{PICO_X0}" y="0" width="21" height="51" fill="none" stroke="white" '
          f'stroke-width="0.2" stroke-dasharray="1,0.6"/>\n')
    s += f'<rect x="{PICO_X0 + 8.5 - 4}" y="-0.5" width="8" height="5.5" fill="none" stroke="white" stroke-width="0.15"/>\n'
    s += label(PICO_X0 + 10.5, 2.5, "USB", 1.0)
    s += label(PICO_X0 + 10.5, 26, "Raspberry Pi Pico (H)", 1.2, rot=-90)
    for pin in (1, 20, 21, 40):
        x, y = pico_xy(pin)
        s += label(x + (1.6 if pin <= 20 else -1.6), y, str(pin), 0.8, "#ffe08a")
    for p in PADS:
        if p["ref"] == "J2":
            s += label(p["x"], p["y"] + 1.7, p["net"], 0.8, "#ffe08a")
    s += label(BW / 2, BH + 1.6, "TOP side (THT) - female 2x20 sockets + J2", 1.0, "black")
    s += label(BW / 2, BH + 3.4, f"{BW} x {BH} mm, copper on bottom only", 0.9, "#333")
    s += "</svg>\n"
    open(os.path.join(HERE, "assembly_top.svg"), "w").write(s)


# ------------------------------------------------------------------ Gerber
def gc(v):
    return int(round(v * 1e6))


def gy(y):
    return BH - y


def gerber_pads(pads, expand=0.0):
    apertures, body = {}, ""
    defs = ""
    for p in pads:
        key = (p["shape"], round(p["w"] + 2 * expand, 3), round(p["h"] + 2 * expand, 3))
        if key not in apertures:
            code = 20 + len(apertures)
            apertures[key] = code
            if key[0] == "circle":
                defs += f"%ADD{code}C,{key[1]:.3f}*%\n"
            else:
                defs += f"%ADD{code}R,{key[1]:.3f}X{key[2]:.3f}*%\n"
        body += f"D{apertures[key]}*\nX{gc(p['x'])}Y{gc(gy(p['y']))}D03*\n"
    return defs, body


def write_gerbers():
    out = os.path.join(HERE, "gerber")
    os.makedirs(out, exist_ok=True)
    hdr = "%FSLAX46Y46*%\n%MOMM*%\n%LPD*%\n"

    widths = sorted({w for _, w, _ in TRACKS})
    tdefs = "".join(f"%ADD{10 + i}C,{w:.3f}*%\n" for i, w in enumerate(widths))
    tbody = ""
    for _, w, pts in TRACKS:
        tbody += f"D{10 + widths.index(w)}*\nX{gc(pts[0][0])}Y{gc(gy(pts[0][1]))}D02*\n"
        for x, y in pts[1:]:
            tbody += f"X{gc(x)}Y{gc(gy(y))}D01*\n"
    pdefs, pbody = gerber_pads(PADS)
    open(os.path.join(out, "ecg_sim-B_Cu.gbl"), "w").write(hdr + tdefs + pdefs + tbody + pbody + "M02*\n")

    mdefs, mbody = gerber_pads(PADS, expand=0.05)
    open(os.path.join(out, "ecg_sim-B_Mask.gbs"), "w").write(hdr + mdefs + mbody + "M02*\n")

    sdefs, sbody = gerber_pads([p for p in PADS if not p["drill"]])
    open(os.path.join(out, "ecg_sim-B_Paste.gbp"), "w").write(hdr + sdefs + sbody + "M02*\n")

    e = hdr + "%ADD10C,0.100*%\nD10*\n"
    pts = [(0, 0), (BW, 0), (BW, BH), (0, BH), (0, 0)]
    e += f"X{gc(0)}Y{gc(0)}D02*\n" + "".join(f"X{gc(x)}Y{gc(y)}D01*\n" for x, y in pts[1:]) + "M02*\n"
    open(os.path.join(out, "ecg_sim-Edge_Cuts.gm1"), "w").write(e)

    holes = defaultdict(list)
    for p in PADS:
        if p["drill"]:
            holes[("PTH", p["drill"])].append((p["x"], p["y"]))
    d = "M48\nMETRIC,TZ\n"
    tools = sorted(holes)
    for i, (_, dr) in enumerate(tools, 1):
        d += f"T{i}C{dr:.3f}\n"
    d += "%\nG90\nG05\n"
    for i, k in enumerate(tools, 1):
        d += f"T{i}\n" + "".join(f"X{x:.3f}Y{gy(y):.3f}\n" for x, y in holes[k])
    d += "T0\nM30\n"
    open(os.path.join(out, "ecg_sim-PTH.drl"), "w").write(d)

    n = f"M48\nMETRIC,TZ\nT1C{MOUNT_DRILL:.3f}\n%\nG90\nG05\nT1\n"
    n += "".join(f"X{x:.3f}Y{gy(y):.3f}\n" for x, y in MOUNT_HOLES) + "T0\nM30\n"
    open(os.path.join(out, "ecg_sim-NPTH.drl"), "w").write(n)


def write_bom():
    pkg = {"U1": "MSOP-10 (AD5693RBRMZ)", "J1": "2x 1x20 female 2.54 mm", "J2": "1x2 male 2.54 mm",
           "R7": "1206"}
    rows = defaultdict(list)
    for ref, p in PARTS.items():
        rows[(p["value"], pkg.get(ref, "0805"))].append(ref)
    lines = ["Refs,Value,Package"]
    for (val, package), refs in sorted(rows.items(), key=lambda kv: kv[1][0]):
        lines.append(f"{' '.join(sorted(refs))},{val},{package}")
    open(os.path.join(HERE, "bom.csv"), "w").write("\n".join(lines) + "\n")


if __name__ == "__main__":
    check()
    write_toner()
    write_assembly_bottom()
    write_assembly_top()
    write_gerbers()
    write_bom()
    print("Written: toner_bottom_copper.svg, assembly_bottom.svg, assembly_top.svg, gerber/, bom.csv")
