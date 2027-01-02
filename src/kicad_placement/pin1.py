"""F106: the parts with nothing printed on the silkscreen that tells which way round they go.

It is easy to miss on the screen, where KiCad shows the numbers of the pads: a footprint may have its pin 1 mark on a layer
that is not printed (User.3), or a dot too small to come out. `unmarked` looks for what tells one way round from another:

- Only in a part that also fits on its pads turned 90, 180 or 270° (`_turns`). One with three pins on one side and two on the
  other goes in one way only, and needs no mark.
- The mark is what of the drawing is no longer there when it is turned with the part. Any shape does: a dot, a triangle, a
  corner left open, a line that goes on along pin 1. So do the number or the name of a pad written next to it, and a first pad
  with another shape in a through-hole part.
- It counts if it measures MARK or more, its longest side. A line thinner than LINE does not come out, and the solder mask
  leaves no silkscreen over a pad.
- What is drawn on the board itself counts too, if the whole of it is next to the part (NEAR).
- Connectors, switches, jumpers and passives are left out: they go in one way, or either will do (`_needs_none`).

It does not see whether the mark ends up under the body of the part, nor whether it is next to the right pad.
"""
from __future__ import annotations

import math
import re

import numpy as np
import shapely
from shapely import affinity
from shapely.geometry import box
from shapely.geometry.base import BaseGeometry

from .model import Board, Footprint, _cos_sin

MARK = 0.23         # mm: a dot of 0.25 can be told apart, one of 0.2 cannot (and a circle made of straight pieces measures less)
LINE = 0.1          # mm: a thinner line is not printed
SAME = 0.9          # of the pads, on top of another one when the part is turned
OFF = 0.1           # mm from a pad to where another was, or a quarter of its narrower side: the part still fits
SHIFT = 0.1         # mm between two drawings that are the same one, not quite centred
GAP = 0.02          # mm around the turned drawing, to measure what is not there
NEAR = 1.0          # mm around the pads: what is drawn there on the board is the part's
FINE = 0.005        # mm: detail of the drawings that is left out, which saves seconds in those that come from a picture

_NO_MARK = re.compile(r"(R|C|L|F|FB|FL|SW|S|KEY|BTN|JP|SJ|SB|H|MH|FID)\d")


def unmarked(board: Board) -> list[dict]:
    """The parts that fit on their pads another way round, with nothing on the silkscreen to tell which is right. `mm`: what
    their mark measures, if they have one, too small to be seen."""
    drawn = {side: shapely.get_parts(g) for side, g in board.silk.graphics.items()} if board.silk else {}
    trees = {side: shapely.STRtree(gs) for side, gs in drawn.items()}
    out = []
    for h in board.footprints:
        if _needs_none(h):
            continue
        xy = _to_part(np.array([(p.x, p.y) for p in h.pads]), h)
        middle = (xy.min(axis=0) + xy.max(axis=0)) / 2
        xy -= middle
        if not (turns := _turns(xy, np.array([min(p.width, p.height) for p in h.pads]))):
            continue
        around = box(*(xy.min(axis=0) - NEAR), *(xy.max(axis=0) + NEAR))
        here = lambda g: shapely.transform(g, lambda p: _to_part(p, h) - middle)
        there = shapely.transform(around, lambda p: _to_board(p + middle, h))
        near = [here(drawn[h.side][k]) for k in trees[h.side].query(there, predicate="contains")] if h.side in trees else []
        names = {t.value.strip() for t in h.silk.texts if t.side == h.side}
        names |= {t.value.strip() for t in (board.silk.texts if board.silk else ())
                  if t.side == h.side and there.contains(shapely.Point(t.x, t.y))}
        if names & {n for p in h.pads for n in (p.number, p.function) if n} or _first_pad_shows(h):
            continue
        own = [affinity.translate(g, *-middle) for side, g in h.silk.graphics.items() if side == h.side]
        mask = [affinity.translate(g, *-middle) for side, g in h.silk.openings.items() if side == h.side]
        mm = _mark(shapely.union_all([*own, *near]), shapely.union_all(mask), turns)
        if mm < MARK:
            out.append({"ref": h.ref, "mm": round(mm, 2) or None})
    return out


def _needs_none(h: Footprint) -> bool:
    from .verify import is_connector, is_resistor_array
    return (h.silk is None or h.net_tie or len({p.number for p in h.pads if p.number}) < 3 or is_connector(h)
            or is_resistor_array(h) or _NO_MARK.match(h.ref) is not None or "jumper" in h.library.lower())


def _to_part(p: np.ndarray, h: Footprint) -> np.ndarray:
    c, s = _cos_sin(h.angle)
    dx, dy = p[:, 0] - h.x, p[:, 1] - h.y
    return np.stack([dx * c - dy * s, dx * s + dy * c], axis=1)


def _to_board(p: np.ndarray, h: Footprint) -> np.ndarray:
    c, s = _cos_sin(h.angle)
    return np.stack([h.x + p[:, 0] * c + p[:, 1] * s, h.y - p[:, 0] * s + p[:, 1] * c], axis=1)


def _turns(xy: np.ndarray, size: np.ndarray) -> list[int]:
    """The angles at which a part also fits on its pads: those at `xy` from its middle, with narrower side `size`."""
    out = []
    for a in (90, 180, 270):
        c, s = _cos_sin(a)
        turned = np.stack([xy[:, 0] * c + xy[:, 1] * s, xy[:, 1] * c - xy[:, 0] * s], axis=1)
        far = np.hypot(*(xy[:, None, :] - turned[None, :, :]).transpose(2, 0, 1)).min(axis=1)
        if (far <= np.maximum(OFF, size / 4)).mean() >= SAME:
            out.append(a)
    return out


def _first_pad_shows(h: Footprint) -> bool:
    """The square pad 1 of a through-hole part, among round ones."""
    first = next((p for p in h.pads if p.number in ("1", "A1")), None)
    return first is not None and first.kind == "thru_hole" and 2 * sum(p.shape != first.shape for p in h.pads) >= len(h.pads)


def _mark(drawn: BaseGeometry, mask: BaseGeometry, turns: list[int]) -> float:
    """What the clearest mark of a part measures, in the way round where it shows the least. `drawn` and `mask` (its
    openings), from the middle of its pads."""
    thin = LINE / 2 - GAP / 10                     # a line of just LINE does come out
    ink = drawn.simplify(FINE).difference(mask).buffer(-thin).buffer(thin)
    if ink.is_empty:
        return 0.0
    least = math.inf
    for a in turns:
        turned = affinity.rotate(ink, a, origin=(0, 0))
        sure = ink.difference(turned.buffer(SHIFT))
        pieces = [] if sure.is_empty else \
            [p for p in shapely.get_parts(ink.difference(turned.buffer(GAP))) if p.area > 0 and p.intersects(sure)]
        seen = shapely.get_parts(shapely.union_all([p.buffer(MARK / 2) for p in pieces]))      # as one, if so close
        least = min(least, max((_length(p) - MARK for p in seen), default=0.0))
    return least


def _length(g: BaseGeometry) -> float:
    """The longest side of its box, turned to fit."""
    r = g.minimum_rotated_rectangle
    if r.geom_type != "Polygon":
        return r.length
    (ax, ay), (bx, by), (cx, cy) = r.exterior.coords[:3]
    return max(math.hypot(bx - ax, by - ay), math.hypot(cx - bx, cy - by))
