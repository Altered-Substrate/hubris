#!/usr/bin/env python3
# SPDX-License-Identifier: CERN-OHL-S-2.0
"""Hubris 1.0 device card (OECT-01), rev B: writes fab-ready Gerbers, an empty drill file and a preview SVG.

Run:  python3 hardware/card/make_card.py               rev B           (outputs into hardware/card/out/)
      python3 hardware/card/make_card.py --strip-gate  rev B-SG: gate copper is only a 0.8 mm contact strip, so the
                                                            gate film sits mostly on bare FR-4 (hedge against ENIG; round 2 review)

Units are mm. Origin is the card's bottom-left corner; x runs along the 45 mm side, contacts on the right edge.
Rev A (never ordered) followed the product brief's channel, W 1 mm x L 0.3 mm. The 2026-11-24 design review showed that
gives mA currents (32x Gkoupidenis 2015's W/L) and a ~1 ms electronic time constant, so rev B copies the paper's
channel length instead: L 2.4 mm, W 0.5 mm (set by the PEDOT:PSS stripe), 4 x 4 mm gate, 11.1 mm well, G / D / S top to bottom.
Every number lives in the CONSTANTS block so a later revision changes one place.
"""
import math, pathlib, sys, zipfile
STRIP_GATE = "--strip-gate" in sys.argv
REV = "rev B-SG (strip gate)" if STRIP_GATE else "rev B"

# ---------------------------------------------------------------- CONSTANTS
CARD_W, CARD_H = 45.0, 20.0
WELL_C, WELL_R = (14.85, 10.0), 5.55        # silicone well, 11.1 mm inner diameter (7/16 in punch; silk guide only). Fill 80-100 uL
CH_GAP_X0 = 11.00                           # channel gap: x 11.0 .. 13.4 (L = 2.4 mm, as Gkoupidenis 2015)
CH_L, CH_W = 2.40, 1.00                     # channel length (gap) and copper pad height where S and D face
PEDOT_W = 0.50                              # PEDOT:PSS stripe width across the gap: this sets the channel W
PEDOT_OVERLAP = 0.60                        # stripe runs this far past the gap: past the window's 0.3 mm of gold, onto mask
CH_Y0 = WELL_C[1] - CH_W / 2                # channel y 9.5 .. 10.5
GATE = (14.9, 8.0, 18.9, 12.0)              # 4 x 4 mm gate pad (x0, y0, x1, y1), inside the well
TRACE = 0.50                                # trace width
FINGER_X0, FINGER_X1, FINGER_H = 37.0, 44.5, 1.80   # edge fingers, 2.54 mm pitch (6-position card-edge socket)
PITCH = 2.54
MASK_GROW = 0.08                            # solder-mask opening grows past copper by this much (OSH Park alignment 0.076)
CH_WINDOW = (10.70, 9.65, 13.70, 10.35)     # mask opening: the gap plus 0.3 mm of each pad, 0.15 mm inside the pad edges

finger_y = [CARD_H / 2 + (k - 2.5) * PITCH for k in range(6)]   # centres, bottom to top
NETS = {"S": finger_y[0:2], "D": finger_y[2:4], "G": finger_y[4:6]}

# Copper shapes per net: rectangles (x0, y0, x1, y1) and polylines (list of points, drawn with TRACE width).
rects, lines = [], []
def rect(x0, y0, x1, y1): rects.append((min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1)))
def line(*pts): lines.append(pts)

# Source and drain pads, facing across the 2.4 mm gap; 1 mm tall, wider than the 0.5 mm stripe for hand alignment.
S_PAD = (9.0, CH_Y0, CH_GAP_X0, CH_Y0 + CH_W)
D_PAD = (CH_GAP_X0 + CH_L, CH_Y0, 14.3, CH_Y0 + CH_W)
GATE_STRIP = (GATE[0], GATE[3] - 0.8, GATE[2], GATE[3])   # variant: copper only along the gate's top edge, where the trace lands
rect(*S_PAD); rect(*D_PAD); rect(*(GATE_STRIP if STRIP_GATE else GATE))

# Fingers and a bus joining each pair.
for net, ys in NETS.items():
    for y in ys:
        rect(FINGER_X0, y - FINGER_H / 2, FINGER_X1, y + FINGER_H / 2)
bus_x0 = {"S": 35.0, "D": 33.0, "G": 33.0}
for net, ys in NETS.items():
    rect(bus_x0[net], ys[0] - FINGER_H / 2, FINGER_X0 + 0.5, ys[1] + FINGER_H / 2)

# Traces (under solder mask everywhere).
line((9.25, 10.0), (6.5, 10.0), (6.5, 1.5), (35.25, 1.5), (35.25, NETS["S"][0] - FINGER_H / 2 + 0.25))   # S: out left, along the bottom
line((14.0, CH_Y0 + 0.25), (14.0, 5.0), (33.25, 5.0), (33.25, NETS["D"][0] - FINGER_H / 2 + 0.25))         # D: down, along y = 5
line((16.9, 11.75), (16.9, 18.3), (33.25, 18.3), (33.25, NETS["G"][1] + FINGER_H / 2 - 0.25))              # G: up, along y = 18.3

# Mask openings: fingers, the channel window and the gate pad. Everything else is covered.
mask = [(FINGER_X0 - MASK_GROW, y - FINGER_H / 2 - MASK_GROW, CARD_W, y + FINGER_H / 2 + MASK_GROW)
        for ys in NETS.values() for y in ys]
mask.append(CH_WINDOW)
mask.append((GATE[0] - MASK_GROW, GATE[1] - MASK_GROW, GATE[2] + MASK_GROW, GATE[3] + MASK_GROW))

# PEDOT:PSS areas (for the preview and the vinyl stencil, not a fab layer): a stripe over the channel window, the gate.
PEDOT = [(CH_GAP_X0 - PEDOT_OVERLAP, WELL_C[1] - PEDOT_W / 2, CH_GAP_X0 + CH_L + PEDOT_OVERLAP, WELL_C[1] + PEDOT_W / 2),
         (GATE[0] - 0.2, GATE[1] - 0.2, GATE[2] + 0.2, GATE[3] + 0.2)]

# Silkscreen: well placement ring just outside the 11.1 mm well (sits under the silicone wall), labels as tick marks.
SILK_RING_R = WELL_R + 0.6

# ---------------------------------------------------------------- CHECKS
def overlap(a, b): return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]
assert abs((D_PAD[0] - S_PAD[2]) - CH_L) < 1e-9, "channel length"
gx = max(math.dist(WELL_C, (x, y)) for x in (GATE[0], GATE[2]) for y in (GATE[1], GATE[3]))
assert gx < WELL_R, f"gate corner outside the well ({gx:.2f} mm)"
gs = max(math.dist(WELL_C, (x, y)) for x in (PEDOT[1][0], PEDOT[1][2]) for y in (PEDOT[1][1], PEDOT[1][3]))
assert gs < WELL_R - 0.5, f"gate stencil corner within 0.5 mm of the well wall ({gs:.2f} mm)"
assert all(math.dist(WELL_C, (x, y)) < WELL_R for x in (CH_WINDOW[0], CH_WINDOW[2]) for y in (CH_WINDOW[1], CH_WINDOW[3])), "channel window outside the well"
assert GATE[0] - D_PAD[2] >= 0.5, "drain pad too close to gate"
assert CH_WINDOW[1] - S_PAD[1] >= 0.1 and S_PAD[3] - CH_WINDOW[3] >= 0.1, "channel window must sit inside the pads (mask alignment 0.076)"
assert PEDOT[0][1] > CH_WINDOW[1] and PEDOT[0][3] < CH_WINDOW[3], "stripe narrower than the window"
assert all(math.dist(WELL_C, (x, y)) < WELL_R for x in (PEDOT[0][0], PEDOT[0][2]) for y in (PEDOT[0][1], PEDOT[0][3])), "stripe outside the well"
assert FINGER_X1 <= CARD_W - 0.5, "copper too close to the contact edge"
for net, ys in NETS.items():
    others = [y for n, v in NETS.items() if n != net for y in v]
    assert min(abs(a - b) for a in ys for b in others) - FINGER_H >= 0.7, "finger spacing"

# ---------------------------------------------------------------- GERBER WRITER
def n(v): return f"{round(v * 1e6):d}"
def header(name, func):
    return [f"G04 Hubris 1.0 device card OECT-01 {REV}, {name}*", f"%TF.FileFunction,{func}*%",
            "%FSLAX46Y46*%", "%MOMM*%", "%LPD*%", "%ADD10C,0.500*%", "%ADD11C,0.150*%", "%ADD12C,0.100*%", "G01*"]
def region(r):
    x0, y0, x1, y1 = r
    return ["G36*", f"X{n(x0)}Y{n(y0)}D02*", f"X{n(x1)}Y{n(y0)}D01*", f"X{n(x1)}Y{n(y1)}D01*",
            f"X{n(x0)}Y{n(y1)}D01*", f"X{n(x0)}Y{n(y0)}D01*", "G37*"]
def poly(pts, ap):
    out = [f"D{ap}*", f"X{n(pts[0][0])}Y{n(pts[0][1])}D02*"]
    return out + [f"X{n(x)}Y{n(y)}D01*" for x, y in pts[1:]]
def write(path, body): path.write_text("\n".join(body + ["M02*"]) + "\n")

out = pathlib.Path(__file__).with_name("out"); out.mkdir(exist_ok=True)
stem = "hubris-card-revB-SG" if STRIP_GATE else "hubris-card-revB"
top = header("top copper", "Copper,L1,Top")
for r in rects: top += region(r)
for pts in lines: top += poly(pts, 10)
write(out / f"{stem}.GTL", top)
write(out / f"{stem}.GBL", header("bottom copper (empty)", "Copper,L2,Bot"))
tm = header("top solder mask openings", "Soldermask,Top")
for r in mask: tm += region(r)
write(out / f"{stem}.GTS", tm)
write(out / f"{stem}.GBS", header("bottom solder mask (no openings)", "Soldermask,Bot"))
silk = header("top silkscreen", "Legend,Top")
ring = [(WELL_C[0] + SILK_RING_R * math.cos(2 * math.pi * i / 72), WELL_C[1] + SILK_RING_R * math.sin(2 * math.pi * i / 72)) for i in range(73)]
silk += poly(ring, 11)
silk += poly([(1.5, 18.5), (4.5, 18.5)], 11)            # orientation bar, top-left corner (G side up)
write(out / f"{stem}.GTO", silk)
# Bottom silkscreen: company and product name. Gerber bottom layers are drawn as seen through the board from the top,
# so x is mirrored here; the text reads normally when the card is flipped over. Kept left of x = 32 (clear of the
# edge-finger area, so nothing adds thickness where the socket grips).
FONT = {  # stroke font on a 4 wide x 6 tall grid; each glyph is a list of polylines
    "A": [[(0, 0), (0, 4), (2, 6), (4, 4), (4, 0)], [(0, 3), (4, 3)]],
    "B": [[(0, 0), (0, 6), (3, 6), (4, 5), (4, 4), (3, 3), (0, 3)], [(3, 3), (4, 2), (4, 1), (3, 0), (0, 0)]],
    "C": [[(4, 1), (3, 0), (1, 0), (0, 1), (0, 5), (1, 6), (3, 6), (4, 5)]],
    "D": [[(0, 0), (0, 6), (3, 6), (4, 5), (4, 1), (3, 0), (0, 0)]],
    "E": [[(4, 0), (0, 0), (0, 6), (4, 6)], [(0, 3), (3, 3)]],
    "G": [[(4, 5), (3, 6), (1, 6), (0, 5), (0, 1), (1, 0), (3, 0), (4, 1), (4, 3), (2, 3)]],
    "H": [[(0, 0), (0, 6)], [(4, 0), (4, 6)], [(0, 3), (4, 3)]],
    "I": [[(1, 0), (3, 0)], [(2, 0), (2, 6)], [(1, 6), (3, 6)]],
    "L": [[(0, 6), (0, 0), (4, 0)]],
    "O": [[(1, 0), (0, 1), (0, 5), (1, 6), (3, 6), (4, 5), (4, 1), (3, 0), (1, 0)]],
    "R": [[(0, 0), (0, 6), (3, 6), (4, 5), (4, 4), (3, 3), (0, 3)], [(2, 3), (4, 0)]],
    "S": [[(4, 5), (3, 6), (1, 6), (0, 5), (0, 4), (1, 3), (3, 3), (4, 2), (4, 1), (3, 0), (1, 0), (0, 1)]],
    "T": [[(0, 6), (4, 6)], [(2, 6), (2, 0)]],
    "U": [[(0, 6), (0, 1), (1, 0), (3, 0), (4, 1), (4, 6)]],
    "V": [[(0, 6), (2, 0), (4, 6)]],
    "0": [[(1, 0), (0, 1), (0, 5), (1, 6), (3, 6), (4, 5), (4, 1), (3, 0), (1, 0)], [(0, 1), (4, 5)]],
    "1": [[(1, 5), (2, 6), (2, 0)], [(1, 0), (3, 0)]],
    ".": [[(1.6, 0), (2.4, 0)]],
    "-": [[(1, 3), (3, 3)]],
    " ": [],
}
def text(s, x, y, h):
    """Polylines for s, left end at (x, y), cap height h mm, mirrored for the bottom layer."""
    k, adv, out = h / 6, h * 0.95, []
    for i, ch in enumerate(s):
        for stroke in FONT[ch]:
            out.append([(CARD_W - (x + i * adv + gx * k), y + gy * k) for gx, gy in stroke])
    return out
bot_silk = header("bottom silkscreen (mirrored text)", "Legend,Bot")
for x, y, h, s in [(2.0, 13.5, 1.7, "ALTERED SUBSTRATE"),
                   (2.0, 8.5, 2.4, "HUBRIS 1.0"),
                   (2.0, 4.5, 1.4, "OECT-01 " + ("REV B-SG" if STRIP_GATE else "REV B"))]:
    assert x + len(s) * h * 0.95 < 32.0, f"bottom text too long: {s}"
    for pts in text(s, x, y, h): bot_silk += poly(pts, 11)
write(out / f"{stem}.GBO", bot_silk)
write(out / f"{stem}.GKO", header("board outline", "Profile,NP") +
      poly([(0, 0), (CARD_W, 0), (CARD_W, CARD_H), (0, CARD_H), (0, 0)], 12))
(out / f"{stem}.XLN").write_text("M48\nMETRIC,TZ\n%\nM30\n")   # no holes on the card

with zipfile.ZipFile(out / f"{stem}-gerbers.zip", "w", zipfile.ZIP_DEFLATED) as z:
    for ext in ("GTL", "GBL", "GTS", "GBS", "GTO", "GBO", "GKO", "XLN"):
        z.write(out / f"{stem}.{ext}", f"{stem}.{ext}")

# ---------------------------------------------------------------- PREVIEW SVG (10 px per mm, y flipped)
S = 20
def R(r, fill, extra=""):
    x0, y0, x1, y1 = r
    return f'<rect x="{x0*S:.1f}" y="{(CARD_H-y1)*S:.1f}" width="{(x1-x0)*S:.1f}" height="{(y1-y0)*S:.1f}" fill="{fill}" {extra}/>'
def P(pts, stroke, w):
    d = " ".join(f"{'M' if i == 0 else 'L'}{x*S:.1f} {(CARD_H-y)*S:.1f}" for i, (x, y) in enumerate(pts))
    return f'<path d="{d}" fill="none" stroke="{stroke}" stroke-width="{w*S}" stroke-linecap="round" stroke-linejoin="round"/>'
svg = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="-40 -60 {CARD_W*S+180} {CARD_H*S+140}" width="{CARD_W*S+220}" font-family="Helvetica,Arial,sans-serif">',
       f'<rect x="-40" y="-60" width="{CARD_W*S+220}" height="{CARD_H*S+200}" fill="#fff"/>',
       R((0, 0, CARD_W, CARD_H), "#2f6b3a", 'rx="6"')]
svg += [R(r, "#c9a640") for r in rects] + [P(pts, "#c9a640", TRACE) for pts in lines]
svg += [R(r, "#e7c24f", 'stroke="#fff3c4" stroke-width="1"') for r in mask]           # exposed gold
svg += [R(r, "#2a56b8", 'opacity=".75"') for r in PEDOT]
svg += [f'<circle cx="{WELL_C[0]*S}" cy="{(CARD_H-WELL_C[1])*S}" r="{WELL_R*S}" fill="none" stroke="#bcd6ef" stroke-width="6" opacity=".8"/>']
svg += [P(ring, "#ffffff", 0.15), P([(1.5, 18.5), (4.5, 18.5)], "#ffffff", 0.15)]
for net, ys in NETS.items():
    svg.append(f'<text x="{CARD_W*S+12}" y="{(CARD_H-sum(ys)/2)*S+7}" font-size="20" font-weight="700">{net}</text>')
svg.append(f'<text x="0" y="-30" font-size="18">Hubris 1.0 device card, {REV}: 45 × 20 mm, 2 layers, ENIG. Gold = exposed (mask open), blue = PEDOT:PSS (stencil), ring = well.</text>')
svg.append(f'<text x="0" y="{CARD_H*S+40}" font-size="16">Channel L {CH_L} mm × W {PEDOT_W} mm (PEDOT stripe) · gate 4 × 4 mm · fingers 2.54 mm pitch, paired (S, D, G) · no holes</text>')
svg.append("</svg>")
(out / f"{stem}-preview.svg").write_text("\n".join(svg))

# Vinyl stencil for the PEDOT:PSS coat (1:1, cut lines are the openings).
st = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{CARD_W}mm" height="{CARD_H}mm" viewBox="0 0 {CARD_W} {CARD_H}">',
      f'<rect x="0" y="0" width="{CARD_W}" height="{CARD_H}" fill="none" stroke="#000" stroke-width="0.1"/>']
st += [f'<rect x="{x0}" y="{CARD_H-y1}" width="{x1-x0:.2f}" height="{y1-y0:.2f}" fill="none" stroke="#f00" stroke-width="0.05"/>' for x0, y0, x1, y1 in PEDOT]
(out / f"{stem}-pedot-stencil.svg").write_text("\n".join(st + ["</svg>"]) + "\n")
print("wrote", out)
