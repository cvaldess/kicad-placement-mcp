"""F62: the short tracks of a board, laid on F.Cu together.

`local_routing` looks for the way of each track as if it were the only one. In a crowded place that is not enough: on a
private board, the placer took a way of placing seven parts in front of a radio where every track but one had a route of
its own, and three of them could not be laid once the others were there. `passes` (F59) sees it only where the tracks go
between two pads.

Here the tracks are laid together. First each one alone: straight and with one stretch at 45° if that is free, or on the
grid. Those that do not run into another one stay so. The others are laid one by one, the shortest first, each keeping
its clearance from those already there. One that finds no way, or only one over LONGER mm longer, lifts one of those in
the way it would have alone, if that is enough, or all of them, to be laid again; each may do so up to RIPS times. What is
left without a way needs a via or another layer.

It is not a router for the board: straight and 45° tracks on a grid of GRID mm, only between pads up to NEAR mm apart. But
it keeps the real rules: the clearance of each net's class and a track of NECK mm, what a designer narrows one to next to
a fine-pitch IC, or the board's if that is wider. Checked against eight boards already routed, seven of them private: the
1139 short tracks that run whole on F.Cu there also find their way here, all together, but for two that go round by 8 and
9 mm on the board too.
"""
from __future__ import annotations

import math
from collections import Counter
from dataclasses import dataclass, field

import numpy as np
import shapely

from .local_routing import Window, _centres, on_front, path
from .model import Board, Footprint, Pad, is_ground

NEAR = 6.0             # mm between two pads: the tracks looked at (as `verify.FAN_RADIUS`)
GRID = 0.025           # mm: with 0.05, a track in a pass as wide as it needs was not found
NECK = 0.15            # mm
LONGER = 3.0           # mm: a way this much longer than alone is no way: a designer takes a via
RIPS = 2               # times a track may lift the others
AROUND = 2.0           # mm round the pads where a way is looked for: one that goes farther out is over LONGER
EDGE = 0.2             # mm from the board's edge to a track
CUT = 0.015            # mm a step of the grid may cut from a corner, both sides together: under half a cell each


def left_out(board: Board, assigned: dict[str, str], rules: dict) -> list[dict]:
    """The short tracks that need a via or another layer: {"track", "mm" (the way it would have alone, None if not even
    so), "with" (the tracks laid where it would go)}."""
    todo = lay(board, links(board, assigned, tied_pads(board, rules)))
    return [{"track": q.name, "mm": None if q.alone is None else round(q.alone, 2), "with": [o.name for o in q.over]}
            for q in todo if q.mm is None]


@dataclass
class Link:
    """A track to lay, from pad `a` to pad `b` of the same net."""
    net: str
    a: tuple[Footprint, Pad]
    b: tuple[Footprint, Pad]
    alone: float | None = None           # mm, with no other track there; None if not even so
    mm: float | None = None              # mm, with the others
    line: list[tuple[float, float]] = field(default_factory=list)
    over: list["Link"] = field(default_factory=list)      # left out: the tracks laid where it would go

    @property
    def name(self) -> str:
        return " → ".join(f"{h.ref}:{p.number}" for h, p in (self.a, self.b))

    @property
    def left_out(self) -> bool:
        """It has a way alone, but not with the others."""
        return self.alone is not None and self.mm is None


def filtered(board: Board, nets: dict) -> set[str]:
    """The nets with only one IC on them and two-pad parts (`verify.own_nets`)."""
    from .verify import is_fanned, own_nets
    return set().union(*(own_nets(h, nets) for h in board.footprints if is_fanned(h)), set())


def links(board: Board, assigned: dict[str, str], ties=(), own: set[str] | None = None, only=None) -> list[Link]:
    """The short tracks of the board on F.Cu: the shortest tree of each signal, and of each net with only one IC on it and
    two-pad parts (a filtered supply), but for its stretches over NEAR; on a rail, each decoupling capacitor to its pin
    (`assigned`): the rest comes by another layer. And `ties`: pairs of (ref, pad number). `own`: `filtered`, if already
    known; `only`: the nets to look at."""
    from .verify import _is_power_net
    nets, hs = board.nets(), board.by_ref()
    own = filtered(board, nets) if own is None else own
    pairs: dict[frozenset, Link] = {}

    def add(net, a, b):
        key = frozenset((x[0].ref, x[1].number, x[1].x, x[1].y) for x in (a, b))
        if a[0] is not b[0] and len(key) == 2 and a[1].polygon().distance(b[1].polygon()) <= NEAR:
            pairs.setdefault(key, Link(net, a, b))

    for net, pads in nets.items():
        if is_ground(net) or only is not None and net not in only:
            continue
        pads = [(h, p) for h, p in pads if p.copper and on_front(p)]
        if net in own or not _is_power_net(net, nets):
            for a, b in _tree(pads):
                add(net, a, b)
        else:
            for h, p in pads:
                ref, _, n = assigned.get(h.ref, "").partition(":")
                if ref in hs and (pin := next((q for q in hs[ref].pads if q.number == n and q.net == net), None)):
                    if on_front(pin):
                        add(net, (hs[ref], pin), (h, p))
    for a, b in ties:
        if a[0] not in hs or b[0] not in hs:
            continue
        (ha, pa), (hb, pb) = ((hs[ref], next(p for p in hs[ref].pads if p.number == n)) for ref, n in (a, b))
        if (only is None or pa.net in only) and pa.net and pa.net == pb.net and not is_ground(pa.net) and on_front(pa) and on_front(pb):
            add(pa.net, (ha, pa), (hb, pb))
    return list(pairs.values())


def tied_pads(board: Board, rules: dict) -> list[tuple]:
    """The pads of the "near" rules between two pads of one net, for `links`."""
    hs, out = board.by_ref(), []
    for r in rules.get("constraints", []):
        if r["type"] == "near" and ":" in r["a"] and ":" in r["b"]:
            a, b = (tuple(r[k].split(":", 1)) for k in "ab")
            if all(ref in hs and any(p.number == n for p in hs[ref].pads) for ref, n in (a, b)):
                out.append((a, b))
    return out


def _tree(pads: list) -> list[tuple]:
    """The shortest tree that joins `pads` (centre to centre)."""
    if len(pads) < 2:
        return []
    xy = np.array([(p.x, p.y) for _, p in pads])
    best, frm, out = np.hypot(*(xy - xy[0]).T), np.zeros(len(pads), dtype=int), []
    best[0] = -1.0
    for _ in range(len(pads) - 1):
        k = int(np.argmin(np.where(best < 0, np.inf, best)))
        out.append((pads[frm[k]], pads[k]))
        d = np.hypot(*(xy - xy[k]).T)
        closer = (best >= 0) & (d < best)
        best[closer], frm[closer] = d[closer], k
        best[k] = -1.0
    return out


class _Area(Window):
    """The surroundings of one link, for `path`: what is in the way of its track, with its net's clearance."""

    def __init__(self, box, grid: float):
        self.step = grid
        self.kx, self.ky = math.floor(box[0] / grid), math.floor(box[1] / grid)
        self.nx, self.ny = math.ceil(box[2] / grid) - self.kx, math.ceil(box[3] / grid) - self.ky
        self.box = shapely.box(*box)

    def add(self, m: np.ndarray, stamp: tuple[int, int, np.ndarray]):
        """`m` |= the cells of `stamp`."""
        j, i, cells = stamp[0] - self.ky, stamp[1] - self.kx, stamp[2]
        j0, i0 = max(0, -j), max(0, -i)
        j1, i1 = min(cells.shape[0], self.ny - j), min(cells.shape[1], self.nx - i)
        if j1 > j0 and i1 > i0:
            m[j + j0:j + j1, i + i0:i + i1] |= cells[j0:j1, i0:i1]


def _stamp(name, g, r: float, grid: float, kept: dict) -> tuple[int, int, np.ndarray]:
    """The cells of the grid within `r` of `g`, that is always the same for a `name`: (row and column of the first one,
    cells)."""
    key = name, round(r, 6)
    if key not in kept:
        g = g.buffer(r, quad_segs=4)
        x0, y0, x1, y1 = (math.floor(c / grid) for c in g.bounds)
        kept[key] = y0, x0, shapely.contains_xy(g, *_centres(x0, y0, 0, y1 - y0 + 1, 0, x1 - x0 + 1, grid))
    return kept[key]


def _pads(h: Footprint) -> list[tuple]:
    """The pads of `h` on the front copper, as (what it is and where, its net or a name for none, its shape, how far from
    it the track that leaves the next one, along its middle, goes): a clearance over that would shut the pins of a finer
    pitch than the board's rules allow for."""
    if "joint" not in h._boxes:                      # (kept in the part, like its shapes)
        room = [math.inf] * len(h.pads)
        if len(h.pads) >= 3:
            d = shapely.distance(np.array([p.polygon() for p in h.pads])[:, None],
                                 np.array([shapely.Point(p.x, p.y) for p in h.pads])[None])
            np.fill_diagonal(d, np.inf)
            room = [max(0.0, float(m) - GRID) for m in d.min(axis=1)]
        h._boxes["joint"] = [((h.ref, i, h.x, h.y, h.angle), p.net or f"__{h.ref}:{p.number}", p.polygon(), r)
                             for i, (p, r) in enumerate(zip(h.pads, room)) if p.copper and on_front(p)]
    return h._boxes["joint"]


def _direct(a, b) -> list:
    """The two ways between pads `a` and `b` with one straight stretch and one at 45°, from where they face each other."""
    def facing(a0, a1, b0, b1):
        if a1 < b0 or b1 < a0:
            return (a1, b0) if a1 < b0 else (a0, b1)
        return ((max(a0, b0) + min(a1, b1)) / 2,) * 2
    (ax0, ay0, ax1, ay1), (bx0, by0, bx1, by1) = a.bounds, b.bounds
    (x0, x1), (y0, y1) = facing(ax0, ax1, bx0, bx1), facing(ay0, ay1, by0, by1)
    d = min(abs(x1 - x0), abs(y1 - y0))
    if d < 1e-6:
        return [[(x1, y1), (x0, y0)]] if (x0, y0) != (x1, y1) else []
    dx, dy = math.copysign(d, x1 - x0), math.copysign(d, y1 - y0)
    return [[(x1, y1), (x0 + dx, y0 + dy), (x0, y0)], [(x1, y1), (x1 - dx, y1 - dy), (x0, y0)]]


def lay(board: Board, todo: list[Link], neck: float | None = None, kept: dict | None = None,
        grid: float = GRID) -> list[Link]:
    """Lays the links together, in place (`alone`, `mm`, `line`), and returns them. `kept`: what was found with the same
    surroundings, from one call to another with the same board, `neck` and `grid`, and other sites."""
    if not todo:
        return todo
    kept = {} if kept is None else kept
    half = (neck or max(min(NECK, board.track), board.min_track)) / 2
    pads = [p for h in board.footprints for p in _pads(h)]
    tree = shapely.STRtree([g for *_, g, _ in pads])
    if board.outline is not None and "inside" not in kept:
        kept["inside"] = board.outline.buffer(-(EDGE + half))
        shapely.prepare(kept["inside"])
    inside = kept.get("inside")
    ends = [(q.a[1].polygon(), q.b[1].polygon()) for q in todo]
    clear = {net: board.clearance(net) for net in {q.net for q in todo}}
    keys, areas, near, alone, lines = [], [], [], [], {}

    def line(way, i):
        """The line of a way of `i`, and a name for it."""
        g = shapely.LineString(way[1]) if len(way[1]) > 1 else ends[i][0].centroid
        return g, kept.setdefault((todo[i].net, shapely.to_wkb(g)), len(kept))

    def wall(i) -> np.ndarray:
        """What is in the way of `i`, but for the other tracks."""
        v = areas[i]
        m = np.zeros((v.ny, v.nx), dtype=bool) if inside is None or inside.covers(v.box) else ~v.mask(inside)
        for name, g, r in near[i]:
            v.add(m, _stamp(name, g, r, grid, kept))
        return m

    def direct(i):
        """The way of `i` past the pads, if one of the direct ones is free: most are, and the grid is slower."""
        g, r = np.array([w[1] for w in near[i]], dtype=object), np.array([w[2] for w in near[i]])
        for pts in _direct(*ends[i]):
            at = shapely.LineString(pts)
            if (inside is None or inside.covers(at)) and (not len(g) or (shapely.distance(at, g) >= r).all()):
                return at.length, pts
        return None

    def by_grid(i):
        key = keys[i], "grid"
        if key not in kept:
            kept[key] = path(areas[i], wall(i), *ends[i])
        return kept[key]
    for i, q in enumerate(todo):
        x0, y0, x1, y1 = shapely.union(*ends[i]).bounds
        v = _Area((x0 - AROUND, y0 - AROUND, x1 + AROUND, y1 + AROUND), grid)
        areas.append(v)
        near.append([(name, g, min(room, max(clear[q.net], board.clearance(net)) + half - CUT / 2)) for name, net, g, room
                     in (pads[k] for k in np.sort(tree.query(v.box.buffer(1.0)))) if net != q.net])
        keys.append(key := (q.net, *(shapely.to_wkb(g) for g in ends[i]), *(w[0] for w in near[i])))
        if key not in kept:
            kept[key] = direct(i) or by_grid(i)
        alone.append(w := kept[key])
        q.alone, q.mm, q.line, q.over = None if w is None else w[0], None, [], []
        if w is not None:
            lines[i] = line(w, i)

    def apart(i, j) -> float:
        return max(clear[todo[i].net], clear[todo[j].net]) + 2 * half - CUT / 2

    def clashes(i, laid) -> list[int]:
        """Those of `laid` that the way `i` has alone runs into."""
        return [j for j in laid if j != i and todo[j].net != todo[i].net
                and laid[j][0].distance(lines[i][0]) < apart(i, j)]

    def past(i, laid, but=None):
        """The way of `i` past the others `laid`, except `but`."""
        there = [(name, g, apart(i, j)) for j, (g, name) in laid.items()
                 if j != but and todo[j].net != todo[i].net and g.distance(areas[i].box) < 1.0]
        key = keys[i], tuple(sorted(name for name, *_ in there))
        if key not in kept:
            m = wall(i)
            for w in there:
                areas[i].add(m, _stamp(*w, grid, kept))
            kept[key] = path(areas[i], m, *ends[i], limit=alone[i][0] + LONGER)
        return kept[key]
    order = sorted(lines, key=lambda i: (alone[i][0], i))
    first = shapely.STRtree([lines[i][0] for i in order])
    crowd = [i for i in order if clashes(i, {j: lines[j] for j in (order[k] for k in first.query(
        lines[i][0], predicate="dwithin", distance=max(clear.values()) + 2 * half))})]
    laid = {i: lines[i] for i in order if i not in set(crowd)}
    for i in crowd:                                  # the grid's way, that goes close to what is there, leaves more room
        alone[i] = by_grid(i) or alone[i]
        lines[i] = line(alone[i], i)
    crowd.sort(key=lambda i: (alone[i][0], i))
    ways, rips, queue, best = dict(enumerate(alone)), Counter(), list(crowd), None
    for _ in range(20 + 6 * len(crowd)):
        if not queue:
            break
        i = queue.pop(0)
        new = past(i, laid)
        if new is None and rips[i] < RIPS:           # it lifts one, if that is enough, or all those it runs into
            rips[i] += 1
            out = clashes(i, laid)
            one = [(w[0], j, w) for j in out if (w := past(i, laid, j)) is not None] if len(out) > 1 else []
            if one:
                _, j, new = min(one)
                out = [j]
            else:
                new = alone[i]
            for j in out:
                del laid[j]
                queue.append(j)
        if new is not None:
            laid[i], ways[i] = line(new, i), new
        loss = len(order) - len(laid), sum(ways[k][0] - alone[k][0] for k in laid)
        if best is None or loss < best[0]:
            best = loss, {k: ways[k] for k in laid}, dict(laid)
    if best is not None:
        ways, laid = best[1:]
    for i in laid:
        todo[i].mm, todo[i].line = ways[i]
    for i in lines.keys() - laid.keys():
        todo[i].over = [todo[j] for j in clashes(i, laid)]
    return todo
