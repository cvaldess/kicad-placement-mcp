"""What the board does not tell, as questions: the answers the tool sees and the rule to write for each (F92).

A doubt used to be a sentence in `warnings`, some only in `place` and some nowhere, and the assistant had to work out the
rule. Now `measure`, `place` and `orient` give a list, the answers that would move a part the most first:

    {"about": "decoupling", "refs": ["C8"], "net": "+3V3", "question": "which IC does C8 (100n) decouple on +3V3?",
     "taken": {"C8": "U3:16"}, "moves_mm": 5.1,
     "answers": [{"to": "U3:16", "mm": {"C8": 2.5}, "schematic_mm": {"C8": 12}, "rule": {"decoupling": {"C8": "U3:16"}}},
                 …]}

`mm` is how far the part is from that pin on the board that was read, and `schematic_mm` how far they are drawn: hints, not
answers. Parts with the same net and the same candidates share a question, but each may have its own answer. A question
goes away with its rule, or with the part in "settled" if what the tool does is right.

They change no placement. Nor are they asked when the board answers (`_answered`), unless `place` starts from scratch.

An isolation clearance of the .kicad_dru without its "barrier" is another question (F94, dru.py), and `place` refuses until it
has one. It has no parts: it names the rules of the .kicad_dru, and each answer is a side to keep apart from the rest:

    {"about": "barrier", "refs": [], "dru": ["iso"], "question": "which side does iso (3.6 mm) of the .kicad_dru keep …?",
     "answers": [{"to": "nets /GND_ISO; footprints U2", "rule": {"constraints": [{"type": "barrier", "dru": "iso", …}]},
                  "note": "stricter than the .kicad_dru with net /LOW"}, …]}
"""
from __future__ import annotations

import math
from typing import NamedTuple

from . import schematic
from .dru import gaps, says
from .model import Board, Footprint, Pad, is_ground
from .verify import (DECOUPLING_RADIUS, _entries, _expand, _is_capacitor, applicable, assign_decoupling, by_ref,
                     decoupling_pads, decoupling_rules, is_bulk, is_protection, mark_not_decoupling, mark_switch,
                     pin_distance, reset_pins, schematic_owner, several_gates, unplaced, why_there)

NEAR = 5.0        # mm: the "max" of the "near" proposed. Designers place a gate's resistor 2 to 5 mm from it (F24)
CLEARLY = 2.0     # the board answers if the next candidate is this many times farther


class Doubt(NamedTuple):
    about: str                                  # decoupling, reset, gate, protection
    part: Footprint
    net: str
    pins: list[tuple[Footprint, Pad]]           # the candidates
    taken: str | None = None                    # the pin the tool works with


def ask(board: Board, rules: dict | None, decoupling: list[dict], taken: dict[str, str] | None = None,
        placed: set[str] | None = None, scratch: bool = False) -> list[dict]:
    """The questions of `board` as it was read. `decoupling`: that of the report, with the pins in doubt (F91). For
    `place`: `taken`, the pin it gave each capacitor; `placed`, the parts it worked with, the only ones asked about apart
    from those of F91; `scratch`, if it did not look at where they were."""
    rules, _ = applicable(board, rules)
    board = mark_switch(mark_not_decoupling(board, rules))
    fixed = decoupling_rules(board, rules)
    tied = {str(r[k]).partition(":")[0] for r in rules.get("constraints", []) if r["type"] == "near" for k in "ab"}
    skip = _expand(board, rules.get("settled", {})) | set(fixed) | tied
    if taken is None:
        taken = assign_decoupling(board, fixed)
    found = list(_pins(board, decoupling))
    seen = {d.part.ref for d in found}
    for d in _others(board, taken):
        if d.part.ref in seen | skip or placed is not None and d.part.ref not in placed:
            continue
        if scratch or not _answered(d):
            found.append(d)
    groups: dict[tuple, list[Doubt]] = {}
    for d in found:
        groups.setdefault((d.about, d.net, frozenset(x.ref for x, _ in d.pins)
                           if d.about == "decoupling" else frozenset((x.ref, p.number) for x, p in d.pins)), []).append(d)
    out = [_question(board, g) for g in groups.values()]
    return _barriers(board, rules) + sorted(out, key=lambda q: -q["moves_mm"])


def _barriers(board: Board, rules: dict) -> list[dict]:
    """F94: the isolation clearances of the .kicad_dru without their "barrier". They go first: `place` refuses without it."""
    return [{"about": "barrier", "refs": [], "dru": g.names,
             "question": f"which side {'does' if len(g.names) == 1 else 'do'} {_and(g.names)} ({g.mm:g} mm) of the .kicad_dru "
                         "keep apart from the rest?",
             "answers": [{"to": says(s.rule), "rule": {"constraints": [s.rule]}} | ({"note": s.note} if s.note else {})
                         for s in g.sides]} for g in gaps(board, rules) if g.sides]


def _pins(board: Board, decoupling: list[dict]):
    """F91: the capacitors with the pin of another IC about as near as their own (none with a rule, nor settled)."""
    hs = board.by_ref()
    for d in decoupling:
        if d["ambiguous"]:
            pins = [_pin(hs, f"{d['ic']}:{d['pin']}"), _pin(hs, d["other"])]
            yield Doubt("decoupling", hs[d["ref"]], pins[0][1].net, pins, f"{d['ic']}:{d['pin']}")


def _others(board: Board, taken: dict[str, str]):
    """Bulk capacitors with a doubtful owner in the schematic (F19), capacitors on a reset with several pins (F22),
    resistors on a net with several gates (F24) and protections whose line goes to several connectors (F79). One whose
    line reaches none is not asked about: there is no answer to offer."""
    from .place import _decoupling_of
    nets, hs = board.nets(), board.by_ref()
    for h in board.footprints:
        if _is_capacitor(h) and not h.not_decoupling and is_ground(h.pads[0].net) != is_ground(h.pads[1].net):
            net = next(p.net for p in h.pads if not is_ground(p.net))
            if len(pins := reset_pins(net, nets)) > 1:
                yield Doubt("reset", h, net, pins)
            elif is_bulk(h) and _decoupling_of(h, nets) and (owners := schematic_owner(board, h, net, nets)[1]):
                pins = [_nearest(h, decoupling_pads(board, h, net, nets, x)[0]
                                 or [(hh, p) for hh, p in nets[net] if hh.ref == x]) for x in owners]
                if (at := taken.get(h.ref)) is not None:       # the pin taken is an answer too, and it goes first
                    pins.insert(0, _pin(hs, at))
                pins = list({x.ref: (x, p) for x, p in reversed(pins)}.values())[::-1]
                if len(pins) > 1:                              # (a converter and its inductor: both at the inductor, F86)
                    yield Doubt("decoupling", h, net, pins, at)
        elif gates := several_gates(h, nets):
            net = gates[0][1].net
            yield Doubt("gate", h, net, gates)
        elif is_protection(h):
            lines = list(dict.fromkeys(p.net for p in h.pads if p.net and not is_ground(p.net)))
            ends = [_entries(n, nets) for n in lines]
            if any(len({x.ref for x, _ in e}) == 1 for e in ends):
                continue
            if net := next((n for n, e in zip(lines, ends) if e), None):
                each = {x.ref: [y for y in _entries(net, nets) if y[0].ref == x.ref] for x, _ in _entries(net, nets)}
                yield Doubt("protection", h, net, [_nearest(h, x) for x in each.values()])


def _pin(hs: dict[str, Footprint], at: str) -> tuple[Footprint, Pad]:
    ref, _, n = at.partition(":")
    return hs[ref], next(p for p in hs[ref].pads if p.number == n)


def _nearest(h: Footprint, pins: list[tuple[Footprint, Pad]]) -> tuple[Footprint, Pad]:
    return min(pins, key=lambda x: math.dist((x[1].x, x[1].y), (h.x, h.y)))


def _mm(h: Footprint, pin: tuple[Footprint, Pad]) -> float:
    return pin_distance(h, pin[0], pin[1].number)


def _answered(d: Doubt) -> bool:
    """Whether the part is already by one of the candidates and far from the rest: whoever placed it there knew."""
    first, second = sorted(_mm(d.part, x) for x in d.pins)[:2]
    return first <= DECOUPLING_RADIUS and second > CLEARLY * first


def _drawn(board: Board, h: Footprint, net: str, x: Footprint) -> float | None:
    """mm in the schematic from the pin of `h` on `net` to the nearest one of `x`, if they are on the same sheet."""
    if (h.sheet, h.sheet_file) != (x.sheet, x.sheet_file):
        return None
    a, b = ([at[p.number] for p in y.pads if p.net == net and p.number in at] if (at := schematic.pins(board, y)) else []
            for y in (h, x))
    return round(min(math.dist(p, q) for p in a for q in b), 1) if a and b else None


ASK = {"decoupling": "which part {do} {who} go with on {net}?", "reset": "which reset pin on {net} {do} {who} go to?",
       "gate": "which control pin on {net} {do} {who} go next to?",
       "protection": "where does the line that {who} protect{s} on {net} come in?"}


def _question(board: Board, group: list[Doubt]) -> dict:
    first, nets = group[0], board.nets()
    refs = by_ref(d.part.ref for d in group)
    by = {d.part.ref: d for d in group}
    hs = {r: by[r].part for r in refs}
    loose = {r for r in refs if unplaced(board, hs[r])}
    of = {r: {(x.ref if first.about == "decoupling" else f"{x.ref}:{p.number}"): (x, p) for x, p in by[r].pins} for r in refs}
    answers = []
    for k in of[refs[0]]:
        at = {r: of[r][k] for r in refs}
        pins = {r: f"{x.ref}:{p.number}" for r, (x, p) in at.items()}
        a = {"to": pins[refs[0]] if len(set(pins.values())) == 1 else k,
             "mm": {r: None if r in loose else round(_mm(hs[r], at[r]), 1) for r in refs},
             "schematic_mm": {r: _drawn(board, hs[r], first.net, at[r][0]) for r in refs}}
        if len(first.pins) > 2 and pins[refs[0]] == first.taken and (why := why_there(first.taken, first.net, nets)):
            a["why"] = why                                     # F28: neither of those drawn near it
        if first.about in ("decoupling", "reset"):
            a["rule"] = {"decoupling": pins}
        else:
            a["rule"] = {"constraints": [{"type": "near", "a": r, "b": pins[r], "max": NEAR} for r in refs]}
        answers.append(a)
    spots = [(p.x, p.y) for _, p in first.pins]
    far = max(math.dist(a, b) for a in spots for b in spots)
    values = by_ref({d.part.value for d in group if d.part.value})
    who = f"{_and(refs)}{f' ({_and(values)})' if values else ''}"
    one = len(refs) == 1
    return {"about": first.about, "refs": refs, "net": first.net,
            "question": ASK[first.about].format(do="does" if one else "do", s="s" if one else "", who=who,
                                                net=first.net.rsplit("/", 1)[-1]),
            "taken": {r: by[r].taken for r in refs}, "moves_mm": round(far, 1), "answers": answers}


def _and(names: list[str]) -> str:
    return names[0] if len(names) == 1 else f"{', '.join(names[:-1])} and {names[-1]}"


def line(q: dict) -> str:
    """A question in one line, for the command line."""
    def of(a: dict) -> str:
        if q["about"] == "barrier":
            return a["to"] + (f" ({a['note']})" if "note" in a else "")
        mm = [x for x in a["mm"].values() if x is not None]
        drawn = [x for x in a["schematic_mm"].values() if x is not None]
        said = [f"{min(mm):g} mm away" if min(mm) == max(mm) else f"{min(mm):g} to {max(mm):g} mm away"] if mm else []
        said += [f"{min(drawn):g} in the schematic"] if drawn else []
        said += [a["why"]] if "why" in a else []
        took = [r for r, t in q["taken"].items() if t and t.partition(":")[0] == a["to"].partition(":")[0]]
        said += ["taken" if len(took) == len(q["refs"]) else f"taken for {_and(took)}"] if took else []
        return a["to"] + (f" ({', '.join(said)})" if said else "")
    return f"{q['question']} {' or '.join(of(a) for a in q['answers'])}"
