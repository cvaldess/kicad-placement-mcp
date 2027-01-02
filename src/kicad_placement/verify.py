"""Checks and metrics of a placement (on the model; nothing from KiCad)."""
from __future__ import annotations

import fnmatch
import math
import re
from dataclasses import asdict, dataclass, field, replace
from functools import lru_cache
from typing import NamedTuple

from shapely.geometry import box
from shapely.ops import unary_union
from shapely.strtree import STRtree

from .model import ASSUMED_MARGIN, CHIP_MARGIN, Footprint, Pad, Board, is_power, is_ground

EDGE_MM = 0.5
PASSIVE_PREFIXES = ("R", "C", "L", "D", "LED", "F", "FB")    # what the placer may move
PROTECTION_AFTER = 1.0     # F98: an IC nearer than its protection, by more than this, to where the line comes in: said
PROTECTION_FAR = 10.0       # mm from the connector: a protection farther than this is told (F79)
DECOUPLING_RADIUS = 6.0    # farther from its pin = reserve capacitor: its orientation is not judged
WEIGHTS = {"overlap": 100, "overlap_mm2": 10, "edge": 20, "blocked": 50, "excess_mm": 10, "hpwl_signal": 0.1, "via": 100,
           "no_decoupling": 50, "keepout": 100}


@dataclass
class Report:
    overlaps: list[dict] = field(default_factory=list)
    edge: list[dict] = field(default_factory=list)
    decoupling: list[dict] = field(default_factory=list)
    hpwl: dict = field(default_factory=dict)
    constraints: list[dict] = field(default_factory=list)
    vias: list[dict] = field(default_factory=list)          # pads on a via (see copper.py)
    tracks: list[dict] = field(default_factory=list)        # pads on a track of another net or within its clearance (F25)
    no_decoupling: list[dict] = field(default_factory=list) # power pins without a capacitor within the radius
    keepouts: list[dict] = field(default_factory=list)      # parts inside a KiCad keepout area (F18)
    fanout: list[dict] = field(default_factory=list)        # tracks that cross leaving a side of an IC (F44)
    passes: list[dict] = field(default_factory=list)        # tracks that do not fit in the pass they go through (F59)
    left_out: list[dict] = field(default_factory=list)      # short tracks that do not fit on F.Cu with the others (F62, F65)
    shut_in: list[dict] = field(default_factory=list)       # pads of longer ones with no way out (F68)
    pairs: list[dict] = field(default_factory=list)         # series parts of differential pairs not side by side (F64)
    switch: list[dict] = field(default_factory=list)        # converters' switch nodes, pin → inductor (F47)
    loops: list[dict] = field(default_factory=list)         # converters' input and output loops, to their ground (F49)
    protections: list[dict] = field(default_factory=list)   # ESD and surge ones, to where their line comes in (F79)
    silk: list[dict] = field(default_factory=list)          # references over pads or other silkscreen (silk.py, F97)
    silk_off: list[str] = field(default_factory=list)       # references outside the board: not printed (F106)
    no_pin1: list[dict] = field(default_factory=list)       # parts with no mark of which way round they go (pin1.py, F106)
    questions: list[dict] = field(default_factory=list)     # what the board does not tell (questions.py, F92)
    warnings: list[str] = field(default_factory=list)

    def summary(self) -> dict:
        routes = [d["pin_route"] for d in self.decoupling if d["pin_route"] is not None]
        excess = sum(r["excess"] for r in self.constraints)
        r = {
            "overlaps": len(self.overlaps),
            "overlap_mm2": round(sum(s["mm2"] for s in self.overlaps), 2),
            "edge": len(self.edge),
            "pads_on_via": len(self.vias),
            "pads_on_track": len(self.tracks),
            "in_keepout": len(self.keepouts),
            "decoupling_blocked": sum(1 for d in self.decoupling if d["blocked"]),
            "decoupling_ambiguous": sum(1 for d in self.decoupling if d["ambiguous"]),
            "pins_without_decoupling": len(self.no_decoupling),
            "decoupling_route_mean": round(sum(routes) / max(1, len(routes)), 2),
            "constraints_broken": sum(1 for x in self.constraints if x["excess"] > 0),
            "constraints_excess_mm": round(excess, 2),
            "hpwl_signal": round(self.hpwl.get("signal", 0), 1),
            "mst_signal": round(self.hpwl.get("mst_signal", 0), 1),
            "hpwl_power": round(self.hpwl.get("power", 0), 1),
            "fanout_crossings": len(self.fanout),
            "tight_passes": len(self.passes),
            "tracks_left_out": len(self.left_out),
            "pads_shut_in": len({k for x in self.left_out for k in x["shut"]}) + len(self.shut_in),
            "pairs_apart": len(self.pairs),
            "protections_far": sum(1 for d in self.protections if d["far"]),
            "protections_after": sum(1 for d in self.protections if d["after"] and not d["far"]),
            "switch_node_mm": max((d["mm"] for d in self.switch), default=0.0),
            "loop_mm": max((d["input_mm"] for d in self.loops if d["input_mm"] is not None), default=0.0),
            "silk_clashes": len(self.silk),
            "silk_off_board": len(self.silk_off),
            "no_pin1_mark": len(self.no_pin1),
        }
        r["score"] = round(WEIGHTS["overlap"] * r["overlaps"] + WEIGHTS["overlap_mm2"] * r["overlap_mm2"]
                           + WEIGHTS["edge"] * r["edge"] + WEIGHTS["blocked"] * r["decoupling_blocked"]
                           + WEIGHTS["via"] * (r["pads_on_via"] + r["pads_on_track"]) + WEIGHTS["no_decoupling"] * r["pins_without_decoupling"]
                           + WEIGHTS["keepout"] * r["in_keepout"]
                           + WEIGHTS["excess_mm"] * excess + WEIGHTS["hpwl_signal"] * r["hpwl_signal"], 1)
        return r

    def to_dict(self) -> dict:
        return {"summary": self.summary(), **asdict(self)}


def verify(board: Board, rules: dict | None = None, doubts: dict | None = None) -> Report:
    """`doubts`: as in `decoupling`, when the "decoupling" of `rules` is the placer's assignment (F16, F91)."""
    rules, not_applied = applicable(board, rules)                # F73
    board = mark_switch(mark_not_decoupling(board, rules))      # F34, F47, F49
    fixed = decoupling_rules(board, rules)                       # F48
    exempt = _expand(board, rules.get("edge_exempt", []))
    rep = Report()
    loose, pairs = overlap_exempt(rules)
    rep.overlaps = overlaps(board, exempt=_expand(board, loose), pairs=pairs)
    rep.edge = edge(board, rules.get("edge_mm", EDGE_MM), exempt)
    from .local_routing import Raster
    raster = Raster(board) if any(h.pads for h in board.footprints) else None
    rep.decoupling = decoupling(board, fixed, raster, doubts=doubts)
    settled = _expand(board, rules.get("settled", {}))           # F92
    for d in rep.decoupling:
        if d["ref"] in settled:
            d.update(ambiguous=False, other=None, other_mm=None)
    rep.no_decoupling = pins_without_decoupling(board, rules.get("decoupling_exempt", ()))
    rep.hpwl = hpwl(board)
    rep.constraints = [_constraint(board, r) for r in rules.get("constraints", [])]
    from .copper import foreign_copper
    rep.vias, rep.tracks = foreign_copper(board, [h for h in board.footprints if _counts(h)])
    rep.keepouts = in_keepouts(board)
    rep.fanout = fanout_crossings(board, fixed)
    from .passes import tight_passes
    rep.passes = tight_passes(board, fixed, raster)
    from .joint import left_out
    rep.left_out, rep.shut_in = left_out(board, assign_decoupling(board, fixed), rules)
    from .pairs import apart
    rep.pairs = apart(board)
    rep.switch = switch_nodes(board)
    rep.loops = converter_loops(board)
    rep.protections = protections(board)
    from .silk import clashes, outside
    loose = {c["ref"] for c in rep.edge if c.get("unplaced")}    # F32: nothing to say of where they are yet
    rep.silk = [c for c in clashes(board) if c["ref"] not in loose and c["with"] not in loose]
    rep.silk_off = outside(board)
    from .pin1 import unmarked
    rep.no_pin1 = unmarked(board)
    from .kicad_pcb import OUTLINE_WARNINGS, outline_warning    # the reader's speak of the board as read: measure the current one
    rep.warnings = empty_warning(board) or \
        [a for a in board.warnings if not a.startswith(OUTLINE_WARNINGS)] + outline_warning(board) \
        + dru_warnings(board, rules) + routed_warning(board) + courtyard_warning(board) + repeated_warning(board) \
        + decoupling_warnings(board, rules) + settled_warnings(board, rules) + not_applied
    return rep


def in_keepouts(board: Board) -> list[dict]:
    """Parts that break a keepout area of the board (F18): courtyard or pads inside, like KiCad's DRC."""
    out = []
    for a in board.keepouts:
        for h in board.footprints:
            if _counts(h) and (d := a.inside(h)) is not None:
                out.append({"ref": h.ref, "keepout": a.name or "(unnamed)", "by": d[0], "mm2": round(d[1], 3)})
    return out


def empty_warning(board: Board) -> list[str]:
    """F73: a board without parts, as KiCad creates it with the project: its score, 0, is not that of a good placement."""
    if any(h.pads for h in board.footprints):
        return []
    return ["the board has no parts: there is nothing to measure or place yet. In KiCad's PCB editor, run Tools > Update "
            "PCB from Schematic (F8) and save the board"]


def courtyard_warning(board: Board) -> list[str]:
    """F89: how many parts have no courtyard: how big they are is a guess."""
    of = [h for h in board.footprints if h.pads]
    if not (none := by_ref(h.ref for h in of if h.no_courtyard and not h.net_tie)):
        return []
    names = list(dict.fromkeys(none))      # several may share a reference: the stitching vias of a panel
    return [f"{len(none)} of {len(of)} footprints have no courtyard ({', '.join(names[:8])}{'…' if len(names) > 8 else ''}): "
            f"their outline is assumed from their pads, {CHIP_MARGIN:g} mm around a chip and {ASSUMED_MARGIN:g} mm around "
            "the rest, so an overlap with one of them may not be real. Draw the courtyard in the footprint to be sure"]


def repeated_warning(board: Board) -> list[str]:
    """F107: the passives that would move if no other part had their reference."""
    twice = board.repeated()
    if not (some := by_ref({h.ref for h in board.footprints if h.ref in twice and h.size == 2 and len({p.net for p in h.pads}) > 1})):
        return []
    return [f"several parts share a reference ({', '.join(r or 'without one' for r in some[:8])}{'…' if len(some) > 8 else ''}): "
            "they stay where they are, and `apply` does not touch them. Annotate the schematic and update the board"]


def routed_warning(board: Board) -> list[str]:
    if not board.tracks:
        return []
    from .copper import left_behind
    loose = sum(v.loose for v in board.vias)
    out = [f"routed board: {len(board.tracks)} track pieces and {len(board.vias)} vias ({loose} loose): moving a part "
           "leaves its tracks unconnected (apply refuses unless told to); the placer puts no pads on vias or on "
           "tracks of other nets that still join something"]
    n, behind = len(board.vias), left_behind(board)
    if behind.any():                                          # F104
        nets = sorted({x.net for x, b in zip([*board.vias, *board.tracks], behind) if b})
        out.append(f"with the parts moved, {int(behind[n:].sum())} track pieces and {int(behind[:n].sum())} vias no longer join "
                   "anything. They do not count here, and there may be pads on them: delete them before routing again (nets "
                   f"{', '.join(nets[:12])}{f' and {len(nets) - 12} more' if len(nets) > 12 else ''})")
    return out


def dru_warnings(board: Board, rules: dict | None) -> list[str]:
    """Isolation clearances of the .kicad_dru that no constraint covers, when their condition does not tell the "barrier" to
    write. The others are questions (F94)."""
    from .dru import gaps, missing
    return [missing(board, g) for g in gaps(board, rules) if not g.sides]


# ------------------------------------------------------------------ overlaps

def _sides(h: Footprint) -> set[str]:
    return {"F", "B"} if any(p.kind in ("thru_hole", "np_thru_hole") for p in h.pads) else {h.side}


def _counts(h: Footprint) -> bool:
    return bool(h.pads)


def overlap_exempt(rules: dict) -> tuple[list[str], set[frozenset]]:
    """`overlap_exempt`: parts ("J7", patterns) or pairs ("J2–J3" or ["J2", "J3"]: only that crossing, M3)."""
    loose, pairs = [], set()
    for x in rules.get("overlap_exempt", []):
        if isinstance(x, (list, tuple)):
            pairs.add(frozenset(x))
        elif "–" in x:
            pairs.add(frozenset(p.strip() for p in x.split("–")))
        else:
            loose.append(x)
    return loose, pairs


def tie_shapes(a: Footprint, b: Footprint) -> list[tuple]:
    """F76: [(of `a`, of `b`)], what cannot overlap between two parts when one is a net tie. A net tie is copper with
    nothing soldered on it: it may lie under a part (the tie that senses a shunt, between its pads) and touch a pad of
    its own nets; what it cannot touch is a pad of another net, that would join them. So, each pad of the other part
    against the pads of the tie on other nets, with the copper that joins them."""
    def grown(pads):
        return unary_union([p.polygon() for p in pads]).convex_hull.buffer(0.1, join_style="mitre")

    def against(t: Footprint, o: Footprint) -> list[tuple]:
        out = []
        for q in o.pads:
            if _sides(t) & ({"F", "B"} if q.kind in ("thru_hole", "np_thru_hole") else {o.side}):
                mine = [p for p in t.pads if not (q.net and q.copper and p.net == q.net)]
                if mine:
                    out.append((grown(mine), grown([q])))
        return out

    if a.net_tie and b.net_tie and not a.nets & b.nets:
        return [(grown(a.pads), grown(b.pads))] if _sides(a) & _sides(b) else []
    return (against(a, b) if a.net_tie else []) + ([(x, y) for y, x in against(b, a)] if b.net_tie else [])


def overlap_area(a: Footprint, ga, b: Footprint, gb) -> float:
    """mm² where `ga` (of `a`) and `gb` (of `b`) overlap, not counting contact between pads of the same net (F11: KiCad
    does not count it either; two switches whose GND pads touch have a clean DRC). One on top of the other does count
    (F110): the two parts cannot both be soldered. A net tie, only by its copper (F76, `tie_shapes`)."""
    inter = ga.intersection(gb)
    if inter.area < 1e-9:
        return 0.0
    if a.net_tie or b.net_tie:
        return sum(x.intersection(y).area for x, y in tie_shapes(a, b))
    same = [(pa.polygon(), pb.polygon()) for pa in a.pads if pa.net and pa.copper for pb in b.pads
            if pb.net == pa.net and pb.copper and pa.polygon().distance(pb.polygon()) < 0.2]
    if not same:
        return inter.area
    contact = unary_union([x.buffer(0.1, join_style="mitre").intersection(y.buffer(0.1, join_style="mitre"))
                           for x, y in same])
    on_top = unary_union([x.intersection(y) for x, y in same])
    return inter.difference(contact).area + inter.intersection(on_top).area


def overlaps(board: Board, min_mm2: float = 0.001, exempt: set[str] = frozenset(),
             pairs: set[frozenset] = frozenset()) -> list[dict]:
    """Pairs that overlap on some side: on their own, courtyard ∪ pads(+0.1); on the other, a THT part only with its pads
    (`Footprint.occupancy`, like KiCad's DRC). `exempt`: parts that sit above the rest (modules); `pairs`: accepted
    crossings (staggered pin headers). `assumed` (F89): which of the two have no courtyard, so the outline that overlaps
    is one assumed from their pads. Those between two drawn ones go first."""
    hs = [h for h in board.footprints if _counts(h) and h.ref not in exempt]
    if not hs:                                      # F73: shapely takes no empty list
        return []
    boxes = [h.body() for h in hs]                  # contains what it takes up on both sides
    occ = [dict(h.occupancy()) for h in hs]
    tree = STRtree(boxes)
    out = []
    for i, j in zip(*tree.query(boxes, predicate="intersects")):
        common = occ[i].keys() & occ[j].keys()
        if i >= j or not common or frozenset((hs[i].ref, hs[j].ref)) in pairs:
            continue
        a = max(overlap_area(hs[i], occ[i][c], hs[j], occ[j][c]) for c in common)
        if a > min_mm2:
            out.append({"a": hs[i].ref, "b": hs[j].ref, "mm2": round(a, 3),
                        "assumed": [h.ref for h in (hs[i], hs[j]) if h.no_courtyard and not h.net_tie]})
    return sorted(out, key=lambda s: (bool(s["assumed"]), -s["mm2"]))


# ------------------------------------------------------------------ edge

def is_passive(h: Footprint) -> bool:
    import re
    pre = re.match(r"[A-Za-z]+", h.ref)
    return h.size == 2 and pre is not None and pre.group(0) in PASSIVE_PREFIXES


def by_ref(refs) -> list[str]:
    """References in the order a person reads them: C2 before C10."""
    return sorted(refs, key=lambda r: (r.rstrip("0123456789"), len(r), r))


def unplaced(board: Board, h: Footprint) -> bool:
    """F32: a part the placer moves lying entirely outside the board is not placed yet (KiCad leaves new parts there
    after updating the PCB from the schematic): neither a doubtful outline nor an edge problem to list one by one."""
    from .place import is_movable
    if board.outline is None or not is_movable(h, {}):
        return False
    shape = h.courtyard if h.courtyard is not None else unary_union([p.polygon() for p in h.pads])
    return not board.outline.intersects(shape)


MOSTLY_OUT = 0.75        # with more than this part of the anchors outside, it is the outline that is in doubt (F95)


def off_board(board: Board) -> set[str]:
    """F95: the parts that lie entirely outside the board, also those the placer does not move: not placed yet. None if
    that is most of the ICs and connectors: then the outline read may not be the board's (F5). The passives do not count
    for that: right after updating the PCB from the schematic, all of them are outside."""
    from .place import is_movable
    if board.outline is None:
        return set()
    ins, out, anchors = set(), set(), [0, 0]
    for h in board.footprints:
        if h.pads:
            shape = h.courtyard if h.courtyard is not None else unary_union([p.polygon() for p in h.pads])
            off = not board.outline.intersects(shape)
            (out if off else ins).add(h.ref)
            anchors[off] += not (h.twins or is_movable(h, {}))       # (a pair placed as one part, F64)
    return out - ins if anchors[1] <= MOSTLY_OUT * sum(anchors) else set()


def edge(board: Board, minimum: float, exempt: set[str]) -> list[dict]:
    """Copper closer than `minimum` to the edge (like KiCad's "copper to edge"); for passives, also a courtyard outside
    the board: the same criterion the placer uses (F9). Connectors stick out on purpose.

    Each entry gives the distance to the edge in `mm` (copper inside the board) or the area outside it in `mm2` (F32:
    both went in `mm`); a part not placed yet carries only `unplaced`."""
    if board.outline is None:
        return []
    border = board.outline.boundary
    out = []
    for h in board.footprints:
        if h.ref in exempt:
            continue
        if unplaced(board, h):
            out.append({"ref": h.ref, "unplaced": True})
            continue
        if is_passive(h) and h.courtyard is not None and not board.outline.buffer(1e-3).contains(h.courtyard):
            out.append({"ref": h.ref, "pad": "courtyard", "mm2": round(h.courtyard.difference(board.outline).area, 3)})
            continue
        worst = None                    # (pad, area outside, distance): the pad most outside, else the closest
        for p in h.pads:
            if not p.copper or not any(c.endswith(".Cu") for c in p.layers):
                continue
            g = p.polygon()
            if board.outline.contains(g):
                d, a = border.distance(g), 0.0
                if d >= minimum:
                    continue
            else:
                d, a = 0.0, g.difference(board.outline).area
            if worst is None or (-a, d) < (-worst[1], worst[2]):
                worst = (p.number, a, d)
        if worst:
            out.append({"ref": h.ref, "pad": worst[0], **({"mm2": round(worst[1], 3)} if worst[1] > 0
                                                           else {"mm": round(worst[2], 3)})})
    return out


# ------------------------------------------------------------------ decoupling

def _is_capacitor(h: Footprint) -> bool:
    return h.ref[:1] == "C" and h.ref[1:2].isdigit() and len(h.pads) == 2


def mark_not_decoupling(board: Board, rules: dict | None) -> Board:
    """F34: a capacitor that a "near" ties to something that is not an IC (another capacitor, a diode, a resistor, a
    connector) is there for that: the input capacitor next to the protection diode, the second one next to the first.
    The "near" rules and it stops being decoupling, unless a "decoupling" rule ties it to a pin. Before, it was also
    taken as the decoupling of the nearest regulator pin and only searched within 5 mm of it: C2, "near" C1 at most
    1 mm, ended up 2.3 mm away because C1 went as a reserve 8.5 mm from that pin."""
    rules = rules or {}
    fixed = rules.get("decoupling", {}) or {}
    hs = board.by_ref()
    refs = set()
    for r in rules.get("constraints", []):
        if r.get("type") != "near":
            continue
        a, b = (str(r.get(k, "")).split(":", 1)[0] for k in ("a", "b"))
        for c, o in ((a, b), (b, a)):
            h, other = hs.get(c), hs.get(o)
            if h is not None and other is not None and c not in fixed and _is_capacitor(h) \
                    and (other.size <= 2 or is_connector(other)):
                refs.add(c)
    if not refs or all(hs[r].not_decoupling for r in refs):
        return board
    return replace(board, footprints=[replace(h, not_decoupling=True) if h.ref in refs else h
                                      for h in board.footprints])


def near_decoupling(board: Board, rules: dict | None) -> dict[str, str]:
    """F48: capacitor → "IC:pin" for a decoupling capacitor that a "near" ties to an IC, a pin of it or the IC itself:
    the pin of its net on that IC nearest to what the "near" names (the strictest "near" if several). Without it the
    pins were shared out as if the rule did not exist: on a private board C105, "near" its ground pad to PVSS1 of a
    PMIC, was given another pin of its net 4 mm away and broke the rule, and another capacitor took the pin by PVSS1.
    The "decoupling" rules rule."""
    rules = rules or {}
    fixed = rules.get("decoupling", {}) or {}
    hs = board.by_ref()
    nets = None
    best: dict[str, tuple[float, str]] = {}
    for r in rules.get("constraints", []):
        if r.get("type") != "near":
            continue
        for mine, other in ((r.get("a"), r.get("b")), (r.get("b"), r.get("a"))):
            c = str(mine or "").split(":", 1)[0]
            o, _, n = str(other or "").partition(":")
            h, ic = hs.get(c), hs.get(o)
            if h is None or ic is None or c in fixed or not _is_capacitor(h) or h.not_decoupling \
                    or ic.size < 3 or is_connector(ic) or is_ground(h.pads[0].net) == is_ground(h.pads[1].net):
                continue
            pv = next(p for p in h.pads if not is_ground(p.net))
            nets = nets if nets is not None else board.nets()
            pins = [q for x, q in decoupling_pins(pv.net, nets, h) if x.ref == ic.ref] if pv.net else []
            if not pins:
                continue
            at = next(((q.x, q.y) for q in ic.pads if q.number == n), (ic.x, ic.y))
            q = min(pins, key=lambda q: math.dist((q.x, q.y), at))
            mx = float(r.get("max", math.inf))
            if c not in best or mx < best[c][0]:
                best[c] = (mx, f"{ic.ref}:{q.number}")
    return {c: k for c, (_, k) in best.items()}


def decoupling_rules(board: Board, rules: dict | None) -> dict[str, str]:
    """The "decoupling" of the rules, plus what a "near" says (F48)."""
    rules = rules or {}
    return {**near_decoupling(board, rules), **(rules.get("decoupling", {}) or {})}


AMBIGUOUS_MM = 1.0       # mm: a pin of another IC less than this farther than a capacitor's own: whose it is, in doubt (F91)


def pin_distance(h: Footprint, ic: Footprint, number: str) -> float:
    return min(math.dist((p.x, p.y), (h.x, h.y)) for p in ic.pads if p.number == number)


def rival(h: Footprint, ic: Footprint, number: str, nets) -> str | None:
    """F91: the pin of another IC that capacitor `h`, taken as the decoupling of `ic`:`number`, may decouple instead: the
    nearest one of its net, if it is less than AMBIGUOUS_MM farther. It may even be nearer: the matching gives every pin
    a capacitor first (F13)."""
    net = next(p.net for p in ic.pads if p.number == number)
    others = [(pin_distance(h, x, p.number), f"{x.ref}:{p.number}") for x, p in decoupling_pins(net, nets, h) if x.ref != ic.ref]
    far, pin = min(others, default=(math.inf, None))
    return pin if far - pin_distance(h, ic, number) < AMBIGUOUS_MM else None


def decoupling(board: Board, assigned: dict | None = None, raster=None, only=None, doubts=None) -> list[dict]:
    """Each decoupling capacitor (≤ DECOUPLING_RADIUS from its pin): route pin → capacitor → rail and whether the part
    itself blocks that path; if its track is already laid and goes straight, it does not (F70). Same criterion as the
    orientation step (orient.py). `raster`: one already painted with `board` as it is (the placer's: painting another
    costs ~1 s). `only`: the references to measure (all of them if None). `doubts`: the capacitors whose pin is in
    doubt, with the other candidate; if None, the `rival` of each one that is not in `assigned` (F91)."""
    from .orient import _evaluate, _targets, _window
    from .local_routing import Raster
    fixed = assigned or {}
    assigned = assign_decoupling(board, assigned)
    nets, hs = board.nets(), board.by_ref()
    out = []
    for h in board.footprints:
        if not _is_capacitor(h) or (only is not None and h.ref not in only):
            continue
        objs, _ = _targets(board, h, nets, assigned.get(h.ref), assigned)
        pin = next((o for o in objs if o.exit is not None), None)
        if pin is None:
            continue
        if raster is None:
            raster = Raster(board)
        raster.lift(h)
        _, text, meas = _evaluate(_window(board, h, objs, raster), h, objs, board)
        raster.put(h)
        ic, n = pin.name.split(" ", 1)[1].split(":")
        other = doubts.get(h.ref) if doubts is not None else None if h.ref in fixed else rival(h, hs[ic], n, nets)
        x, _, m = (other or "").partition(":")
        out.append({"ref": h.ref, "ic": ic, "pin": n, "pin_mm": round(pin_distance(h, hs[ic], n), 2),
                    "pin_route": meas["routes"].get(pin.name), "blocked": meas["blocked"], "ambiguous": bool(other),
                    "other": other, "other_mm": round(pin_distance(h, hs[x], m), 2) if other else None, "detail": text})
    return out


def _pins_and_caps(board: Board):
    """Per power net (or reset net, F22): its IC pins and its decoupling capacitors."""
    nets = board.nets()
    caps: dict[str, list[Footprint]] = {}
    for h in board.footprints:
        if _is_capacitor(h) and not h.not_decoupling:
            pv = next(p for p in h.pads if not is_ground(p.net))
            if pv.net and decoupling_net(pv.net, nets):
                caps.setdefault(pv.net, []).append(h)
    pins = {net: decoupling_pins(net, nets, None) for net in caps}
    return nets, pins, caps


def assign_decoupling(board: Board, fixed: dict | None = None) -> dict[str, str]:
    """Capacitor → "IC:pin", as a matching (F13): first every power pin gets one (the nearest free one), then the rest
    go to their nearest pin. It used to be "the nearest", capacitor by capacitor, and some pins got 3 or 4 and others
    none (a capacitor left the only pin it served). Those in `fixed` rule."""
    _, pins, caps = _pins_and_caps(board)
    out = dict(fixed or {})
    pairs = []
    for net, hs in caps.items():
        for h in hs:
            if h.ref in out:
                continue
            for ic, p in pins[net]:
                d = math.dist((p.x, p.y), (h.x, h.y))
                if d <= DECOUPLING_RADIUS:
                    pairs.append((d, h.ref, f"{ic.ref}:{p.number}"))
    pairs.sort()
    # 1) maximum matching pin ↔ capacitor (augmenting paths, trying the nearest first): the greedy version left a pin
    #    without any because its capacitor went to a pin that already had two
    served = set(out.values())
    adj: dict[str, list[tuple[float, str]]] = {}
    for d, c, k in pairs:
        if k not in served:
            adj.setdefault(k, []).append((d, c))
    cap_of: dict[str, str] = {}

    def augment(k: str, seen: set) -> bool:
        for _, c in adj[k]:
            if c in seen:
                continue
            seen.add(c)
            if c not in cap_of or augment(cap_of[c], seen):
                cap_of[c] = k
                return True
        return False

    for k in sorted(adj, key=lambda k: adj[k][0][0]):
        augment(k, set())
    dist = {(c, k): d for d, c, k in pairs}
    changed = True
    while changed:                      # swaps that shorten without leaving any pin without its own
        changed = False
        caps_list = list(cap_of)
        for i, a in enumerate(caps_list):
            for b in caps_list[i + 1:]:
                ka, kb = cap_of[a], cap_of[b]
                if (a, kb) in dist and (b, ka) in dist and dist[a, kb] + dist[b, ka] < dist[a, ka] + dist[b, kb] - 1e-9:
                    cap_of[a], cap_of[b] = kb, ka
                    changed = True
    out.update(cap_of)
    # 2) the rest, to their nearest pin
    for _, c, k in pairs:
        out.setdefault(c, k)
    return out


def pins_without_decoupling(board: Board, exempt=()) -> list[dict]:
    """Power pins (power_in or power_out in the schematic) of an IC without any capacitor of their net within
    DECOUPLING_RADIUS (F13). Only typed pins: a regulator's EN tied to VIN or a BAT54S do not ask for a capacitor.
    `exempt` ("U10:5", from `decoupling_exempt` in the rules): pins that do not need one according to their datasheet
    (OUT of a TPS2596 eFuse: its COUT is the module's load, at the connector).
    F22: also the reset pin whose capacitor is far away (38 mm away, next to the buffer driving it)."""
    nets, pins, caps = _pins_and_caps(board)
    exempt = set(exempt)
    out = []
    for net, lst in pins.items():
        reset = reset_pin(net, nets) is not None
        for ic, p in lst:
            if f"{ic.ref}:{p.number}" in exempt:
                continue
            if (reset or p.pin_type in ("power_in", "power_out")) and \
                    not any(math.dist((p.x, p.y), (c.x, c.y)) <= DECOUPLING_RADIUS for c in caps[net]):
                out.append({"ic": ic.ref, "pin": p.number, "net": net})
    return out


# ------------------------------------------------------------------ the order of the tracks leaving a side (F44)

FAN_RADIUS = DECOUPLING_RADIUS   # mm: a part on a pin's net this close to the pin is where that pin's track goes
FAN_BEHIND = 135.0               # degrees round the IC from a side's normal: a target farther round does not count
FAN_NEIGHBOURS = 90.0            # degrees round the IC: two pins farther apart than this do not compete (round a corner, yes)


def is_fanned(h: Footprint) -> bool:
    """An IC whose pins leave by its sides (F44)."""
    return len(h.pads) >= 5 and not is_passive(h) and not is_connector(h) and not is_resistor_array(h)


def wrap(a):
    """Degrees to (-180, 180] (also numpy arrays)."""
    return (a + 180.0) % 360.0 - 180.0


FAN_EDGE = 0.3                   # mm: a square pad this close to the outermost pads, along an axis of its IC, is on that side


def fan_pins(ic: Footprint) -> dict[str, tuple[float, float, float, float]]:
    """F44: pin number → (normal of its side in degrees on screen, angle of the pin round the centre of the IC's pads,
    centre x, centre y). The side is where the long axis of its pad points away from the centre. A
    square pad (the corner pins of a QFN are custom pads, of which only the square anchor is read; a ball) is on the side
    whose outermost pads it is at, if it is (FAN_EDGE): the exposed pad and the inner balls have none."""
    xs, ys = [p.x for p in ic.pads], [p.y for p in ic.pads]
    cx, cy = (min(xs) + max(xs)) / 2, (min(ys) + max(ys)) / 2
    f = (-ic.angle) % 90.0                       # the IC's axes on screen (KiCad turns counterclockwise, y down)
    c, s = math.cos(math.radians(ic.angle)), math.sin(math.radians(ic.angle))
    local = {p.number: ((p.x - cx) * c - (p.y - cy) * s, (p.x - cx) * s + (p.y - cy) * c) for p in ic.pads}
    lx = [v[0] for v in local.values()]
    ly = [v[1] for v in local.values()]
    edges = ((max(lx), 0, 1, -ic.angle), (-min(lx), 0, -1, 180.0 - ic.angle),       # (outermost, axis, sign, normal)
             (max(ly), 1, 1, 90.0 - ic.angle), (-min(ly), 1, -1, 270.0 - ic.angle))
    out = {}
    for p in ic.pads:
        if not p.net or is_ground(p.net):
            continue
        if abs(p.width - p.height) > 1e-6 and p.shape != "custom":
            t = math.radians(p.angle)
            ux, uy = (math.cos(t), -math.sin(t)) if p.width > p.height else (math.sin(t), math.cos(t))
            if ux * (p.x - cx) + uy * (p.y - cy) < 0:
                ux, uy = -ux, -uy
            a = math.degrees(math.atan2(uy, ux))
            n = (f + 90.0 * round((a - f) / 90.0)) % 360.0
        else:
            gap, n = min((far - sign * local[p.number][axis], normal % 360.0) for far, axis, sign, normal in edges)
            if gap > FAN_EDGE:
                continue
        out[p.number] = (n, math.degrees(math.atan2(p.y - cy, p.x - cx)), cx, cy)
    return out


def rim_pads(ic: Footprint) -> list[Pad]:
    """F49: the pads of `ic` on its outermost rows along one of its axes (FAN_EDGE), its pins on the rim: not the
    exposed pad nor the inner balls."""
    xs, ys = [p.x for p in ic.pads], [p.y for p in ic.pads]
    cx, cy = (min(xs) + max(xs)) / 2, (min(ys) + max(ys)) / 2
    c, s = math.cos(math.radians(ic.angle)), math.sin(math.radians(ic.angle))
    loc = [((p.x - cx) * c - (p.y - cy) * s, (p.x - cx) * s + (p.y - cy) * c) for p in ic.pads]
    lx, ly = [u for u, _ in loc], [v for _, v in loc]
    return [p for p, (u, v) in zip(ic.pads, loc)
            if min(max(lx) - u, u - min(lx), max(ly) - v, v - min(ly)) <= FAN_EDGE]


def fan_through(ic: Footprint, nets, extra: Footprint | None = None) -> dict[str, bool]:
    """F44: per net of `ic`, whether its tracks go on past the small parts (≤ 4 pads) hanging from the IC: the net, or
    the far pad of one of those parts, reaches something else (a rail to its source, an RF line through its series
    inductor). A track that ends at its part can go round another one's part; one that goes on cannot. `extra`: a part
    not in `nets` yet (the one being placed)."""
    mine = {p.net for p in ic.pads if p.net and not is_ground(p.net)}
    hang = {h.ref: h for net in mine for h, _ in nets.get(net, []) if h is not ic and len(h.pads) <= 4}
    if extra is not None and len(extra.pads) <= 4 and any(q.net in mine for q in extra.pads):
        hang[extra.ref] = extra

    @lru_cache(maxsize=None)                         # (F81: the same rail, asked for each of its capacitors)
    def beyond(net: str) -> bool:
        return any(h is not ic and h.ref not in hang for h, _ in nets.get(net, []))

    out = {net: beyond(net) for net in mine}
    for h in hang.values():
        on = {q.net for q in h.pads}
        far = [n for n in on if n and n not in mine and not is_ground(n)]
        for net in on & mine:
            out[net] = out[net] or any(map(beyond, far))
    return out


class Track(NamedTuple):
    """F44: a track from a pin of an IC to a part next to it."""
    normal: float       # of the pin's side, degrees on screen
    pin: str
    net: str
    a: float            # angle of the pin round the centre of the IC's pads
    t: float            # angle of the target pad
    goes_on: bool       # `fan_through`
    target: str         # "ref:pad"
    px: float
    py: float
    tx: float
    ty: float


def fan_tracks(ic: Footprint, nets, assigned: dict | None = None, skip=()) -> list[Track]:
    """F44: the tracks leaving `ic`: from a pin to each part of at most 4 pads on its net within FAN_RADIUS (not to the
    capacitor another pin owns, by `assigned`).
    F50: not the longer track of a ferrite between two pins of `ic` (`via_pads`): it leaves by a via."""
    assigned = assigned or {}
    through = fan_through(ic, nets)
    vias = via_pads(ic, nets)
    out = []
    for num, (n, a, cx, cy) in fan_pins(ic).items():
        p = next(q for q in ic.pads if q.number == num)
        for h, q in nets.get(p.net, []):
            if h is ic or len(h.pads) > 4 or h.ref in skip:
                continue
            if (k := assigned.get(h.ref)) and k != f"{ic.ref}:{num}":
                continue
            if (h.ref, q.number) in vias or math.dist((q.x, q.y), (p.x, p.y)) > FAN_RADIUS:
                continue
            t = math.degrees(math.atan2(q.y - cy, q.x - cx))
            if abs(wrap(t - n)) <= FAN_BEHIND:
                out.append(Track(n, num, p.net, a, t, through.get(p.net, False), f"{h.ref}:{q.number}", p.x, p.y,
                                 q.x, q.y))
    return out


def own_nets(ic: Footprint, nets) -> set[str]:
    """F50: the nets of `ic` with nothing on them but `ic` and two-pad parts: the output of its own DC/DC, its own
    filtered inputs; not a rail."""
    return {p.net for p in ic.pads if p.net and not is_ground(p.net)
            and all(hh is ic or is_passive(hh) for hh, _ in nets.get(p.net, []))}


def is_bridge(h: Footprint, ic: Footprint, nets, own: set[str] | None = None) -> bool:
    """F50: `h` is the ferrite of a supply filter of `ic` (`filter_feed`) between two nets of its own (`own_nets`):
    from the output of its DC/DC to the input it filters, often on the other side of the IC."""
    own = own_nets(ic, nets) if own is None else own
    return (len(h.pads) == 2 and all(q.net in own for q in h.pads) and h.pads[0].net != h.pads[1].net
            and (ff := filter_feed(h, nets)) is not None and ff[0].ref == ic.ref)


def via_pads(ic: Footprint, nets) -> set[tuple[str, str]]:
    """F50: (ref, pad) of the ferrites between two pins of `ic` (`is_bridge`) whose track to `ic` is the longer one:
    it leaves by a via, a supply on an inner layer, and crosses nothing leaving the IC, near or far. One of the two
    goes round the IC wherever the ferrite is. Counted round it on one layer, past every part of the pins between, on
    a private board it was 10 of the radio's 15 crossings, and the placer moved a decoupling capacitor from 0.95 to
    2.2 mm of its pin to dodge it; within FAN_RADIUS it counted and beyond it did not, and the placer had moved two
    ferrites just out of it. Not from a rail with other ICs on it (the VDD pins of a microcontroller and the ferrite
    of its VDDA): the rail reaches it anywhere."""
    own = own_nets(ic, nets)
    out = set()
    for h in {hh.ref: hh for net in own for hh, _ in nets.get(net, []) if hh is not ic}.values():
        if is_bridge(h, ic, nets, own):
            (a, da), (b, db) = ((q.number, min(math.dist((q.x, q.y), (p.x, p.y)) for p in ic.pads if p.net == q.net))
                                for q in h.pads)
            if da != db:
                out.add((h.ref, a if da > db else b))
    return out


def _turn(ax, ay, bx, by, cx, cy):
    return (bx - ax) * (cy - ay) - (by - ay) * (cx - ax)


def segments_cross(ax, ay, bx, by, cx, cy, dx, dy):
    """Segments a-b and c-d cross (strictly; also with numpy arrays)."""
    return ((_turn(ax, ay, bx, by, cx, cy) * _turn(ax, ay, bx, by, dx, dy) < 0)
            & (_turn(cx, cy, dx, dy, ax, ay) * _turn(cx, cy, dx, dy, bx, by) < 0))


def out_of_order(a1: float, t1, a2: float, t2):
    """The targets, round the IC, are not in the order of their pins (angles from the direction between the two pins,
    so that a corner does not wrap them; `t1` may be an array)."""
    r = a1 + wrap(a2 - a1) / 2
    return (wrap(a1 - r) - wrap(a2 - r)) * (wrap(t1 - r) - wrap(t2 - r)) < 0


def crossing(t1: Track, t2: Track) -> bool:
    """Two tracks of neighbouring pins cross: if one goes on past its part (a rail to its source, an RF line), when
    their targets are not in the order of their pins; if both end at their parts, when their straight stretches cross
    (a target beyond another one is reached going round it, and the local routing already measures that detour)."""
    if t1.net == t2.net or abs(wrap(t1.a - t2.a)) > FAN_NEIGHBOURS:
        return False
    if t1.goes_on or t2.goes_on:
        return bool(out_of_order(t1.a, t1.t, t2.a, t2.t))
    return bool(segments_cross(t1.px, t1.py, t1.tx, t1.ty, t2.px, t2.py, t2.tx, t2.ty))


def fanout_crossings(board: Board, assigned: dict | None = None) -> list[dict]:
    """F44: pairs of tracks that cross as they leave an IC, each to a part next to its pin (a private board: the input
    capacitor of pin 21 on the right of a QFN, its rail going on to its source, and the inductor and capacitors of pins
    22-24 below it: three crossings in the loop of its DC/DC). An approximation: no obstacles, one layer."""
    nets = board.nets()
    assigned = assign_decoupling(board, assigned)
    out = []
    for ic in board.footprints:
        if not is_fanned(ic):
            continue
        tr = fan_tracks(ic, nets, assigned)
        for i, t1 in enumerate(tr):
            for t2 in tr[i + 1:]:
                if crossing(t1, t2):
                    out.append({"ic": ic.ref, "a": f"{ic.ref}:{t1.pin} → {t1.target}",
                                "b": f"{ic.ref}:{t2.pin} → {t2.target}"})
    return out


# ------------------------------------------------------------------ whom each capacitor belongs to (F19)

BULK_THRESHOLD = 1e-6      # F: from here on a capacitor is bulk (regulator input/output, reservoir)
SCHEMATIC_MARGIN = 1.5     # the schematic's owner holds if the next candidate is at least this much farther away


def farads(v: str) -> float:
    """A capacitor's value in farads: "100n", "2.2uF", "10µ 10V", or with the letter as the decimal point (IEC 60062:
    "2u2", "1p5"; F42: they were read as 2 µF and 1 pF). inf if it is not a value ("DNP", a part number)."""
    m = re.match(r"\s*([\d.]+)\s*([pnuµm]?)(\d*)", v.replace(",", "."))
    if not m:
        return math.inf
    return _rkm(m.group(1), m.group(3)) * {"p": 1e-12, "n": 1e-9, "u": 1e-6, "µ": 1e-6, "m": 1e-3, "": 1.0}[m.group(2)]


def _rkm(whole: str, decimals: str) -> float:
    """F42: "4n3" = 4.3 n (the multiplier letter as the decimal point)."""
    return float(f"{whole}.{decimals}" if decimals and "." not in whole else whole)


def is_bulk(h: Footprint) -> bool:
    return farads(h.value) >= BULK_THRESHOLD


def _is_inductor(h: Footprint) -> bool:
    return h.ref[:1] == "L" and h.ref[1:2].isdigit() and len(h.pads) == 2


def _switch_node(net: str, nets) -> bool:
    """A net that is neither power nor ground and joins an inductor with an IC pin: a converter's SW."""
    return bool(net) and not is_ground(net) and not _is_power_net(net, nets) and \
        any(hh.size >= 3 and not is_connector(hh) for hh, _ in nets.get(net, []))


def switched_outputs(net: str, nets) -> list[tuple[Footprint, Pad]]:
    """Inductor pads on `net` whose other pad is an IC's switch node: a buck's output (F19: the inductor behind the
    buck's SW). That is where its output capacitors go, even though it is not an IC pin.
    F86: also when the switch node looks like a supply, by the type of the pin (SW as power_out) or by its name (5V_SW):
    there, the mark of the inductor tells (`mark_switch`). Not if the converter feeds its own IC (a supply pin of it on
    `net`, not a tap): the load is inside, and the capacitors go at its pins (F55)."""
    out = []
    members = nets.get(net, [])
    for hh, p in members:
        if _is_inductor(hh) and rf_choke(hh, nets) is None:
            other = hh.pads[1] if hh.pads[0] is p else hh.pads[0]
            if other.net != net and (_switch_node(other.net, nets) or _output_pad(hh, p) and not any(
                    x.ref == hh.loop[0] and q.pin_type in ("power_in", "power_out") and q.number not in x.taps
                    for x, q in members)):
                out.append((hh, p))
    return out


def _output_pad(h: Footprint, p: Pad) -> bool:
    """F86: is `p` the pad of a converter's inductor away from its switch node (`mark_switch`)?"""
    return bool(h.loop and h.switch_pads) and p.number not in h.switch_pads


def converter_output(net: str, nets) -> bool:
    """F86: `net` is the output of a converter, whatever its name: the pad of its inductor away from the switch node.
    Named after the part (U4_VOUT, on to the rail through a 0 Ω), it did not count as a supply, and its output
    capacitors were placed last, as plain parts. Only the placer asks: `measure` and `orient` see it as before."""
    return any(_output_pad(hh, p) for hh, p in nets.get(net, []))


def is_switcher(h: Footprint, nets) -> bool:
    """Switching converter: one of its pins goes to an inductor whose other pad is a power net (a TPS563201: VIN is
    power_in and SW output, so `is_source` does not see it)."""
    if h.size < 3 or is_connector(h):
        return False
    for p in h.pads:
        if _switch_node(p.net, nets):
            for hh, q in nets.get(p.net, []):
                if _is_inductor(hh) and rf_choke(hh, nets) is None:
                    other = hh.pads[1] if hh.pads[0] is q else hh.pads[0]
                    if other.net and _is_power_net(other.net, nets):
                        return True
    return False


# ------------------------------------------------------------------ the switch node of a converter (F47)

SWITCH_HENRIES = 0.2e-6    # H: below this an inductor is an RF part (in series or a choke), not a converter's


def switch_pin(h: Footprint, p: Pad, nets) -> tuple[Footprint, Pad] | None:
    """F47: the IC pin that drives pad `p` of inductor `h`, if that pad is on a converter's switch node (the nearest
    one if several drive it). A switch node joins an IC pin with a power inductor and has no capacitor to ground: the
    output side has its capacitors, and an LC filter on a supply has them on both sides. The pin may be power_out in
    the symbol (DX_OUT of a GNSS chip, DCC of a radio SoC): those nets were taken for supplies, and the inductor was
    placed like any part, its switch pad 3.9 mm from the pin.
    While placing, `nets` holds only what is placed: the capacitors of the output side may not be there yet, and the
    output would look like a second switch node. Then which pads are on one comes from `h.switch_pads`, decided on the
    whole board (`mark_switch`)."""
    if not _is_inductor(h) or not p.net or is_ground(p.net):
        return None
    if h.switch_pads is not None and p.number not in h.switch_pads:
        return None
    members = nets.get(p.net, [])
    if h.switch_pads is None:
        v = henries(h.value)
        if v is not None and v < SWITCH_HENRIES or at_rf_pin(h, nets):         # F96: a matching or a feed inductor
            return None
        if any(_is_capacitor(hh) and any(is_ground(q.net) for q in hh.pads) for hh, _ in members):
            return None
    pins = [(hh, q) for hh, q in members if hh.ref != h.ref and hh.size >= 3 and not is_connector(hh)
            and q.pin_type != "power_in"]
    if not pins or (h.switch_pads is None and rf_choke(h, nets) is not None):
        return None
    return min(pins, key=lambda t: math.dist((t[1].x, t[1].y), (p.x, p.y)))


def mark_switch(board: Board) -> Board:
    """F47: each inductor learns, from the whole board, which of its pads are on a switch node (`switch_pin` then
    needs only the pins of the partial boards the placer works with).
    F49: and its converter: the inductor, the IC's ground pin nearest the switch pin (`loop`: PVSS1 of a PMIC, PGND
    or GND of a buck); the IC, its input pin with that ground pin and the switch pin (`returns`) and its power_out pins
    on the inductor's output when that output goes on to other ICs (`taps`). A ground pin on the rim (`rim_pads`): the
    exposed pad under a QFN is reached through vias, not by the capacitor's pad, and with it as the target the input
    capacitor of a GNSS chip took the side of another pin's (a private board). No ground pin on the rim, no
    converter marks.
    F96: and whether it is at a radio's pin (`at_rf_pin`), an RF choke (`may_choke`), that of an active antenna (`bias`)
    or the filter of a supply pin (`filters`). First, the supplies that an IC makes for its own radio (`_mark_rf_supplies`)."""
    board = _mark_rf_supplies(board)
    nets = board.nets()
    out = {h.ref: h for h in board.footprints}
    for h in board.footprints:
        if not _is_inductor(h) or h.switch_pads is not None:
            continue
        h = out[h.ref] = replace(h, at_rf_pin=at_rf_pin(h, nets), may_choke=rf_choke(h, nets) is not None,
                                 bias=_antenna_bias(h, nets))
        if is_ferrite(h):                       # F86: a bead on a supply is no converter, even with L as its reference
            out[h.ref] = replace(h, switch_pads=())
            continue
        sws = [(p, s) for p in h.pads if (s := switch_pin(h, p, nets)) is not None]
        out[h.ref] = replace(h, switch_pads=tuple(p.number for p, _ in sws), filters=None if sws else _supply_filter(h, nets))
        if not sws:
            continue
        ic0, q = min((s for _, s in sws), key=lambda s: s[0].ref)
        ic = out[ic0.ref]
        near = lambda x: math.dist((x.x, x.y), (q.x, q.y))
        gnd = min((x for x in rim_pads(ic) if is_ground(x.net)), key=near, default=None)
        if gnd is None:
            continue
        own = {p.net for p in h.pads}
        ins = min((x for x in ic.pads if x.pin_type == "power_in" and x.net and not is_ground(x.net)
                   and x.net not in own), key=near, default=None)
        # a tap only if the output goes on to other ICs: the DC/DC of a radio SoC feeds its own DECD, the load is
        # inside and its capacitor goes at that pin (Nordic)
        outs = {p.net for p in h.pads if p.number not in out[h.ref].switch_pads
                and any(hh.ref != ic.ref and hh.size >= 3 and not is_connector(hh) for hh, _ in nets.get(p.net, []))}
        taps = tuple(x.number for x in ic.pads if x.pin_type == "power_out" and x.net in outs)
        out[h.ref] = replace(out[h.ref], loop=(ic.ref, gnd.number))
        ret = ((ins.number, gnd.number, q.number),) if ins is not None else ()
        out[ic.ref] = replace(ic, taps=tuple(dict.fromkeys(ic.taps + taps)),
                              returns=tuple(dict.fromkeys(ic.returns + ret)))
    return board.changed(out)


def _mark_rf_supplies(board: Board) -> Board:
    """F96: an IC's regulator for its own radio (VR_PA of the LR20xx, that feeds its RFO pins through their chokes) is a
    supply, whatever the symbol calls the pin. In one it is a power output and in another, of the same family, a plain
    output: there the chokes were no chokes, each RF output had two ways on, and its matching network was no network
    (`rf_chains`): a private board. The net is ground for RF (`_rf_grounded`) and holds nothing but pins of that IC,
    capacitors to ground and inductors below RF_SELF_FEED_MAX to other pins of the IC, that are no supply themselves
    (the other way round, an amplifier's VCC1 fed from +5V through 3.3 nH, makes nothing)."""
    nets = board.nets()
    pins: set[tuple[str, str]] = set()
    for net in {p.net for h in board.footprints if _is_inductor(h) for p in h.pads}:
        if not net or is_ground(net) or _is_power_net(net, nets) or not _rf_grounded(net, nets):
            continue
        own, chokes = {}, []
        for h, p in nets[net]:
            if _is_capacitor(h) and any(is_ground(q.net) for q in h.pads):
                continue
            if _is_inductor(h):
                chokes.append(h)
            elif h.size >= 3 and not is_connector(h):
                own[h.ref, p.number] = h
            else:
                break
        else:
            ics = {h.ref: h for h in own.values()}
            fed = {q.net for h in ics.values() for q in h.pads
                   if q.net and not _is_power_net(q.net, nets) and not _rf_grounded(q.net, nets)}
            if len(ics) == 1 and all((v := rf_henries(h, nets)) is not None and v < RF_SELF_FEED_MAX
                                     and {q.net for q in h.pads} - {net} <= fed for h in chokes):
                pins |= set(own)
    if not pins:
        return board
    refs = {r for r, _ in pins}
    return replace(board, footprints=[
        replace(h, pads=[replace(p, pin_type="power_out") if (h.ref, p.number) in pins else p for p in h.pads])
        if h.ref in refs else h for h in board.footprints])


def switch_nodes(board: Board) -> list[dict]:
    """F47: each converter's switch node, pin → inductor pad, with the gap between their copper in mm (what the
    datasheets ask to keep as short as possible). Not those of an IC not placed yet (F95)."""
    nets, off = board.nets(), off_board(board)
    out = []
    for h in board.footprints:
        for p in h.pads:
            if (sw := switch_pin(h, p, nets)) is not None and sw[0].ref not in off:
                ic, q = sw
                out.append({"ic": ic.ref, "pin": q.number, "inductor": h.ref, "pad": p.number,
                            "mm": round(p.polygon().distance(q.polygon()), 2)})
    return sorted(out, key=lambda d: (d["ic"], d["inductor"], d["pad"]))


# ------------------------------------------------------------------ a converter's loops (F49)

def tap_outputs(net: str, nets) -> list[tuple[Footprint, Pad]]:
    """F49: the output pad of each inductor whose IC senses that output at a pin (a tap, `Footprint.taps`: VOUT1 of
    the nPM1300). The output capacitors go there, where the current is, not at the tap: in the reference layout VOUT2
    gets a track on the bottom layer and C8 sits at L2, in the opposite corner."""
    members = nets.get(net, [])
    tapped = {hh.ref for hh, q in members if q.number in hh.taps}
    return [(hh, p) for hh, p in members if _is_inductor(hh) and hh.loop and hh.loop[0] in tapped
            and hh.switch_pads and p.number not in hh.switch_pads]


def loop_return(board: Board, h: Footprint, pin: str | None, bound: bool = False) -> tuple[Footprint, Pad, str] | None:
    """F49: where the ground pad of capacitor `h`, decoupling `pin` ("U1:4"), closes a converter's loop: at the input
    pin of a converter (its hot loop: the switched current flows input capacitor → high-side switch → … → its ground
    pad) or at the output of its inductor, the converter's ground pad. → (IC, ground pad, "input" | "output") or None.
    Two converters on the same input pin (the two bucks of a PMIC on PVDD): the one `h.loop` names (place binds one
    capacitor to each, `_hot_loops`) or, if none, the nearest to its ground pad; with `bound`, then None."""
    if pin is None or not _is_capacitor(h) or is_ground(h.pads[0].net) == is_ground(h.pads[1].net):
        return None
    r, _, n = pin.partition(":")
    hs = board.by_ref()
    x = hs.get(r)
    if x is None:
        return None
    if _is_inductor(x):
        if not x.loop or not x.switch_pads or n in x.switch_pads:
            return None
        key, kind = x.loop, "output"
    else:
        pads = list(dict.fromkeys(g for i, g, _ in x.returns if i == n))
        if not pads:
            return None
        if h.loop is not None and h.loop[0] == r and h.loop[1] in pads:
            key = h.loop
        elif len(pads) == 1:
            key = (r, pads[0])
        elif bound:
            return None
        else:
            gp = next(p for p in h.pads if is_ground(p.net))
            key = (r, min(pads, key=lambda g: min(math.dist((q.x, q.y), (gp.x, gp.y)) for q in x.pads if q.number == g)))
        kind = "input"
    ic = hs.get(key[0])
    pad = next((q for q in ic.pads if q.number == key[1]), None) if ic else None
    return (ic, pad, kind) if pad is not None else None


def converter_loops(board: Board) -> list[dict]:
    """F49: each converter's two loops, measured at the ground: from the ground pad of its input capacitor and of its
    output one (the nearest to the input pin and to the inductor's output, within DECOUPLING_RADIUS) to the IC's ground
    pad nearest its switch pin. The input loop carries the switched current (TI, Nordic: as short as possible, the
    capacitor's ground right at PGND/PVSS); converters sharing an input pin get one capacitor each.
    → [{ic, pin (switch), inductor, ground, input, input_mm, output, output_mm}]: mm between copper, None if none. Not
    those of an IC not placed yet (F95)."""
    nets, off = board.nets(), off_board(board)
    hs = board.by_ref()
    caps = [c for c in board.footprints if _is_capacitor(c) and is_ground(c.pads[0].net) != is_ground(c.pads[1].net)]

    def near(net, at, g, taken=()):
        best = None
        for c in caps:
            pv = next(p for p in c.pads if not is_ground(p.net))
            if pv.net != net or c.ref in taken or math.dist((c.x, c.y), at) > DECOUPLING_RADIUS:
                continue
            gp = next(p for p in c.pads if is_ground(p.net))
            mm = round(gp.polygon().distance(g.polygon()), 2)
            if best is None or (mm, c.ref) < best:
                best = (mm, c.ref)
        return best

    out, used = [], {}
    for h in sorted((h for h in board.footprints if _is_inductor(h) and h.loop and h.switch_pads),
                    key=lambda h: h.ref):
        ic = hs.get(h.loop[0])
        g = next((q for q in ic.pads if q.number == h.loop[1]), None) if ic else None
        sw = switch_pin(h, next(p for p in h.pads if p.number == h.switch_pads[0]), nets)
        if g is None or sw is None or ic.ref in off:
            continue
        ins = [i for i, gg, s in ic.returns if gg == g.number and s == sw[1].number] \
            or [i for i, gg, _ in ic.returns if gg == g.number]
        pin = next((q for q in ic.pads if ins and q.number == ins[0]), None)
        inp = near(pin.net, (pin.x, pin.y), g, used.get((ic.ref, pin.number), ())) if pin is not None else None
        if inp is not None:
            used.setdefault((ic.ref, pin.number), set()).add(inp[1])
        o = next((p for p in h.pads if p.number not in h.switch_pads), None)
        outp = near(o.net, (o.x, o.y), g) if o is not None and o.net else None
        out.append({"ic": ic.ref, "pin": sw[1].number, "inductor": h.ref, "ground": g.number,
                    "input": inp[1] if inp else None, "input_mm": inp[0] if inp else None,
                    "output": outp[1] if outp else None, "output_mm": outp[0] if outp else None})
    return out


# ------------------------------------------------------------------ the RF choke (M5)

RF_CHOKE_MAX = 1e-6        # H: below this, an inductor from a supply to an RF line is a choke; a buck's is µH


def henries(v: str) -> float | None:
    """An inductor's value in henries: "43nH", "47n", "0.047 µH", "3R3" or "R047" (µH, as printed on inductors), or
    with the letter as the decimal point: "4n3", "2u2" (F42: None, so L432 of a private board, 4.3 nH in series
    between a SAW filter and the GNSS input, was no RF part). None if it is not a value (a part number), but for the
    series of RF inductors, that have it in theirs (F96): LQP03HQ2N4B02D is 2.4 nH."""
    s = v.strip().replace(",", ".").replace("µ", "u").replace("μ", "u")
    if m := _RF_SERIES.match(s):
        return float(m.group(1) + "." + (m.group(2) or "0")) * 1e-9 if m.group(1) else float(f"0.{m.group(3)}") * 1e-6
    if m := re.fullmatch(r"(\d*)R(\d*)(\s*uH?)?", s):
        return float(f"{m.group(1) or 0}.{m.group(2) or 0}") * 1e-6 if (m.group(1) or m.group(2)) else None
    m = re.match(r"(\d*\.?\d+)\s*([pnum])(\d*)H?\b", s)
    return _rkm(m.group(1), m.group(3)) * {"p": 1e-12, "n": 1e-9, "u": 1e-6, "m": 1e-3}[m.group(2)] if m else None


# F96: the part numbers of RF inductors, up to their value: 2N4 = 2.4 nH, 24N, R10 = 0.10 µH. Only of series known to
# be RF ones: anywhere else the N may be the ±30 % tolerance (SWPA5040S4R7NT is 4.7 µH; CDRH5D28RHPNP-100NC, 10 µH).
_RF_SERIES = re.compile(r"(?:LQ[PWG](?:\d\d|2[A-Z])[A-Z]{1,3}"                          # Murata
                        r"|M(?:LG|LK|HQ)\d{4}[A-Z]{1,2}"                                 # TDK
                        r"|SD[CW]L\d{4}[A-Z]{1,2}"                                       # Sunlord
                        r"|HKQ?\d{4}[A-Z]?"                                             # Taiyo Yuden
                        r"|\d{4}(?:CS|HP|HPH|DC|DF|HQ|CT)-)"                             # Coilcraft
                        r"(?:(\d{1,3})N(\d?)|R(\d\d))(?=[A-Z])")
_RF_PIN = re.compile(r"(RF(I|O|IO|IN|OUT|P|N)?|ANT|LNA|LNAIN)\d?(?![A-Z0-9])", re.I)


def is_rf_pin(p: Pad) -> bool:
    """F96: a radio's pin, by its name in the symbol: RFI_LF, RFO_HF, RFIN, RF_IN, ANT."""
    return _RF_PIN.match(p.function) is not None


def rf_henries(h: Footprint, nets) -> float | None:
    """F96: the value of inductor `h` for telling an RF one: as written (`henries`) or, if it does not say, 0 when it
    is at a radio's pin: whatever its value, it is no converter's."""
    v = henries(h.value)
    return 0.0 if v is None and at_rf_pin(h, nets) else v


def at_rf_pin(h: Footprint, nets) -> bool:
    """F96: has inductor `h` a pad on the net of a radio's pin (`is_rf_pin`)? Decided on the whole board
    (`mark_switch`)."""
    if h.at_rf_pin is not None:
        return h.at_rf_pin
    return any(is_rf_pin(q) for p in h.pads if p.net and not is_ground(p.net) for hh, q in nets.get(p.net, [])
               if hh.size >= 3 and not is_connector(hh))


def rf_choke(h: Footprint, nets) -> tuple[Footprint, Pad, Pad] | None:
    """An RF choke (M5, the bias-tee of an RF amplifier): an inductor below RF_CHOKE_MAX from a supply to the pin of
    one IC. → (the IC, its pin, the choke's supply pad). 4ch-RF-FE: L3 (43 nH) feeds U11:3, the output of an ADL5611,
    from +5V_CH0. Not a buck: its inductor is µH, its output goes back to its IC (VOS or FB), and a capacitor goes
    from the switch node to another pin of the IC (bootstrap). Only by what is there: while placing, the DC block of
    the line may not be placed yet. Nor the capacitor that says it is none: that comes from `h.may_choke`, decided on
    the whole board (F96: on a private board, the 6.8 nH of an amplifier's VCC2, with 1 pF to ground, was a choke until
    that 1 pF was placed, and took the 68 pF of the amplifier's supply pin, 5.4 mm from it). Fed from a supply pin of
    the same IC, only below RF_SELF_FEED_MAX (M9). Or the one that feeds an active antenna (`_antenna_bias`)."""
    if h.may_choke is False or not _is_inductor(h) or (v := rf_henries(h, nets)) is None or v >= RF_CHOKE_MAX:
        return None
    if n := _bias_pad(h, nets):
        cold = next(p for p in h.pads if p.number == n)
        on = [(x, q) for x, q in nets.get(next(p.net for p in h.pads if p is not cold), []) if x.ref != h.ref]
        return next(((x, q, cold) for x, q in sorted(on, key=lambda t: is_connector(t[0]))
                     if _is_ic(x) or is_antenna_connector(x)), None)
    a, b = h.pads
    for line, cold in ((a, b), (b, a)):
        if not (cold.net and _is_power_net(cold.net, nets)) or not line.net or is_ground(line.net) \
                or _is_power_net(line.net, nets):
            continue
        members = nets.get(line.net, [])
        ics = [(hh, q) for hh, q in members if hh.size >= 3 and not is_connector(hh) and not is_resistor_array(hh)]
        if len({hh.ref for hh, _ in ics}) != 1:          # one IC, even with two pins on the line (RFO_LF1/2 of the LR2012)
            continue
        ic = ics[0][0]
        own = {q.net for q in ic.pads if q.net}
        if (cold.net in own and v >= RF_SELF_FEED_MAX) or \
                any(_is_capacitor(c) and ({x.net for x in c.pads} - {line.net}) & own for c, _ in members):
            continue
        return ic, ics[0][1], cold
    return None


def _antenna_bias(h: Footprint, nets) -> str:
    """F96: does inductor `h` feed an active antenna, on the line of its connector? → its supply pad, or "". The supply may
    come through a small resistor or a ferrite (two boards: VCC_RF of a GNSS module, 33 Ω, 47 nH and the U.FL). It hangs
    off the line as any RF choke, and its capacitors go to its supply pad; there is no IC on that line, past the
    capacitor that blocks the DC. It went to its place only when it was taken for a converter's (or the connector for an
    IC): known for what they are, the inductor ended 5.8 mm from there, and its 100 nF, 11 mm on a private board."""
    if len(h.pads) != 2 or not _is_inductor(h) or (v := rf_henries(h, nets)) is None or v >= RF_CHOKE_MAX:
        return ""
    for line, cold in (h.pads, h.pads[::-1]):
        if not line.net or line.net == cold.net or is_ground(line.net) or _is_power_net(line.net, nets) \
                or _rf_grounded(line.net, nets):
            continue
        on = [x for x, _ in nets.get(line.net, [])]
        ics = {x.ref for x in on if _is_ic(x)}
        if not any(is_antenna_connector(x) for x in on) or len(ics) > 1 or ics and _is_power_net(cold.net, nets):
            continue                                                        # (the last one, as M5 says: `rf_choke`)
        if _feeds_bias(cold.net, h, nets):
            return cold.number
    return ""


def _bias_pad(h: Footprint, nets) -> str:
    """F96: `_antenna_bias`, as decided on the whole board (`mark_switch`)."""
    return h.bias if h.bias is not None else _antenna_bias(h, nets)


def _feeds_bias(net: str, h: Footprint, nets) -> bool:
    """F96: `net` is a supply, or holds only capacitors to ground and a resistor up to FILTER_R_MAX (0 Ω too) or a ferrite
    from one, known also by the name of a pin on it (VCC_RF, in a symbol without pin types)."""
    if not net or is_ground(net):
        return False
    if _is_power_net(net, nets):
        return True
    rest = [x for x, _ in nets.get(net, []) if x.ref != h.ref
            and not (_is_capacitor(x) and any(is_ground(q.net) for q in x.pads))]
    if len(rest) != 1 or len((r := rest[0]).pads) != 2:
        return False
    if not is_ferrite(r) and not (r.ref[:1] == "R" and (o := ohms(r.value)) is not None and o <= FILTER_R_MAX):
        return False
    far = next((p.net for p in r.pads if p.net != net), "")
    return bool(far) and not is_ground(far) and (_is_power_net(far, nets) or any(
        is_power(q.function) and not is_ground(q.function) for x, q in nets.get(far, []) if _is_ic(x)))


def is_ferrite(h: Footprint) -> bool:
    """A ferrite bead: FB1, or an impedance at a frequency as its value ("600R@100MHz", "120Ω @ 100 MHz"), or the part
    number of a series of beads (F86: L1, a BLM21PG121SN)."""
    return len(h.pads) == 2 and ((h.ref[:2] == "FB" and h.ref[2:3].isdigit()) or _BEADS.match(h.value) is not None
                                 or re.search(r"\d\s*(R|Ω|ohm)\s*@", h.value, re.I) is not None)


_BEADS = re.compile(r"\s*(IND\d{4}_[A-Z]+_)?"                                   # (a library's name before it)
                    r"(BLM\d|MPZ\d|MMZ\d|FBM[HJ]\d|CBW\d|742792\d)", re.I)    # Murata, TDK (two), Taiyo Yuden, FH, Würth


FILTER_R_MAX = 100.0       # Ω: up to this, a resistor in series with a supply, feeding one IC's power pin, filters it (F56)


def ohms(v: str) -> float | None:
    """A resistor's value in ohms: "2R2", "10R", "200R 1%", "4k7", "1M", "47", "2.2Ω", "10 ohm", or with the name of a
    library before it (F80): "R0402_4K7_1%", "R_10k_0402". None if it is not a value (a part number, "DNP")."""
    s = v.strip().replace(",", ".").replace("Ω", "R").replace("ohms", "R").replace("ohm", "R")
    s = re.sub(r"^R(ES)?(0?\d{4}[_ -]+|[_ -]+(?=[R\d]))", "", s, flags=re.I)
    if m := re.match(r"(\d*\.?\d*)\s*([RkKM])(\d*)", s):
        if not (m.group(1) or m.group(3)):
            return None
        return _rkm(m.group(1) or "0", m.group(3)) * {"R": 1.0, "k": 1e3, "K": 1e3, "M": 1e6}[m.group(2)]
    m = re.match(r"(\d+\.?\d*)(?![\w.])", s)
    return float(m.group(1)) if m else None


def is_filter_resistor(h: Footprint) -> bool:
    """F56: a resistor that may filter a supply: above 0 Ω (a jumper filters nothing) and up to FILTER_R_MAX."""
    return (h.ref[:1] == "R" and h.ref[1:2].isdigit() and len(h.pads) == 2
            and (r := ohms(h.value)) is not None and 0 < r <= FILTER_R_MAX)


def _supply_filter(h: Footprint, nets) -> tuple[str, str, str] | None:
    """F96: an inductor below RF_CHOKE_MAX from a supply to the pin of one IC, with capacitors to ground there and nothing
    else: the filter of that pin, as a ferrite's (`filter_feed`), whatever type the symbol gives the pin. A private
    board: 3.3 nH and 1.5 nF at VCC1 of an RF amplifier, whose pins are all "passive". No RF choke (that capacitor says
    so), nor a converter's (its pin has its own criterion). → (its pad, the IC, the pin)"""
    if len(h.pads) != 2 or h.may_choke or h.at_rf_pin or (v := rf_henries(h, nets)) is None or v >= RF_CHOKE_MAX:
        return None
    for p, cold in (h.pads, h.pads[::-1]):
        if not (cold.net and _is_power_net(cold.net, nets)) or not p.net or is_ground(p.net) or _is_power_net(p.net, nets):
            continue
        members = [(x, q) for x, q in nets.get(p.net, []) if x.ref != h.ref]
        caps = [x for x, _ in members if _is_capacitor(x) and any(is_ground(y.net) for y in x.pads)]
        pins = [(x, q) for x, q in members if _is_ic(x)]
        if caps and pins and len({x.ref for x, _ in pins}) == 1 and len(caps) + len(pins) == len(members):
            x, q = min(pins, key=lambda t: (len(t[1].number), t[1].number))
            return p.number, x.ref, q.number
    return None


def filter_feed(h: Footprint, nets) -> tuple[Footprint, Pad, Pad] | None:
    """F51: a ferrite in series with a supply, feeding the power pins of one IC: the net of one of its pads holds only
    `power_in` pins of that IC and capacitors (the filter: the ferrite and the capacitors at the pin). → (the IC, its
    pin, that pad of the ferrite). Its place is at that pin, by the capacitors; the rail side goes wherever: like any
    other part, its pads pulled to their nets equally, and between the capacitors of VBAT and the 3.3 V rail any point
    of the line cost the same (a private board: the radio's ferrite went 16 mm from its pin). F56: so does a resistor
    of a supply filter (`is_filter_resistor`; on a private board the 2.2 Ω before the VBUS pin of a radio SoC and its
    4.7 µF stayed 34 mm away, by the PMIC on the other end of the line). F96: and an inductor of nH (`_supply_filter`,
    decided on the whole board)."""
    if h.filters is not None:
        p = next(q for q in h.pads if q.number == h.filters[0])
        return next(((x, q, p) for x, q in nets.get(p.net, []) if (x.ref, q.number) == h.filters[1:]), None)
    if not (is_ferrite(h) or is_filter_resistor(h)):
        return None
    for p in h.pads:
        if not p.net or is_ground(p.net) or any(not q.net or is_ground(q.net) for q in h.pads):
            return None
        members = [(hh, q) for hh, q in nets.get(p.net, []) if hh.ref != h.ref]
        ics = [(hh, q) for hh, q in members if q.pin_type == "power_in" and hh.size >= 3 and not is_connector(hh)]
        if ics and len({hh.ref for hh, _ in ics}) == 1 and all(_is_capacitor(hh) for hh, q in members if (hh, q) not in ics):
            hh, q = min(ics, key=lambda t: (len(t[1].number), t[1].number))     # pin 2 before pin 10
            return hh, q, p
    return None


RF_SELF_FEED_MAX = 100e-9  # H: below this, an inductor from an IC's own supply pin to its RF pin is a choke (M9: the
                           # LR2012's PA regulator, VR_PA, feeds RFO through 12 nH); a buck's goes back to its VOS pin
                           # too, but it is 0.2 µH or more


RF_SERIES_C_MAX = 1e-9     # F: below this, a capacitor in series on a line is an RF part (a DC block, a matching one)


def _rf_grounded(net: str, nets) -> bool:
    """F96: a net with a capacitor of RF_SERIES_C_MAX or more to ground is ground for RF: a supply, no node of a line.
    One without a value (a place left to tune, not fitted) says nothing."""
    return any(_is_capacitor(h) and RF_SERIES_C_MAX <= farads(h.value) < math.inf and any(is_ground(p.net) for p in h.pads)
               for h, _ in nets.get(net, []))


def rf_series_ends(h: Footprint, nets) -> tuple[tuple[Footprint, Pad], tuple[Footprint, Pad]] | None:
    """M6: the two pins an RF series part joins, in the order of its pads: a capacitor below 1 nF or an inductor below
    RF_CHOKE_MAX, neither pad on a supply or ground, and on each side one pin of another part besides shunts (passives
    to ground or to a supply: the choke of a bias-tee). 4ch-RF-FE: C51 (330 pF) between T1:6 and J4:2."""
    if len(h.pads) != 2:
        return None
    if _is_capacitor(h):
        if farads(h.value) >= RF_SERIES_C_MAX:
            return None
    elif not _is_inductor(h) or (v := rf_henries(h, nets)) is None or v >= RF_CHOKE_MAX:
        return None
    ends = []
    for p in h.pads:
        if not p.net or is_ground(p.net) or _is_power_net(p.net, nets):
            return None
        through = [(hh, q) for hh, q in nets.get(p.net, []) if hh.ref != h.ref and not _shunt(hh, nets)]
        if len(through) != 1:
            return None
        ends.append(through[0])
    return ends[0], ends[1]


def _shunt(h: Footprint, nets) -> bool:
    """A passive to ground or to a supply: on an RF line it hangs off it (a choke, a matching capacitor)."""
    return is_passive(h) and (any(x.net and (is_ground(x.net) or _is_power_net(x.net, nets)) for x in h.pads)
                              or bool(_bias_pad(h, nets)))


TEE = math.sin(math.radians(45.0))   # M7: an RF choke leaves its line at 45° or more (cold pad this × pitch farther)


def rf_line(h: Footprint, nets) -> tuple[tuple[Footprint, Pad], tuple[Footprint, Pad]] | None:
    """M7: the RF line an RF choke hangs off, from the pin it feeds to the far end: past the series parts on it
    (`rf_series_ends`), the first part that is not one. 4ch-RF-FE: L3 feeds U11:3, and past C40 (the DC block) the
    line goes on to U15:5. None if it is not an RF choke, or the line branches or ends in nothing."""
    r = rf_choke(h, nets)
    if r is None:
        return None
    ic, pin, cold = r
    seen, net = {h.ref, ic.ref}, next(p.net for p in h.pads if p.number != cold.number)
    for _ in range(16):
        nxt = [(hh, q) for hh, q in nets.get(net, []) if hh.ref not in seen and not _shunt(hh, nets)]
        if len(nxt) != 1:
            return None
        hh, q = nxt[0]
        if rf_series_ends(hh, nets) is None:
            return (ic, pin), (hh, q)
        seen.add(hh.ref)
        net = next(x.net for x in hh.pads if x.number != q.number)
    return None


@dataclass
class RFChain:
    """M9: a matching network as a chain, from an IC's RF pin to where it ends. `steps`: each series group (one part,
    or several in parallel between the same two nets) with the net after it; `shunts`: net → the parts from that node
    to ground. `end`: the first pin that is not a passive past the last group (a connector, an antenna, another IC),
    or None if the chain branches or ends in nothing."""
    start: tuple[Footprint, Pad]
    steps: list[tuple[list[Footprint], str]]
    shunts: dict[str, list[Footprint]]
    end: tuple[Footprint, Pad] | None

    def parts(self) -> list[Footprint]:
        return [h for grp, _ in self.steps for h in grp] + [h for lst in self.shunts.values() for h in lst]


_ZERO_OHM = re.compile(r"0+([.,]0+)?\s*(R|Ω|ohms?)?|0R0*", re.I)


def rf_chain_part(h: Footprint, nets) -> bool:
    """M9: a part that can sit in series on an RF line: a capacitor below 1 nF, an inductor below RF_CHOKE_MAX, or a
    0 Ω resistor (the series place of a π left to tune: R431 of a private board), neither pad on a supply or ground."""
    if len(h.pads) != 2 or any(not p.net or is_ground(p.net) or _is_power_net(p.net, nets) for p in h.pads):
        return False
    if _is_capacitor(h):
        return farads(h.value) < RF_SERIES_C_MAX
    if _is_inductor(h):
        return (v := rf_henries(h, nets)) is not None and v < RF_CHOKE_MAX
    return h.ref[:1] == "R" and h.ref[1:2].isdigit() and bool(_ZERO_OHM.fullmatch(h.value.strip()))


def _chain_shunt(h: Footprint, net: str, nets) -> bool:
    """M9: a passive from node `net` of the chain to ground (a matching capacitor or inductor, an ESD diode, one left
    unfitted), or the RF choke that feeds the IC's pin from a supply (M5): on the LR2012 evaluation module, the 12 nH
    of the PA sits at the start of the line, as a T, with its 47 pF at the cold end."""
    if is_passive(h) and sum(1 for p in h.pads if is_ground(p.net)) == 1:
        return True
    return (r := rf_choke(h, nets)) is not None and any(p.net == net for p in h.pads if p is not r[2])


def rf_chains(board: Board, nets=None) -> list[RFChain]:
    """M9: the matching networks of the board, from each IC pin that leads into a series RF part (`rf_chain_part`),
    walking node by node while there is a single way on (parallel parts count as one). Only chains of two series
    groups or more, with a capacitor or an inductor among them: a single series part is M6's, with its shunts (the
    bias-tee of M5 and M7; on a private board, a USB line's 0 Ω with its ESD diode at the connector and a crystal's
    0 Ω with its load capacitor, which would have been laid as a line from the IC's pin), and 0 Ω links alone are
    not a network. Seen from both ends (an IC at each end), the chain is kept from the end it matches (F96): the one
    that starts with an inductor, as the other has the capacitor that blocks the DC, or else the IC with more pads. On a
    private board, the one with more pads was the amplifier, and the network of the radio's input was laid 5 mm from it.
    A node that is ground for RF ends the walk (`_rf_grounded`): past it there is the bias of an active antenna (a GNSS
    module's VCC_RF, 0 Ω, 10 nF to ground and 27 nH to the connector of a private board), not a line.

    On a private board, the LR2012's output (L303, C310, L304 ∥ C312, L305 with C311, C313 to ground) and
    its receive branch (L307, C315) end at the U.FL; the nRF54's (L202, L203, L204, L205, five shunts) at the chip
    antenna. Only single parts were seen before (M6: two non-shunt pins, one on each side), so the placer scattered
    them around the antenna."""
    nets = nets if nets is not None else board.nets()
    out: list[RFChain] = []
    seen: dict[tuple[str, ...], int] = {}
    ics = sorted((h for h in board.footprints if h.size >= 3 and not is_passive(h) and not is_connector(h)),
                 key=lambda h: (-len(h.pads), h.ref))
    for ic in ics:
        starts: dict[str, list[Pad]] = {}
        for p in ic.pads:
            if p.net and not is_ground(p.net) and not _is_power_net(p.net, nets):
                starts.setdefault(p.net, []).append(p)
        for net0, pins in starts.items():
            if any(hh.ref != ic.ref and not is_passive(hh) for hh, _ in nets.get(net0, [])):
                continue                                    # the pin goes straight to another part: no network here
            steps: list[tuple[list[Footprint], str]] = []
            shunts: dict[str, list[Footprint]] = {}
            used, net, end = {ic.ref}, net0, None
            while not _rf_grounded(net, nets):
                here = [(hh, q) for hh, q in nets.get(net, []) if hh.ref not in used]
                if net != net0 and (far := [(hh, q) for hh, q in here if not is_passive(hh)]):
                    end = far[0]
                if lst := [hh for hh, _ in here if _chain_shunt(hh, net, nets)]:
                    shunts[net] = sorted({hh.ref: hh for hh in lst}.values(), key=lambda hh: hh.ref)
                if end is not None:
                    break
                ways: dict[str, list[Footprint]] = {}
                for hh, q in here:
                    if rf_chain_part(hh, nets):
                        ways.setdefault(next(x.net for x in hh.pads if x.number != q.number), []).append(hh)
                if len(ways) != 1 or len(steps) >= 16:
                    break
                (nxt, grp), = ways.items()
                steps.append((sorted(grp, key=lambda hh: hh.ref), nxt))
                used |= {hh.ref for hh in grp} | {hh.ref for lst in shunts.values() for hh in lst}
                net = nxt
            if len(steps) < 2 or not any(_is_capacitor(h) or _is_inductor(h) for grp, _ in steps for h in grp):
                continue
            key = tuple(sorted(h.ref for grp, _ in steps for h in grp))
            if (at := seen.get(key)) is not None and (_starts_wound(out[at].steps) or not _starts_wound(steps)):
                continue
            far_pin = end[1] if end else None
            start = min(pins, key=lambda p: math.dist((p.x, p.y), (far_pin.x, far_pin.y)) if far_pin else 0.0)
            chain = RFChain((ic, start), steps, shunts, end)
            if at is None:
                seen[key] = len(out)
                out.append(chain)
            else:
                out[at] = chain
    return out


def _starts_wound(steps) -> bool:
    return any(_is_inductor(h) for h in steps[0][0])


def tee_line(h: Footprint, nets) -> tuple[tuple[float, float, float, float], str, tuple[str, str]] | None:
    """M7: for an RF choke with a line (`rf_line`): the line as a segment, the number of its cold pad, and the refs of
    the two ends."""
    if (ln := rf_line(h, nets)) is None:
        return None
    (ic, a), (far, b) = ln
    return (a.x, a.y, b.x, b.y), rf_choke(h, nets)[2].number, (ic.ref, far.ref)


def segment_distance(px, py, ax: float, ay: float, bx: float, by: float):
    """Distance from the point(s) (px, py) to the segment a-b (floats or numpy arrays)."""
    dx, dy = bx - ax, by - ay
    t = ((px - ax) * dx + (py - ay) * dy) / max(dx * dx + dy * dy, 1e-12)
    t = t.clip(0.0, 1.0) if hasattr(t, "clip") else min(max(t, 0.0), 1.0)
    return ((px - ax - t * dx) ** 2 + (py - ay - t * dy) ** 2) ** 0.5


def tee_margin(h: Footprint, cold: str, seg: tuple[float, float, float, float], dx=0.0, dy=0.0):
    """M7: how far RF choke `h` (moved by dx, dy) is from leaving its line `seg` as a T: the cold pad (number `cold`)
    farther from the line than the other one, by TEE × the pitch; ≥ 0 when it does. With the cold pad towards the line
    the RF current runs past the supply side (4ch-RF-FE: the designer's 8 chokes at 65° from the line, the cold pad
    1.6 mm farther; the placer had laid 5 of them along it, the cold pad 1.0 mm from the line)."""
    c = next(p for p in h.pads if p.number == cold)
    rf = next(p for p in h.pads if p.number != cold)
    pitch = math.dist((c.x, c.y), (rf.x, rf.y))
    return (segment_distance(c.x + dx, c.y + dy, *seg) - segment_distance(rf.x + dx, rf.y + dy, *seg)
            - TEE * pitch)


def rf_feeds(net: str, nets) -> list[tuple[Footprint, Pad]]:
    """The supply pads of the RF chokes on `net`: where an RF stage draws its current, a place for its capacitors
    (M5)."""
    return [(hh, p) for hh, p in nets.get(net, []) if (r := rf_choke(hh, nets)) is not None and r[2] is p]


def schematic_owner(board: Board, h: Footprint, net: str, nets) -> tuple[str | None, tuple[str, ...]]:
    """Hint from the schematic for a capacitor on `net`: the part on its same sheet with a pin on the net whose pin is
    drawn closest to its own (IC, connector, buzzer or a buck's output inductor; not passives or TPs, nor a transistor
    if an IC takes its supply from the net: F84).
    → (ref, ()) if clear; (None, the two candidates) if the second one is almost as close (`questions` asks: F92);
    (None, ()) without a schematic.
    In some schematics the capacitors are drawn in blocks, 30-100 mm from their IC: for 100 nF ones it is useless (they
    came out as belonging to an inductor); for bulk ones it works (buck input → the buck, output → its inductor)."""
    dist = _schematic_distances(board, h, net, nets)
    order = sorted(dist, key=dist.get)
    if len(order) > 1 and dist[order[1]] < SCHEMATIC_MARGIN * dist[order[0]]:
        return None, (order[0], order[1])
    return (order[0] if order else None), ()


def why_there(pin: str, net: str, nets) -> str:
    """Why a doubtful bulk capacitor went to `pin` ("U2:1") when it is neither schematic candidate: bulk capacitors go
    to the sources of their net (F28: C6 of BY1515, candidates U5 and U4, at U2:1, the regulator's output)."""
    ref, number = pin.split(":", 1)
    for hh, p in nets.get(net, []):
        if hh.ref == ref and p.number == number:
            if _is_inductor(hh) or is_source(hh) or is_switcher(hh, nets):
                return f"the source of {net}"
            return f"a power pin of {net}"
    return ""


def _schematic_distances(board: Board, h: Footprint, net: str, nets) -> dict[str, float]:
    """Candidates of `schematic_owner` → {ref: mm from their pin on `net` to the capacitor's, in the schematic}."""
    from . import schematic
    mine = schematic.pins(board, h)
    if not mine:
        return {}
    own = [mine[p.number] for p in h.pads if p.net == net and p.number in mine]
    if not own:
        return {}
    outputs = {id(p) for _, p in switched_outputs(net, nets) + rf_feeds(net, nets)}
    supplied = _supplies_an_ic(net, nets, h)
    dist: dict[str, float] = {}
    for hh, p in nets.get(net, []):
        if hh is h or hh.sheet != h.sheet or hh.sheet_file != h.sheet_file or hh.ref.startswith("TP"):
            continue
        if supplied and (hh.ref[:1] == "Q" or is_resistor_array(hh)):
            continue
        if _is_capacitor(hh) or (is_passive(hh) and id(p) not in outputs):
            continue
        theirs = schematic.pins(board, hh)
        if theirs and p.number in theirs:
            d = min(math.dist(a, theirs[p.number]) for a in own)
            dist[hh.ref] = min(d, dist.get(hh.ref, math.inf))
    return dist


def _supplies_an_ic(net: str, nets, own: Footprint) -> bool:
    """F84: is there an IC with a supply pin on `net`, on the sheet of capacitor `own`? Then the capacitor is that IC's,
    not of the transistor that passes the supply on (reverse polarity, a load switch) nor of a resistor network on the
    rail. Without pin types, any pin of a U or an IC counts; one typed as a signal (an input that senses the net) does
    not."""
    return any((hh.sheet, hh.sheet_file) == (own.sheet, own.sheet_file) and hh.ref[:1] != "Q"
               and (p.pin_type in ("power_in", "power_out")
                    or p.pin_type in ("unspecified", "") and _IC_REF.match(hh.ref) is not None)
               for hh, p in _power_pins(net, nets, own))


_IC_REF = re.compile(r"(U|IC)\d")


def decoupling_pads(board: Board, h: Footprint, net: str, nets,
                    owner: str | None = None) -> tuple[list[tuple[Footprint, Pad]], list[tuple[Footprint, Pad]]]:
    """Which pads capacitor `h` on `net` may go to when the placer places it (F19) → (preferred, allowed).
    Only for placing: `measure` stays physical (what the designer put next to a pin is its decoupling, whatever the
    schematic says), and the placer passes it its assignment (F16).
    - Allowed: the IC power pins of the net and, if it is bulk, the output of the bucks (the inductor); only those of
      its schematic sheet, if there is any (a buck's input capacitor went to an IC on another sheet).
    - Bulk with a clear owner in the schematic, or with the `owner` given: only its owner's pads.
    - Preferred: bulk ones, to the sources (regulators, converters, bucks and their inductor); small ones, to the
      consuming ICs. If there is none of that kind, any of the allowed ones."""
    if (r := reset_pin(net, nets)) is not None:         # F22: the reset one, to the pin that receives it
        return ([r], [r]) if r[0] is not h else ([], [])
    thick = is_bulk(h)
    every = _power_pins(net, nets, h) + rf_feeds(net, nets)          # M5: the choke of an RF stage, a consumer
    if thick:
        outputs = switched_outputs(net, nets)
        senses = {x.loop[0] for x, p in outputs if _output_pad(x, p)}     # F86: a pin that only senses it is no place
        every = [x for x in every if x[0].ref not in senses or x[1].pin_type in ("power_in", "power_out")] + outputs
    every = every + [x for x in tap_outputs(net, nets) if all(x[1] is not y[1] for y in every)]     # F49
    if not every:       # without an IC or buck on the net it is not decoupling: a normal passive, even if the schematic
        return [], []   # draws it next to a connector (BY1515: C19, an input one, goes with its "near" to D3, not 5 mm from J6:1)
    if mine := h.sheet_instance:      # M8: in KiCad 5, by the path (4ch-RF-FE: a 100 nF of channel 0 went to channel 1)
        every = [x for x in every if x[0].sheet_instance == mine] or every
    if thick:
        owner = owner or schematic_owner(board, h, net, nets)[0]
        if owner:
            theirs = [x for x in every if _output_pad(*x) and x[0].loop[0] == owner] \
                or [x for x in every if x[0].ref == owner] \
                or [x for x in tap_outputs(net, nets) if x[0].loop[0] == owner] \
                or [(hh, p) for hh, p in nets.get(net, []) if hh.ref == owner and p.number not in hh.taps]   # F49
            return theirs, theirs
    # F49: on the output of a converter whose IC senses it (a tap), the source is its inductor, not that IC's other pins
    # (VDDIO, the input of an LDO: loads; C108 of a private board went to VINLDO1 of the PMIC, not to L102)
    tapped = {x.loop[0] for x, _ in tap_outputs(net, nets)}
    source = {id(p) for hh, p in every if (_is_inductor(hh) and rf_choke(hh, nets) is None)
              or (hh.ref not in tapped and (is_source(hh) or is_switcher(hh, nets)))}
    akin = [x for x in every if (id(x[1]) in source) == thick]
    return akin or every, every


def _is_power_net(net: str, nets) -> bool:
    return is_power(net) or any(p.pin_type in ("power_in", "power_out") for _, p in nets.get(net, []))


# ------------------------------------------------------------------ the reset capacitor (F22)

_RESET = re.compile(r"(^|_)N?(RST|RESET|MCLR)(_?N)?(\d|_|$)|^CHIP_PU(\d|_|$)", re.I)
DRIVERS = ("output", "open_collector", "open_emitter", "power_out", "power_in", "tri_state")


def _reset_name(s: str) -> bool:
    return bool(s) and bool(_RESET.search(s.rsplit("/", 1)[-1].replace("~{", "").replace("}", "")))


def reset_pins(net: str, nets) -> list[tuple[Footprint, Pad]]:
    """The pins that receive a reset net (NRST, RESET, RST, MCLR, CHIP_PU, by the name of the net or of the pin): the IC
    pins that do not drive it. E.g. NRST reaching an STM32 pin (bidirectional), the open-collector buffer driving it
    and a connector: it is the STM32's. The STM32G474's pin may be named "PG10" in the symbol: the net name rules.
    If several pins have a reset name, only those."""
    if not net or is_ground(net) or _is_power_net(net, nets):
        return []
    ics = [(hh, q) for hh, q in nets.get(net, []) if hh.size >= 3 and not is_connector(hh)
           and not is_resistor_array(hh)]
    if not (_reset_name(net) or any(_reset_name(q.function) for _, q in ics)):
        return []
    receivers = [(hh, q) for hh, q in ics if q.pin_type not in DRIVERS]
    return [x for x in receivers if _reset_name(x[1].function)] or receivers


def reset_pin(net: str, nets) -> tuple[Footprint, Pad] | None:
    """The reset pin the net's capacitor goes to (F22: ST asks for it right at NRST, it filters what comes in along the
    track). If there are several (a reset shared by two ICs), none: `questions` asks which."""
    ps = reset_pins(net, nets)
    return ps[0] if len(ps) == 1 else None


def decoupling_net(net: str, nets) -> bool:
    """A net whose capacitors to ground decouple a pin: power, reset with a single pin (F22), or the one between a small
    resistor and the inductor that feeds an active antenna (F96)."""
    return bool(net) and (_is_power_net(net, nets) or reset_pin(net, nets) is not None or any(
        _is_inductor(h) and _bias_pad(h, nets) == p.number for h, p in nets.get(net, [])))


def decoupling_pins(net: str, nets, own: Footprint | None) -> list[tuple[Footprint, Pad]]:
    """The IC pins a capacitor on `net` can decouple: the reset one if it is a reset net; otherwise the power ones."""
    r = reset_pin(net, nets)
    if r is not None:
        return [r] if r[0] is not own else []
    return _power_pins(net, nets, own) + rf_feeds(net, nets) + tap_outputs(net, nets)


def decoupling_warnings(board: Board, rules: dict | None) -> list[str]:
    """"decoupling" rules that cannot be met (they used to be ignored silently: a capacitor tied to a pin on a signal
    net)."""
    rules = rules or {}
    hs, nets = board.by_ref(), board.nets()
    fixed = rules.get("decoupling", {})
    out = []
    for c, dest in fixed.items():
        h = hs.get(c)
        ic, _, n = str(dest).partition(":")
        pin = next((q for q in hs[ic].pads if q.number == n), None) if ic in hs else None
        if h is None:
            why_not = f"{c} is not on the board; not applied"
        elif pin is None:
            why_not = f"{dest} is not a pin on the board; not applied"
        elif len(h.pads) != 2 or is_ground(h.pads[0].net) == is_ground(h.pads[1].net):
            why_not = f"{c} does not go from a net to ground; not applied"
        elif pin.net not in {q.net for q in h.pads}:
            why_not = f"{c} is not on the net of {dest} ({pin.net or 'no net'}); check it"
        elif pin.number in hs[ic].taps:                                     # F49
            where = ", ".join(f"{x.ref}:{p.number}" for x, p in tap_outputs(pin.net, nets) if x.loop[0] == ic)
            why_not = (f"{dest} senses the output of a converter of {ic}: its output capacitors go at its inductor"
                       f"{f' ({where})' if where else ''}, where the current is; check it")
        else:
            continue
        out.append(f"\"decoupling\" rule {c} → {dest}: {why_not}")
    return out


def settled_warnings(board: Board, rules: dict | None) -> list[str]:
    """F92: what "settled" names and is not on the board. A pattern that matches nothing is not told."""
    refs = board.by_ref()
    return [f"\"settled\" {r}: not on the board" for r in (rules or {}).get("settled", {})
            if r not in refs and not set("*?[") & set(r)]


_FB = re.compile(r"^(V?FB|ADJ|V?SENSE|FBK)\d*(_\d+)?$", re.I)


def fb_pin(net: str, nets) -> tuple[Footprint, Pad] | None:
    """The feedback pin of an IC on `net` (FB, VFB, ADJ, SENSE by name, or the net is called *FB*): a high-impedance
    node that has to be short (F8: the placer moved the feedback resistors of two regulators away from their FB)."""
    pins = [(hh, q) for hh, q in nets.get(net, []) if hh.size >= 3]
    for hh, q in pins:
        if q.function and _FB.match(q.function):
            return hh, q
    name = net.rsplit("/", 1)[-1].upper()
    if pins and re.search(r"(^|_)V?FB(\d|_|$)", name):
        return pins[0]
    return None


# ------------------------------------------------------------------ the gate resistor (F24)

_CONTROL = re.compile(r"^(G|GATE|B|BASE)(_\d+)?$", re.I)
_REFERENCE = re.compile(r"^(S|SOURCE|E|EMITTER)(_\d+)?$", re.I)
OPEN_OUTPUTS = ("open_collector", "open_emitter")


def _gates(h: Footprint, p: Pad, nets) -> list[tuple[Footprint, Pad]]:
    """Control pins (gate or base, by their name in the symbol) of transistors on the net of `p`, if `h` is a resistor
    from that net to ground, to a power net or to the transistor's source/emitter. None if the net has an open-drain/
    collector output: then it is its pull-up (e.g. the pull-up of a fan controller's open-drain output)."""
    if not h.ref.startswith("R") or len(h.pads) != 2 or not p.net or is_ground(p.net) or _is_power_net(p.net, nets):
        return []
    other = next(q for q in h.pads if q is not p)
    if not other.net or other.net == p.net:
        return []
    members = nets.get(p.net, [])
    if any(q.pin_type in OPEN_OUTPUTS for _, q in members):
        return []
    ctl = [(t, g) for t, g in members if t.ref.startswith("Q") and g.function and _CONTROL.match(g.function)]
    to_reference = is_ground(other.net) or _is_power_net(other.net, nets) or any(
        other.net == q.net for t, _ in ctl for q in t.pads if q.function and _REFERENCE.match(q.function))
    return ctl if to_reference else []


def gate_pin(h: Footprint, p: Pad, nets) -> tuple[Footprint, Pad] | None:
    """The gate (or base) of which `h` is the resistor to ground, to a power net or to the source: it goes next to it,
    as designers place them (2-5 mm: R10, R7 and R12 of BY1515, R20 of PRUEBA_INA). F24: a pull-down was left next to
    the series resistor, 13 mm from the gate: for track length, any point between the two was the same. If the net
    reaches several gates, none: `questions` asks which (`several_gates`)."""
    ctl = _gates(h, p, nets)
    return ctl[0] if len(ctl) == 1 else None


def several_gates(h: Footprint, nets) -> list[tuple[Footprint, Pad]]:
    """The gates that the net of resistor `h` reaches, if there are several: it goes by track length, next to none."""
    return next((ctl for p in h.pads if len(ctl := _gates(h, p, nets)) > 1), [])


# ------------------------------------------------------------------ the parts that go at one pin (F75, F77, F80)

SERIES_OHMS = 120.0                    # Ω, at most: a resistor in series with a line that ends it at its driver
DRIVES = ("output", "tri_state")       # pin types that say which end of a line drives it
AT_PIN = 2.0                           # mm: a "near" to a pin that asks for this or less leaves the part at it (F80)
FILTER_OHMS = 10.0                     # Ω: from here up, a resistor into a capacitor to ground is an RC (F82)
NODE_OHMS = 1000.0                     # Ω: from here up, the resistors on a node leave it weak: noise gets in (F77)


def _is_ic(h: Footprint) -> bool:
    return len(h.pads) >= 5 and not is_connector(h) and not is_resistor_array(h)


def _signal_pads(h: Footprint, nets) -> bool:
    """Two pads on two nets, neither ground nor a supply."""
    return (len(h.pads) == 2 and h.pads[0].net != h.pads[1].net
            and all(p.net and not is_ground(p.net) and not _is_power_net(p.net, nets) for p in h.pads))


def _homes(h: Footprint, nets) -> tuple[tuple[str, str, str, str], ...]:
    """F75: (pad of `h`, IC, its pin, why) of a part that goes at a pin, wherever the rest of its net is:
    - "gate": a resistor in series with the only gate or base on its net;
    - "reads": a resistor on a node that only resistors hold, at the pin that reads it (F77, `_reader`);
    - "drives": a resistor of up to SERIES_OHMS in series with a line, at the only pin that drives it, also a 0 Ω one,
      the place left for it (F80). The types of the pins say which: with two bidirectional ends (or without types) there
      is no telling, and none is chosen;
    - "only": the same with no output on the line, at the only pin that can drive it: a bidirectional one with a
      connector or only inputs at the other end (F83, `_only_driver`);
    - "branch": the resistor that takes a branch off a line between ICs, at the one that receives it (F87, `_branch`);
    - "sets": the resistor that sets a pin from ground, alone on its net (F80, `_setter`);
    - "filters": the resistor of an RC, at its capacitor, not at a pin (F82, `_filter_of`);
    - "zener": the resistor that feeds a Zener, at it (F103, `_zener_of`);
    - "series": what is in series with that resistor, on its other side, at it (F103, `_series_of`);
    - "joins": a capacitor between two pins of one IC (a bootstrap one, the filter of a differential input);
    - "serves": a capacitor to ground on the net of a single IC pin that reads it or hangs from it (the RC filter of an
      ADC input, a soft-start pin). Not with a connector, a transistor, a crystal, an inductor (but the one that
      filters the supply of that pin: F96) or a capacitor in series on that net: it may be theirs;
    - "protects": a protection diode from a line to ground, at the connector or button that the line comes in by (F79)."""
    if _signal_pads(h, nets) and h.ref[:1] == "R" and h.ref[1:2].isdigit():
        gates, drivers = [], []
        for p in h.pads:
            members = nets.get(p.net, [])
            out = [(x, q) for x, q in members if q.pin_type in DRIVES + OPEN_OUTPUTS + ("power_out",)]
            ctl = [(x, q) for x, q in members if x.ref[:1] == "Q" and q.function and _CONTROL.match(q.function)]
            if ctl and not out:
                gates.append((p, ctl))
            drivers.append((p, out))
        if gates:
            p, ctl = gates[0]
            return ((p.number, ctl[0][0].ref, ctl[0][1].number, "gate"),) if len(gates) == len(ctl) == 1 else ()
        if at := _reader(h, nets) or _branch(h, nets):
            return at
        value = ohms(h.value)
        (p, out), (_, back) = sorted(drivers, key=lambda d: -len(d[1]))
        if value is not None and value <= SERIES_OHMS and len(out) == 1 and not back:
            ic, q = out[0]
            if q.pin_type in DRIVES and ic.size >= 3 and not is_connector(ic):
                return ((p.number, ic.ref, q.number, "drives"),)
        return _only_driver(h, nets) or _zener_of(h, nets) or _filter_of(h, nets) or _series_of(h, nets)
    if h.ref[:1] == "R" and h.ref[1:2].isdigit() and len(h.pads) == 2:
        return _reader(h, nets) or _setter(h, nets) or _zener_of(h, nets) or _filter_of(h, nets) or _series_of(h, nets)
    if len(h.pads) == 2 and is_protection(h):
        lines = [(p, _entry(p.net, nets)) for p in h.pads if not is_ground(p.net)]
        return tuple((p.number, at[0][0].ref, at[0][1].number, "protects") for p, at in lines if at) if len(lines) == 1 else ()
    if at := _series_of(h, nets):
        return at
    if not _is_capacitor(h):
        return ()
    if (ic := _joined(h, nets)) is not None:
        a, b = h.pads
        x, y = min(((x, y) for x in ic.pads if x.net == a.net for y in ic.pads if y.net == b.net),
                   key=lambda t: math.dist((t[0].x, t[0].y), (t[1].x, t[1].y)))
        return (a.number, ic.ref, x.number, "joins"), (b.number, ic.ref, y.number, "joins")
    if is_ground(h.pads[0].net) == is_ground(h.pads[1].net):
        return ()
    p = next(q for q in h.pads if not is_ground(q.net))
    if not p.net or _is_power_net(p.net, nets) or (not h.not_decoupling and decoupling_net(p.net, nets)):
        return ()
    pins = []
    for x, q in nets.get(p.net, []):
        if x.ref == h.ref:
            continue
        if _is_ic(x) and x.ref[:1] != "D":
            pins.append((x, q))
        elif x.ref[:2] == "TP" or x.ref[:1] == "D" or is_resistor_array(x):
            continue
        elif x.size >= 3 or is_connector(x) or (_is_inductor(x) and x.filters is None) or x.ref[:1] in ("X", "Y"):
            return ()
        elif _is_capacitor(x) and not any(is_ground(y.net) for y in x.pads) and _joined(x, nets) is None:
            return ()
    if len(pins) != 1 or pins[0][1].pin_type in DRIVES + OPEN_OUTPUTS + ("power_out", "power_in"):
        return ()
    return ((p.number, pins[0][0].ref, pins[0][1].number, "serves"),)


# F98: the families of protections of the parts catalogues, by the start of the part number (or after a maker's prefix).
# Measured against them (DESIGN.md): what is left out is of small makers, or its name looks like another part's.
_PROTECTION = re.compile(
    r"^(?!(MAX|DS)\d|.*TVSOP).*?(ESD|TVS|"                      # (MAX3232ESD, DS1818…: +T is a reel; TVSOP is a package)
    r"(^|[^A-Z])(SZ|TP|BN|CJ)?("                                # these also after a number: 1.0SMBJ12A
    r"SM(AF|BF|[A-DF])J(?!\d{4})\d|SM[ABCF]\d{1,2}J\d|SMF(?!\d+N\d|47\d\d)\d|P[46]?KE\d|P[46]SM[A-DF]|TPSM[ABCD]\d|"
    r"USBU?LC|TPD\d{1,2}([EFS]|V\d)|PRTR|P?SM712|SRV0|[A-Z]{0,2}CLAMP\d|PGB\d|NUP\d|SP0(5\d\d|\d{3}[BU]-|3-))|"
    r"(^|[^A-Z0-9])(SZ|BN)?("
    r"SM\d{1,2}[TSF]\d|SM(03|05|12|15|24|36)(?![\dB])|1SM[ABC]\d{1,2}[AC.]|1[._]5(KE|SMC)|(3|5|8|15|20|30)KPA?[\dx]|"
    r"1N(5908|62(6[7-9]|[789x]\w)|630)|SM5908|SR(05|12|70)(?![\dS])|SD(03|05|08|12|15|18|24|36)(?!\d|OB|[AMU]\d)|SLVU|"
    r"PUSB\d|IP42\d\d|[EP]CMF\d|SP(10|30|40)\d\d-\d\d|SP7538|MMBZ\d+V|CM(12(13|24|93)|1624)|D\dV\d[A-Z]{1,2}\d|"
    r"SN[67]52[24]0|TSM\d\dA|[GP]SOT\d\d|DF2[BS]\d|CDSO[TD]\w*-|DT1240|K?LXES|(TP)?AZC?\d{3,4}-\d\d[A-Z]|AOZ8\d|"
    r"(?<!-)H\d{1,2}V\d?[A-Z]+\d|GBLC\d|BSD\dC|ULC0\d|UDD32|BV0[35]|BDFN\dC|WE05|RLSD\d|PSD\d\dC|CPD[TQU]\w?\d|SEUC|"
    r"SJD\d\d[AC]|JEN\d\d|TT0\d\d\d[A-Z]|DCE0\d))", re.I)
_PROTECTS = re.compile(r"^(?!.*(\bLED|schottky|rectif)).*(\bTVS\b|transient[ -]voltage|(ESD|surge)[ -](protect|suppress))",
                       re.I | re.S)
_DIODE = re.compile(r"(D|LED|LD)\d")
_BUTTON = re.compile(r"(SW|S|BTN|PB|KEY)\d", re.I)


def is_protection(h: Footprint) -> bool:
    """F79: a protection against discharges and surges (ESD, TVS), by the name of the part or of its footprint: nothing
    else on the board tells it from a clamp or a freewheeling diode, that go elsewhere. F98: the name is also the part
    number, when the value is what the diode stands ("5V"), and a diode's description, that says what it is for (an IC's
    may just boast of its own)."""
    return (not re.match(r"[RCL]\d", h.ref) and not _comes_in(h) and h.size >= 2 and any(is_ground(p.net) for p in h.pads)
            and (any(_PROTECTION.search(x) for x in (h.value, h.library.rsplit(":", 1)[-1], h.part))
                 or re.match(r"(D|CR|ZD|TVS?)\d", h.ref) is not None and _PROTECTS.search(h.description) is not None))


def _entry(net: str, nets) -> list[tuple[Footprint, Pad]]:
    """F79: the pads by which a discharge on line `net` comes in to the board: those of its only button, where someone
    touches it, whatever connector it goes on to; or those of its only connector; or, behind a part in series, those of
    the part (`_passes`). None with several: a protection is there for one of them, and there is no telling which
    (`questions` asks)."""
    ends = _entries(net, nets)
    return ends if len({x.ref for x, _ in ends}) == 1 else []


def _entries(net: str, nets) -> list[tuple[Footprint, Pad]]:
    """The same, with all of them if there are several. F98: of several connectors, those that take a cable from outside,
    if any: between a USB one and that of a module, the discharge comes in by the USB one."""
    members = nets.get(net, []) if net else []
    for ends in ([(x, q) for x, q in members if _BUTTON.match(x.ref) and not _is_power_net(net, nets)],
                 [(x, q) for x, q in members if _comes_in(x)],
                 [(x, q) for x, q in members if _passes(x)
                  and any(_comes_in(y) for p in x.pads if p.net and p.net != net and not is_ground(p.net)
                          for y, _ in nets.get(p.net, []))]):
        if ends:
            return [(x, q) for x, q in ends if _takes_a_cable(x)] or ends
    return []


def _comes_in(h: Footprint) -> bool:
    """A connector by which a line comes in to the board: not a test point nor a solder jumper."""
    return h.ref[:2] not in ("TP", "JP") and is_connector(h)


# F100: the names of connector footprints, those of KiCad's libraries (98 % of the 8016, and one of the other 7458) and
# those of EasyEDA. Not "USB" alone: a USBLC6 is a protection.
_CONNECTOR_FOOTPRINT = re.compile(
    r"^(CONN|HDR|FPC|FFC|IDC|JST|TERM(INAL)?_?BLOCK|(PIN_?)?(HEADER|SOCKET)|DC-?IN|(MICRO-?|MINI-?)?USB\d?[-_]|HDMI|DISPLAYPORT|"
    r"DVI|S?ATA_|RJ-?(9|1\d|25|45)|(BARREL_?)?JACK|D-?SUB|BNC|DIN\d{5}|JAE_|MOLEX(?!.*GHZ)|SAMTEC|HIROSE|HARWIN|WAGO|PHOENIX|"
    r"ALTECH_AK|AMPHENOL|LEMO|BANANA|STOCKO|(MICRO-?)?SD[-_](CARD|HC|SMD)|CF-CARD|TF-SMD|SOLDERWIRE|XT\d0|"
    r"WUERTH.*(WR-|REDCUBE|_6913))|[-_]TYPE-?C(?![A-Z])|_\dx\d\d+(-\d?(MP|SH))?_P\d", re.I)


@lru_cache(maxsize=None)
def _named_connector(footprint: str) -> bool:
    return _CONNECTOR_FOOTPRINT.search(footprint) is not None


_CABLE = re.compile(r"USB|TYPE-?C(?![A-Z])|HDMI|DisplayPort|RJ-?(9|1\d|45)|(^|[^A-Z])(SMA[-_]|BNC|PJ-?\d|DC-?(IN|0\d\d))|JACK|"
                    r"D-?SUB|Terminal_?Block|Phoenix|Altech_AK", re.I)


def _takes_a_cable(h: Footprint) -> bool:
    """F98: a connector for a cable from outside, by the name of its footprint. A header or a JST may be either."""
    return _comes_in(h) and _CABLE.search(h.library.rsplit(":", 1)[-1]) is not None


def _passes(h: Footprint) -> bool:
    """A part in series that lets a discharge through as it comes: a fuse or, F98, a ferrite or a resistor below 1 Ω (a
    link, a shunt: "0R", "10m", "5 mΩ"). Not a larger one, that is a protection itself, nor one that is not fitted."""
    if len(h.pads) != 2 or "dnp" in h.attributes or re.search(r"\bDN[PI]\b", h.value):
        return False
    return (re.match(r"F\d", h.ref) is not None or is_ferrite(h) or re.match(r"R\d", h.ref) is not None
            and (re.match(r"[\d.,]+\s*m(R|Ω|[Oo]hms?)?\b", h.value) is not None or (r := ohms(h.value)) is not None and r < 1))


def protections(board: Board) -> list[dict]:
    """F79: each protection (also those with several lines), and how far it is from where its line comes in. F98: of
    several lines, the one that is farthest, as each is protected on its own; and the IC that its line meets before it."""
    nets, out = board.nets(), []
    for h in board.footprints:
        if not is_protection(h):
            continue
        lines = {}
        for p in h.pads:
            if p.net and not is_ground(p.net):
                for x, q in _entry(p.net, nets):
                    lines.setdefault(p.net, []).append((p.polygon().distance(q.polygon()), p, x, q))
        if h.size > 2:                                 # an array's supply pin may be on a rail that comes in elsewhere
            lines = {n: at for n, at in lines.items() if not _is_power_net(n, nets)} or lines
        if lines:
            mm, p, x, q = max((min(at, key=lambda t: t[0]) for at in lines.values()), key=lambda t: t[0])
            out.append({"ref": h.ref, "net": p.net, "at": f"{x.ref}:{q.number}", "mm": round(mm, 2),
                        "far": mm > PROTECTION_FAR, "after": _met_before(h, lines, nets)})
    return out


def _met_before(h: Footprint, lines: dict[str, list[tuple]], nets) -> dict | None:
    """F98: the IC or transistor on a line of protection `h` that is nearer than it to where the line comes in, by more
    than PROTECTION_AFTER: the discharge gets there first."""
    met = []
    for net, at in lines.items():
        mm = min(t[0] for t in at)
        for x, p in nets[net]:
            if re.match(r"(U|Q|IC)\d", x.ref) and x.size >= 3 and not _comes_in(x) and not is_protection(x):
                k = min(p.polygon().distance(q.polygon()) for _, _, _, q in at)
                if mm - k > PROTECTION_AFTER:
                    met.append((mm - k, {"net": net, "pad": f"{x.ref}:{p.number}", "mm": round(k, 2)}))
    return max(met, key=lambda t: t[0])[1] if met else None


def _reader(h: Footprint, nets) -> tuple[tuple[str, str, str, str], ...]:
    """F77: the pin that reads the node of resistor `h`: a net held by two or more resistors of NODE_OHMS or more, and
    by nothing else, with a single IC pin on it that does not drive it (a divider into an ADC input, the pull-down and
    the series resistor of a boot pin, the inverting input of an op amp). The long track goes on the other side of the
    resistors, that is a supply or driven. Test points, diodes, and capacitors to ground or between two pins of the IC
    do not count; with anything else on the net it may be theirs. A feedback pin has its own criterion (F8), and a
    resistor between two such nodes goes at neither."""
    found = []
    for p in h.pads:
        held, pins = _node(p.net, nets)
        if (len(held) >= 2 and all((ohms(x.value) or 0.0) >= NODE_OHMS for x in held.values()) and len(pins) == 1
                and pins[0][1].pin_type not in DRIVES + OPEN_OUTPUTS + ("power_out", "power_in")):
            found.append((p.number, pins[0][0].ref, pins[0][1].number, "reads"))
    return tuple(found) if len(found) == 1 else ()


def _node(net: str, nets) -> tuple[dict[str, Footprint], list[tuple[Footprint, Pad]]]:
    """The resistors and the IC pins on `net`, if it holds nothing else but test points, diodes, and capacitors to ground
    or between two pins of the IC; if it does, or if it is ground, a supply or a feedback node (F8), none."""
    held, pins = {}, []
    if not net or is_ground(net) or _is_power_net(net, nets) or fb_pin(net, nets) is not None:
        return held, pins
    for x, q in nets.get(net, []):
        if x.ref[:2] == "TP" or x.ref[:1] == "D":
            continue
        if x.ref[:1] == "R" and len(x.pads) == 2:
            held[x.ref] = x
        elif _is_ic(x) or (x.ref[:1] == "U" and x.size >= 3):           # a comparator or a supervisor may have three pins
            pins.append((x, q))
        elif not _is_capacitor(x) or not (any(is_ground(y.net) for y in x.pads) or _joined(x, nets)):
            return {}, []
    return held, pins


def _setter(h: Footprint, nets) -> tuple[tuple[str, str, str, str], ...]:
    """F80: the pin that resistor `h` sets from ground: a current limit, a bias current, a frequency. It is alone on the
    net of a single IC pin; a capacitor to ground may go with it. Its value has to be one: a thermistor goes where it
    measures. Not the one to a supply, a pull-up: near the pin or not, it does the same."""
    if not any(is_ground(p.net) for p in h.pads) or ohms(h.value) is None:
        return ()
    for p in h.pads:
        held, pins = _node(p.net, nets)
        if len(held) == len(pins) == 1 and pins[0][1].pin_type not in ("power_in", "power_out"):
            return ((p.number, pins[0][0].ref, pins[0][1].number, "sets"),)
    return ()


def _branch(h: Footprint, nets) -> tuple[tuple[str, str, str, str], ...]:
    """F87: the pin where resistor `h` takes a branch off a line between ICs, to where there is none: a button, an LED, a
    header, a termination. The branch may be long; the stub, the piece of the line that hangs from it up to the resistor,
    may not: it goes at the IC that receives the line, the farthest one from the output that drives it. Without an
    output, at an input or else at the smallest IC: a memory, not its processor. Not on a slow line, with an open output
    or a capacitor on it, nor in series with a connector (`_only_driver`)."""
    value = ohms(h.value)
    if value is None or 0 < value < 1:                                # not a value, or it senses a current
        return ()

    def ics(net):                                                     # (a supervisor or an oscillator may have 3 pads)
        return [(x, q) for x, q in nets.get(net, []) if x.ref != h.ref and x.ref[:1] not in "DQTLK" and not _comes_in(x)
                and not _BUTTON.match(x.ref) and not is_protection(x)
                and (_is_ic(x) or x.ref[:1] in "UXY" and x.size >= 3)]

    for p, far in (h.pads, h.pads[::-1]):
        line = ics(p.net)
        if len({x.ref for x, _ in line}) < 2 or ics(far.net):
            continue
        if any(q.pin_type in OPEN_OUTPUTS or _is_capacitor(x) for x, q in nets[p.net]) or \
                value <= SERIES_OHMS and any(_comes_in(x) for x, _ in nets.get(far.net, [])):
            return ()
        source = [(x, q) for x, q in line if q.pin_type in DRIVES or x.ref[:1] in "XY"]
        ends = [(x, q) for x, q in line if q.pin_type == "input"] or [t for t in line if t not in source]
        if len(source) == 1 and ends:
            x, q = max(ends, key=lambda t: math.dist((t[1].x, t[1].y), (source[0][1].x, source[0][1].y)))
            return ((p.number, x.ref, q.number, "branch"),)
        least = min((x.size for x, _ in ends), default=0)
        ends = [(x, q) for x, q in ends if x.size == least]
        return ((p.number, ends[0][0].ref, ends[0][1].number, "branch"),) if len({x.ref for x, _ in ends}) == 1 else ()
    return ()


def _only_driver(h: Footprint, nets) -> tuple[tuple[str, str, str, str], ...]:
    """F83: the only pin that can drive the line that resistor `h`, of up to SERIES_OHMS, is in series with, when no
    output says it: one bidirectional pin of an IC, alone on its side, with a connector or only inputs on the other. A
    0 Ω one between a pin and an input is a link that may be left out, and goes with either."""
    value = ohms(h.value)
    if value is None or value > SERIES_OHMS:
        return ()
    sides = []
    for p in h.pads:
        ics, comes, inputs = [], False, 0
        for x, q in nets.get(p.net, []):
            if x.ref == h.ref or is_protection(x):
                continue
            if _comes_in(x):
                comes = True
            elif x.ref[:1] == "Q" or _BUTTON.match(x.ref):
                return ()
            elif q.pin_type == "bidirectional":
                ics.append((x, q))
            elif q.pin_type == "input":
                inputs += 1
            elif x.size >= 3 and not is_resistor_array(x) and x.ref[:1] != "D":
                return ()                  # an output, or a pin that does not say what it is
        sides.append((p, ics, comes, inputs))
    for (p, ics, comes, _), (_, others, far, inputs) in (sides, sides[::-1]):
        if len(ics) == 1 and not comes and not others and (far or (inputs and value > 0)):
            return ((p.number, ics[0][0].ref, ics[0][1].number, "only"),)
    return ()


def _filter_of(h: Footprint, nets) -> tuple[tuple[str, str, str, str], ...]:
    """F82: the capacitor to ground that resistor `h`, of FILTER_OHMS or more, makes an RC with: the filter of a line,
    or the delay of a reset pin from a supply. `h` is the only resistor on that node, and no pin drives or feeds it.
    With an inductor, a transistor, a crystal, a fuse or a capacitor in series on the node, it may be theirs. Not one
    from ground: in parallel with the capacitor (the 1 MΩ of a shield), anywhere does. Nor an LED's: it would be at the
    capacitor of a supply not known as one. With several capacitors, the smallest."""
    if (ohms(h.value) or 0.0) < FILTER_OHMS or any(is_ground(p.net) for p in h.pads):
        return ()
    found = []
    for p, other in (h.pads, h.pads[::-1]):
        far = [x for x, _ in nets.get(other.net, []) if x.ref != h.ref]
        if not p.net or _is_power_net(p.net, nets) or fb_pin(p.net, nets) is not None or \
                (far and all(_DIODE.match(x.ref) for x in far)):
            continue
        caps, alone = [], True
        for x, q in nets.get(p.net, []):
            if x.ref == h.ref:
                continue
            if _is_capacitor(x):
                if any(is_ground(y.net) for y in x.pads):
                    caps.append((farads(x.value), x.ref, q.number))
                elif _joined(x, nets) is None:
                    alone = False
            elif x.ref[:1] in ("R", "L", "Q", "X", "Y", "F") or q.pin_type in DRIVES + OPEN_OUTPUTS:
                alone = False
        if caps and alone:
            _, ref, number = min(caps)
            found.append((p.number, ref, number, "filters"))
    return tuple(found)


# F103: the families of Zeners of the parts catalogues, as those of the protections (`_PROTECTION`): 94 % of JLCPCB's.
_ZENER = re.compile(
    r"ZENER|(^|[^A-Z0-9])[A-Z]{0,2}("
    r"BZ[BDGMQTVXY]\d|1N(47[2-6]|46[1-9]|52[2-7]|53[4-8]|59[1-5])\d|"
    r"1N(528[01]|533[3-9]|7(4[6-9]|5\d)|9(5[7-9]|[6-8]\d|9[0-2]))(?!\d)|"
    r"\d?SM[A-Z]{1,2}(47[2-6]|53[3-8]|59[1-5])\d|Z\dSM[ABC]|SM[AB]\dZ\d|SM[ABF]?Z\d|(MM|LM?|CM|G)SZ\d|MBZ5[23]\d\d|"
    r"M\dZB?\d|AZ23|\dEZ\d|DL(47|52)\d\d|DZ\d|HPZR|PD\dZ|NZ[89]F|NZ[HX]\d|"
    r"(CD|DD|ED|FD|GD|KD|PD|TD|UD|TF|UF|YF|GL|PL|RL|MT|PT)ZX?[A-Z]*-?\d|"
    r"PZU\d|DFLZ|TZ[MQSX]|TCZM|TCLLZ|Z(M|MM|MY|PD|PY)\d)", re.I)


def is_zener(h: Footprint) -> bool:
    """F103: a Zener to ground, by the name of the part or of its footprint, its part number or its description. Not an
    LED with one inside, nor a protection, that goes where its line comes in (F79)."""
    return (re.match(r"(D|CR|ZD|DZ|Z|VD)\d", h.ref) is not None and any(is_ground(p.net) for p in h.pads)
            and "LED" not in h.description.upper() and not is_protection(h)
            and any(_ZENER.search(x) for x in (h.value, h.library.rsplit(":", 1)[-1], h.part, h.description)))


def _zener_of(h: Footprint, nets) -> tuple[tuple[str, str, str, str], ...]:
    """F103: the Zener that resistor `h`, of FILTER_OHMS or more, feeds: a shunt regulator, or the clamp of a line. It is
    the only resistor on that net, but for those to ground, and nothing else may feed it: an output, a connector, an
    inductor, a fuse, or a transistor by other than its gate or base."""
    if (ohms(h.value) or 0.0) < FILTER_OHMS or any(is_ground(p.net) for p in h.pads):
        return ()
    found = []
    for p in h.pads:
        zeners, alone = [], True
        for x, q in nets.get(p.net, []) if p.net else []:
            if x.ref == h.ref:
                continue
            if is_zener(x):
                zeners.append((x, q))
            elif (x.ref[:1] in ("R", "L", "F") and not any(is_ground(y.net) for y in x.pads)) or _comes_in(x) or \
                    q.pin_type in DRIVES + ("power_out",) or \
                    (x.ref[:1] == "Q" and not (q.function and _CONTROL.match(q.function))):
                alone = False
        if len(zeners) == 1 and alone:
            found.append((p.number, zeners[0][0].ref, zeners[0][1].number, "zener"))
    return tuple(found) if len(found) == 1 else ()


def _series_of(h: Footprint, nets) -> tuple[tuple[str, str, str, str], ...]:
    """F103: the resistor of a Zener that `h`, a diode or another passive, is in series with: the two alone on the net
    between them. Anywhere on the way to the supply it takes as much track, but the three are one regulator. Not with
    its two pads on one net: it is in series with nothing."""
    if len(h.pads) != 2 or not h.ref.startswith(PASSIVE_PREFIXES) or is_connector(h) or \
            any(not p.net or is_ground(p.net) for p in h.pads) or h.pads[0].net == h.pads[1].net:
        return ()
    for p in h.pads:
        others = [(x, q) for x, q in nets.get(p.net, []) if x.ref != h.ref]
        if len(others) == 1 and others[0][0].ref[:1] == "R" and _zener_of(others[0][0], nets):
            return ((p.number, others[0][0].ref, others[0][1].number, "series"),)
    return ()


def _joined(h: Footprint, nets) -> Footprint | None:
    """F75: the only IC with a pin on each of the two nets of capacitor `h`, neither ground nor a supply. Not one in
    series with an RF line, that has its own criterion (M6)."""
    if not _signal_pads(h, nets) or rf_series_ends(h, nets) is not None:
        return None
    a, b = ({x.ref: x for x, _ in nets.get(p.net, []) if _is_ic(x)} for p in h.pads)
    both = [x for r, x in a.items() if r in b]
    return both[0] if len(both) == 1 else None


def mark_homes(board: Board, rules: dict | None = None) -> Board:
    """F75: each part that goes at a pin learns which one from the whole board (`Footprint.homes`, `_homes`), as the
    placer works with partial ones. Not a part of a matching network (M9), nor one that a "near" ties to something else
    or a "decoupling" rule to a pin: the rules rule. Nor one that a "near" already puts at a pin, by its number and
    within AT_PIN (F80): pulling harder than that took the room of its neighbours. Nor an "only" one with any "near"
    (F83): those go before the decoupling, and at the pins they took the room of its capacitors. A pair (F64) goes where
    its two parts would, if they agree."""
    nets = board.nets()
    network = {r for c in rf_chains(board, nets) for r in (x.ref for x in c.parts())}
    tied: dict[str, set[str]] = {}
    pinned = set()
    for r in (rules or {}).get("constraints", []):
        if r.get("type") == "near":
            (a, pa), (b, pb) = (str(r.get(k, "")).partition(":")[::2] for k in ("a", "b"))
            tied.setdefault(a, set()).add(b)
            tied.setdefault(b, set()).add(a)
            pinned |= {x for x, pin in ((a, pb), (b, pa)) if pin and r.get("max", math.inf) <= AT_PIN}
    fixed = (rules or {}).get("decoupling", {}) or {}

    def found(h: Footprint, ref: str) -> tuple:
        if ref in network or ref in fixed or ref in pinned:
            return ()
        homes = _homes(h, nets)
        if ref in tied and any(x[3] == "only" for x in homes):
            return ()
        return homes if tied.get(ref, set()) <= {ic for _, ic, _, _ in homes} else ()

    out = []
    for h in board.footprints:
        if h.twins:
            each = [[(f"{t[0].ref}/{n}", *rest) for n, *rest in found(t[0], h.ref)] for t in h.twins]
            homes = tuple(x for e in each for x in e) if all(each) and len({e[0][1] for e in each}) == 1 else ()
        else:
            homes = found(h, h.ref) if h.size == 2 else ()
        out.append(replace(h, homes=homes) if homes != h.homes else h)
    return replace(board, footprints=out)


def home_pin(h: Footprint, p: Pad, nets) -> tuple[Footprint, Pad, str] | None:
    """F75: the pin that pad `p` of `h` goes at, and why (`mark_homes`), if its IC is on the board already. A line may
    come in by several pads of a connector (both sides of a USB-C one): the nearest (F79)."""
    for n, ref, number, why in h.homes:
        if n == p.number and why == "protects":
            at = [(x, q) for x, q in nets.get(p.net, []) if x.ref == ref]
            return (*min(at, key=lambda t: math.dist((t[1].x, t[1].y), (p.x, p.y))), why) if at else None
        if n == p.number:
            for x, q in nets.get(p.net, []):
                if x.ref == ref and q.number == number:
                    return x, q, why
    return None


def is_connector(h: Footprint) -> bool:
    """By its reference, by its library or by the name of its footprint, whatever its reference (F96: UFL1, or RF1 with an
    SMA's; F100: a jack that is DC1, a card socket that is TF1). A USB1 was taken for an IC, with its supply pins to
    decouple. An IC is not one for being in the library of a project called "usb-connector-board"."""
    return (h.ref[:1] == "J" or h.ref[:2] in ("CN", "TP") or re.match(r"(USB|CON|P)\d", h.ref) is not None
            or is_antenna_connector(h) or not re.match(r"[RCLDQU]\d", h.ref) and "connector" in h.library.lower()
            or not re.match(r"[RCLDQ]\d", h.ref) and _named_connector(h.library.rsplit(":", 1)[-1]))


def is_antenna_connector(h: Footprint) -> bool:
    """F96: a coaxial connector, by its reference (UFL1) or by the name of its footprint."""
    return _COAXIAL.match(h.ref) is not None \
        or h.ref[:1] != "D" and _COAXIAL_FOOTPRINT.match(h.library.rsplit(":", 1)[-1]) is not None


_COAXIAL = re.compile(r"(U\.?FL|IPEX|SMA|MMCX)\d")
_COAXIAL_FOOTPRINT = re.compile(r"U\.FL|IPEX|MMCX|SMA[-_](TH|SMD|J|P|Amphenol|Samtec|Molex)", re.I)      # not D_SMA, a diode's


def is_resistor_array(h: Footprint) -> bool:
    """A resistor network (RN1…, or an R_Array/R_Pack footprint of KiCad's library): passive, even with 8 pads (F39:
    without pin types, as in a KiCad 5 board, its pull-ups on +3V3 took two capacitors from the ICs)."""
    return ((h.ref[:2] == "RN" and h.ref[2:3].isdigit())
            or h.library.rsplit(":", 1)[-1].startswith(("R_Array", "R_Pack")))


def is_source(h: Footprint) -> bool:
    """Regulator or converter: it has a power_out pin, or (without pin types) it touches two or more power nets."""
    if "source" not in h._boxes:                     # (kept in the part, like its shapes: F81)
        kinds = {p.pin_type for p in h.pads if p.net}
        power = {p.net for p in h.pads if p.net and is_power(p.net)}
        h._boxes["source"] = any(p.pin_type == "power_out" for p in h.pads) \
            or kinds <= {"unspecified", ""} and len(power) >= 2
    return h._boxes["source"]


def feeds(h: Footprint, p: Pad) -> bool:
    """Does `h` supply the net of its pin `p`? A source does on its output, not on the net it takes its power from
    (F70: a module with a power output of its own counted as the source of a net it only consumes)."""
    return p.pin_type == "power_out" or (is_source(h) and p.pin_type != "power_in")


_ENABLE = re.compile(r"^(~\{)?N?(EN|ENABLE|ON|ON/OFF|SHDN|SHUTDOWN|CE|INH|RUN|EN/UVLO)\}?(_?N|#)?(_\d+)?$", re.I)


def is_enable(p: Pad) -> bool:
    """F33: an enable pin (EN, ON, SHDN, CE…) tied to a supply takes no capacitor: TLV767, the 1 µF goes on IN and EN
    is a logic input. Not a decoupling target, even on a regulator, unless the schematic types it as power."""
    return p.pin_type not in ("power_in", "power_out") and bool(_ENABLE.match(p.function or ""))


def _power_pins(net: str, nets, own: Footprint) -> list[tuple[Footprint, Pad]]:
    """IC pins (not connectors) of a power net: power_in/power_out, or all those of a source but its enable (F33)."""
    cand = [(h, p) for h, p in nets.get(net, [])
            if h is not own and h.size >= 3 and not is_connector(h) and not is_resistor_array(h)
            and not is_enable(p) and p.number not in h.taps]                  # F49
    pw = [(h, p) for h, p in cand if p.pin_type in ("power_in", "power_out") or is_source(h)]
    return pw or cand


# ------------------------------------------------------------------ net length

def hpwl(board: Board) -> dict:
    out = {"signal": 0.0, "power": 0.0, "ground": 0.0, "mst_signal": 0.0, "by_class": {}}
    nets = board.nets()
    for net, pads in nets.items():
        pts = [(p.x, p.y) for _, p in pads]
        if len(pts) < 2:
            continue
        xs, ys = [x for x, _ in pts], [y for _, y in pts]
        v = (max(xs) - min(xs)) + (max(ys) - min(ys))
        cat = "ground" if is_ground(net) else "power" if _is_power_net(net, nets) else "signal"
        out[cat] += v
        if cat == "signal":
            out["mst_signal"] += _mst(pts)
        c = board.net_class.get(net, "Default")
        out["by_class"][c] = round(out["by_class"].get(c, 0) + v, 2)
    return out


def _mst(pts: list[tuple[float, float]]) -> float:
    if len(pts) > 60:
        return 0.0
    inside, total = {0}, 0.0
    best = {i: math.dist(pts[0], pts[i]) for i in range(1, len(pts))}
    while best:
        i = min(best, key=best.get)
        total += best.pop(i)
        inside.add(i)
        for j in best:
            best[j] = min(best[j], math.dist(pts[i], pts[j]))
    return total


# ------------------------------------------------------------------ constraints

def _expand(board: Board, pats) -> set[str]:
    pats = [pats] if isinstance(pats, str) else pats
    refs = [h.ref for h in board.footprints]
    return {r for p in pats for r in refs if fnmatch.fnmatchcase(r, p)}


def applicable(board: Board, rules: dict | None) -> tuple[dict, list[str]]:
    """F73: the rules without the constraints that name a part or a pad that is not on the board (a rules file written
    before the parts are there, or a part taken out of the schematic), and what to say of each. As with the "decoupling"
    ones: they stopped everything, with an error that gave only the reference. A "separate" goes on with the rest of
    its names. Patterns that match nothing are not told."""
    rules = rules or {}
    there = {f.ref: f for h in board.footprints for f, *_ in h.twins or ()} | board.by_ref()     # F64: also those joined

    def missing(name: str) -> str | None:
        ref, _, n = name.partition(":")
        if ref not in there:
            return f"{ref} is not on the board"
        h = there[ref]                                           # (a joined pair: "R3:R4/" is one of the two, whole)
        if not n or h.twins and n.endswith("/") or any(p.number in (n, f"{ref}/{n}") for p in h.pads):
            return None
        return f"{name} is not a pad on the board"

    kept, said = [], []
    for r in rules.get("constraints", []):
        t = r["type"]
        if t == "separate":
            sides = {k: [r[k]] if isinstance(r[k], str) else r[k] for k in "ab"}
            lost = {x: m for k in "ab" for x in sides[k] if (":" in x or not set("*?[") & set(x)) and (m := missing(x))}
            sides = {k: [x for x in v if x not in lost] for k, v in sides.items()}
            if lost:
                on = all(sides.values())
                said.append(f'"separate" rule: {", ".join(dict.fromkeys(lost.values()))}; '
                            + ("applied to the others it names" if on else "not applied"))
                if not on:
                    continue
                r = {**r, **sides}
        else:
            names = [r[k] for k in {"near": ("a", "b"), "outside": ("footprint",), "edge": ("ref",),
                                    "side": ("ref",)}.get(t, ()) if k in r]
            why = [m for x in names if (m := missing(x))]
            if t == "edge" and board.outline is None:
                why.append("the board has no outline")
            if why:
                said.append(f'"{t}" rule {"–".join(names)}: {", ".join(dict.fromkeys(why))}; not applied')
                continue
        kept.append(r)
    return ({**rules, "constraints": kept} if said else rules), said


def _geom(board: Board, ref: str):
    hs = board.by_ref()
    if ":" in ref:
        r, n = ref.split(":", 1)
        return part_geom(hs[r], n)
    return hs[ref].body(0)


def part_geom(h: Footprint, n: str):
    """Pad `n` of `h`; "R4/" is the whole of R4, one of the two parts of a pair placed as one (F64)."""
    if h.twins and n.endswith("/"):
        from .pairs import split
        return next(f.body(0) for f in split(h) if f.ref == n[:-1])
    return next(p.polygon() for p in h.pads if p.number == n)


def _copper(board: Board, specs, exclude: set[str] = frozenset()):
    """Copper of a list of "REF", "REF:PAD" or patterns ("U*"), without the footprints in `exclude`."""
    from shapely.ops import unary_union
    hs = board.by_ref()
    specs = [specs] if isinstance(specs, str) else specs
    g = []
    for sp in specs:
        if ":" in sp:
            r, n = sp.split(":", 1)
            g += [p.polygon() for p in hs[r].pads if p.number == n and p.copper]
        else:
            g += [p.polygon() for x in _expand(board, sp) if x not in exclude for p in hs[x].pads if p.copper]
    return unary_union(g)


def _named_pads(h: Footprint, specs, exclude: set[str] = frozenset()) -> list[Pad]:
    """Copper pads of `h` that a list of "REF", "REF:PAD" or patterns names (as `_copper`)."""
    if h.twins:                     # F64: "R4/1" is pad 1 of R4, one of its two parts
        return [p for f, *_ in h.twins for q in _named_pads(f, specs, exclude)
                for p in h.pads if p.number == f"{f.ref}/{q.number}"]
    key = "named", specs if isinstance(specs, str) else tuple(specs), h.ref in exclude
    if key not in h._boxes:                              # (kept in the part, like its shapes: F81; not to be changed)
        out = h._boxes[key] = []
        for sp in [specs] if isinstance(specs, str) else specs:
            r, _, n = sp.partition(":")
            if n and r == h.ref:
                out += [p for p in h.pads if p.copper and p.number == n and p not in out]
            elif not n and h.ref not in exclude and fnmatch.fnmatchcase(h.ref, sp):
                out += [p for p in h.pads if p.copper and p not in out]
    return h._boxes[key]


def separations(h: Footprint, rules: dict | None, others: list[Footprint]) -> list[tuple]:
    """F57: the "separate" constraints that affect `h`, on either side of them, against the parts of `others` (the ones
    placed so far): ("separate", numbers of its pads, copper to keep away from, min, whom). Same reading as `_constraint`."""
    out = []
    for r in (rules or {}).get("constraints", []):
        if r["type"] != "separate":
            continue
        own = {sp.split(":")[0] for sp in ([r["a"]] if isinstance(r["a"], str) else r["a"])}
        for mine, my_ex, theirs, their_ex in ((r["a"], frozenset(), r["b"], own), (r["b"], own, r["a"], frozenset())):
            pads = _named_pads(h, mine, my_ex)
            if not pads:
                continue
            g = [p.polygon() for o in others if o.ref != h.ref for p in _named_pads(o, theirs, their_ex)]
            if g:
                whom = theirs if isinstance(theirs, str) else ", ".join(theirs)
                out.append(("separate", frozenset(p.number for p in pads), unary_union(g), r["min"], whom))
    return out


def separation(h: Footprint, r: tuple) -> float:
    """mm from the copper of `h` that the constraint `r` of `separations` names to what it must keep away from."""
    return min(p.polygon().distance(r[2]) for p in h.pads if p.copper and p.number in r[1])


def outside_zone(board: Board, r: dict):
    """Geometry of an "outside" constraint: `rect` or the courtyard of `footprint`, grown by `margin` mm."""
    if "footprint" in r:
        h = board.by_ref()[r["footprint"]]
        z = h.courtyard if h.courtyard is not None else h.body(0)
    else:
        z = box(*r["rect"])
    return z.buffer(r.get("margin", 0.0), join_style="mitre") if r.get("margin") else z


def refs_of(board: Board, r: dict) -> set[str]:
    """References a constraint with `refs` (patterns) and `except` applies to."""
    return _expand(board, r.get("refs", ["*"])) - _expand(board, r.get("except", [])) - {r.get("footprint")}


def _constraint(board: Board, r: dict) -> dict:
    t = r["type"]
    detail = why = None
    if t == "near":
        d = _geom(board, r["a"]).distance(_geom(board, r["b"]))
        ex = max(0.0, d - r["max"])
    elif t == "separate":
        own = {sp.split(":")[0] for sp in ([r["a"]] if isinstance(r["a"], str) else r["a"])}
        ga, gb = _copper(board, r["a"]), _copper(board, r["b"], exclude=own)
        d = ga.distance(gb) if not ga.is_empty and not gb.is_empty else math.inf
        ex = max(0.0, r["min"] - d)
    elif t == "outside":
        z = outside_zone(board, r)
        hs = board.by_ref()
        inside = {x: hs[x].body(0).intersection(z).area for x in refs_of(board, r)
                  if hs[x].pads and hs[x].body(0).intersects(z)}
        inside = {x: a for x, a in inside.items() if a > 1e-3}
        d = round(sum(inside.values()), 3)                 # mm² inside the zone
        ex = math.sqrt(d)
        detail = sorted(inside)
    elif t == "barrier":
        from .barriers import Barrier
        b = Barrier(board, r)
        inside = {h.ref: a for h in board.footprints if h.pads and (a := b.intrusion(h, board.footprints)) > 1e-4}
        d = round(sum(inside.values()), 3)                 # mm² of pads in the forbidden area (or in the moat)
        ex = math.sqrt(d)
        detail = sorted(inside)
        hs = board.by_ref()
        why = {x: b.reason(hs[x], board.footprints) or "inside the strip" for x in detail}
    elif t == "edge":
        x0, y0, x1, y1 = board.outline.bounds
        cx0, cy0, cx1, cy1 = board.by_ref()[r["ref"]].body(0).bounds
        d = {"top": cy0 - y0, "bottom": y1 - cy1, "left": cx0 - x0, "right": x1 - cx1}[r["edge"]]
        ex = max(0.0, d - r.get("max", 1.0))
    elif t == "zone":
        z = box(*r["rect"])
        d = max((z.exterior.distance(_point(v)) for x in _expand(board, r["refs"])
                 for v in board.by_ref()[x].body(0).exterior.coords if not z.contains(_point(v))), default=0.0)             if all(board.by_ref()[x].body(0).geom_type == "Polygon" for x in _expand(board, r["refs"])) else 0.0
        ex = d
    elif t == "side":
        d = 0.0 if board.by_ref()[r["ref"]].side == r["side"] else 1.0
        ex = d * 10
    else:
        raise ValueError(f"unknown constraint: {t}")
    out = {**r, "measured": round(d, 3), "excess": round(ex, 3)}
    if detail is not None:
        out["inside"] = detail
    if why:
        out["why"] = why
    return out


def _point(v):
    from shapely.geometry import Point
    return Point(v)
