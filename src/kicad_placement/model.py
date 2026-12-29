"""Abstract board model: what the checker and the algorithms see (nothing from KiCad here)."""
from __future__ import annotations

import math
from dataclasses import dataclass, field, replace
from functools import lru_cache
from typing import TYPE_CHECKING

import numpy as np
from shapely.geometry import Polygon, box
from shapely.geometry.base import BaseGeometry
from shapely import affinity

if TYPE_CHECKING:
    from .copper import Routing
    from .silk import Silk

TRACK = 0.2                # mm: width of KiCad's Default net class (when there is no .kicad_pro)
VIA = 0.6                  # mm: diameter of its vias
DEFAULT_CLEARANCE = 0.2    # mm: clearance of KiCad's Default net class (when there is no .kicad_pro)
POWER_PATTERNS = ("+", "-", "VCC", "VDD", "VBUS", "VIN", "VOUT", "V3V3", "3V3", "5V", "12V", "VBAT", "VREF")


@dataclass
class Pad:
    number: str
    net: str                     # "" = no net
    x: float                     # absolute, mm
    y: float
    width: float
    height: float
    angle: float                 # absolute pad rotation (degrees, as in KiCad)
    shape: str                   # rect, roundrect, circle, oval, custom, trapezoid, chamfered_rect
    kind: str                    # smd, thru_hole, np_thru_hole, connect
    layers: tuple[str, ...]
    pin_type: str = ""           # schematic pintype: power_in, passive, input...
    function: str = ""           # schematic pinfunction
    rratio: float = 0.0          # roundrect: radius = rratio × shorter side
    chamfer: float = 0.0         # chamfered_rect: chamfer = chamfer × shorter side, on the `corners`
    corners: tuple[str, ...] = ()
    # cache: pads are never modified in place (moving = new object via replace, which leaves it empty)
    _poly: BaseGeometry | None = field(default=None, init=False, repr=False, compare=False)

    def polygon(self) -> BaseGeometry:
        if self._poly is None:
            self._poly = self._compute_polygon()
        return self._poly

    def _compute_polygon(self) -> BaseGeometry:
        """The real pad shape (F6: a roundrect taken as a sharp-cornered box gave vias "stepped on" that were not).
        trapezoid and custom: their bounding box (erring on the large side)."""
        from shapely.geometry import LineString, Point
        x, y, w, h = self.x, self.y, self.width, self.height
        if self.shape == "circle":
            return Point(x, y).buffer(w / 2, quad_segs=8)
        if self.shape == "oval" and abs(w - h) > 1e-9:            # stadium
            d = abs(w - h) / 2
            axis = LineString([(x - d, y), (x + d, y)] if w > h else [(x, y - d), (x, y + d)])
            g = axis.buffer(min(w, h) / 2, quad_segs=8)
        elif self.shape == "oval":
            g = Point(x, y).buffer(w / 2, quad_segs=8)
        elif self.shape == "roundrect" and self.rratio > 0:
            r = min(self.rratio * min(w, h), min(w, h) / 2)
            g = box(x - w / 2 + r, y - h / 2 + r, x + w / 2 - r, y + h / 2 - r).buffer(r, quad_segs=4)
        elif self.shape == "chamfered_rect" and self.chamfer > 0 and self.corners:
            c = self.chamfer * min(w, h)
            x0, y0, x1, y1 = x - w / 2, y - h / 2, x + w / 2, y + h / 2
            e = set(self.corners)                                  # on screen: y grows downwards
            pts = []
            pts += [(x0, y0 + c), (x0 + c, y0)] if "top_left" in e else [(x0, y0)]
            pts += [(x1 - c, y0), (x1, y0 + c)] if "top_right" in e else [(x1, y0)]
            pts += [(x1, y1 - c), (x1 - c, y1)] if "bottom_right" in e else [(x1, y1)]
            pts += [(x0 + c, y1), (x0, y1 - c)] if "bottom_left" in e else [(x0, y1)]
            g = Polygon(pts)
        else:
            g = box(x - w / 2, y - h / 2, x + w / 2, y + h / 2)
        # KiCad: positive angle = counterclockwise on screen (y down) → clockwise in math coordinates
        return affinity.rotate(g, -self.angle, origin=(x, y)) if self.angle % 360 else g

    @property
    def copper(self) -> bool:
        return self.kind != "np_thru_hole"


@dataclass
class Footprint:
    ref: str
    value: str
    library: str
    x: float
    y: float
    angle: float
    side: str                    # "F" | "B"
    pads: list[Pad]
    courtyard: BaseGeometry | None
    attributes: frozenset[str] = frozenset()
    locked: bool = False
    no_courtyard: bool = False   # it has none: `courtyard` is the one assumed from its pads (F89, `assumed_courtyard`)
    net_tie: bool = False        # F76: a net tie with no courtyard, as KiCad's: bare copper, with no part soldered on it
    joined_pads: tuple[str, ...] = ()   # F99: its groups of pads joined on purpose (net ties, bridged jumpers), as written
    sheet: str = ""              # schematic sheetname ("/power_1/"; on repeated sheets, one per instance)
    sheet_file: str = ""         # sheetfile: the .kicad_sch holding its symbol (schematic.py)
    part: str = ""               # F98: the manufacturer's part number, from the field that has it (kicad_pcb)
    description: str = ""        # F98: its symbol's
    path: str = ""               # sheet instances / symbol ("/5E5AB76A/5E6BF56D"): on repeated sheets, the same symbol
    not_decoupling: bool = field(default=False, compare=False)   # F34: a "near" ties it to something else (verify)
    switch_pads: tuple[str, ...] | None = field(default=None, compare=False)   # F47: its pads on a converter's switch
                                 # node, decided on the whole board (verify.mark_switch); None: not decided
    at_rf_pin: bool | None = field(default=None, compare=False)   # F96: an inductor with a pad at a radio's pin, by the
                                 # name of the pin, decided on the whole board too (verify.mark_switch)
    may_choke: bool | None = field(default=None, compare=False)   # F96: whether it is an RF choke on the whole board
    bias: str | None = field(default=None, compare=False)         # F96: its supply pad, if it feeds an active antenna; "" if not
    filters: tuple[str, str, str] | None = field(default=None, compare=False)   # F96: and if it is none, but filters the
                                 # supply of an IC's pin: (its pad, IC, pin), decided there too (verify.mark_switch)
    # F49, decided on the whole board too (verify.mark_switch):
    taps: tuple[str, ...] = field(default=(), compare=False)   # a converter IC: its power_out pins on the output of
                                 # its own inductor (VOUT1 of a PMIC: they sense it; the capacitors go at the inductor)
    returns: tuple[tuple[str, str, str], ...] = field(default=(), compare=False)   # a converter IC: (input pin, ground
                                 # pad, switch pin) of each of its converters (PVDD, PVSS1, SW1; PVDD, PVSS2, SW2)
    loop: tuple[str, str] | None = field(default=None, compare=False)   # an inductor: (IC, ground pad) of its
                                 # converter; a capacitor: the converter it is bound to as its input or output one (place._hot_loops, place._output_loops)
    homes: tuple[tuple[str, str, str, str], ...] = field(default=(), compare=False)   # F75, decided on the whole board
                                 # (verify.mark_homes): (its pad, IC, pin of the IC, why) of a part that goes at a pin (also F77)
    twins: tuple = field(default=(), compare=False)   # F64: the two series parts of a differential pair, placed as this
                                 # one: (the part as it was, its site from here with this at 0°, its turn); see pairs.py
    silk: "Silk | None" = field(default=None, repr=False, compare=False)   # F97: its texts, in its own coordinates (silk.py)
    _boxes: dict = field(default_factory=dict, init=False, repr=False, compare=False)   # cache per margin

    @property
    def size(self) -> int:
        """How many pads it has; two for a pair of two-pad parts placed as one (F64), that is no IC."""
        return 2 if self.twins else len(self.pads)

    @property
    def nets(self) -> set[str]:
        return {p.net for p in self.pads if p.net}

    @property
    def sheet_instance(self) -> str:
        """Its sheet: the sheetname (KiCad 6+) or, without one (KiCad 5), the sheet part of its path; "" at the top."""
        return self.sheet or (self.path.rsplit("/", 1)[0] if self.path.count("/") >= 2 else "")

    def move_to(self, x: float, y: float, angle: float | None = None) -> "Footprint":
        """Copy of the footprint at (x, y) with `angle` (KiCad degrees); pads and courtyard follow (same side).

        Through its local coordinates rounded to 1 nm (KiCad's unit), with exact rotations at multiples of 90°: the
        result depends only on (x, y, angle). Before, the same pose reached from another site or rotation differed by
        1e-14 mm, enough to break exact ties between sites the other way: the proposal depended on where and how
        the parts were dropped (PRUEBA_INA from its pile with the library rotations or at 0°)."""
        import shapely
        if angle is None:
            angle = self.angle
        c0, s0 = _cos_sin(self.angle)
        c, s = _cos_sin(angle)

        def local(dx, dy):
            return round(dx * c0 - dy * s0, NM), round(dx * s0 + dy * c0, NM)

        def t(px, py):
            lx, ly = local(px - self.x, py - self.y)
            return x + lx * c + ly * s, y - lx * s + ly * c

        def ts(xy):
            dx, dy = xy[:, 0] - self.x, xy[:, 1] - self.y
            lx, ly = np.round(dx * c0 - dy * s0, NM), np.round(dx * s0 + dy * c0, NM)
            return np.stack([x + lx * c + ly * s, y - lx * s + ly * c], axis=1)

        pads = []
        for p in self.pads:
            px, py = t(p.x, p.y)
            pads.append(replace(p, x=px, y=py, angle=(round((p.angle - self.angle) % 360, NM) + angle) % 360))
        cy = shapely.transform(self.courtyard, ts) if self.courtyard is not None else None
        return replace(self, x=x, y=y, angle=angle % 360, pads=pads, courtyard=cy)

    def with_room(self) -> "Footprint":
        """F89: the footprint as a new site is looked for it: without a courtyard, a chip leaves around it what KiCad's
        footprints do, not the least it is measured with. A pair as one part (F64) already has that of its two."""
        if not self.no_courtyard or self.net_tie or self.twins or not self.pads:
            return self
        return replace(self, courtyard=assumed_courtyard(self, room=True))

    def body(self, margin: float = 0.1) -> BaseGeometry:
        """Courtyard ∪ pads (+margin)."""
        if margin not in self._boxes:
            from shapely.ops import unary_union
            parts = [p.polygon().buffer(margin, join_style="mitre") for p in self.pads]
            if self.courtyard is not None:
                parts.append(self.courtyard)
            self._boxes[margin] = unary_union(parts) if parts else box(self.x, self.y, self.x, self.y)
        return self._boxes[margin]

    def occupancy(self, margin: float = 0.1) -> list[tuple[str, BaseGeometry]]:
        """What it takes up on each side: on its own, `body`; on the other, only its through-hole pads (+margin).

        Like KiCad's DRC, which compares courtyards side by side: an SMD part can sit on the front over a THT socket
        mounted on the back as long as it does not touch its pins (BY1515: R6 and R1 over J2, 0.93 mm from its pads).
        """
        key = ("occupancy", margin)
        if key not in self._boxes:
            from shapely.ops import unary_union
            out = [(self.side, self.body(margin))]
            thru = [p.polygon().buffer(margin, join_style="mitre") for p in self.pads
                    if p.kind in ("thru_hole", "np_thru_hole")]
            if thru:
                out.append(("B" if self.side == "F" else "F", unary_union(thru)))
            self._boxes[key] = out
        return self._boxes[key]


ASSUMED_MARGIN = 0.25      # mm around the pads of a part without a courtyard, as in KiCad's footprints from the 0603 up
CHIP_MARGIN = 0.1          # mm around those of a chip, the least: reference layouts leave 0.2 to 0.3 between chips
SMALL_CHIP_MARGIN = 0.15   # mm: what KiCad's 0201 and 0402 have, for a new site
CHIP_PITCH = 2.0           # mm between the pads of a chip, at most (0805: 1.9)
SMALL_CHIP_PITCH = 1.2     # mm: the same up to a 0402 (KiCad's: 0.96 to 1.02)
CHIP_PAD = 1.0             # mm: the short side of its pads, at most


def assumed_courtyard(h: Footprint, room: bool = False) -> BaseGeometry:
    """F89: the outline of a part that has no courtyard, from its pads: their box, as the part is turned, and a margin.
    It was 0.25 mm for all, in the axes of the board: on a private board with the footprints of a reference design, 160
    of 245 without a courtyard, `measure` told 73 overlaps that were not there, and `place` took apart what was right.
    With pads on its four sides (a QFP, a QFN), without the corners, where there is nothing: the hull of the pads. Not
    with fewer: the hull of a SOT-23 leaves out two corners of its body. `room`: for a new site (`with_room`)."""
    from shapely.geometry import MultiPolygon
    flat = replace(h, courtyard=None).move_to(0.0, 0.0, 0.0)
    bounds = [p.polygon().bounds for p in flat.pads]
    x0, y0, x1, y1 = (f(b[k] for b in bounds) for k, f in enumerate((min, min, max, max)))
    margin = ASSUMED_MARGIN
    if len(h.pads) == 2 and not h.net_tie and max(min(p.width, p.height) for p in h.pads) <= CHIP_PAD:
        pitch = math.dist(*((p.x, p.y) for p in h.pads))
        if pitch <= CHIP_PITCH:
            margin = CHIP_MARGIN if not room else SMALL_CHIP_MARGIN if pitch <= SMALL_CHIP_PITCH else ASSUMED_MARGIN
    if len(h.pads) >= 8 and all(sum(abs(b[k] - e) < 0.05 for b in bounds) >= 2 for k, e in enumerate((x0, y0, x1, y1))):
        shape = MultiPolygon([box(*b) for b in bounds]).convex_hull.buffer(margin, join_style="mitre")
    else:
        shape = box(x0 - margin, y0 - margin, x1 + margin, y1 + margin)
    return replace(flat, courtyard=shape).move_to(h.x, h.y, h.angle).courtyard


@dataclass
class Zone:
    """Copper zone (fill): its outline, not the filled area, which changes when parts move."""
    net: str
    layers: tuple[str, ...]
    polygon: BaseGeometry
    name: str = ""

    def on_layer(self, layer: str) -> bool:
        return layer in self.layers or "*.Cu" in self.layers or (layer in ("F.Cu", "B.Cu") and "F&B.Cu" in self.layers)


AREA_MIN_MM2 = 1e-3            # less than this inside a keepout area is touching its border, not entering it


@dataclass
class Keepout:
    """KiCad rule area (`zone` with `keepout`) and what it forbids (F18: rails kept clear of parts on a dense board).
    Placement cares about `footprints` (the courtyard of parts on its side) and `pads` (pad copper on its layers,
    including through-hole pads of parts on the other side); tracks, vias and fills belong to routing."""
    name: str
    layers: tuple[str, ...]
    polygon: BaseGeometry
    forbids: frozenset[str] = frozenset()

    def on_layer(self, layer: str) -> bool:
        return layer in self.layers or "*.Cu" in self.layers or (layer in ("F.Cu", "B.Cu") and "F&B.Cu" in self.layers)

    def _touches_pad(self, p: Pad) -> bool:
        if not p.copper:
            return False
        if "*.Cu" in p.layers or "F&B.Cu" in p.layers:             # through-hole: copper on every layer
            return any(c.endswith(".Cu") for c in self.layers)
        return any(self.on_layer(c) for c in p.layers if c.endswith(".Cu"))

    def parts(self, h: Footprint) -> list[tuple[str, BaseGeometry]]:
        """What of `h` may not enter: ('courtyard', geometry) and/or ('pads', geometry)."""
        out = []
        if "footprints" in self.forbids and self.on_layer(f"{h.side}.Cu"):
            out.append(("courtyard", h.courtyard if h.courtyard is not None else h.body(0)))
        if "pads" in self.forbids and (pads := [p.polygon() for p in h.pads if self._touches_pad(p)]):
            from shapely.ops import unary_union
            out.append(("pads", unary_union(pads)))
        return out

    def inside(self, h: Footprint) -> tuple[str, float] | None:
        """('courtyard' or 'pads', mm² inside) if `h` breaks the area; None otherwise."""
        ax0, ay0, ax1, ay1 = self.polygon.bounds
        hx0, hy0, hx1, hy1 = h.body(0).bounds                     # courtyard ∪ pads: if this does not reach, nothing does
        if hx1 <= ax0 or hx0 >= ax1 or hy1 <= ay0 or hy0 >= ay1:
            return None
        for what, g in self.parts(h):
            if g.intersects(self.polygon) and (a := g.intersection(self.polygon).area) > AREA_MIN_MM2:
                return what, a
        return None


@dataclass
class Via:
    x: float
    y: float
    diameter: float
    net: str
    loose: bool = False          # no track reaches it (ground stitching): survives a new routing
    owners: frozenset[str] = frozenset()    # parts whose own routing it is (redone when they move): see copper.mark_own_routing


@dataclass
class Track:
    """Track segment or arc (the arc goes through `mid`)."""
    x0: float
    y0: float
    x1: float
    y1: float
    width: float
    layer: str
    net: str
    mid: tuple[float, float] | None = None
    owners: frozenset[str] = frozenset()    # parts whose own routing it is (as in Via)

    def line(self) -> BaseGeometry:
        """Centre line of the track (an arc, as a polyline)."""
        from shapely.geometry import LineString, Point
        if self.mid is not None:
            from .kicad_pcb import arc_points
            return LineString(arc_points((self.x0, self.y0), self.mid, (self.x1, self.y1)))
        if (self.x0, self.y0) == (self.x1, self.y1):
            return Point(self.x0, self.y0)
        return LineString([(self.x0, self.y0), (self.x1, self.y1)])


@dataclass
class Board:
    path: str
    version: str
    footprints: list[Footprint]
    outline: BaseGeometry | None               # Edge.Cuts: polygon with cutouts as holes
    net_class: dict[str, str] = field(default_factory=dict)
    zones: list[Zone] = field(default_factory=list)
    keepouts: list[Keepout] = field(default_factory=list)          # rule areas with keepout (F18)
    dru_clearances: dict[str, float] = field(default_factory=dict) # clearance rules ≥ 1 mm in the .kicad_dru (name → mm)
    dru_conditions: dict[str, str] = field(default_factory=dict)   # the condition of each one (dru.py)
    vias: list[Via] = field(default_factory=list)
    tracks: list[Track] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)              # from the reader (e.g. doubtful outline)
    clearances: dict[str, float] = field(default_factory=dict)     # net class → clearance (mm), from the .kicad_pro
    widths: dict[str, float] = field(default_factory=dict)         # net class → track width (mm), from the .kicad_pro
    track: float = TRACK                                            # width of the Default net class (mm), from the .kicad_pro
    min_track: float = 0.0                                          # the board's narrowest track (mm), from the .kicad_pro
    via: float = VIA                                                # via diameter of the Default net class (mm), from the .kicad_pro
    min_via: float = 0.0                                            # the board's smallest via (mm), from the .kicad_pro
    silk: "Silk | None" = field(default=None, repr=False)            # F97: the board's own texts and drawings (silk.py)
    silk_clearance: float = 0.0                                     # its least silkscreen clearance (mm), from the .kicad_pro
    routing_marked: bool = False                                    # Track.owners and Via.owners already computed
    routed_pads: frozenset = frozenset()                            # (net, x, y) of the pads then: what the tracks were laid for
    routing: "Routing | None" = field(default=None, repr=False, compare=False)     # F104: what they join (copper.py)

    def clearance(self, net: str) -> float:
        """Copper clearance of `net`'s class (Default if it has none; KiCad's default if there is no .kicad_pro)."""
        default = self.clearances.get("Default", DEFAULT_CLEARANCE)
        return self.clearances.get(self.net_class.get(net, "Default"), default)

    def width(self, net: str) -> float:
        """Track width of `net`'s class (Default if it has none; KiCad's default if there is no .kicad_pro)."""
        return self.widths.get(self.net_class.get(net, "Default"), self.track)

    def by_ref(self) -> dict[str, Footprint]:
        return {h.ref: h for h in self.footprints}

    def repeated(self) -> set[str]:
        """F107: the references several parts share (logos, mounting holes, the stitching vias of a panel): none of them moves,
        as `apply` could not tell which one to move."""
        seen: set[str] = set()
        return {h.ref for h in self.footprints if h.ref in seen or seen.add(h.ref)}

    def changed(self, parts: dict[str, Footprint]) -> "Board":
        """This board with `parts` (by reference) instead of its own. Of those that share a reference, only the one
        `by_ref` gives changes (F107: all of them became that one, or were lost)."""
        mine = self.by_ref()
        return replace(self, footprints=[parts.get(h.ref, h) if h is mine[h.ref] else h for h in self.footprints])

    def nets(self) -> dict[str, list[tuple[Footprint, Pad]]]:
        out: dict[str, list[tuple[Footprint, Pad]]] = {}
        for h in self.footprints:
            for p in h.pads:
                if p.net and not p.net.startswith("unconnected-"):
                    out.setdefault(p.net, []).append((h, p))
        return out


NM = 6                     # decimals of a millimetre: KiCad keeps coordinates in whole nanometres


def _cos_sin(angle: float) -> tuple[float, float]:
    """cos and sin of `angle` degrees, exact at multiples of 90° (math.cos(pi / 2) is 6e-17, not 0)."""
    a = angle % 360
    if a in (0, 90, 180, 270):
        return {0: (1.0, 0.0), 90: (0.0, 1.0), 180: (-1.0, 0.0), 270: (0.0, -1.0)}[a]
    t = math.radians(a)
    return math.cos(t), math.sin(t)


def frame(angle: float) -> float:
    """Where a footprint's axes point, as an angle in [0, 90): 0 for 0, 90, 180 and 270°; 45 for a part turned 45°
    (an RF chip whose RF pin faces the antenna). Parts in the same frame line up with each other."""
    a = round(angle % 90, 3)
    return 0.0 if a in (0.0, 90.0) else a


def to_absolute(x0: float, y0: float, ang: float, lx: float, ly: float) -> tuple[float, float]:
    """Local point of a footprint (at (x0, y0) rotated `ang` degrees the KiCad way) → board coordinates."""
    t = math.radians(ang)
    c, s = math.cos(t), math.sin(t)
    return x0 + lx * c + ly * s, y0 - lx * s + ly * c


@lru_cache(maxsize=1 << 16)          # (F81: asked over a million times on a large board)
def is_power(net: str) -> bool:
    n = net.rsplit("/", 1)[-1].upper()
    return any(n.startswith(p) or n == p for p in POWER_PATTERNS) and not is_ground(net)


@lru_cache(maxsize=1 << 16)
def is_ground(net: str) -> bool:
    n = net.rsplit("/", 1)[-1].upper()
    return n in {"GND", "GNDA", "GNDD", "AGND", "DGND", "PGND", "VSS", "0V"} or n.startswith("GND_")


def to_polygon(points: list[tuple[float, float]]) -> Polygon:
    return Polygon(points)
