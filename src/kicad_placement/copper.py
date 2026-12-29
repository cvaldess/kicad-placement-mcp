"""Copper already on the board (vias and tracks): an obstacle for pads, not for courtyards.

Criterion taken from finished boards (8 with a clean DRC):
- Via or track of another net: the pad ≥ the DRC clearance, the larger of both nets' classes (.kicad_pro). On those 8
  boards no pad is closer (minimum margin 0.000). Vias used to be a fixed 0.1: it came from measuring roundrects as
  boxes (F6); with that, the placer left a resistor 0.10 mm from a via of a clock net (which asks for 0.2).
- Track of another net (F25): the placer put pads on top of tracks of SPI, a parallel bus, +3V3… (shorts). It counts
  on the pad's copper layers (its side's if SMD; all if through-hole).
- Via of the same net: it may touch the pad (seen at 0.005–0.06 mm on finished boards), not step on it. In `measure`, a
  via entirely inside a pad of its net is an intentional via-in-pad (thermal) and is not flagged; the placer does not
  create it. Track of the same net: it is a connection, not in the way.
- Vias may sit under the courtyard (25 on BY1515, about 200 on a larger board): only pads count.
To place or rotate a part, its own routing does not count (`Track.owners`, `Via.owners`): it is redone when the part
moves (C8 of BY1515 could not be rotated because of its own GND_TC via). Its routing is what leaves its pads along tracks
of its net up to the first junction (three or more pieces) or another part's pad, with the vias on the way or touching
the pad. The rest of its nets does count: the +3V3 trunk under a capacitor's GND pad is a short. Loose vias (ground
stitching, no track) always count: they survive a new routing. It is computed on reading, with the file's positions,
and `measure` uses the same, so as not to flag in a proposal what the new routing undoes.
Nor counts, for any part, what no longer joins anything (F104, `Routing`): with several parts moved, the tracks between
them stay on the board with nothing at their ends, and they are deleted before routing again.
"""
from __future__ import annotations

import heapq
import math
from collections import defaultdict
from dataclasses import replace
from itertools import chain

import numpy as np
import shapely
from shapely.geometry import Point
from shapely.ops import nearest_points

from .model import Footprint, Pad, Board, frame

AREA_MIN = 1e-4         # mm²: less is touching, not stepping on
TOL_MM = 1e-3           # the same distance tolerance in `measure` and when placing (a resistor 0.0999 mm from a via)


def _on_layer(p: Pad, layer: str | None) -> bool:
    if layer is None:                                         # via: every layer
        return True
    return layer in p.layers or "*.Cu" in p.layers or (layer in ("F.Cu", "B.Cu") and "F&B.Cu" in p.layers)


def _key(x: float, y: float) -> tuple[float, float]:
    return round(x, 3), round(y, 3)


QUAD_VIA = 8                                    # via sides: 4 × QUAD_VIA, with the vertices on its circle
_R_INT = np.cos(np.pi / (4 * QUAD_VIA)) - 1e-9   # radius of the inscribed circle (erring low, with a rounding margin)
_R_EXT = 1 + 1e-9


def _dist_seg_box(s: np.ndarray, x0, y0, x1, y1) -> np.ndarray:
    """Distance from each segment s[k] = (ax, ay, bx, by) to box k (0 if they intersect): the smallest of those from its
    ends to the box and from the box corners to the segment; they intersect if no axis (x, y or the normal) separates
    them."""
    ax, ay, bx, by = s[:, 0], s[:, 1], s[:, 2], s[:, 3]
    zero = np.zeros(len(s))

    def to_box(px, py):
        return np.hypot(np.maximum.reduce([x0 - px, px - x1, zero]), np.maximum.reduce([y0 - py, py - y1, zero]))

    d = np.minimum(to_box(ax, ay), to_box(bx, by))
    ux, uy = bx - ax, by - ay
    l2 = ux * ux + uy * uy
    l2 = np.where(l2 > 0, l2, 1.0)
    normal = []
    for cx, cy in ((x0, y0), (x0, y1), (x1, y0), (x1, y1)):
        t = np.clip(((cx - ax) * ux + (cy - ay) * uy) / l2, 0.0, 1.0)
        d = np.minimum(d, np.hypot(ax + t * ux - cx, ay + t * uy - cy))
        normal.append(ux * cy - uy * cx)
    c = ux * ay - uy * ax
    crosses = ((np.minimum(ax, bx) <= x1) & (np.maximum(ax, bx) >= x0) & (np.minimum(ay, by) <= y1)
               & (np.maximum(ay, by) >= y0) & (np.minimum.reduce(normal) <= c) & (c <= np.maximum.reduce(normal)))
    return np.where(crosses, 0.0, d)


def _cross(p: Pad) -> list[tuple[float, float, float, float]]:
    """Rectangles inside the pad (the box minus the rounded or chamfered corners): the distance to them bounds the
    distance to the pad from above, as the box bounds it from below. Empty if it cannot be guaranteed (rotated pad,
    not convex…)."""
    g = p.polygon()
    x0, y0, x1, y1 = g.bounds
    m = min(p.width, p.height)
    r = {"roundrect": min(p.rratio * m, m / 2), "oval": m / 2, "chamfered_rect": p.chamfer * m}.get(p.shape, 0.0)
    if p.shape == "circle":
        return []
    e = 1e-9
    cross = list({(x0 + e, y0 + r + e, x1 - e, y1 - r - e), (x0 + r + e, y0 + e, x1 - r - e, y1 - e)})
    cross = [c for c in cross if c[0] <= c[2] and c[1] <= c[3]]
    if not cross or g.convex_hull.area - g.area > 1e-9:       # F102: none in a round pad drawn as an oval
        return []
    corners = shapely.points([(a, b) for c in cross for a in (c[0], c[2]) for b in (c[1], c[3])])
    if not shapely.covers(g, corners).all():
        return []
    return cross


JOINED_MM = 0.02        # centre lines that meet this close are joined there: neither needs the width of the other


class Routing:
    """F104: what the tracks and vias of a routed board join. One counts while it is on a way between two ends that are
    still there; if a part of the way is gone, the rest is left behind, and whoever routes the board again deletes it.

    The ends: the pads, the zones a via enters and, so as not to judge a routing half done, a track that ended nowhere
    and a via with tracks on one layer only (its plane is not drawn yet). Two pieces touch if their copper does, not only
    if they end at the same point. What joined nothing on the board as read (a guard ring tied at one point) counts as it
    did: with every pad in its place, nothing is left behind.

    "On a way between two ends" is exact: with one more node, joined to every end, the ways between two ends are the
    cycles through it, so the pieces are those of the biconnected blocks that node is in."""

    def __init__(self, board: Board):
        self.vias, self.tracks, self.zones = board.vias, board.tracks, board.zones
        self.pads: dict[str, list[tuple]] = defaultdict(list)                 # net → (where, pad)
        for h in board.footprints:
            for p in h.pads:
                if p.copper and p.net:
                    self.pads[p.net].append((_key(p.x, p.y), p))
        self.of_net: dict[str, tuple[list[int], list[int]]] = {}                      # net → its vias, its tracks
        for k, some in enumerate((self.vias, self.tracks)):
            for i, x in enumerate(some):
                self.of_net.setdefault(x.net, ([], []))[k].append(i)
        self._graphs: dict[str, tuple] = {}
        self._behind: dict[tuple, list[int]] = {}

    def left_behind(self, board: Board) -> np.ndarray:
        """Which vias and tracks of `board` (one after the other, as in `BoardCopper`) no longer join anything, with the
        pads it has now: never a loose via. A pad is still there if one of its net is where it was."""
        n = len(self.vias)
        out = np.zeros(n + len(self.tracks), dtype=bool)
        if not self._is_of(board):
            return out
        there = {(p.net, *_key(p.x + dx, p.y + dy)) for h in board.footprints for p in h.pads if p.copper and p.net
                 for dx in (-2e-4, 2e-4) for dy in (-2e-4, 2e-4)}               # (either side of a rounding)
        for net, pads in self.pads.items():
            gone = frozenset(at for at, _ in pads if (net, *at) not in there)
            if gone and net in self.of_net:
                if (net, gone) not in self._behind:
                    self._behind[net, gone] = sorted(self._joining(net) - self._joining(net, gone))
                out[self._behind[net, gone]] = True
        return out & ~np.array([v.loose for v in self.vias] + [False] * len(self.tracks), dtype=bool)

    def _is_of(self, board: Board) -> bool:
        """Whether `board` has this routing (`replace` may have given it another one)."""
        def same(a: list, b: list, what) -> bool:
            return a is b or len(a) == len(b) and all(x is y or what(x) == what(y) for x, y in zip(a, b))
        return (same(board.vias, self.vias, lambda v: (v.net, v.x, v.y))
                and same(board.tracks, self.tracks, lambda t: (t.net, t.layer, t.x0, t.y0, t.x1, t.y1)))

    def _joining(self, net: str, gone: frozenset = frozenset()) -> set[int]:
        """The pieces on a way between two ends, without the pads that were at `gone`."""
        if net not in self._graphs:
            self._graphs[net] = self._graph(net)
        links, ends, pieces = self._graphs[net]
        without = {("pad", at) for at in gone}
        return {i for e in _between(links, ends - without, without) for i in pieces[e]}

    def _graph(self, net: str) -> tuple[dict, set, list]:
        """The copper of `net`: node → [(node, edge)], the nodes that are ends, and the pieces each edge needs. A track is
        cut where something touches it."""
        n = len(self.vias)
        vias, tracks = self.of_net[net]
        lines, half = [self.tracks[i].line() for i in tracks], np.array([self.tracks[i].width / 2 for i in tracks])
        layer, widest = [self.tracks[i].layer for i in tracks], half.max(initial=0.0)
        tree = shapely.STRtree(lines)
        cuts: list[set[float]] = [{0.0, line.length} for line in lines]
        reached: set[tuple[int, float]] = set()                                # ends of a track with something there
        one, joints = [], []                                                   # nodes that are the same; (node, node, pieces)

        def on(k: int, g, reach: float) -> tuple:
            """The node of track k where `g` touches it: its end, if it gets there (a track may go a bit too far)."""
            t, line = self.tracks[tracks[k]], lines[k]
            at = line.project(nearest_points(line, g)[0]) if line.length else 0.0
            tips = [s for s, x, y in ((0.0, t.x0, t.y0), (line.length, t.x1, t.y1)) if g.distance(Point(x, y)) <= reach]
            reached.update((k, s) for s in tips)
            at = min(tips, key=lambda s: abs(s - at)) if tips else round(at, 4)
            cuts[k].add(at)
            return "track", k, at

        def where(node: tuple) -> Point:
            _, k, at = node
            return lines[k].interpolate(at) if at else Point(lines[k].coords[0])                # (some have no length)

        def touching(node: tuple, g, reach: float, layers, own: tuple = ()) -> None:
            for k in map(int, tree.query(g, predicate="dwithin", distance=reach + widest)) if lines else ():
                if layers(layer[k]) and lines[k].distance(g) <= reach + half[k] + 1e-6:
                    joints.append((node, on(k, g, reach + half[k] + 1e-6), (*own, n + tracks[k])))

        for a, b in tree.query(lines, predicate="dwithin", distance=2 * widest + 1e-6).T if lines else ():
            if a < b and layer[a] == layer[b]:
                reach = half[a] + half[b] + 1e-6
                if lines[a].distance(lines[b]) <= reach:
                    x, y = on(int(a), lines[b], reach), on(int(b), lines[a], reach)
                    if where(x).distance(where(y)) < JOINED_MM:
                        one.append((x, y))
                    else:
                        joints.append((x, y, (n + tracks[a], n + tracks[b])))
        centres = [Point(self.vias[j].x, self.vias[j].y) for j in vias]
        radius = np.array([self.vias[j].diameter / 2 for j in vias])
        sides: dict[int, set[str]] = defaultdict(set)                          # via → layers something reaches it on
        discs = shapely.STRtree(centres)
        for j, q, r in zip(vias, centres, radius):
            had = len(joints)
            touching(("via", j), q, r, lambda c: True, (j,))
            sides[j] |= {layer[x[1][1]] for x in joints[had:]}
        for a, b in discs.query(centres, predicate="dwithin", distance=2 * radius.max()).T if vias else ():
            if a < b and centres[a].distance(centres[b]) <= radius[a] + radius[b]:
                joints.append((("via", vias[a]), ("via", vias[b]), (vias[a], vias[b])))
        ends = set()
        for u, z in enumerate(z for z in self.zones if z.net == net):
            for k in np.flatnonzero(shapely.dwithin(z.polygon, centres, radius)) if vias else ():
                joints.append((("via", vias[k]), ("zone", u), (vias[k],)))
                ends.add(("zone", u))
                sides[vias[k]] |= {"zone", ""}
        for at, p in self.pads.get(net, ()):
            g = p.polygon()
            ends.add(("pad", at))
            touching(("pad", at), g, 0.0, lambda c, p=p: _on_layer(p, c))
            for k in discs.query(g, predicate="dwithin", distance=radius.max()) if vias else ():
                if g.distance(centres[k]) <= radius[k]:
                    joints.append((("pad", at), ("via", vias[k]), (vias[k],)))
                    sides[vias[k]] |= {c for c in ("F.Cu", "B.Cu") if _on_layer(p, c)}
        ends |= {("via", j) for j in vias if len(sides[j]) == 1}
        ends |= {("track", k, s) for k, line in enumerate(lines) for s in (0.0, line.length) if (k, s) not in reached}

        spans = []
        for k, some in enumerate(cuts):
            some = sorted(some)
            for a, b in zip(some, some[1:]):
                if b - a < 2 * TOL_MM:
                    one.append((("track", k, a), ("track", k, b)))
                else:
                    spans.append((("track", k, a), ("track", k, b), (n + tracks[k],)))
        parent: dict[tuple, tuple] = {}

        def root(x: tuple) -> tuple:
            while parent.setdefault(x, x) != x:
                parent[x] = x = parent[parent[x]]
            return x

        for x, y in one:
            parent[root(x)] = root(y)
        links, pieces = defaultdict(list), []
        for x, y, some in spans + joints:
            x, y = root(x), root(y)
            if x != y:
                links[x].append((y, len(pieces)))
                links[y].append((x, len(pieces)))
                pieces.append(some)
        return links, {root(x) for x in ends}, pieces


def _between(links: dict, ends: set, without: set) -> set[int]:
    """The edges on some way, without repeating a node, between two of `ends`: those of the biconnected blocks of a node
    joined to all of them (None). Tarjan's algorithm, without recursion."""
    def around(x):
        if x is None:
            return ((y, ("end", y)) for y in ends)
        mine = (e for e in links.get(x, ()) if e[0] not in without)
        return chain(mine, ((None, ("end", x)),)) if x in ends else mine

    order, low = {None: 0}, {None: 0}
    path, pile, out = [(None, None, iter(around(None)))], [], set()
    while path:
        x, came, rest = path[-1]
        for y, e in rest:
            if e == came:
                continue
            if y not in order:
                order[y] = low[y] = len(order)
                pile.append(e)
                path.append((y, e, iter(around(y))))
                break
            if order[y] < order[x]:
                pile.append(e)
                low[x] = min(low[x], order[y])
        else:
            path.pop()
            if path:
                back = path[-1][0]
                low[back] = min(low[back], low[x])
                if low[x] >= order[back]:                                      # the last ones are a block; None's, it is in it
                    at = len(pile) - 1 - pile[::-1].index(came)
                    if back is None:
                        out.update(k for k in pile[at:] if isinstance(k, int))
                    del pile[at:]
    return out


def mark_own_routing(board: Board) -> None:
    """Fills `Track.owners` and `Via.owners` with the parts whose routing each track piece or via is (see the module
    docstring), and `Board.routing`. Once per board: derived boards (`replace`) share tracks and vias, and with them the
    marks."""
    if board.routing is None and (board.tracks or board.vias):
        board.routing = Routing(board)
    if board.routing_marked:
        return
    board.routing_marked = True
    if not board.tracks and not board.vias:
        return
    pads = [(h.ref, p, p.polygon()) for h in board.footprints for p in h.pads if p.copper and p.net]
    board.routed_pads = frozenset((p.net, *_key(p.x, p.y)) for _, p, _ in pads)
    pad_tree = shapely.STRtree([g for _, _, g in pads])
    at_node: dict[tuple, list[int]] = defaultdict(list)       # (net, x, y) → track pieces ending there
    for i, t in enumerate(board.tracks):
        for k in {_key(t.x0, t.y0), _key(t.x1, t.y1)}:
            at_node[(t.net, *k)].append(i)
    via_at: dict[tuple, list[int]] = defaultdict(list)
    for j, v in enumerate(board.vias):
        if not v.loose:
            via_at[(v.net, *_key(v.x, v.y))].append(j)
    owners_t: dict[int, set[str]] = defaultdict(set)
    owners_v: dict[int, set[str]] = defaultdict(set)
    lines = [t.line() for t in board.tracks]
    tree_t = shapely.STRtree(lines) if lines else None
    discs = [Point(v.x, v.y).buffer(v.diameter / 2, quad_segs=8) for v in board.vias]
    tree_v = shapely.STRtree(discs) if discs else None
    max_width = max((t.width for t in board.tracks), default=0.0)

    def on_other_pad(net: str, x: float, y: float, own) -> bool:
        pt = Point(x, y)
        return any(pads[k][1].net == net and pads[k][1] is not own
                   for k in pad_tree.query(pt, predicate="intersects"))

    for ref, p, g in pads:
        start = []
        if tree_t is not None:
            for i in tree_t.query(g, predicate="dwithin", distance=max_width / 2 + 1e-6):
                t = board.tracks[i]
                if t.net == p.net and _on_layer(p, t.layer) and any(
                        g.distance(Point(x, y)) <= t.width / 2 + 1e-6 for x, y in ((t.x0, t.y0), (t.x1, t.y1))):
                    start.append(int(i))
        if tree_v is not None:
            for j in tree_v.query(g, predicate="intersects"):
                if board.vias[j].net == p.net and not board.vias[j].loose:
                    owners_v[int(j)].add(ref)
        seen, stack = set(start), list(start)
        while stack:
            i = stack.pop()
            owners_t[i].add(ref)
            t = board.tracks[i]
            for x, y in ((t.x0, t.y0), (t.x1, t.y1)):
                k = (t.net, *_key(x, y))
                for j in via_at.get(k, ()):
                    owners_v[j].add(ref)
                if g.distance(Point(x, y)) > t.width / 2 + 1e-6:          # outside its pad: does the path go on?
                    if len(at_node[k]) >= 3 or on_other_pad(t.net, x, y, p):
                        continue
                for n in at_node[k]:
                    if n not in seen:
                        seen.add(n)
                        stack.append(n)
    for i, refs in owners_t.items():
        board.tracks[i].owners = frozenset(refs)
    for j, refs in owners_v.items():
        board.vias[j].owners = frozenset(refs)


def laid(board: Board, a: Pad, b: Pad, limit: float) -> bool:
    """F70: do tracks of one layer join pads `a` and `b`, of the same net, in at most `limit` mm from edge to edge? Only
    if both pads are where they were when the board was routed: the routing of a part that moves is redone."""
    mark_own_routing(board)
    if any((p.net, *_key(p.x, p.y)) not in board.routed_pads for p in (a, b)):
        return False
    ga, gb = a.polygon(), b.polygon()
    near, ends = ga.buffer(limit), shapely.union(ga, gb)
    mine = [t for t in board.tracks if t.net == a.net and _on_layer(a, t.layer) and _on_layer(b, t.layer)]
    for layer in {t.layer for t in mine}:
        legs = []                                             # (centre line outside both pads, half width)
        for t in mine:
            if t.layer == layer and (line := t.line()).intersects(near):
                legs += [(g, t.width / 2) for g in shapely.get_parts(line.difference(ends)) if g.length > 0]

        def touch(i: int, g) -> float | None:                 # where leg i touches `g`, in mm along it
            line, half = legs[i]
            return line.project(nearest_points(line, g)[0]) if line.distance(g) <= half + TOL_MM else None

        queue = [(0.0, i, at) for i in range(len(legs)) if (at := touch(i, ga)) is not None]
        seen = set()
        while queue:
            mm, i, at = heapq.heappop(queue)
            if mm > limit:
                break
            if i in seen:
                continue
            seen.add(i)
            line, half = legs[i]
            if (end := touch(i, gb)) is not None and mm + abs(end - at) <= limit:
                return True
            for j, (other, w) in enumerate(legs):
                if j not in seen and line.distance(other) <= half + w:
                    p, q = nearest_points(line, other)
                    heapq.heappush(queue, (mm + abs(line.project(p) - at), j, other.project(q)))
    return False


def left_behind(board: Board) -> np.ndarray:
    """F104: which of the vias and then the tracks of `board` its routing no longer needs (`Routing.left_behind`)."""
    mark_own_routing(board)
    return np.zeros(0, dtype=bool) if board.routing is None else board.routing.left_behind(board)


class BoardCopper:
    """The board's vias and tracks as an obstacle for pads. For placing, each pad box is compared only with what is
    near (tree), without unions (with 408 vias and one union per combination of nets, a large board went from ~2 to
    almost 4 min)."""

    def __init__(self, board: Board):
        mark_own_routing(board)
        self.board = board
        vias, tracks = board.vias, board.tracks
        self.geom = ([Point(v.x, v.y).buffer(v.diameter / 2, quad_segs=QUAD_VIA) for v in vias]
                     + [t.line() for t in tracks])
        self.n_vias = len(vias)
        self._geom_arr = np.array(self.geom, dtype=object)
        self._half = np.array([0.0] * len(vias) + [t.width / 2 for t in tracks])
        self._net = np.array([v.net for v in vias] + [t.net for t in tracks], dtype=object)
        self._layer = [None] * len(vias) + [t.layer for t in tracks]
        self._is_via = np.arange(len(self.geom)) < len(vias)
        self._loose = np.array([v.loose for v in vias] + [False] * len(tracks), dtype=bool)
        self._owners = [v.owners for v in vias] + [t.owners for t in tracks]
        self._clr = np.array([board.clearance(r) for r in self._net]) if len(self.geom) else np.zeros(0)
        clr_max = max([*board.clearances.values(), board.clearance("")])
        self.reach = float(self._half.max(initial=0.0)) + clr_max      # nothing farther away can clash
        self._tree = shapely.STRtree(self.geom) if self.geom else None
        # for the placer: boxes of each obstacle grown by its half width and its clearance; the pad's box is grown by
        # its net's. If they clash (closer than the larger of both clearances), the boxes intersect. Boxes only: with
        # `dwithin` on the tree, the query took 123 of the 290 s of placing a large board (cProfile)
        if self.geom:
            b = shapely.bounds(self._geom_arr)
            s = self._half + self._clr
            self._boxes = np.column_stack([b[:, 0] - s, b[:, 1] - s, b[:, 2] + s, b[:, 3] + s])
        # vias and straight track pieces as segments (the via, of length 0) to bound without shapely: the copper lies
        # between the segment grown by r_int and by r_ext (for the track, its half width; for the via, its circles)
        rec = [t.mid is None for t in tracks]
        self._seg = np.array([(v.x, v.y, v.x, v.y) for v in vias]
                             + [(t.x0, t.y0, t.x1, t.y1) if r else (np.nan,) * 4 for t, r in zip(tracks, rec)],
                             dtype=float).reshape(-1, 4)
        self._analytic = np.array([True] * len(vias) + rec, dtype=bool)
        self._r_ext = np.array([v.diameter / 2 * _R_EXT for v in vias] + [t.width / 2 for t in tracks])
        self._r_int = np.array([v.diameter / 2 * _R_INT for v in vias] + [t.width / 2 for t in tracks])
        self._counted: dict[str, np.ndarray] = {}
        self.look_at(board)
        self._layers: dict[tuple, np.ndarray] = {}
        self._copper: dict[int, object] = {}
        self._trees: dict[frozenset, tuple] = {}

    def __bool__(self) -> bool:
        return bool(self.geom)

    def look_at(self, board: Board) -> None:
        """F104: from now on, only what still joins something with the pads of `board` counts."""
        self._behind = left_behind(board)
        self._counted.clear()

    def _counted_for(self, ref: str) -> np.ndarray:
        """What counts for part `ref`: everything but its own routing (loose vias, always) and what is left behind."""
        if ref not in self._counted:
            self._counted[ref] = self._loose | ~self._behind & np.array([ref not in d for d in self._owners], dtype=bool)
        return self._counted[ref]

    def _on_layers(self, p: Pad) -> np.ndarray:
        if p.layers not in self._layers:
            self._layers[p.layers] = np.array([_on_layer(p, c) for c in self._layer], dtype=bool)
        return self._layers[p.layers]

    def _hits(self, p: Pad, j: np.ndarray, d: np.ndarray) -> np.ndarray:
        """With `d` = copper-to-copper distance: a via of its net, if it touches or steps on it; anything of another
        net, closer than the clearance (the larger of both classes); a track of its net, never."""
        same = (self._net[j] == p.net) if p.net else np.zeros(len(j), dtype=bool)
        req = np.maximum(self._clr[j], self.board.clearance(p.net))
        return np.where(same, self._is_via[j] & (d <= 0), d < req - TOL_MM)

    def free_at(self, hr: Footprint, ref: str, X: np.ndarray, Y: np.ndarray) -> np.ndarray:
        """The placer's filter: at which positions (X, Y) of part `ref` (`hr`, at the origin) no pad clashes with
        anything that counts. One tree query for the whole part (the box of its pads grown by the largest clearance);
        then, pad by pad, the pairs whose grown boxes touch, as if querying pad by pad."""
        out = np.ones(len(X), dtype=bool)
        pads = [(p, p.polygon().bounds, self.board.clearance(p.net)) for p in hr.pads if p.copper]
        if self._tree is None or not len(X) or not pads:
            return out
        ux0, uy0 = min(b[0] - h for _, b, h in pads), min(b[1] - h for _, b, h in pads)
        ux1, uy1 = max(b[2] + h for _, b, h in pads), max(b[3] + h for _, b, h in pads)
        tree, there = self._tree_for([p for p, _, _ in pads])
        if tree is None:
            return out
        i, j = tree.query(shapely.box(X + ux0, Y + uy0, X + ux1, Y + uy1))
        j = there[j]
        k = self._counted_for(ref)[j]
        i, j = i[k], j[k]
        xi, yi, c = X[i], Y[i], self._boxes[j]
        for p, (px0, py0, px1, py1), hp in pads:
            k = (out[i] & self._on_layers(p)[j] & (xi + px0 - hp <= c[:, 2]) & (xi + px1 + hp >= c[:, 0])
                 & (yi + py0 - hp <= c[:, 3]) & (yi + py1 + hp >= c[:, 1]))
            if p.net:
                k &= self._is_via[j] | (self._net[j] != p.net)             # a track of its net never clashes
            if k.any():
                out[i[k][self._collide(p, j[k], xi[k], yi[k], i[k])]] = False
        return out

    def _tree_for(self, pads: list[Pad]) -> tuple:
        """The boxes of what those `pads` may touch, with what is on their layers: (tree, None if there is nothing; which
        obstacle each one is). Most of a routed board is on other layers (F81)."""
        key = frozenset(p.layers for p in pads)
        if key not in self._trees:
            there = np.flatnonzero(np.any([self._on_layers(p) for p in pads], axis=0))
            self._trees[key] = shapely.STRtree(shapely.box(*self._boxes[there].T)) if len(there) else None, there
        return self._trees[key]

    def _collide(self, p: Pad, j: np.ndarray, xi: np.ndarray, yi: np.ndarray, site: np.ndarray) -> np.ndarray:
        """Whether pad `p`, with the part at (xi, yi), clashes with obstacle j, pair by pair. The pad's box eats the
        clearance at the corners of a roundrect (C19 of BY1515 lost its site): doubtful pairs go with the real pad. To
        avoid measuring each pair with shapely (on a large board, 3 million; 1.9 with the boxes clashing), the distance
        is bounded in numpy between the one to the pad's box (which contains it) and the one to its cross (which lies
        inside), with vias and straight tracks as segments; with shapely, only what falls between both bounds, and only
        at a `site` (a number for each) that does not clash for sure with something else: there it may come out False."""
        g = p.polygon()
        px0, py0, px1, py1 = g.bounds
        lower = np.empty(len(j))                                             # bounds of the copper-to-copper distance
        a = np.flatnonzero(self._analytic[j])
        s = self._seg[j[a]]
        if len(a) and frame(p.angle) and p.shape != "circle":
            # a pad turned off the 90° steps: the segments in its own axes, where its box hugs it and its cross fits
            # (along the board's, no cross and a box twice its size: on a board turned 45°, shapely measured 15 times
            # more pairs, 1.1 million, PRUEBA_INA)
            t = math.radians(p.angle)
            c, sn = math.cos(t), math.sin(t)
            ax, ay = s[:, 0] - (xi[a] + p.x), s[:, 1] - (yi[a] + p.y)
            bx, by = s[:, 2] - (xi[a] + p.x), s[:, 3] - (yi[a] + p.y)
            s = np.column_stack([ax * c - ay * sn, ax * sn + ay * c, bx * c - by * sn, bx * sn + by * c])
            own, xa, ya = replace(p, x=0.0, y=0.0, angle=0.0), np.zeros(len(a)), np.zeros(len(a))
        else:
            own, xa, ya = p, xi[a], yi[a]
        if len(a):
            bx0, by0, bx1, by1 = own.polygon().bounds
            lower[a] = _dist_seg_box(s, xa + bx0, ya + by0, xa + bx1, ya + by1) - self._r_ext[j[a]]
        o = np.flatnonzero(~self._analytic[j])                               # arcs: with shapely and the box
        if len(o):
            boxes = shapely.box(xi[o] + px0, yi[o] + py0, xi[o] + px1, yi[o] + py1)
            lower[o] = shapely.distance(self._geom_arr[j[o]], boxes) - self._half[j[o]]
        may = self._hits(p, j, lower)                                        # the others do not clash (F81: half of them)
        ch = np.zeros(len(j), dtype=bool)
        k = np.flatnonzero(may[a])
        if len(k):
            upper, xk, yk = np.full(len(k), np.inf), xa[k], ya[k]
            for bx0, by0, bx1, by1 in _cross(own):
                upper = np.minimum(upper, _dist_seg_box(s[k], xk + bx0, yk + by0, xk + bx1, yk + by1) - self._r_int[j[a[k]]])
            ch[a[k]] = self._hits(p, j[a[k]], upper)                         # clashes for sure
        out = np.zeros(int(site.max(initial=-1)) + 1, dtype=bool)
        out[site[ch]] = True
        m = np.flatnonzero(may & ~out[site])                                 # may clash: with the real pad
        if len(m):
            n = shapely.get_num_coordinates(g)
            shift = np.repeat(np.column_stack([xi[m], yi[m]]), n, axis=0)
            pads = shapely.transform(np.full(len(m), g, dtype=object), lambda c: c + shift)
            ch[m] = self._hits(p, j[m], shapely.distance(self._geom_arr[j[m]], pads) - self._half[j[m]])
        return ch

    def _copper_of(self, j: int):
        if j not in self._copper:
            self._copper[j] = self.geom[j] if j < self.n_vias else self.geom[j].buffer(self._half[j], quad_segs=8)
        return self._copper[j]

    def clashes(self, h: Footprint):
        """(pad, index, copper-to-copper distance) of what clashes with the pads of `h`, without its own routing (the
        placer and `measure` say the same)."""
        if self._tree is None:
            return
        counted = self._counted_for(h.ref)
        for p in h.pads:
            if not p.copper:
                continue
            g = p.polygon()
            j = np.array([x for x in self._tree.query(g, predicate="dwithin", distance=self.reach)
                          if counted[x] and self._on_layers(p)[x]], dtype=int)
            if not len(j):
                continue
            d = shapely.distance(self._geom_arr[j], g) - self._half[j]
            for jj, dd, ch in zip(j, d, self._hits(p, j, d)):
                if ch and not (h.net_tie and p.net and self._net[jj] == p.net):   # F76: a net tie takes no solder paste
                    yield p, int(jj), float(dd)

    def intrusion(self, h: Footprint) -> float:
        """mm² of the pads of `h` over the copper that counts, or inside its clearance (0 if they only touch their
        net)."""
        total = 0.0
        for p, j, _ in self.clashes(h):
            g = p.polygon()
            if p.net and self._net[j] == p.net:                                 # via of its net: what steps on it
                total += g.intersection(self._copper_of(j)).area
            else:
                req = max(self._clr[j], self.board.clearance(p.net))
                total += max(g.intersection(self._copper_of(j).buffer(req, quad_segs=8)).area, 10 * AREA_MIN)
        return total


def foreign_copper(board: Board, footprints: list[Footprint] | None = None) -> tuple[list[dict], list[dict]]:
    """For `measure`: (pads stepping on a via of their net or closer than the clearance to one of another net,
    pads closer than the clearance to a track of another net)."""
    cp = BoardCopper(board)
    vias, tracks = [], {}
    if not cp:
        return vias, []
    for h in footprints if footprints is not None else board.footprints:
        for p, j, d in cp.clashes(h):
            if j < cp.n_vias:
                v = board.vias[j]
                if p.net and v.net == p.net:
                    g = p.polygon()
                    if g.intersection(cp.geom[j]).area <= AREA_MIN or g.contains(cp.geom[j]):
                        continue                                     # it touches it, or intentional via-in-pad
                    d = 0.0
                vias.append({"ref": h.ref, "pad": p.number, "net": p.net, "via_net": v.net,
                             "mm": round(max(d, 0.0), 3), "x": v.x, "y": v.y})
            else:
                t = board.tracks[j - cp.n_vias]
                key = (h.ref, p.number, t.net, t.layer)                # one pad and one net: the nearest piece
                if key not in tracks or d < tracks[key]["mm"]:
                    x, y = nearest_points(cp.geom[j], p.polygon())[0].coords[0]
                    tracks[key] = {"ref": h.ref, "pad": p.number, "net": p.net, "track_net": t.net, "layer": t.layer,
                                   "mm": round(d, 3), "x": round(x, 3), "y": round(y, 3)}
    return vias, list(tracks.values())


def pads_on_vias(board: Board, footprints: list[Footprint] | None = None) -> list[dict]:
    return foreign_copper(board, footprints)[0]


def pads_on_tracks(board: Board, footprints: list[Footprint] | None = None) -> list[dict]:
    return foreign_copper(board, footprints)[1]
