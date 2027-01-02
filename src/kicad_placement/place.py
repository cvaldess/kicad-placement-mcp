"""Placer: places the 2-pad passives around the fixed anchors (ICs, connectors… already placed).

Order: decoupling first (each capacitor to a power pin that does not have its own yet, from lowest to highest value),
then the rest, always the one with the most connections to what is already placed.
For each part:
  1) quick filter in numpy: grid of positions × 4 rotations (those of the part it serves: `orient.rotations`); out goes
     what overlaps (courtyard box ∪ pads; with the shapes, in convex pieces, where a box is not the shape: a part turned
     off the 90° steps, a round test point, a stepped SOT-23, the pins of a header on the other side), what does not fit
     inside the edge or breaks a rule, a barrier or a keepout area (for a part turned off the 90° steps, with its own
     shape too: `_filter`) and what steps on the exit of a pin of another net ("pin access"); cost = weighted distances;
  2) the best candidates are measured with local routing (the same "eyes" as the orientation) and the lowest cost wins;
  3) exact overlap check with polygons before taking it as placed.
The rules rule: "zone" and "outside" (rectangles or courtyards), "near" and "separate" (they penalise) and "barrier" (isolated domains: see
barriers.py; its pads cannot fall in the forbidden area). The vias and tracks already there are obstacles for the pads
(copper.py). A THT part on the other side only gets in the way with its pads (`Footprint.occupancy`, like KiCad's DRC).
At the end, an orientation pass over what was placed.

`conservative`: start from the current placement. Each part that already complies where it is (fits, inside the edge
and its zone, not on vias, foreign tracks or barriers, with its "near" constraints and without a blocked decoupling
route) stays; the others are placed; and in the improvement phase a part only moves if it gains more than `threshold`
mm of cost and, if it complied, without moving away from its FB pin (F8). One that stays may still move a little aside
if a pad next to it has no way out (F69). For use on hand placements.
"""
from __future__ import annotations

import fnmatch
import heapq
import itertools
import math
import re
from collections import defaultdict
from dataclasses import dataclass, replace
from typing import Iterator, NamedTuple

import numpy as np
import shapely
from shapely.geometry import LineString
from shapely.strtree import STRtree

from .barriers import Barrier, barriers_of, free_centers, intrusion
from .model import AREA_MIN_MM2, Footprint, Pad, Board, assumed_courtyard, frame, is_ground
from .copper import AREA_MIN, BoardCopper, mark_own_routing
from .orient import WEIGHT, _evaluate, _targets, _tip, _window, orient, rotations
from .local_routing import Raster, Tiles
from .pairs import (beside as beside_each_other, find as find_pairs, flipped, join, joined, joined_rules, like,
                    separated, sites as pair_sites, split, tied_by_rules, unjoined)
from .verify import (EDGE_MM, PASSIVE_PREFIXES, DECOUPLING_RADIUS, _sides, _counts, _is_power_net, overlap_area,
                     tie_shapes, decoupling, schematic_owner, overlap_exempt, farads, is_bulk, decoupling_pads,
                     fb_pin, gate_pin, pins_without_decoupling, decoupling_net, converter_output, outside_zone,
                     applicable, mark_not_decoupling, assign_decoupling, rf_choke, rf_feeds, _is_capacitor, tee_line,
                     tee_margin, rf_chains, is_fanned, fan_pins, fan_tracks, fan_through, wrap, out_of_order, segments_cross,
                     Track, FAN_RADIUS, FAN_BEHIND, FAN_NEIGHBOURS, crossing, switch_pin, mark_switch, mark_homes,
                     home_pin, decoupling_rules, loop_return, filter_feed, is_bridge, own_nets, separations,
                     separation, part_geom, _constraint, _mst, by_ref)

PREFIXES = PASSIVE_PREFIXES
STEP = 0.25                # mm of the candidate grid
FINE_STEP = 0.1            # mm of the grid next to what a "near" demands
RADII = (4.0, 8.0, 16.0)   # widened if there is no room
TOP_K = 10                 # candidates that go on to local routing
EXIT_MM = 1.0              # stretch in front of the tip of each pin that must not be stepped on
EXIT_PENALTY = 3.0         # cost per foreign pin exit stepped on
CONSTRAINT_PENALTY = 100.0  # cost per mm a "near" is exceeded: the design rules rule over lengths
FEW_PIECES = 8             # `_real_hits`: an obstacle in up to this many pieces has them all tried at once
TOUCH_MM = 1e-4            # quick filter: overlapping by less than this is touching (boxes and separating axes)
CROSS_PENALTY = 3.0        # cost per pair of tracks that cross leaving one side of an IC (F44): a detour or two vias
HOT_GAIN = 1.0             # mm of cost: what a converter's input capacitor must gain to take its inductor's site (F49)


@dataclass
class Placed:
    ref: str
    x: float
    y: float
    angle: float
    reason: str
    detail: str
    cost: dict | None = None          # {"before", "after"}: see `_costs`


def _costs(board: Board, refs, assigned: dict, rules: dict, exempt: set) -> dict[str, float]:
    """Cost of each part where it is, with the same function and the same assigned pin the placer decides with
    (`_score`: local routing + foreign pin exits it steps on + "near"). F14: with another calculation, "gains 6.8 mm"
    lived alongside a cost that went up."""
    raster, nets, hs = Raster(board), board.nets(), board.by_ref()
    ob = _Obstacles(board.footprints, exempt)
    out = {}
    for ref in refs:
        h = hs[ref]
        pin = tuple(assigned[ref].split(":", 1)) if ref in assigned else None
        raster.lift(h)
        restr = _constraints_of(ref, rules) + separations(h, rules, board.footprints)
        out[ref] = round(_score(board, nets, h, ob, pin, restr, raster, assigned), 2)
        raster.put(h)
    return out


def is_movable(h: Footprint, rules: dict) -> bool:
    pre = re.match(r"[A-Za-z]+", h.ref)
    return (len(h.pads) == 2 and pre is not None and pre.group(0) in PREFIXES and not h.locked
            and h.ref not in set(rules.get("anchors", [])) and h.pads[0].net != h.pads[1].net)


MIN_GAIN = 0.3             # mm of cost: a re-placement in the improvement phase has to gain at least this
CONSERVATIVE_THRESHOLD = 3.0   # same with `conservative` (BY1515: with 1, 17 parts change; with 3 only 9, just as good)
MOVE_PENALTY = 0.5         # `conservative`: what already complied must also gain this per mm it moves away from its site
CONSERVATIVE_RADIUS = 5.0  # `conservative`: what complied or fails for a local reason does not leave this surrounding
                           # (private boards: D1 went 59 mm away "because it gains"; C14, ambiguous decoupling, 49 mm to another
                           # IC). Far away, only if a rule demands it (near, zone, outside, barrier: R88 and R92 of a private board
                           # go 27 mm to their chip) (without it, on that board: R61, "next to the RMII track", went 55.8 mm away
                           # for 10 mm of cost)
FB_STRETCH = 0.05          # `conservative`: what complied does not move if it gets this much farther from its FB pin (F8:
                           # R22 of a private board went from 2.43 to 3.40 mm from U7:2 "because it gains"; the site at 2.40 was a
                           # short, F25)
NUDGE_MAX = 0.5            # `conservative` (F26): a pad on foreign copper first tries to move the minimum, up to this,
NUDGE_STEP = 0.05          # with this step and the same rotation (C34 of a private board, 0.155 from ETH_TXP: 0.05 was enough)
NO_SITE = 50.0             # cost of a part lifted for a larger one that finds no other site at once (F74)
BACK_MAX = 12              # parts taken back at once to where they were, for one without a site (F74)
LIFTS = 2                  # times a part is lifted for others at most (F74)
FAR = 10.0                 # cost worth paying for one part fewer far from its pin, among those that make room (F104)
WORSE = 3.0                # cost a part lifted for another gains, for it to make room for itself in turn (F74)
MOVES = 60                 # parts put back on their site around a converter, at most, from each start (F105)
NEAR_STEP = 0.025          # mm: F54, the grid a broken "near" is looked for again on, round the site chosen
FIRST_CHECKED = 1024       # sites checked at once, the cheapest first, until there are enough (then 4 times as many)
NEAR_REACH = 0.25          # mm: how far from it


def place(board: Board, rules: dict | None = None, movable: set[str] | None = None, improvements: int = 2,
          orient_at_end: bool = True, conservative: bool = False, threshold: float | None = None,
          assignment: dict | None = None, report: dict | None = None) -> tuple[Board, list[Placed], list[str]]:
    """`assignment`: if a dict is given, it is filled with the pin each capacitor was worked with, to measure the result
    with the same one (F16: otherwise, the measurement afterwards recomputes it and may share them out differently).
    `report`: if a dict is given, it is filled with `no_room` (ref → why) and `waiting` (F95: those that go with a part
    not placed yet, and which).

    F64: the two series parts of a differential pair (`pairs.find`) are placed as one, side by side; if one of them does
    not move, the other goes beside it. A pair that so has no room, or breaks a rule it meets one at a time, is placed
    as before."""
    mark_own_routing(board)                # with every part where its tracks end (F95 sets some aside)
    rules, _ = applicable(board, rules)    # F73 (`verify` tells which are not)
    if movable is None:                    # by default the 2-pad passives, plus those the rules ask for
        movable = {h.ref for h in board.footprints if is_movable(h, rules)} | set(rules.get("movable", []))
    movable = set(movable) - board.repeated()
    options = dict(improvements=improvements, orient_at_end=orient_at_end, conservative=conservative, threshold=threshold)
    pairs = tied_by_rules(rules, [x for x in find_pairs(board) if x.a in movable or x.b in movable])
    if conservative:                       # only those side by side, to keep them so: `measure` tells the others
        hs = board.by_ref()
        pairs = [x for x in pairs if beside_each_other(hs[x.a], hs[x.b], x)]
    if not pairs:
        result, listing, no_room = _place(board, rules, movable, assignment=assignment, report=report, **options)
        return _as_measured(result, board), listing, no_room
    best = _place_paired(board, rules, movable, pairs, options)
    if best[-1]:                           # some left without a site, or breaking a rule: those, one at a time
        less = _place_paired(board, rules, movable, [x for x in pairs if x not in best[-1]], options)
        if "no site" in best[-1].values() or _broken(less[0], rules) < _broken(best[0], rules):
            best = less
    result, listing, no_room, asg, rep, _ = best
    if assignment is not None:
        assignment.update(asg)
    if report is not None:
        report.update(rep)
    return _as_measured(result, board), listing, no_room


def _as_measured(result: Board, board: Board) -> Board:
    """F89: a part without a courtyard, placed with more room around it (`Footprint.with_room`), as `measure` sees it."""
    hs = board.by_ref()
    return replace(result, footprints=[replace(h, courtyard=assumed_courtyard(h)) if h.no_courtyard and h.pads
                                       and h is not hs.get(h.ref) else h for h in result.footprints])


def _broken(board: Board, rules: dict) -> tuple[int, float]:
    """How many constraints the board breaks, and by how much."""
    ex = [_constraint(board, r)["excess"] for r in rules.get("constraints", [])]
    return sum(x > 1e-3 for x in ex), round(sum(ex), 3)


def _place_paired(board: Board, rules: dict, movable: set[str], pairs: list, options: dict) -> tuple:
    """F64: `_place` with each of `pairs` as one part → (board, listing, no room, assignment, report, {the pairs it did
    not go well with: why})."""
    hs = board.by_ref()
    parts, beside = {}, {}
    for x in pairs:
        h, m = hs[x.a], hs[x.b]
        if x.a in movable and x.b in movable:
            parts[x.a] = join(board, h, m, x, keep=options["conservative"])
        else:
            still, moves, y = (h, m, x) if x.b in movable else (m, h, x.turned())
            beside[moves.ref] = pair_sites(board, still, moves, y)
    both = [x for x in pairs if x.a in parts]
    asg, rep = {}, {}
    result, listing, no_room = _place(joined(board, parts), joined_rules(rules, both),
                                      movable - {x.b for x in both}, assignment=asg, report=rep, beside=beside,
                                      **options)
    every = [h for c in result.footprints for h in (split(c) if c.twins else [c])]
    out = {h.ref: h for h in every}
    result = separated(result, board, [x for x in both if out[x.a] is not hs[x.a] or out[x.b] is not hs[x.b]], every)
    rows, stuck = [], {c.ref for c in listing if c.reason.startswith("stays") and "but there is no" in c.reason}
    for c in listing:
        c.reason, c.detail = unjoined(c.reason, both), unjoined(c.detail, both)
        pair = next((x for x in both if x.a == c.ref), None)
        for ref in (pair.a, pair.b) if pair else ():
            h, other = out[ref], pair.b if ref == pair.a else pair.a
            stays = h is hs[ref]
            rows.append(Placed(ref, h.x if stays else round(h.x, 3), h.y if stays else round(h.y, 3), h.angle,
                               f"side by side with {other}, on the other line of its pair: {c.reason}", c.detail))
        if pair is None:
            rows.append(c)
    exempt = set(overlap_exempt(rules)[0])
    again = [c for c in rows if c.cost is None]                       # with the two apart, each one its own
    before, after = (_costs(b, [c.ref for c in again], asg, rules, exempt) for b in (board, result))
    for c in again:
        c.cost = {"before": before[c.ref], "after": after[c.ref]}
    twin = {x.a: (x.a, x.b) for x in both}
    rep["no_room"] = {r: unjoined(rep["no_room"][a], both) for a in no_room for r in twin.get(a, (a,))}
    no_room = list(rep["no_room"])
    rep["waiting"] = {r: why for a, why in rep["waiting"].items() for r in twin.get(a, (a,))}
    ill = {}
    for x in both:
        moved = any(out[r] is not hs[r] for r in (x.a, x.b))
        if x.a in no_room or x.a in stuck:
            ill[x] = "no site"
        elif moved and any(_constraint(result, r)["excess"] > 1e-3 for r in rules.get("constraints", [])
                           if r["type"] in ("near", "separate") and _names(r, x)):
            ill[x] = "breaks a rule"
    return result, rows, no_room, asg, rep, ill


def _names(r: dict, pair) -> bool:
    """Whether a "near" or a "separate" names one of the two parts of `pair`."""
    return any(fnmatch.fnmatchcase(ref, sp.split(":")[0]) for k in "ab" for ref in (pair.a, pair.b)
               for sp in ([r[k]] if isinstance(r[k], str) else r[k]))


def _place(board: Board, rules: dict, movable: set[str], improvements: int = 2, orient_at_end: bool = True,
           conservative: bool = False, threshold: float | None = None, assignment: dict | None = None,
           report: dict | None = None, beside: dict | None = None) -> tuple[Board, list[Placed], list[str]]:
    """`place`, with the pairs already as one part. `beside` (F64): for each part whose pair does not move, the sites
    next to it."""
    beside = beside or {}
    board = mark_homes(mark_switch(mark_not_decoupling(board, rules)), rules)   # F34, F47, F75
    from .waiting import says, set_aside, waiting              # (it imports this module)
    off, later = (set(), {}) if conservative else waiting(board, movable, rules)
    absent, ties = [], decoupling_rules(board, rules)          # F48: with what the "near" rules say
    barriers = barriers_of(board, rules, reserve=True)         # new sites: no planes yet, with the reserve (F23)
    still_barriers = barriers_of(board, rules)                 # what is already there, like `measure`
    if off:                                                    # F95: what is not placed yet draws no part
        board, absent = set_aside(board, off, later)
        movable, rules = set(movable) - later.keys(), applicable(board, rules)[0]
    threshold = (CONSERVATIVE_THRESHOLD if conservative else MIN_GAIN) if threshold is None else threshold
    pend = {h.ref: h for h in board.footprints if h.ref in movable}
    placed = [h for h in board.footprints if h.ref not in movable]
    exempt = set(overlap_exempt(rules)[0])
    here = {h.ref for h in board.footprints}
    assigned = {c: pin for c, pin in ties.items() if not off or c in here and pin.partition(":")[0] in here}
    named = set(assigned)                                    # F83: the capacitors whose pin a rule says
    obst = _Obstacles(placed, exempt)
    raster = Raster(board, exclude=movable, edge=EDGE_MM)   # copper of what is already placed (+ usable area without the edge)
    interior = board.outline.buffer(-EDGE_MM) if board.outline is not None else None
    served: set[tuple[str, str]] = set()
    # F37: what does not move already decouples its pin, measured without what moves (4ch-RF-FE with only the passives
    # of channel 0 movable: C38 went to a pin of channel 2, 120 mm away, which had its own capacitor 2.4 mm away)
    for ref, pin in assign_decoupling(replace(board, footprints=[h for h in placed if h.ref not in later]),
                                      {r: v for r, v in assigned.items() if r not in pend}).items():
        if ref not in pend:
            served.add(tuple(pin.split(":", 1)))
            assigned.setdefault(ref, pin)
    done: dict[str, Placed] = {}
    vias = BoardCopper(board)                               # vias and tracks already there (F25)

    def look_again() -> None:
        """F104: from scratch, the vias and tracks that join what is in its place now."""
        if vias and not conservative:
            vias.look_at(replace(board, footprints=placed + absent))

    look_again()
    with_vias = [("via", vias)] if vias else []
    with_keepouts = [("keepout", a) for a in board.keepouts if a.forbids & {"footprints", "pads"}]   # F18: KiCad's
    nets0 = board.nets()
    # M7: an RF choke leaves its line as a T; the line from the whole board (its DC block may not be placed yet), if
    #     both ends stay where they are
    tees = {ref: [("tee", t[0], t[1])] for ref, h in pend.items()
            if (t := tee_line(h, nets0)) is not None and not set(t[2]) & set(pend)}

    def constraints(ref: str, h: Footprint, others: list[Footprint], still: bool = False) -> list[tuple]:
        bs = still_barriers if still else barriers
        return (_constraints_of(ref, rules) + separations(h, rules, others) + _forbidden(bs, h, others) + with_vias
                + with_keepouts + tees.get(ref, []))

    hot = _hot_loops(board, pend, assigned, rules)          # F47, F49
    # F52: an inductor between two switch pins goes outside its converter's capacitors: its input one does not leave it
    #      the front of its pins (on a private board, the loop LXA → GND_DCC → VBAT went from 0.5 to 1.7 mm so).
    # F55: one that goes back to an output pin of its IC (`_inside_ic`) keeps that reservation, but the input
    #      capacitor is not bound to the converter's ground pad: that pin (VSS of a radio SoC, next to DECD) is the
    #      output one's, beyond the switch pin, and with it the input capacitor lay across the switch pin's front and
    #      its inductor went 1.75 mm from it (Nordic's reference: 1.29, the input capacitor against VDD)
    hs0 = board.by_ref()
    kind = {c: _inside_ic(pend[ind], hs0) if ind in pend else None for c, (_, ind, _) in hot.items()}
    hot = {c: (k, None if kind[c] == "two" else ind, None if kind[c] == "own" else loop)
           for c, (k, ind, loop) in hot.items()}
    hot.update(_switched_outputs(board, pend, assigned, hot))   # F52, F55
    for c, (k, _, loop) in hot.items():
        assigned[c] = k
        if loop is not None:                                # F49: its ground pad, to its converter's
            pend[c] = replace(pend[c], loop=loop)
    outs = _output_loops(board, pend, assigned, hot)        # F49, F55
    assigned.update({c: k for c, (k, _) in outs.items()})
    for c, (_, ind) in outs.items():                        # bound to its converter too (`_steps_on_exits`)
        pend[c] = replace(pend[c], loop=pend[ind].loop)
    pending = _order(board, pend, placed, assigned, rules, first=list(hot), then=list(outs))
    in_turn = {ref: k for k, ref in enumerate(pending)}
    tied = set(assigned)                       # by the rules
    waits = _waits(pend, assigned)             # F35: their "decoupling" pin is on a part placed in this run

    # 0) conservative: what already complies where it is stays (with its decoupling assignment). What only breaks a
    #    "near" also stays, for now: it is reviewed afterwards, one at a time (F4).
    staying: set[str] = set()
    why: dict[str, str] = {}                   # why it does not stay where it was (for the report)
    soft: list[str] = []                       # left in place, but they break a "near"
    own: dict[str, str] = {}                   # decoupling caps taken to a pin with none: their own, in case they do not fit
    far: set[str] = set()                      # they break a rule that says where to be: they may go far
    nudged: dict[str, str] = {}                # F26: moved the minimum to get off foreign copper (→ why)
    shorted: set[str] = set()                  # F26: on foreign copper and no nudge: they never "stay"

    def surroundings(ref: str) -> list[tuple]:
        if not conservative or ref in far:
            return []
        h0 = pend[ref]
        return [("zone", (h0.x - CONSERVATIVE_RADIUS, h0.y - CONSERVATIVE_RADIUS, h0.x + CONSERVATIVE_RADIUS,
                          h0.y + CONSERVATIVE_RADIUS))]

    if conservative:
        dec = {d["ref"]: d for d in decoupling(board, decoupling_rules(board, rules))}
        per_pin: dict[str, int] = {}
        for d in dec.values():
            per_pin[f"{d['ic']}:{d['pin']}"] = per_pin.get(f"{d['ic']}:{d['pin']}", 0) + 1
        orphans = pins_without_decoupling(board, rules.get("decoupling_exempt", ()))
        hs0 = board.by_ref()
        for ref in pending:
            h, d = pend[ref], dec.get(ref)
            restr = constraints(ref, h, placed, still=True)
            # a decoupling capacitor the rules tie to a distant pin does not comply (C13 of U11:1 on a private backplane, 33 mm
            # away next to the connector): the automatic assignment is already limited to DECOUPLING_RADIUS, so this
            # only happens through the rules
            dpin = None
            if d and ref in rules.get("decoupling", {}):
                q = next((q for q in hs0[d["ic"]].pads if q.number == d["pin"]), None)
                dpin = math.dist((q.x, q.y), (h.x, h.y)) if q else None
            distant = dpin is not None and dpin > DECOUPLING_RADIUS
            hard = (f"decoupling of {d['ic']}:{d['pin']} blocked" if d and d["blocked"] else None) \
                or (f"decoupling of {d['ic']}:{d['pin']} at {dpin:.1f} mm (max {DECOUPLING_RADIUS:g})" if distant else None) \
                or _failure(board, h, obst, interior, restr, h)
            short = bool(hard) and _on_copper(h, restr)
            if short and not distant and not (d and d["blocked"]) and _rules_failure(board, h, restr) is None:
                # F26: rather than re-placing it (and another one taking its gap), the minimum that gets it off foreign copper
                already = {x.ref for x in placed}
                aj = _minimal_nudge(board, h, obst.plus([pend[x] for x in pend if x != ref and x not in already]),
                                    interior, restr, vias)
                if aj is not None:
                    if d:
                        served.add((d["ic"], d["pin"]))
                        assigned.setdefault(ref, f"{d['ic']}:{d['pin']}")
                    placed.append(aj)
                    obst.include(aj)
                    raster.put(aj)
                    nudged[ref] = hard
                    done[ref] = Placed(ref, round(aj.x, 3), round(aj.y, 3), aj.angle,
                                       f"moves {math.dist((aj.x, aj.y), (h.x, h.y)):.2f} mm: where it was, {hard}",
                                       "")
                    if _near_failure(board, aj, restr):
                        soft.append(ref)
                        far.add(ref)
                    continue
            if hard:
                why[ref] = hard
                if short:
                    shorted.add(ref)
                if distant or _rules_failure(board, h, restr) or short:
                    far.add(ref)            # F25: a short does not stay even if there is no room nearby
                if d and d["blocked"]:     # F10: re-placed next to its same pin, not another one
                    mine = f"{d['ic']}:{d['pin']}"
                    # F13: to another IC only if its own keeps another one and the destination pin had none
                    net = next(p.net for p in h.pads if not is_ground(p.net))
                    near = sorted((math.dist((q.x, q.y), (h.x, h.y)), f"{o['ic']}:{o['pin']}") for o in orphans
                                  if o["net"] == net for q in hs0[o["ic"]].pads if q.number == o["pin"])
                    near = [k for dd, k in near if dd <= DECOUPLING_RADIUS + CONSERVATIVE_RADIUS]
                    if per_pin.get(mine, 0) >= 2 and near and ref not in assigned:
                        assigned[ref] = near[0]
                        own[ref] = mine
                        why[ref] += f"; {mine} has another one and {near[0]} none: taken to {near[0]}"
                    assigned.setdefault(ref, mine)
                continue
            if d:
                served.add((d["ic"], d["pin"]))
                assigned.setdefault(ref, f"{d['ic']}:{d['pin']}")
            placed.append(h)
            obst.include(h)
            raster.put(h)
            staying.add(ref)
            done[ref] = Placed(ref, h.x, h.y, h.angle, "stays: already complies where it is", "")   # exact
            if _near_failure(board, h, restr):
                soft.append(ref)
                far.add(ref)
        order0 = {r: k for k, r in enumerate(pending)}
        pending = [r for r in pending if r not in staying and r not in nudged]

        # 0b) those that break a "near", one at a time and measuring again: first the least tied one (the one in the
        #     fewest constraints), and the other of the pair only if moving one is not enough (C19–D3 of BY1515); on a
        #     tie, in the order of `_order`, the one with the strictest "near" (F26: C34, max 1 from U2:31, before C35,
        #     max 2)
        soft.sort(key=lambda r: (len(_constraints_of(r, rules)), order0[r]))
        for ref in soft:
            i = next(k for k, h in enumerate(placed) if h.ref == ref)
            h = placed[i]
            others = placed[:i] + placed[i + 1:]
            current = replace(board, footprints=others)
            restr = constraints(ref, h, others)
            fails = _near_failure(current, h, restr)
            prev = done[ref].reason if ref in nudged else None
            if not fails:
                done[ref].reason = prev or "stays: already complies where it is, after moving its partner"
                continue
            nets = current.nets()
            ob = _Obstacles(others, exempt)
            pin = tuple(assigned[ref].split(":", 1)) if ref in assigned else None
            raster.lift(h)
            now = _score(current, nets, h, ob, pin, restr, raster, assigned)
            r = _place_one(current, nets, h, ob, interior, assigned, served, restr, raster)
            if r is None or r[4] >= now or _breaks_more(current, h, r[0], restr):
                raster.put(h)
                done[ref].reason = (f"{prev}; {fails}, but there is no better site" if prev
                                    else f"stays: {fails}, but there is no better site")
                continue
            cand, reason, detail, _, _ = r
            raster.put(cand)
            placed[i] = cand
            staying.discard(ref)
            why[ref] = f"where it was: {nudged.pop(ref)}; {fails}" if ref in nudged else f"where it was: {fails}"
            done[ref] = Placed(ref, round(cand.x, 3), round(cand.y, 3), cand.angle, f"{why[ref]} → {reason}",
                               detail)
        obst = _Obstacles(placed, exempt)
    complied = {r for r in staying if done[r].reason.startswith("stays: already complies")}   # they pay MOVE_PENALTY
    complied |= set(nudged)                    # F26: the same, from where they were

    # F33: the pins a pending capacitor is bound to, by a rule or by its owner in the schematic. A bulk capacitor with a
    #      doubtful owner does not take them while it has others: on a private board, C22 (U7 or U8) took U8:8, then
    #      C30 (owner U8) went there too and U7:8 got none
    claimed: dict[tuple[str, str], set[str]] = {}
    for ref, h in pend.items():
        net = _decoupling_of(h, nets0, assigned)
        if not net or ref in staying:
            continue
        if ref in assigned:
            keys = [tuple(assigned[ref].split(":", 1))]
        elif is_bulk(h) and schematic_owner(board, h, net, nets0)[0]:
            keys = [(x.ref, q.number) for x, q in decoupling_pads(board, h, net, nets0)[0]]
        else:
            continue
        for k in keys:
            claimed.setdefault(k, set()).add(ref)
    # M5: the smallest bulk capacitors of a rail with RF chokes, one per choke, claim the chokes if the rail has one for
    #     each choke and each source (4ch-RF-FE: the 1 µF at L3 and L4, the three 10 µF at the regulator)
    for net in {_decoupling_of(h, nets0, assigned) for h in pend.values()} - {None}:
        if not (feeds := rf_feeds(net, nets0)):
            continue
        bulk = sorted({c.ref: c for c, _ in nets0[net] if _is_capacitor(c) and is_bulk(c)}.values(),
                      key=lambda c: (_farads(c.value), c.ref))
        sources = [x for x in decoupling_pads(board, bulk[0], net, nets0)[0] if x not in feeds] if bulk else []
        if len(bulk) >= len(sources) + len(feeds):
            for c in bulk[:len(feeds)]:
                if c.ref in pend and c.ref not in assigned and c.ref not in staying:
                    for hh, q in feeds:
                        claimed.setdefault((hh.ref, q.number), set()).add(c.ref)

    # F53: the pin each pending decoupling capacitor goes to, if only one (by a rule, or the only one it would serve)
    wanted: dict[tuple[str, str], list[str]] = {}
    for ref, h in pend.items():
        net = _decoupling_of(h, nets0, assigned)
        if not net or ref in staying:
            continue
        keys = [tuple(assigned[ref].split(":", 1))] if ref in assigned else \
            [(x.ref, q.number) for x, q in decoupling_pads(board, h, net, nets0)[0]]
        if len(keys) == 1:
            wanted.setdefault(keys[0], []).append(ref)
    leaves = {ref for ref, h in pend.items() if not _decoupling_of(h, nets0, assigned)
              and any(x[0] == "near" for x in _constraints_of(ref, rules))}

    # M9: the matching networks, laid as their lines before anything else takes the room around the RF pins
    laid: set[str] = set()
    if not conservative:
        for ref, (c, reason) in _lay_chains(board, rf_chains(board, nets0), pend, pending, placed, obst, raster,
                                            interior, rules, constraints).items():
            done[ref] = Placed(ref, round(c.x, 3), round(c.y, 3), c.angle, reason, "")
            laid.add(ref)
        pending = [r for r in pending if r not in laid]

    # F64: a part whose pair does not move goes beside it before anything else takes the site, and stays there
    laid |= staying & set(beside)
    for ref in [r for r in pending if r in beside]:
        current = replace(board, footprints=placed)
        nets, restr = current.nets(), constraints(ref, pend[ref], placed) + surroundings(ref)
        fits = [(round(_score(current, nets, c, obst, None, restr, raster, assigned) + more, 6), i, c)
                for i, (more, c) in enumerate(beside[ref])
                if _valid(current, c, obst, interior, restr) and _near_failure(current, c, restr) is None]
        if not fits:
            continue
        c = min(fits, key=lambda t: t[:2])[2]
        placed.append(c)
        obst.include(c)
        raster.put(c)
        laid.add(ref)
        pending.remove(ref)
        reason = "beside the part on the other line of its pair, that does not move"
        done[ref] = Placed(ref, round(c.x, 3), round(c.y, 3), c.angle,
                           f"where it was: {why[ref]} → {reason}" if ref in why else reason, "")

    # 1) greedy; what finds no room is retried at the end, with everything else already placed
    for _ in range(2):
        rest = []
        for ref in pending:
            if ref in waits and waits[ref] not in {h.ref for h in placed}:     # F35: its pin has no site yet
                rest.append(ref)
                continue
            current = replace(board, footprints=placed)
            restr = constraints(ref, pend[ref], placed) + surroundings(ref)
            ob = obst
            if conservative:                   # F15: the site of those not placed yet stays reserved
                already = {h.ref for h in placed}
                ob = obst.plus([pend[x] for x in pend if x != ref and x not in already])
            r = None
            ind = hot[ref][1] if ref in hot else None
            if ind in pend and ind not in {h.ref for h in placed}:
                # F47: the input capacitor leaves the inductor's best site at its switch pin free, if it fits so (a
                # private board: by a fraction of a mm, it sent the switch pad 7 mm from its pin, 4.5 before)
                site = _place_one(current, current.nets(), pend[ind], ob, interior, assigned, served,
                                  constraints(ind, pend[ind], placed) + surroundings(ind), raster, claimed=claimed)
                if site is not None:
                    r = _place_one(current, current.nets(), pend[ref], ob.plus([site[0]]), interior, assigned, served,
                                   restr, raster, claimed=claimed)
                    # F49: unless that costs its own loop more than HOT_GAIN: the input capacitors go against the
                    # pins and the inductors outside (nPM1300 reference: SW tracks of ~2.5-3 mm)
                    free = _place_one(current, current.nets(), pend[ref], ob, interior, assigned, served, restr,
                                      raster, claimed=claimed) if r is not None else None
                    if free is not None and free[4] < r[4] - HOT_GAIN:
                        r = free
            if r is None and ref in leaves:
                r = _leave_room(current, ref, pend, wanted, placed, ob, interior, assigned, served, restr, raster,
                                claimed, constraints)
            if r is None:
                nets = current.nets()
                seen = _through(pend[ref], set(pend) - {x.ref for x in placed}, nets0, nets)
                r = _place_one(current, seen, pend[ref], ob, interior, assigned, served, restr, raster,
                               claimed=claimed)
                if r is not None and seen is not nets:               # F103: told without the net behind
                    objs, reason = _targets(current, r[0], nets, None)
                    r = (r[0], reason, _evaluate(_window(current, r[0], objs, raster), r[0], objs)[1], *r[3:])
            if r is None and ref in own:       # does not fit next to the pin without decoupling: next to its own
                assigned[ref] = own.pop(ref)
                why[ref] = why[ref].split(";")[0] + f"; does not fit next to the other pin: stays with {assigned[ref]}"
                r = _place_one(current, current.nets(), pend[ref], ob, interior, assigned, served, restr, raster,
                               claimed=claimed)
            if r is None and ref in named and not conservative and tuple(assigned[ref].split(":", 1)) not in served:
                # F83: the first capacitor of the pin a rule names for it, without a site within DECOUPLING_RADIUS - 1,
                # takes one now where it still decouples it, not after every resistor (a private board: a resistor that
                # went to its own pin sent it from 5.6 to 6.9 mm). Without a rule, another pin may suit it better
                nets, h = current.nets(), pend[ref]
                pins = _target_pins(current, nets, h, _decoupling_of(h, nets, assigned), assigned, served)
                r = _place_one(current, nets, h, ob, interior, assigned, served, restr, raster, reserve=True)
                if r is not None:
                    r = (r[0], _as_reserve(pins, r[0], r[3]), *r[2:]) \
                        if _pin_distance(current, [k for k, _ in pins], r[0]) <= DECOUPLING_RADIUS else None
            if r is None:
                rest.append(ref)
                continue
            cand, reason, detail, pin, _ = r
            if pin:
                served.add(pin)
                assigned.setdefault(ref, f"{pin[0]}:{pin[1]}")
            placed.append(cand)
            obst.include(cand)
            raster.put(cand)
            if ref in why:
                why[ref] = f"where it was: {why[ref]}"
                reason = f"{why[ref]} → {reason}"
            done[ref] = Placed(ref, round(cand.x, 3), round(cand.y, 3), cand.angle, reason, detail)
        if not rest or len(rest) == len(pending):
            pending = rest
            break
        pending = rest
    # F20: a decoupling capacitor that does not fit within DECOUPLING_RADIUS - 1 of its pin (because it already has its
    #      own and everything is taken): as close as possible, as a reserve, instead of staying off the board (a private board: C27,
    #      C44 and C60 next to U10:2)
    reasons: dict[str, str] = {}
    reserve_of: dict[str, tuple[str, str]] = {}              # the pin each of them is a reserve of, to know what it costs
    # F49: a converter's output capacitor that did not fit at its inductor goes after the rest, as it would without its
    #      place in the order (`_order(then=)`): first, 9 mm from its inductor, it took the reserve site of an input
    #      capacitor, which was left with no room (a private board)
    for ref in sorted(pending, key=lambda r: r in outs):
        current = replace(board, footprints=placed)
        nets = current.nets()
        h = pend[ref]
        net = _decoupling_of(h, nets, assigned)
        pins = _target_pins(current, nets, h, net, assigned, served) if net else []
        restr = constraints(ref, h, placed) + surroundings(ref)
        if not pins:
            reasons[ref] = (f"its \"decoupling\" pin {assigned[ref]} has no site: {waits[ref]} is not placed"
                            if ref in waits else _why(current, nets, h, restr))
            continue
        where = ", ".join(f"{k[0]}:{k[1]}" for k, _ in pins)
        if conservative and any(k not in served for k, _ in pins) and ref not in shorted:
            continue        # the only one of its pin: better blocked but close than far (a private board: C55 went 5.8 mm from U8:47);
                            # a short, no (F26): as a reserve, or no room
        r = _place_one(current, nets, h, obst, interior, assigned, served, restr, raster, reserve=True)
        # F33: a reserve that no longer decouples its pin (> DECOUPLING_RADIUS, as `measure` counts it) is worse than
        #      sharing a pin of its kind that already has one, at a site where it is not blocked (BY1515: C4 went 18 mm
        #      from U1:4 and U2:8 had room; a reserve 5.5 mm from its pin still decouples it, so it stays)
        if ref not in assigned and (r is None or _pin_distance(current, [k for k, _ in pins], r[0]) > DECOUPLING_RADIUS):
            shared = _place_one(current, nets, h, obst, interior, assigned, set(), restr, raster, unblocked=True)
            if shared is not None:
                cand, reason, detail, pin, _ = shared
                assigned[ref] = f"{pin[0]}:{pin[1]}"
                placed.append(cand)
                obst.include(cand)
                raster.put(cand)
                reason = f"{reason}: no room next to {where}, so it shares the pin"
                if ref in why:
                    reason = f"where it was: {why[ref]} → {reason}"
                done[ref] = Placed(ref, round(cand.x, 3), round(cand.y, 3), cand.angle, reason, detail)
                pending.remove(ref)
                continue
        if r is None:
            reasons[ref] = _no_site(pins)
            continue
        cand, _, detail, pin, _ = r
        reserve_of[ref] = pin
        reason = _as_reserve(pins, cand, pin)
        if ref in why:
            reason = f"where it was: {why[ref]} → {reason}"
        placed.append(cand)
        obst.include(cand)
        raster.put(cand)
        done[ref] = Placed(ref, round(cand.x, 3), round(cand.y, 3), cand.angle, reason, detail)
        pending.remove(ref)
    no_room = pending
    # F74: a part without a site was left where it was, and no one counted on it: the others went on top (a private board,
    #      from scratch: 14 overlaps on an inductor, two diodes and four large capacitors). The small ones, placed before,
    #      had taken the room: they make way for it. What still has no site stays where it was, and the rest go round it
    home: set[str] = set()
    rank = {ref: k for k, ref in enumerate(pend)}

    def area(h: Footprint) -> float:
        return round(h.body(0).area, 6)

    def lift(c: Footprint) -> None:
        placed[:] = [x for x in placed if x is not c]
        raster.lift(c)
        done.pop(c.ref)
        if c.ref not in tied and c.ref in assigned:              # it may go to another pin: the one it had is free
            pin = assigned.pop(c.ref)
            if pin not in assigned.values():
                served.discard(tuple(pin.split(":", 1)))

    def put(ref: str, r: tuple, note: str = "") -> None:
        cand, reason, detail, pin, _ = r
        if pin:
            served.add(pin)
            assigned.setdefault(ref, f"{pin[0]}:{pin[1]}")
        placed.append(cand)
        raster.put(cand)
        done[ref] = Placed(ref, round(cand.x, 3), round(cand.y, 3), cand.angle, reason + note, detail)

    def site(ref: str, among: list[Footprint]) -> tuple | None:
        """The best site for `ref` among those placed: as always and, for a decoupling capacitor, as a reserve."""
        if ref in waits and waits[ref] not in {h.ref for h in among}:
            return None
        current, h = replace(board, footprints=among), pend[ref]
        args = (current, current.nets(), h, _Obstacles(among, exempt), interior, assigned, served, constraints(ref, h, among),
                raster)
        r = _place_one(*args, claimed=claimed)
        if r is None and _decoupling_of(h, nets0, assigned):
            r = _place_one(*args, reserve=True)
        return r

    def over(c: Footprint, some: list[Footprint]) -> list[Footprint]:
        was = c if c is pend.get(c.ref) else None
        return [x for x in some if not _fits_exactly(c, _Obstacles([x], exempt), was)]

    def state() -> tuple:
        return list(placed), dict(done), dict(assigned), set(served)

    def back_to(was: tuple) -> None:
        there, now = {id(c) for c in was[0]}, {id(c) for c in placed}
        for c in placed:
            if id(c) not in there:
                raster.lift(c)
        for c in was[0]:
            if id(c) not in now:
                raster.put(c)
        placed[:] = was[0]
        for mine, its in zip((done, assigned, served), was[1:]):
            mine.clear()
            mine.update(its)

    def cost_of(c: Footprint) -> float:
        others = [x for x in placed if x is not c]
        current = replace(board, footprints=others)
        raster.lift(c)
        v = _score(current, current.nets(), c, _Obstacles(others, exempt),
                   tuple(assigned[c.ref].split(":", 1)) if c.ref in assigned else reserve_of.get(c.ref),
                   constraints(c.ref, c, others), raster, assigned)
        raster.put(c)
        return v

    def as_it_was(ref: str, among: list[Footprint]) -> tuple | None:
        """Where `ref` was, if it complies there, as one more site."""
        h, current = pend[ref], replace(board, footprints=among)
        ob, restr = _Obstacles(among, exempt), constraints(ref, h, among)
        if ref in waits and waits[ref] not in {x.ref for x in among} or \
                _failure(current, h, ob, interior, restr, h) is not None:
            return None
        nets = current.nets()
        net = _decoupling_of(h, nets0, assigned)
        pins = [k for k, _ in _target_pins(current, nets, h, net, assigned, served)] if net else []
        pin = min(pins, key=lambda k: _pin_distance(current, [k], h)) if pins else None
        objs, reason = _targets(current, h, nets, f"{pin[0]}:{pin[1]}" if pin else None)
        detail = _evaluate(_window(current, h, objs, raster), h, objs)[1] if objs else ""
        return h, f"{reason}, where it was", detail, pin, _score(current, nets, h, ob, pin, restr, raster, assigned)

    def all_back(ref: str) -> list[str]:
        """`ref` and those on the site it had, and on the sites these had, and so on: on a finished board there is room
        for them all there. Empty if it takes a part that cannot be lifted, or more than BACK_MAX."""
        refs = [ref]
        for x in refs:
            for c in over(pend[x], placed):
                if c.ref not in done or c.ref in laid:
                    return []
                if c.ref not in refs:
                    refs.append(c.ref)
            if len(refs) > BACK_MAX:
                return []
        return refs

    def make_room(todo: list[str]) -> list[str]:
        """Places `todo` lifting parts not larger, that are placed again after it → those still without a site. Of the
        ways found, the one that costs less, with what it costs those lifted."""
        moved: dict[str, list[str]] = {}                         # part lifted → for which ones
        todo, left = sorted(todo, key=lambda x: (-area(pend[x]), rank[x])), []
        while todo:
            ref = todo.pop(0)
            note = f" (placed again: {moved[ref][-1]} needed the room)" if ref in moved else ""
            smaller = [c for c in placed if c.ref in done and c.ref not in laid and area(c) <= area(pend[ref])
                       and len(moved.get(c.ref, ())) < LIFTS]    # (so that it ends)
            loose = [c for c in smaller if c.ref not in assigned and not _constraints_of(c.ref, rules)]
            cold = [c for c in smaller if c.ref not in hot and c.ref not in outs]
            ways, was, best = [], state(), None
            for some in ([], loose, cold, smaller):              # first those that matter least where they are
                refs = {c.ref for c in some}
                if not some or refs != {c.ref for c in ways[-1][1]}:
                    ways.append((site(ref, [c for c in placed if c.ref not in refs]), some))
            ways.append((as_it_was(ref, _without(placed, over(pend[ref], smaller))), smaller))
            tries, seen = [], set()
            for r, some in ways:
                if r is None or (at := (r[0].x, r[0].y, r[0].angle)) in seen:
                    continue
                seen.add(at)
                out = over(r[0], some)
                rest = _without(placed, out)
                if _rules_failure(replace(board, footprints=rest), r[0], constraints(ref, pend[ref], rest)) is None:
                    tries.append((r, out))
            if len(back := all_back(ref)) > 1:
                tries.append((None, [c for c in placed if c.ref in back]))
            for r, out in tries:
                cost0, without = {c.ref: cost_of(c) for c in out}, []
                for c in out:
                    lift(c)
                if r is not None:
                    put(ref, r, note)
                for x in back if r is None else [c.ref for c in sorted(out, key=lambda x: (-area(x), rank[x.ref]))]:
                    again = [y for y in (None if r is None else site(x, placed), as_it_was(x, placed)) if y is not None]
                    if again:
                        put(x, min(again, key=lambda y: round(y[4], 6)),
                            note if x == ref else f" (placed again: {ref} needed the room)")
                    else:
                        without.append(x)
                mine = {c.ref: (c, cost_of(c)) for c in list(placed) if c.ref == ref or c.ref in cost0}
                cost = sum(v for _, v in mine.values()) - sum(cost0.values()) + NO_SITE * len(without)
                if not (r is None and without) and (best is None or cost < best[0] - 1e-6):
                    for x, (c, v) in mine.items() if r is not None else ():  # much worse off: they too look for room
                        if x != ref and v > cost0[x] + WORSE:
                            lift(c)
                            without.append(x)
                    best = cost, state(), without, out
                back_to(was)
            if best is None:
                left.append(ref)
                continue
            back_to(best[1])
            for c in best[3]:
                moved.setdefault(c.ref, []).append(ref)
            todo = sorted(todo + best[2], key=lambda x: (-area(pend[x]), rank[x]))
        return left

    def off_its_pin(c: Footprint) -> bool:
        """Farther from the pin it goes at than a capacitor decouples (DECOUPLING_RADIUS)."""
        current, h = replace(board, footprints=placed), pend[c.ref]
        nets = current.nets()
        if (net := _decoupling_of(h, nets0, assigned)):
            at = [_pin_distance(current, [k], c) for k, _ in _target_pins(current, nets, h, net, assigned, served)]
        else:
            at = [math.dist((p.x, p.y), (q[1].x, q[1].y))
                  for p in c.pads if p.net and (q := home_pin(c, p, nets)) is not None]
        return min(at, default=0.0) > DECOUPLING_RADIUS

    def liftable() -> dict[str, Footprint]:
        return {c.ref: c for c in placed if c.ref in done and c.ref not in laid}

    def look(away=off_its_pin) -> tuple[dict[str, float], int, tuple[int, int]]:
        """What each part costs, how many are far from their pin, and the decoupling: the pins without a capacitor and
        the capacitors far from theirs."""
        mine, bare = liftable(), pins_without_decoupling(replace(board, footprints=placed), rules.get("decoupling_exempt", ()))
        far = [r for r, c in mine.items() if away(c)]
        return ({r: cost_of(c) for r, c in mine.items()}, len(far),
                (len(bare), sum(bool(_decoupling_of(pend[r], nets0, assigned)) for r in far)))

    def next_turn() -> None:
        """F104: with tracks all around, the only sites at a pin are those the parts of the finished board had. One that
        goes first takes half of two of them, for little or nothing, and those that fitted there end up far away (a
        private board: 1 nF sent two 1 µF 17 and 19 mm from their pins). Those left out go now first, on the best site or
        on the one they had, and what is in their way after them, if fewer end up far from their pin or it costs less.
        Never at the expense of the decoupling: a resistor took the room of the only 10 µF of a supply pin."""
        def turn(first: list[str], then: list[str], home: bool) -> bool:
            for x in first + then:
                lift(liftable()[x])
            for x in first + sorted(then, key=rank.get):
                there = as_it_was(x, placed) if home and x in first else site(x, placed) or as_it_was(x, placed)
                if there is None:
                    return False
                put(x, there, "" if x in first else f" (placed again: {first[0]} needed the room)")
            return True

        cost, far, lacking = look()
        better, was = {}, state()                                # part far from its pin → the site it would have there
        for ref, c in [(x, c) for x, c in liftable().items() if off_its_pin(c)]:
            lift(c)
            r = site(ref, [x for x in placed if x.ref not in done or x.ref in laid or area(x) > area(c)])
            if r is not None and r[4] < cost[ref] - WORSE and not off_its_pin(r[0]):
                better[ref] = r[0]
            back_to(was)
        groups: list[list[str]] = []
        for ref, c in better.items():
            near = [g for g in groups if any(math.dist((c.x, c.y), (better[x].x, better[x].y)) <= DECOUPLING_RADIUS for x in g)]
            groups = [g for g in groups if g not in near] + [sum(near, []) + [ref]]
        for group in groups:
            first = sorted((x for x in group if off_its_pin(liftable()[x])), key=rank.get)
            if not first:
                continue
            was, most, best = state(), max(area(pend[x]) for x in first), None
            others = [c for x, c in liftable().items() if x not in first and area(c) <= most]
            around = [c.ref for c in others if any(
                math.dist((c.x, c.y), (better[x].x, better[x].y)) <= DECOUPLING_RADIUS for x in first)]
            on_it = [c.ref for c in others if any(over(pend[x], [c]) for x in first)]
            ways = [([x] + [y for y in first if y != x], around, False) for x in first]     # each of them, before the rest
            for order, then, home in ways + [(first, on_it, True), (first, around, True)]:
                if turn(order, then, home):
                    its = look()
                    fewer, gain = far - its[1], sum(cost.values()) - sum(its[0].values())
                    enough = (fewer >= 0 and gain > (-FAR * fewer if fewer else threshold)
                              and all(a <= b for a, b in zip(its[2], lacking)))
                    if enough and (best is None or (fewer, gain) > best[0]):
                        best = (fewer, gain), state(), its
                back_to(was)
            if best is not None:
                back_to(best[1])
                cost, far, lacking = best[2]

    def own_pins(c: Footprint, nets: dict) -> list[tuple[Pad, Footprint, Pad]]:
        """The pads of `c` that go at a pin of an IC, decoupling aside, and that pin: the switch node, the bootstrap, the
        feedback, a gate..."""
        found = []
        for p in c.pads:
            if p.net and not is_ground(p.net):
                fb = fb_pin(p.net, nets)
                for q in (home_pin(c, p, nets), fb if fb and fb[0].ref != c.ref else gate_pin(c, p, nets),
                          switch_pin(c, p, nets)):
                    if q is not None:
                        found.append((p, q[0], q[1]))
        return found

    def off_a_pin(c: Footprint) -> bool:
        """As `off_its_pin`, with every pin in `own_pins`."""
        if _decoupling_of(pend[c.ref], nets0, assigned):
            return off_its_pin(c)
        nets = replace(board, footprints=placed).nets()
        return any(math.dist((p.x, p.y), (q.x, q.y)) > DECOUPLING_RADIUS for p, _, q in own_pins(c, nets))

    def retake(ic: str, its: set[str]) -> bool:
        """F105: in the greedy order, `its` bootstrap and feedback go last, when the inductor and the capacitors have
        taken the room at the pins of converter `ic`; ahead of them all, they send a capacitor away. Which one can give way
        depends on the board, so it is searched: the part that loses the most against being alone takes the site it would
        have, those on it are placed again after it, and it stays if all of them together are better off. So on until none
        is, from what there is and from the opposite order, those that went last first; the best of the two is kept, if it
        has no more parts far from their pin and is never at the expense of the decoupling, as in `next_turn`, nor of the
        input capacitor. Nor does it leave a capacitor with its way to the pin blocked: on a public board, one of the
        output stayed so, as no other site was left. And the switch node and the input loop of each converter, added up,
        do not grow: on another one, the input loop went from 2 to 4.2 mm for next to nothing."""
        def far_off() -> int:
            return sum(off_a_pin(c) for r, c in liftable().items() if not _decoupling_of(pend[r], nets0, assigned))

        def blocked() -> int:
            return sum(d["blocked"] for d in decoupling(replace(board, footprints=placed), assigned, raster, only=group))

        def loops() -> dict[tuple, float]:
            """mm of the switch node and of the input loop of each converter."""
            return {k: mm for k, mm in _hot(replace(board, footprints=placed)).items() if k[1] != "output_mm"}

        def judge() -> tuple[float, bool, dict[str, float]]:
            """What it costs against what there was, if it can be kept, and what each part loses against being alone."""
            costs, _, bad = look()
            mine = liftable()
            out = [r for r in group if r not in mine]
            lost = (sum(max(0, now - then) for now, then in zip((*bad, blocked()), lacking))
                    + sum(r in mine and r not in away and off_its_pin(mine[r]) for r in hot))
            more = far_off() - far
            total = sum(costs[r] - cost[r] for r in costs) + 3 * NO_SITE * len(out) + FAR * more + NO_SITE * lost
            valid = not (out or lost) and more <= 0 and total < -threshold
            if valid:
                mm = loops()
                valid = all(sum(mm.get(k, math.inf) - then for k, then in closed.items() if k[0] == coil) <= GIVE
                            for coil in {k[0] for k in closed})
            return total, valid, {
                r: costs[r] - x[4] if r in mine else NO_SITE for r, x in alone.items()}

        def those_on(r: str) -> list[str]:
            """Those on the site `r` would have alone."""
            mine = [c for x, c in liftable().items() if x in group and x != r]
            return sorted((c.ref for c in over(alone[r][0], mine)), key=in_turn.get)

        from .together import GIVE, _hot       # (it imports this module)
        box = next(h for h in placed if h.ref == ic).body(0)
        beside = {r for r, c in liftable().items() if c.body(0).distance(box) <= DECOUPLING_RADIUS}
        group = sorted(its | beside, key=in_turn.get)
        inductors = [r for r in group if pend[r].switch_pads]
        cost, _, bad = look()
        lacking, closed = (*bad, blocked()), loops()
        far, away, was = far_off(), {r for r, c in liftable().items() if r in hot and off_its_pin(c)}, state()
        for r in group:
            lift(liftable()[r])
        bare, alone = state(), {}                                # part → its site without the others, but the inductors
        for r in inductors + [r for r in group if r not in inductors]:
            if (x := site(r, placed)) is not None:
                alone[r] = x
                if r in inductors:
                    put(r, x)
        back_to(bare)
        pins = [r for r in reversed(group) if r in its and r not in inductors and r not in outs]
        first = inductors + pins + [r for r in group if r in hot]
        for r in dict.fromkeys(first + group):
            if (x := site(r, placed)) is not None:
                put(r, x)
        best, kept = -threshold, was
        for start in (was, state()):
            back_to(start)
            (now, valid, worse), here, tried = judge(), start, set()
            moves, better = 0, True
            while better:
                better = False
                if valid and now < best:
                    best, kept = now, here
                badly = sorted((r for r in worse if worse[r] > WORSE), key=lambda r: -round(worse[r], 6))
                for r in badly:
                    turn = (r, *those_on(r))
                    if turn in tried or moves == MOVES:
                        continue
                    tried.add(turn)
                    moves += 1
                    for x in turn:
                        if x in liftable():
                            lift(liftable()[x])
                    for x in turn:
                        if (y := site(x, placed)) is not None:
                            put(x, y)
                    then = judge()
                    if then[0] < now - threshold:
                        (now, valid, worse), here, better = then, state(), True
                        tried.clear()
                        break
                    back_to(here)
        back_to(kept)
        return kept is not was

    def converters() -> bool:
        """F105: `retake` for each converter with a part far from its pin, decoupling aside."""
        nets, its, changed = replace(board, footprints=placed).nets(), defaultdict(set), False
        for ref, c in liftable().items():
            for _, ic, _ in own_pins(c, nets):
                its[ic.ref].add(ref)
        for ic in sorted({q[0].ref for c in placed for p in c.pads if (q := switch_pin(c, p, nets)) is not None}):
            if any(off_a_pin(liftable()[r]) for r in its[ic]):
                changed |= retake(ic, its[ic])
        return changed

    def series() -> list[tuple[str, str]]:
        """The parts that hold each other: on a signal net, one is the nearest the other has to go to. Not one that goes
        at a pin (`_targets`: a feedback, a divider and who reads it), nor on a net whose capacitors do, as the output of
        a converter: without its inductor they have no pin to go to."""
        current, free, found = replace(board, footprints=placed), liftable(), set()
        nets, whose = current.nets(), {id(p): ref for ref, c in free.items() for p in c.pads}
        for ref, c in free.items():
            for t in _targets(current, c, nets, assigned.get(ref))[0]:
                mate, net = whose.get(id(t.dest)), t.dest.net
                if mate is not None and t.ic is None and not (decoupling_net(net, nets) or converter_output(net, nets)):
                    found.add(tuple(sorted((ref, mate), key=in_turn.get)))
        return sorted(found, key=lambda x: (in_turn[x[0]], in_turn[x[1]]))

    def one_by_one(pair: tuple[str, str], at: dict[str, Footprint] | None = None) -> tuple[float, tuple | None]:
        """F111: the least the two of `pair` cost, placed one after the other in either order, and what there is then:
        where `at` says or, without it, each at its best site. The first one, without the other, does see how far what
        they join is. One that goes at the other (F82: the resistor of an RC, at its capacitor) counts what it costs with it
        too, if more: without it, the two came out cheaper 12 mm apart."""
        was, best = state(), (math.inf, None)
        now, pins = {x: liftable()[x] for x in pair}, {x: assigned.get(x) for x in pair}
        for order in (pair, pair[::-1]):
            for x in pair:
                lift(now[x])
            if at is not None:                                       # with the pins they had
                for x, pin in pins.items():
                    if pin is not None:
                        assigned[x] = pin
                        served.add(tuple(pin.split(":", 1)))
            costs = []
            for x in order:
                if at is not None:
                    placed.append(at[x])
                    raster.put(at[x])
                    costs.append(cost_of(at[x]))
                elif (r := site(x, placed)) is not None:
                    put(x, r)
                    costs.append(r[4])
                else:
                    costs = [math.inf]
                    break
            if len(costs) == 2 and any(ref == order[1] for _, ref, _, _ in now[order[0]].homes):
                costs[0] = max(costs[0], cost_of(placed[-2]))
            total = sum(costs)
            if total < best[0] - 1e-6:
                best = total, state()
            back_to(was)
        return best

    def in_pairs() -> bool:
        """F111: each part counts the way to the nearest pad of its nets. Of two in series, that is the other one: together
        they stay far from what they join, with their site free, as neither sees it nor gains by moving alone (a private
        board: the attenuator at the input of an amplifier, 4 and 5.8 mm from its ends). Both are lifted and placed again,
        one after the other."""
        changed = False
        for pair in series():
            cost, there = one_by_one(pair)
            if one_by_one(pair, {x: liftable()[x] for x in pair})[0] - cost >= threshold:
                back_to(there)
                changed = True
        return changed

    def undoes(h: Footprint, cand: Footprint) -> bool:
        """F111: whether `h` gains at `cand` only as it goes along with the other of its pair, away from what they join."""
        mine = liftable()
        for pair in series():
            if h.ref in pair:
                at = {x: mine[x] for x in pair}
                if one_by_one(pair, {**at, h.ref: cand})[0] > one_by_one(pair, at)[0] + 1e-6:
                    return True
        return False

    def on_copper() -> list[Footprint]:
        """Those placed on vias and tracks that count: F104, the routing of what ended up where it was counts again."""
        def at(h: Footprint) -> tuple:
            return h.x, h.y, h.angle
        return [c for c in placed if c.ref in done and at(c) != at(pend[c.ref]) and next(vias.clashes(c), None) is not None]

    def stay_home(todo: list[str]) -> list[str]:
        """Leaves `todo` where they were and places again what is on them, or on their routing → those beside the board,
        in no one's way."""
        todo, left = list(todo), []
        while todo:
            ref = todo.pop(0)
            h = pend[ref]
            if board.outline is not None and not board.outline.intersects(h.body(0)):
                left.append(ref)
                continue
            out = over(h, [c for c in placed if c.ref in done])
            for c in out:
                lift(c)
            placed.append(h)
            raster.put(h)
            home.add(ref)
            look_again()
            for c in on_copper():
                lift(c)
                out.append(c)
            for c in sorted(out, key=lambda x: (-area(x), rank[x.ref])):
                if (r := site(c.ref, placed)) is not None:
                    put(c.ref, r, f" (placed again: {ref}, without another site, stays there)")
                else:
                    todo.append(c.ref)
        return left

    def off_copper() -> list[str]:
        """Places again those `on_copper`, while there are any → those it left where they were, without another site."""
        tried, stay = defaultdict(int), set(home)
        while on := on_copper():
            for c in on:
                lift(c)
            for c in sorted(on, key=lambda x: (-area(x), rank[x.ref])):
                tried[c.ref] += 1
                if (r := site(c.ref, placed) if tried[c.ref] <= LIFTS else None) is not None:
                    put(c.ref, r, " (placed again: it was on the routing of a part that stays)")
                else:
                    stay |= set(stay_home([c.ref]))
            look_again()
        return sorted(stay | home, key=rank.get)

    def say_why(refs: list[str]) -> None:
        nets = replace(board, footprints=placed).nets()
        for ref in refs:
            if ref not in reasons:
                net = _decoupling_of(pend[ref], nets0, assigned)
                pins = _target_pins(board, nets, pend[ref], net, assigned, served) if net else []
                reasons[ref] = _no_site(pins) if pins else _why(board, nets, pend[ref], constraints(ref, pend[ref], placed))

    if no_room and not conservative:
        was, on = state(), sum(bool(over(pend[x], [c for c in placed if c.ref in done])) for x in no_room)
        left = stay_home(make_room(no_room))
        if (0, len(left) + len(home)) >= (on, len(no_room)):     # it only changed which ones are out: as they were
            back_to(was)
            home.clear()
            look_again()
            left = stay_home(no_room)
        no_room = sorted(set(left) | home, key=rank.get)
        say_why(no_room)
        obst = _Obstacles(placed, exempt)
    if vias and not conservative:
        next_turn()
        obst = _Obstacles(placed, exempt)
    if conservative:                           # no site where it complies: it stays where it was and says why
        shorts = [r for r in no_room if r in shorted]          # F26: a short does not "stay": no room, and it says so
        reasons = {r: f"where it was: {why[r]}; {reasons.get(r) or 'no site where it complies'}" for r in shorts}
        for ref in (r for r in no_room if r not in shorted):
            h = pend[ref]
            placed.append(h)
            obst.include(h)
            raster.put(h)
            staying.add(ref)
            where = f" next to {assigned[ref]}" if ref in assigned else ""
            done[ref] = Placed(ref, h.x, h.y, h.angle,
                               f"stays: {why.get(ref, 'fails')}, but there is no site{where} where it complies", "")
        no_room = shorts

    # 2) improvement: lift each part and re-place it with all the others already placed (fixes the greedy chains)
    #    and, once settled, two in series (F111) and the parts around each converter (F105) together, and once more
    turns, together = improvements, not conservative
    while turns:
        turns -= 1
        changed = False
        look_again()
        for ref in list(no_room) if not conservative else ():    # F74: what the others leave now, for those without a site
            h = next((c for c in placed if c.ref == ref), None)
            if h is not None:
                raster.lift(h)
            if (r := site(ref, [c for c in placed if c is not h])) is not None:
                placed[:] = [c for c in placed if c is not h]
                put(ref, r)
                home.discard(ref)
                no_room = [x for x in no_room if x != ref]
                changed = True
            elif h is not None:
                raster.put(h)
        for ref in list(done):
            if ref in laid:                    # M9: the line is the criterion, not its cost
                continue
            i = next(k for k, h in enumerate(placed) if h.ref == ref)
            h = placed[i]
            others = placed[:i] + placed[i + 1:]
            current = replace(board, footprints=others)
            nets = current.nets()
            ob = _Obstacles(others, exempt)
            pin = tuple(assigned[ref].split(":", 1)) if ref in assigned else None
            restr = constraints(ref, h, others) + surroundings(ref)
            raster.lift(h)
            now = _score(current, nets, h, ob, pin, restr, raster, assigned)
            r = _place_one(current, nets, h, ob, interior, assigned, served, restr, raster)
            required = threshold * max(1, len(h.twins))              # F64: a pair costs what its two parts do
            gain = now - r[4] if r else 0.0
            if ref in complied and r:                                # it complied where it was: moving it has a price
                if h.homes:                                          # F75: the cost counts its pin three times, so it
                    required *= WEIGHT["fb"]                         # has to gain three times as much
                required += MOVE_PENALTY * max(1, len(h.twins)) * math.dist((r[0].x, r[0].y), (pend[ref].x, pend[ref].y))
                # F44: and the crossings leaving an IC do not move it (the designer's finished boards keep 0 to 22)
                gain -= CROSS_PENALTY * (_crossings_of(current, nets, h, pin, assigned)
                                         - _crossings_of(current, nets, r[0], pin, assigned))
            if r is None or gain < required or (ref in complied and (
                    _stretches_fb(nets, pend[ref], r[0]) or WEIGHT["fb"] * _node_saves(nets, pend[ref], r[0]) < required)) \
                    or (ref in staying and _breaks_more(current, h, r[0], restr)):
                raster.put(h)
                continue
            if not (together or conservative):       # the pairs have been looked at: nothing goes back to where they were
                raster.put(h)
                if undoes(h, r[0]):
                    continue
                raster.lift(h)
            cand, reason, detail, _, _ = r
            if ref in complied and ref in staying:
                why[ref] = f"complied, but gains {gain:.1f} mm of cost"
            elif ref in nudged:
                why[ref] = f"where it was: {nudged.pop(ref)}; nudged, but gains {gain:.1f} mm of cost"
            elif ref in staying:
                why[ref] = f"broke a \"near\" and now there is room: gains {gain:.1f} mm of cost"
            if ref in why:
                reason = f"{why[ref]} → {reason}"
            raster.put(cand)
            placed[i] = cand
            done[ref] = Placed(ref, round(cand.x, 3), round(cand.y, 3), cand.angle, reason, detail)
            staying.discard(ref)
            changed = True
        if together and not (turns and changed):
            look_again()
            together = False
            if in_pairs() | converters():
                turns, changed = improvements, True
        obst = _Obstacles(placed, exempt)
        if not changed:
            break

    result = replace(board, footprints=placed + [pend[r] for r in no_room if r not in home])
    listing = list(done.values())
    rotate = set(done) - staying - set(nudged) - laid   # what stays (or is nudged) keeps its rotation; M9, its line
    if orient_at_end and rotate:
        result, _ = orient(result, {**rules, "decoupling": assigned}, only=rotate, copper=vias)
        hs = result.by_ref()
        for c in listing:
            c.angle = hs[c.ref].angle
    # F21: a decoupling capacitor left blocked with everything placed (its rail may be another capacitor placed later:
    #      C49 of a private board was placed with rail U11 at 3 mm and then C47 ended up at 1.65 mm) is re-placed where it is not,
    #      if there is such a site
    blocked = []
    if rotate:
        previous = {h.ref: h for h in placed}
        for h in result.footprints:             # the raster, up to date with the final rotations
            if h.ref in rotate and h.angle != previous[h.ref].angle:
                raster.lift(h)
                raster.put(h)
        blocked = [d["ref"] for d in decoupling(result, assigned, raster) if d["blocked"] and d["ref"] in rotate]
    if blocked:
        footprints = list(result.footprints)
        fixed: set[str] = set()
        for ref in blocked:
            if ref in fixed:
                continue
            i = next(k for k, h in enumerate(footprints) if h.ref == ref)
            h = footprints[i]
            others = footprints[:i] + footprints[i + 1:]
            current = replace(board, footprints=others)
            raster.lift(h)
            r = _place_one(current, current.nets(), h, _Obstacles(others, exempt), interior, assigned, served,
                           constraints(ref, h, others) + surroundings(ref), raster, unblocked=True)
            c = done[ref]
            if r is None and (swap := _the_other_way_round(
                    board, footprints, i, assigned, rotate, raster, interior, exempt, served,
                    lambda x, f, rest: constraints(x, f, rest) + surroundings(x))) is not None:
                k, rm, rh = swap
                footprints[k], footprints[i] = rm[0], rh[0]
                mate = rm[0].ref
                for who, (cand, reason, detail, _, _), note in (
                        (mate, rm, f"placed again before {ref}, of the same pin, so that neither blocks the other"),
                        (ref, rh, f"blocked with everything placed: placed again after {mate}, of the same pin")):
                    d = done[who]
                    before = d.reason.split(" → ")[0] + " → " if " → " in d.reason else ""
                    d.x, d.y, d.angle, d.detail = round(cand.x, 3), round(cand.y, 3), cand.angle, detail
                    d.reason = f"{before}{reason} ({note})"
                fixed |= {ref, mate}
                continue
            if r is None:
                raster.put(h)
                c.reason += "; stays blocked: there is no other site where it is not"
                continue
            cand, reason, detail, _, _ = r
            raster.put(cand)
            footprints[i] = cand
            before = c.reason.split(" → ")[0] + " → " if " → " in c.reason else ""
            c.x, c.y, c.angle, c.detail = round(cand.x, 3), round(cand.y, 3), cand.angle, detail
            c.reason = f"{before}{reason} (blocked with everything placed: re-placed)"
        result = replace(result, footprints=footprints)
    for pin, big, small in _big_nearer(result, assigned, rotate):          # F72
        if any(x[0] == "near" for ref in (big, small) for x in _constraints_of(ref, rules)):
            continue                           # the rules already say which goes nearer, and the search follows them
        from .together import small_first      # (it imports this module)
        pair = small_first(result, pin, big, small, assigned, raster, interior, exempt, served,
                           lambda x, f, rest: constraints(x, f, rest) + surroundings(x))
        if pair is None:
            continue
        result = replace(result, footprints=[next((x for x in pair if x.ref == h.ref), h) for h in result.footprints])
        nets = result.nets()
        for h, note in zip(pair, (f"the small capacitor of the converter's input, nearer its pin than {big}",
                                  f"placed again behind {small}, the small one of the converter's input")):
            d = done[h.ref]
            objs, reason = _targets(result, h, nets, pin)
            before = d.reason.split(" → ")[0] + " → " if " → " in d.reason else ""
            raster.lift(h)
            d.detail = _evaluate(_window(result, h, objs, raster), h, objs)[1]
            raster.put(h)
            d.x, d.y, d.angle, d.reason = round(h.x, 3), round(h.y, 3), h.angle, f"{before}{reason} ({note})"
    if rotate:
        result = _turn_in_place(board, result, done, rotate, assigned, raster, interior, exempt,
                                lambda x, f, rest: constraints(x, f, rest) + surroundings(x))
        result = _untangle(board, result, done, rotate, assigned, raster, interior, exempt, served,
                           lambda x, f, rest: constraints(x, f, rest) + surroundings(x))
    aside = (staying | set(nudged)) - laid
    if rotate or aside:
        from .together import place_together   # (it imports this module)
        result = place_together(board, result, done, rotate, assigned, raster, interior, exempt, served,
                                lambda x, f, rest: constraints(x, f, rest) + surroundings(x), rules, aside)      # F58
    # M8: repeated sheets (4ch-RF-FE: its four channels): each copy takes the placement of the first, moved like its
    #     fixed parts, where it fits
    result = _replicate(board, result, done, pend, rotate, assigned, rules, exempt, interior,
                        lambda x, f, rest: constraints(x, f, rest) + surroundings(x))
    if vias and not conservative:              # F104: with the routing of what ended up where it was
        placed[:] = [h for h in board.footprints if h.ref not in pend] + \
            [h for h in result.footprints if h.ref in pend and (h.ref not in no_room or h.ref in home)]
        look_again()
        if on_copper():
            no_room = sorted({*no_room, *off_copper()}, key=rank.get)
            say_why(no_room)
            result = replace(result, footprints=placed + [pend[r] for r in no_room if r not in home])
            listing = list(done.values())
    if assignment is not None:
        assignment.update({**ties, **assigned})
    if report is not None:
        report["waiting"] = {r: says(later[r]) for r in by_ref(later)}
        report["no_room"] = {r: reasons.get(r, "") + ("; it stays where it was, and the others go round it" if r in home else "")
                             for r in no_room}
    if listing:
        refs = [c.ref for c in listing]
        before, after = _costs(board, refs, assigned, rules, exempt), _costs(result, refs, assigned, rules, exempt)
        for c in listing:
            c.cost = {"before": before[c.ref], "after": after[c.ref]}
        hs = result.by_ref()
        for c in listing:                      # F30: the "near" that bound the site, measured where it ended up
            if note := _near_note(result, hs[c.ref], rules):
                c.reason += f"; {note}"
    return replace(result, footprints=result.footprints + absent), listing, no_room


# ------------------------------------------------------------------ turning in place (F43)

TURN_NEAR = 3.0     # mm: a placed capacitor this close to a blocked fixed one, on its net, may turn for it
TURN_AROUND = 6.0   # mm: the capacitors whose blocking a turn may change, around the one that turns


def _turn_in_place(board: Board, result: Board, done: dict, rotate: set, assigned: dict, raster, interior, exempt,
                   restr_of) -> Board:
    """F43: the capacitors left blocked at the end, and those placed next to a blocked fixed one on its net, try their
    other quarter turns where they are; a turn stays if it fits and fewer capacitors around are blocked. Re-placing a
    blocked capacitor (F21) can block another, and a fixed one is blocked by where a placed one sits: on a private
    board, C403 was re-placed and then blocked C404, and C404 blocked C416, an anchor under a TCXO; turning C404 a
    quarter freed both, but nothing measured again after F21, and only the blocked capacitor itself was moved."""
    footprints = list(result.footprints)

    def blocked(fps, refs) -> int:
        return sum(1 for d in decoupling(replace(board, footprints=fps), assigned, raster, only=refs) if d["blocked"])

    for _ in range(3):
        hs = {h.ref: h for h in footprints}
        stuck = [d["ref"] for d in decoupling(replace(board, footprints=footprints), assigned, raster) if d["blocked"]]
        who: list[str] = []
        for ref in stuck:
            if ref in rotate:
                who.append(ref)
            elif ref in hs:
                f = hs[ref]
                mine = {p.net for p in f.pads if p.net and not is_ground(p.net)}
                who += [r for r, g in hs.items() if r in rotate and _is_capacitor(g) and math.dist((g.x, g.y), (f.x, f.y))
                        <= TURN_NEAR and mine & {p.net for p in g.pads}]
        turned = False
        for ref in dict.fromkeys(who):
            k = next(i for i, h in enumerate(footprints) if h.ref == ref)
            h = footprints[k]
            around = {g.ref for g in footprints if _is_capacitor(g) and math.dist((g.x, g.y), (h.x, h.y)) <= TURN_AROUND}
            others = footprints[:k] + footprints[k + 1:]
            ob, rest = _Obstacles(others, exempt), replace(board, footprints=others)
            now = blocked(footprints, around)
            best, fewest = None, now
            raster.lift(h)
            for turn in (90.0, 180.0, 270.0):
                c = h.move_to(h.x, h.y, (h.angle + turn) % 360.0)
                if not _valid(rest, c, ob, interior, restr_of(ref, c, others), h):
                    continue
                raster.put(c)
                n = blocked(others + [c], around)
                raster.lift(c)
                if n < fewest:
                    best, fewest = c, n
            raster.put(best or h)
            if best is not None:
                footprints[k] = best
                d = done[ref]
                d.angle = best.angle
                d.reason += f" (turned where it was: {now - fewest} fewer blocked around it)"
                turned = True
        if not turned:
            break
    return replace(result, footprints=footprints)


# ------------------------------------------------------------------ crossed pairs, placed again together (F44)

UNTANGLE_ROUNDS = 2
UNTANGLE_SPAN = 30.0       # degrees round the IC: a part crossed is also tried with the movable ones of pins this close
UNTANGLE_AWAY = 2.0        # mm a capacitor may end farther from its pin when it swaps with a part that is not one (F84)


def _driven_away(footprints: list[Footprint], pair, assigned: dict) -> float:
    """F84: how much farther from its pin (mm) the capacitor of a `pair` placed again ends than in `footprints`, if the
    other part is not one. Between two capacitors, their costs already say which one gives way."""
    caps = [h for h in pair if _is_capacitor(h)]
    if len(caps) != 1 or caps[0].ref not in assigned:
        return 0.0
    ref, n = assigned[caps[0].ref].split(":", 1)
    hs = {h.ref: h for h in footprints}
    was = pin_gap(hs[caps[0].ref], hs[ref], n) if ref in hs else math.inf
    return pin_gap(caps[0], hs[ref], n) - was if was < math.inf else 0.0


def _untangle(board: Board, result: Board, done: dict, rotate: set, assigned: dict, raster, interior, exempt, served,
              restr_of) -> Board:
    """F44: a part placed in this run whose track crosses another one leaving an IC is placed again together with the
    other one, if that one was placed in this run too, and with each of those of the pins next to its own
    (UNTANGLE_SPAN), both in either order; the pair stays the way it costs least (`_score`, crossings included), if
    that is less than now, no capacitor around ends up blocked and none is driven from its pin by a part that is not a
    capacitor (UNTANGLE_AWAY, F84). Re-placing one at a time cannot reorder them: on a private board, the capacitor of
    pin 5 of a QFN went behind its TCXO, across the TCXO's track, because the sites below it crossed the tracks of pins
    6 and 7."""
    footprints = list(result.footprints)

    def at(fps, ref):
        return next(k for k, h in enumerate(fps) if h.ref == ref)

    def cost(fps, refs) -> float:
        total = 0.0
        for ref in refs:
            k = at(fps, ref)
            h, others = fps[k], fps[:k] + fps[k + 1:]
            rest = replace(board, footprints=others)
            pin = tuple(assigned[ref].split(":", 1)) if ref in assigned else None
            raster.lift(h)
            total += _score(rest, rest.nets(), h, _Obstacles(others, exempt), pin, restr_of(ref, h, others), raster,
                            assigned)
            raster.put(h)
        return total

    def blocked(fps, refs) -> int:
        return sum(1 for d in decoupling(replace(board, footprints=fps), assigned, raster, only=refs) if d["blocked"])

    for _ in range(UNTANGLE_ROUNDS):
        pairs = []
        current = replace(board, footprints=footprints)
        nets, every = current.nets(), assign_decoupling(current, assigned)
        for u in current.footprints:
            if not is_fanned(u):
                continue
            tr = fan_tracks(u, nets, every)
            for i, t1 in enumerate(tr):
                for t2 in tr[i + 1:]:
                    if not crossing(t1, t2):
                        continue
                    for x, y in ((t1, t2), (t2, t1)):
                        rx, ry = x.target.split(":")[0], y.target.split(":")[0]
                        if rx not in rotate:
                            continue
                        mates = [ry] if ry in rotate else []
                        mates += [z.target.split(":")[0] for z in tr if abs(wrap(z.a - x.a)) <= UNTANGLE_SPAN]
                        for rz in mates:
                            if rz != rx and rz in rotate and (pair := (min(rx, rz), max(rx, rz), u.ref)) not in pairs:
                                pairs.append(pair)
        moved, touched = False, set()
        for a, b, ic in pairs:
            if {a, b} & touched:            # measured before one of them moved: next round
                continue
            ia, ib = at(footprints, a), at(footprints, b)
            A, B = footprints[ia], footprints[ib]
            rest = [x for k, x in enumerate(footprints) if k not in (ia, ib)]
            around = {g.ref for g in footprints if _is_capacitor(g) and min(math.dist((g.x, g.y), (A.x, A.y)),
                                                                             math.dist((g.x, g.y), (B.x, B.y))) <= TURN_AROUND}
            now, stuck = cost(footprints, [a, b]), blocked(footprints, around)
            raster.lift(A)
            raster.lift(B)
            best = None
            for first, second in ((A, B), (B, A)):
                cur = replace(board, footprints=rest)
                r1 = _place_one(cur, cur.nets(), first, _Obstacles(rest, exempt), interior, assigned, served,
                                restr_of(first.ref, first, rest), raster)
                if r1 is None:
                    continue
                raster.put(r1[0])
                cur = replace(board, footprints=rest + [r1[0]])
                r2 = _place_one(cur, cur.nets(), second, _Obstacles(rest + [r1[0]], exempt), interior, assigned, served,
                                restr_of(second.ref, second, rest + [r1[0]]), raster)
                if r2 is not None:
                    raster.put(r2[0])
                    fps = rest + [r1[0], r2[0]]
                    c = cost(fps, [a, b])
                    if (c < (best[0] if best else now - MIN_GAIN) and blocked(fps, around | {a, b}) <= stuck
                            and _driven_away(footprints, (r1[0], r2[0]), assigned) <= UNTANGLE_AWAY):
                        best = (c, r1, r2)
                    raster.lift(r2[0])
                raster.lift(r1[0])
            if best is None:
                raster.put(A)
                raster.put(B)
                continue
            _, r1, r2 = best
            for r, mate in ((r1, r2[0].ref), (r2, r1[0].ref)):
                cand, reason, detail, _, _ = r
                raster.put(cand)
                footprints[at(footprints, cand.ref)] = cand
                d = done[cand.ref]
                before = d.reason.split(" → ")[0] + " → " if " → " in d.reason else ""
                d.x, d.y, d.angle, d.detail = round(cand.x, 3), round(cand.y, 3), cand.angle, detail
                d.reason = f"{before}{reason} (placed again with {mate}: tracks crossed leaving {ic})"
            moved = True
            touched |= {a, b}
        if not moved:
            break
    return replace(result, footprints=footprints)


# ------------------------------------------------------------------ matching networks (M9)

CHAIN_SLIDE = 2.0          # mm a part may slide along its line, from touching what comes before, to find room
CHAIN_STEP = 0.05          # mm of that slide
CHAIN_ASIDE = 0.6          # F96: mm the first part may step to a side of its pin, when it does not fit straight out...
CHAIN_ASIDE_ALONG = 0.6    # ...within this slide along it, from where it clears the IC
CHAIN_SIDE = (0.0, 1.6)    # mm: a shunt's hot pad goes this far from its node, sideways (from touching outwards)
CHAIN_ALONG = (0.0, 0.4, -0.4, 0.8, -0.8)    # ...and shifted this much along the line, in this order


def _axes(angle: float) -> list[tuple[float, float]]:
    """The four directions of a part's frame, on the board (KiCad degrees: positive turns counterclockwise on screen)."""
    return [(math.cos(math.radians(angle + 90 * k)), -math.sin(math.radians(angle + 90 * k))) for k in range(4)]


def _towards(h: Footprint, p: Pad, target: tuple[float, float] | None = None) -> tuple[float, float]:
    """The axis of `h`'s frame that leaves pad `p` outwards (from its centre through the pad), or, with `target`, the
    one that points most towards it."""
    vx, vy = (target[0] - p.x, target[1] - p.y) if target else (p.x - h.x, p.y - h.y)
    return max(_axes(h.angle), key=lambda d: d[0] * vx + d[1] * vy)


def _pose(h: Footprint, first: str, d: tuple[float, float], at: tuple[float, float]) -> Footprint | None:
    """`h` with its pad on net `first` at `at` and the other one further along `d` (None if no quarter turn lays it
    that way)."""
    base = math.degrees(math.atan2(-d[1], d[0]))
    for k in range(4):
        hr = h.move_to(0.0, 0.0, round((base + 90 * k) % 360, 3) % 360)
        a = next((p for p in hr.pads if p.net == first), None)
        b = next((p for p in hr.pads if p is not a), None)
        if a is None or b is None:
            return None
        n = math.dist((a.x, a.y), (b.x, b.y)) or 1.0
        if ((b.x - a.x) * d[0] + (b.y - a.y) * d[1]) / n > 0.999:
            return h.move_to(at[0] - a.x, at[1] - a.y, hr.angle)
    return None


def _lay_chains(board: Board, chains, pend: dict, pending: list[str], placed: list[Footprint], obst, raster,
                interior, rules: dict, constraints) -> dict[str, tuple[Footprint, str]]:
    """M9: each matching network laid as its line, as Semtech's and Nordic's reference layouts do (the LR2012
    evaluation module, the nRF54LM20 reference): the series parts one after another from the IC's RF pin, leaving the
    chip straight out and along their line, in the order of the schematic; each shunt with its hot pad next to its node,
    leaving the line as a T. The line turns towards its end when that is no longer ahead (a chip antenna off to one
    side). The parts a rule places elsewhere (a "zone", a "near") and those after them are laid from the far end
    backwards: on a private board, the series 6.8 nH of a chip antenna, which its datasheet puts in the antenna's
    clearance. The first part, with no room straight out of its pin, steps to a side before the line turns (F96: the
    pins of a radio are 0.5 mm apart, and the inductor of one was in the way of the next, that went off along the edge
    of the chip, 2.4 mm from where the designer has it). A part with no room, and what comes after it, is left to the
    greedy placement.
    Before, each part went on its own (M6 only knew single series parts): the networks came out scattered around the
    antenna, in no order."""
    todo = set(pending)
    nets = board.nets()
    pend = {r: h.with_room() for r, h in pend.items()}          # F89
    out: dict[str, tuple[Footprint, str]] = {}

    def ruled(ref: str) -> bool:
        """A rule places it elsewhere: a "near" or a "zone". An "outside" only forbids a place (F46: on a private board,
        one for C*, L*, R* turned every part of every chain into a ruled one, and the lines were laid from their
        antennas backwards)."""
        return any(c[0] in ("near", "zone") for c in _constraints_of(ref, rules))

    def put(h: Footprint, c: Footprint, why: str):
        placed.append(c)
        obst.include(c)
        raster.put(c)
        out[h.ref] = (c, why)
        todo.discard(h.ref)

    def fits(h: Footprint, first: str, d, at) -> Footprint | None:
        c = _pose(pend[h.ref], first, d, at)                    # (not `h`, as the board has it: F110)
        ok = c is not None and _valid(replace(board, footprints=placed), c, obst, interior,
                                      constraints(h.ref, c, placed))
        return c if ok else None

    def slide(h: Footprint, first: str, d, start, offsets) -> Footprint | None:
        for along, side in offsets:
            at = (start[0] + d[0] * along - d[1] * side, start[1] + d[1] * along + d[0] * side)
            if (c := fits(h, first, d, at)) is not None:
                return c
        return None

    def run(steps, net_in: str, own: Footprint, pin: Pad, axes, target, name: str, total: int, numbers: list[int]):
        """Lays the series groups `steps` (each with the net after it) from `pin` of `own`, out along the axis of `axes` that
        leaves it; → ({net: [(pad there, direction)…]}, whether all of them fitted)."""
        nodes: dict[str, list[tuple[Pad, tuple[float, float]]]] = {}
        here = (pin.x, pin.y)
        d = target[1]
        for (grp, net_out), no in zip(steps, numbers):
            lead = grp[0]
            if target[0] is not None:            # the end is no longer ahead: turn towards it
                tx, ty = target[0][0] - here[0], target[0][1] - here[1]
                pitch = math.dist(*((p.x, p.y) for p in lead.pads)) + 0.8
                if tx * d[0] + ty * d[1] < pitch + 0.5 and abs(tx * d[1] - ty * d[0]) > 0.5:
                    d = max((a for a in axes if a[0] * d[0] + a[1] * d[1] > -0.5), key=lambda a: a[0] * tx + a[1] * ty)
            ways = [d] + sorted((a for a in axes if -0.5 < a[0] * d[0] + a[1] * d[1] < 0.5),    # blocked: it turns
                                key=lambda a: -(a[0] * (target[0][0] - here[0]) + a[1] * (target[0][1] - here[1]))
                                if target[0] is not None else 0.0)
            for d in ways:
                c = slide(lead, net_in, d, here, straight)
                if c is None and not nodes and d is ways[0]:
                    c = slide(lead, net_in, d, here, aside(lead, net_in, d, here, own))
                if c is not None:
                    break
            if c is None:
                return nodes, False
            put(lead, c, f"RF chain {name}: series {no} of {total}")
            a = next(p for p in c.pads if p.net == net_in)
            b = next(p for p in c.pads if p.net == net_out)
            nodes.setdefault(net_in, []).append((a, d))
            nodes.setdefault(net_out, []).append((b, d))
            for other in grp[1:]:                     # in parallel: alongside, at the same height
                cc = slide(other, net_in, d, (a.x, a.y),
                           [(0.0, sg * k * CHAIN_STEP) for k in range(1, 33) for sg in (1, -1)])
                if cc is not None:
                    put(other, cc, f"RF chain {name}: series {no} of {total}, in parallel with {lead.ref}")
            here = (b.x, b.y)
            net_in = net_out
        return nodes, True

    def aside(h: Footprint, first: str, d, start, own: Footprint) -> list[tuple[float, float]]:
        """F96: the steps to a side of `start`, from where `h` clears the courtyard of `own`; the shortest first."""
        for along, _ in straight:
            c = _pose(pend[h.ref], first, d, (start[0] + d[0] * along, start[1] + d[1] * along))
            if c is None or own.courtyard is None or not c.courtyard.intersects(own.courtyard):
                break
        return sorted(((along + k * CHAIN_STEP, sg * j * CHAIN_STEP)
                       for k in range(round(CHAIN_ASIDE_ALONG / CHAIN_STEP) + 1)
                       for j in range(1, round(CHAIN_ASIDE / CHAIN_STEP) + 1) for sg in (1, -1)),
                      key=lambda o: o[0] + abs(o[1]))

    straight = [(0.25 + k * CHAIN_STEP, 0.0) for k in range(round(CHAIN_SLIDE / CHAIN_STEP))]
    for ch in sorted(chains, key=lambda ch: -len(ch.steps)):
        ic, pin = ch.start
        if ic.ref in pend or (ch.end and ch.end[0].ref in pend) or \
                any(h.ref not in todo for grp, _ in ch.steps for h in grp):
            continue
        name = f"{ic.ref}:{pin.number} → {ch.end[0].ref}:{ch.end[1].number}" if ch.end else f"{ic.ref}:{pin.number}"
        total = len(ch.steps)
        before = [pin.net] + [net for _, net in ch.steps[:-1]]          # the net before each series group
        first = [i for i, (grp, _) in enumerate(ch.steps) if any(ruled(h.ref) for h in grp)]
        cut = first[0] if first and ch.end else total
        end = (ch.end[1].x, ch.end[1].y) if ch.end else None
        nodes, whole = run(ch.steps[:cut], pin.net, ic, pin, _axes(ic.angle), (end, _towards(ic, pin)), name, total,
                           list(range(1, cut + 1)))
        tail: dict = {}
        if cut < total and whole:                # from the far end backwards
            near = nodes[before[cut]][-1][0] if before[cut] in nodes else pin
            back = [(ch.steps[i][0], before[i]) for i in range(total - 1, cut - 1, -1)]
            tail, _ = run(back, ch.steps[-1][1], *ch.end, _axes(ch.end[0].angle),
                          ((near.x, near.y), _towards(ch.end[0], ch.end[1], (near.x, near.y))), name, total,
                          list(range(total, cut, -1)))
        for net, shunts in ch.shunts.items():
            for j, s in enumerate(h for h in shunts if h.ref in todo):
                # at the node where its rules put it (the far end's), else at the near end's; if it has no room there,
                # at the other one (the node between both ends has a pad at each)
                where = [x for w in ((tail, nodes) if ruled(s.ref) else (nodes, tail))
                         for x in w.get(net, [])]
                sides = (1, -1) if j % 2 == 0 else (-1, 1)
                offs = sorted(((u, sg * (CHAIN_SIDE[0] + k * CHAIN_STEP)) for u in CHAIN_ALONG for sg in sides
                               for k in range(round((CHAIN_SIDE[1] - CHAIN_SIDE[0]) / CHAIN_STEP) + 1)),
                              key=lambda o: abs(o[0]) + abs(o[1]))
                for (node, d), (along, side) in ((w, o) for w in where for o in offs):
                    dn = (-d[1], d[0]) if side > 0 else (d[1], -d[0])          # the T: hot pad first, outwards
                    at = (node.x + d[0] * along - d[1] * side, node.y + d[1] * along + d[0] * side)
                    if (c := fits(s, net, dn, at)) is not None:
                        put(s, c, f"RF chain {name}: " + ("RF choke at its node" if rf_choke(s, nets) is not None
                                                           else "to ground at its node"))
                        break
    return out


# ------------------------------------------------------------------ repeated sheets (M8)

SHEET_TOL = 0.02           # mm: the fixed parts of a copy of a sheet sit where those of the first one do, moved alike


def sheet_copies(board: Board, pend) -> list[tuple[dict[str, str], tuple]]:
    """M8: the copies of each repeated sheet (the same symbols under several sheet instances, by the footprints'
    paths), each against the first one (the one with the lowest reference), if its fixed parts (those not in `pend`)
    all moved alike: at least two, a translation and a turn. → [({ref in the first copy: ref in this one}, (f, turn))],
    `f` mapping a point of the first copy to this one and `turn` the degrees to add to a rotation."""
    by: dict[str, dict[str, Footprint]] = defaultdict(dict)
    for h in board.footprints:
        for f in [t[0] for t in h.twins] or [h]:                # F64: a pair as one part, by the symbols of both
            if f.path.count("/") >= 2:
                pre, sym = f.path.rsplit("/", 1)
                by[pre][sym] = h
    groups: dict[frozenset, list[str]] = defaultdict(list)
    for pre, syms in by.items():
        groups[frozenset(syms)].append(pre)
    out = []
    for syms, pres in groups.items():
        if len(pres) < 2 or len(syms) < 2:
            continue
        pres.sort(key=lambda pr: min((len(h.ref), h.ref) for h in by[pr].values()))
        first = by[pres[0]]
        for pre in pres[1:]:
            pairs = [(first[k], by[pre][k]) for k in sorted(syms)
                     if first[k].ref not in pend and by[pre][k].ref not in pend]
            if (tr := _sheet_transform(pairs)) is not None:
                out.append(({first[k].ref: by[pre][k].ref for k in syms}, tr))
    return out


def _sheet_transform(pairs) -> tuple | None:
    """The rigid motion taking each first part of `pairs` onto the second (same side, centre and every pad), or None
    if they did not all move alike (SHEET_TOL, 0.1°). Turns within 0.01° of a quarter are taken exact."""
    if len(pairs) < 2:
        return None
    a0, b0 = pairs[0]
    a1, b1 = max(pairs[1:], key=lambda q: math.dist((q[0].x, q[0].y), (a0.x, a0.y)))
    if math.dist((a1.x, a1.y), (a0.x, a0.y)) < 1.0:
        return None
    rot = math.degrees(math.atan2(b1.y - b0.y, b1.x - b0.x) - math.atan2(a1.y - a0.y, a1.x - a0.x))
    if abs(rot - 90 * round(rot / 90)) < 0.01:
        rot = 90 * round(rot / 90)
        c, s = [(1, 0), (0, 1), (-1, 0), (0, -1)][round(rot / 90) % 4]
    else:
        c, s = math.cos(math.radians(rot)), math.sin(math.radians(rot))
    tx, ty = b0.x - (c * a0.x - s * a0.y), b0.y - (s * a0.x + c * a0.y)
    turn = (b0.angle - a0.angle) % 360

    def f(x, y):
        return c * x - s * y + tx, s * x + c * y + ty
    for a, b in pairs:      # pads by number and place: their order in the file may differ (4ch-RF-FE: U12 and U20)
        if a.side != b.side or abs(((b.angle - a.angle - turn) + 180) % 360 - 180) > 0.1 \
                or math.dist(f(a.x, a.y), (b.x, b.y)) > SHEET_TOL or len(a.pads) != len(b.pads) \
                or not all(any(q.number == p.number and math.dist(f(p.x, p.y), (q.x, q.y)) <= SHEET_TOL for q in b.pads)
                           for p in a.pads):
            return None
    return f, turn


def _replicate(board: Board, result: Board, done: dict, pend: dict, rotate: set, assigned: dict, rules: dict,
               exempt: set, interior, restr_of) -> Board:
    """M8: on each copy of a repeated sheet, the parts placed in this run take the placement of their twin in the
    first copy (placed in this run too), moved like the sheet's fixed parts. A copy that does not fit leaves its part
    where it was; if that site no longer fits beside the copies, the whole copy of the sheet stays as it was. Not for
    parts with rules, nor for capacitors whose pin is outside the sheet. 4ch-RF-FE: the designer copied its four
    channels; placed one by one, 18 of their 54 RF parts came out alike."""
    hs = {h.ref: h for h in result.footprints}
    order = {r: i for i, r in enumerate(done)}
    for refs, (f, turn) in sheet_copies(board, pend):
        def pin_of(t):
            if t not in assigned:
                return None
            part, num = assigned[t].split(":", 1)
            return f"{refs[part]}:{num}" if part in refs else ""
        mine = sorted(((t, k) for t, k in refs.items() if t in rotate and k in rotate and t in hs and k in hs
                       and len(hs[t].twins) == len(hs[k].twins)
                       and not _constraints_of(t, rules) and not _constraints_of(k, rules)
                       and pin_of(t) != "" and (pin_of(t) is None) == (k not in assigned)),
                      key=lambda tk: order[tk[0]])
        if not mine:
            continue
        lifted = {k: hs[k] for _, k in mine}
        rest = [h for h in result.changed(hs).footprints if h.ref not in lifted]
        taken: dict[str, Footprint] = {}
        for t, k in mine:
            c = like(hs[k], hs[t]).move_to(*f(hs[t].x, hs[t].y), (hs[t].angle + turn) % 360)
            others = rest + list(taken.values())
            if _valid(replace(board, footprints=others), c, _Obstacles(others, exempt), interior,
                      restr_of(k, c, others)):
                taken[k] = c
        back: dict[str, Footprint] = {}
        for k, h in lifted.items():
            if k in taken:
                continue
            others = rest + list(taken.values()) + list(back.values())
            if not _valid(replace(board, footprints=others), h, _Obstacles(others, exempt), interior,
                          restr_of(k, h, others), h):
                break
            back[k] = h
        else:
            twin = {k: t for t, k in mine}
            for k, c in taken.items():
                hs[k] = c
                d = done[k]
                d.x, d.y, d.angle, d.detail = round(c.x, 3), round(c.y, 3), c.angle, ""
                names = " and ".join(t[0].ref for t in hs[twin[k]].twins) or twin[k]         # F64
                d.reason = f"as {names}, its twin in the first copy of the sheet"
                if (p := pin_of(twin[k])) is not None:
                    assigned[k] = p
    return result.changed(hs)


# ------------------------------------------------------------------ order

_farads = farads


def _without(some: list[Footprint], out: list[Footprint]) -> list[Footprint]:
    refs = {c.ref for c in out}
    return [c for c in some if c.ref not in refs]


def _why(board: Board, nets: dict, h: Footprint, restr) -> str:
    """Why a part (not a decoupling capacitor) is left without a site (F20)."""
    if not _destinations(nets, h, None) and not any(r[0] == "near" for r in restr):
        return "nothing to get close to: its nets have nothing placed and no \"near\" ties it"
    return f"no free room within {RADII[-1]:g} mm of its connections that complies with the rules"


def _no_site(pins) -> str:
    """The same, for a decoupling capacitor of `pins`."""
    return (f"decoupling of {', '.join(f'{k[0]}:{k[1]}' for k, _ in pins)}: does not fit at ≤ {DECOUPLING_RADIUS - 1:g} mm, "
            f"nor as a reserve at ≤ {RADII[-1]:g} mm")


def _decoupling_of(h: Footprint, all_nets: dict, assigned: dict | None = None) -> str | None:
    """The net of `h` if it is a decoupling capacitor: a capacitor between ground and a power net, a reset net (F22), or
    any net if the rules tie it to a pin ("decoupling": before, on a signal net, it was ignored without a word).
    F86: also the output of a converter, by its inductor and not by its name, for a bulk capacitor."""
    if len(h.pads) != 2:
        return None
    a, b = h.pads
    if h.ref[:1] != "C" or is_ground(a.net) == is_ground(b.net):
        return None
    pv = b if is_ground(a.net) else a
    if not pv.net:
        return None
    if assigned and h.ref in assigned:
        return pv.net
    if h.not_decoupling:                                                                    # F34
        return None
    return pv.net if decoupling_net(pv.net, all_nets) or (is_bulk(h) and converter_output(pv.net, all_nets)) else None


def _waits(pend: dict, assigned: dict) -> dict[str, str]:
    """F35: capacitor → the part its "decoupling" rule names, when that part is placed in this run too."""
    return {r: t for r in pend if r in assigned and (t := assigned[r].split(":", 1)[0]) in pend and t != r}


def _order(board: Board, pend: dict, placed: list[Footprint], assigned: dict, rules: dict,
           first: list[str] = (), then: list[str] = ()) -> list[str]:
    """1) The parts tied by a "near" to an anchor, from the strictest tolerance to the loosest (in a tight gap, what has
    the least margin chooses first). 2) The rest of the decoupling with an IC pin, from lowest to highest value.
    Before them, the RF chokes (M5), and the inductors of converters' switch nodes after `first`, the capacitors of
    their converters' inputs (F47), and then `then`, the capacitors of their outputs (F49).
    3) The rest: each time the one tied to something already placed and, if none, the one with the most connections to
    what is already placed. F82: when it is the turn of the resistor of an RC, first its capacitor.
    F35: a capacitor that a "decoupling" rule ties to a pin of a part placed in this run waits for that part, with the
    rest (PRUEBA_INA: C2, tied to R37:2, went before R37 without its pin, as the decoupling of U3:8, and R37 came after
    it and broke the "near" of C1 to R37:2)."""
    nets = board.nets()
    anchors = {h.ref for h in placed}
    waits = _waits(pend, assigned)

    def tolerance(r):
        ts = [x[3] for x in _constraints_of(r, rules) if x[0] == "near" and x[2].split(":")[0] in anchors]
        return min(ts) if ts else None

    chokes = [r for r in pend if rf_choke(pend[r], nets) is not None]     # M5: before the capacitors that go to them
    # F47: a converter's inductor before the other capacitors, which would take the front of its switch pin
    switching = [r for r in pend if r not in chokes and r not in waits
                 and any(switch_pin(pend[r], p, nets) is not None for p in pend[r].pads)]
    tied = sorted((r for r in pend if r not in chokes and r not in switching and r not in waits
                   and tolerance(r) is not None),
                  key=lambda r: (tolerance(r), _farads(pend[r].value), r))
    dec = sorted((r for r, h in pend.items() if r not in tied and r not in chokes and r not in switching
                  and r not in waits and _decoupling_of(h, nets, assigned)
                  and (r in assigned or decoupling_pads(board, h, _decoupling_of(h, nets, assigned), nets)[1])),
                 key=lambda r: (_farads(pend[r].value), r))
    # F47: but after the capacitor of each converter's input, its hot loop (see `_hot_loops`)
    first = [r for r in first if r in pend]
    then = [r for r in then if r in pend and r not in first]
    order = chokes + first + switching + then + [r for r in tied + dec if r not in first and r not in then]
    rest = [r for r in pend if r not in order]
    placed_refs = anchors | set(order)
    placed_nets = {p.net for h in placed for p in h.pads if p.net}
    placed_nets |= {p.net for r in order for p in pend[r].pads if p.net}
    partners = {r: {x[2].split(":")[0] for x in _constraints_of(r, rules) if x[0] == "near"} | {waits.get(r)} - {None}
                for r in rest}
    while rest:
        def key(r):
            is_tied = bool(partners[r] & placed_refs)
            con = sum(1 for p in pend[r].pads if p.net and not is_ground(p.net) and p.net in placed_nets)
            return (is_tied, con, -len(r), r)
        r = max([r for r in rest if waits.get(r) not in rest] or rest, key=key)
        while (c := next((c for _, c, _, why in pend[r].homes            # F82: the capacitor of its RC first; F103: the
                          if why in ("filters", "zener", "series")       # Zener, its resistor and what is in series
                          and c in rest and waits.get(c) not in rest), None)) is not None:
            r = c
        order.append(r)
        rest.remove(r)
        placed_refs.add(r)
        placed_nets |= {p.net for p in pend[r].pads if p.net}
    return order


def _through(h: Footprint, pending: set[str], every: dict, nets: dict) -> dict:
    """F103: `nets`, those of what is placed, as the resistor of a Zener looks at them to choose its site. With the part
    in series still to be placed, its pad is alone in its net: it goes towards the net behind that part, as if that were
    a wire. Only where it goes: the pad keeps its own net, or it could step on the copper of the other. `every`: the nets
    with all the parts."""
    for p in h.pads:
        for x, _ in every.get(p.net, []):
            if x.ref in pending and any(ref == h.ref and why == "series" for _, ref, _, why in x.homes):
                return {**nets, p.net: nets.get(next(q.net for q in x.pads if q.net != p.net), [])}
    return nets


def _converter_inputs(h: Footprint, nets: dict) -> list[tuple[Footprint, Pad]]:
    """F47: the input of each converter whose switch node inductor `h` is on: the power_in pin of its IC nearest the
    switch pin, off the inductor's nets (VIN of a buck, PVDD of a PMIC, VDD of a SoC's DC/DC, VBAT of a radio)."""
    own = {p.net for p in h.pads}
    out = []
    for p in h.pads:
        if (sw := switch_pin(h, p, nets)) is None:
            continue
        ic, q = sw
        ins = [x for x in ic.pads if x.pin_type == "power_in" and x.net and not is_ground(x.net) and x.net not in own]
        if ins:
            pin = min(ins, key=lambda x: math.dist((x.x, x.y), (q.x, q.y)))
            if (ic, pin) not in out:
                out.append((ic, pin))
    return out


def _hot_loops(board: Board, pend: dict, assigned: dict,
               rules: dict | None = None) -> dict[str, tuple[str, str, tuple[str, str] | None]]:
    """F47: the input capacitor of each converter whose inductor is placed in this run, bound to its input pin: it
    closes the hot loop, and goes before the inductor (`_order`). Going first, a buck's inductor took the room of its
    input capacitors, which went 8 and 14 mm away. Bulk if there is one (it supplies the switching current), from the
    converter's sheet first, the smallest: the input is often a rail with many more capacitors (a microcontroller's),
    and with all of them first the parts tied to its pins by a rule lost their sites; the 100 nF of the same pin may be
    another pin's (a GNSS chip's VCC on the same net).
    F49: one per converter, not per input pin: the two bucks of a PMIC share PVDD, and each has its own input
    capacitor, its ground pad at its own PVSS (nPM1300 reference: C2 at PVSS1, C3 at PVSS2); with one, the other buck's
    loop closed through the plane. Those tied to the pin go first (a rule, or a "near", F48), one that does not move
    serves the converter whose ground pad it has nearest, and each is bound to its converter's ground pad (`loop`;
    the one a "near" ties its ground pad to, if any). Of the rest, the one the schematic draws at the converter first
    (`schematic_owner`): of two 10 µF on a buck's input, it took the one of no clear owner, not the one drawn at the
    buck (a private board). Capacitor → (its pin, the inductor, (IC, ground pad))."""
    nets = board.nets()
    hs = board.by_ref()
    convs: dict[str, list[tuple[str, tuple[str, str] | None]]] = {}
    where: dict[str, tuple[Footprint, Pad]] = {}
    for r in sorted(pend):
        for ic, pin in _converter_inputs(pend[r], nets):
            key = f"{ic.ref}:{pin.number}"
            convs.setdefault(key, []).append((r, pend[r].loop))
            where[key] = (ic, pin)

    def ground(h: Footprint) -> Pad:
        return next(p for p in h.pads if is_ground(p.net))

    def at(loop) -> tuple[float, float]:
        q = next((q for q in hs[loop[0]].pads if q.number == loop[1]), None) if loop and loop[0] in hs else None
        return (q.x, q.y) if q is not None else (math.inf, math.inf)

    def tied_to(c: str, loop) -> bool:          # a "near" from its ground pad to that ground pad
        g = f"{c}:{ground(pend[c]).number}"
        k = f"{loop[0]}:{loop[1]}" if loop else None
        return k is not None and any(r.get("type") == "near" and {str(r.get("a")), str(r.get("b"))} == {g, k}
                                     for r in (rules or {}).get("constraints", []))

    out: dict[str, tuple[str, str, tuple[str, str] | None]] = {}
    for key, cs in convs.items():
        ic, pin = where[key]
        rest = list(cs)
        for c in sorted(c for c, v in assigned.items() if v == key and c not in pend and c in hs):
            if rest:
                g = ground(hs[c])
                rest.remove(min(rest, key=lambda t: math.dist(at(t[1]), (g.x, g.y))))
        caps = sorted(c for c, v in assigned.items() if v == key and c in pend and c not in out)
        caps += [h.ref for h in sorted((h for h in pend.values() if h.ref not in assigned and h.ref not in out
                                        and _decoupling_of(h, nets) == pin.net),
                                       key=lambda h: (not is_bulk(h), schematic_owner(board, h, pin.net, nets)[0] != ic.ref,
                                                      h.sheet_instance != ic.sheet_instance, _farads(h.value), h.ref))]
        for ind, loop in rest:
            if not caps:
                break
            mine = [c for c in caps if tied_to(c, loop)]
            free = [c for c in caps if not any(tied_to(c, l2) for _, l2 in rest if l2 != loop)]
            c = (mine or free or caps)[0]
            caps.remove(c)
            out[c] = (key, ind, loop)
    return out


SAME_GAP = 0.1             # mm: with less between their gaps to a pin, two capacitors are as near one as the other (F72)
LEAVE_TRIES = 4            # sites a part tries so as not to take a decoupling capacitor's (F53)
OUTPUT_REACH = 1.5         # mm: from a switch pin, the outputs of a converter whose inductor joins two of them (F52)


def _inside_ic(h: Footprint, hs: dict) -> str | None:
    """Inductor `h` of a converter whose output is a pin of its own IC: "two" if it joins two switch pins (F52: a
    buck-boost, a SIMO; the capacitors of its outputs go before it, and it outside them: its switch pins leave by a
    via), "own" if it goes from a switch pin back to an output pin of the IC (F55: `power_out`, not a tap; the DC/DC
    of a radio SoC into its DECD: it goes at its switch pin, and its output capacitor after it, against that pin,
    `_output_loops`). None otherwise."""
    if not (h.loop and h.switch_pads):
        return None
    if len(h.switch_pads) == len(h.pads):
        return "two"
    ic = hs.get(h.loop[0])
    rest = {p.net for p in h.pads if p.number not in h.switch_pads and p.net}
    return "own" if ic is not None and any(q.pin_type == "power_out" and q.net in rest and q.number not in ic.taps
                                           for q in ic.pads) else None


def _switched_outputs(board: Board, pend: dict, assigned: dict, hot: dict) -> dict[str, tuple[str, None, tuple]]:
    """F52: the capacitors of the outputs of a converter whose inductor joins two of its switch pins (a buck-boost, the
    SIMO of a LoRa radio: LXA and LXB). Its outputs are pins of the IC, the `power_out` ones next to the switch pins
    (OUTPUT_REACH: VDCC1 and VPAX1, not the regulators of its PA or its TCXO on other sides), and their capacitors
    close the switching loop: they go before the inductor, with the input one (`_order`), bound to their pin and to
    the converter (`loop`: they may cover its IC's pin exits, `_steps_on_exits`), and the inductor outside. On a
    private board, with the inductor first, at both its switch pins, it took the front of VPAX1 and its capacitor went
    2.9 mm away (the designer: 1.95); the radio's notes ask the inductor at least 1.5 mm from the chip, and its
    reference board has the capacitors against the pins and the inductor 4 mm out. One per output pin, as
    `_output_loops`. Capacitor → (pin, None, (IC, ground pad)): without the reservation of the inductor's site
    (`place`)."""
    nets = board.nets()
    hs = board.by_ref()
    out: dict[str, tuple[str, None, tuple]] = {}
    for r in sorted(pend):
        h = pend[r]
        if _inside_ic(h, hs) != "two" or h.loop[0] not in hs:
            continue
        ic = hs[h.loop[0]]
        sws = [q for q in ic.pads if q.net in {p.net for p in h.pads if p.number in h.switch_pads}]
        for pin in ic.pads:
            if pin.pin_type != "power_out" or not pin.net or is_ground(pin.net) or pin.number in ic.taps \
                    or pin in sws or min(math.dist((pin.x, pin.y), (q.x, q.y)) for q in sws) > OUTPUT_REACH:
                continue
            key = f"{ic.ref}:{pin.number}"
            if any(c not in pend and v == key for c, v in assigned.items()):
                continue
            caps = [c for c in pend.values() if c.ref not in hot and c.ref not in out
                    and _decoupling_of(c, nets, assigned) == pin.net
                    and (assigned.get(c.ref) == key
                         or (c.ref not in assigned and any(x.ref == ic.ref and q.number == pin.number
                                                           for x, q in decoupling_pads(board, c, pin.net, nets)[0])))]
            if caps:
                best = min(caps, key=lambda c: (c.ref not in assigned, not is_bulk(c),
                                                schematic_owner(board, c, pin.net, nets)[0] != ic.ref,
                                                c.sheet_instance != ic.sheet_instance, _farads(c.value), c.ref))
                out[best.ref] = (key, None, h.loop)
    return out


def _output_loops(board: Board, pend: dict, assigned: dict, hot: dict) -> dict[str, str]:
    """F49: the output capacitor of each converter whose inductor is placed in this run, bound to the inductor's output
    pad: it goes right after the inductor (`_order`), its ground pad to the converter's (`verify.loop_return`). Last,
    with the rest of the decoupling, the room between the inductor and the IC was taken and its ground ended 4.5 mm
    from PVSS1 (a private board; the nPM1300 reference has it in the corner, by VOUT1). Bulk, the one already tied to
    that pad first, then the one the schematic draws at the converter, then from the converter's sheet, the smallest;
    untied, only one the placer would send to that pad anyway (`decoupling_pads`). The smallest bulk on a buck's output
    was a microcontroller's 10 µF, of no clear owner, and bound to the inductor it was left covered at the buck; the
    schematic draws the 22 µF at the inductor (a private board).
    F55: an inductor that goes back to an output pin of its own IC (`_inside_ic`: "own", the DC/DC of a radio SoC
    into its DECD): bound to that pin, not to the inductor (Nordic's reference: against DECD and the ground pin next to
    it, the inductor right behind; at the inductor it went 2.1 mm from DECD). Capacitor → ("inductor:pad" or "IC:pin",
    the inductor)."""
    nets = board.nets()
    hs = board.by_ref()
    out: dict[str, tuple[str, str]] = {}
    for r in sorted(pend):
        h = pend[r]
        if not h.loop or not h.switch_pads:
            continue
        o = next((p for p in h.pads if p.number not in h.switch_pads), None)
        if o is None or not o.net:
            continue
        ic = hs.get(h.loop[0])
        at, num = r, o.number
        if _inside_ic(h, hs) == "own":
            q = next(q for q in ic.pads if q.pin_type == "power_out" and q.net == o.net and q.number not in ic.taps)
            at, num = ic.ref, q.number
        key = f"{at}:{num}"
        if any(c not in pend and v == key for c, v in assigned.items()):
            continue
        caps = [c for c in pend.values() if c.ref not in hot and c.ref not in out and is_bulk(c)
                and _decoupling_of(c, nets, assigned) == o.net
                and (assigned.get(c.ref) == key
                     or (c.ref not in assigned and any(x.ref == at and q.number == num
                                                       for x, q in decoupling_pads(board, c, o.net, nets)[0])))]
        if caps:
            best = min(caps, key=lambda c: (c.ref not in assigned,
                                            schematic_owner(board, c, o.net, nets)[0] not in (r, ic.ref if ic else None),
                                            ic is not None and c.sheet_instance != ic.sheet_instance,
                                            _farads(c.value), c.ref))
            out[best.ref] = (key, r)
    return out


def _leave_room(current: Board, ref: str, pend: dict, wanted: dict, placed: list, ob, interior, assigned: dict,
                served: set, restr, raster, claimed: dict, constraints) -> tuple | None:
    """F53: a part a rule ties to another one (not a decoupling capacitor), placed before the decoupling, leaves free
    the site each pending capacitor would take at its pin, if that pin is within DECOUPLING_RADIUS of what the rule
    names; unless it then finds no site, or breaks its rule where it would keep it. Its new site must not take that
    site from the capacitor either (its track crossing the capacitor's: it tries LEAVE_TRIES of them). Not for the
    capacitors of an IC its rule names: tied to that IC, it has as much right to its side (on another private board,
    pull resistors tied to pins of a microcontroller went off them, and its capacitors did not gain). On a private
    board the NTC "glued to the crystal" took the only gap in front of the radio's VPAX2, and its 2.2 µF went 2.7 mm
    away (the designer: 1.75, the NTC on the other side of the crystal). None: as before."""
    hs = current.by_ref()
    done = {h.ref for h in placed}
    near = [g.centroid for x in restr if x[0] == "near" and (g := _other_geom(current, x[2])) is not None]
    named = {x[2].split(":")[0] for x in restr if x[0] == "near"}
    nets = current.nets()
    sites, kept_for = [], []
    for (icr, num), caps in wanted.items():
        if icr in named:
            continue
        waiting = [c for c in caps if c != ref and c not in done and c in pend]
        q = next((q for q in hs[icr].pads if q.number == num), None) if waiting and icr in hs else None
        if q is None or not near or min(math.dist((q.x, q.y), (c.x, c.y)) for c in near) > DECOUPLING_RADIUS:
            continue
        s = _place_one(current, nets, pend[waiting[0]], ob, interior, assigned, served,
                       constraints(waiting[0], pend[waiting[0]], placed), raster, claimed=claimed)
        if s is not None:
            sites.append(s[0])
            kept_for.append(waiting[0])
    if not sites:
        return None
    free = _place_one(current, nets, pend[ref], ob, interior, assigned, served, restr, raster, claimed=claimed)
    if free is None or not any(s.body(0).intersects(free[0].body(0)) for s in sites):
        return free                                  # it takes none of their sites
    took = [(s, c) for s, c in zip(sites, kept_for) if s.body(0).intersects(free[0].body(0))]

    def harmless(t: Footprint) -> bool:        # with `t` placed, each capacitor still goes to its site
        cur = replace(current, footprints=[*current.footprints, t])
        o = ob.plus([t])
        for s, c in took:
            again = _place_one(cur, cur.nets(), pend[c], o, interior, assigned, served,
                               constraints(c, pend[c], [*placed, t]), raster, claimed=claimed)
            if again is None or not again[0].body(0).intersects(s.body(0)):
                return False
        return True

    tried: list[Footprint] = []
    for _ in range(LEAVE_TRIES):
        kept = _place_one(current, nets, pend[ref], ob.plus(sites + tried), interior, assigned, served, restr, raster,
                          claimed=claimed)
        if kept is None or (_near_failure(current, kept[0], restr) and not _near_failure(current, free[0], restr)):
            return free
        if harmless(kept[0]):
            return (kept[0], f"{kept[1]}; leaves room for {', '.join(c for _, c in took)}", *kept[2:])
        tried.append(kept[0])
    return free


# ------------------------------------------------------------------ obstacles (bodies and pin exits)

def _exit(p: Pad, h: Footprint):
    """The stretch in front of pin `p` of `h` its track leaves through."""
    tx, ty = _tip(p, h)
    ux, uy = tx - p.x, ty - p.y
    n = math.hypot(ux, uy) or 1.0
    return LineString([(tx, ty), (tx + ux / n * EXIT_MM, ty + uy / n * EXIT_MM)]).buffer(0.1)


class _Obstacles:
    def __init__(self, placed: list[Footprint], exempt: set[str]):
        self.bodies: list = []
        self.sides: list[set] = []
        self.refs: list[str] = []
        self.footprints: list[Footprint] = []
        self.not_box: list[bool] = []                    # its box is not its shape (`_fills_box`)
        self.exits: list[tuple[str, object, str]] = []   # (net, stretch, IC) in front of each IC pin
        self.net_ties = False                            # is there any? (F76)
        self._tree = self._not_box = None
        self._on: dict[str, np.ndarray] = {}
        for h in placed:
            self.include(h, is_exempt=h.ref in exempt)

    def plus(self, extra: list[Footprint]) -> "_Obstacles":
        """Copy with `extra` added (without recomputing what is already there)."""
        o = _Obstacles([], set())
        o.bodies, o.sides, o.refs, o.footprints = list(self.bodies), list(self.sides), list(self.refs), list(self.footprints)
        o.not_box, o.exits, o.net_ties = list(self.not_box), list(self.exits), self.net_ties
        for h in extra:
            o.include(h)
        return o

    def include(self, h: Footprint, is_exempt: bool = False):
        if _counts(h) and not is_exempt:
            self.net_ties |= h.net_tie
            for side, g in h.occupancy():          # THT: on the other side, only its pads
                self.bodies.append(g)
                self.sides.append({side})
                self.refs.append(h.ref)
                self.footprints.append(h)
                self.not_box.append(bool(frame(h.angle)) or not _fills_box(g, h._boxes))
        if len(h.pads) >= 3:
            if "exits" not in h._boxes:                  # kept in the part: the obstacles are built anew for each one
                # F101: a pin that goes nowhere has no track to leave room for (KiCad's net for it: "unconnected-…")
                h._boxes["exits"] = [(p.net, _exit(p, h), h.ref) for p in h.pads
                                     if p.net and not p.net.startswith("unconnected-") and p.copper
                                     and abs(p.width - p.height) > 1e-6]
            self.exits += h._boxes["exits"]
        self._tree = self._not_box = None
        self._on = {}

    @property
    def arrays(self):
        if self._tree is None:
            b = shapely.bounds(np.array(self.bodies, dtype=object)).reshape(-1, 4)
            self._tree = (b, STRtree([g for _, g, _ in self.exits]) if self.exits else None)
        return self._tree

    def on_side(self, side: str) -> np.ndarray:
        """The bodies on that side of the board, by index."""
        if side not in self._on:
            self._on[side] = np.array([i for i, c in enumerate(self.sides) if side in c], dtype=int)
        return self._on[side]

    @property
    def not_boxes(self) -> np.ndarray:
        """Which bodies are not their box, for `_filter`."""
        if self._not_box is None:
            self._not_box = np.array(self.not_box, dtype=bool)
        return self._not_box

    def pieces(self, i: int) -> list:
        """Convex pieces of body `i` for `_real_hits` (`_pieces`). Kept in the part, with its body: `place` builds the
        obstacles anew for each part it places, and making them again took 2.5 s of a board turned 45° (PRUEBA_INA)."""
        return _pieces(self.bodies[i], self.footprints[i]._boxes)


# ------------------------------------------------------------------ placing one part

def _score(board: Board, nets: dict, c: Footprint, obst: _Obstacles, pin: tuple | None, restr=(),
           raster=None, assigned: dict | None = None) -> float:
    """Cost of a part where it is: local routing of its connections + foreign pin exits it steps on + "near" + tracks
    it crosses leaving the side of an IC (F44)."""
    return _score_routes(board, nets, c, obst, pin, restr, raster, assigned)[0]


def _score_routes(board: Board, nets: dict, c: Footprint, obst: _Obstacles, pin: tuple | None, restr=(),
                  raster=None, assigned: dict | None = None) -> tuple[float, list[tuple]]:
    """→ (`_score`, [(name of each connection, mm in a straight line, mm of its local route or None)])."""
    objs, _ = _targets(board, c, nets, f"{pin[0]}:{pin[1]}" if pin else None)
    cost, _, meas = _evaluate(_window(board, c, objs, raster), c, objs) if objs else (0.0, "", {"routes": {}})
    cost += (EXIT_PENALTY * _steps_on_exits(c, obst) + _exact_constraint_penalty(board, c, restr)
             + CROSS_PENALTY * _crossings_of(board, nets, c, pin, assigned))
    pads = {p.number: p.polygon() for p in c.pads}
    return cost, [(o.name, pads[o.pad].distance(o.dest.polygon()), meas["routes"][o.name]) for o in objs]


def _crossings_of(board: Board, nets: dict, c: Footprint, pin: tuple | None, assigned: dict | None) -> int:
    """The tracks of part `c`, where it is, that cross others leaving an IC (F44)."""
    keys = [tuple(pin)] if pin else []
    return _crossings_at(_fan(board, c, nets, assigned or {}, keys), c, keys[0] if keys else None, keys)


# ------------------------------------------------------------------ the order of the tracks leaving a side (F44)

def _fan(board: Board, h: Footprint, nets: dict, assigned: dict, keys=()) -> list[tuple]:
    """F44: the tracks `h` would bring to the ICs, with those already leaving each of them → [(pad of `h`, pin key,
    its track with the target still to place (`verify.Track`), the tracks of that IC on other nets, whether `h` is a
    ferrite between two of its pins (F50: its longer track leaves by a via, `verify.via_pads`))]. On the net of the
    pins in `keys` (those a decoupling capacitor may serve), its pad goes only to them. `nets`: without `h`."""
    own = {tuple(k) for k in keys}
    sides: dict[str, dict] = {}
    tracks: dict[str, list] = {}
    through: dict[str, dict] = {}
    bridge: dict[str, bool] = {}
    out = []
    for q in h.pads:
        if not q.net or is_ground(q.net):
            continue
        members = [(u, p) for u, p in nets.get(q.net, []) if u.ref != h.ref and is_fanned(u)]
        if any((u.ref, p.number) in own for u, p in members):
            members = [(u, p) for u, p in members if (u.ref, p.number) in own]
        for u, p in members:
            if u.ref not in sides:
                sides[u.ref] = fan_pins(u)
                tracks[u.ref] = fan_tracks(u, nets, assigned, skip={h.ref})
                through[u.ref] = fan_through(u, nets, extra=h)
                bridge[u.ref] = is_bridge(h, u, nets, own_nets(u, nets))
            if p.number not in sides[u.ref]:
                continue
            n, a, cx, cy = sides[u.ref][p.number]
            mine = Track(n, p.number, q.net, a, 0.0, through[u.ref].get(q.net, False), f"{h.ref}:{q.number}", p.x, p.y,
                         cx, cy)               # tx, ty: the IC's centre, from which the target's angle is taken
            out.append((q.number, (u.ref, p.number), mine, [o for o in tracks[u.ref] if o.net != q.net], bridge[u.ref]))
    return out


def _crossing(m, t, x, y, o):
    """`verify.crossing` of track `m` (its target at angle `t`, at `x`, `y`: arrays of candidates) with track `o`."""
    if o.net == m.net or abs(wrap(m.a - o.a)) > FAN_NEIGHBOURS:
        return np.zeros(len(t), dtype=bool)
    if m.goes_on or o.goes_on:
        return out_of_order(m.a, t, o.a, o.t)
    return segments_cross(m.px, m.py, x, y, o.px, o.py, o.tx, o.ty)


def _crossings(fan: list[tuple], pos: dict, ip=None, keys=()) -> np.ndarray:
    """F44: per candidate, pairs of tracks that would cross leaving an IC (`verify.crossing`). `pos`: pad number →
    (x, y) arrays of the candidates; `ip`: per candidate, the index in `keys` of the pin a decoupling capacitor goes
    to."""
    n = len(next(iter(pos.values()))[0])
    out = np.zeros(n)
    mine = []
    gap: dict[str, dict] = {}           # F50: per IC, each pad of a ferrite between two of its pins → to the nearest one
    for pad, key, m, _, bridge in fan:
        if bridge:
            d = np.hypot(pos[pad][0] - m.px, pos[pad][1] - m.py)
            g = gap.setdefault(key[0], {})
            g[pad] = np.minimum(g[pad], d) if pad in g else d
    for pad, key, m, others, bridge in fan:
        x, y = pos[pad]
        t = np.degrees(np.arctan2(y - m.ty, x - m.tx))
        use = (np.hypot(x - m.px, y - m.py) <= FAN_RADIUS) & (np.abs(wrap(t - m.normal)) <= FAN_BEHIND)
        if bridge and len(g := gap[key[0]]) == 2:          # the longer track leaves by a via
            use = use & ~(g[pad] > next(v for k, v in g.items() if k != pad))
        if key in keys:
            use = use & (ip == keys.index(key)) if ip is not None else np.zeros(n, dtype=bool)
        for o in others:
            out += use & _crossing(m, t, x, y, o)
        mine.append((key, m, t, x, y, use))
    for i, (k1, m1, t1, x1, y1, u1) in enumerate(mine):     # its own pads, to two pins of one IC (an inductor between them)
        for k2, m2, t2, x2, y2, u2 in mine[i + 1:]:
            if k1[0] != k2[0] or m1.net == m2.net or abs(wrap(m1.a - m2.a)) > FAN_NEIGHBOURS:
                continue
            if m1.goes_on or m2.goes_on:
                out += u1 & u2 & out_of_order(m1.a, t1, m2.a, t2)
            else:
                out += u1 & u2 & segments_cross(m1.px, m1.py, x1, y1, m2.px, m2.py, x2, y2)
    return out


def _crossings_at(fan: list[tuple], c: Footprint, pin: tuple | None, keys=()) -> float:
    """`_crossings` of a part where it is (`pin`: the one it decouples)."""
    if not fan:
        return 0.0
    keys = [tuple(k) for k in keys]
    pos = {p.number: (np.array([p.x]), np.array([p.y])) for p in c.pads}
    ip = np.array([keys.index(tuple(pin))]) if pin is not None and tuple(pin) in keys else None
    return float(_crossings(fan, pos, ip, keys)[0])


def _place_one(board: Board, nets: dict, h: Footprint, *args, **kw) -> tuple[Footprint, str, str, tuple | None, float] | None:
    """The best site for `h` (`_best_site`); for a pair as one part (F64), in the better of its two orders. A part without
    a courtyard looks for it with more room around it than it is measured with (F89)."""
    h = h.with_room()
    found = [r for f in ((h, flipped(h)) if h.twins else (h,)) if (r := _best_site(board, nets, f, *args, **kw)) is not None]
    return min(found, key=lambda r: round(r[4], 6), default=None)


def _best_site(board: Board, nets: dict, h: Footprint, obst: _Obstacles, interior, assigned: dict,
               served: set, restr=(), raster=None, reserve: bool = False, unblocked: bool = False,
               claimed: dict | None = None) -> tuple[Footprint, str, str, tuple | None, float] | None:
    """`reserve` (F20): a decoupling capacitor may end up farther from its pin than DECOUPLING_RADIUS - 1. `unblocked`
    (F21): only a site where it is not blocked is valid, measured with everyone's assignment (the rail may be another
    capacitor). `claimed` (F33): pins pending capacitors are bound to."""
    power_net, pins, dests = _aims(board, nets, h, assigned, served, claimed)
    if not pins and not dests and not any(r[0] == "near" for r in restr):
        return None
    centres = [t for _, t in pins] or [q for lst in dests.values() for _, q in lst]
    for r in restr:                     # the part a "near" binds to is also a place to search
        if r[0] == "near":
            other = _other_geom(board, r[2])
            if other is not None:
                c = other.centroid
                centres.append((c.x, c.y))
    if not centres:                     # only rules and its partner is not placed yet: later
        return None
    hs = board.by_ref()
    ics = [hs[k[0]] for k, _ in pins if k[0] in hs]
    tied = [hs[r[2].split(":")[0]] for r in restr if r[0] == "near" and r[2].split(":")[0] in hs]
    rels = [rotations(board, h, nets, ics, tied)]
    if (plain := rotations(board, h, nets, ics, tied, line=False)) != rels[0]:
        rels.append(plain)              # M6: along its RF line first; if it does not fit there, like any other part
    # all radii at once (fine close by, coarse far away): room close by does not hide a better site farther away
    parts = [_candidates(centres, radius) for radius in RADII]
    for r in restr:                     # next to what a "near" demands, a fine grid: the gap is usually tight
        if r[0] == "near":
            other = _other_geom(board, r[2])
            if other is not None:
                parts.append(_fine_grid(other.bounds, margin=r[3] + 3.0, step=FINE_STEP))
    cand = _dedup(np.concatenate(parts))
    keys = [k for k, _ in pins]
    fan = _fan(board, h, nets, assigned, keys)          # F44
    for rel in ({g: h.move_to(0.0, 0.0, g) for g in r} for r in rels):
        rows = []
        for g, hr in rel.items():
            rows.append(_first_filter(h, hr, g, cand, obst, raster, pins, dests, power_net, board, restr, reserve, fan))
        every = [f for f in rows if f is not None]
        if not every:
            continue
        xs, ys, gs, cs, ip = (np.concatenate([f[k] for f in every]) for k in range(5))
        top = TOP_K * 3 if unblocked else TOP_K
        # stable sort, on the cost rounded to 1e-9: an exact tie goes to the candidate generated first. With
        # argpartition and quicksort, ties fell in an order that depends on the CPU (numpy sorts with AVX-512 where
        # there is one): on PRUEBA_INA the same placement scored 41.0, 41.5 or 41.8 depending on the machine
        seen, finalists = set(), []
        for i in itertools.islice(_cheapest(cs, every), top * 3):       # drop near-duplicates
            k = (round(xs[i] / 0.5), round(ys[i] / 0.5), int(gs[i]))
            if k not in seen:
                seen.add(k)
                finalists.append(i)
            if len(finalists) == top:
                break
        evaluated = []
        for i in finalists:
            c = h.move_to(float(xs[i]), float(ys[i]), float(gs[i]))
            pin = pins[ip[i]][0] if pins else None
            asg = f"{pin[0]}:{pin[1]}" if pin else None
            objs, reason = _targets(board, c, nets, asg, assigned if unblocked else None)
            cost, detail, meas = _evaluate(_window(board, c, objs, raster), c, objs) if objs else (0.0, "", None)
            if unblocked and meas and meas["blocked"]:
                continue
            cost += EXIT_PENALTY * _steps_on_exits(c, obst) + _exact_constraint_penalty(board, c, restr)   # pin access, rules
            cost += CROSS_PENALTY * _crossings_at(fan, c, pin, keys)                                        # F44
            evaluated.append((cost + cs[i] * 0.05, cost, i, c, reason, detail, pin))   # 0.05·quick = tie-break
        for _, cost, i, c, reason, detail, pin in sorted(evaluated, key=lambda e: round(e[0], 9)):
            if _valid(board, c, obst, interior, restr):
                if _near_failure(board, c, restr) and (f := _nearer(board, c, obst, interior, restr)) is not None:
                    asg = f"{pin[0]}:{pin[1]}" if pin else None         # F54
                    objs, why = _targets(board, f, nets, asg, assigned if unblocked else None)
                    fc, fd, fm = _evaluate(_window(board, f, objs, raster), f, objs) if objs else (0.0, "", None)
                    fc += EXIT_PENALTY * _steps_on_exits(f, obst) + _exact_constraint_penalty(board, f, restr) \
                        + CROSS_PENALTY * _crossings_at(fan, f, pin, keys)
                    if fc <= cost and not (unblocked and fm and fm["blocked"]):
                        return f, why, fd, pin, fc
                return c, reason, detail, pin, cost
    if any(r[0] == "tee" for r in restr):     # M7: no site where the choke leaves its line as a T: like any other part
        return _best_site(board, nets, h, obst, interior, assigned, served, [r for r in restr if r[0] != "tee"],
                          raster, reserve, unblocked, claimed)
    return None


def _cheapest(cost: np.ndarray, rows: list) -> Iterator[int]:
    """The candidates of `rows` (of `_first_filter`), by index in them one after the other, that pass every check, the
    cheapest first. `cost`: their quick cost, completed here for those looked at. What is left to add is never negative:
    one is sure to come next when it costs less, all included, than what the rest have already."""
    rough = np.round(cost, 9)
    order, start = np.argsort(rough, kind="stable"), np.cumsum([0] + [len(f[0]) for f in rows])
    n, size, ready = 0, FIRST_CHECKED, []
    while n < len(order) or ready:
        least = rough[order[n]] if n < len(order) else math.inf
        while ready and ready[0][0] < least:
            yield heapq.heappop(ready)[1]
        some = order[n:n + size]
        of = np.searchsorted(start, some, side="right") - 1
        for k in np.unique(of):
            i = some[of == k]
            cost[i] += rows[k][-1](i - start[k])
        some = some[np.isfinite(cost[some])]
        for c, i in zip(np.round(cost[some], 9).tolist(), some.tolist()):
            heapq.heappush(ready, (c, i))
        n, size = n + size, size * 4


def _aims(board: Board, nets: dict, h: Footprint, assigned: dict, served: set,
          claimed: dict | None = None) -> tuple[str | None, list, dict]:
    """→ (the net `h` decouples, None if it is a normal passive; the pins it may go to; where its other pads pull)."""
    power_net = _decoupling_of(h, nets, assigned)
    pins = _target_pins(board, nets, h, power_net, assigned, served, claimed) if power_net else []
    if power_net and not pins:          # capacitor without an IC pin on its net (e.g. an input one): a normal passive
        power_net = None
    dests = _destinations(nets, h, power_net)
    if power_net and pins:          # F49: the ground pad of a converter's capacitor, to the converter's ground pad
        rets = {(r[0].ref, r[1].number, r[1].x, r[1].y, r[2])
                if (r := loop_return(board, h, f"{k[0]}:{k[1]}", bound=True)) is not None else None for k, _ in pins}
        if len(rets) == 1 and (ret := next(iter(rets))) is not None:
            gp = next(p for p in h.pads if is_ground(p.net))
            dests = {**dests, gp.number: [(WEIGHT["return" if ret[4] == "input" else "return_out"], (ret[2], ret[3]))]}
    return power_net, pins, dests


def _big_nearer(board: Board, assigned: dict, rotate: set) -> list[tuple[str, str, str]]:
    """F72: the input pins of converters with their bulk capacitor nearer than their small one, both placed in this run
    → [(pin, the bulk one, the small one)]. The bulk one goes first (`_hot_loops`) and took the site at the pin; on
    finished boards the small one, that serves the fastest edges, has it, with the bulk one right behind: at 10 input
    pins of converters out of 11 (and at 53 of the 76 power pins with both kinds)."""
    hs, at = board.by_ref(), {}
    for h in board.footprints:
        r, _, n = assigned.get(h.ref, "").partition(":")
        if h.ref in rotate and r in hs and _is_capacitor(h) and any(n == i for i, _, _ in hs[r].returns):
            at.setdefault((r, n), []).append((pin_gap(h, hs[r], n), h.ref, is_bulk(h)))
    out = []
    for (r, n), caps in sorted(at.items()):
        small, bulk = (min((c for c in caps if c[2] is b), default=None) for b in (False, True))
        if small and bulk and bulk[0] < small[0] - SAME_GAP:
            out.append((f"{r}:{n}", bulk[1], small[1]))
    return out


def pin_gap(h: Footprint, ic: Footprint, n: str) -> float:
    """mm between the copper of `h` and that of pin `n` of `ic`, on its net."""
    return min((p.polygon().distance(q.polygon()) for q in ic.pads if q.number == n for p in h.pads if p.net == q.net),
               default=math.inf)


def _the_other_way_round(board: Board, footprints: list[Footprint], i: int, assigned: dict, rotate: set, raster,
                         interior, exempt, served, restr_of):
    """F33: a capacitor left blocked towards another one of its same pin (its rail), with no other site: both placed
    again the other way round, the other one first (BY1515: C5, 1 µF, took the site at U2:8 that only fits rotated 90°,
    and C4, sharing the pin, ended up on the side of its ground pad). Taken only if neither ends up blocked.
    `raster` comes without footprints[i] and is left that way when nothing changes. → (index of the other, its
    placement, the placement of footprints[i]) or None."""
    h = footprints[i]
    pin = assigned.get(h.ref)
    for k, m in enumerate(footprints):
        if k == i or m.ref not in rotate or pin is None or assigned.get(m.ref) != pin:
            continue
        rest = [x for j, x in enumerate(footprints) if j not in (i, k)]
        raster.lift(m)
        current = replace(board, footprints=rest)
        rm = _place_one(current, current.nets(), m, _Obstacles(rest, exempt), interior, assigned, served,
                        restr_of(m.ref, m, rest), raster, unblocked=True)
        if rm is not None:
            raster.put(rm[0])
            current = replace(board, footprints=rest + [rm[0]])
            rh = _place_one(current, current.nets(), h, _Obstacles(current.footprints, exempt), interior, assigned,
                            served, restr_of(h.ref, h, current.footprints), raster, unblocked=True)
            if rh is not None:
                raster.put(rh[0])
                for again in (False, True):     # the first one was placed without its rail: once more, with it there
                    if again:
                        raster.lift(rm[0])
                        current = replace(board, footprints=rest + [rh[0]])
                        r2 = _place_one(current, current.nets(), m, _Obstacles(current.footprints, exempt), interior,
                                        assigned, served, restr_of(m.ref, m, current.footprints), raster, unblocked=True)
                        raster.put(r2[0] if r2 is not None else rm[0])
                        if r2 is None:
                            break
                        rm = r2
                    both = replace(board, footprints=rest + [rm[0], rh[0]])
                    if not any(d["blocked"] for d in decoupling(both, assigned, raster) if d["ref"] in (h.ref, m.ref)):
                        return k, rm, rh
                raster.lift(rh[0])
            raster.lift(rm[0])
        raster.put(m)
    return None


def _as_reserve(pins: list, h: Footprint, pin: tuple[str, str]) -> str:
    """Why `h` is where it is: as a reserve (F20) of one of `pins`, those of `_target_pins`."""
    d = min(math.dist((h.x, h.y), t) for _, t in pins)                    # like the filter: the centre, to the tip
    return (f"decoupling of {', '.join(f'{k[0]}:{k[1]}' for k, _ in pins)}: does not fit at ≤ "
            f"{DECOUPLING_RADIUS - 1:g} mm (centre to pin tip); as a reserve, {d:.1f} mm from {pin[0]}:{pin[1]}")


def _pin_distance(board: Board, keys: list[tuple[str, str]], h: Footprint) -> float:
    """From the centre of `h` to the nearest of those pins (pad centres, as `measure` counts decoupling)."""
    hs = board.by_ref()
    return min((math.dist((q.x, q.y), (h.x, h.y)) for r, n in keys if r in hs for q in hs[r].pads if q.number == n),
               default=math.inf)


def _target_pins(board, nets, h, net, assigned, served,
                 claimed: dict | None = None) -> list[tuple[tuple[str, str], tuple[float, float]]]:
    """Power pins this capacitor may go to: the assigned one, or those that do not have their own yet. F33: "their own"
    of its kind, bulk or small (PRUEBA_INA: C2, 100 nF, took U2:8 first and the three 1 µF shared U1:8 and U3:8),
    and a bulk one leaves the pins another pending capacitor is bound to."""
    if h.ref in assigned:
        r, n = assigned[h.ref].split(":", 1)
        ic = board.by_ref().get(r)
        pin = next((p for p in ic.pads if p.number == n), None) if ic else None
        return [((r, n), _tip(pin, ic))] if pin else []
    # F19: those of its sheet; bulk ones, to their schematic owner or to the sources (bucks with their inductor
    # included); small ones, to the ICs that consume. See verify.decoupling_pads
    akin, pins = decoupling_pads(board, h, net, nets)
    thick, hs = is_bulk(h), board.by_ref()
    served = served & {tuple(v.split(":", 1)) for r, v in assigned.items() if r in hs and is_bulk(hs[r]) == thick}
    if claimed and thick:
        served = served | {k for k, refs in claimed.items() if refs - {h.ref} and h.ref not in refs}
    free = [(hh, p) for hh, p in akin if (hh.ref, p.number) not in served]
    feeds = [(hh, p) for hh, p in pins if rf_choke(hh, nets) is not None]
    if thick and claimed:           # M5: the RF chokes it claims (see `place`), while one of them has no bulk one
        free = [(hh, p) for hh, p in feeds if h.ref in claimed.get((hh.ref, p.number), ())
                and (hh.ref, p.number) not in served] or free
    if not thick and not free and feeds:
        # M5: with every consumer served, a small one goes on the ladder of the least loaded choke (68 pF, 1.2 nF…),
        # not to the regulator (4ch-RF-FE: C39, 1.2 nF, went 55 mm away to U1:3).
        # M9: unless the regulator is the very IC the choke feeds (LR2012: VR_PA feeds L302 into its own RFO): its
        # output is a stop on the ladder too, after the choke (Semtech: 47 pF at the choke, 1 nF at pin 1)
        own = {rf_choke(hh, nets)[0].ref for hh, _ in feeds}
        stops = feeds + [(hh, p) for hh, p in pins if hh.ref in own and p.pin_type == "power_out"]
        load = {(hh.ref, p.number): 0 for hh, p in stops}
        for r, v in assigned.items():
            k = tuple(v.split(":", 1))
            if k in load and r in hs and not is_bulk(hs[r]):
                load[k] += 1
        least = min(load.values())
        free = [(hh, p) for hh, p in stops if load[(hh.ref, p.number)] == least]
        free = [x for x in free if x in feeds] or free
    if not free:
        free = [(hh, p) for hh, p in pins if (hh.ref, p.number) not in served]
        if thick:       # F104: with the sources taken, one of doubtful owner goes to one of the two, not to any load
            two = schematic_owner(board, h, net, nets)[1]
            free = [(hh, p) for hh, p in free if hh.ref in two] or free
    # F38: on its own side first. On the other side it can sit right under the pin, and the via is not counted
    # (4ch-RF-FE: C38 and C44, on top, went to the IC underneath and left theirs without a capacitor)
    pool = free or akin
    mine = [(hh, p) for hh, p in pool if _sides(h) & _sides(hh)]
    return [((hh.ref, p.number), _tip(p, hh)) for hh, p in (mine or pool)]


def _stretches_fb(nets, before: Footprint, after: Footprint) -> bool:
    """F8: in `conservative`, a change that takes a pad away from its FB pin does not count as an improvement (the
    feedback node is high impedance: the other side is shortened, not that one)."""
    for pa, pd in zip(before.pads, after.pads):
        fb = fb_pin(pa.net, nets) if pa.net else None
        if fb is not None and fb[0].ref != before.ref:
            q = (fb[1].x, fb[1].y)
            if math.dist((pd.x, pd.y), q) > math.dist((pa.x, pa.y), q) + FB_STRETCH:
                return True
    return False


def _node_saves(nets, before: Footprint, after: Footprint) -> float:
    """F77: mm of track that the weak node of a resistor saves with it at `after` (inf if it is on none). Each of its
    resistors pulls to the pin on its own, but the track goes from one to the next: in `conservative`, one of two side
    by side moved 4.6 mm nearer the pin on a private board, and the node was as long as before. F82: the resistor of an
    RC, likewise. F87: and that of a branch, that is as well halfway along its line as at the end. F103: and the one
    that feeds a Zener."""
    for n, _, _, why in before.homes:
        if why in ("reads", "filters", "branch", "zener"):
            a, c = (next(p for p in h.pads if p.number == n) for h in (before, after))
            rest = [(q.x, q.y) for x, q in nets.get(a.net, []) if x.ref != before.ref and x.ref[:2] != "TP"]
            return _mst(rest + [(a.x, a.y)]) - _mst(rest + [(c.x, c.y)])
    return math.inf


def _destinations(nets, h, power_net) -> dict[str, list[tuple[float, tuple[float, float]]]]:
    out = {}
    rf = rf_choke(h, nets)
    ff = filter_feed(h, nets)
    for p in h.pads:
        if not p.net or is_ground(p.net) or p.net == power_net:
            continue
        if rf is not None:          # M5: the choke next to the pin it feeds; the rail (its far regulator) does not pull
            if p.number != rf[2].number:
                out[p.number] = [(WEIGHT["fb"], (rf[1].x, rf[1].y))]
            continue
        if ff is not None:          # F51: a supply's ferrite by the pin it feeds and its capacitors, which keep the front
            if p.number == ff[2].number:    # of the pin (as a capacitor to its pin: with "fb" it took the 1 nF's place
                out[p.number] = [(WEIGHT["pin"], (q.x, q.y)) for hh, q in nets.get(p.net, []) if hh.ref != h.ref]
            continue                        # on a private board); the rail does not pull (it is far, as for a choke)
        sw = switch_pin(h, p, nets)
        if sw is not None:                                            # F47: the switch pad, to its pin
            out[p.number] = [(WEIGHT["fb"], (sw[1].x, sw[1].y))]
            continue
        fb = fb_pin(p.net, nets)
        if fb is not None and fb[0].ref != h.ref:                     # F8: to its FB pin, with a high weight
            out[p.number] = [(WEIGHT["fb"], (fb[1].x, fb[1].y))]
            continue
        gp = gate_pin(h, p, nets)
        if gp is not None:                                            # F24: to its gate (or base), with the same weight
            out[p.number] = [(WEIGHT["fb"], (gp[1].x, gp[1].y))]
            continue
        if (at := home_pin(h, p, nets)) is not None:                  # F75: to the pin it belongs to, likewise
            to = [q for x, q in nets[p.net] if x.ref == at[0].ref] if at[2] == "protects" else [at[1]]      # F79
            out[p.number] = [(WEIGHT["fb"], (q.x, q.y)) for q in to]
            continue
        pts = [(q.x, q.y) for _, q in nets.get(p.net, [])]
        if pts:
            w = WEIGHT["power"] if _is_power_net(p.net, nets) else WEIGHT["signal"]
            out[p.number] = [(w, q) for q in pts]
    return out


def _candidates(centres, radius) -> np.ndarray:
    pts = []
    step = STEP * radius / RADII[0]                     # 0.25 mm at 4 mm, 0.5 at 8, 1 at 16: always 33 × 33
    grid = np.arange(-radius, radius + 1e-9, step)
    gx, gy = np.meshgrid(grid, grid)
    for cx, cy in {(round(x), round(y)) for x, y in centres}:          # centres at 1 mm, without repeats
        cx, cy = next((x, y) for x, y in centres if (round(x), round(y)) == (cx, cy))
        pts.append(np.stack([(gx + cx).ravel(), (gy + cy).ravel()], axis=1))
    return _dedup(np.round(np.concatenate(pts) / step) * step)          # on a global grid, as in KiCad


def _fine_grid(b, margin: float, step: float) -> np.ndarray:
    """Global grid of `step` over box `b` grown by `margin` (for parts with a tight "near")."""
    xs = np.arange(math.floor((b[0] - margin) / step), math.ceil((b[2] + margin) / step) + 1) * step
    ys = np.arange(math.floor((b[1] - margin) / step), math.ceil((b[3] + margin) / step) + 1) * step
    gx, gy = np.meshgrid(xs, ys)
    return np.stack([gx.ravel(), gy.ravel()], axis=1)


def _dedup(c: np.ndarray) -> np.ndarray:
    """Drops points repeated to 1 µm with an integer key (much faster than np.unique by rows)."""
    k = np.round(c * 1000).astype(np.int64)
    key = k[:, 0] * 4_000_000_000 + k[:, 1]
    _, idx = np.unique(key, return_index=True)
    return c[idx]                     # in key order, like the np.unique by rows from before


def at_its_pad(a: Footprint, b: Footprint, restr) -> bool:
    """F76: whether a "near" between pads puts a net tie at a pad of the other part: with a courtyard between them it
    could not get there. Between parts it is measured from courtyard to courtyard, and the net tie stays outside."""
    return (a.net_tie or b.net_tie) and any(r[0] == "near" and ":" in r[1] and ":" in r[2]
                                            and r[2].split(":")[0] == b.ref for r in restr)


def _filter(*args, **kw):
    """The candidates that pass every quick check, as those of `_first_filter`."""
    if (f := _first_filter(*args, **kw)) is None:
        return None
    X, Y, G, cost, ip, rest = f
    cost = cost + rest(np.arange(len(X)))
    ok = np.isfinite(cost)
    return tuple(v[ok] for v in (X, Y, G, cost, ip)) if ok.any() else None


def _first_filter(h, hr, g, cand, obst, raster, pins, dests, power_net, board=None, restr=(), reserve=False, fan=()):
    """Candidates `cand` of `h` turned `g` (`hr`, at the origin) that pass the quickest checks → (x, y, turn, quick cost,
    which of `pins`; and the rest: a function from some of them, by index, to what is left to add to their cost, inf if
    they do not pass the other checks). That is what takes longest, and only the cheapest are wanted (F81). A
    part turned off the 90° steps fills about half of its box: against the edge, a barrier or a keepout area it is
    measured with its box along its own axes (`_own_box`), and against an "outside" zone with its convex hull, or it
    would lose the sites next to a rounded corner or a diagonal side (an antenna keepout, a chamfer). Upright, its box
    is its shape. A "zone" is a rectangle: a shape fits in it when its box does, whatever the angle."""
    body = hr.body()
    x0, y0, x1, y1 = body.bounds
    tilted = bool(frame(g))
    copper = None                                            # copper of its pads, when needed
    X, Y = cand[:, 0], cand[:, 1]
    bx0, by0, bx1, by1 = X + x0, Y + y0, X + x1, Y + y1
    ok = np.ones(len(X), dtype=bool)
    if power_net and pins and not reserve:   # a decoupling capacitor, within the radius of its pin (otherwise it is not one: C55 of a private board)
        d = np.min(np.stack([np.hypot(X - tx, Y - ty) for _, (tx, ty) in pins], axis=1), axis=1)
        ok &= d <= DECOUPLING_RADIUS - 1.0
    inside = raster is not None and raster.edge is not None and board is not None and board.outline is not None \
        and hr.courtyard is not None
    if inside and not tilted:                # its courtyard goes inside the board: first, out with what is not even in its
        qx0, qy0, qx1, qy1 = hr.courtyard.bounds                              # box (F81: three of every four sites)
        zx0, zy0, zx1, zy1 = board.outline.bounds
        ok &= (X + qx0 >= zx0) & (Y + qy0 >= zy0) & (X + qx1 <= zx1) & (Y + qy1 <= zy1)
    b, _ = obst.arrays
    tied = {o.ref: o for o in obst.footprints if at_its_pad(hr, o, restr)} if hr.net_tie or obst.net_ties else {}
    for o in tied.values():              # F76: only by their copper
        for mine, theirs in tie_shapes(hr, o):
            ok &= ~_overlap_sat(_piece(mine), _piece(theirs), X, Y)
    bodies = []                          # what is left for the end: (shape on a side, which obstacles, their boxes)
    for side, geom in hr.occupancy():    # its body; a through-hole part, on the other side only its pads (F2), as the
        use = obst.on_side(side)                        # exact check: with its body, a header threw out the sites over
        if tied:                                                       # parts on the other side
            use = np.array([i for i in use if obst.refs[i] not in tied], dtype=int)
        if not len(use) or not ok.any():
            continue
        ob = b[use]
        gx0, gy0, gx1, gy1 = geom.bounds
        ax0, ay0, ax1, ay1 = X + gx0, Y + gy0, X + gx1, Y + gy1
        i = np.flatnonzero(ok)
        near = np.flatnonzero((ob[:, 0] < ax1[i].max()) & (ob[:, 2] > ax0[i].min())
                              & (ob[:, 1] < ay1[i].max()) & (ob[:, 3] > ay0[i].min()))
        use, ob = use[near], ob[near]                        # those some candidate can touch
        real = np.ones(len(use), dtype=bool) if tilted or not _fills_box(geom, hr._boxes) else obst.not_boxes[use]
        if not real.all():                                   # the box is the shape: the box is enough
            i = np.flatnonzero(ok)
            ok[i] = ~_boxes_hit(geom.bounds, X[i], Y[i], ob[~real]).any(axis=1)
        if real.any():                                       # the rest by their shapes, where the boxes left a site
            bodies.append((geom, use[real], ob[real]))
    if raster is not None and raster.edge is not None and ok.any():        # edge (F9): pads with the raster...
        copper = _copper(hr)
        i = np.flatnonzero(ok)
        if tilted:
            ok[i] = raster.inside_points(X[i], Y[i], _samples(copper, g))
        else:
            cx0, cy0, cx1, cy1 = copper.bounds
            ok[i] = raster.inside(X[i] + cx0, Y[i] + cy0, X[i] + cx1, Y[i] + cy1)
        if inside and ok.any():                                           # ...and the courtyard inside the board
            i = np.flatnonzero(ok)
            if tilted:
                shapely.prepare(board.outline)
                ok[i] = shapely.contains(board.outline, _at(hr.courtyard, g, X[i], Y[i]))
            else:
                ok[i] = raster.tiles(board.outline).contains(X[i] + qx0, Y[i] + qy0, X[i] + qx1, Y[i] + qy1)
    for r in restr:                                          # zone = obligation; outside = prohibition
        if r[0] == "zone":
            zx0, zy0, zx1, zy1 = r[1]
            ok &= (bx0 >= zx0) & (by0 >= zy0) & (bx1 <= zx1) & (by1 <= zy1)
        elif r[0] == "outside" and board is not None:
            zone = outside_zone(board, r[1])
            if not tilted:
                zx0, zy0, zx1, zy1 = zone.bounds                             # box of the zone (exact at the end)
                ok &= ~((bx0 < zx1) & (bx1 > zx0) & (by0 < zy1) & (by1 > zy0))
            elif ok.any():                                   # its hull against the convex pieces of the zone
                i = np.flatnonzero(ok)
                mine, hit = _piece(body), np.zeros(len(i), dtype=bool)
                for p in getattr(zone, "geoms", [zone]):
                    hit |= _overlap_sat(mine, _piece(p), X[i], Y[i])
                ok[i] = ~hit
    if not ok.any():
        return None
    X, Y = X[ok], Y[ok]

    def rest(i: np.ndarray) -> np.ndarray:
        more = np.where(_second_filter(h, hr, g, X[i], Y[i], obst, bodies, raster, restr), 0.0, np.inf)
        k = np.flatnonzero(more == 0.0)
        if fan and len(k):                                   # F44: tracks crossed leaving the side of an IC
            x, y = X[i[k]], Y[i[k]]
            more[k] = CROSS_PENALTY * _crossings(fan, {p.number: (x + p.x, y + p.y) for p in hr.pads},
                                                 ip[i[k]] if pins else None, [n for n, _ in pins])
        return more
    cost = np.zeros(len(X))
    for r in restr:                                          # near = cost (with boxes: approximate)
        if r[0] != "near" or board is None:
            continue
        other = _other_geom(board, r[2])
        if other is None:
            continue
        mx0, my0, mx1, my1 = _own_geom(hr, r[1]).bounds
        ox0, oy0, ox1, oy1 = other.bounds
        dx = np.maximum.reduce([ox0 - (X + mx1), (X + mx0) - ox1, np.zeros(len(X))])
        dy = np.maximum.reduce([oy0 - (Y + my1), (Y + my0) - oy1, np.zeros(len(X))])
        cost += CONSTRAINT_PENALTY * np.maximum(0.0, np.hypot(dx, dy) - r[3])
    for r in restr:                                          # separate = cost (F57; the boxes of its pads: approximate)
        if r[0] != "separate":
            continue
        short = np.zeros(len(X))
        shapely.prepare(r[2])
        for x0, y0, x1, y1 in (p.polygon().bounds for p in hr.pads if p.copper and p.number in r[1]):
            shapes = shapely.box(X + x0, Y + y0, X + x1, Y + y1)
            i = np.flatnonzero(shapely.dwithin(r[2], shapes, r[3]))
            short[i] = np.maximum(short[i], r[3] - shapely.distance(shapes[i], r[2]))
        cost += CONSTRAINT_PENALTY * short
    ip = np.zeros(len(X), dtype=int)
    for p in hr.pads:
        px, py = X + p.x, Y + p.y
        if power_net and p.net == power_net and pins:
            d = np.stack([np.hypot(px - tx, py - ty) for _, (tx, ty) in pins], axis=1)
            ip = d.argmin(axis=1)
            cost += WEIGHT["pin"] * d.min(axis=1)
        lst = dests.get(p.number)
        if lst:
            d = np.min(np.stack([np.hypot(px - tx, py - ty) for _, (tx, ty) in lst], axis=1), axis=1)
            cost += lst[0][0] * d
    return X, Y, np.full(len(X), g, dtype=float), cost, ip, rest


def _boxes_hit(b, X, Y, o) -> np.ndarray:
    """Candidates × obstacles `o`: box `b` at each (X, Y) overlaps theirs by TOUCH_MM or more (courtyards that just touch
    overlapped by 1e-14 mm in floating point, and were thrown out)."""
    e, (x0, y0, x1, y1) = TOUCH_MM, b
    x, at_x = np.unique(X, return_inverse=True)              # (F81: they are on a grid: each column and row, once)
    y, at_y = np.unique(Y, return_inverse=True)
    in_x = (x[:, None] + x0 < o[None, :, 2] - e) & (x[:, None] + x1 > o[None, :, 0] + e)
    in_y = (y[:, None] + y0 < o[None, :, 3] - e) & (y[:, None] + y1 > o[None, :, 1] + e)
    return in_x[at_x] & in_y[at_y]


def _second_filter(h, hr, g, X, Y, obst, bodies, raster, restr) -> np.ndarray:
    """Which of the sites (X, Y) of `h`, turned `g` (`hr`), pass the checks that `_first_filter` leaves for the end: the
    `bodies` of what does not fill its box (its body on a side, which obstacles, their boxes), barriers, keepout areas,
    the copper there and the T of an RF choke."""
    ok, tilted, copper = np.ones(len(X), dtype=bool), bool(frame(g)), None
    for geom, use, boxes in bodies:
        i = np.flatnonzero(ok)
        if len(i):
            hit = _boxes_hit(geom.bounds, X[i], Y[i], boxes)
            ok[i[_real_hits(hit, hr, X[i], Y[i], obst, use, np.ones(len(i), bool), geom)]] = False
    for r in restr:
        if r[0] == "forbidden" and ok.any():               # barrier: box of the pads (exact at the end)
            copper = copper if copper is not None else _copper(hr)
            px0, py0, px1, py1 = copper.bounds
            i = np.flatnonzero(ok)
            shapes = _at(copper, g, X[i], Y[i]) if tilted else \
                shapely.box(X[i] + px0, Y[i] + py0, X[i] + px1, Y[i] + py1)
            shapely.prepare(r[1])
            ok[i] = ~shapely.intersects(r[1], shapes)
        elif r[0] == "centers" and ok.any():                 # barrier with planes: pad centres (F23, exact)
            i = np.flatnonzero(ok)
            ok[i] = free_centers(r[1], hr, X[i], Y[i])
        elif r[0] == "keepout" and ok.any():                 # KiCad keepout area: box of what cannot go in
            for _, geo in r[1].parts(hr):
                i = np.flatnonzero(ok)
                if not len(i):
                    break
                if not tilted:
                    gx0, gy0, gx1, gy1 = geo.bounds
                    tiles = raster.tiles(r[1].polygon) if raster is not None else Tiles(r[1].polygon)
                    ok[i] = ~tiles.enters(X[i] + gx0, Y[i] + gy0, X[i] + gx1, Y[i] + gy1, AREA_MIN_MM2)
                    continue
                shapes = _at(geo, g, X[i], Y[i])
                shapely.prepare(r[1].polygon)
                cut = shapely.intersects(r[1].polygon, shapes)
                ok[i[cut]] = shapely.area(shapely.intersection(r[1].polygon, shapes[cut])) <= AREA_MIN_MM2
        elif r[0] == "via" and ok.any():                     # vias and tracks: the pads against foreign copper
            i = np.flatnonzero(ok)
            ok[i] = r[1].free_at(hr, h.ref, X[i], Y[i])
        elif r[0] == "tee" and ok.any():                     # M7: an RF choke, the cold pad away from its line
            i = np.flatnonzero(ok)
            ok[i] = tee_margin(hr, r[2], r[1], X[i], Y[i]) >= 0.0
    return ok


def _real_hits(hit: np.ndarray, hr: Footprint, X, Y, obst: _Obstacles, use: list[int], ok, body=None) -> np.ndarray:
    """Which candidates still `ok` overlap, with the shapes, an obstacle `use[j]` whose box they overlap (`hit`,
    candidate × obstacle). A part turned 45° fills half of its box: its corners are empty, and they are just where the
    decoupling capacitors of its sides go (with the boxes, they ended up beyond the corners of the box, 1.6 mm from
    their pins instead of 0.65). With separating axes, in numpy: two convex shapes do not overlap if, along the normal
    of a side of one of them, their projections do not overlap. A body (courtyard ∪ pads) is measured in convex pieces
    (`_pieces`): whole if it is convex, cut where it has notches; each through-hole pad on the other side, on its own
    (F2). Upright, the same with every body that does not fill its box (`_fills_box`): a round test point, the stepped
    courtyard of a SOT-23, the pads of a header on the other side. With shapely, pair by pair, a board turned 45° took
    12 times longer to place (BY1515: 168 of 199 s); obstacle by obstacle, still 70% longer than upright (PRUEBA_INA: 56
    s instead of 33). Now all pairs at once (`_sat_pairs`), and a candidate is out at its first clash: half of the pairs
    of a dense board clash, and most of them are sure without measuring every side of the obstacle."""
    blocked = np.zeros(len(X), dtype=bool)
    rows = np.flatnonzero(ok)
    pi, jj = np.nonzero(hit[rows])
    if not len(pi):
        return blocked
    ii = rows[pi]
    body = hr.body() if body is None else body               # or what it takes up on the other side
    bx0, by0, bx1, by1 = body.bounds
    js = np.flatnonzero(np.bincount(jj, minlength=len(use)))   # the obstacles involved, and that of each pair
    at = np.zeros(len(use), dtype=int)
    at[js] = np.arange(len(js))
    at = at[jj]
    lists = [obst.pieces(use[j]) for j in js]
    flat = [p for ps in lists for p in ps]
    if not flat:
        return blocked
    count = np.array([len(ps) for ps in lists])
    first = np.cumsum(count) - count
    # each pair with its piece (k): with an obstacle in one piece, that piece (its box is the obstacle's: `hit`); in a
    # few (a concave body cut), each of them, all obstacles at once; in more, those within reach, looked for by their
    # left sides (`pieces` sorts them by it): trying them all, the 38 pads of a header multiplied its pairs by 38, and
    # 1 in 80 was near. Either way, only the pieces whose box it overlaps
    one = count[at] == 1
    ks, rs = [first[at[one]]], [ii[one]]
    box = np.array([p.box for p in flat])
    few = (count[at] > 1) & (count[at] <= FEW_PIECES)
    n = count[at[few]]
    q = np.repeat(ii[few], n)
    km = np.repeat(first[at[few]] - (np.cumsum(n) - n), n) + np.arange(n.sum())
    tx, ty = X[q], Y[q]
    near = (tx + bx0 < box[km, 2]) & (tx + bx1 > box[km, 0]) & (ty + by0 < box[km, 3]) & (ty + by1 > box[km, 1])
    ks.append(km[near])
    rs.append(q[near])
    for o in np.flatnonzero(count > FEW_PIECES):
        t = ii[at == o]
        f, c = first[o], count[o]
        x0 = box[f:f + c, 0]
        s = np.searchsorted(x0, X[t] + bx0 - (box[f:f + c, 2] - x0).max() - 1e-9)
        n = np.searchsorted(x0, X[t] + bx1 + 1e-9, side="right") - s
        q = np.repeat(t, n)
        km = f + np.repeat(s - (np.cumsum(n) - n), n) + np.arange(n.sum())
        tx, ty = X[q], Y[q]
        near = (tx + bx0 < box[km, 2]) & (tx + bx1 > box[km, 0]) & (ty + by0 < box[km, 3]) & (ty + by1 > box[km, 1])
        ks.append(km[near])
        rs.append(q[near])
    k, row = np.concatenate(ks), np.concatenate(rs)
    for a in _pieces(body, hr._boxes):                       # a concave part, piece by piece, until each site clashes
        s = ~blocked[row]
        k, row = k[s], row[s]
        if not len(row):
            break
        blocked[row[_sat_pairs(a, flat, k, X[row], Y[row], row, len(X))]] = True
    return blocked


def _copper(h: Footprint):
    return shapely.union_all([p.polygon() for p in h.pads if p.copper])


def _own_box(g, angle: float):
    """The box of `g` (of a part at the origin, turned `angle` the KiCad way) along the part's own axes: around all of
    it, like its box along the board's axes, but for a part turned off the 90° steps about half its size (and its
    courtyard, if that is a rectangle). Four corners: as cheap to check as the box."""
    from shapely import affinity
    x0, y0, x1, y1 = affinity.rotate(g, angle, origin=(0, 0)).bounds
    return affinity.rotate(shapely.box(x0, y0, x1, y1), -angle, origin=(0, 0))


def _at(g, angle: float, X: np.ndarray, Y: np.ndarray) -> np.ndarray:
    """`_own_box` of `g` moved to each (X, Y): shapely polygons, built at once."""
    v = np.asarray(_own_box(g, angle).exterior.coords)
    return shapely.polygons(v[None, :, :] + np.column_stack([X, Y])[:, None, :])


def _samples(g, angle: float) -> np.ndarray:
    """Points of `g` (of a part at the origin) that the edge raster checks: the corners of its `_own_box`, the midpoints
    of its sides and its centre (the 9 points of `Raster.inside`, along the part's axes)."""
    v = np.asarray(_own_box(g, angle).exterior.coords)[:-1]
    return np.vstack([v, (v + np.roll(v, -1, axis=0)) / 2, v.mean(axis=0)])


def _fills_box(g, cache: dict, eps: float = 1e-4) -> bool:
    """Whether `g` takes up its whole box, so the separating axes would say what the box says: convex, in one piece
    (`_pieces`), and each corner of the box within `eps` of it. Round (a test point), with steps (the courtyard of a
    SOT-23, an MSOP, a CP_Elec) or in pieces (the pads of a header on the other side), it does not, and the box kept
    parts out of where the designer puts them: a capacitor beside a test point, in the corner of a SOT-23. Kept in
    `cache` (the `_boxes` of its part, where `g` lives: its id cannot be reused)."""
    key = ("fills_box", id(g))
    if key not in cache:
        x0, y0, x1, y1 = g.bounds
        corners = shapely.points([(x0, y0), (x1, y0), (x1, y1), (x0, y1)])
        cache[key] = len(_pieces(g, cache)) == 1 and bool(shapely.distance(g.convex_hull, corners).max() <= eps)
    return cache[key]


def _pieces(g, cache: dict, eps: float = 1e-4) -> list:
    """Convex pieces of `g` for the separating axes, from left to right: each of its parts (the through-hole pads of a
    part on the other side, F2), whole if it is convex (no vertex more than `eps` inside its hull), else cut
    (`_convex_parts`). Measured by its convex hull, a concave body covered its notches, where the designer puts parts:
    a capacitor in the step of the courtyard of an MSOP-8 (0.34 mm), of a SOT-23-6, of a CP_Elec, a resistor in that of
    an RJ45. A SOT-23 is cut in 4 or 5 pieces; a QFN with its pads beyond its courtyard, in up to 25. Kept in
    `cache`."""
    key = ("pieces", id(g))
    if key not in cache:
        out = []
        for p in getattr(g, "geoms", [g]):
            if p.is_empty:
                continue
            if p.geom_type != "Polygon" or not (p.interiors or _notch_depth(p) > eps):
                out.append(_piece(p))
            else:
                out += [_piece(shapely.Polygon(v)) for v in _convex_parts(p)]
        cache[key] = sorted(out, key=lambda q: q.box[0])
    return cache[key]


def _notch_depth(p) -> float:
    """How far inside its convex hull the deepest vertex of polygon `p` is (0 if it is convex)."""
    v = shapely.points(np.asarray(p.exterior.coords)[:-1])
    return float(shapely.distance(p.convex_hull.exterior, v).max())


def _convex_parts(p) -> list[np.ndarray]:
    """Vertices (counter-clockwise) of convex polygons that tile polygon `p` (holes too): its constrained Delaunay
    triangles, merged across their shared sides while the result stays convex (Hertel-Mehlhorn: at most 4 times the
    fewest pieces possible). No new vertices: each piece is made of those of `p`."""
    ids, polys = {}, []
    for t in shapely.get_parts(shapely.constrained_delaunay_triangles(p)):
        c = np.asarray(t.exterior.coords)[:-1]
        a = (c[1, 0] - c[0, 0]) * (c[2, 1] - c[0, 1]) - (c[1, 1] - c[0, 1]) * (c[2, 0] - c[0, 0])
        if abs(a) < 1e-12:                                   # a sliver with no area
            continue
        polys.append([ids.setdefault((x, y), len(ids)) for x, y in (c if a > 0 else c[::-1])])
    pts = np.array(list(ids))
    owner = {(a, b): i for i, q in enumerate(polys) for a, b in zip(q, q[1:] + q[:1])}

    def turn(o, a, b) -> float:                              # sine of the turn o → a → b (≥ 0: convex there)
        u, v = pts[a] - pts[o], pts[b] - pts[a]
        n = math.hypot(*u) * math.hypot(*v)
        return float(u[0] * v[1] - u[1] * v[0]) / n if n else 0.0
    alive = [True] * len(polys)
    changed = True
    while changed:
        changed = False
        for i, q in enumerate(polys):
            if not alive[i]:
                continue
            for a, b in zip(q, q[1:] + q[:1]):
                j = owner.get((b, a))                        # the piece on the other side of a → b
                if j is None or j == i or not alive[j]:
                    continue
                r = polys[j]
                m = q[q.index(b):] + q[:q.index(b)] + (r[r.index(a):] + r[:r.index(a)])[1:-1]   # b … a, then a … b
                ka = m.index(a)
                if turn(m[ka - 1], a, m[ka + 1]) < -1e-9 or turn(m[-1], b, m[1]) < -1e-9:
                    continue
                polys[i], alive[j] = m, False
                owner.update({(x, y): i for x, y in zip(m, m[1:] + m[:1])})
                changed = True
                break
    return [pts[q] for q, ok in zip(polys, alive) if ok]


class _Piece(NamedTuple):
    """A convex piece for the separating axes (`_piece`)."""
    v: np.ndarray        # vertices
    n: np.ndarray        # unit normals of its sides, without repeating directions
    box: tuple
    lo: np.ndarray       # least and greatest projection of its vertices on each normal
    hi: np.ndarray
    c: np.ndarray        # a circle inside it: the mean of its vertices, and how deep that is
    r: float


def _piece(g) -> _Piece:
    """The convex hull of `g` as a `_Piece` (a point or a line, if `g` is degenerate, as a tiny square)."""
    hull = g.convex_hull
    if hull.geom_type != "Polygon":
        x0, y0, x1, y1 = hull.bounds
        hull = shapely.box(x0 - 1e-6, y0 - 1e-6, x1 + 1e-6, y1 + 1e-6)
    v = np.asarray(hull.exterior.coords)[:-1]
    e = np.roll(v, -1, axis=0) - v
    n = np.column_stack([-e[:, 1], e[:, 0]])
    length = np.hypot(n[:, 0], n[:, 1])
    n = n[length > 1e-12] / length[length > 1e-12, None]
    _, first = np.unique(np.round(np.arctan2(n[:, 1], n[:, 0]) % np.pi, 9), return_index=True)
    n = n[np.sort(first)]
    p = v @ n.T
    lo, hi = p.min(axis=0), p.max(axis=0)
    c = v.mean(axis=0)
    t = n @ c
    return _Piece(v, n, g.bounds, lo, hi, c, float(np.min(np.minimum(t - lo, hi - t))))


def _overlap_sat(a: _Piece, b: _Piece, tx: np.ndarray, ty: np.ndarray, eps: float = TOUCH_MM) -> np.ndarray:
    """Whether convex piece `a`, moved by each (tx, ty), overlaps convex piece `b`. Touching, or overlapping by less
    than `eps` mm, is not overlapping (as `_clashes_with`, which lets 1e-3 mm² through)."""
    # first by their boxes: most candidates are nowhere near, and on a private board looking at all of their axes took
    # half the time of the placer (F104)
    (ax0, ay0, ax1, ay1), (bx0, by0, bx1, by1) = a.box, b.box
    out = (ax0 + tx < bx1) & (ax1 + tx > bx0) & (ay0 + ty < by1) & (ay1 + ty > by0)
    near = np.flatnonzero(out)
    if len(near):
        axes = np.concatenate([a.n, b.n])
        pa, pb = a.v @ axes.T, b.v @ axes.T                   # projections on each axis (vertices × axes)
        shift = np.outer(tx[near], axes[:, 0]) + np.outer(ty[near], axes[:, 1])  # candidates × axes
        out[near] = ((pa.min(axis=0) + shift < pb.max(axis=0) - eps)
                     & (pa.max(axis=0) + shift > pb.min(axis=0) + eps)).all(axis=1)
    return out


def _sat_pairs(a: _Piece, pieces: list[_Piece], k: np.ndarray, tx: np.ndarray, ty: np.ndarray, row: np.ndarray,
               rows: int, eps: float = TOUCH_MM) -> np.ndarray:
    """`_overlap_sat` of `a`, moved by each (tx, ty), against `pieces[k]`, all at once; a pair whose candidate (`row`,
    of `rows`) already clashes elsewhere may come out False without being measured. First along the normals of `a`
    (a capacitor has two: they leave almost only the pairs that do clash); then, sure without more, those whose circles
    inside overlap by 4·eps (a disk of 2·eps fits inside both: along any axis their projections overlap by 4·eps, and
    `_overlap_sat` would say yes); the rest along the normals of their piece, grouped by how many it has."""
    pa = a.v @ a.n.T
    sizes = np.array([len(p.v) for p in pieces])
    pb = np.concatenate([p.v for p in pieces]) @ a.n.T        # each piece on the axes of `a`
    start = np.cumsum(sizes) - sizes
    bmin, bmax = np.minimum.reduceat(pb, start), np.maximum.reduceat(pb, start)
    shift = tx[:, None] * a.n[:, 0] + ty[:, None] * a.n[:, 1]
    over = ((pa.min(axis=0) + shift < bmax[k] - eps) & (pa.max(axis=0) + shift > bmin[k] + eps)).all(axis=1)
    r = np.flatnonzero(over)
    if not len(r):
        return over
    cb = np.array([p.c for p in pieces])
    rb = np.array([p.r for p in pieces])
    kr = k[r]
    sure = (np.hypot(tx[r] + a.c[0] - cb[kr, 0], ty[r] + a.c[1] - cb[kr, 1]) <= a.r + rb[kr] - 4 * eps) \
        & (rb[kr] >= 2 * eps) & (a.r >= 2 * eps)
    done = np.zeros(rows, dtype=bool)
    done[row[r[sure]]] = True
    over[r[~sure & done[row[r]]]] = False                     # already out: not measured
    left = r[~sure & ~done[row[r]]]
    count = np.array([len(p.n) for p in pieces])
    for c in np.unique(count[k[left]]):
        s = left[count[k[left]] == c]
        ids = np.unique(k[s])
        nb = np.stack([pieces[i].n for i in ids])             # its pieces with `c` normals: (pieces, c, 2)
        pm = a.v @ nb.reshape(-1, 2).T                        # `a` on each of them
        amin, amax = pm.min(axis=0).reshape(len(ids), c), pm.max(axis=0).reshape(len(ids), c)
        lo, hi = np.stack([pieces[i].lo for i in ids]), np.stack([pieces[i].hi for i in ids])
        at = np.searchsorted(ids, k[s])
        shift = tx[s, None] * nb[at, :, 0] + ty[s, None] * nb[at, :, 1]
        over[s] = ((amin[at] + shift < hi[at] - eps) & (amax[at] + shift > lo[at] + eps)).all(axis=1)
    return over


# ------------------------------------------------------------------ design constraints (set by Claude / the designer)

def _forbidden(barriers: list[Barrier], h: Footprint, placed: list[Footprint]) -> list[tuple]:
    """('centers', geometry, side) where the centre of the pads of `h` may not fall (with planes: outside its own, or in
    the moat; F23) and ('forbidden', geometry) of each barrier that affects it, with what is already placed."""
    return [("centers", c, b.belongs(h)) for b in barriers if (c := b.centers(h)) is not None] + \
        [("forbidden", g) for b in barriers if (g := b.forbidden(h, placed)) is not None]


def _constraints_of(ref: str, rules: dict) -> list[tuple]:
    """('near', me, other, max_mm) or ('zone', (x0, y0, x1, y1)) that affect `ref`."""
    out = []
    for r in rules.get("constraints", []):
        if r["type"] == "near":
            if r["a"].split(":")[0] == ref:
                out.append(("near", r["a"], r["b"], r["max"]))
            elif r["b"].split(":")[0] == ref:
                out.append(("near", r["b"], r["a"], r["max"]))
        elif r["type"] == "zone":
            pats = [r["refs"]] if isinstance(r["refs"], str) else r["refs"]
            if any(fnmatch.fnmatchcase(ref, p) for p in pats):
                out.append(("zone", tuple(r["rect"])))
        elif r["type"] == "outside":
            pats = r.get("refs", ["*"])
            pats = [pats] if isinstance(pats, str) else pats
            excl = r.get("except", [])
            if any(fnmatch.fnmatchcase(ref, p) for p in pats) and not any(fnmatch.fnmatchcase(ref, p) for p in excl):
                out.append(("outside", r))
    return out


def _own_geom(h: Footprint, spec: str):
    if ":" in spec:
        return part_geom(h, spec.split(":", 1)[1])
    return h.body(0)


def _other_geom(board: Board, spec: str):
    r = spec.split(":")[0]
    h = board.by_ref().get(r)
    return None if h is None else _own_geom(h, spec)


def _exact_constraint_penalty(board: Board, c: Footprint, restr) -> float:
    pen = 0.0
    for r in restr:
        if r[0] == "near":
            other = _other_geom(board, r[2])
            if other is not None:
                pen += CONSTRAINT_PENALTY * max(0.0, _own_geom(c, r[1]).distance(other) - r[3])
        elif r[0] == "separate":                             # F57
            pen += CONSTRAINT_PENALTY * max(0.0, r[3] - separation(c, r))
    return pen


def _steps_on_exits(c: Footprint, obst: _Obstacles) -> int:
    _, tree = obst.arrays
    if tree is None:
        return 0
    body = c.body(0)
    mine = {p.net for p in c.pads}
    # F49: a converter's capacitors (its input and its output one, bound by `place`) may sit over the exits of its IC's
    # pins: the datasheet puts the loops first, and those pins leave by a via (nPM1300 reference: the input capacitors
    # against pins 2–6, the SW tracks under them). On a private board, 3 foreign exits kept the input capacitor of
    # PVSS1 away from the column (9 mm of cost); those of two GPIOs kept the one of PVSS2 at 2.25 mm from it instead of
    # 0.75, and that of VOUT2's sense pin kept the output one of buck 1 1.5 mm from its inductor
    own = c.loop[0] if c.loop is not None and _is_capacitor(c) else None
    return sum(1 for i in tree.query(body, predicate="intersects")
               if obst.exits[i][0] not in mine and obst.exits[i][2] != own)


def _clashes_with(c: Footprint, obst: _Obstacles, was: Footprint | None = None) -> str | None:
    """Reference of the first thing it overlaps (None if it fits). Contact between pads of the same net only counts as
    fitting (F11) with what `was`, the part where it is now, already touches: a new site is not chosen in contact (F110:
    the matching networks of a private board went with eight pairs of parts pad against pad, three of them one on top
    of the other)."""
    occ = dict(c.occupancy())
    for o, cr, ref, h in zip(obst.bodies, obst.sides, obst.refs, obst.footprints):
        for side in cr & occ.keys():
            if _meet(o, occ[side]) and (overlap_area(c, occ[side], h, o) >= 1e-3 or not (
                    c.net_tie or h.net_tie or was is not None and (was is c or any(
                        s in cr and _meet(o, g) for s, g in was.occupancy())))):
                return ref
    return None


def _meet(a, b) -> bool:
    return a.intersects(b) and a.intersection(b).area >= 1e-3


def _fits_exactly(c: Footprint, obst: _Obstacles, was: Footprint | None = None) -> bool:
    return _clashes_with(c, obst, was) is None


def _rules_failure(board: Board, c: Footprint, restr) -> str | None:
    """What the rules say about where it cannot be: "zone", "outside", barrier, the board's keepout areas."""
    for r in restr:
        if r[0] == "zone":
            zx0, zy0, zx1, zy1 = r[1]
            bx0, by0, bx1, by1 = c.body().bounds
            if bx0 < zx0 or by0 < zy0 or bx1 > zx1 or by1 > zy1:
                return f"outside its zone {r[1]}"
        elif r[0] == "outside" and c.body(0).intersection(outside_zone(board, r[1])).area > 1e-3:
            return "in a forbidden zone (\"outside\")"
        elif r[0] == "forbidden" and intrusion(c, r[1]) > 1e-4:
            return "in the strip of an isolation barrier"
        elif r[0] == "centers" and any(r[1].contains(shapely.Point(p.x, p.y)) for p in c.pads if p.copper):
            return "a pad outside the plane of its domain" if r[2] else "in the moat of an isolation barrier"
        elif r[0] == "keepout" and (d := r[1].inside(c)) is not None:
            return f"{d[0]} in the keepout area {r[1].name or '(unnamed)'}"
    return None


def _on_copper(c: Footprint, restr) -> bool:
    """A pad on a via or track of another net, or on a via of its own."""
    return any(r[0] == "via" and r[1].intrusion(c) > AREA_MIN for r in restr)


def _near_misses(board: Board, c: Footprint, restr) -> tuple[int, float]:
    """How many "near" and "separate" constraints `c` breaks, and their penalty (`_exact_constraint_penalty`, rounded
    to 1e-3)."""
    n, pen = 0, 0.0
    for r in restr:
        if r[0] == "near" and (other := _other_geom(board, r[2])) is not None:
            d = _own_geom(c, r[1]).distance(other) - r[3]
        elif r[0] == "separate":
            d = r[3] - separation(c, r)
        else:
            continue
        n += d > 0
        pen += CONSTRAINT_PENALTY * max(0.0, d)
    return n, round(pen, 3)


def _breaks_more(board: Board, h: Footprint, c: Footprint, restr) -> bool:
    """F76, `conservative`: whether `h`, still where it was, breaks more "near" and "separate" constraints at `c`. The
    cost adds what they are exceeded by: a shunt left the net tie it was next to, as a rule asked, to end up a little
    less far from another one it could not reach."""
    return _near_misses(board, c, restr)[0] > _near_misses(board, h, restr)[0]


def _nearer(board: Board, c: Footprint, obst: _Obstacles, interior, restr) -> Footprint | None:
    """F54: a valid site round `c` (up to NEAR_REACH, grid of NEAR_STEP, same rotation) where it meets a "near" it
    breaks there: the one that breaks fewest, then least, then the closest; None if there is none. The candidates go on
    a grid of STEP and, next to what a "near" names, of FINE_STEP: on a private board a capacitor was left 2.19 mm from
    its pin (the rule: 2.1) when a valid site 0.1 mm away, off both grids, was 2.01. Only to meet one: shaving a few
    hundredths off a "near" it cannot meet moved parts 0.03 mm for nothing, and took one into the tolerance of a
    barrier's strip (3.99 mm with a reserve of 4)."""
    n = int(round(NEAR_REACH / NEAR_STEP))
    dx, dy = (v.ravel() * NEAR_STEP for v in np.meshgrid(np.arange(-n, n + 1), np.arange(-n, n + 1)))
    k = (np.hypot(dx, dy) <= NEAR_REACH + 1e-9) & (np.hypot(dx, dy) > 1e-9)
    dx, dy = dx[k], dy[k]
    cs = [c.move_to(c.x + float(x), c.y + float(y), c.angle) for x, y in zip(dx, dy)]
    nb, pen = (np.array(v) for v in zip(*(_near_misses(board, x, restr) for x in cs)))
    now = _near_misses(board, c, restr)[0]
    for i in np.lexsort((dy, dx, np.hypot(dx, dy), pen, nb)):
        if nb[i] >= now:
            break
        if _failure(board, cs[i], obst, interior, restr) is None:
            return cs[i]
    return None


def _minimal_nudge(board: Board, h: Footprint, obst: _Obstacles, interior, restr, vias) -> Footprint | None:
    """F26: the site next to `h` (up to NUDGE_MAX, grid of NUDGE_STEP, same rotation) where it complies, the one that
    breaks its "near" constraints the least and, on a tie, the closest; None if there is none. First the copper, with
    the placer's filter; then, in that order, the exact check (C34 of a private board: 0.20 mm and 1.45 from U2:31, better
    than 0.05 and 1.52)."""
    n = int(round(NUDGE_MAX / NUDGE_STEP))
    dx, dy = (v.ravel() * NUDGE_STEP for v in np.meshgrid(np.arange(-n, n + 1), np.arange(-n, n + 1)))
    k = np.hypot(dx, dy) <= NUDGE_MAX + 1e-9
    dx, dy = dx[k], dy[k]
    X, Y = h.x + dx, h.y + dy
    if vias:
        ok = vias.free_at(h.move_to(0.0, 0.0, h.angle), h.ref, X, Y)
        dx, dy, X, Y = dx[ok], dy[ok], X[ok], Y[ok]
    cs = [h.move_to(float(x), float(y), h.angle) for x, y in zip(X, Y)]
    pen = np.round([_exact_constraint_penalty(board, c, restr) for c in cs], 3)
    for i in np.lexsort((dy, dx, np.hypot(dx, dy), pen)):          # (and always in the same order)
        if _failure(board, cs[i], obst, interior, restr, h) is None:
            return cs[i]
    return None


def _failure(board: Board, c: Footprint, obst: _Obstacles, interior, restr, was: Footprint | None = None) -> str | None:
    """Exact check: why the site is not valid (None if it is): rules, vias, overlap, edge. `was`: the part where it is
    now, if it stays there or close by (`_clashes_with`)."""
    if (f := _rules_failure(board, c, restr)) is not None:
        return f
    if _on_copper(c, restr):
        return "a pad on a via or track of another net (or on a via of its own)"
    if (other := _clashes_with(c, obst, was)) is not None:
        return f"overlaps {other}"
    return _edge_failure(board, c, interior)


def _edge_failure(board: Board, c: Footprint, interior) -> str | None:
    """F9, the same criterion as `measure`: copper ≥ EDGE_MM from the edge and the courtyard inside the board."""
    from shapely.ops import unary_union
    copper = [p.polygon() for p in c.pads if p.copper]
    if board.outline is not None and copper and not board.outline.intersects(c.body(0)):
        return "outside the board"                       # (it said "a pad closer than 0.5 mm to the edge")
    if interior is not None and copper and not interior.contains(unary_union(copper)):
        return f"a pad closer than {EDGE_MM:g} mm to the edge"
    if board.outline is not None and c.courtyard is not None and not board.outline.buffer(1e-3).contains(c.courtyard):
        return "the courtyard leaves the board"
    return None


def _valid(board: Board, c: Footprint, obst: _Obstacles, interior, restr, was: Footprint | None = None) -> bool:
    return _failure(board, c, obst, interior, restr, was) is None


def _near_note(board: Board, c: Footprint, rules: dict) -> str:
    """Each "near" of `c`, measured on the final board (F30: a part placed by a "near" only said "pads towards their
    net", without naming the rule that decided its site)."""
    out = []
    for r in _constraints_of(c.ref, rules):
        if r[0] == "near" and (other := _other_geom(board, r[2])) is not None:
            d = _own_geom(c, r[1]).distance(other)
            out.append(f"near: {d:.2f} mm from {r[2]} (max {r[3]:g}{', not met' if d > r[3] + 1e-3 else ''})")
    for r in separations(c, rules, board.footprints):        # F57: only what it breaks ("*" would name everything)
        if (d := separation(c, r)) < r[3] - 1e-3:
            out.append(f"separate: {d:.2f} mm from {r[4]} (min {r[3]:g}, not met)")
    return "; ".join(out)


def _near_failure(board: Board, c: Footprint, restr) -> str | None:
    """The first "near" (or "separate", F57) that `c` breaks, measured; None if it meets them all."""
    for r in restr:
        if r[0] == "near" and (other := _other_geom(board, r[2])) is not None:
            d = _own_geom(c, r[1]).distance(other)
            if d > r[3]:
                return f"{d:.2f} mm from {r[2]} (max {r[3]:g})"
        elif r[0] == "separate" and (d := separation(c, r)) < r[3]:
            return f"{d:.2f} mm from {r[4]} (min {r[3]:g})"
    return None
