"""Orientation step: each 2-pad passive tries its 4 rotations in place and keeps the one with the lowest cost.

The 4 rotations follow the part it serves (`rotations`): 0, 90, 180 and 270° next to an upright IC; 45, 135, 225 and
315° next to an IC turned 45° (an RF chip whose RF pin faces the antenna), so that it lines up with its side.

The cost looks at what a designer sees, not straight-line distances (see DESIGN.md, "what we learned with C8"):
  - decoupling: route from the IC power pin to the power pad, and from that pad to the next pad of the rail
    (the power path goes THROUGH the capacitor);
  - the rest: route from each pad to the nearest pad of its net on another part (not ground: the F.Cu fill picks it up);
  - penalty if the part itself blocks the path (its other pad in the way) or if there is no route;
  - the ground pad only needs free room for the fill to reach it; GND vias go in at the end.
A rotation is only accepted if it creates no new overlaps, brings no copper closer to the edge, and is a clear gain.
"""
from __future__ import annotations

import fnmatch
import math
from dataclasses import dataclass, replace

from .model import Footprint, Pad, Board, frame, is_ground
from .local_routing import MARGIN, Raster, Window, blocks, gap, length, track_room
from .verify import (_constraint, separations, separation, EDGE_MM, DECOUPLING_RADIUS, _sides, _counts, overlap_area, _is_power_net, _is_capacitor, assign_decoupling,
                     mark_not_decoupling, mark_switch, mark_homes, home_pin, decoupling_rules, loop_return, applicable,
                     is_connector, is_source, feeds, overlap_exempt, fb_pin, gate_pin, decoupling_pins,
                     decoupling_net, rf_choke, rf_series_ends, tee_line, tee_margin, switch_pin, filter_feed)
from .copper import AREA_MIN, BoardCopper, laid

ANGLES = (0, 90, 180, 270)      # in the board's frame; see `rotations`
MIN_GAIN = 0.2             # mm of cost; below it the current rotation is kept…
REL_GAIN = 0.05            # …and also if it improves by less than this fraction (noise not worth reviewing)
WEIGHT = {"pin": 1.5, "rail": 1.0, "signal": 1.0, "power": 0.7, "on_path": 0.5,
          "fb": 3.0,       # pad going to the FB pin of a regulator: like a decoupling capacitor, and more (F8)
          "return": 1.5,   # ground pad of a converter's input capacitor, to its ground pad: the other end of its pin (F49)
          "return_out": 2.0}   # …and of its output one, placed after its inductor (F49: with 1, last of the
                               # three, the nPM1300's ended 3.4 mm from PVSS1; with 2, 2.9, and the input ones stay)
HOME = {"drives": "next to {}, which drives it", "joins": "between the pins it joins, {}",   # F75 (`home_pin`)
        "serves": "next to the pin it serves, {}", "reads": "next to the pin that reads its node, {}",   # F77
        "protects": "where the line it protects comes in, {}",                                           # F79
        "only": "next to {}, the only pin that can drive its line",                                       # F83
        "filters": "next to the capacitor it makes an RC with, {}",                                      # F82
        "branch": "at the line it branches from, by {}",                                               # F87
        "sets": "next to the pin it sets, {}"}                                                           # F80
BLOCKING = 2.0             # mm of cost if the part itself gets in the way of a path
AS_LAID = 0.2              # mm over the straight line: a track laid this short does not go round the part's other pad (F70)
NO_ROUTE = 10.0            # mm of cost if there is no route inside the window
GAP_MIN = 1.0              # free mm² next to the ground pad for the fill to pick it up
NO_GAP = 2.0
REACH = 8.0                # mm: farther targets are measured in a straight line (the rotation barely matters)


@dataclass
class Change:
    ref: str
    angle_before: float
    angle_after: float
    cost_before: float
    cost_after: float
    reason: str
    detail_before: str = ""
    detail_after: str = ""


@dataclass
class Target:
    pad: str               # pad number on the part
    dest: Pad
    weight: float
    name: str              # for explaining: "pin U3:16", "rail C12", "net X → R5"
    exit: tuple[float, float] | None = None     # tip where the track leaves the pin (only for "pin")
    ic: Footprint | None = None                 # the IC of that pin (only for "pin")
    loop: bool = False                          # the ground pad closing a converter's loop (F49): its own pad in the
                                                # way costs, but the capacitor is not "blocked" (that is its pin)
    chain: bool = False                         # a rail that is only the capacitor of another pin (F70): it pulls, but
                                                # the power does not come from there, so it does not block either


def served(nets: dict, h: Footprint, ics=()) -> list[Footprint]:
    """The parts `h` serves, whose frame its rotations follow: the ICs of its decoupling pins (`ics`); otherwise, the
    part of its FB or control pin, or the parts on its signal nets; with only power and ground nets, the parts on those.
    Power nets do not count next to a signal net: they reach every IC on the board, and a pull-up next to an upright
    MCU would get diagonal rotations because the RF chip is on +3V3 too."""
    if ics:
        return list(ics)
    signal, power = [], []
    for p in h.pads:
        if not p.net or is_ground(p.net):
            continue
        fb = fb_pin(p.net, nets)
        if fb is not None and fb[0].ref != h.ref:
            signal.append(fb[0])
            continue
        gp = gate_pin(h, p, nets)
        if gp is not None:
            signal.append(gp[0])
            continue
        if (at := home_pin(h, p, nets)) is not None:
            signal.append(at[0])
            continue
        others = [hh for hh, _ in nets.get(p.net, []) if hh.ref != h.ref]
        (power if _is_power_net(p.net, nets) else signal).extend(others)
    return signal or power


STRAIGHT = 20.0            # °: an RF line closer than this to the axes is laid on the axis, farther on the diagonal


def along(h: Footprint, nets: dict) -> tuple[float, ...]:
    """M6: the two rotations of an RF series part along the line between the two pins it joins (`rf_series_ends`),
    on the axis if the line is within STRAIGHT of it, otherwise on the diagonal; () if it is not one. 4ch-RF-FE: 56 of
    the 64 series capacitors lie on the line rounded to 45°; the other 8, on lines at 112°, at 135° like their mirror
    pair at 67°: with 20°, all 64 (the lines at 16° stay on the axis)."""
    ends = rf_series_ends(h, nets)
    if ends is None:
        return ()
    (_, a), (_, b) = ends
    t = math.degrees(math.atan2(b.y - a.y, b.x - a.x)) % 180
    d = t % 90
    want = round(t / 90) * 90 % 180 if min(d, 90 - d) <= STRAIGHT else (45.0 if t < 90 else 135.0)
    for g in (0, 45, 90, 135):
        z = h.move_to(0.0, 0.0, g)
        axis = math.degrees(math.atan2(z.pads[1].y - z.pads[0].y, z.pads[1].x - z.pads[0].x)) % 180
        if abs((axis - want + 90) % 180 - 90) < 1e-6:
            return (g, g + 180)
    return ()


def rotations(board: Board, h: Footprint, nets: dict, ics=(), also=(), own: float | None = None,
              line: bool = True) -> tuple[float, ...]:
    """The rotations to try for `h`: the four quarter turns of the frame of each part it serves (`served`), of the
    parts in `also` (those a "near" ties it to) and of `own` (its current rotation, in `orient`). On a board where every
    part is at 0, 90, 180 or 270°, always ANGLES. Next to an IC turned 45°, 45, 135, 225 and 315; serving parts in two
    frames, the eight. Serving none, the board's frame. M6: an RF series part, only along its line (`along`), unless
    `line` is False."""
    if line and (on := along(h, nets)):
        return on
    if own is None or not frame(own):
        if not any(frame(f.angle) for f in board.footprints):
            return ANGLES
    parts = served(nets, h, ics) + list(also)
    frames = {frame(f.angle) for f in parts} | ({frame(own)} if own is not None else set())
    out = {round((f + q) % 360, 3) for f in (frames or {0.0}) for q in ANGLES}
    return tuple(sorted(int(a) if a == int(a) else a for a in out))


def orient(board: Board, rules: dict | None = None, passes: int = 3,
           only: set[str] | None = None) -> tuple[Board, list[Change]]:
    """`only`: limit to these references (the rest is not rotated, but counts as surroundings)."""
    rules, _ = applicable(board, rules)                             # F73 (`verify` tells which are not)
    board = mark_homes(mark_switch(mark_not_decoupling(board, rules)), rules)      # F34, F49, F75
    fixed = set(rules.get("anchors", []))
    assigned = assign_decoupling(board, decoupling_rules(board, rules))   # the rules' ones rule (F48: and the "near"
                                                                          # ones); the rest, F13
    footprints = {h.ref: h for h in board.footprints}
    order = [h.ref for h in board.footprints if len(h.pads) == 2 and not h.locked and h.ref not in fixed
             and h.ref[:1].isalpha() and h.pads[0].net != h.pads[1].net and (only is None or h.ref in only)]
    changes: dict[str, Change] = {}
    exempt = set(overlap_exempt(rules)[0])              # modules mounted above: they do not count as neighbours
    bodies = {r: h.body() for r, h in footprints.items() if _counts(h) and r not in exempt}
    vias = BoardCopper(board)   # a rotation cannot put a pad on a via either (C37 of a private board) nor on a track (F25)
    keepouts = [a for a in board.keepouts if a.forbids & {"footprints", "pads"}]   # nor put it in a keepout (F18)
    current = nets = None                           # rebuilt only when something rotates
    raster = Raster(board) if order else None       # copper of the whole board, painted once
    nears: dict[str, list[dict]] = {}               # F45: the "near" rules of each part
    for r in rules.get("constraints", []):
        if r.get("type") == "near":
            for ref in order:
                if any(fnmatch.fnmatchcase(ref, str(r[k]).split(":")[0]) for k in ("a", "b")):
                    nears.setdefault(ref, []).append(r)
    for _ in range(passes):
        changed = False
        for ref in order:
            if current is None:
                current = replace(board, footprints=list(footprints.values()))
                nets = current.nets()
            h = footprints[ref]
            objs, reason = _targets(current, h, nets, assigned.get(ref), assigned)
            if not objs and not any(is_ground(p.net) for p in h.pads):
                continue
            raster.lift(h)                         # the part does not get in its own way
            v = _window(current, h, objs, raster)
            c0, d0, _ = _evaluate(v, h, objs, current)
            sides = _sides(h)                        # what each neighbour takes on my sides (THT: on the other, its pads)
            neighbours = [g for o in current.footprints if o.ref != ref and o.ref in bodies
                          for c, g in o.occupancy() if c in sides]
            ties = [o for o in current.footprints if o.ref != ref and o.ref in bodies and (o.net_tie or h.net_tie)]
            # M6: an RF series part off its line takes the best rotation along it that fits, even if it gains nothing;
            # M7: the same for an RF choke whose cold pad is towards its line, and none turns it that way
            on = along(h, nets)
            off = bool(on) and all(abs(((g - h.angle) + 180) % 360 - 180) >= 0.1 for g in on)
            tee = tee_line(h, nets)
            off = off or (tee is not None and tee_margin(h, tee[1], tee[0]) < 0.0)
            best, cm, dm = h, (math.inf if off else c0), d0
            excess = sum(_constraint(current, r)["excess"] for r in nears.get(ref, ()))
            seps = separations(h, rules, current.footprints)          # F57: nor closer to what a "separate" names
            short = sum(max(0.0, r[3] - separation(h, r)) for r in seps)
            for g in rotations(current, h, nets, [o.ic for o in objs if o.ic is not None], own=h.angle):
                if abs(((g - h.angle) + 180) % 360 - 180) < 0.1:
                    continue
                cand = h.move_to(h.x, h.y, g)
                if tee is not None and tee_margin(cand, tee[1], tee[0]) < 0.0:
                    continue
                if not _fits(cand, h, neighbours, current) or (vias and vias.intrusion(cand) > vias.intrusion(h) + AREA_MIN):
                    continue
                if any(overlap_area(cand, cand.body(), o, o.body()) > overlap_area(h, h.body(), o, o.body()) + 1e-3
                       for o in ties):                     # F76: nor put another net on the net tie it touches
                    continue
                if any(a.inside(cand) is not None and a.inside(h) is None for a in keepouts):
                    continue
                if seps and sum(max(0.0, r[3] - separation(cand, r)) for r in seps) > short + 1e-9:
                    continue
                if ref in nears:   # F45: nor take a pad of a "near" away (C405:1 of a private board, from L401:2)
                    trial = replace(current, footprints=[cand if f.ref == ref else f for f in current.footprints])
                    if sum(_constraint(trial, r)["excess"] for r in nears[ref]) > excess + 1e-9:
                        continue
                c, det, _ = _evaluate(v, cand, objs)
                if c < cm - MIN_GAIN and c < cm * (1 - REL_GAIN):
                    best, cm, dm = cand, c, det
            raster.put(best)
            if best is not h:
                changed = True
                prev = changes.get(ref)
                changes[ref] = Change(ref, prev.angle_before if prev else h.angle, best.angle,
                                      prev.cost_before if prev else round(c0, 2), round(cm, 2), reason,
                                      prev.detail_before if prev else d0, dm)
                footprints[ref] = best
                if ref in bodies:
                    bodies[ref] = best.body()
                current = None
        if not changed:
            break
    final = [c for c in changes.values() if abs(((c.angle_after - c.angle_before) + 180) % 360 - 180) > 0.1]
    return replace(board, footprints=list(footprints.values())), final


# ------------------------------------------------------------------ where each pad has to reach

def _rail(board: Board, h: Footprint, net: str, nets: dict, mine: tuple[str, str],
          assignment: dict | None = None) -> list[tuple[Footprint, Pad, bool]]:
    """What the "rail" of a decoupling capacitor may go to (F12; before, the nearest pad of the net, whatever it was:
    pull-ups, dividers, diodes, TPs, another IC's pin...).
    - If the net has a zone on any layer, none: power arrives through a via to the plane, from any direction.
    - Otherwise, the source: power_out pin, regulator, connector (not TP) or a capacitor of a regulator's pin; and
      another capacitor of its same pin (the chain: C83 → C85 of U9:5 on a private board).
    - On a signal net (the reset, F22, or one tied by the rules): the rest of the net, minus capacitors and TPs. It is
      where what it filters comes in: on a private board, from U8:21 (NRST) towards U6:4, the buffer, and J6:4.
    The third value: does the power come from there? A part with a regulator inside does not feed the net it takes its own
    power from (F70: `feeds`). Its other pins and their capacitors still pull, since without a plane the track goes from
    one to the next: without that pull, two converters of a private board came out worse."""
    if any(z.net == net for z in board.zones):
        return []
    if not _is_power_net(net, nets):
        return [(hh, p, True) for hh, p in nets.get(net, []) if hh.ref not in (h.ref, mine[0]) and not _is_capacitor(hh)
                and not hh.ref.startswith("TP")]
    out = []
    for hh, p in nets.get(net, []):
        if hh.ref in (h.ref, mine[0]):
            continue
        if p.number in hh.taps:     # F49: a converter's sense pin is not where the power comes from
            continue
        pp = _own_pin(hh, net, nets)
        if pp is not None and assignment and hh.ref in assignment:
            pp = tuple(assignment[hh.ref].split(":", 1))
        if pp is not None:
            ic = board.by_ref().get(pp[0])
            if pp == mine or (ic is not None and is_source(ic)):
                out.append((hh, p, pp == mine or any(q.number == pp[1] and feeds(ic, q) for q in ic.pads)))
        elif p.pin_type == "power_out" or is_source(hh) or (is_connector(hh) and not hh.ref.startswith("TP")):
            out.append((hh, p, feeds(hh, p) or is_connector(hh)))
    return out


def _own_pin(hh: Footprint, net: str, nets: dict) -> tuple[str, str] | None:
    """If `hh` is a decoupling capacitor of `net`, the IC pin it has closest (its own); otherwise None.

    A capacitor's rail does not go towards another one that decouples another pin: each goes to its own and power
    arrives through the plane (a private board: C10 of U8:13 came out "blocked" towards C12, of U8:31). It does go towards another
    one of the same pin (C83 → C85 of U9:5 on a private board: the chain) or towards what is not a capacitor (C6 → R100)."""
    if len(hh.pads) != 2 or hh.ref[:1] != "C" or hh.not_decoupling or is_ground(hh.pads[0].net) == is_ground(hh.pads[1].net):
        return None
    pins = decoupling_pins(net, nets, hh)
    if not pins:
        return None
    ic, pin = min(pins, key=lambda q: math.dist((q[1].x, q[1].y), (hh.x, hh.y)))
    return (ic.ref, pin.number) if math.dist((pin.x, pin.y), (hh.x, hh.y)) <= DECOUPLING_RADIUS else None


def _targets(board: Board, h: Footprint, nets: dict, assigned: str | None,
             assignment: dict | None = None) -> tuple[list[Target], str]:
    """`assigned`: the pin of `h`; `assignment`: everyone's (the F13 pairing), to know which pin each capacitor of the
    rail belongs to; without it, the nearest one (in the placer, which moves parts, recomputing it costs too much)."""
    a, b = (h.pads + [h.pads[0]])[:2] if h.pads else (None, None)
    if len(h.pads) == 2 and is_ground(a.net) != is_ground(b.net) and h.ref[:1] == "C":
        pv = b if is_ground(a.net) else a
        if pv.net and (assigned or (not h.not_decoupling and decoupling_net(pv.net, nets))):   # F22, F34
            ic = pin = None
            warning = ""
            if assigned:
                r, n = assigned.split(":", 1)
                ic = board.by_ref().get(r)
                pin = next((p for p in ic.pads if p.number == n), None) if ic else None
            if pin is None:
                pins = sorted(decoupling_pins(pv.net, nets, h),
                              key=lambda q: math.dist((q[1].x, q[1].y), (h.x, h.y)))
                if pins:
                    ic, pin = pins[0]
                    other = next((q for q in pins[1:] if q[0].ref != ic.ref), None)
                    if other and math.dist((other[1].x, other[1].y), (h.x, h.y)) - math.dist((pin.x, pin.y), (h.x, h.y)) < 1.0:
                        warning = f" · AMBIGUOUS with {other[0].ref}:{other[1].number} (assign it in the rules)"
            # with an assigned pin it is its decoupling even if it leaves the radius: otherwise, moving 0.3 mm away was
            # a way for its blocked route to stop counting (a private board: C55 of U8:47, from 5.72 to 6.07 mm)
            if pin is not None and (assigned or math.dist((pin.x, pin.y), (h.x, h.y)) <= DECOUPLING_RADIUS):
                objs = [Target(pv.number, pin, WEIGHT["pin"], f"pin {ic.ref}:{pin.number}", exit=_tip(pin, ic),
                               ic=ic)]
                rail = _rail(board, h, pv.net, nets, (ic.ref, pin.number), assignment)
                if rail:
                    hh, p, comes = min(rail, key=lambda q: math.dist((q[1].x, q[1].y), (h.x, h.y)))
                    if math.dist((p.x, p.y), (h.x, h.y)) <= REACH:
                        objs.append(Target(pv.number, p, WEIGHT["rail"], f"rail {hh.ref}", chain=not comes))
                ret = loop_return(board, h, f"{ic.ref}:{pin.number}")       # F49: its ground, to the converter's
                if ret is not None:
                    gp = next(p for p in h.pads if is_ground(p.net))
                    objs.append(Target(gp.number, ret[1], WEIGHT["return" if ret[2] == "input" else "return_out"],
                                       f"return {ret[0].ref}:{ret[1].number}", loop=True))
                return objs, f"decoupling of {ic.ref}:{pin.number}{warning}"
    if (rf := rf_choke(h, nets)) is not None:       # M5: next to the pin it feeds; the rail does not pull
        ic, pin, cold = rf
        line = next(p for p in h.pads if p.number != cold.number)
        return [Target(line.number, pin, WEIGHT["fb"], f"RF {ic.ref}:{pin.number}")], \
            f"next to the RF pin {ic.ref}:{pin.number}"
    if (ff := filter_feed(h, nets)) is not None:     # F51: a supply's ferrite at the pin it feeds; the rail, as usual
        ic, pin, feed = ff
        objs = [Target(feed.number, pin, WEIGHT["fb"], f"filter {ic.ref}:{pin.number}")]
        rail = next(p for p in h.pads if p.number != feed.number)
        if others := [(hh, q) for hh, q in nets.get(rail.net, []) if hh.ref != h.ref]:
            hh, q = min(others, key=lambda t: math.dist((t[1].x, t[1].y), (h.x, h.y)))
            objs.append(Target(rail.number, q, WEIGHT["power"], f"{rail.net.rsplit('/', 1)[-1]} → {hh.ref}"))
        return objs, f"next to the power pin {ic.ref}:{pin.number} it filters"
    objs, fbs, gates, sws, homes = [], [], [], [], []
    for p in h.pads:
        if not p.net or is_ground(p.net):
            continue
        sw = switch_pin(h, p, nets)
        if sw is not None:                                   # F47: the switch pad of a converter's inductor, at its pin
            objs.append(Target(p.number, sw[1], WEIGHT["fb"], f"switch {sw[0].ref}:{sw[1].number}"))
            sws.append(f"{sw[0].ref}:{sw[1].number}")
            continue
        fb = fb_pin(p.net, nets)
        if fb is not None and fb[0].ref != h.ref:
            objs.append(Target(p.number, fb[1], WEIGHT["fb"], f"FB {fb[0].ref}:{fb[1].number}"))
            fbs.append(f"{fb[0].ref}:{fb[1].number}")
            continue
        gp = gate_pin(h, p, nets)
        if gp is not None:                                   # F24: the gate resistor, next to it
            objs.append(Target(p.number, gp[1], WEIGHT["fb"], f"gate {gp[0].ref}:{gp[1].number}"))
            gates.append(f"{gp[0].ref}:{gp[1].number}")
            continue
        if (at := home_pin(h, p, nets)) is not None:         # F75: at the pin it belongs to
            ic, q, kind = at
            objs.append(Target(p.number, q, WEIGHT["fb"], f"{kind} {ic.ref}:{q.number}"))
            (gates if kind == "gate" else homes).append(f"{ic.ref}:{q.number}")
            continue
        others = [(hh, q) for hh, q in nets.get(p.net, []) if hh.ref != h.ref]
        if not others:
            continue
        hh, q = min(others, key=lambda t: math.dist((t[1].x, t[1].y), (h.x, h.y)))
        weight = WEIGHT["power"] if _is_power_net(p.net, nets) else WEIGHT["signal"]
        who = q.number.split("/")[0] if hh.twins else hh.ref
        objs.append(Target(p.number, q, weight, f"{p.net.rsplit('/', 1)[-1]} → {who}"))
    if sws:
        return objs, f"next to the switch pin {', '.join(sws)}"
    if fbs:
        return objs, f"next to the FB pin {', '.join(fbs)}"
    if gates:
        return objs, f"next to the control pin {', '.join(gates)}"
    if homes:
        return objs, HOME[h.homes[0][3]].format(" and ".join(dict.fromkeys(homes)))
    if (ends := rf_series_ends(h, nets)) is not None:
        (ha, a), (hb, b) = ends
        return objs, f"on the RF line {ha.ref}:{a.number}–{hb.ref}:{b.number}"
    return objs, "pads towards their net"


# ------------------------------------------------------------------ evaluating a rotation

def _window(board: Board, h: Footprint, objs: list[Target], raster: Raster | None = None) -> Window:
    """Crop of the raster around the part and its targets. `raster` must NOT contain `h`
    (if not given, one is painted just for this query: slow)."""
    if raster is None:
        raster = Raster(board, exclude={h.ref})
    x0, y0, x1, y1 = h.body().bounds
    r = max(x1 - x0, y1 - y0) / 2                    # what the part sweeps when it rotates
    cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
    xs, ys = [cx - r, cx + r], [cy - r, cy + r]
    for o in objs:
        if math.dist((o.dest.x, o.dest.y), (h.x, h.y)) <= REACH:
            bx0, by0, bx1, by1 = o.dest.polygon().bounds
            xs += [bx0, bx1]
            ys += [by0, by1]
    return raster.window(min(xs) - MARGIN, min(ys) - MARGIN, max(xs) + MARGIN, max(ys) + MARGIN)


def _evaluate(v: Window, h: Footprint, objs: list[Target], board: Board | None = None) -> tuple[float, str, dict]:
    """→ (cost, explanation, measurements {'routes': {name: mm | None}, 'blocked': bool}). With `board`, for the part
    where it is: a path whose track is already laid, and goes straight, is not blocked (F70)."""
    own = [(p.net, p.polygon()) for p in h.pads]
    pads = {p.number: p for p in h.pads}
    cost, parts = 0.0, []
    meas = {"routes": {}, "blocked": False}
    for o in objs:
        p = pads[o.pad]
        pg, dg = p.polygon(), o.dest.polygon()
        if math.dist((o.dest.x, o.dest.y), (h.x, h.y)) > REACH:
            L, way = pg.distance(dg), False
        else:
            L = length(v, v.blocked(p.net, own), pg, dg)
            way = L is not None                       # F71: with no way there, or so far, nothing is in the way
        supply = o.exit is not None or o.name.startswith("rail")
        blocked = way and not o.chain and any(blocks(q.polygon(), pg, dg, track_room(v.r.board, p, o.dest, q, supply))
                                              for q in h.pads if q.net != p.net)
        if blocked and board is not None and laid(board, p, o.dest, pg.distance(dg) + AS_LAID):
            blocked = False
        meas["routes"][o.name] = None if L is None else round(L, 2)
        meas["blocked"] |= blocked and not o.loop
        c = o.weight * (NO_ROUTE if L is None else L) + (BLOCKING if blocked else 0.0)
        cost += c
        parts.append(f"{o.name} {'no route' if L is None else f'{L:.2f} mm'}{' BLOCKED by its other pad' if blocked else ''}")
    # the capacitor ON the power path: rail → capacitor pad → pin tip
    pin = next((o for o in objs if o.exit is not None), None)
    rail = next((o for o in objs if o.name.startswith("rail")), None)
    if pin and rail:
        p = pads[pin.pad]
        dv = _deviation((p.x, p.y), pin.exit, (rail.dest.x, rail.dest.y))
        cost += WEIGHT["on_path"] * dv
        parts.append(f"off the path {dv:.2f} mm")
    for p in h.pads:
        if is_ground(p.net):
            a = gap(v, v.blocked(p.net, own), p.polygon(), enough=GAP_MIN)
            if a < GAP_MIN:
                cost += NO_GAP
                parts.append(f"ground enclosed ({a:.1f} mm²)")
    return cost, " · ".join(parts), meas


def _tip(pin: Pad, ic: Footprint) -> tuple[float, float]:
    """End of the pad where the track leaves: the one on the long axis farthest from the IC centre (gull-wing lead).
    On square or round pads, the centre."""
    if abs(pin.width - pin.height) < 1e-6:
        return pin.x, pin.y
    t = math.radians(pin.angle)
    ux, uy = (math.cos(t), -math.sin(t)) if pin.width > pin.height else (math.sin(t), math.cos(t))
    m = max(pin.width, pin.height) / 2
    a, b = (pin.x + ux * m, pin.y + uy * m), (pin.x - ux * m, pin.y - uy * m)
    return max((a, b), key=lambda q: math.dist(q, (ic.x, ic.y)))


def _deviation(p, a, b) -> float:
    """Distance from point p to segment a-b."""
    ax, ay = a
    bx, by = b
    dx, dy = bx - ax, by - ay
    l2 = dx * dx + dy * dy
    t = 0.0 if l2 == 0 else max(0.0, min(1.0, ((p[0] - ax) * dx + (p[1] - ay) * dy) / l2))
    return math.dist(p, (ax + t * dx, ay + t * dy))


# ------------------------------------------------------------------ feasibility

def _overlap(body, neighbours) -> float:
    return sum(body.intersection(v).area for v in neighbours if body.intersects(v))


def _edge(h: Footprint, board: Board) -> float:
    if board.outline is None:
        return math.inf
    border = board.outline.boundary
    d = math.inf
    for p in h.pads:
        g = p.polygon()
        d = min(d, border.distance(g) if board.outline.contains(g) else -1.0)
    return d


def _fits(cand: Footprint, h: Footprint, neighbours, board: Board) -> bool:
    hc = h.body()
    zone = hc.envelope.buffer(max(hc.bounds[2] - hc.bounds[0], hc.bounds[3] - hc.bounds[1]))  # reach of a rotation
    cc = cand.body()
    for v in neighbours:              # per neighbour: a rotation cannot create or grow any overlap (even if the total drops)
        if v.intersects(zone) and cc.intersects(v):
            if cc.intersection(v).area > (hc.intersection(v).area if hc.intersects(v) else 0.0) + 1e-3:
                return False
    return _edge(cand, board) >= min(_edge(h, board), EDGE_MM)
