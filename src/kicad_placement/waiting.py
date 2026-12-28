"""F95: the parts not placed yet, and those that wait for them.

KiCad leaves the new parts outside the board, and the ICs and connectors are for the user to place. `place` took one that
was still outside for a destination like any other: its passives went to the point of the edge nearest to it, up to 94 mm
from the pin they were said to be "next to", and it took capacitors from the ICs on the board. So, from scratch, what the
placer does not move and lies entirely outside is not there; and a part goes on the board only if it hangs from something
on it (`goes_to`). The rest wait where they are, and the report says for what.

In `conservative` nothing of this is needed: what is outside looks for a site only next to where it is, and stays."""
from __future__ import annotations

from collections import Counter
from dataclasses import replace

from .model import Board, Footprint
from .verify import (_is_power_net, by_ref, decoupling_pads, decoupling_rules, fb_pin, filter_feed,
                     gate_pin, home_pin, is_bulk, is_connector, is_ground, off_board, rf_choke, switch_pin)


def goes_to(board: Board, h: Footprint, nets, assigned: dict[str, str]) -> tuple[set[str], bool]:
    """The parts that `h` goes to, whatever the rest of its nets, and whether it goes there as a small decoupling
    capacitor, one of many alike: by a "decoupling" rule, the pin a criterion takes it to (the same as `_destinations`)
    or the pins it may decouple. None: it goes with its nets."""
    from .place import _decoupling_of
    if h.ref in assigned:
        return {assigned[h.ref].partition(":")[0]}, False
    if (t := rf_choke(h, nets) or filter_feed(h, nets)) is not None:
        return {t[0].ref}, False
    at = set()
    for p in h.pads:
        if p.net and not is_ground(p.net):
            t = switch_pin(h, p, nets) or fb_pin(p.net, nets) or gate_pin(h, p, nets) or home_pin(h, p, nets)
            if t is not None and t[0].ref != h.ref:
                at.add(t[0].ref)
    if at:
        return at, False
    net = _decoupling_of(h, nets, assigned)
    return ({x.ref for x, _ in decoupling_pads(board, h, net, nets)[0]}, not is_bulk(h)) if net else (set(), False)


def _neighbours(h: Footprint, nets) -> set[str]:
    """Those on its signal nets and on the net with the fewest parts: of two supplies, the other one is the rail."""
    mine = sorted({p.net for p in h.pads if p.net and not is_ground(p.net)})
    on = {n: {x.ref for x, _ in nets.get(n, [])} - {h.ref} for n in mine}
    return set().union(*(on[n] for n in mine if not _is_power_net(n, nets)),
                       min((x for x in on.values() if x), key=len, default=set()))


def _near_a_placed_one(h: Footprint, rules: dict, there: set[str]) -> bool:
    from .place import _constraints_of
    return any(r[0] == "near" and r[2].partition(":")[0] in there for r in _constraints_of(h.ref, rules))


def waiting(board: Board, movable: set[str], rules: dict) -> tuple[set[str], dict[str, set[str]]]:
    """→ (the parts not placed yet that the placer does not move, {each part that waits: those it waits for}). `board`,
    with its marks, taken from the whole of it."""
    out = off_board(board)
    movable = set(movable)
    off = out - movable
    if not off:
        return set(), {}
    nets, hs, assigned = board.nets(), board.by_ref(), decoupling_rules(board, rules)
    there = hs.keys() - movable - off
    enters: set[str] = set()
    after: dict[str, set[str]] = {}                       # part → those it goes to: it enters if one of them does
    small: list[tuple[Footprint, set[str]]] = []
    for ref in by_ref(movable & hs.keys()):
        h = hs[ref]
        at, alike = goes_to(board, h, nets, assigned)
        if ref not in assigned and _near_a_placed_one(h, rules, there):
            enters.add(ref)
        elif at and alike:
            small.append((h, at))
        elif at:
            after[ref] = at
        else:
            on = _neighbours(h, nets)
            on = {x for x in on if x[:2] != "TP"} or on
            # a connector still outside does not hold a part that also goes with others on the board
            held = {x for x in on & off if not is_connector(hs[x])}
            after[ref] = on & there or held or on
    # The small capacitors of a supply are all alike, and those already on the board are for the pins on it. One still
    # outside is for a pin on the board only if there are not enough of them; if not, it is for the IC to come.
    use: Counter = Counter()
    for h, at in sorted(small, key=lambda t: t[0].ref in out):
        pins = [(x, p.number) for x in at & there for p in hs[x].pads
                if any(p.net == q.net and not is_ground(q.net) for q in h.pads)]
        free = min(pins, key=lambda k: (use[k], k), default=None)
        if free is None or h.ref in out and at & off and use[free]:
            after[h.ref] = at - there
        else:
            use[free] += 1
            enters.add(h.ref)
    enters |= {r for r, at in after.items() if at & there}
    while more := {r for r, at in after.items() if r not in enters and at & enters}:
        enters |= more
    waits = {r: at & off for r, at in after.items() if r not in enters}
    changed = True
    while changed:                                        # what a part that waits waits for, for those that go to it
        changed = False
        for r in waits:
            if more := set().union(*(waits.get(x, set()) for x in after[r])) - waits[r]:
                waits[r] |= more
                changed = True
    return off, {r: w for r, w in waits.items() if w}


def set_aside(board: Board, off: set[str], waits: dict[str, set[str]]) -> tuple[Board, list[Footprint]]:
    """`board` without what is not placed yet nor what waits outside for it, and those parts. One that waits and is on
    the board stays there, and the others go round it."""
    out = off_board(board)
    aside = {h.ref for h in board.footprints if h.ref in off or h.ref in waits and h.ref in out}
    stay = [replace(h, homes=homes) if (homes := tuple(x for x in h.homes if x[1] not in aside)) != h.homes else h
            for h in board.footprints if h.ref not in aside]
    return replace(board, footprints=stay), [h for h in board.footprints if h.ref in aside]


def says(refs: set[str]) -> str:
    """Why a part waits."""
    names = by_ref(refs)
    return (names[0] if len(names) == 1 else f"{', '.join(names[:-1])} and {names[-1]}") \
        + (" is" if len(names) == 1 else " are") + " not placed yet"
