"""The "barrier" constraint: a domain of nets isolated from the rest by `min` mm (what in KiCad is a clearance rule).

In the rules: {"type": "barrier", "dru": "barrier_tc", "min": 3.6, "nets": [...], "footprints": [...], "classes": [...],
"margin": 1.0} (`nets` accepts wildcards; `footprints`: all their pads belong to the domain; `classes`: net classes;
`margin`, optional, see below). `dru` says which rule of the .kicad_dru it covers. If one is missing, `measure` asks for it
with the barrier written from the condition (F94, dru.py).

For placing, what the designer would see in KiCad (BY1515: the placer put R14, C4, C3 and R13 inside the strip):
- Domain region = outline of its copper zones on the part's side (on BY1515, the GND_TC zone). The pads of a foreign
  part stay ≥ `min` from the region: no one's fill reaches that strip, it is the barrier.
- The pads of a part of the domain go inside: outside, its fill does not reach its ground pad. If the other side also
  has a plane (zones of foreign nets on that side: the moat is drawn between both outlines), it is enough for the
  centre to be inside and the pad ≥ `min` from the foreign plane, as the designer checks when drawing the zones (a pad
  sticking 0.1 mm out of the isolated outline and 3.7 mm from the other ground is fine). Without a plane on the other
  side, entirely inside.
- The moat (F23: two resistors 3.60 mm from the isolated copper, 91 % of their pads between both planes): with both
  planes drawn, the pads of a foreign part next to the barrier (closer than `min + margin` to the region) have their
  centre inside their own plane. Otherwise the plane on their side does not reach them and they sit in the moat.
- Copper against copper, like the DRC: pads ≥ `min` from the pads of the other domain. That is how C20 next to pin 3
  of U1 (GND_TC), which does not touch the region, comes out.
- Reserve (`reserve=True`, only for the placer's new sites): if there is no zone on that side yet (board from scratch:
  the planes are drawn later), movable parts go ≥ `min + margin` from the copper of the other side: each side's plane
  will be wider than its pads (orthogonal outlines, tracks, the isolated side of the bridges) and the moat has to fit
  between both. `measure` and whatever stays in `conservative` mode measure with `min`, like the DRC: otherwise an
  anchor 4.42 mm from the other domain's pad would come out as a failure.
It is measured with the pads, not the courtyard: that of J1 (THT connector on the back) steps on the isolated region and
is fine, because the fill goes around its pads. The placer's quick filter uses the whole body (stricter) and the final
check, the pads. Parts with pads in both domains (isolators, converters) are bridges: it does not apply to them.
If the outlines of both sides overlap (planes by priority), the fill makes the moat with the .kicad_dru clearance: the
foreign plane is not taken as the border.
"""
from __future__ import annotations

import fnmatch

import numpy as np
import shapely
from shapely.geometry import Point, box
from shapely.geometry.base import BaseGeometry
from shapely.ops import unary_union

from .model import Footprint, Pad, Board

MARGIN = 1.0              # mm: reserve for outlines and moat without planes; with planes, how far the moat reaches


def _on_layer(p: Pad, layer: str) -> bool:
    return layer in p.layers or "*.Cu" in p.layers or (layer in ("F.Cu", "B.Cu") and "F&B.Cu" in p.layers)


class Barrier:
    def __init__(self, board: Board, r: dict, reserve: bool = False):
        self.r = r
        self.reserve = reserve
        self.min = float(r["min"])
        self.margin = float(r.get("margin", MARGIN))
        self.nets = list(r.get("nets", []))
        self.footprints = set(r.get("footprints", []))
        self.classes = set(r.get("classes", []))
        self.net_class = board.net_class
        self.zones = board.zones
        b = board.outline.bounds if board.outline is not None else unary_union(
            [h.body(0) for h in board.footprints] or [Point(0, 0)]).bounds         # F73: nothing on the board
        self.frame = box(*b).buffer(self.min + 1.0, join_style="mitre")
        self._inside: dict[str, bool] = {}
        self._region: dict[str, BaseGeometry | None] = {}
        self._foreign: dict[str, BaseGeometry | None] = {}
        self._centers: dict[tuple[bool, str], BaseGeometry | None] = {}
        self._pads: dict[tuple[bool, str], dict[tuple, BaseGeometry | None]] = {}
        self._name = object()                          # its own, in what the parts keep (`_pads_of`)

    # -- which side each thing is on
    def net_inside(self, net: str) -> bool:
        if net not in self._inside:                    # (asked for every pad of the board at every site)
            self._inside[net] = bool(net) and (any(fnmatch.fnmatchcase(net, p) for p in self.nets)
                                               or self.net_class.get(net) in self.classes)
        return self._inside[net]

    def pad_inside(self, h: Footprint, p: Pad) -> bool:
        return h.ref in self.footprints or self.net_inside(p.net)

    def belongs(self, h: Footprint) -> bool | None:
        """True: part of the domain; False: foreign; None: bridge (pads on both sides) or no pads with a net."""
        sides = {self.pad_inside(h, p) for p in h.pads if p.net or h.ref in self.footprints}
        return sides.pop() if len(sides) == 1 else None

    # -- geometry
    def region(self, side: str) -> BaseGeometry | None:
        if side not in self._region:
            zs = [z.polygon for z in self.zones if z.on_layer(f"{side}.Cu") and self.net_inside(z.net)]
            self._region[side] = unary_union(zs) if zs else None
        return self._region[side]

    def foreign(self, side: str) -> BaseGeometry | None:
        """Plane of the other side (zones of foreign nets on that side), if the domain has its own too and they do not
        overlap."""
        if side not in self._foreign:
            reg = self.region(side)
            zs = [z.polygon for z in self.zones if z.on_layer(f"{side}.Cu") and z.net and not self.net_inside(z.net)]
            g = unary_union(zs) if zs and reg is not None else None
            self._foreign[side] = None if g is None or g.intersection(reg).area > 1.0 else g
        return self._foreign[side]

    def no_planes(self, side: str) -> bool:
        return not any(z.on_layer(f"{side}.Cu") for z in self.zones)

    def pads(self, footprints: list[Footprint], inside: bool, side: str) -> BaseGeometry | None:
        """Copper pads of the `inside` side on that board side, grown by `min` (+ `margin` with reserve and no planes;
        recomputed only when they change)."""
        sel = [s for h in footprints for s in self._pads_of(h, inside, side)]
        key = tuple(sorted(k for k, _ in sel))
        kept = self._pads.setdefault((inside, side), {})
        if key not in kept:
            d = self.min + (self.margin if self.reserve and self.no_planes(side) else 0.0)
            if len(kept) >= 64:                        # (the last ones: a search goes back and forth between them)
                del kept[next(iter(kept))]
            kept[key] = unary_union([p.polygon() for _, p in sel]).buffer(d) if sel else None
        return kept[key]

    def _pads_of(self, h: Footprint, inside: bool, side: str) -> list[tuple[tuple, Pad]]:
        """Those of `h`, each with a name for what it is and where. Kept in the part, like its shapes (F81)."""
        key = self._name, inside, side
        if key not in h._boxes:
            h._boxes[key] = [((h.ref, p.number, round(p.x, 4), round(p.y, 4)), p) for p in h.pads
                             if p.copper and _on_layer(p, f"{side}.Cu") and self.pad_inside(h, p) == inside]
        return h._boxes[key]

    def forbidden(self, h: Footprint, others: list[Footprint]) -> BaseGeometry | None:
        """Where the pads of `h` may not fall, with `others` in place."""
        own = self.belongs(h)
        if own is None:
            return None
        parts = []
        reg, fo = self.region(h.side), self.foreign(h.side)
        if reg is not None:
            if not own:
                parts.append(reg.buffer(self.min))
            elif fo is not None:
                parts.append(fo.buffer(self.min))
            else:
                parts.append(self.frame.difference(reg))
        pp = self.pads([o for o in others if o.ref != h.ref], not own, h.side)
        if pp is not None:
            parts.append(pp)
        if not parts:
            return None
        g = unary_union(parts)
        shapely.prepare(g)
        return g

    def centers(self, h: Footprint) -> BaseGeometry | None:
        """Where the centre of no pad of `h` may fall: outside its plane (domain parts) or in the moat (foreign parts,
        next to the barrier and outside their own plane). None if there are no planes to tell."""
        own = self.belongs(h)
        if own is None:
            return None
        key = (own, h.side)
        if key not in self._centers:
            reg, fo = self.region(h.side), self.foreign(h.side)
            g = None
            if reg is not None and own:
                g = self.frame.difference(reg)
            elif reg is not None and fo is not None:
                g = reg.buffer(self.min + self.margin).difference(fo)
            if g is not None:
                shapely.prepare(g)
            self._centers[key] = g
        return self._centers[key]

    def intrusion(self, h: Footprint, others: list[Footprint]) -> float:
        """mm² of pads of `h` that break it: what falls in the forbidden area, or the whole pad if its centre is not
        allowed."""
        g, c = self.forbidden(h, others), self.centers(h)
        total = 0.0
        for p in h.pads:
            if not p.copper:
                continue
            if c is not None and c.contains(shapely.Point(p.x, p.y)):
                total += p.polygon().area
            elif g is not None and p.polygon().intersects(g):
                total += p.polygon().intersection(g).area
        return total

    def reason(self, h: Footprint, others: list[Footprint]) -> str | None:
        """Why `h` breaks it (None if it complies), in a few words, for `problems`."""
        c = self.centers(h)
        bad = [p for p in h.pads if p.copper and c is not None and c.contains(shapely.Point(p.x, p.y))]
        if bad:
            ps = ",".join(p.number for p in bad)
            return f"pad {ps} outside its plane" if self.belongs(h) else f"pad {ps} in the moat"
        g = self.forbidden(h, others)
        if g is None or intrusion(h, g) <= 1e-4:
            return None
        reg = self.region(h.side)
        d = min(p.polygon().distance(reg) for p in h.pads if p.copper) if reg is not None and not self.belongs(h) else None
        return f"{d:.2f} mm from the isolated plane" if d is not None and d < self.min else "inside the strip"


def barriers_of(board: Board, rules: dict | None, reserve: bool = False) -> list[Barrier]:
    return [Barrier(board, r, reserve) for r in (rules or {}).get("constraints", []) if r["type"] == "barrier"]


def intrusion(h: Footprint, forbidden: BaseGeometry) -> float:
    """mm² of pads of `h` inside the forbidden area (0 if they only touch it)."""
    return sum(p.polygon().intersection(forbidden).area for p in h.pads
               if p.copper and p.polygon().intersects(forbidden))


def free_centers(forbidden: BaseGeometry, hr: Footprint, X: np.ndarray, Y: np.ndarray) -> np.ndarray:
    """For the placer: which candidates (`hr` at the origin, translated to X, Y) have no pad centre in the forbidden
    area."""
    ok = np.ones(len(X), dtype=bool)
    for p in hr.pads:
        if p.copper:
            ok &= ~shapely.contains_xy(forbidden, X + p.x, Y + p.y)
    return ok
