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

F61: a "near" is measured straight, so a part may meet it from behind another one, with its track going round by more than
DETOUR or nowhere. Once no rule can be mended, such a part forms a group too; and if GROUP_MAX parts are not enough, one
of up to GROUP_WIDE, with those that compete with any of them (WIDER times the beam and the finalists). In every search
the quick cost of a site counts that detour, past what stays; in these, when the best way found still leaves a part of the
group with one, the search is made again without the sites that have it (`_sites`, `straight`), and a way that frees a
track may cost more than before.

F62: tracks may each have a way of their own and not all of them fit. In every search, each way measured costs also the
short tracks around the group that find no way on F.Cu with the others there (`joint`), CROSS_PENALTY each. And at the
end, each track left out forms a group (`_in_the_way`: up to LAID_MAX parts, the loose ones among them; not those of a
converter's loops, `_settled`), whose tracks are laid at every step of the beam search, the first ones on a grid of ROUGH
mm. It has to leave fewer of them out.

F65: a track left out can take a via, unless one of its ends has no room for it either: that end is shut in, and there is no
way to route it. In the searches for the tracks left out it counts as SHUT_IN of them more (only there: no rule is left
broken for a via), and those ends go first. For each: one or two of the parts next to it are moved a little aside, the
shortest shifts first (`_Group.nudges`); if that is not enough, its group is placed again, and then each part of it alone. If
nothing does, the same with the parts of a converter among them, whose switch node and loops may not grow by more than GIVE.
In these searches the vias are looked for at every step, and also at the pins whose part is still to be placed
(`_Group.waiting`): the last part to come found its pin already shut in by the others.

F66: the search for a track left out looks at the sites of a grid, and keeps one combination of those that are nearly the
same; what it takes may be one part 0.05 mm aside. So when it frees nothing, the same small shifts are tried for the
tracks that can take a via too (without the parts of a converter, that do not move for those).

F67: the rules of a group may not all fit at once; looking for each part only where it meets its own, the search found no
way at all and left the group as it was, with more rules broken than needed. So when it finds none, after all the other
searches, it is made again with each part up to STAY_REACH mm further than its tightest rule allows, or where it is now
(`stay`). A part with no site even so stays where it is, and the others go on without it (`_Group.nowhere`).

F69: the same for the pads whose net goes farther (`joint.shut_in`, F68), once nothing else is left to free: each one counts
as SHUT_IN tracks left out in the search made for it (`_Group.far`). And the parts that `conservative` leaves where they
were may be one of those moved a little aside, for a pad shut in only: nothing else in the group search moves them. What
frees a track may shut in one of these pads, and that one is freed next; if it is not, the parts go back to the best of the
ways they went through.

F78: a rule is worth a detour. The search for a broken rule may leave one more track going round something for each rule
it mends; that one has to be a detour, not a track without a route, nor a capacitor blocked. Before, it could leave none.
And if no way served, it is made again with more of what is around. The loose parts up to LOOSE_FARTHER times as far are
lifted too: a way that met the rules was lost because a capacitor found no room among those that were not. And the
decoupling capacitors of the pins between those that the rules name join the group (`_among`): placed after it, they found
their pin shut in. On the board it was found on, neither was enough without the other.

F85: the resistors of the dividers that neighbouring pins of an IC read, without any rule, compete for the same few
millimetres too. One at a time, the first one stood across the front of three pins, and those of the others ended up 5
to 7 mm away. So when one of them is more than READ_FAR mm from its pin, they form a group (`_readers`), and each is
looked for around its pin, or where it is now. Nothing else moves: with the loose parts around lifted too, a capacitor
went from 1.2 to 2.5 mm from its pin for a resistor. A way serves if they come nearer to their pins, by READ_GAIN mm
in all, and the tracks that cross, do not fit in their pass or are left out are no more than before, all together.

F88: the search for a track left out lifts other parts than the one for a broken rule, and may find what that one did
not. It threw it away if the track was left out as before: on a private board, a way with the two capacitors of a pin
0.9 mm nearer to it, in all, and nothing worse. So the last of those searches (`stay`), if it frees no track, may keep a
way that leaves the parts nearer to the rules they break. And what moves in the searches after that for the rules may
leave room for a part that broke one: at the end each of those is looked at again, on its own, and moves if it leaves
no more tracks out. Both only to meet one more, or for NEARER mm in all: a few hundredths off a rule that cannot be met
move parts for nothing (F54). In all, and measured once they end: 0.02 mm of one part may be what leaves room for the
next, or for a track.
"""
from __future__ import annotations

import itertools
import math
from dataclasses import replace

import numpy as np
import shapely

from . import place as P
from .joint import GRID, Link, filtered, lay, links, shut_in, tied_pads
from .local_routing import MARGIN, STEP, distances, length, on_front, track_room
from .model import Board, Footprint, Pad, is_ground
from .orient import NO_ROUTE, rotations
from .passes import room, tight_passes
from .verify import (FAN_BEHIND, FAN_NEIGHBOURS, FAN_RADIUS, _is_capacitor, converter_loops, decoupling, out_of_order,
                     segments_cross, fan_tracks, fanout_crossings, home_pin, is_fanned, rf_choke, separation, separations,
                     switch_nodes, tie_shapes, wrap)

GROUP_MAX = 5          # parts searched at once
GROUP_WIDE = 8         # ...if that is not enough: with those that compete with one of them, and so on (F61)
GROUP_SPAN = 2.0       # mm between the pad of the broken rule and those the rules of the others name
LOOSE_REACH = 3.0      # mm from that pad: parts without rules that are lifted too, and placed again after the group
BESIDE_SPAN = 1.5      # mm from the pins their rules name: those of other parts, whose tracks they may get in the way of
PASS_ROUNDS = 3        # F59: times the search is made again for a pass where not all the tracks fit
LOOSE_NEXT = 1.0       # ...or from a part of the group: a ferrite next to the inductor closed its best site
LOOSE_FARTHER = 2.0    # times both, if with those no way serves for a broken rule (F78)
COARSE, FINE = 0.1, 0.025    # mm of the two grids
SITES = 600            # cheapest sites of each part
BEAM, POOL = 150, 600  # combinations kept at each step, and at the last one
WIDER = 2              # ...times this, and as many finalists, for a group of more than GROUP_MAX (F61)
BEHIND = 1.25          # mm: the bulk capacitor right behind the small one (F72): on finished boards, 0.2 to 1.2
PAIR_TRIES = 16        # sites of the small capacitor of a converter's input, each with the best one left for the big (F72)
FINALISTS, REFINED, SETTLED = 16, 8, 3    # measured on the coarse grid; searched again on the fine one; finished
STAY_REACH = 1.0       # mm further than its rule allows that a part is looked for, if they cannot all meet theirs (F67)
DETOUR = 1.5           # mm: a track to its pin this much longer than straight goes round something
FAR = 15.0             # mm: how far the way from a pin is looked for, for the sites of a part tied to it (F61)
APART = 1.0            # mm (a different rotation counts as 0.5) between two finalists, all their parts together
IN_THE_WAY = 3.0       # quick cost of a track that runs into another pad: like a crossing, a detour or two vias
BLOCKED = 20.0         # ...and of a decoupling capacitor's own pad in the way: the group cannot end up blocked
TRACKS_AROUND = 2.0    # mm round the parts of a group: the short tracks measured with theirs (F62)
LEFT_OUT = 10.0        # quick cost of a track without a way beside the others, in the search made for it
GIVE = 0.25            # mm that a converter's switch node and loops may grow to free one of those ends, if nothing else does
NUDGE = (0.05, 0.1, 0.2, 0.3)      # mm that one or two of the NUDGED parts next to a track left out are moved aside
NUDGED, NUDGES = 3, (400, 200)     # ...and how many ways are looked at: for an end shut in (F65), and for the other tracks (F66)
SHUT_IN = 5            # tracks left out that an end without room for its via counts as: there is no way to route it (F65)
LAID_MAX = 6           # parts of its group
LAID_GROUPS = 12       # groups tried at most
LAID_BEAM, LAID_FINE = 40, 10    # combinations whose tracks are laid at each step, and at the end on the fine grid
ROUGH = 0.05           # mm of the grid for those tracks in the first ones; the ways found are measured on `joint.GRID`
NEARER = 0.1           # mm that the parts have to come nearer to their rules, if they meet none more, to move for that (F88)
READ_FAR = 3.0         # mm from the pin that reads its node: a resistor farther is placed again with those beside it (F85)
READ_NEXT = 1.0        # mm between the pins of two of them, each one to the next
READ_REACH = (4.0, 8.0)          # mm around its pin where each is looked for: or as far as it is now, up to the second
READ_STEP = 0.25       # mm of the first grid: on that of COARSE, the cheapest sites of all of them were the same few
READ_GAIN = 0.5        # mm that they come nearer to their pins, all together, for a way to serve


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


def _barred(a, b, own, m: float) -> np.ndarray:
    """`local_routing.blocks` with boxes: pad `own` stands less than `m` mm (`track_room`) from the shortest line between
    `a` and `b`."""
    def ends(a0, a1, b0, b1):
        mid = (np.maximum(a0, b0) + np.minimum(a1, b1)) / 2
        return np.where(a1 < b0, a1, np.where(b1 < a0, a0, mid)), np.where(a1 < b0, b0, np.where(b1 < a0, b1, mid))
    x0, x1 = ends(a[0], a[2], b[0], b[2])
    y0, y1 = ends(a[1], a[3], b[1], b[3])
    return _hits(x0, y0, x1, y1, (own[0] - m, own[1] - m, own[2] + m, own[3] + m)) & \
        ((np.abs(x1 - x0) > 1e-9) | (np.abs(y1 - y0) > 1e-9))


# ------------------------------------------------------------------ the track a "near" is there for (F61)

def _ties(board: Board, h: Footprint, restr) -> list[tuple[Pad, Pad, tuple]]:
    """The "near" rules between two pads of one net, that a track will join → [(pad of `h`, the other one, rule)]. Not
    those of the ground: the copper pour joins them; nor those of the back: the raster is that of the front."""
    out, hs = [], board.by_ref()
    for r in restr:
        if r[0] != "near" or ":" not in r[2] or ":" not in r[1]:
            continue
        ref, n = r[2].split(":", 1)
        mine = next((p for p in h.pads if p.number == r[1].split(":", 1)[1]), None)
        other = next((p for p in hs[ref].pads if p.number == n), None) if ref in hs else None
        if mine is not None and other is not None and mine.net and mine.net == other.net and not is_ground(mine.net) \
                and on_front(mine) and on_front(other):
            out.append((mine, other, r))
    return out


def _goes_round(straight: float, mm: float | None) -> bool:
    return mm is None or mm > straight + DETOUR


def _round_about(board: Board, h: Footprint, restr, raster) -> list[tuple]:
    """The "near" rules of `h` whose track has no way or goes round something (`raster`: with everything on it)."""
    out = []
    raster.lift(h)
    own = [(p.net, p.polygon()) for p in h.pads]
    for p, other, r in _ties(board, h, restr):
        a, b = p.polygon(), other.polygon()
        x0, y0, x1, y1 = shapely.union(a, b).bounds
        v = raster.window(x0 - MARGIN, y0 - MARGIN, x1 + MARGIN, y1 + MARGIN)
        if _goes_round(a.distance(b), length(v, v.blocked(p.net, own), a, b)):
            out.append(r)
    raster.put(h)
    return out


# ------------------------------------------------------------------ sites of a part, and of two

def _sites(board: Board, nets: dict, h: Footprint, obst, raster, assigned: dict, served: set, restr, cand: np.ndarray,
           angles=None, straight: bool = False, reserve: bool = False) -> tuple[np.ndarray, list]:
    """The sites `cand` of `h` that pass the filter of `place`, against `board` (what stays): rows (x, y, rotation,
    quick cost), cheapest first; and the tracks it would bring to the ICs (`place._fan`). `straight` (F61): only those
    from which the tracks its "near" rules are there for do not go round something. `reserve` (F67): also those too far
    from the pin it decouples."""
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
    ways = []                                                  # F61: from each pad a "near" ties it to, to everywhere
    for p, other, _ in _ties(board, h, restr):
        half = max(math.dist((q.x, q.y), (h.x, h.y)) for q in h.pads)
        x0, y0, x1, y1 = other.polygon().bounds
        v = raster.window(min(x0, cand[:, 0].min() - half) - MARGIN, min(y0, cand[:, 1].min() - half) - MARGIN,
                          max(x1, cand[:, 0].max() + half) + MARGIN, max(y1, cand[:, 1].max() + half) + MARGIN)
        ways.append((p.number, (x0, y0, x1, y1), v, distances(v, v.blocked(p.net), other.polygon(), FAR)))
    rows = [np.zeros((0, 4))]
    for g in angles:
        hr = h.move_to(0.0, 0.0, g)
        if (f := P._filter(h, hr, g, cand, obst, raster, pins, dests, power, board, restr, reserve, fan)) is None:
            continue
        X, Y, G, cost, _ = f
        cost, ok = cost.copy(), np.ones(len(X), dtype=bool)
        if tree is not None:
            i, j = tree.query(shapely.box(*_shift(hr.body(0).bounds, X, Y)), predicate="intersects")
            np.add.at(cost, i[foreign[j]], P.EXIT_PENALTY)
        for pad, key, m, _, _ in fan:                          # its other pad between this one and the pin
            q = next(p for p in hr.pads if p.number == pad)
            to = next(p for p in hs[key[0]].pads if p.number == key[1])
            pin = to.polygon().bounds
            near = np.hypot(X + q.x - m.px, Y + q.y - m.py) <= FAN_RADIUS
            if not near.any():
                continue
            x0, y0, x1, y1 = _shift(q.polygon().bounds, X, Y)   # its track, across the front of other pins of that IC
            tx, ty = P._tip(to, hs[key[0]])
            ends = np.stack([np.full(len(X), tx), np.full(len(X), ty), np.clip(tx, x0, x1), np.clip(ty, y0, y1)], axis=1)
            here = np.flatnonzero(near)
            i, j = tree.query(shapely.linestrings(ends[here].reshape(-1, 2, 2)), predicate="intersects")
            others = np.array([net != q.net and ic == key[0] for net, _, ic in obst.exits], dtype=bool)
            np.add.at(cost, here[i[others[j]]], IN_THE_WAY)
            for o in hr.pads:
                if o.copper and o.net != q.net:
                    supply = bool(pins) and q.net == power
                    cost += (BLOCKED if supply else IN_THE_WAY) * \
                        (near & _barred(pin, _shift(q.polygon().bounds, X, Y), _shift(o.polygon().bounds, X, Y),
                                        track_room(board, to, q, o, supply)))
        for number, dest, v, mm in ways:                       # F61: how much longer than straight, with what stays
            q = next(p for p in hr.pads if p.number == number)
            b = q.polygon().bounds
            j = np.clip(np.floor((Y + q.y) / STEP).astype(int) - v.ky, 0, v.ny - 1)
            i = np.clip(np.floor((X + q.x) / STEP).astype(int) - v.kx, 0, v.nx - 1)
            more = mm[j, i] - min(b[2] - b[0], b[3] - b[1]) / 2 - _box_gap(_shift(b, X, Y), dest)
            if straight:
                ok &= more <= DETOUR
            else:
                cost += P.WEIGHT["pin"] * np.where(more > DETOUR, np.minimum(more, NO_ROUTE), 0.0)
        rows.append(np.stack([X, Y, G, cost], axis=1)[ok])
    s = np.concatenate(rows)
    return s[np.argsort(np.round(s[:, 3], 9), kind="stable")], fan


def _pair_costs(board: Board, a: Footprint, b: Footprint, sa: np.ndarray, sb: np.ndarray, fan_a: list, fan_b: list,
                rules: dict, exempt: set, nets: dict) -> np.ndarray:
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
            if not {a.ref, b.ref} & exempt and P.at_its_pad(a, b, nears):   # F76: only by their copper
                for p, q in tie_shapes(A, B):
                    w[P._overlap_sat(P._piece(p), P._piece(q), dx.ravel(), dy.ravel()).reshape(w.shape)] = np.inf
            elif not {a.ref, b.ref} & exempt:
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
                    own = [(o, _shift(o.polygon().bounds, dx, dy)) for o in A.pads if o.copper and o.net != p.net] + \
                        [(o, o.polygon().bounds) for o in B.pads if o.copper and o.net != p.net]
                    for o, at in own:                          # the other pad of one of them, between the two
                        w += (BLOCKED if caps else IN_THE_WAY) * _barred(pa, qb, at, track_room(board, p, q, o, caps))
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

def _cheapest(bound: np.ndarray, node: np.ndarray, site: np.ndarray, nodes: list):
    """(node, site), cheapest `bound` first, and with the same one, by the sites picked. One by one: few are looked at,
    and sorting them all took a sixth of the time of the placer on a private board."""
    ranked = ((round(float(bound[t]), 6), int(node[t]), int(site[t])) for t in np.argsort(bound, kind="stable"))
    for _, same in itertools.groupby(ranked, key=lambda t: t[0]):
        yield from sorted(((i, k) for _, i, k in same), key=lambda t: (nodes[t[0]][1], t[1]))


def _search(sites: dict[str, np.ndarray], pairs: dict, order: list[str], beam: int, keep: int, out=None) -> list[tuple]:
    """→ [(quick cost, {ref: index of its site})], cheapest first. At each step a combination is worth its cost plus the
    cheapest site each part still to come has left, so one that leaves a part without a site is dropped at once. `out`
    (F62): how many tracks have no way with those parts there; each costs LEFT_OUT, from the first step on."""
    nodes, before = [(0.0, (), [sites[v][:, 3] for v in order])], {(): 0}
    for depth, v in enumerate(order):
        rest = order[depth + 1:]
        kids = [(np.zeros(0),) * 3]
        for i, (cost, picks, left) in enumerate(nodes):
            ks = np.flatnonzero(np.isfinite(left[0]))
            bound = cost + left[0][ks]
            for r, u in enumerate(rest, 1):
                bound = bound + (left[r][None] + pairs[v, u][ks]).min(axis=1)
            ok = np.isfinite(bound)
            kids.append((bound[ok], np.full(ok.sum(), i), ks[ok]))
        last, nodes, cells = nodes, [], {}
        for i, k in _cheapest(*map(np.concatenate, zip(*kids)), last):       # few of each corner of the space, or one
            cost, picks, left = last[i]                                       # fills the beam
            cost, picks = cost + float(left[0][k]), picks + (k,)
            cell = tuple((round(sites[u][k, 0] / 0.4), round(sites[u][k, 1] / 0.4), sites[u][k, 2])
                         for u, k in zip(order, picks))
            if cells.get(cell, 0) >= (3 if rest else 1):
                continue
            cells[cell] = cells.get(cell, 0) + 1
            nodes.append((cost, picks, [left[r] + pairs[v, u][picks[-1]] for r, u in enumerate(rest, 1)]))
            if len(nodes) >= (beam if rest or out is not None else keep):
                break
        if out is not None:                                    # (their cost has the count of the step before in it)
            now = {picks: out(dict(zip(order, picks))) for _, picks, _ in nodes}
            nodes = [(cost + LEFT_OUT * (now[picks] - before[picks[:-1]]), picks, left) for cost, picks, left in nodes]
            before = now
    if out is not None:
        nodes.sort(key=lambda t: (round(t[0], 6), t[1]))
    return [(cost, dict(zip(order, picks))) for cost, picks, _ in nodes]


def small_first(board: Board, pin: str, big: str, small: str, assigned: dict, raster, interior, exempt, served,
                restr_of) -> tuple[Footprint, Footprint] | None:
    """F72: capacitors `small` and `big` of a converter's input `pin` placed again, the small one nearer: each of the
    PAIR_TRIES best sites of the small one, no farther from the pin than the big one is now, with the best site left for
    the big one; the cheapest pair, neither blocked, the big one at most BEHIND farther from the pin than the small one.
    One after the other, the first took the site that left the second no good one. None if there is no such pair, or if
    it costs more than what is there: on two private boards the small one got nearer a buck's pin and the bulk one, that
    closes its loop, went 3 mm away, or its ground 0.5 mm farther. The raster is left up to date."""
    ref, _, n = pin.partition(":")
    hs = board.by_ref()
    was, h, m = (hs[big], hs[small]), hs[big], hs[small]
    # (in a SoC's DC/DC both go to the pin alone: its ground pin is the output capacitor's, beyond the switch pin: F55)
    inside = {x.loop[0] for x in board.footprints if P._inside_ic(x, hs) == "own"}
    rest = [replace(x, returns=()) if x.ref in inside else x for x in board.footprints if x.ref not in (big, small)]
    stays, obst = replace(board, footprints=rest), P._Obstacles(rest, exempt)
    q = next(q for q in hs[ref].pads if q.number == n)
    reach = P.pin_gap(h, hs[ref], n) + max(math.dist((p.x, p.y), (m.x, m.y)) + max(p.width, p.height) / 2 for p in m.pads)

    def serves(c: Footprint, b: Footprint) -> bool:
        both = replace(board, footprints=rest + [c, b])
        return 0 < P.pin_gap(b, hs[ref], n) - P.pin_gap(c, hs[ref], n) <= BEHIND and \
            not any(d["blocked"] for d in decoupling(both, assigned, raster, only={big, small}))

    def cost_of(c: Footprint, b: Footprint) -> float:          # (both on the raster)
        cost = 0.0
        for u, v in ((c, b), (b, c)):
            raster.lift(u)
            alone = replace(board, footprints=rest + [v])
            cost += P._score(alone, alone.nets(), u, obst.plus([v]), (ref, n), restr_of(u.ref, u, alone.footprints),
                             raster, assigned)
            raster.put(u)
        return cost

    most = cost_of(m, h) + P.MIN_GAIN
    for x in was:
        raster.lift(x)
    found, _ = _sites(stays, stays.nets(), m, obst, raster, assigned, served, restr_of(small, m, rest),
                      P._fine_grid(q.polygon().bounds, reach, COARSE))
    tried, best = [], None
    for x, y, a, _ in found:
        if len(tried) == PAIR_TRIES:
            break
        if any(math.dist((x, y), t[:2]) + 0.5 * (a != t[2]) < APART / 2 for t in tried):
            continue
        c = m.move_to(round(float(x), 6), round(float(y), 6), float(a))
        if not P._valid(stays, c, obst, interior, restr_of(small, c, rest)):
            continue
        tried.append((x, y, a))
        raster.put(c)
        there = replace(board, footprints=rest + [c])
        r = P._place_one(there, there.nets(), h, obst.plus([c]), interior, assigned, served,
                         restr_of(big, h, there.footprints), raster, unblocked=True)
        if r is not None:
            raster.put(r[0])
            for again in (False, True):        # the small one was placed without its rail: once more, with it there
                if again:
                    raster.lift(c)
                    there = replace(board, footprints=rest + [r[0]])
                    r2 = P._place_one(there, there.nets(), m, obst.plus([r[0]]), interior, assigned, served,
                                      restr_of(small, m, there.footprints), raster, unblocked=True)
                    c = r2[0] if r2 is not None else c
                    raster.put(c)
                    if r2 is None:
                        break
                if serves(c, r[0]) and (cost := cost_of(c, r[0])) < (best[0] - 1e-6 if best else most):
                    best = cost, (c, r[0])
            raster.lift(r[0])
        raster.lift(c)
    for x in best[1] if best else was:
        raster.put(x)
    return best[1] if best else None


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


def _group(board: Board, x: str, movable: set, nears: dict, restr, raster=None,
           most: int = GROUP_MAX) -> tuple[list[str], object, str] | None:
    """The part `x`, that breaks a rule, or with `raster` that breaks none but meets one with a track that goes round
    something (F61), with the movable ones that compete with it, tightest rule first; over GROUP_MAX, also those that
    compete with these, and so on → (refs, where, why). None if it is not so or nobody competes."""
    hs = board.by_ref()
    breaks = _shortfall(board, hs[x], restr)[0] > 0
    if breaks == (raster is not None):
        return None
    if breaks:
        broken = [r for r in nears[x] if _shortfall(board, hs[x], [r])[0]] or nears[x][:1]
        why = f"one at a time, {x} broke a rule"
    elif broken := _round_about(board, hs[x], nears[x], raster):
        why = f"one at a time, {x} was near {broken[0][2]} but its track had to go round"
    else:
        return None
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
    group = [x] + sorted((y for y in ties if y != x), key=lambda y: (ties[y], y))
    if most > GROUP_MAX:
        def pads(ref):
            return [P._other_geom(board, r[2]).centroid for r in nears[ref] if r[2].split(":")[0] in hs
                    and r[2].split(":")[0] not in movable]
        for y in group:                                        # (it grows while it is walked)
            near = [(min(p.distance(q) for p in pads(z) for q in pads(y)), z) for z in sorted(movable - set(group))
                    if pads(z) and pads(y)]
            group += [z for d, z in sorted(near) if d <= GROUP_SPAN / 2]
    group = group[:most]
    return (group, at, why) if len(group) > 1 else None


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


def _in_the_way(board: Board, q: Link, movable: set, assigned: dict, ties, own, kept) -> tuple[list[str], object, set[str]] | None:
    """F62: the movable parts at the ends of a track that has no way with the others there (`joint.Link`), at those of
    the tracks laid where it would go, and at those of the pins next to them, nearest first → (refs, where, the pins).
    F69: or of a pad shut in, `q` without `b`: first the ones at the ends of the tracks in its way."""
    straight = shapely.shortest_line(q.a[1].polygon(), q.b[1].polygon()) if q.b else q.a[1].polygon()
    at, mine = straight.centroid, len(q.ends)
    ends = [e for t in (q, *q.over) for e in t.ends]
    hs, nets = board.by_ref(), board.nets()
    near = {h.ref for h, _ in ends[mine:]}
    first = set() if q.b else set(near)
    pins = {f"{h.ref}:{p.number}" for h, p in ends if h.ref not in movable}
    for ic in {h.ref for h, _ in ends if h.ref not in movable and is_fanned(h)}:
        near |= {t.target.split(":")[0] for t in _next_to(hs[ic], pins, nets, assigned)}
    near |= {r for r in movable if hs[r].body(0).distance(straight) <= LOOSE_NEXT}
    group = [h.ref for h, _ in ends[:mine]] \
        + sorted(near, key=lambda r: (r not in first, round(hs[r].body(0).distance(at), 6), r))
    group = [r for r in dict.fromkeys(group) if r in movable][:GROUP_WIDE]
    if group and not {h.ref for h, _ in ends[:mine]} & set(group):     # no end may move: is it the parts, or the rest?
        less = replace(board, footprints=[h for h in board.footprints if h.ref not in group])
        todo = lay(less, links(less, assigned, ties, own), kept=kept[GRID], vias=not q.b)
        still = [t for t in todo if t.mm is None] if q.b else shut_in(less, todo, kept[GRID])
        if any({id(p) for _, p in t.ends} == {id(p) for _, p in q.ends} for t in still):
            return None
    return (group, at, pins) if group else None


def _among(hs: dict[str, Footprint], pins: set[str], assigned: dict) -> list[str]:
    """F78: the capacitors that decouple a pin between two of `pins` ("U1:29", "U1:31"), in the same row."""
    def at(name: str) -> list[tuple[float, float]]:
        ic, _, n = name.partition(":")
        return [(p.x, p.y) for p in hs[ic].pads if p.number == n] if ic in hs else []

    def between(name: str) -> bool:
        ends = [p for x in sorted(pins) if x.split(":")[0] == name.split(":")[0] for p in at(x)]
        return any(math.dist(a, q) + math.dist(q, b) <= math.dist(a, b) + 0.05
                   for q in at(name) for a, b in itertools.combinations(ends, 2))
    return [ref for ref, name in sorted(assigned.items()) if ref in hs and name not in pins and between(name)]


def _reader(h: Footprint, nets) -> tuple[Footprint, Pad, Pad] | None:
    """F85: the IC and the pin that read the node of a resistor (F77), and the resistor's pad on it."""
    for p in h.pads:
        if (at := home_pin(h, p, nets)) is not None and at[2] == "reads":
            return at[0], at[1], p
    return None


def _readers(board: Board, movable: set, nears: dict) -> list[tuple[list[str], object, set[str], str]]:
    """F85: the movable resistors without a "near" whose nodes are read by two or more pins of an IC next to each other,
    if one of them is more than READ_FAR mm from its own: the farthest GROUP_WIDE, farthest first → [(refs, where, the
    pins, why)]. Those of a single pin gained nothing from it."""
    nets, by = board.nets(), {}
    for h in board.footprints:
        if h.ref in movable and not nears[h.ref] and (at := _reader(h, nets)) is not None and at[0].ref not in movable:
            by.setdefault((at[0].ref, at[1].number), (at[1], []))[1].append(
                (round(at[2].polygon().distance(at[1].polygon()), 6), h.ref))
    out, left = [], sorted(by)
    while left:
        run = [left.pop(0)]
        for ic, n in run:                                      # (it grows while it is walked)
            q = by[ic, n][0]
            run += [k for k in left if k[0] == ic and math.dist((q.x, q.y), (by[k][0].x, by[k][0].y)) <= READ_NEXT]
            left = [k for k in left if k not in run]
        far = sorted((-mm, ref) for k in run for mm, ref in by[k][1])[:GROUP_WIDE]
        if len(run) > 1 and -far[0][0] > READ_FAR:
            out.append(([ref for _, ref in far], shapely.MultiPoint([(by[k][0].x, by[k][0].y) for k in run]).centroid,
                        {f"{ic}:{n}" for ic, n in run},
                        f"one at a time, {far[0][1]} was {-far[0][0]:.1f} mm from its pin"))
    return out


def _settled(board: Board) -> set[str]:
    """F62: the parts not to move for a track that can take a via: a converter's inductor and the capacitors of its loops
    (F47, F49, F52) and the RF chokes (M5, M7). What puts them where they are is not all in their cost: on a private
    board, a track between two capacitors of a supply took the input one from 0.6 to 1.7 mm of the converter's ground,
    and its inductor right next to the radio, that asks for 1.5 mm."""
    return _chokes(board) | {d["inductor"] for d in switch_nodes(board)} \
        | {d[k] for d in converter_loops(board) for k in ("input", "output") if d[k]}


def _chokes(board: Board) -> set[str]:
    nets = board.nets()
    return {h.ref for h in board.footprints if rf_choke(h, nets) is not None}


def _hot(board: Board) -> dict[tuple, float]:
    """F65: mm of the switch node and of the two loops of each converter, by its inductor (F47, F49)."""
    return {(d["inductor"], d["pad"]): d["mm"] for d in switch_nodes(board)} \
        | {(d["inductor"], k): d[k] for d in converter_loops(board) for k in ("input_mm", "output_mm") if d[k] is not None}


def _next_to(ic: Footprint, pins: set[str], nets, assigned: dict) -> list:
    """The tracks leaving `ic` from `pins` ("U2:31") and from those within BESIDE_SPAN of one of them."""
    named = [(p.x, p.y) for p in ic.pads if f"{ic.ref}:{p.number}" in pins]
    near = {p.number for p in ic.pads if any(math.dist((p.x, p.y), q) <= BESIDE_SPAN for q in named)}
    return [t for t in fan_tracks(ic, nets, assigned) if t.pin in near]


def place_together(board: Board, result: Board, done: dict, movable: set, assigned: dict, raster, interior, exempt: set,
                   served: set, restr_of, rules: dict, aside: set = frozenset()) -> Board:
    """See the module's docstring. `movable`: the parts placed in this run; `done`: what is told of each (updated);
    `aside` (F69): those that stay where they were, that only move a little and for a pad shut in."""
    footprints = list(result.footprints)
    nears = {ref: [r for r in P._constraints_of(ref, rules) if r[0] == "near"] for ref in movable}
    ties, hot = tied_pads(board, rules), {}
    own, kept = filtered(board, board.nets()), {GRID: {}, ROUGH: {}}              # F62
    tried, unfit = set(), set()
    was = {h.ref: (h.x, h.y) for h in board.footprints if h.ref in aside}
    freed = False                                              # F88: whether the last search that moved something freed a track

    def search(group: list[str], at, pins: set[str], why: str, for_pass: bool = False,
               around: bool = False, laid: bool = False, shut: bool = False, alone: bool = False,
               nudge: bool = False, stay: bool = False, far: tuple = (), farther: bool = False,
               reads: bool = False) -> bool:
        """Places `group` again at once, with what lies around `at`; `pins`: those its tracks compete at; `for_pass`:
        to open a pass, with no rule broken (F59); `around`: for a track that goes round something (F61); `laid`: for
        one that does not fit with the others (F62); `shut`: nor has room for a via (F65); `alone`: without the loose parts
        around; `nudge`: only a little aside (F65); `stay`: where the search without it found no way that meets the rules of
        all of them, each may also stay where it is (F67); `far`: for the first of these pads that have to go farther and
        are shut in, (part, which of its pads) (F69); `farther`: with the loose parts farther away and `_among` too (F78);
        `reads`: the resistors of `_readers`, each around its pin (F85)."""
        nonlocal footprints, freed
        key = frozenset(group), around, laid, shut, nudge, far[:1], farther, reads
        if (key, stay) in tried or stay and key not in unfit:
            return False
        tried.add((key, stay))
        current = replace(board, footprints=footprints)
        hs = current.by_ref()

        def lifted(times: float) -> list[str]:
            return [h.ref for h in footprints if h.ref in movable and h.ref not in group and not nears[h.ref]
                    and (h.body(0).distance(at) <= times * LOOSE_REACH
                         or any(h.body(0).distance(hs[v].body(0)) <= times * LOOSE_NEXT for v in group))]
        loose = [] if reads or alone else lifted(1.0)
        if farther:
            among = [r for r in _among(hs, pins, assigned) if r in movable and r not in group and not nears[r]]
            if not among and lifted(LOOSE_FARTHER) == loose:
                return False
            group = (group + among)[:GROUP_WIDE]
            loose = lifted(LOOSE_FARTHER)
        # those that stay but bring their tracks to pins next to the group's: what the group does to them counts
        beside = {t.target.split(":")[0] for ic in {n.split(":")[0] for n in pins}
                  if ic not in movable and ic in hs and is_fanned(hs[ic])
                  for t in _next_to(hs[ic], pins, current.nets(), assigned)}
        if laid:                                               # F62: placed after the others, they shut their tracks
            group, loose = (group + [r for r in loose if r not in settled and not alone and not nudge])[:LAID_MAX], []
        while True:
            g = _Group(board, footprints, group, loose, sorted(beside - set(group) - set(loose)), assigned, raster, interior,
                       exempt, served, restr_of, rules, (ties, own, kept), far)
            best = g.solve(for_pass, around, laid, hot if shut else None, nudge, stay, alone and not laid, reads)
            if best is not None or not g.nowhere:
                break
            group = [r for r in group if r not in g.nowhere]   # F67: those stay where they are, and the others go on
            if not group:
                return False
        if best is None:
            if not g.fits:
                unfit.add(key)
            return False
        freed = laid and not g.nearer
        if g.nearer:
            why = f"nearer to their rules; {why}"
        by = {h.ref: h for h in best}
        footprints = [by[h.ref] if h.ref in done else h for h in footprints]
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
            if ref in aside:
                kind, _, told = d.reason.partition(": ")       # (it may have said why it moved, or what still fails)
                told = told.removeprefix("where it was, ")
                d.reason = f"moves {math.dist((h.x, h.y), was[ref]):.2f} mm: where it was, " + \
                    (f"{told}; {why}" if kind.startswith("moves") else why if told.startswith("already") else f"{why}; {told}")
                continue
            mates = ", ".join(r for r in group if r != ref)
            d.reason = f"{before}{reason} (placed {f'together with {mates}' if mates else 'again'}: {why})"
        return True

    def measured() -> tuple[list[Link], list, int]:
        """F62: the short tracks, laid; F69: the pads shut in that have to go farther; and how many are left out, all told."""
        current = replace(board, footprints=footprints)
        todo = lay(current, links(current, assigned, ties, own), kept=kept[GRID], vias=True)
        farther = shut_in(current, todo, kept[GRID])
        return todo, farther, sum(1 + SHUT_IN * len(q.shut) for q in todo if q.mm is None) + SHUT_IN * len(farther)

    def missed() -> tuple[int, float]:
        """How many "near" the parts placed break, and by how many mm in all."""
        current = replace(board, footprints=footprints)
        each = [_shortfall(current, h, nears[h.ref]) for h in footprints if h.ref in movable]
        return sum(n for n, _ in each), sum(mm for _, mm in each)

    def as_now(out: int) -> tuple:
        """To come back to it: tracks left out, the parts, what is told of them, how much the rules are missed by."""
        return out, footprints, {ref: replace(d) for ref, d in done.items()}, missed()

    def worth(now: tuple, then: tuple) -> bool:
        """F88: whether the rules are met better: one more, or NEARER mm in all."""
        return now[3][0] < then[3][0] or now[3][1] <= then[3][1] - NEARER

    def back(to: tuple):
        """The parts, and what is told of them, as they were in `to` (the caller holds the same objects)."""
        nonlocal footprints
        for h, was in zip(footprints, to[1]):
            if h is not was:
                raster.lift(h)
                raster.put(was)
        for ref, d in to[2].items():
            vars(done[ref]).update(vars(d))
        footprints = to[1]

    # F61: first those that break a rule, so that no track is made shorter with one still broken; and the wide group, if
    # the other did not fix it. F78: then `farther`, only for a rule broken. F67: `stay`, after all the others
    for around, stay, farther in ((False, False, False), (False, False, True), (False, True, False), (True, False, False),
                                  (True, True, False)):
        for x in sorted(movable):
            for most in (GROUP_MAX, GROUP_WIDE):
                current = replace(board, footprints=footprints)
                hs = current.by_ref()
                g = _group(current, x, movable, nears, restr_of(x, hs[x], [h for h in footprints if h.ref != x]),
                           raster if around else None, most)
                if g is None:
                    break
                pins = {r[2] for ref in g[0] for r in nears[ref]}
                if not search(*g[:2], pins, g[2], around=around, farther=farther) and stay:
                    search(*g[:2], pins, g[2], around=around, stay=True)
    for g in _readers(replace(board, footprints=footprints), movable, nears):                            # F85
        search(*g, reads=True)
    for _ in range(PASS_ROUNDS if movable else 0):             # F59
        moved = False
        for tight in tight_passes(replace(board, footprints=footprints), assigned, raster):
            g = _in_the_pass(replace(board, footprints=footprints), tight, movable, assigned)
            track = tight["track"].replace(" → ", "–")         # (the reasons are cut at the arrows)
            why = f"{track} did not fit between {' and '.join(tight['between'])}"
            if g is not None and (search(*g, why, True) or search(*g, why, True, stay=True)):
                moved = True
                break                                          # the other passes were measured before that
        if not moved:
            break
    left, moved, settled = [LAID_GROUPS] * 2, True, _settled(replace(board, footprints=footprints))
    chokes, hot = _chokes(board), _hot(replace(board, footprints=footprints))
    best, start = (math.inf,), None
    while moved:                                               # F62
        current, moved = replace(board, footprints=footprints), False
        todo, farther, out = measured()
        # F65: first the ends shut in, that cannot take a via; if nothing else frees them, what is settled gives a little
        shut = sorted((q for q in todo if q.shut), key=lambda q: -len(q.shut))
        # F69: and at the end the pads shut in that have to go farther, each with where they all are, itself first. What
        # frees a track may shut in one of those, to be freed next: if it is not, the best way it went through stays
        at = [(q.a[0].ref, next(i for i, p in enumerate(q.a[0].pads) if p is q.a[1])) for q in farther]
        if out <= best[0]:
            best = as_now(out)
        if start is None or freed:                             # F88: what brought the parts here was worth it
            start = best
        for q, fixed, far in [(q, fixed, ()) for fixed in (settled, chokes) for q in shut] \
                + [(q, settled, ()) for q in todo if not q.shut] \
                + [(q, fixed, (k, *(x for x in at if x != k))) for fixed in (settled, chokes) for q, k in zip(farther, at)]:
            if q.mm is not None or not left[bool(far)]:
                continue
            g = _in_the_way(current, q, movable - fixed, assigned, ties, own, kept)
            a = _in_the_way(current, q, (movable | aside) - fixed, assigned, ties, own, kept) if aside and q.shut else g
            if all(x is None or ((frozenset(x[0]), False, True, bool(q.shut), x is not g, far[:1], False, False), False) in tried
                   for x in (g, a)):
                continue
            left[bool(far)] -= 1
            why = f"{q.name.replace(' → ', '–')} did not fit with the tracks beside it" \
                + (f", nor a via at {' and '.join(q.shut)}" if q.shut else "")
            if far:
                why = f"{q.name} was shut in" + " by " * bool(q.over) + " and ".join(t.name.replace(" → ", "–") for t in q.over)

            def again(g=g, **how) -> bool:
                return g is not None and search(*g, why, True, laid=True, shut=bool(q.shut), far=far, **how)
            if q.shut:                                         # F65: a little aside; if not, all of them anew; and if
                moved = again(a, nudge=True) or again() or g is not None and len(g[0]) > 1 and any(
                    again(([r], *g[1:]), alone=True) for r in g[0]) or again(stay=True)        # not, one, thoroughly
            else:                                              # F66: a little aside only if that frees nothing
                moved = again() or again(nudge=True) or again(stay=True)
            if moved:
                break
    if not worth(best, start):                                 # F88
        best = start
    back(best)                                                 # (the last ways tried may not be the best one)
    tried.clear()                                              # (what one of them did not find then, it may now)
    unfit.clear()
    before = best
    for x in sorted(movable):                                  # F88: what moved last may have left room for one of these
        current, h = replace(board, footprints=footprints), next(h for h in footprints if h.ref == x)
        broken = [r for r in nears[x] if _shortfall(current, h, [r])[0]]
        if not broken or (geo := P._other_geom(current, broken[0][2])) is None:
            continue
        how = [x], geo.centroid, {r[2] for r in nears[x]}, f"{x} broke a rule, and now there is room"
        if search(*how, alone=True) or search(*how, alone=True, stay=True):
            if (out := measured()[2]) > best[0]:
                back(best)
            else:
                best = as_now(out)
    if not worth(best, before):
        back(before)
    return replace(result, footprints=footprints)


class _Group:
    """One group of parts, lifted from the board: what stays, and how to measure a way of placing them."""

    def __init__(self, board, footprints, group, loose, beside, assigned, raster, interior, exempt, served, restr_of, rules,
                 tracks, far=()):
        self.board, self.footprints, self.group, self.refs = board, footprints, group, group + loose
        self.beside, self.loose, self.assigned, self.raster, self.interior = beside, loose, assigned, raster, interior
        self.exempt, self.served, self.restr_of, self.rules = exempt, served, restr_of, rules
        self.was = {h.ref: h for h in footprints if h.ref in self.refs}
        self.rest = [h for h in footprints if h.ref not in self.was]
        self.obst = P._Obstacles(self.rest, exempt)
        near = shapely.union_all([h.body(0) for h in self.was.values()])
        self.ics = {h.ref for h in footprints if is_fanned(h) and h.ref not in self.was
                    and h.body(0).distance(near) <= FAN_RADIUS}
        self.ties, self.own, self.kept = tracks
        self.zone, self.vias, self.hot = near.buffer(TRACKS_AROUND), False, None
        # F69: the pads shut in that have to go farther: the one it is for, with the tracks around it, and the others there
        hs = {h.ref: h for h in footprints}
        at = [hs[ref].pads[i].polygon() for ref, i in far]
        if far:
            self.zone = shapely.union(self.zone, at[0].buffer(TRACKS_AROUND))
        self.far = [k for k, g in zip(far, at) if self.zone.intersects(g)]
        self.seen: dict[tuple, bool] = {}                      # which points are in the zone (`within`)
        self.fits, self.nowhere = False, set()                 # F67: whether any way was found, and the parts without a site
        self.nearer = False                                    # F88: the way chosen frees no track, only meets its rules better
        nets = board.nets()
        self.nets = {p.net for h in self.was.values() for p in h.pads if p.net}
        self.others = [q for q in links(replace(board, footprints=self.rest), assigned, self.ties, self.own,
                                        set(nets) - self.nets) if self.within(q)]
        # F65: the pads that stay with a track to one of the group: (its part, net, the pad)
        now = links(replace(board, footprints=footprints), assigned, self.ties, self.own, self.nets)
        self.waiting = [(x[0].ref, q.net, y) for q in now for x, y in ((q.a, q.b), (q.b, q.a))
                        if x[0].ref in self.group and y[0].ref not in self.was]
        self.around = {h.ref for h in footprints if _is_capacitor(h) and
                       min(math.dist((h.x, h.y), (self.was[v].x, self.was[v].y)) for v in group) <= P.TURN_AROUND}

    def score(self, fps: list[Footprint], ref: str) -> tuple[float, int, int]:
        """`place._score` of `ref` where it is in `fps`, how many of its tracks have something in the way: without a
        route, or DETOUR longer than straight; and how many of these have no route. Of a part of the group, those to the
        pin it decouples or switches (its cost weighs the rest); of one beside it, all but its rail: it was there first,
        and nothing else speaks for it (on a private board, a way that met every rule left a 32 kHz crystal without a
        route to its pin)."""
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
        bad = [mm for name, straight, mm in routes if _goes_round(straight, mm)
               and (name.startswith(("pin ", "switch ")) if mine else not name.startswith("rail"))]
        return cost, len(bad), bad.count(None)

    def total(self, fps: list[Footprint], refs: list[str]) -> tuple[float, int, int, list[dict], set[str], int, tuple]:
        """The cost of `refs`, and of the parts beside them, with the detour of the tracks that do not fit in their pass
        (F59) and the tracks left out (F62); what makes a way worse whatever it costs: capacitors blocked and tracks with
        something in the way; the same with the tracks left without a pass, that go round by more than DETOUR or nowhere;
        those passes; the parts of the group whose track to the pin they decouple or switch has something in the way
        (F61); how many tracks are left out; and (the capacitors blocked, the tracks with no route at all) (F78)."""
        each = [self.score(fps, r) for r in refs + self.beside]
        tight = tight_passes(replace(self.board, footprints=fps), self.assigned, self.raster, self.ics)
        blocked, out = self.blocked(fps), self.left_out(fps, vias=self.vias)
        stuck = sum(n for _, n, _ in each) + blocked
        return (sum(c for c, *_ in each) + sum(min(NO_ROUTE, w["detour"] or NO_ROUTE) for w in tight)
                + P.CROSS_PENALTY * out, stuck,
                stuck + sum(1 for w in tight if w["detour"] is None or w["detour"] > DETOUR), tight,
                {r for r, (_, n, _) in zip(refs, each) if n and r in self.group}, out,
                (blocked, sum(k for *_, k in each)))

    def within(self, q) -> bool:
        """Whether a short track is one that the group may leave without a way (F62)."""
        def there(p) -> bool:
            if (p.x, p.y) not in self.seen:
                self.seen[p.x, p.y] = self.zone.contains(shapely.Point(p.x, p.y))
            return self.seen[p.x, p.y]
        return any(h.ref in self.was or there(p) for h, p in (q.a, q.b))

    def left_out(self, fps: list[Footprint], grid: float = GRID, vias: bool = True) -> int:
        """F62: how many of the short tracks around the group do not fit on F.Cu with the others (`joint`); and
        with `vias`, SHUT_IN more for each of their ends where none fits (F65)."""
        board = replace(self.board, footprints=fps)
        todo = [q for q in links(board, self.assigned, self.ties, self.own, self.nets) if self.within(q)]
        todo += [replace(q) for q in self.others]
        if vias and len(fps) < len(self.footprints):           # the parts still to come need a way out of their pins
            there = {h.ref for h in fps}
            todo += [Link(net, y, None) for ref, net, y in self.waiting if ref not in there]
        if vias and self.far:                                  # F69
            hs, nets = board.by_ref(), board.nets()
            shut = [(hs[ref], hs[ref].pads[i]) for ref, i in self.far if ref in hs]
            todo += [Link(p.net, (h, p), None, goes=[q for _, q in nets[p.net] if q.copper and on_front(q)
                                                     and not any(q is o for _, o in shut)]) for h, p in shut]
        return sum(1 + SHUT_IN * len(q.shut) for q in lay(board, todo, kept=self.kept[grid], grid=grid, vias=vias)
                   if q.mm is None)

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

    def away(self, fps: list[Footprint]) -> float:
        """F85: mm from the parts of the group to the pins that read them, all together."""
        nets = replace(self.board, footprints=fps).nets()
        each = [_reader(h, nets) for h in fps if h.ref in self.group]
        return sum(p.polygon().distance(q.polygon()) for _, q, p in each)

    def crossings(self, fps: list[Footprint]) -> int:
        return len(fanout_crossings(replace(self.board, footprints=fps), self.assigned))

    def solve(self, for_pass: bool = False, around: bool = False, laid: bool = False,
              hot: dict | None = None, nudge: bool = False, stay: bool = False,
              alone: bool = False, reads: bool = False) -> list[Footprint] | None:
        """The board's footprints with the group placed, or None if no way improves it. The raster is left up to date.
        `for_pass` (F59): a track that crosses another needs another layer just as one that does not fit in its pass, so
        a way with more of the two than before opens nothing (on a private board, 6 crossings for a detour of 1.15 mm).
        `around` (F61): it is for a track that goes round something, so a way that frees one may cost more. `laid` (F62):
        for one that has no way beside the others, so it has to free one, or with `stay` too leave the parts nearer to
        their rules (F88); `hot` (F65): nor room for a via at one end, and what `_hot` measured before the first of those
        searches; `nudge`: with the parts only a little aside. `alone` (F88): for one part that broke a rule, at the end:
        no more tracks may be left out. `reads` (F85): for resistors far from the pins that read them, so they have to come
        nearer; and, as `for_pass`, with no more tracks that cross or do not fit."""
        self.vias, self.hot = laid or alone, hot               # F65: a rule is not left broken for a via: they come after
        mends = not (for_pass or around or laid)               # F78
        now, stuck0, _, tight, _, out0, lost0 = self.total(self.footprints, self.refs)
        n, mm = self.broken(self.footprints)
        most = len(tight) + out0 + self.crossings(self.footprints) if for_pass or reads else math.inf
        away = self.away(self.footprints) - READ_GAIN if reads else math.inf
        for h in self.was.values():
            self.raster.lift(h)
        self.best = best = None
        self.start = n, mm + 1e-9
        ways = self.nudges(out0) if nudge else self.ways(around, laid, hot is not None, stay, reads)
        for fps in ways:                                        # each comes with its parts on the raster
            (cost, stuck, worse, tight, _, out, lost), (bn, bmm) = self.total(fps, self.refs), self.broken(fps)
            more = sum(max(0, z - a) for z, a in zip(lost, lost0))        # F78: blocked or without a route, not a detour
            may = stuck0 + n - bn if mends and not more else stuck0       # one more detour for each rule mended
            nearer = laid and stay and out == out0 and bmm < mm - 1e-3    # F88: frees none, but meets its rules better
            rank = (nearer, worse + bn + more if mends else worse, bn, cost)
            if (cost < now - P.MIN_GAIN or around and stuck < stuck0) and stuck <= may \
                    and (not laid or out < out0 or nearer) and (not alone or out <= out0) and bn <= n and bmm <= mm + 1e-9 \
                    and (best is None or rank < best[0]) \
                    and (not for_pass and not reads or len(tight) + out + self.crossings(fps) <= most) \
                    and (not reads or self.away(fps) <= away) \
                    and self.gives(fps):
                self.best, self.nearer = (rank, fps), nearer
                best = self.best
        for h in (best[1] if best else self.footprints):
            if h.ref in self.was:
                self.raster.put(h)
        return best[1] if best else None

    def gives(self, fps: list[Footprint], more: float = 0.0) -> bool:
        """F65: whether the converters are at most GIVE (and `more`) worse than in `hot`."""
        if not self.hot:
            return True
        now = _hot(replace(self.board, footprints=fps))
        return all(k in now and now[k] <= mm + GIVE + more for k, mm in self.hot.items())

    def nudges(self, out0: int):
        """F65, F66: the group as it was but for one or two of its first parts, a little aside: the ways that leave fewer
        tracks out than `out0`, the shortest first."""
        steps = [(d * x, d * y) for d in NUDGE for x, y in ((1, 0), (0, 1), (-1, 0), (0, -1))]
        at = {}
        for v in self.group[:NUDGED]:
            h, others = self.was[v], [x for x in self.footprints if x.ref not in self.group]
            moves = [h.move_to(round(h.x + x, 6), round(h.y + y, 6), h.angle) for x, y in steps]
            at[v] = [m for m in moves if P._valid(replace(self.board, footprints=others), m, self.obst, self.interior,
                                                  self.restr_of(v, m, others), h)]
        ways = [(m,) for v in at for m in at[v]] + [w for u, v in itertools.combinations(at, 2)
                                                    for w in itertools.product(at[u], at[v])]
        ways = [(round(sum(math.dist((m.x, m.y), (self.was[m.ref].x, self.was[m.ref].y)) for m in w), 6), w) for w in ways]
        found, looked, most, near = 0, 0, NUDGES[self.hot is None], math.inf
        for mm, w in sorted(ways, key=lambda t: t[0]):
            if mm > near + NUDGE[0]:
                return
            by = {m.ref: m for m in w}
            fps = [by.get(h.ref, h) for h in self.footprints]
            obst = self.obst.plus([self.was[v] for v in self.group if v not in by])
            for m in w:
                if not P._valid(replace(self.board, footprints=[h for h in fps if h.ref not in by]), m, obst, self.interior,
                                self.restr_of(m.ref, m, fps), self.was[m.ref]):
                    break
                obst = obst.plus([m])
            else:
                if self.broken(fps) > self.start or not self.gives(fps):
                    continue
                looked += 1
                # (first without looking for the vias, that take longer: they only add to it)
                if self.left_out(fps, vias=False) < out0 and self.left_out(fps) < out0:
                    self.on_raster(fps, True)
                    yield fps
                    self.on_raster(fps, False)
                    found += 1
                    if self.far and self.best:                 # F69: each takes longer: once one will do, only those as short
                        near = min(near, mm)
                if looked == most or found == SETTLED:
                    return

    def ways(self, around: bool = False, laid: bool = False, shut: bool = False, stay: bool = False,
             reads: bool = False):
        """The best ways of placing the group found, one by one, with everything placed: each part where its tightest rule
        can be met; with `stay` (F67) also up to STAY_REACH mm further, and where it is now; with `reads` (F85) around the
        pin that reads it, and where it is now."""
        stays = replace(self.board, footprints=self.rest)
        nets = stays.nets()
        restr = {v: self.restr_of(v, self.was[v], self.rest) for v in self.group}

        straight: set[str] = set()                             # F61: the parts whose track may not go round

        def sites(v, cand, extra, angles=None, reserve=False):
            return _sites(stays, nets, self.was[v], self.obst, self.raster, self.assigned, self.served,
                          restr[v] + separations(self.was[v], {"constraints": extra}, self.rest), cand, angles,
                          v in straight, reserve)

        def cheapest(v, extra) -> tuple[np.ndarray, list]:
            s, fan = sites(v, grid[v], extra)
            s = s[:SITES]
            if stay or reads:                                  # F67
                x, y, a = now[v]
                s = np.concatenate([s, sites(v, np.array([[x, y]]), extra, [a], True)[0]])
            return s, fan
        now = {v: (self.was[v].x, self.was[v].y, self.was[v].angle) for v in self.group}

        coarse, fans, named, grid = {}, {}, {}, {}
        for v in self.group:
            h = self.was[v]
            fixed = [r for r in restr[v] if r[0] == "near" and P._other_geom(stays, r[2]) is not None]
            if fixed:                                          # where its tightest rule can be met, and a little more
                r = min(fixed, key=lambda r: r[3])
                c = P._other_geom(stays, r[2]).centroid
                named[v] = (c.x, c.y)
                half = max(math.dist((p.x, p.y), (h.x, h.y)) for p in h.pads)
                more = STAY_REACH if stay else 4 * COARSE
                grid[v] = P._fine_grid(P._other_geom(stays, r[2]).bounds, r[3] + half + more, COARSE)
            elif reads:
                q = _reader(h, nets)[1]
                named[v] = (q.x, q.y)
                reach = max(READ_REACH[0], min(READ_REACH[1], math.dist((q.x, q.y), (h.x, h.y)) + 1.0))
                grid[v] = P._fine_grid((q.x, q.y, q.x, q.y), reach, READ_STEP)
            else:
                grid[v] = P._fine_grid((h.x, h.y, h.x, h.y), LOOSE_REACH, COARSE)
            coarse[v], fans[v] = cheapest(v, [])
        if missing := {v for v in self.group if not len(coarse[v])}:
            self.nowhere = missing if stay else set()          # (nor where it is: something that found no room is on it)
            return
        order = sorted(self.group, key=lambda v: (int((coarse[v][:, 3] <= coarse[v][0, 3] + 5.0).sum()), v))
        # and in the order of the pins they go to: with the outer ones of a row first, as close to their pins as they
        # fit, the beam filled with ways that left no room for those between them
        at = {v: named.get(v, (self.was[v].x, self.was[v].y)) for v in self.group}
        wide = max((0, 1), key=lambda k: max(p[k] for p in at.values()) - min(p[k] for p in at.values()))
        row = sorted(self.group, key=lambda v: (round(at[v][wide], 6), round(at[v][1 - wide], 6), v))

        def out(at, pick) -> int:                              # F62
            return self.left_out(self.rest + [self.was[v].move_to(*(float(q) for q in at[v][k, :3]))
                                              for v, k in pick.items()], ROUGH, shut)

        def search(at, beam, keep, extra, step_by_step=False):
            rules = {**self.rules, "constraints": self.rules.get("constraints", []) + extra}
            pairs = {(u, v): _pair_costs(self.board, self.was[u], self.was[v], at[u], at[v], fans[u], fans[v], rules,
                                         self.exempt, nets) for i, u in enumerate(order) for v in order[i + 1:]}
            pairs |= {(v, u): w.T for (u, v), w in pairs.items()}
            found = [f for o in (order, row) for f in
                     _search(at, pairs, o, beam, keep, (lambda pick: out(at, pick)) if step_by_step else None)]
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
        # way found has one, the search is made again with that pass wide enough, and all are compared. F61: nor how much
        # a part saves its neighbours by going where its own track has to go round. The same, without those sites
        ranked, extra, k = {}, [], WIDER if len(self.group) > GROUP_MAX else 1
        for _ in range(1 if laid else PASS_ROUNDS):
            found = search(coarse, LAID_BEAM, LAID_BEAM, extra, True) if laid else search(coarse, k * BEAM, k * POOL, extra)
            for pick in _varied(coarse, found, len(found) if self.hot else k * FINALISTS):
                if self.hot and len(ranked) >= FINALISTS:
                    break
                key = tuple(sorted(places(coarse, pick).items()))
                if key in ranked or (fps := put(dict(key))) is None or not self.gives(fps, COARSE):
                    continue
                self.on_raster(fps, True)
                cost, _, stuck, tight, blocked, *_ = self.total(fps, self.group)
                ranked[key] = (stuck, round(cost, 6), len(ranked)), dict(key), extra, tight, blocked
                self.fits = True
                self.on_raster(fps, False)
            if not ranked:
                break
            _, _, _, tight, blocked = min(ranked.values(), key=lambda f: f[0])
            more = [r for r in self.wider(tight) if r not in extra]
            new = blocked - straight if around else set()
            if not more and not new:
                break
            extra = extra + more
            straight |= new
            for v in new | {r[k][0].split(":")[0] for r in more for k in "ab"} & set(self.group):
                coarse[v], _ = cheapest(v, extra)
                if not len(coarse[v]) and v in new:            # there is no other place for it
                    straight.discard(v)
                    coarse[v], _ = cheapest(v, extra)
        half = round((READ_STEP / 2 if reads else COARSE) / FINE)
        steps = np.arange(-half, half + 1) * FINE
        gx, gy = (g.ravel() for g in np.meshgrid(steps, steps))
        fine = []
        straight.clear()                                       # (round each way found, whatever it is)
        for (_, _, i), pick, extra, *_ in sorted(ranked.values(), key=lambda f: f[0])[:REFINED // 2 if laid else REFINED]:
            at = {v: sites(v, np.stack([gx + x, gy + y], axis=1), extra, [a], stay and (x, y, a) == now[v])[0]
                  for v, (x, y, a) in pick.items()}
            found = search(at, 40, LAID_FINE if laid else 3, extra)
            if laid:
                found = sorted(((c + LEFT_OUT * out(at, p), p) for c, p in found), key=lambda f: round(f[0], 6))
            fps = next((f for _, p in found if (f := put(places(at, p))) is not None and self.gives(f)), None)
            if fps is None:
                continue
            self.on_raster(fps, True)
            cost, _, stuck, *_ = self.total(fps, self.group)
            fine.append(((stuck, self.broken(fps)[0], round(cost, 6), i), fps, extra))
            self.on_raster(fps, False)
        for _, fps, extra in sorted(fine, key=lambda f: f[0])[:SETTLED]:
            self.on_raster(fps, True)
            if not laid:                                       # (it does not see the tracks together)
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
            now = self.score(fps, ref)[0]
            self.raster.lift(h)
            r = self.one(others, h, extra)
            if r is not None and r[4] < now - P.MIN_GAIN:
                h = r[0]
                fps = fps[:i] + [h] + fps[i + 1:]
            self.raster.put(h)
        return fps
