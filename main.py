#!/usr/bin/env python3
"""Hamster vs. Croissant: The Wordless Rescue.

A wordless comedy illustration drawn procedurally with the Python standard
library only.  A tiny hamster leans into a rope and drags a bakery croissant
several times its own size across a cozy kitchen counter toward a burrow
doorway that is obviously far too small for the pastry.  No text anywhere.

Rendered at 2x supersampling and box-downsampled to 1024x1024 for smooth
anti-aliased edges.  Writes /output/entry.png by default, or argv[1].
"""

import math
import os
import random
import struct
import sys
import zlib

SIZE = 1024
SS = 2  # supersampling factor


# --------------------------------------------------------------------------
# colour helpers
# --------------------------------------------------------------------------

def hexcol(h):
    h = h.lstrip("#")
    return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16))


def mix(a, b, t):
    return (
        int(a[0] + (b[0] - a[0]) * t),
        int(a[1] + (b[1] - a[1]) * t),
        int(a[2] + (b[2] - a[2]) * t),
    )


# --------------------------------------------------------------------------
# raster canvas (RGB bytearray) with scanline polygon fill
# --------------------------------------------------------------------------

class Canvas:
    def __init__(self, w, h, scale, dy=0):
        self.w = w
        self.h = h
        self.s = scale
        self.dy = dy  # design-space vertical shift for the whole scene
        self.buf = bytearray(w * h * 3)

    def _span(self, y, x0, x1, color, alpha):
        if y < 0 or y >= self.h:
            return
        x0 = max(0, x0)
        x1 = min(self.w - 1, x1)
        if x1 < x0:
            return
        base = (y * self.w + x0) * 3
        n = x1 - x0 + 1
        if alpha >= 0.999:
            self.buf[base:base + n * 3] = bytes(color) * n
        else:
            ia = 1.0 - alpha
            r, g, b = color
            buf = self.buf
            i = base
            for _ in range(n):
                buf[i] = int(buf[i] * ia + r * alpha)
                buf[i + 1] = int(buf[i + 1] * ia + g * alpha)
                buf[i + 2] = int(buf[i + 2] * ia + b * alpha)
                i += 3

    def fill_polygon(self, pts, color, alpha=1.0, color_bottom=None):
        """pts in design coordinates (1024 space).  Optional vertical
        gradient from `color` (top of bbox) to `color_bottom`."""
        s = self.s
        P = [(x * s, (y + self.dy) * s) for (x, y) in pts]
        ys = [p[1] for p in P]
        y_lo = max(0, int(math.floor(min(ys))))
        y_hi = min(self.h - 1, int(math.ceil(max(ys))))
        span_y = max(1.0, max(ys) - min(ys))
        n = len(P)
        for y in range(y_lo, y_hi + 1):
            yc = y + 0.5
            nodes = []
            for i in range(n):
                x1, y1 = P[i]
                x2, y2 = P[(i + 1) % n]
                if (y1 <= yc < y2) or (y2 <= yc < y1):
                    nodes.append(x1 + (yc - y1) * (x2 - x1) / (y2 - y1))
            if len(nodes) < 2:
                continue
            nodes.sort()
            if color_bottom is not None:
                t = (yc - min(ys)) / span_y
                col = mix(color, color_bottom, min(1.0, max(0.0, t)))
            else:
                col = color
            for i in range(0, len(nodes) - 1, 2):
                self._span(y, int(math.ceil(nodes[i] - 0.5)),
                           int(math.floor(nodes[i + 1] - 0.5)), col, alpha)

    def fill_rect(self, x0, y0, x1, y1, color, alpha=1.0, color_bottom=None):
        self.fill_polygon([(x0, y0), (x1, y0), (x1, y1), (x0, y1)],
                          color, alpha, color_bottom)

    def ellipse_pts(self, cx, cy, rx, ry, rot_deg=0.0, seg=72):
        rot = math.radians(rot_deg)
        ca, sa = math.cos(rot), math.sin(rot)
        pts = []
        for i in range(seg):
            t = 2.0 * math.pi * i / seg
            ex, ey = rx * math.cos(t), ry * math.sin(t)
            pts.append((cx + ex * ca - ey * sa, cy + ex * sa + ey * ca))
        return pts

    def ellipse(self, cx, cy, rx, ry, color, alpha=1.0, rot=0.0,
                color_bottom=None):
        self.fill_polygon(self.ellipse_pts(cx, cy, rx, ry, rot),
                          color, alpha, color_bottom)

    def circle(self, cx, cy, r, color, alpha=1.0, color_bottom=None):
        self.ellipse(cx, cy, r, r, color, alpha, 0.0, color_bottom)

    def capsule(self, p1, p2, width, color, alpha=1.0):
        """Thick line with round caps."""
        (x1, y1), (x2, y2) = p1, p2
        dx, dy = x2 - x1, y2 - y1
        length = math.hypot(dx, dy) or 1.0
        nx, ny = -dy / length * width / 2.0, dx / length * width / 2.0
        self.fill_polygon([(x1 + nx, y1 + ny), (x2 + nx, y2 + ny),
                           (x2 - nx, y2 - ny), (x1 - nx, y1 - ny)],
                          color, alpha)
        self.circle(x1, y1, width / 2.0, color, alpha)
        self.circle(x2, y2, width / 2.0, color, alpha)

    def polyline(self, pts, width, color, alpha=1.0, closed=False):
        # Ribbon polygon (single fill) so translucent strokes stay even
        # instead of beading at every segment joint.
        seq = list(pts) + ([pts[0]] if closed else [])
        if len(seq) < 2:
            return
        left, right = [], []
        for i, (x, y) in enumerate(seq):
            if i == 0:
                dx, dy = seq[1][0] - x, seq[1][1] - y
            elif i == len(seq) - 1:
                dx, dy = x - seq[i - 1][0], y - seq[i - 1][1]
            else:
                dx, dy = seq[i + 1][0] - seq[i - 1][0], seq[i + 1][1] - seq[i - 1][1]
            length = math.hypot(dx, dy) or 1.0
            nx, ny = -dy / length * width / 2.0, dx / length * width / 2.0
            left.append((x + nx, y + ny))
            right.append((x - nx, y - ny))
        self.fill_polygon(left + right[::-1], color, alpha)
        self.circle(seq[0][0], seq[0][1], width / 2.0, color, alpha)
        self.circle(seq[-1][0], seq[-1][1], width / 2.0, color, alpha)

    def arc(self, cx, cy, rx, ry, start_deg, end_deg, width, color,
            alpha=1.0, rot=0.0):
        steps = max(8, int(abs(end_deg - start_deg) / 6))
        r = math.radians(rot)
        ca, sa = math.cos(r), math.sin(r)
        pts = []
        for i in range(steps + 1):
            t = math.radians(start_deg + (end_deg - start_deg) * i / steps)
            ex, ey = rx * math.cos(t), ry * math.sin(t)
            pts.append((cx + ex * ca - ey * sa, cy + ex * sa + ey * ca))
        self.polyline(pts, width, color, alpha)

    def bezier(self, p0, p1, p2, p3, steps=40):
        pts = []
        for i in range(steps + 1):
            t = i / steps
            mt = 1.0 - t
            x = (mt ** 3 * p0[0] + 3 * mt * mt * t * p1[0]
                 + 3 * mt * t * t * p2[0] + t ** 3 * p3[0])
            y = (mt ** 3 * p0[1] + 3 * mt * mt * t * p1[1]
                 + 3 * mt * t * t * p2[1] + t ** 3 * p3[1])
            pts.append((x, y))
        return pts


def downsample(canvas):
    """2x box downsample to SIZE x SIZE, returns raw RGB bytes."""
    w, h, buf = canvas.w, canvas.h, canvas.buf
    out = bytearray(SIZE * SIZE * 3)
    row = w * 3
    for y in range(SIZE):
        src = (2 * y) * row
        dst = y * SIZE * 3
        for x in range(SIZE):
            i = src + x * 6
            j = dst + x * 3
            out[j] = (buf[i] + buf[i + 3] + buf[i + row] + buf[i + row + 3] + 2) >> 2
            out[j + 1] = (buf[i + 1] + buf[i + 4] + buf[i + row + 1] + buf[i + row + 4] + 2) >> 2
            out[j + 2] = (buf[i + 2] + buf[i + 5] + buf[i + row + 2] + buf[i + row + 5] + 2) >> 2
    return bytes(out)


def write_png(path, rgb):
    raw = bytearray()
    stride = SIZE * 3
    for y in range(SIZE):
        raw.append(0)
        raw += rgb[y * stride:(y + 1) * stride]

    def chunk(tag, data):
        c = struct.pack(">I", len(data)) + tag + data
        return c + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    png = (b"\x89PNG\r\n\x1a\n"
           + chunk(b"IHDR", struct.pack(">IIBBBBB", SIZE, SIZE, 8, 2, 0, 0, 0))
           + chunk(b"IDAT", zlib.compress(bytes(raw), 9))
           + chunk(b"IEND", b""))
    with open(path, "wb") as f:
        f.write(png)
    os.chmod(path, 0o644)


# --------------------------------------------------------------------------
# the scene
# --------------------------------------------------------------------------

def draw():
    # dy lifts the whole scene so top/bottom margins balance in frame
    c = Canvas(SIZE * SS, SIZE * SS, SS, dy=-60)
    rng = random.Random(38275)

    # palette -------------------------------------------------------------
    wall_top = hexcol("#f8e9cb")
    wall_bot = hexcol("#eed3a9")
    table_top = hexcol("#bd864e")
    table_bot = hexcol("#8a5a2e")
    table_line = hexcol("#7c4f27")
    teal = hexcol("#2e6f6a")
    teal_dark = hexcol("#1d4a46")
    burrow_in = hexcol("#14312e")
    wood_frame = hexcol("#8a5a33")
    rope_col = hexcol("#b5502f")
    rope_dark = hexcol("#8f3c20")
    fur = hexcol("#e8a558")
    fur_light = hexcol("#f3c078")
    fur_dark = hexcol("#c97e35")
    cream = hexcol("#fdf3dd")
    outline = hexcol("#7a4a26")
    pink = hexcol("#e88ca0")
    sweat = hexcol("#8fc7e8")

    table_y = 824

    # wall + warm light ---------------------------------------------------
    c.fill_rect(-10, -80, 1034, table_y, wall_top, color_bottom=wall_bot)
    # barely-there backsplash lines (plain is safer than a tile grid)
    for ty in (210, 420, 630):
        c.fill_rect(0, ty, 1024, ty + 3, hexcol("#e3c491"), alpha=0.18)
    # soft diagonal window light from upper left
    c.fill_polygon([(0, 0), (560, 0), (240, table_y), (0, table_y)],
                   hexcol("#fff6dc"), alpha=0.28)
    c.fill_polygon([(0, 0), (330, 0), (90, table_y), (0, table_y)],
                   hexcol("#fff6dc"), alpha=0.20)

    # table ---------------------------------------------------------------
    c.fill_rect(-10, table_y, 1034, 1100, table_top, color_bottom=table_bot)
    c.fill_rect(0, table_y, 1024, table_y + 5, hexcol("#d9a869"), alpha=0.8)
    for ly, a in ((902, 0.28), (972, 0.24)):
        c.fill_rect(0, ly, 1024, ly + 4, table_line, alpha=a)
    for sx, sy in ((240, table_y), (680, 902), (380, 972)):
        c.fill_rect(sx, sy, sx + 4, sy + 78, table_line, alpha=0.20)
    # gentle sheen pool on the counter
    c.ellipse(560, 878, 500, 56, hexcol("#e8bc7e"), alpha=0.08)
    # big soft warm glow high on the wall so the upper frame feels cozy
    c.ellipse(300, 190, 480, 300, hexcol("#fff2d4"), alpha=0.12)
    c.ellipse(300, 190, 340, 210, hexcol("#fff6e0"), alpha=0.10)

    # burrow doorway (the impossible destination) -------------------------
    # arch: rectangle + semicircle top; base sits on the counter line
    def arch_pts(cx, half_w, base_y, top_y):
        pts = [(cx - half_w, base_y), (cx - half_w, top_y + half_w)]
        for i in range(1, 25):
            t = math.pi - math.pi * i / 24.0
            pts.append((cx + half_w * math.cos(t),
                        top_y + half_w - half_w * math.sin(t)))
        pts.append((cx + half_w, base_y))
        return pts

    door_cx, door_hw, door_top = 106, 80, 540
    # soft shadow + wooden frame + teal painted surround + dark interior
    c.ellipse(door_cx + 8, table_y + 12, 84, 16, hexcol("#5e3c1c"), alpha=0.35)
    c.fill_polygon(arch_pts(door_cx, door_hw + 13, table_y + 4, door_top - 13),
                   wood_frame, color_bottom=hexcol("#6e4525"))
    c.fill_polygon(arch_pts(door_cx, door_hw + 5, table_y + 2, door_top - 5),
                   teal, color_bottom=teal_dark)
    c.fill_polygon(arch_pts(door_cx, door_hw - 8, table_y, door_top + 8),
                   burrow_in, color_bottom=hexcol("#0d2422"))
    # warm glow deep inside the burrow (wide, diffuse, hugging the floor)
    c.ellipse(door_cx - 8, 806, 56, 20, hexcol("#e8a34c"), alpha=0.10)
    # threshold step
    c.ellipse(door_cx, table_y + 8, 76, 13, hexcol("#9c6a3a"))
    c.ellipse(door_cx, table_y + 5, 76, 11, hexcol("#b57f47"))
    # tiny crumbs already stashed by the door
    for (x, y, r) in ((196, 832, 6), (212, 840, 4), (182, 842, 4)):
        c.circle(x, y, r, hexcol("#d99a44"))

    # contact shadows -----------------------------------------------------
    c.ellipse(785, 850, 270, 28, hexcol("#54351a"), alpha=0.24)   # croissant
    c.ellipse(785, 838, 235, 18, hexcol("#54351a"), alpha=0.20)
    c.ellipse(330, 846, 128, 19, hexcol("#54351a"), alpha=0.22)   # hamster
    c.ellipse(330, 838, 100, 13, hexcol("#54351a"), alpha=0.18)

    # drag streaks + crumb trail behind the croissant ---------------------
    for (x0, y0, x1, y1, w, a) in (
            (720, 866, 1010, 882, 7, 0.18),
            (660, 884, 990, 906, 6, 0.14),
            (780, 852, 1015, 860, 5, 0.20)):
        c.capsule((x0, y0), (x1, y1), w, hexcol("#6e4525"), alpha=a)

    # =====================================================================
    # CROISSANT — overlapping lobes along a crescent, tips to centre
    # (cx, cy, rx, ry, rot)
    # =====================================================================
    # One smooth crescent silhouette, filled band by band between curved
    # segment grooves.  (A union of upright lobe ellipses reads as a
    # caterpillar/shell; a single silhouette with wrapped bands reads as
    # rolled pastry.)  Built in local coordinates (u along the pastry,
    # v across it), then rotated: left tip hauled up by the rope, right
    # tip dragging low — the tilt keeps a wide crescent tall in frame.
    crust_line = hexcol("#8a4d16")
    crust_dark = hexcol("#9c5a1a")

    # Thickness profile is the tell: fat middle, tapering to curled tips.
    top_curve = (c.bezier((-288, 88), (-232, -96), (-70, -172), (35, -176), 48)
                 + c.bezier((35, -176), (172, -168), (256, -72),
                            (282, 92), 48)[1:])
    bot_curve = (c.bezier((282, 92), (240, 168), (125, 150), (0, 122), 48)
                 + c.bezier((0, 122), (-145, 138), (-255, 140),
                            (-288, 88), 48)[1:])
    bot_rev = list(reversed(bot_curve))

    _ca = math.cos(math.radians(15))
    _sa = math.sin(math.radians(15))

    def T(pts):
        return [(758 + u * _ca - v * _sa, 642 + u * _sa + v * _ca)
                for (u, v) in pts]

    def y_at(curve, x):
        if x <= curve[0][0]:
            return curve[0][1]
        for i in range(len(curve) - 1):
            x1, y1 = curve[i]
            x2, y2 = curve[i + 1]
            if x1 <= x <= x2:
                t = 0.0 if x2 == x1 else (x - x1) / (x2 - x1)
                return y1 + (y2 - y1) * t
        return curve[-1][1]

    def groove_pts(xg, bow, slant, inset=0.0):
        # Endpoints sit ON the silhouette: y is sampled at the shifted x,
        # otherwise slanted grooves poke out through the crust.
        x_top = xg - slant / 2.0
        x_bot = xg + slant / 2.0
        y_top = y_at(top_curve, x_top)
        y_bot = y_at(bot_rev, x_bot)
        pts = []
        for i in range(21):
            t = inset + (1.0 - 2.0 * inset) * i / 20.0
            y = y_top + (y_bot - y_top) * t
            x = xg + bow * math.sin(math.pi * t) + slant * (t - 0.5)
            pts.append((x, y))
        return pts

    # segment boundaries: (u, bow, slant) — grooves bow strongly toward
    # the tips and slant like the wraps of rolled dough
    bounds = [(-288, 0, 0), (-226, -30, 52), (-152, -27, 42),
              (-72, -20, 30), (14, -8, 12), (100, 16, -26),
              (180, 26, -42), (240, 30, -54), (282, 0, 0)]
    band_shades = ["#bd7529", "#d89438", "#edae4c", "#f6c978",
                   "#f4c168", "#edae4c", "#d89438", "#bd7529"]
    for i in range(len(bounds) - 1):
        (x0, bow0, sl0), (x1, bow1, sl1) = bounds[i], bounds[i + 1]
        shade = hexcol(band_shades[i])
        poly = [(x, y_at(top_curve, x)) for x in range(x0, x1 + 1, 8)]
        poly += groove_pts(x1, bow1, sl1)
        poly += [(x, y_at(bot_rev, x)) for x in range(x1, x0 - 1, -8)]
        poly += groove_pts(x0, bow0, sl0)[::-1]
        c.fill_polygon(T(poly), shade,
                       color_bottom=mix(shade, crust_dark, 0.62))

    # buttery sheen following the top arc, kept soft and inside the crust
    sheen = [(x, y_at(top_curve, x) + 34) for x in range(-175, 196, 10)]
    c.polyline(T(sheen), 22, hexcol("#fbe3ae"), alpha=0.22)
    sheen2 = [(x, y_at(top_curve, x) + 25) for x in range(-135, 161, 10)]
    c.polyline(T(sheen2), 9, hexcol("#fff3d2"), alpha=0.28)

    # segment grooves: soft shadow, dark line, pale flake edge beside it
    for (xg, bow, slant) in bounds[1:-1]:
        pts = groove_pts(xg, bow, slant, inset=0.03)
        shadow = groove_pts(xg, bow, slant, inset=0.09)
        c.polyline(T([(x - 13, y) for (x, y) in shadow]), 20,
                   crust_dark, alpha=0.16)
        c.polyline(T(pts), 8, crust_dark, alpha=0.65)
        c.polyline(T([(x + 9, y) for (x, y) in pts]), 4,
                   hexcol("#f6cd82"), alpha=0.55)

    # short flaky strokes inside the fat middle bands
    for (xg, bow, slant) in bounds[2:-2]:
        pts = [(x - 36, y + 6)
               for (x, y) in groove_pts(xg, bow, slant, inset=0.2)[3:12]]
        c.polyline(T(pts), 4, hexcol("#b06a1e"), alpha=0.32)

    # silhouette outline
    c.polyline(T(top_curve + bot_curve), 6, hexcol("#96601f"), closed=True)

    # sparse baked speckle (kept subtle so it never reads as sesame)
    for _ in range(130):
        x = rng.uniform(-262, 262)
        y = rng.uniform(y_at(top_curve, x) + 16, y_at(bot_rev, x) - 14)
        col = rng.choice([hexcol("#c47c26"), hexcol("#f2c476")])
        (px, py) = T([(x, y)])[0]
        c.circle(px, py, rng.uniform(1.4, 2.8), col, alpha=0.38)

    # crumbs shed where the pastry meets the counter
    for _ in range(36):
        x = rng.uniform(540, 1010)
        y = rng.uniform(828, 880) + (x - 540) * 0.02
        c.circle(x, y, rng.uniform(2, 5.5),
                 rng.choice([hexcol("#d99a44"), hexcol("#b06a1e"),
                             hexcol("#f0c476")]), alpha=0.9)
    for (x, y, r) in ((990, 838, 9), (960, 852, 7), (1004, 862, 6),
                      (630, 844, 7), (720, 854, 6)):
        c.circle(x, y, r, hexcol("#d99a44"))
        c.circle(x - r * 0.3, y - r * 0.3, r * 0.45, hexcol("#f0c476"))

    # =====================================================================
    # ROPE — dead straight (taut), looped around the croissant's left tip
    # =====================================================================
    paw = (432, 682)
    tip = (490, 640)
    # rope wrapped twice around the croissant's left tip, following the
    # pastry's own segment curve so it hugs instead of floating as a ring
    for (xg, w) in ((-252, 15), (-230, 12)):
        pts = T(groove_pts(xg, -30, 50, inset=0.04))
        c.polyline(pts, w, rope_dark)
        c.polyline(pts, w - 4, rope_col)
    c.circle(490, 640, 12, rope_col)
    c.circle(490, 640, 12, rope_dark, alpha=0.3)
    # the taut span
    c.capsule(paw, tip, 15, rope_dark)
    c.capsule(paw, tip, 11, rope_col)
    # twist marks along the rope
    for i in range(1, 9):
        t = i / 9.0
        x = paw[0] + (tip[0] - paw[0]) * t
        y = paw[1] + (tip[1] - paw[1]) * t
        c.capsule((x - 4, y - 6), (x + 4, y + 6), 4, rope_dark, alpha=0.8)

    # =====================================================================
    # HAMSTER — leaning away at ~45 degrees, hauling toward the door
    # =====================================================================
    # tail (small, half-tucked behind the rump)
    c.circle(446, 634, 20, outline)
    c.circle(446, 634, 16, cream)
    # far hind leg slipping back, bent at the knee, toes scrabbling
    c.capsule((394, 718), (448, 776), 44, fur_dark)
    c.capsule((448, 776), (478, 818), 36, fur_dark)
    c.ellipse(486, 826, 34, 15, fur_dark, rot=8)
    for tx in (508, 518):
        c.circle(tx, 820, 7, fur_dark)
    # skid marks + dust puff at the slipping heel
    c.capsule((462, 840), (524, 846), 6, hexcol("#6e4525"), alpha=0.32)
    c.capsule((456, 852), (508, 858), 5, hexcol("#6e4525"), alpha=0.22)
    for (x, y, r, a) in ((514, 798, 14, 0.32), (532, 812, 11, 0.28),
                         (502, 782, 10, 0.28)):
        c.circle(x, y, r, hexcol("#e8d3ac"), alpha=a)

    # far round ear (drawn before the head so it peeks from behind it)
    c.circle(352, 648, 24, outline)
    c.circle(352, 648, 20, fur_dark)
    # body: diagonal mass, rump high-right, shoulders low-left
    c.ellipse(352, 676, 106, 76, outline, rot=-38)
    c.ellipse(352, 676, 101, 71, fur_light, rot=-38, color_bottom=fur)
    # soft saddle shading along the back (no hard stripe)
    c.ellipse(384, 636, 66, 36, fur_dark, alpha=0.45, rot=-38)
    # cream belly
    c.ellipse(322, 716, 72, 44, cream, rot=-38)
    # near hind leg, planted wide and bent, toes gripping the counter
    c.capsule((334, 734), (302, 788), 48, fur)
    c.capsule((302, 788), (292, 820), 40, fur)
    c.ellipse(284, 828, 38, 16, fur)
    for tx in (252, 266, 280):
        c.circle(tx, 822, 8, fur)
        c.capsule((tx - 3, 828), (tx - 7, 837), 3, outline, alpha=0.6)

    # head, low and stretched toward the door
    c.ellipse(262, 718, 70, 61, outline, rot=-12)
    c.ellipse(262, 718, 65, 56, fur_light, rot=-12, color_bottom=fur)
    # stuffed cheek pouch, big and round
    c.ellipse(244, 750, 48, 36, cream, rot=-10)
    c.arc(244, 750, 48, 36, 40, 150, 4, hexcol("#e0b98a"), alpha=0.8, rot=-10)
    # near ear: round, tipped back by the effort
    c.circle(314, 662, 26, outline)
    c.circle(314, 662, 22, fur)
    c.circle(313, 664, 10, pink, alpha=0.85)
    # squeezed-shut eye + straining brow
    c.arc(248, 710, 16, 12, 15, 165, 7, hexcol("#4a2c14"))
    c.capsule((224, 686), (264, 700), 9, hexcol("#8a5a26"))
    # nose + grimacing mouth + whiskers
    c.ellipse(198, 726, 11, 9, pink, rot=-15)
    c.circle(195, 722, 4, hexcol("#f6b8c6"))
    grimace = [(204, 750), (215, 743), (226, 750), (237, 743), (248, 750)]
    c.polyline(grimace, 5, hexcol("#8a4a3a"))
    for (y0, y1) in ((718, 708), (728, 728), (738, 748)):
        c.capsule((208, y0), (158, y1), 3, hexcol("#a97c50"), alpha=0.75)

    # front arms reaching back along the rope's line, paws gripping it
    c.capsule((368, 716), (418, 698), 28, fur_dark)
    c.circle(362, 682, 24, fur)
    c.capsule((362, 682), (428, 672), 30, fur)
    # paws wrapped over the rope
    c.circle(432, 682, 18, outline)
    c.circle(432, 682, 14, cream)
    c.circle(416, 696, 13, outline)
    c.circle(416, 696, 10, cream)
    for (x, y) in ((426, 670), (438, 674), (444, 684)):
        c.capsule((x, y), (x + 3, y + 11), 4, hexcol("#d8a878"))

    # fur speckle
    for _ in range(110):
        t = rng.uniform(0, 2 * math.pi)
        d = math.sqrt(rng.uniform(0, 0.95))
        x = 352 + 96 * d * math.cos(t)
        y = 676 + 64 * d * math.sin(t)
        c.circle(x, y, rng.uniform(1.4, 3.0),
                 rng.choice([fur_dark, hexcol("#f7d29a")]), alpha=0.30)

    # tremor arcs around the straining back (solid, faint)
    for (cx, cy, r, a0, a1) in ((360, 666, 122, 202, 248),
                                (360, 666, 142, 210, 244)):
        c.arc(cx, cy, r, r * 0.82, a0, a1, 6, hexcol("#c49a68"), alpha=0.55)

    # sweat drops flying off the head
    def sweat_drop(x, y, size, lean):
        pts = []
        for i in range(25):
            t = 2 * math.pi * i / 24.0
            px = math.sin(t) * size * (0.72 + 0.28 * math.cos(t))
            py = -math.cos(t) * size
            pts.append((x + px + lean * (size - py) / (2 * size), y + py))
        c.fill_polygon(pts, sweat, alpha=0.92)
        c.circle(x - size * 0.25, y + size * 0.25, size * 0.22,
                 hexcol("#e6f4fd"), alpha=0.9)

    sweat_drop(318, 602, 18, 12)
    sweat_drop(372, 566, 15, 14)
    sweat_drop(272, 576, 13, 8)
    sweat_drop(420, 604, 12, 16)

    # soft vignette (+60 compensates the scene's dy shift)
    for i in range(26):
        a = 0.006 * (26 - i)
        c.fill_rect(0, 60 + i * 2, 1024, 62 + i * 2,
                    hexcol("#7a4a26"), alpha=a)
        c.fill_rect(0, 1082 - i * 2, 1024, 1084 - i * 2,
                    hexcol("#7a4a26"), alpha=a)
        c.fill_rect(i * 2, 60, i * 2 + 2, 1084, hexcol("#7a4a26"), alpha=a)
        c.fill_rect(1022 - i * 2, 60, 1024 - i * 2, 1084,
                    hexcol("#7a4a26"), alpha=a)

    return c


def main():
    out = sys.argv[1] if len(sys.argv) > 1 else "/output/entry.png"
    canvas = draw()
    rgb = downsample(canvas)
    parent = os.path.dirname(os.path.abspath(out))
    os.makedirs(parent, exist_ok=True)
    write_png(out, rgb)


if __name__ == "__main__":
    main()
