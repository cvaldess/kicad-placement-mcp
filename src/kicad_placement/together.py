"""F58: the parts whose rules compete for the same few millimetres, placed at once.

`place` puts the parts one by one, each where it costs least with what is already there, and then lifts and re-places
them one at a time. Where the "near" rules of several parts name neighbouring pins, that is not enough: on a private
board, the capacitors and the inductor of a radio SoC (5 parts, tied at 1 to 1.8 mm to 5 pins 0.4 mm apart) ended up
with two rules broken by 0.15 and 0.27 mm, and no single move, nor any pair of them, fixed one without breaking another.

So, with everything placed, for each part that still breaks a "near" or a "separate":
  1) its group: up to GROUP_MAX parts placed in this run, itself and those its rules tie it to or whose rules name a pad
     next to the one of the broken rule; and the loose ones, without rules, that lie among them or up to LOOSE_NEXT mm
     from one of them. All are lifted;
  2) the sites of each part of the group, with the filter and the quick cost of `place` against what stays (a grid of
     COARSE mm where its tightest rule can be met, the SITES cheapest), and the cost of each pair of sites of two of
     them: overlapping (never), the rules between them, tracks that cross or that run into the other's pads;
  3) a beam search over the group, bounded by the cheapest compatible site of each part still to come, and out of its
     best combinations, FINALISTS that are not nearly the same one;
  4) those are measured as `place` does (`_score`: local routes, exits, rules, crossings; blocked decoupling), with
     the parts beside them that stay and whose tracks go to the next pins; the best
     REFINED are searched again on a grid of FINE mm; and in the best SETTLED of these the loose parts are placed, and
     each one is re-placed once more;
  5) the group stays the way that leaves fewest tracks blocked (those to the pin a part decouples or switches, and all
     those of the parts beside them), then breaks fewest rules, then costs least, if it costs less than before, with no
     more of either, nor rules broken by more. Otherwise nothing moves.
The searches have fixed sizes, not a time limit, so the result is the same on every machine.

F59: the same search opens a pass too narrow for the tracks that go through it (`passes`), with no rule broken: its group
is the parts whose pads make the pass, those the tracks go to and those of the pins next to them. In both cases, each way
measured costs also the detour of the tracks that do not fit; and since the quick costs do not see it, when the best way
found has such a pass, the search is made again with a "separate" that opens it (`_Group.wider`), and all the ways found
are compared. Those rules are only for the search: they are not told, nor counted as broken.
"""
from __future__ import annotations

import math
from dataclasses import replace

import numpy as np
import shapely

from . import place as P
from .local_routing import CLEARANCE, HALF_TRACK
from .model import Board, Footprint, is_ground
from .orient import NO_ROUTE, rotations
from .passes import room, tight_passes
from .verify import (FAN_BEHIND, FAN_NEIGHBOURS, FAN_RADIUS, _is_capacitor, decoupling, out_of_order, segments_cross,
                     fan_tracks, fanout_crossings, is_fanned, separation, separations, wrap)

GROUP_MAX = 5          # parts searched at once
GROUP_SPAN = 2.0       # mm between the pad of the broken rule and those the rules of the others name
LOOSE_REACH = 3.0      # mm from that pad: parts without rules that are lifted too, and placed again after the group
BESIDE_SPAN = 1.5      # mm from the pins their rules name: those of other parts, whose tracks they may get in the way of
PASS_ROUNDS = 3        # F59: times the search is made again for a pass where not all the tracks fit
LOOSE_NEXT = 1.0       # ...or from a part of the group: a ferrite next to the inductor closed its best site
COARSE, FINE = 0.1, 0.025    # mm of the two grids
SITES = 600            # cheapest sites of each part
BEAM, POOL = 150, 600  # combinations kept at each step, and at the last one
FINALISTS, REFINED, SETTLED = 16, 8, 3    # measured on the coarse grid; searched again on the fine one; finished
DETOUR = 1.5           # mm: a track to its pin this much longer than straight goes round something
APART = 1.0            # mm (a different rotation counts as 0.5) between two finalists, all their parts together
IN_THE_WAY = 3.0       # quick cost of a track that runs into another pad: like a crossing, a detour or two vias
BLOCKED = 20.0         # ...and of a decoupling capacitor's own pad in the way: the group cannot end up blocked


# ------------------------------------------------------------------ boxes (x0, y0, x1, y1), scalars or arrays

def _shift(b, dx, dy) -> tuple:
    return b[0] + dx, b[1] + dy, b[2] + dx, b[3] + dy


def _box_gap(a, b) -> np.ndarray:
    return np.hypot(np.maximum(np.maximum(b[0] - a[2], a[0] - b[2]), 0.0),
                    np.maximum(np.maximum(b[1] - a[3], a[1] - b[3]), 0.0))


def _hits(x0, y0, x1, y1, b) -> np.ndarray:
    """Whether the segment (x0, y0)-(x1, y1) goes through box `b`."""
    dx, dy = x1 - x0, y1 - y0
    dx, dy = np.where(np.abs(dx) < 1e-9, 1e-9, dx), np.where(np.abs(dy) < 1e-9, 1e-9, dy)
    ax, bx, ay, by = (b[0] - x0) / dx, (b[2] - x0) / dx, (b[1] - y0) / dy, (b[3] - y0) / dy
    first = np.maximum(np.maximum(np.minimum(ax, bx), np.minimum(ay, by)), 0.0)
    last = np.minimum(np.minimum(np.maximum(ax, bx), np.maximum(ay, by)), 1.0)
    return first < last


def _barred(a, b, own) -> np.ndarray:
    """`local_routing.blocks` with boxes: pad `own` stands in the shortest line between `a` and `b`."""
    def ends(a0, a1, b0, b1):
        mid = (np.maximum(a0, b0) + np.minimum(a1, b1)) / 2
        return np.where(a1 < b0, a1, np.where(b1 < a0, a0, mid)), np.where(a1 < b0, b0, np.where(b1 < a0, b1, mid))
    x0, x1 = ends(a[0], a[2], b[0], b[2])
    y0, y1 = ends(a[1], a[3], b[1], b[3])
    m = HALF_TRACK + CLEARANCE
    return _hits(x0, y0, x1, y1, (own[0] - m, own[1] - m, own[2] + m, own[3] + m)) & \
        ((np.abs(x1 - x0) > 1e-9) | (np.abs(y1 - y0) > 1e-9))


# ------------------------------------------------------------------ sites of a part, and of two

def _sites(board: Board, nets: dict, h: Footprint, obst, raster, assigned: dict, served: set, restr, cand: np.ndarray,
           angles=None) -> tuple[np.ndarray, list]:
    """The sites `cand` of `h` that pass the filter of `place`, against `board` (what stays): rows (x, y, rotation,
    quick cost), cheapest first; and the tracks it would bring to the ICs (`place._fan`)."""
    power, pins, dests = P._aims(board, nets, h, assigned, served)
    hs = board.by_ref()
    if angles is None:
        ics = [hs[k[0]] for k, _ in pins if k[0] in hs]
        tied = [hs[r[2].split(":")[0]] for r in restr if r[0] == "near" and r[2].split(":")[0] in hs]
        angles = rotations(board, h, nets, ics, tied)
    fan = P._fan(board, h, nets, assigned, [k for k, _ in pins])
    _, tree = obst.arrays
    mine = {p.net for p in h.pads}
    own = h.loop[0] if h.loop is not None and _is_capacitor(h) else None          # as in `_steps_on_exits`
    foreign = np.array([net not in mine and ic != own for net, _, ic in obst.exits], dtype=bool)
    rows = [np.zeros((0, 4))]
    for g in angles:
        hr = h.move_to(0.0, 0.0, g)
        if (f := P._filter(h, hr, g, cand, obst, raster, pins, dests, power, board, restr, False, fan)) is None:
            continue
        X, Y, G, cost, _ = f
        cost = cost.copy()
        if tree is not None:
            i, j = tree.query(shapely.box(*_shift(hr.body(0).bounds, X, Y)), predicate="intersects")
            np.add.at(cost, i[foreign[j]], P.EXIT_PENALTY)
        for pad, key, m, _, _ in fan:                          # its other pad between this one and the pin
            q = next(p for p in hr.pads if p.number == pad)
            pin = next(p for p in hs[key[0]].pads if p.number == key[1]).polygon().bounds
            near = np.hypot(X + q.x - m.px, Y + q.y - m.py) <= FAN_RADIUS
            x0, y0, x1, y1 = _shift(q.polygon().bounds, X, Y)   # its track, across the front of other pins of that IC
            tx, ty = P._tip(next(p for p in hs[key[0]].pads if p.number == key[1]), hs[key[0]])
            ends = np.stack([np.full(len(X), tx), np.full(len(X), ty), np.clip(tx, x0, x1), np.clip(ty, y0, y1)], axis=1)
            i, j = tree.query(shapely.linestrings(ends.reshape(-1, 2, 2)), predicate="intersects")
            others = np.array([net != q.net and ic == key[0] for net, _, ic in obst.exits], dtype=bool)
            np.add.at(cost, i[others[j] & near[i]], IN_THE_WAY)
            for o in hr.pads:
                if o.copper and o.net != q.net:
                    cost += (BLOCKED if pins and q.net == power else IN_THE_WAY) * \
                        (near & _barred(pin, _shift(q.polygon().bounds, X, Y), _shift(o.polygon().bounds, X, Y)))
        rows.append(np.stack([X, Y, G, cost], axis=1))
    s = np.concatenate(rows)
    return s[np.argsort(np.round(s[:, 3], 9), kind="stable")], fan


def _pair_costs(a: Footprint, b: Footprint, sa: np.ndarray, sb: np.ndarray, fan_a: list, fan_b: list, rules: dict,
                exempt: set, nets: dict) -> np.ndarray:
    """What each site of `a` with each site of `b` adds to their quick costs: inf if they overlap."""
    out = np.zeros((len(sa), len(sb)))
    nears = [r for r in P._constraints_of(a.ref, rules) if r[0] == "near" and r[2].split(":")[0] == b.ref]
    caps = _is_capacitor(a) and _is_capacitor(b)
    for ga in np.unique(sa[:, 2]):
        A, ia = a.move_to(0.0, 0.0, float(ga)), np.flatnonzero(sa[:, 2] == ga)
        for gb in np.unique(sb[:, 2]):
            B, ib = b.move_to(0.0, 0.0, float(gb)), np.flatnonzero(sb[:, 2] == gb)
            xa, ya, xb, yb = sa[ia, 0][:, None], sa[ia, 1][:, None], sb[ib, 0][None], sb[ib, 1][None]
            dx, dy = xa - xb, ya - yb                          # `A` seen from `B`, which stays at the origin
            w = np.zeros(dx.shape)
            if not {a.ref, b.ref} & exempt:
                for side, body in A.occupancy():
                    for other, theirs in B.occupancy():
                        if side == other:
                            for p in P._pieces(body, A._boxes):
                                for q in P._pieces(theirs, B._boxes):
                                    w[P._overlap_sat(p, q, dx.ravel(), dy.ravel()).reshape(w.shape)] = np.inf
            for r in nears:
                d = _box_gap(_shift(P._own_geom(A, r[1]).bounds, dx, dy), P._own_geom(B, r[2]).bounds)
                w += P.CONSTRAINT_PENALTY * np.maximum(0.0, d - r[3])
            for r in separations(A, rules, [B]):
                d = np.min([_box_gap(_shift(p.polygon().bounds, dx, dy), g.bounds) for p in A.pads
                            if p.copper and p.number in r[1] for g in getattr(r[2], "geoms", [r[2]])], axis=0)
                w += P.CONSTRAINT_PENALTY * np.maximum(0.0, r[3] - d)
            for p in A.pads:
                for q in B.pads:
                    if not p.net or p.net != q.net or is_ground(p.net):
                        continue
                    if not nets.get(p.net):                    # a net of theirs only: nothing that stays pulls them
                        w += P.WEIGHT["signal"] * np.hypot(p.x + dx - q.x, p.y + dy - q.y)
                    pa, qb = _shift(p.polygon().bounds, dx, dy), q.polygon().bounds
                    own = [_shift(o.polygon().bounds, dx, dy) for o in A.pads if o.copper and o.net != p.net] + \
                        [o.polygon().bounds for o in B.pads if o.copper and o.net != p.net]
                    for o in own:                              # the other pad of one of them, between the two
                        w += (BLOCKED if caps else IN_THE_WAY) * _barred(pa, qb, o)
            ta, tb = _tracks(A, fan_a, sa[ia]), _tracks(B, fan_b, sb[ib])
            for key1, m1, x1, y1, t1, u1 in ta:                # tracks that cross leaving the same IC (F44)
                for key2, m2, x2, y2, t2, u2 in tb:
                    if key1[0] != key2[0] or m1.net == m2.net or abs(wrap(m1.a - m2.a)) > FAN_NEIGHBOURS:
                        continue
                    if m1.goes_on or m2.goes_on:
                        c = out_of_order(m1.a, t1[:, None], m2.a, t2[None])
                    else:
                        c = segments_cross(m1.px, m1.py, x1[:, None], y1[:, None], m2.px, m2.py, x2[None], y2[None])
                    w += P.CROSS_PENALTY * ((u1 & (np.abs(wrap(t1 - m1.normal)) <= FAN_BEHIND))[:, None]
                                            & (u2 & (np.abs(wrap(t2 - m2.normal)) <= FAN_BEHIND))[None] & c)
            for _, m, x, y, _, u in ta:                        # a track of one that runs into a pad of the other
                for o in B.pads:
                    if o.copper and o.net != m.net:
                        w += IN_THE_WAY * (u[:, None] & _hits(m.px, m.py, x[:, None], y[:, None],
                                                              _shift(o.polygon().bounds, xb, yb)))
            for _, m, x, y, _, u in tb:
                for o in A.pads:
                    if o.copper and o.net != m.net:
                        w += IN_THE_WAY * (u[None] & _hits(m.px, m.py, x[None], y[None],
                                                           _shift(o.polygon().bounds, xa, ya)))
            out[np.ix_(ia, ib)] = w
    return out


def _tracks(h: Footprint, fan: list, sites: np.ndarray) -> list[tuple]:
    """Per track of `fan`, with `h` at the origin: (pin key, track, x, y and angle of its pad at each site, whether it
    is next to the pin)."""
    out = []
    for pad, key, m, _, _ in fan:
        q = next(p for p in h.pads if p.number == pad)
        x, y = sites[:, 0] + q.x, sites[:, 1] + q.y
        out.append((key, m, x, y, np.degrees(np.arctan2(y - m.ty, x - m.tx)),
                    np.hypot(x - m.px, y - m.py) <= FAN_RADIUS))
    return out


# ------------------------------------------------------------------ the search

def _search(sites: dict[str, np.ndarray], pairs: dict, order: list[str], beam: int, keep: int) -> list[tuple]:
    """→ [(quick cost, {ref: index of its site})], cheapest first. At each step a combination is worth its cost plus the
    cheapest site each part still to come has left, so one that leaves a part without a site is dropped at once."""
    nodes = [(0.0, (), [sites[v][:, 3] for v in order])]
    for depth, v in enumerate(order):
        rest = order[depth + 1:]
        kids = []
        for cost, picks, left in nodes:
            ks = np.flatnonzero(np.isfinite(left[0]))
            bound = cost + left[0][ks]
            for r, u in enumerate(rest, 1):
                bound = bound + (left[r][None] + pairs[v, u][ks]).min(axis=1)
            kids += [(round(float(b), 6), picks + (int(k),), cost + float(left[0][k]), left)
                     for k, b in zip(ks, bound) if np.isfinite(b)]
        kids.sort(key=lambda t: t[:2])
        nodes, cells = [], {}
        for _, picks, cost, left in kids:                      # few of each corner of the space, or one fills the beam
            cell = tuple((round(sites[u][k, 0] / 0.4), round(sites[u][k, 1] / 0.4), sites[u][k, 2])
                         for u, k in zip(order, picks))
            if cells.get(cell, 0) >= (3 if rest else 1):
                continue
            cells[cell] = cells.get(cell, 0) + 1
            nodes.append((cost, picks, [left[r] + pairs[v, u][picks[-1]] for r, u in enumerate(rest, 1)]))
            if len(nodes) >= (beam if rest else keep):
                break
    return [(cost, dict(zip(order, picks))) for cost, picks, _ in nodes]


def _varied(sites: dict[str, np.ndarray], found: list[tuple], keep: int) -> list[dict]:
    """The first `keep` combinations that are not nearly another one before them."""
    out: list[dict] = []
    for _, pick in found:
        if all(sum(math.dist(sites[v][k, :2], sites[v][o[v], :2]) + 0.5 * (sites[v][k, 2] != sites[v][o[v], 2])
                   for v, k in pick.items()) >= APART for o in out):
            out.append(pick)
        if len(out) == keep:
            break
    return out


def _shortfall(board: Board, h: Footprint, restr) -> tuple[int, float]:
    """How many "near" and "separate" constraints `h` breaks, and the mm they fall short."""
    n, mm = 0, 0.0
    for r in restr:
        if r[0] == "near" and (other := P._other_geom(board, r[2])) is not None:
            d = P._own_geom(h, r[1]).distance(other) - r[3]
        elif r[0] == "separate":
            d = r[3] - separation(h, r)
        else:
            continue
        if d > 1e-3:
            n, mm = n + 1, mm + d
    return n, mm


def _group(board: Board, x: str, movable: set, nears: dict, restr) -> tuple[list[str], object] | None:
    """The part `x`, that breaks a rule, with the movable ones that compete with it, tightest rule first → (refs, where).
    None if it breaks none or nobody does."""
    hs = board.by_ref()
    if not _shortfall(board, hs[x], restr)[0]:
        return None
    broken = [r for r in nears[x] if _shortfall(board, hs[x], [r])[0]] or nears[x][:1]
    geo = P._other_geom(board, broken[0][2]) if broken else None
    at = geo.centroid if geo is not None else shapely.Point(hs[x].x, hs[x].y)
    ties: dict[str, tuple] = {}
    for y in sorted(movable):
        for r in nears[y]:
            other = r[2].split(":")[0]
            if other not in hs:
                continue
            d = P._other_geom(board, r[2]).centroid.distance(at)
            if (other not in movable and d <= GROUP_SPAN) or x in (y, other):
                for ref in {y, other} & movable:
                    ties[ref] = min(ties.get(ref, (math.inf, math.inf)), (r[3], round(d, 6)))
    group = [x] + sorted((y for y in ties if y != x), key=lambda y: (ties[y], y))[:GROUP_MAX - 1]
    return (group, at) if len(group) > 1 else None


def _in_the_pass(board: Board, tight: dict, movable: set, assigned: dict) -> tuple[list[str], object, set[str]] | None:
    """F59: the movable parts around a pass where not all the tracks fit (`passes.tight_passes`): those whose pads make
    it, those its tracks go to, and those of the pins next to them, nearest first → (refs, where, the pins)"""
    hs = board.by_ref()
    ends = [next(p for p in hs[r].pads if p.number == n) for r, n in (b.split(":", 1) for b in tight["between"])]
    at = shapely.shortest_line(*(p.polygon() for p in ends)).centroid
    tracks = [tight["track"], *tight["with"]]
    group = [b.split(":")[0] for b in tight["between"]] + [t.split(" → ")[1].split(":")[0] for t in tracks]
    ic, pins = hs[tight["ic"]], {t.split(" → ")[0] for t in tracks}
    beside = {t.target.split(":")[0] for t in _next_to(ic, pins, board.nets(), assigned)}
    group += sorted(beside, key=lambda r: (round(hs[r].body(0).distance(at), 6), r))
    group = [r for r in dict.fromkeys(group) if r in movable][:GROUP_MAX]
    return (group, at, pins) if group else None


def _next_to(ic: Footprint, pins: set[str], nets, assigned: dict) -> list:
    """The tracks leaving `ic` from `pins` ("U2:31") and from those within BESIDE_SPAN of one of them."""
    named = [(p.x, p.y) for p in ic.pads if f"{ic.ref}:{p.number}" in pins]
    near = {p.number for p in ic.pads if any(math.dist((p.x, p.y), q) <= BESIDE_SPAN for q in named)}
    return [t for t in fan_tracks(ic, nets, assigned) if t.pin in near]


def place_together(board: Board, result: Board, done: dict, movable: set, assigned: dict, raster, interior, exempt: set,
                   served: set, restr_of, rules: dict) -> Board:
    """See the module's docstring. `movable`: the parts placed in this run; `done`: what is told of each (updated)."""
    footprints = list(result.footprints)
    nears = {ref: [r for r in P._constraints_of(ref, rules) if r[0] == "near"] for ref in movable}
    tried = set()

    def search(group: list[str], at, pins: set[str], why: str, for_pass: bool = False) -> bool:
        """Places `group` again at once, with what lies around `at`; `pins`: those its tracks compete at; `for_pass`:
        to open a pass, with no rule broken (F59)."""
        nonlocal footprints
        if frozenset(group) in tried:
            return False
        tried.add(frozenset(group))
        current = replace(board, footprints=footprints)
        hs = current.by_ref()
        loose = [h.ref for h in footprints if h.ref in movable and h.ref not in group and not nears[h.ref]
                 and (h.body(0).distance(at) <= LOOSE_REACH
                      or any(h.body(0).distance(hs[v].body(0)) <= LOOSE_NEXT for v in group))]
        # those that stay but bring their tracks to pins next to the group's: what the group does to them counts
        beside = {t.target.split(":")[0] for ic in {n.split(":")[0] for n in pins}
                  if ic not in movable and ic in hs and is_fanned(hs[ic])
                  for t in _next_to(hs[ic], pins, current.nets(), assigned)}
        beside = sorted(beside - set(group) - set(loose))
        best = _Group(board, footprints, group, loose, beside, assigned, raster, interior, exempt, served, restr_of, rules).solve(for_pass)
        if best is None:
            return False
        by = {h.ref: h for h in best}
        footprints = [by[h.ref] for h in footprints]
        after = replace(board, footprints=footprints)
        nets = after.nets()
        for ref in group + loose:
            h, d = by[ref], done[ref]
            if (h.x, h.y, h.angle) == (hs[ref].x, hs[ref].y, hs[ref].angle):
                continue
            objs, reason = P._targets(after, h, nets, assigned.get(ref))
            d.detail = P._evaluate(P._window(after, h, objs, raster), h, objs)[1] if objs else ""
            before = d.reason.split(" → ")[0] + " → " if " → " in d.reason else ""
            d.x, d.y, d.angle = round(h.x, 3), round(h.y, 3), h.angle
            mates = ", ".join(r for r in group if r != ref)
            d.reason = f"{before}{reason} (placed {f'together with {mates}' if mates else 'again'}: {why})"
        return True

    for x in sorted(movable):
        current = replace(board, footprints=footprints)
        hs = current.by_ref()
        g = _group(current, x, movable, nears, restr_of(x, hs[x], [h for h in footprints if h.ref != x]))
        if g is not None:
            search(*g, {r[2] for ref in g[0] for r in nears[ref]}, f"one at a time, {x} broke a rule")
    for _ in range(PASS_ROUNDS):                               # F59
        moved = False
        for tight in tight_passes(replace(board, footprints=footprints), assigned, raster):
            g = _in_the_pass(replace(board, footprints=footprints), tight, movable, assigned)
            track = tight["track"].replace(" → ", "–")         # (the reasons are cut at the arrows)
            if g is not None and search(*g, f"{track} did not fit between {' and '.join(tight['between'])}", True):
                moved = True
                break                                          # the other passes were measured before that
        if not moved:
            break
    return replace(result, footprints=footprints)


class _Group:
    """One group of parts, lifted from the board: what stays, and how to measure a way of placing them."""

    def __init__(self, board, footprints, group, loose, beside, assigned, raster, interior, exempt, served, restr_of, rules):
        self.board, self.footprints, self.group, self.refs = board, footprints, group, group + loose
        self.beside, self.loose, self.assigned, self.raster, self.interior = beside, loose, assigned, raster, interior
        self.exempt, self.served, self.restr_of, self.rules = exempt, served, restr_of, rules
        self.was = {h.ref: h for h in footprints if h.ref in self.refs}
        self.rest = [h for h in footprints if h.ref not in self.was]
        self.obst = P._Obstacles(self.rest, exempt)
        near = shapely.union_all([h.body(0) for h in self.was.values()])
        self.ics = {h.ref for h in footprints if is_fanned(h) and h.ref not in self.was
                    and h.body(0).distance(near) <= FAN_RADIUS}
        self.around = {h.ref for h in footprints if _is_capacitor(h) and
                       min(math.dist((h.x, h.y), (self.was[v].x, self.was[v].y)) for v in group) <= P.TURN_AROUND}

    def score(self, fps: list[Footprint], ref: str) -> tuple[float, int]:
        """`place._score` of `ref` where it is in `fps`, and how many of its tracks have something in the way: without a
        route, or DETOUR longer than straight. Of a part of the group, those to the pin it decouples or switches (its
        cost weighs the rest); of one beside it, all but its rail: it was there first, and nothing else speaks for it (on
        a private board, a way that met every rule left a 32 kHz crystal without a route to its pin)."""
        h = next(x for x in fps if x.ref == ref)
        others = [x for x in fps if x is not h]
        rest = replace(self.board, footprints=others)
        mine = ref in self.was
        restr = self.restr_of(ref, h, others) if mine else \
            P._constraints_of(ref, self.rules) + separations(h, self.rules, others)      # it may not be movable at all
        self.raster.lift(h)
        cost, routes = P._score_routes(rest, rest.nets(), h, self.obst.plus([x for x in others if x.ref in self.was]),
                                       self.pin(ref), restr, self.raster, self.assigned)
        self.raster.put(h)
        return cost, sum(1 for name, straight, mm in routes if (mm is None or mm > straight + DETOUR)
                         and (name.startswith(("pin ", "switch ")) if mine else not name.startswith("rail")))

    def total(self, fps: list[Footprint], refs: list[str]) -> tuple[float, int, int, list[dict]]:
        """The cost of `refs`, and of the parts beside them, with the detour of the tracks that do not fit in their pass
        (F59); what makes a way worse whatever it costs: capacitors blocked and tracks with something in the way; the
        same with the tracks left without a pass, that go round by more than DETOUR or nowhere; and those passes."""
        each = [self.score(fps, r) for r in refs + self.beside]
        tight = tight_passes(replace(self.board, footprints=fps), self.assigned, self.raster, self.ics)
        stuck = sum(n for _, n in each) + self.blocked(fps)
        return (sum(c for c, _ in each) + sum(min(NO_ROUTE, w["detour"] or NO_ROUTE) for w in tight), stuck,
                stuck + sum(1 for w in tight if w["detour"] is None or w["detour"] > DETOUR), tight)

    def wider(self, tight: list[dict]) -> list[dict]:
        """F59: "separate" rules, only for the search, that would let all the tracks through the passes of `tight`
        that a part of the group makes."""
        return [{"type": "separate", "a": [a], "b": [b], "min": room(1 + len(w["with"]))} for w in tight
                for a, b in (sorted(w["between"], key=lambda k: k.split(":")[0] not in self.group),)
                if a.split(":")[0] in self.group]

    def pin(self, ref: str) -> tuple | None:
        return tuple(self.assigned[ref].split(":", 1)) if ref in self.assigned else None

    def blocked(self, fps: list[Footprint]) -> int:
        return sum(1 for d in decoupling(replace(self.board, footprints=fps), self.assigned, self.raster,
                                         only=self.around) if d["blocked"])

    def broken(self, fps: list[Footprint]) -> tuple[int, float]:
        board = replace(self.board, footprints=fps)
        each = [_shortfall(board, h, self.restr_of(h.ref, h, [x for x in fps if x is not h]))
                for h in fps if h.ref in self.was]
        return sum(n for n, _ in each), sum(mm for _, mm in each)

    def crossings(self, fps: list[Footprint]) -> int:
        return len(fanout_crossings(replace(self.board, footprints=fps), self.assigned))

    def solve(self, for_pass: bool = False) -> list[Footprint] | None:
        """The board's footprints with the group placed, or None if no way improves it. The raster is left up to date.
        `for_pass` (F59): a track that crosses another needs another layer just as one that does not fit in its pass, so
        a way with more of the two than before opens nothing (on a private board, 6 crossings for a detour of 1.15 mm)."""
        (now, stuck0, _, tight), (n, mm) = self.total(self.footprints, self.refs), self.broken(self.footprints)
        most = len(tight) + self.crossings(self.footprints) if for_pass else math.inf
        for h in self.was.values():
            self.raster.lift(h)
        best = None
        for fps in self.ways():                                # each comes with its parts on the raster
            (cost, stuck, worse, tight), (bn, bmm) = self.total(fps, self.refs), self.broken(fps)
            if cost < now - P.MIN_GAIN and bn <= n and bmm <= mm + 1e-9 and stuck <= stuck0 \
                    and (best is None or (worse, bn, cost) < best[0]) \
                    and (not for_pass or len(tight) + self.crossings(fps) <= most):
                best = ((worse, bn, cost), fps)
        for h in (best[1] if best else self.footprints):
            if h.ref in self.was:
                self.raster.put(h)
        return best[1] if best else None

    def ways(self):
        """The best ways of placing the group found, one by one, with everything placed."""
        stays = replace(self.board, footprints=self.rest)
        nets = stays.nets()
        restr = {v: self.restr_of(v, self.was[v], self.rest) for v in self.group}

        def sites(v, cand, extra, angles=None):
            return _sites(stays, nets, self.was[v], self.obst, self.raster, self.assigned, self.served,
                          restr[v] + separations(self.was[v], {"constraints": extra}, self.rest), cand, angles)

        coarse, fans, named, grid = {}, {}, {}, {}
        for v in self.group:
            h = self.was[v]
            fixed = [r for r in restr[v] if r[0] == "near" and P._other_geom(stays, r[2]) is not None]
            if fixed:                                          # where its tightest rule can be met, and a little more
                r = min(fixed, key=lambda r: r[3])
                c = P._other_geom(stays, r[2]).centroid
                named[v] = (c.x, c.y)
                half = max(math.dist((p.x, p.y), (h.x, h.y)) for p in h.pads)
                grid[v] = P._fine_grid(P._other_geom(stays, r[2]).bounds, r[3] + half + 4 * COARSE, COARSE)
            else:
                grid[v] = P._fine_grid((h.x, h.y, h.x, h.y), LOOSE_REACH, COARSE)
            s, fans[v] = sites(v, grid[v], [])
            if not len(s):
                return
            coarse[v] = s[:SITES]
        order = sorted(self.group, key=lambda v: (int((coarse[v][:, 3] <= coarse[v][0, 3] + 5.0).sum()), v))
        # and in the order of the pins they go to: with the outer ones of a row first, as close to their pins as they
        # fit, the beam filled with ways that left no room for those between them
        at = {v: named.get(v, (self.was[v].x, self.was[v].y)) for v in self.group}
        wide = max((0, 1), key=lambda k: max(p[k] for p in at.values()) - min(p[k] for p in at.values()))
        row = sorted(self.group, key=lambda v: (round(at[v][wide], 6), round(at[v][1 - wide], 6), v))

        def search(at, beam, keep, extra):
            rules = {**self.rules, "constraints": self.rules.get("constraints", []) + extra}
            pairs = {(u, v): _pair_costs(self.was[u], self.was[v], at[u], at[v], fans[u], fans[v], rules, self.exempt,
                                         nets) for i, u in enumerate(order) for v in order[i + 1:]}
            pairs |= {(v, u): w.T for (u, v), w in pairs.items()}
            found = [f for o in (order, row) for f in _search(at, pairs, o, beam, keep)]
            return sorted(found, key=lambda f: (round(f[0], 6), [f[1][v] for v in order]))

        def put(pick) -> list[Footprint] | None:               # with the exact checks
            fps, obst = list(self.rest), self.obst
            for v in order:
                x, y, a = pick[v]
                c = self.was[v].move_to(x, y, a)
                if not P._valid(replace(self.board, footprints=fps), c, obst, self.interior, self.restr_of(v, c, fps)):
                    return None
                fps, obst = fps + [c], obst.plus([c])
            return fps

        def places(at, pick) -> dict[str, tuple]:
            return {v: tuple(float(q) for q in at[v][k, :3]) for v, k in pick.items()}

        # F59: the quick costs do not see that a pass is too narrow for all the tracks that go through it. If the best
        # way found has one, the search is made again with that pass wide enough, and all are compared
        ranked, extra = {}, []
        for _ in range(PASS_ROUNDS):
            for pick in _varied(coarse, search(coarse, BEAM, POOL, extra), FINALISTS):
                key = tuple(sorted(places(coarse, pick).items()))
                if key in ranked or (fps := put(dict(key))) is None:
                    continue
                self.on_raster(fps, True)
                cost, _, stuck, tight = self.total(fps, self.group)
                ranked[key] = (stuck, round(cost, 6), len(ranked)), dict(key), extra, tight
                self.on_raster(fps, False)
            more = [r for r in self.wider(min(ranked.values(), key=lambda f: f[0])[3] if ranked else []) if r not in extra]
            if not more:
                break
            extra = extra + more
            for v in {r[k][0].split(":")[0] for r in more for k in "ab"} & set(self.group):
                s, _ = sites(v, grid[v], extra)
                coarse[v] = s[:SITES]
        steps = np.arange(-round(COARSE / FINE), round(COARSE / FINE) + 1) * FINE
        gx, gy = (g.ravel() for g in np.meshgrid(steps, steps))
        fine = []
        for (_, _, i), pick, extra, _ in sorted(ranked.values(), key=lambda f: f[0])[:REFINED]:
            at = {v: sites(v, np.stack([gx + x, gy + y], axis=1), extra, [a])[0] for v, (x, y, a) in pick.items()}
            fps = next((f for _, p in search(at, 40, 3, extra) if (f := put(places(at, p))) is not None), None)
            if fps is None:
                continue
            self.on_raster(fps, True)
            cost, _, stuck, _ = self.total(fps, self.group)
            fine.append(((stuck, self.broken(fps)[0], round(cost, 6), i), fps, extra))
            self.on_raster(fps, False)
        for _, fps, extra in sorted(fine, key=lambda f: f[0])[:SETTLED]:
            self.on_raster(fps, True)
            fps = self.settle(fps, order, extra)
            if len(fps) == len(self.footprints):
                yield fps
            self.on_raster(fps, False)

    def on_raster(self, fps: list[Footprint], there: bool):
        for h in fps:
            if h.ref in self.was:
                self.raster.put(h) if there else self.raster.lift(h)

    def one(self, others: list[Footprint], h: Footprint, extra: list[dict]):
        board = replace(self.board, footprints=others)
        return P._place_one(board, board.nets(), h, self.obst.plus([x for x in others if x.ref in self.was]),
                            self.interior, self.assigned, self.served,
                            self.restr_of(h.ref, h, others) + separations(h, {"constraints": extra}, others), self.raster)

    def settle(self, fps: list[Footprint], order: list[str], extra: list[dict]) -> list[Footprint]:
        """The loose parts, where they fit now; and each part once more with all the others there."""
        for ref in self.loose:
            if (r := self.one(fps, self.was[ref], extra)) is None:
                return fps
            fps = fps + [r[0]]
            self.raster.put(r[0])
        for ref in order[::-1] + self.loose:
            i = next(k for k, h in enumerate(fps) if h.ref == ref)
            h, others = fps[i], fps[:i] + fps[i + 1:]
            now, _ = self.score(fps, ref)
            self.raster.lift(h)
            r = self.one(others, h, extra)
            if r is not None and r[4] < now - P.MIN_GAIN:
                h = r[0]
                fps = fps[:i] + [h] + fps[i + 1:]
            self.raster.put(h)
        return fps
