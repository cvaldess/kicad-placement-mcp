"""PNG preview from the model: outline, courtyards, pads by net type, signal ratsnest and warnings."""
from __future__ import annotations

import functools
import logging
import math
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont
from shapely.geometry import Point

from .model import Board, is_ground
from .verify import Report, _is_power_net

log = logging.getLogger(__name__)

BACKGROUND, BOARD_COLOR, CRT_F, CRT_B = (18, 18, 22), (28, 58, 40), (200, 200, 200), (110, 160, 230)
COL = {"ground": (120, 120, 120), "power": (215, 70, 60), "signal": (225, 185, 60), "none": (80, 80, 80)}
RATSNEST, OVERLAP, BLOCKED, EDGE = (70, 200, 230), (255, 40, 40, 140), (230, 60, 230), (255, 150, 0)
HIGHLIGHT = (60, 255, 120)     # parts the tool proposes to rotate or move


def draw(board: Board, out: str | Path, report: Report | None = None, width: int = 1800,
         highlight: set[str] | None = None) -> Path:
    geoms = [board.outline] if board.outline is not None else [h.body() for h in board.footprints] or [Point(0, 0)]   # F73
    x0 = min(g.bounds[0] for g in geoms) - 3
    y0 = min(g.bounds[1] for g in geoms) - 3
    x1 = max(g.bounds[2] for g in geoms) + 3
    y1 = max(g.bounds[3] for g in geoms) + 3
    s = width / (x1 - x0)
    text_h = 70
    img = Image.new("RGB", (width, int((y1 - y0) * s) + text_h), BACKGROUND)
    d = ImageDraw.Draw(img, "RGBA")

    def t(x, y):
        return (x - x0) * s, (y - y0) * s + text_h

    def poly(g, holes=False, **kw):
        for p in _polygons(g):
            d.polygon([t(*c) for c in p.exterior.coords], **kw)
            for h in (p.interiors if holes else []):        # only the board cut-outs are painted as background
                d.polygon([t(*c) for c in h.coords], fill=BACKGROUND)

    if board.outline is not None:
        poly(board.outline, holes=True, fill=BOARD_COLOR, outline=(90, 140, 100))
    nets = board.nets()
    # signal ratsnest (minimum tree per net)
    for net, pads in nets.items():
        if is_ground(net) or _is_power_net(net, nets) or len(pads) < 2 or len(pads) > 60:
            continue
        for a, b in _tree([(p.x, p.y) for _, p in pads]):
            d.line([t(*a), t(*b)], fill=RATSNEST + (150,), width=1)
    font = _font(max(9, int(s * 0.9)))
    for h in sorted(board.footprints, key=lambda h: h.side != "B"):
        if h.courtyard is not None:
            poly(h.courtyard, outline=CRT_B if h.side == "B" else CRT_F)
        for p in h.pads:
            cat = "none" if not p.net else "ground" if is_ground(p.net) else "power" if _is_power_net(p.net, nets) else "signal"
            poly(p.polygon(), fill=COL[cat])
        if h.pads and not h.ref.startswith("G*"):
            cx, cy = t(h.x, h.y)
            d.text((cx, cy), h.ref, fill=(255, 255, 255), font=font, anchor="mm", stroke_width=2, stroke_fill=(0, 0, 0))
    hs = board.by_ref()
    for r in highlight or ():
        _ring(d, t(hs[r].x, hs[r].y), 2.2 * s, HIGHLIGHT)
    if report is not None:
        for ov in report.overlaps:
            poly(hs[ov["a"]].body().intersection(hs[ov["b"]].body()).buffer(0.3), fill=OVERLAP)
        for c in report.edge:
            _ring(d, t(hs[c["ref"]].x, hs[c["ref"]].y), 2.5 * s, EDGE)
        for dc in report.decoupling:
            if dc["blocked"]:
                h = hs[dc["ref"]]
                pin = next(p for p in hs[dc["ic"]].pads if p.number == dc["pin"])
                _ring(d, t(h.x, h.y), 1.8 * s, BLOCKED)
                d.line([t(h.x, h.y), t(pin.x, pin.y)], fill=BLOCKED, width=2)
        r = report.summary()
        txt = (f"overlaps {r['overlaps']} ({r['overlap_mm2']} mm²) · edge {r['edge']} · decoupling blocked "
               f"{r['decoupling_blocked']} (ambiguous {r['decoupling_ambiguous']}) · signal tree {r['mst_signal']} · "
               f"score {r['score']}")
        d.text((10, 10), Path(board.path).name, fill=(255, 255, 255), font=_font(20))
        d.text((10, 38), txt, fill=(230, 230, 230), font=_font(18))
    out = Path(out)
    img.save(out)
    return out


def _polygons(g):
    if g is None or g.is_empty:
        return []
    if g.geom_type == "Polygon":
        return [g]
    return [p for q in getattr(g, "geoms", []) for p in _polygons(q)]


def _ring(d, c, r, color):
    d.ellipse([c[0] - r, c[1] - r, c[0] + r, c[1] + r], outline=color, width=3)


def _tree(pts):
    inside, edges = [0], []
    best = {i: (math.dist(pts[0], pts[i]), 0) for i in range(1, len(pts))}
    while best:
        i = min(best, key=lambda k: best[k][0])
        edges.append((pts[best.pop(i)[1]], pts[i]))
        for j in best:
            dj = math.dist(pts[i], pts[j])
            if dj < best[j][0]:
                best[j] = (dj, i)
    return edges


def _font(size: int):
    """The first font this machine has: the labels in the PNG look different with each one."""
    for name in ("arial.ttf", "DejaVuSans.ttf"):
        try:
            font = ImageFont.truetype(name, size)
        except OSError:
            continue                                         # not installed: try the next one
        _font_used(name)
        return font
    _font_used("Pillow's default (neither arial.ttf nor DejaVuSans.ttf found)")
    return ImageFont.load_default(size=size)


@functools.cache
def _font_used(name: str) -> None:
    """Says once per process which font the labels use (the MCP server sends it to its log)."""
    log.info("PNG labels: %s", name)
