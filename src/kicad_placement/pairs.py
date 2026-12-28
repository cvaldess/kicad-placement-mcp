"""F64: the series parts of a differential pair, side by side.

A resistor on each line of a USB pair, a capacitor on each line of a PCIe one: placed one at a time, nothing kept them
together (issue #2: 3.3 mm apart, one 3.3 mm further along; on a private board, 5.9 mm apart with another pair between
them). In the 71 pairs of KiCad's demo boards, and in the 11 of six other boards, they are parallel, the same way round,
level to 0.02 mm, and as close as their courtyards let them, or up to 1.1 mm more.

`find` tells the pairs by the names of their nets, as KiCad does (`complements`). `place` then handles each one as a
single rigid part of four pads (`weld`, with the two parts in `Footprint.twins`), tried in both orders (`flipped`: the P
line on one side or on the other), and takes it apart at the end (`split`). Every step of the placer moves the two at
once without knowing it. `apart` measures those that are not side by side.
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass, replace

import shapely
from shapely.geometry import box

from .model import NM, Board, Footprint, Pad, _cos_sin, is_ground
from .verify import _is_power_net, fb_pin, gate_pin, rf_chains, rf_series_ends

PREFIXES = ("R", "C", "FB")
LEVEL = 0.1          # mm: how far along its axis a part may be from the other one and still be beside it
GAP = 1.5            # mm: the same, between their courtyards (the designers: 0 to 1.1)
ROUND = 0.1          # mm: the distance between their centres is rounded up to this

_SIGN = re.compile(r"(.*)([+\-PNMpnm])([0-9_]*\)?)", re.S)
_OTHER = {"+": "-", "-": "+", "P": "NM", "N": "P", "M": "P", "p": "nm", "n": "p", "m": "p"}


def complements(net: str) -> list[str]:
    """The names the other line of a pair may have: the last sign (+ or -) or letter (P, N or M) changed, with only
    digits and underscores after it, as KiCad takes them, and DP with DM too. Also inside the name KiCad gives a net
    without a label (`Net-(U1-USB_DP)`). Not when nothing is left without the sign (`Net-(U2A-+)`, the input of an op
    amp), nor for the ball or the port of an IC (`PadP1` and `PadN1`, `PP12` and `PN12`)."""
    if (m := _SIGN.fullmatch(net)) is None:
        return []
    stem, sign, end = m.groups()
    name = stem.rsplit("/", 1)[-1]
    if name.startswith("Net-("):
        name = name.rsplit("-", 1)[-1]
    if not any(c.isalnum() for c in name) or (end.strip("_)") and re.fullmatch(r"P|GPIO|Pad[A-Z]?", name)):
        return []
    return [stem + x + end for x in _OTHER[sign]]


@dataclass(frozen=True)
class Pair:
    a: str
    b: str
    pads: tuple[tuple[str, str], tuple[str, str]]    # the pad of `a` and that of `b` on each side

    def turned(self) -> "Pair":
        """The same one, seen from `b`."""
        return Pair(self.b, self.a, tuple((q, p) for p, q in self.pads))


def _far(h: Footprint, p: Pad) -> Pad:
    return h.pads[1] if h.pads[0] is p else h.pads[0]


def _alike(h: Footprint, m: Footprint) -> bool:
    return h.value == m.value and h.library == m.library


def _meet(a: str, b: str, nets: dict, skip: frozenset, depth: int = 2) -> bool:
    """Whether the nets `a` and `b` go on together: by their names, to one same part, or through another two alike (the
    capacitor behind each resistor, on nets nobody named)."""
    if b in complements(a):
        return True
    pa, pb = ([(h, p) for h, p in nets.get(n, []) if h.ref not in skip] for n in (a, b))
    if {h.ref for h, _ in pa} & {h.ref for h, _ in pb}:
        return True
    return depth > 0 and any(len(h.pads) == len(m.pads) == 2 and _alike(h, m) and h.ref[:1] == m.ref[:1]
                             and _meet(_far(h, p).net, _far(m, q).net, nets, skip | {h.ref, m.ref}, depth - 1)
                             for h, p in pa for m, q in pb)


def _name(h: Footprint) -> tuple:
    """Which of the two goes first: the same one in every copy of a repeated sheet (M8), by its symbol."""
    return (h.path.rsplit("/", 1)[1] if h.path.count("/") >= 2 else "", len(h.ref), h.ref)


def find(board: Board) -> list[Pair]:
    """The pairs of series parts (resistors, capacitors or ferrites, alike and on the same side of the board), one on
    each line of a differential pair: their nets have complementary names on one side, and on the other too or they go
    on together (`_meet`). Not a part from one line to the other, nor one that could go with two, nor those another
    criterion places: at an FB or control pin (F8, F24), on an RF line (M6, M9)."""
    nets = board.nets()
    at: dict[str, list[tuple[Footprint, Pad]]] = {}
    for h in board.footprints:
        pre = re.match(r"[A-Za-z]+", h.ref)
        if pre is None or pre.group(0) not in PREFIXES or len(h.pads) != 2 or h.pads[0].net == h.pads[1].net:
            continue
        if any(not p.net or p.net.startswith("unconnected-") or is_ground(p.net) or _is_power_net(p.net, nets)
               for p in h.pads) or h.pads[1].net in complements(h.pads[0].net):
            continue
        for p in h.pads:
            at.setdefault(p.net, []).append((h, p))
    mates: dict[str, dict[str, tuple]] = {}
    for net, here in at.items():
        for other in complements(net):
            for h, p in here:
                for m, q in at.get(other, []):
                    o, r = _far(h, p), _far(m, q)
                    if h.ref == m.ref or h.side != m.side or not _alike(h, m) or o.net == r.net:
                        continue
                    skip = frozenset((h.ref, m.ref))
                    if _meet(o.net, r.net, nets, skip) and (r.net in complements(o.net)
                                                            or _meet_part(p.net, q.net, nets, skip)):
                        mates.setdefault(h.ref, {})[m.ref] = ((p.number, q.number), (o.number, r.number))
                        mates.setdefault(m.ref, {})[h.ref] = ((q.number, p.number), (r.number, o.number))
    if not mates:
        return []
    hs = board.by_ref()
    rf = {h.ref for c in rf_chains(board, nets) for h in c.parts()}

    def elsewhere(h: Footprint) -> bool:
        return h.ref in rf or rf_series_ends(h, nets) is not None or any(
            fb_pin(p.net, nets) is not None or gate_pin(h, p, nets) is not None for p in h.pads)

    out = []
    for r, found in mates.items():
        m = next(iter(found))
        if len(found) == 1 and len(mates[m]) == 1 and _name(hs[r]) < _name(hs[m]) \
                and not elsewhere(hs[r]) and not elsewhere(hs[m]):
            out.append(Pair(r, m, found[m]))
    return sorted(out, key=lambda x: (len(x.a), x.a))


def _meet_part(a: str, b: str, nets: dict, skip: frozenset) -> bool:
    return bool({h.ref for h, _ in nets.get(a, []) if h.ref not in skip}
                & {h.ref for h, _ in nets.get(b, []) if h.ref not in skip})


# ------------------------------------------------------------------ where one is, seen from the other

def _middle(h: Footprint) -> tuple[float, float]:
    return (h.pads[0].x + h.pads[1].x) / 2, (h.pads[0].y + h.pads[1].y) / 2


def _axis(h: Footprint, number: str) -> tuple[float, float]:
    """The direction from the pad `number` of `h` to the other one."""
    p = next(p for p in h.pads if p.number == number)
    o = _far(h, p)
    d = math.dist((p.x, p.y), (o.x, o.y)) or 1.0
    return (o.x - p.x) / d, (o.y - p.y) / d


def _reach(h: Footprint, n: tuple[float, float], g=None) -> tuple[float, float]:
    """From where to where `h` goes in the direction `n`, from the middle of its pads."""
    x, y = _middle(h)
    d = [(u - x) * n[0] + (v - y) * n[1] for u, v in shapely.get_coordinates(h.body() if g is None else g)]
    return min(d), max(d)


def offset(h: Footprint, m: Footprint, pair: Pair) -> tuple[float, float] | None:
    """(mm that `m` is further along the axis of `h`, mm between their courtyards across it), or None if they are not
    parallel and the same way round."""
    u, v = _axis(h, pair.pads[0][0]), _axis(m, pair.pads[0][1])
    if u[0] * v[0] + u[1] * v[1] < math.cos(math.radians(1.0)):
        return None
    (x, y), (z, w), n = _middle(h), _middle(m), (-u[1], u[0])
    along, across = (z - x) * u[0] + (w - y) * u[1], (z - x) * n[0] + (w - y) * n[1]
    a, b = _reach(h, n), _reach(m, n)
    return along, (across + b[0] - a[1]) if across > 0 else (a[0] - across - b[1])


def beside(h: Footprint, m: Footprint, pair: Pair) -> bool:
    d = offset(h, m, pair)
    return d is not None and h.side == m.side and abs(d[0]) <= LEVEL and d[1] <= GAP


def apart(board: Board) -> list[dict]:
    """The pairs whose parts are not side by side: how far one is from the other (centre to centre) and, if they are
    parallel, how much further along."""
    hs, out = board.by_ref(), []
    for pair in find(board):
        h, m = hs[pair.a], hs[pair.b]
        if not beside(h, m, pair):
            d = offset(h, m, pair)
            out.append({"a": h.ref, "b": m.ref, "mm": round(math.dist(_middle(h), _middle(m)), 2),
                        "along": None if d is None else round(abs(d[0]), 2)})
    return out


# ------------------------------------------------------------------ the two as one part

def _distance(board: Board, h: Footprint, m: Footprint, n: tuple[float, float]) -> float:
    """Between the centres of `h` and `m`, `m` in the direction `n`: courtyard against courtyard, or the clearance of
    their nets between their pads if that is more."""
    clearance = max(board.clearance(p.net) for p in h.pads + m.pads)
    pads = [shapely.union_all([p.polygon() for p in x.pads]) for x in (h, m)]
    d = max(_reach(h, n)[1] - _reach(m, n)[0], _reach(h, n, pads[0])[1] - _reach(m, n, pads[1])[0] + clearance)
    return round(math.ceil((d - 1e-6) / ROUND) * ROUND, NM)


def _next_to(board: Board, h: Footprint, m: Footprint, pair: Pair, side: int, more: float = 0.0) -> Footprint:
    """`m` beside `h`, on its left (`side` 1) or on its right (-1), the same way round; `more` mm farther."""
    u, v = _axis(h, pair.pads[0][0]), _axis(m, pair.pads[0][1])
    turn = math.degrees(math.atan2(v[1], v[0]) - math.atan2(u[1], u[0]))     # y down: KiCad turns the other way
    m = m.move_to(m.x, m.y, round(m.angle + turn, 3) % 360)
    n = (-u[1] * side, u[0] * side)
    d, (x, y), (z, w) = _distance(board, h, m, n) + more, _middle(h), _middle(m)
    return m.move_to(round(m.x + x + n[0] * d - z, NM), round(m.y + y + n[1] * d - w, NM))


def sites(board: Board, h: Footprint, m: Footprint, pair: Pair) -> list[tuple[float, Footprint]]:
    """Where `m` would be beside `h`, that does not move: [(mm farther than as close as it can be, `m` there)]."""
    m = m.with_room()                                       # F89
    return [(k * ROUND, _next_to(board, h, m, pair, side, k * ROUND)) for k in range(round(GAP / ROUND) + 1)
            for side in (1, -1)]


def _weld(h: Footprint, m: Footprint, x: float, y: float, angle: float, twins=None) -> Footprint:
    """`h` and `m` where they are, as one part with its origin at (x, y) and the reference of `h`. Its pads are
    "R3/1", "R3/2", "R4/1" and "R4/2". `twins`: the two as they were on the board."""
    c, s = _cos_sin(angle)

    def local(f):
        dx, dy = f.x - x, f.y - y
        return round(dx * c - dy * s, NM), round(dx * s + dy * c, NM), round((f.angle - angle) % 360, NM)
    yards = [f.courtyard if f.courtyard is not None else f.body() for f in (h, m)]
    yard = shapely.union_all(yards)
    if yards[0].distance(yards[1]) < 2 * ROUND:             # nothing goes between them: one box, quicker to try
        z = shapely.transform(yard, lambda q: _turned(q, x, y, c, s))
        b = box(*z.bounds)
        yard = shapely.transform(b, lambda q: _turned(q, x, y, c, -s))
    return replace(h, x=x, y=y, angle=angle % 360, courtyard=yard,
                   pads=[replace(p, number=f"{f.ref}/{p.number}") for f in (h, m) for p in f.pads],
                   twins=tuple((was, *local(f)) for was, f in zip(twins or (h, m), (h, m))))


def _turned(q, x: float, y: float, c: float, s: float):
    d = q - (x, y)
    d[:, 0], d[:, 1] = d[:, 0] * c - d[:, 1] * s + x, d[:, 0] * s + d[:, 1] * c + y
    return d.round(NM)


def join(board: Board, h: Footprint, m: Footprint, pair: Pair, keep: bool = False) -> Footprint:
    """The pair as one part, half way between the two. `keep`: as they are (they are side by side), instead of as close
    as they can be."""
    (x, y), (z, w) = _middle(h), _middle(m)
    x, y = round((x + z) / 2, NM), round((y + w) / 2, NM)
    if keep:
        return _weld(h, m, x, y, h.angle)
    f = h.with_room().move_to(0.0, 0.0, 0.0)             # F89
    g = _next_to(board, f, m.with_room(), pair, 1)
    (a, b), (c, d) = _middle(f), _middle(g)
    return _weld(f, g, round((a + c) / 2, NM), round((b + d) / 2, NM), 0.0, twins=(h, m)).move_to(x, y, h.angle)


def split(c: Footprint) -> list[Footprint]:
    """The two parts of `c` where it is (the very ones of the board if they have not moved)."""
    cs, sn = _cos_sin(c.angle)
    out = []
    for was, lx, ly, turn in c.twins:
        x, y = round(c.x + lx * cs + ly * sn, NM), round(c.y - lx * sn + ly * cs, NM)
        a = round((c.angle + turn) % 360, NM) % 360
        same = math.dist((x, y), (was.x, was.y)) < 2e-6 and abs((a - was.angle + 180) % 360 - 180) < 1e-4
        out.append(was if same else was.move_to(x, y, a))
    return out


def flipped(c: Footprint) -> Footprint:
    """The pair with each part where the other one was, the same way round: the P line on the other side."""
    h, m = split(c)
    (x, y), (z, w) = _middle(h), _middle(m)
    f = _weld(h.move_to(round(h.x + z - x, NM), round(h.y + w - y, NM)),
              m.move_to(round(m.x + x - z, NM), round(m.y + y - w, NM)), c.x, c.y, c.angle, twins=[t[0] for t in c.twins])
    return replace(f, homes=c.homes)                         # F75: at the same pins


def like(c: Footprint, other: Footprint) -> Footprint:
    """`c` with its two parts in the order of those of `other`, the same pair in another copy of the sheet (M8)."""
    if not c.twins or not other.twins:
        return c
    (ax, ay), (bx, by) = ((f.twins[1][1] - f.twins[0][1], f.twins[1][2] - f.twins[0][2]) for f in (c, other))
    return c if ax * bx + ay * by >= 0 else flipped(c)


# ------------------------------------------------------------------ the rules, for the two as one part

def tied_by_rules(rules: dict, pairs: list[Pair]) -> list[Pair]:
    """The pairs the rules leave as such: not one of whose parts is an obstacle, a capacitor or half of a barrier's
    side by name."""
    from .verify import overlap_exempt
    loose = set(overlap_exempt(rules)[0]) | set(rules.get("decoupling") or {}) \
        | {str(v).split(":")[0] for v in (rules.get("decoupling") or {}).values()}
    sides = [r.get("footprints") or [] for r in rules.get("constraints", []) if r["type"] == "barrier"]
    loose |= {r["footprint"] for r in rules.get("constraints", []) if r["type"] == "outside" and "footprint" in r}
    return [x for x in pairs if x.a not in loose and x.b not in loose and all((x.a in s) == (x.b in s) for s in sides)]


def joined_rules(rules: dict, pairs: list[Pair]) -> dict:
    """The rules with each pair as one part: a "near" names the pad or the part inside it ("R3:R4/1", "R3:R4/"), and
    where one of the two has to be ("zone") or not to be ("outside"), both. A "separate" is read pad by pad
    (`verify._named_pads`)."""
    from fnmatch import fnmatchcase
    whole = {r: x.a for x in pairs for r in (x.a, x.b)}

    def spec(s: str) -> str:
        ref, _, n = s.partition(":")
        return f"{whole[ref]}:{ref}/{n}" if ref in whole else s

    def names(r: dict, ref: str) -> bool:
        pats, no = ([v] if isinstance(v, str) else v for v in (r.get("refs", ["*"]), r.get("except", [])))
        return any(fnmatchcase(ref, p) for p in pats) and not any(fnmatchcase(ref, p) for p in no)

    out = []
    for r in rules.get("constraints", []):
        if r["type"] == "near":
            a, b = (whole.get(r[k].split(":")[0]) for k in "ab")
            if a is not None and a == b:                       # between the two: side by side is what it was after
                continue
            r = {**r, "a": spec(r["a"]), "b": spec(r["b"])}
        elif r["type"] in ("zone", "outside"):
            out += [{**{k: v for k, v in r.items() if k != "except"}, "refs": [x.a]} for x in pairs
                    if names(r, x.b) and not names(r, x.a)]
        out.append(r)
    return {**rules, "constraints": out}


def unjoined(text: str, pairs: list[Pair]) -> str:
    """`text` with the names of the pads and parts inside each pair as they are on the board."""
    for x in pairs:
        text = re.sub(rf"\b{re.escape(x.a)}:({re.escape(x.a)}|{re.escape(x.b)})/([^\s,;()–]*)",
                      lambda m: m[1] + (f":{m[2]}" if m[2] else ""), text)
    return text


def _owned(items: list, by: dict[str, tuple[str, ...]]) -> list:
    """Tracks or vias, with those of each part of `by` as the routing of those it says instead."""
    return [replace(t, owners=frozenset(x for r in t.owners for x in by.get(r, (r,)))) if t.owners & by.keys() else t
            for t in items]


def joined(board: Board, parts: dict[str, Footprint]) -> Board:
    """`board` with each pair as one part (`parts`: by the reference of its first part). The routing of either is that
    of the pair (`copper.mark_own_routing`, that needs the parts where the tracks end)."""
    from .copper import mark_own_routing
    mark_own_routing(board)
    gone = {c.twins[1][0].ref: (r,) for r, c in parts.items()}
    return replace(board, footprints=[parts.get(h.ref, h) for h in board.footprints if h.ref not in gone],
                   tracks=_owned(board.tracks, gone), vias=_owned(board.vias, gone), routing_marked=True)


def separated(result: Board, board: Board, moved: list[Pair], footprints: list[Footprint]) -> Board:
    """`result` with the parts of each pair apart again (`footprints`) and the routing of `board`. That of a pair that
    moved is the one of both: the two lines are routed again, so neither part is on a track of the other one."""
    both = {r: (x.a, x.b) for x in moved for r in (x.a, x.b)}
    return replace(result, footprints=footprints, tracks=_owned(board.tracks, both), vias=_owned(board.vias, both))
