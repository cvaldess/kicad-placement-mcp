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

F65: and is there room for that via? With `vias`, one is looked for at each end of the tracks left out: a stretch from the
pad, or from one already joined to it, up to REACH mm, to where a via of VIA mm fits (the board's, if it is smaller, or the
least it allows, if that is larger), off the pads on either side and with its clearance from everything. The tracks laid may
go another way to make room for it, but none is left out. First the nearest place, then the ones in line with the pad, and
then others all around it, up to PLACES. An end where none fits is shut in: with the parts where they are, there is no way to
route it. Of 79 ends shut in on boards shaken at random, trying every place for the via found one for 2.

F68: the same for the pads whose net goes farther than these tracks, or that have none: the other end of a signal may be
across the board, and nothing above looks at it. With the tracks laid, each one needs a place for a via, or a track that
gets AWAY mm from it on the front, or to a pad of its net that has one (`shut_in`). Nearly all have a straight way there
(`_straight_out`); the others are looked for on the grid, where the tracks laid may move aside too.

It is not a router for the board: straight and 45° tracks on a grid of GRID mm, only between pads up to NEAR mm apart. But
it keeps the real rules: the clearance of each net's class and a track of NECK mm, what a designer narrows one to next to
a fine-pitch IC, or the board's if that is wider. Checked against eight boards already routed, seven of them private: the
1139 short tracks that run whole on F.Cu there also find their way here, all together, but for two that go round by 8 and
9 mm on the board too.
"""
from __future__ import annotations

import math
from collections import Counter
from dataclasses import dataclass, field, replace

import numpy as np
import shapely

from .local_routing import Window, _centres, distances, on_front, path
from .model import Board, Footprint, Pad, is_ground

NEAR = 6.0             # mm between two pads: the tracks looked at (as `verify.FAN_RADIUS`)
GRID = 0.025           # mm: with 0.05, a track in a pass as wide as it needs was not found
NECK = 0.15            # mm
LONGER = 3.0           # mm: a way this much longer than alone is no way: a designer takes a via
WALLS = 256            # areas whose walls are kept: some 80 kB each
RIPS = 2               # times a track may lift the others
AROUND = 2.0           # mm round the pads where a way is looked for: one that goes farther out is over LONGER
EDGE = 0.2             # mm from the board's edge to a track
CUT = 0.015            # mm a step of the grid may cut from a corner, both sides together: under half a cell each
VIA = 0.45             # mm: the smallest via that any fab makes at no extra cost (F65)
REACH = 3.0            # mm from a pad to its via
PLACES = 28            # places tried for it, if the nearest one shuts another track
SPREAD = 0.2           # mm between two of them
AWAY = 2.5             # mm from a pad: a track that gets that far on the front has left, and needs no via there (F68)
RAYS = 16              # the straight ways out of a pad that are tried first, and how long, in mm
STEPS = 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9, 1.0, 1.2, 1.5, 1.8, 2.2, 2.6, 3.0


def left_out(board: Board, assigned: dict[str, str], rules: dict) -> tuple[list[dict], list[dict]]:
    """The short tracks that need a via or another layer: {"track", "mm" (the way it would have alone, None if not even
    so), "with" (the tracks laid where it would go), "vias" (a place for the via of each end, [x, y]; None if there is
    none, F65), "shut" (for each end without one, the tracks that shut it in)}; and the other pads without a way out
    (`shut_in`, F68)."""
    kept: dict = {}
    todo = lay(board, links(board, assigned, tied_pads(board, rules)), kept=kept, vias=True)
    return [{"track": q.name, "mm": None if q.alone is None else round(q.alone, 2), "with": [o.name for o in q.over],
             "vias": {k: None if at is None else [round(c, 3) for c in at] for k, at in q.vias.items()}, "shut": q.shut}
            for q in todo if q.mm is None], [{"pad": q.name, "net": q.net, "with": q.shut[q.name]}
                                             for q in shut_in(board, todo, kept)]


@dataclass
class Link:
    """A track to lay, from pad `a` to pad `b` of the same net. Without `b`, a pad whose part is still to be placed, or
    that has to go farther (F68): there is nothing to lay, but it needs a way out, that is, a place for a via (F65)."""
    net: str
    a: tuple[Footprint, Pad]
    b: tuple[Footprint, Pad] | None
    alone: float | None = None           # mm, with no other track there; None if not even so
    mm: float | None = None              # mm, with the others
    line: list[tuple[float, float]] = field(default_factory=list)
    over: list["Link"] = field(default_factory=list)      # left out: the tracks laid where it would go, or its via (F69)
    vias: dict[str, tuple | None] = field(default_factory=dict)      # ...where the via of each end fits, if it does (F65)
    shut: dict[str, list[str]] = field(default_factory=dict)         # ...and if not, the tracks in its way
    goes: list[Pad] | None = None        # without `b`: it may also leave by the front, or get to one of these pads (F68)

    @property
    def name(self) -> str:
        return " → ".join(f"{h.ref}:{p.number}" for h, p in self.ends)

    @property
    def ends(self) -> list[tuple[Footprint, Pad]]:
        return [e for e in (self.a, self.b) if e is not None]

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

    def cells_in(self, g, kept: dict, n: int = 256) -> np.ndarray:
        """`mask` of a `g` that does not change, with blocks of n × n cells of the grid kept from one area to another."""
        m = np.zeros((self.ny, self.nx), dtype=bool)
        for j in range(self.ky // n, (self.ky + self.ny - 1) // n + 1):
            for i in range(self.kx // n, (self.kx + self.nx - 1) // n + 1):
                if (j, i) not in kept:
                    kept[j, i] = j * n, i * n, shapely.contains_xy(g, *_centres(i * n, j * n, 0, n, 0, n, self.step))
                self.add(m, kept[j, i])
        return m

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


def _farther(a, b, d: float) -> bool:
    """Are the boxes `a` and `b` farther apart than `d`? Then what is inside them is too (F81)."""
    d += 1e-9
    return b[0] - a[2] > d or a[0] - b[2] > d or b[1] - a[3] > d or a[1] - b[3] > d


def _pads(h: Footprint) -> list[tuple]:
    """The pads of `h` on the front copper, as (what it is and where, its net or a name for none, its shape, how far from
    it the track that leaves the next one, along its middle, goes): a clearance over that would shut the pins of a finer
    pitch than the board's rules allow for."""
    if "joint" not in h._boxes:                      # (kept in the part, like its shapes)
        room = [math.inf] * len(h.pads)
        if h.size >= 3:
            d = shapely.distance(np.array([p.polygon() for p in h.pads])[:, None],
                                 np.array([shapely.Point(p.x, p.y) for p in h.pads])[None])
            np.fill_diagonal(d, np.inf)
            room = [max(0.0, float(m) - GRID) for m in d.min(axis=1)]
        h._boxes["joint"] = [((h.ref, i, h.x, h.y, h.angle), p.net or f"__{h.ref}:{p.number}", p.polygon(), r)
                             for i, (p, r) in enumerate(zip(h.pads, room)) if p.copper and on_front(p)]
    return h._boxes["joint"]


def _every_pad(h: Footprint) -> list[tuple]:
    """Every pad and hole of `h`, on any side, for the vias: (what it is and where, its net or a name for none, its
    shape)."""
    if "vias" not in h._boxes:
        h._boxes["vias"] = [((h.ref, i, h.x, h.y, h.angle), p.net or f"__{h.ref}:{p.number}", p.polygon())
                            for i, p in enumerate(h.pads)]
    return h._boxes["vias"]


def _joined(laid) -> dict[int, list[Pad]]:
    """The pads that the links `laid` join to each one (by `id`), itself among them."""
    out: dict[int, list[Pad]] = {}
    for q in laid:
        a, b = (out.get(id(p), [p]) for _, p in q.ends)
        if a is not b:
            both = a + b
            out.update((id(p), both) for p in both)
    return out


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
        grid: float = GRID, vias: bool = False, again: bool = False) -> list[Link]:
    """Lays the links together, in place (`alone`, `mm`, `line`), and returns them. `kept`: what was found with the same
    surroundings, from one call to another with the same board, `neck` and `grid`, and other sites. `vias` (F65): then,
    without leaving out any other one, a via is looked for at each end of those left out (`Link.vias`). `again` (F68):
    from the ways that the links already have, instead of anew."""
    if not todo:
        return todo
    kept = {} if kept is None else kept
    given = {i: (q.mm, q.line) for i, q in enumerate(todo) if q.mm is not None} if again else {}
    half = (neck or max(min(NECK, board.track), board.min_track)) / 2
    hole = max(min(VIA, board.via), board.min_via, 2 * half) / 2
    pads = [p for h in board.footprints for p in _pads(h)]
    tree = shapely.STRtree([g for *_, g, _ in pads])
    if board.outline is not None and "inside" not in kept:
        kept["inside"] = board.outline.buffer(-(EDGE + half))
        shapely.prepare(kept["inside"])
    inside = kept.get("inside")
    nets = [q.net for q in todo]                     # (after the links, the vias of those left out)
    ends = [tuple(p.polygon() for _, p in q.ends) for q in todo]
    clear = {net: board.clearance(net) for net in set(nets)}
    keys, areas, near, alone, lines = [], [], [], [], {}
    beside: dict[int, list[tuple]] = {}              # of each via, the pads around it on any side
    of: dict[int, Pad] = {}                           # ...its pad
    goes: dict[int, list] = {}                       # ...and where else it may go, if it may (F68)
    drawn: dict[tuple, tuple] = {}
    walls = kept.setdefault("walls", {})             # the last ones (F81)

    def line(way, i):
        """The line of a way of `i`, a name for it, and its box."""
        if (id(way), i) in drawn:                    # (with the way, that keeps its id)
            return drawn[id(way), i][1]
        g = shapely.LineString(way[1]) if len(way[1]) > 1 else ends[i][0].centroid
        if i in beside and hole > half and not (i in goes and ends[i][0].distance(shapely.Point(way[1][0])) >= AWAY - grid):
            g = g.union(shapely.Point(way[1][0]).buffer(hole - half))      # as far from the others as a track, all round
        drawn[id(way), i] = way, (g, kept.setdefault((nets[i], shapely.to_wkb(g)), len(kept)), g.bounds)
        return drawn[id(way), i][1]

    def around(i, pads, tree) -> list[tuple]:
        """The pads of other nets around `i`, with how far from them its track has to go."""
        return [(name, g, min(room, max(clear[nets[i]], board.clearance(net)) + half - CUT / 2)) for name, net, g, room
                in (pads[k] for k in np.sort(tree.query(areas[i].box.buffer(1.0)))) if net != nets[i]]

    def wall(i) -> np.ndarray:
        """What is in the way of `i`, but for the other tracks."""
        if keys[i] not in walls:
            v = areas[i]
            m = np.zeros((v.ny, v.nx), dtype=bool) if inside is None or inside.covers(v.box) else \
                ~v.cells_in(inside, kept.setdefault("inside cells", {}))
            for name, g, r in near[i]:
                v.add(m, _stamp(name, g, r, grid, kept))
            m.flags.writeable = False
            if len(walls) >= WALLS:
                del walls[next(iter(walls))]
            walls[keys[i]] = m
        return walls[keys[i]]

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

    def rooms(i, there=(), walls=None) -> np.ndarray:
        """Where the via `i` fits, past the tracks `there`: not on a pad, on either side, nor in a keepout for vias. And
        where else it may go (F68), out of its `walls`."""
        v, key = areas[i], (keys[i], "rooms")
        if key not in kept:
            within = kept.get("inside via")
            m = np.zeros((v.ny, v.nx), dtype=bool) if within is None or within.covers(v.box) else \
                ~v.cells_in(within, kept.setdefault("inside via cells", {}))
            for name, g, r in beside[i]:
                v.add(m, _stamp(name, g, r, grid, kept))
            for k in board.keepouts:
                if "vias" in k.forbids:
                    m |= v.mask(k.polygon.buffer(hole))
            kept[key] = m
        m = kept[key].copy()
        for name, g, r in there:
            v.add(m, _stamp(name, g, r + hole - half, grid, kept))
        m = ~m
        if i in goes:                                # F68
            m |= ~(v.mask(ends[i][0].buffer(AWAY)) | (wall(i) if walls is None else walls))
            for g in goes[i]:
                m |= v.mask(g)
        return m
    for i, q in enumerate(todo):
        x0, y0, x1, y1 = shapely.union_all(ends[i]).bounds
        v = _Area((x0 - AROUND, y0 - AROUND, x1 + AROUND, y1 + AROUND), grid)
        areas.append(v)
        near.append(around(i, pads, tree))
        keys.append(key := (q.net, *(shapely.to_wkb(g) for g in ends[i]), *(w[0] for w in near[i])))
        if q.b and key not in kept:
            kept[key] = direct(i) or by_grid(i)
        alone.append(w := kept[key] if q.b else None)
        q.alone, q.mm, q.line, q.over, q.vias, q.shut = None if w is None else w[0], None, [], [], {}, {}
        if w is not None:
            lines[i] = line(w, i)

    def apart(i, j) -> float:
        return max(clear[nets[i]], clear[nets[j]]) + 2 * half - CUT / 2

    def clashes(i, laid) -> list[int]:
        """Those of `laid` that the way `i` has alone runs into."""
        g, _, b = lines[i]
        return [j for j, (o, _, c) in laid.items() if j != i and nets[j] != nets[i]
                and not _farther(b, c, d := apart(i, j)) and o.distance(g) < d]

    def past(i, laid, but=None):
        """The way of `i` past the others `laid`, except `but`."""
        box = areas[i].box.bounds
        there = [(name, g, apart(i, j)) for j, (g, name, b) in laid.items()
                 if j != but and nets[j] != nets[i] and not _farther(b, box, 1.0) and g.distance(areas[i].box) < 1.0]
        key = keys[i], tuple(sorted(name for name, *_ in there))
        if key not in kept:
            m = wall(i).copy()
            for w in there:
                areas[i].add(m, _stamp(*w, grid, kept))
            a, b = ends[i]
            kept[key] = path(areas[i], m, a, rooms(i, there, m), limit=REACH) if i in beside else \
                path(areas[i], m, a, b, limit=(by_grid(i) or (todo[i].alone,))[0] + LONGER)
        return kept[key]

    def settle(queue, laid, ways, lost, best=None):
        """Lays those of `queue` among those `laid`, as told above → the best state it goes through: (what is lost, the
        ways, the lines). `lost`: how bad a state is, before counting how much longer the ways are."""
        rips = Counter()
        for _ in range(20 + 6 * len(queue)):
            if not queue:
                break
            i = queue.pop(0)
            new = past(i, laid)
            if new is None and rips[i] < RIPS:       # it lifts one, if that is enough, or all those it runs into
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
            loss = lost(laid), sum(ways[k][0] - alone[k][0] for k in laid)
            if best is None or loss < best[0]:
                best = loss, {k: ways[k] for k in laid}, dict(laid)
        return best

    def to_vias(left, laid, ways):
        """F65: a via at each end of the links `left` out, or at a pad already joined to it, without leaving out any of
        those `laid`, that may go another way → (the lines, the ways)."""
        every = [p for h in board.footprints for p in _every_pad(h)]
        tree_of_all = shapely.STRtree([g for *_, g in every])
        if board.outline is not None and "inside via" not in kept:
            kept["inside via"] = board.outline.buffer(-(EDGE + hole))
            shapely.prepare(kept["inside via"])
        joined, known = _joined(todo[i] for i in laid), {}
        for i in left:
            both = [(h, p, joined.get(id(p), [p])) for h, p in todo[i].ends]
            if len(both) == 2 and both[0][2] is both[1][2]:      # another track joins them
                continue
            for h, p, group in both:
                if any(q.kind == "thru_hole" for q in group) or \
                        board.outline is not None and not board.outline.contains(shapely.Point(p.x, p.y)):
                    continue                         # it needs none, or it is not on the board yet
                k = known.setdefault(min(map(id, group)), len(nets))
                todo[i].vias[f"{h.ref}:{p.number}"] = k
                if k < len(nets):
                    continue
                x0, y0, x1, y1 = p.polygon().bounds
                v = _Area((x0 - REACH, y0 - REACH, x1 + REACH, y1 + REACH), grid)
                nets.append(todo[i].net)
                areas.append(v)
                near.append(around(k, pads, tree))
                of[k] = p
                if todo[i].goes is not None:
                    goes[k] = [g for g in (q.polygon() for q in todo[i].goes if not any(q is o for o in group))
                               if g.distance(p.polygon()) <= REACH]
                beside[k] = [(name, g, hole if net == nets[k] else max(clear[nets[k]], board.clearance(net)) + hole - CUT / 2)
                             for name, net, g in (every[t] for t in np.sort(tree_of_all.query(v.box.buffer(1.0))))]
                ends.append((shapely.union_all([q.polygon() for q in group]), None))
                keys.append(key := (nets[k], "via", v.kx, v.ky, shapely.to_wkb(ends[k][0]), *(w[0] for w in near[k]), None,
                                    *(w[0] for w in beside[k]), k in goes, *map(shapely.to_wkb, goes.get(k, ()))))
                if key not in kept:
                    kept[key] = path(v, wall(k), ends[k][0], rooms(k), limit=REACH)
                alone.append(kept[key])
                if alone[k] is not None:
                    lines[k], ways[k] = line(alone[k], k), alone[k]
        queue = sorted((k for k in beside if k in lines), key=lambda k: (alone[k][0], k))
        links = len(laid)

        def lost(laid):
            n = sum(1 for k in laid if k in beside)
            return links - (len(laid) - n), len(beside) - n
        if queue:
            start = (lost(laid), sum(ways[k][0] - alone[k][0] for k in laid)), {k: ways[k] for k in laid}, dict(laid)
            best = settle(list(queue), dict(laid), ways, lost, start)
            for k in queue:                          # the nearest place shuts another track: is there a better one?
                for w in places(k) if k not in best[2] else ():
                    if (now := with_via(k, w, best, ways, lost)) is not None and now[0][0] < best[0][0]:
                        best = now
                        break
            _, ways, laid = best
        for i in left:
            for name, k in todo[i].vias.items():
                todo[i].vias[name] = ways[k][1][0] if k in laid else None
                if k not in laid:
                    todo[i].shut[name] = [todo[j].name for j in clashes(k, laid) if j < len(todo)] if k in lines else []
        return laid, ways

    def with_via(k, way, best, ways, lost):
        """The best state with the via `k` at the end of `way`, from that of `best`: the others keep off it, and those in
        its way are laid again. None if one of them has no way past it."""
        was = {k: (alone[k], lines[k])}
        alone[k], lines[k] = way, line(way, k)
        for j in [j for j in lines if j != k and nets[j] != nets[k] and lines[j][0].distance(lines[k][0]) < apart(j, k)]:
            if (new := past(j, {k: lines[k]})) is not None:
                was[j] = alone[j], lines[j]
                alone[j], lines[j] = new, line(new, j)
            elif j in best[2]:
                break
        else:
            laid = {**best[2], k: lines[k]}
            out = clashes(k, best[2])
            for j in out:
                del laid[j]
            now = settle(sorted(out, key=lambda j: (alone[j][0], j)), laid, {**ways, **best[1], k: way}, lost)
            if now is None:                          # nothing was in its way
                now = (lost(laid), 0.0), {j: (best[1] | {k: way})[j] for j in laid}, laid
            if now[0][0] < best[0][0]:
                return now
        for j, (w, at) in was.items():
            alone[j], lines[j] = w, at
        return None

    def places(k) -> list[tuple]:
        """Ways from the pad of the via `k` to places for it, past the pads only: in line with the pad on each side, that
        is where it leaves most room to those next to it, and then all around, the nearest first."""
        key = keys[k], "places"
        if key not in kept:
            v, m, a = areas[k], wall(k), ends[k][0]
            mm, out = np.where(rooms(k), distances(v, m, a, REACH), np.inf), []
            y, x = np.mgrid[v.ky:v.ky + v.ny, v.kx:v.kx + v.nx] * grid + grid / 2

            def nearest(among=None):
                far = mm if among is None else np.where(among, mm, np.inf)
                j, i = np.unravel_index(int(np.argmin(far)), mm.shape)
                if not np.isfinite(d := far[j, i]):
                    return False
                there = np.zeros_like(m)
                there[j, i] = True
                out.append(path(v, m, a, there, limit=d + grid))
                mm[np.hypot(x - x[j, i], y - y[j, i]) < (SPREAD if among is None else grid)] = np.inf
                return True
            p, turn = of[k], math.radians(of[k].angle)
            for ux, uy in ((math.cos(turn), -math.sin(turn)), (math.sin(turn), math.cos(turn))):
                along, across = (x - p.x) * ux + (y - p.y) * uy, (y - p.y) * ux - (x - p.x) * uy
                for side in (along > 0, along < 0):
                    nearest(side & (np.abs(across) <= grid / 2 + 1e-9))
            while len(out) < PLACES and nearest():
                pass
            kept[key] = [w for w in out if w is not None]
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
    ways = dict(enumerate(alone))
    if again:
        ways.update(given)
        laid = {i: line(w, i) for i, w in given.items()}
    elif best := settle(list(crowd), laid, ways, lambda laid: len(order) - len(laid)):
        ways, laid = best[1:]
    left = [i for i in range(len(todo)) if i not in laid]
    for i in left:
        todo[i].over = [todo[j] for j in clashes(i, laid)] if i in lines else []
    if vias and left:
        laid, ways = to_vias(left, laid, ways)
    for i in laid:
        if i < len(todo):
            todo[i].mm, todo[i].line = ways[i]
    return todo


def shut_in(board: Board, todo: list[Link], kept: dict | None = None) -> list[Link]:
    """F68: the pads that have to go farther than the tracks `todo`, already laid, take them, and cannot: from none of
    those joined there does a track get to a place for a via, to AWAY mm on the front, nor to another pad of the net that
    has a way out, even if the tracks around go another way. As links without `b`, with the tracks laid in its way (`shut`,
    `over`). Each one is looked at on its own. Not told: those that their own part shuts in, as no placement would mend
    them."""
    kept = {} if kept is None else kept
    ends = {id(p) for q in todo if q.mm is None and q.b for _, p in q.ends}        # (F65 looks at those)
    left = [g for g in _to_leave(board, todo) if not any(id(p) in ends for _, p in g)]
    for every in (5, 1):                             # (a few straight ways are enough for most)
        left = [g for g, ok in zip(left, _straight_out(board, todo, left, every)) if not ok]
    nets, closed = board.nets(), {id(p) for g in left for _, p in g}
    laid = [q for q in todo if q.mm is not None]
    boxes = shapely.STRtree([shapely.union_all([p.polygon() for _, p in q.ends]).envelope for q in laid])

    def blocked(g, board, links) -> list[Link]:
        """The pads of `g`, looked at with the `links` there, if none of them has a way out."""
        out = [Link(p.net, (h, p), None, goes=[q for _, q in nets[p.net]
                                               if q.copper and on_front(q) and id(q) not in closed]) for h, p in g]
        lay(board, [replace(q) for q in links] + out, kept=kept, vias=True, again=True)
        return out if all(q.shut for q in out) else []

    def around(g) -> list[Link]:
        near = boxes.query([p.polygon() for _, p in g], predicate="dwithin", distance=REACH + 2 * AROUND)[1]
        return [laid[k] for k in np.unique(near)]
    more = True
    while more:                                      # one that gets out may be the way of another of its net
        out = [g for g in left if not blocked(g, board, around(g))]
        closed -= {id(p) for g in out for _, p in g}
        left = [g for g in left if g not in out]
        more = {g[0][1].net for g in out} & {g[0][1].net for g in left}
    told = []
    for g in left:
        own = {h.ref for h, _ in g}
        if not blocked(g, replace(board, footprints=[h for h in board.footprints if h.ref in own], keepouts=[]), []):
            q, *more = blocked(g, board, around(g))
            names = {name for x in (q, *more) for names in x.shut.values() for name in names}
            q.shut, q.over = {q.name: sorted(names)}, [x for x in laid if x.name in names]
            told.append(q)
    return told


def _to_leave(board: Board, todo: list[Link]) -> list[list[tuple[Footprint, Pad]]]:
    """The pads on the front that have to go farther than the tracks laid take them, those joined there together. Not
    those that go through the board, nor the ones of a part still off it or on top of another."""
    joined, out = _joined(q for q in todo if q.mm is not None), []
    pads = [w for h in board.footprints for w in _pads(h)]
    if not pads:
        return []
    shapes = np.array([g for *_, g, _ in pads])
    names = np.array([net for _, net, *_ in pads])
    a, b = shapely.STRtree(shapes).query(shapes, predicate="intersects")
    piled = {pads[k][0][0] for k in a[names[a] != names[b]]}
    for net, pads in board.nets().items():
        pads = [(h, p) for h, p in pads if p.copper]
        if len(pads) < 2 or is_ground(net):
            continue
        group = {id(p): {id(q) for q in joined.get(id(p), [p])} for _, p in pads}
        shapes = np.array([p.polygon() for _, p in pads])
        for i, j in zip(*shapely.STRtree(shapes).query(shapes, predicate="dwithin", distance=1e-3)):   # and those that touch
            one, two = group[id(pads[i][1])], group[id(pads[j][1])]
            if one is not two:
                one |= two
                group.update((k, one) for k in two)
        for g in {id(g): g for g in group.values()}.values():
            mine = [(h, p) for h, p in pads if id(p) in g]
            if len(mine) < len(pads) and all(
                    p.kind != "thru_hole" and on_front(p) and h.ref not in piled
                    and (board.outline is None or board.outline.contains(shapely.Point(p.x, p.y))) for h, p in mine):
                out.append(mine)
    return out


def _straight_out(board: Board, todo: list[Link], groups: list, every: int = 1) -> list[bool]:
    """Of each group, whether a straight track from one of its pads gets to a place for a via past everything: nearly all
    do, and this looks at them all at once. `every`: only one of so many ways."""
    half = max(min(NECK, board.track), board.min_track) / 2
    hole = max(min(VIA, board.via), board.min_via, 2 * half) / 2
    turn = np.arange(RAYS) * 2 * np.pi / RAYS
    rays = (np.array(STEPS)[:, None, None] * np.stack([np.cos(turn), np.sin(turn)], axis=1)).reshape(-1, 2)[::every]
    at = [(k, p) for k, g in enumerate(groups) for _, p in g]
    if not at:
        return []
    mid = np.repeat(np.array([(p.x, p.y) for _, p in at]), len(rays), axis=0)
    xy, of = mid + np.tile(rays, (len(at), 1)), np.repeat([k for k, _ in at], len(rays))
    nets = np.array([g[0][1].net for g in groups])[of]
    ok = np.ones(len(xy), dtype=bool)
    if board.outline is not None:
        ok &= shapely.contains_xy(board.outline.buffer(-(EDGE + hole)), xy)
    for k in board.keepouts:
        if "vias" in k.forbids:
            ok &= ~shapely.contains_xy(k.polygon.buffer(hole), xy)
    clear = {n: board.clearance(n) for n in {*nets.tolist(), *(p.net for h in board.footprints for p in h.pads if p.net),
                                             *(q.net for q in todo)}}
    most, gaps = max(clear.values()), np.array([clear[n] for n in nets.tolist()])

    def off(shapes, others, extra, same):
        """Out with those of `shapes` too near one of `others`: (its net, its shape)."""
        rows = np.nonzero(ok)[0]
        if not len(others) or not len(rows):
            return
        g, (names, name) = np.array([w[1] for w in others]), np.unique([w[0] for w in others], return_inverse=True)
        gap = np.array([clear.get(n, 0.0) for n in names.tolist()])[name]
        a, b = shapely.STRtree(g).query(shapes[rows], predicate="dwithin", distance=most + extra)
        d, own = shapely.distance(shapes[rows[a]], g[b]), names[name[b]] == nets[rows[a]]
        ok[rows[a[np.where(own, same & (d < hole), d < np.maximum(gap[b], gaps[rows[a]]) + extra)]]] = False
    vias, ways = shapely.points(xy), shapely.linestrings(np.stack([mid, xy], axis=1))
    laid = [(q.net, shapely.LineString(q.line)) for q in todo if q.mm is not None and len(q.line) > 1]
    off(vias, [w[1:] for h in board.footprints for w in _every_pad(h)], hole, True)
    off(ways, [w[1:3] for h in board.footprints for w in _pads(h)], half, False)
    off(vias, laid, hole + half, False)
    off(ways, laid, 2 * half, False)
    return np.isin(np.arange(len(groups)), of[ok]).tolist()
