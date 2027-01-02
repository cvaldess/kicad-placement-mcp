"""The tool's actions, shared by the CLI and the MCP server: they read the board from the file, compute and, if given a
path, write the JSON and the PNG. None of them touches the board except `apply`, which goes to KiCad through the IPC API.
`add_rules` writes the rules file.
"""
from __future__ import annotations

import json
import math
import os
from dataclasses import asdict
from pathlib import Path

from .kicad_pcb import read_board
from .questions import ask
from .silk import Relocation, all_outside, clashes, outside, relocate, tidy
from .verify import Report, by_ref, unplaced, verify


def read_rules(path: str | Path | None) -> dict | None:
    """The rules file, checked (F29): an unknown key, constraint type or a missing key is an error that says so."""
    if not path:
        return None
    try:
        rules = json.loads(Path(path).read_text(encoding="utf-8"))
    except json.JSONDecodeError as e:
        raise ValueError(f"the rules file {path} is not valid JSON: {e}") from e
    from .rules import check
    if errors := check(rules):
        raise ValueError(f"the rules file {path} has errors: " + "; ".join(errors))
    return rules


def _write(res: dict, path: str | Path | None) -> None:
    if path:
        Path(path).write_text(json.dumps(res, indent=1, ensure_ascii=False), encoding="utf-8")


def _before_after(before: dict, after: dict) -> dict:
    return {k: {"before": before[k], "after": v} for k, v in after.items()}


def _texts(r: Relocation) -> dict:
    """F97: the references `apply` will move to another place, and those with none, left clashing."""
    return {k: by_ref(r.board.footprints[i].ref for i in of) for k, of in (("texts_moved", r.moved), ("texts_no_room", r.no_room))}


def measure(board_path, rules: dict | None = None, json_path=None, png_path=None) -> Report:
    board = read_board(board_path)
    rep = verify(board, rules)
    rep.questions = ask(board, rules, rep.decoupling)
    _write(rep.to_dict(), json_path)
    if png_path:
        from .render import draw
        draw(board, png_path, rep)
    return rep


def place(board_path, rules: dict | None = None, movable: set[str] | None = None,
          json_path=None, png_path=None, conservative: bool = False, threshold: float | None = None,
          force: bool = False) -> tuple[dict, Report]:
    """Proposal from `place` (what `apply` reads) and the report of the board with it in place.

    It refuses (unless `force`) if the .kicad_dru has an isolation clearance the rules do not cover: the proposal would
    not be safe (BY1515: R14, C4, C3 and R13 in the strip of `barrera_tc`). Each placed part carries where it comes from
    and how much it moves; `changed` and `unchanged` sum it up.
    """
    from .place import place as _place
    from .dru import gaps, missing
    board = read_board(board_path)
    if not force and (found := gaps(board, rules)):
        raise ValueError("not placing: " + "; ".join(missing(board, g) for g in found) + " (or force)")
    asg: dict = {}
    extra: dict = {}
    new, placed, no_room = _place(board, rules, movable, conservative=conservative, threshold=threshold, assignment=asg,
                                  report=extra)
    rep0 = verify(board, rules)
    # F91: a pin the placer read from where the capacitor was is still in doubt, not one it chose
    were, now = board.by_ref(), new.by_ref()
    doubts = {d["ref"]: d["other"] for d in rep0.decoupling if d["ambiguous"] and asg.get(d["ref"]) == f"{d['ic']}:{d['pin']}"
              and (conservative or (were[d["ref"]].x, were[d["ref"]].y) == (now[d["ref"]].x, now[d["ref"]].y))}
    texts = relocate(new, board)                                          # F97: as `apply` leaves them
    new = texts.board
    after = verify(new, {**(rules or {}), "decoupling": asg}, doubts)     # F16: with the placer's assignment
    after.questions = ask(board, rules, after.decoupling, asg, {c.ref for c in placed} | set(no_room), not conservative)   # F92
    before = rep0.summary()
    pairs0 = {frozenset((x["a"], x["b"])) for x in rep0.overlaps}
    fresh = [f"{x['a']}–{x['b']}" for x in after.overlaps if frozenset((x["a"], x["b"])) not in pairs0]
    if fresh:                                                             # F15: should never happen
        after.warnings.append(f"the proposal creates overlaps that were not there: {', '.join(fresh)}; do not apply it")
    previous = board.by_ref()
    rows = []
    for c in placed:
        h = previous[c.ref]
        rot = abs((c.angle - h.angle + 180) % 360 - 180)
        d = math.dist((c.x, c.y), (h.x, h.y))
        rows.append({**c.__dict__, "from": [round(h.x, 3), round(h.y, 3), h.angle],
                     "d_mm": round(d, 3) if d >= 1e-3 else 0.0, "d_deg": round(rot, 1) if rot >= 0.01 else 0.0})
    still = [f["ref"] for f in rows if f["d_mm"] == 0.0 and f["d_deg"] == 0.0]
    res = {"placed": rows, "no_room": no_room, "no_room_why": extra.get("no_room", {}),
           "waiting": extra.get("waiting", {}), "conservative": conservative,
           "changed": len(rows) - len(still), "unchanged": still, **_texts(texts),
           "summary": {**_before_after(before, after.summary()),
                       "local_cost": {k: round(sum(c.cost[k] for c in placed if c.cost), 1)
                                      for k in ("before", "after")}},
           "questions": after.questions}
    _write(res, json_path)
    if png_path:
        from .render import draw
        draw(new, png_path, after, highlight=set(no_room))
    return res, after


def orient(board_path, rules: dict | None = None, only: set[str] | None = None,
           json_path=None, png_path=None) -> tuple[dict, Report]:
    from .orient import orient as _orient
    board = read_board(board_path)
    new, changes = _orient(board, rules, only=only)
    texts = relocate(new, board)
    new = texts.board
    before, after = verify(board, rules).summary(), verify(new, rules)
    after.questions = ask(board, rules, after.decoupling)
    res = {"rotations": [asdict(c) for c in changes], **_texts(texts), "summary": _before_after(before, after.summary()),
           "questions": after.questions}
    _write(res, json_path)
    if png_path:
        from .render import draw
        draw(new, png_path, after, highlight={c.ref for c in changes})
    return res, after


def _silkscreen(board) -> Report:
    """What is wrong with the references: as in `measure`, and also those that another part covers."""
    loose = {h.ref for h in board.footprints if unplaced(board, h)}       # F32
    return Report(silk=[c for c in clashes(board, bodies=True) if c["ref"] not in loose and c["with"] not in loose],
                  silk_off=outside(board))


def _wrong(rep: Report) -> dict[str, list[str]]:
    """What is wrong with each reference. A clash between two texts is of both."""
    out: dict[str, list[str]] = {ref: ["outside the board"] for ref in rep.silk_off}
    for c in rep.silk:
        out.setdefault(c["ref"], []).append(_over(c))
        if c["what"] == "text":
            out.setdefault(c["with"], []).append(_over({**c, "with": c["ref"]}))
    return {ref: list(dict.fromkeys(why)) for ref, why in out.items()}


def texts(board_path, json_path=None) -> tuple[dict, Report]:
    """F109: other places for the references that clash, are outside the board or are covered by another part. No part moves."""
    board = read_board(board_path)
    found = tidy(board)
    before, after = _silkscreen(board), _silkscreen(found.board)
    after.warnings = list(board.warnings)
    why, rows = _wrong(before), []
    for i in found.moved:
        h = board.footprints[i]
        was, now = (tuple(round(v, 3) for v in b.footprints[i].silk.reference.on_board(h)) for b in (board, found.board))
        rows.append({"ref": h.ref, "x": now[0], "y": now[1], "angle": now[2], "from": list(was), "why": "; ".join(why[h.ref])})
    order = {ref: k for k, ref in enumerate(by_ref(r["ref"] for r in rows))}
    tried = {board.footprints[i].ref for i in (*found.moved, *found.no_room)}
    twice, hs = board.repeated(), board.by_ref()
    rest = {ref: "several parts share that reference" if ref in twice else "its part is outside the board"
            if all_outside(board, hs[ref]) else "that text is locked" for ref in by_ref(set(_wrong(after)) - tried)}
    count = lambda rep: {"silk_clashes": sum(c["what"] != "body" for c in rep.silk), "silk_off_board": len(rep.silk_off),
                         "covered": sum(c["what"] == "body" for c in rep.silk)}
    res = {"texts": sorted(rows, key=lambda r: order[r["ref"]]),
           "texts_no_room": by_ref(board.footprints[i].ref for i in found.no_room), "not_touched": rest,
           "summary": _before_after(count(before), count(after))}
    _write(res, json_path)
    return res, after


def add_rules(board_path, new: list[dict], rules_path) -> dict:
    """F93: adds `new`, a list of {"rule": …, "why": …}, to the rules file, which is made if there is none. All or nothing."""
    from .add_rules import add
    path = Path(rules_path).resolve()
    text = None
    if path.exists():
        read_rules(path)                                                  # an error in what is there comes out first
        text = path.read_bytes().decode("utf-8")
    text, added, there = add(read_board(board_path), text, new)
    if added:
        path.parent.mkdir(exist_ok=True)
        half = path.with_name(path.name + ".tmp")                         # never a rules file half written
        try:
            half.write_bytes(text.encode("utf-8"))
            os.replace(half, path)
        finally:
            half.unlink(missing_ok=True)
    return {"rules": str(path), "added": added, "already_there": there}


def apply(board_path, proposal_path, socket: str | None = None, force_routed: bool = False,
          force_mismatched: bool = False, save_as: str | None = None, json_path=None, keep_texts: bool = False):
    """Takes the proposal (JSON from `place`, `orient` or `texts`) to the board open in KiCad, in one commit."""
    from .apply import apply as _apply, connect, read_moves, read_texts
    data = json.loads(Path(proposal_path).read_text(encoding="utf-8"))
    moves, places = read_moves(data), read_texts(data)
    if places is not None and keep_texts:
        raise ValueError("the proposal only moves reference texts: with keep_texts there is nothing to apply")
    board = read_board(board_path)
    kicad = connect(socket)
    kboard = kicad.get_board()
    rep = _apply(board, moves, kboard, force_routed=force_routed, force_mismatched=force_mismatched,
                 keep_texts=keep_texts, version=kicad.get_version().full_version, texts=places)
    if save_as and rep.commit:
        kboard.save_as(save_as, overwrite=True, include_project=False)
    _write(rep.to_dict(), json_path)
    return rep


def _list(v) -> str:
    v = [v] if isinstance(v, str) else list(v)
    return ",".join(v[:6]) + ("…" if len(v) > 6 else "")


def who(r: dict) -> str:
    """Which parts a constraint refers to, to name it in one line (never empty)."""
    if "a" in r and "b" in r:                                  # near, separate
        return f"{_list(r['a'])}–{_list(r['b'])}"
    if r["type"] == "outside":
        return f"of {r['footprint']}" if "footprint" in r else f"of the rectangle {r.get('rect')}"
    if r["type"] == "barrier":
        return _list(r["dru"]) if r.get("dru") else f"{r.get('min')} mm"
    if "ref" in r:                                             # edge, side
        return f"{r['ref']} ({r['edge']})" if "edge" in r else r["ref"]
    if "refs" in r:                                            # zone
        return _list(r["refs"])
    return "(no parts)"


def _over(c: dict) -> str:
    """What a reference is over, from `silk.clashes`."""
    if c["what"] == "edge":
        return "cut by the edge of the board"
    if c["what"] == "body":
        return f"covered by {c['with']}"
    if c["with"] == c["ref"]:
        return "over its own pads"
    return f"over the {'reference' if c['what'] == 'text' else c['what']} of {c['with'] or 'the board'}"


def _some(names: list[str], maximum: int = 12) -> str:
    return ", ".join(names[:maximum]) + (", …" if len(names) > maximum else "")


def problems(rep: Report, maximum: int = 40) -> list[str]:
    """What the placement breaks, one line per problem (the detail is in the JSON)."""
    out = [f"overlap {s['a']}–{s['b']} {s['mm2']} mm²" + (f" ({' and '.join(s['assumed'])} without a courtyard: outline "
           "assumed from the pads)" if s["assumed"] else "") for s in rep.overlaps]                              # F89
    if loose := by_ref(c["ref"] for c in rep.edge if c.get("unplaced")):     # F32: one line, so the rest fits
        out.append(f"edge: {len(loose)} two-pad part{'s' if len(loose) > 1 else ''} entirely outside the board, "
                   f"not placed yet: {', '.join(loose)}")
    out += [f"edge {c['ref']} " + ("courtyard" if c["pad"] == "courtyard" else f"pad {c['pad']}")
            + (f": {c['mm2']} mm² outside the board" if "mm2" in c else f" at {c['mm']} mm from the edge")
            for c in rep.edge if not c.get("unplaced")]
    out += [f"via {v['via_net'] or 'no net'} at ({v['x']:.2f}, {v['y']:.2f}) "
            + (f"on {v['ref']}:{v['pad']}" if v["net"] and v["net"] == v["via_net"]
               else f"{v['mm']} mm from {v['ref']}:{v['pad']} ({v['net'] or 'no net'})") for v in rep.vias]
    out += [f"track {t['track_net'] or 'no net'} ({t['layer']}) " + (f"under {t['ref']}:{t['pad']}" if t["mm"] <= 0
            else f"{t['mm']} mm from {t['ref']}:{t['pad']}") + f" ({t['net'] or 'no net'}) at ({t['x']:.2f}, {t['y']:.2f})"
            for t in rep.tracks]
    out += [f"{a['ref']} in the keepout area {a['keepout']} ({a['by']}, {a['mm2']} mm²)" for a in rep.keepouts]
    out += [f"decoupling {d['ref']} ({d['ic']}:{d['pin']}) blocked" for d in rep.decoupling if d["blocked"]]
    out += [f"IC without decoupling: {d['ic']}:{d['pin']} ({d['net']})" for d in rep.no_decoupling]
    out += [f"{x['a']} and {x['b']}, on the two lines of a differential pair, not side by side: {x['mm']} mm apart"
            + (f", {x['along']} further along" if x["along"] else "") for x in rep.pairs]
    out += [f"protection {x['ref']} ({x['net']}) {x['mm']} mm from {x['at']}, where its line comes in"
            for x in rep.protections if x["far"]]               # F79
    out += [f"protection {x['ref']} after {a['pad']} on {a['net']}: that pad is nearer ({a['mm']} mm) to where the line comes in"
            for x in rep.protections if (a := x["after"]) and not x["far"]]      # F98 (if it is far, that is what to tell)
    for x in rep.left_out:                                      # F65
        for k in x["shut"]:
            other = next(e for e in x["track"].split(" → ") if e != k)
            out.append(f"{k} shut in: no room for a via, and its track to {other} does not fit on the front"
                       + (f" with {' and '.join(x['with'])} there" if x["with"] else ""))
    out += [f"{x['pad']} ({x['net']}) shut in: no way out on the front, and no room for a via"
            + (f", with {' and '.join(x['with'])} there" if x["with"] else "") for x in rep.shut_in]       # F68
    for r in rep.constraints:
        if r["excess"] > 0:
            line = f"{r['type']} {who(r)}: measured {r['measured']}, excess {r['excess']}"
            if r.get("inside"):
                pq = r.get("why", {})
                line += f" ({', '.join(f'{x} {pq[x]}' if x in pq else x for x in r['inside'])})"
            out.append(line)
    printed = []                                                # one line each, always told: the detail is in the JSON
    if rep.silk:                                                # F97
        found = list(dict.fromkeys(f"{c['ref']} {_over(c)}" for c in rep.silk))
        printed.append(f"silkscreen: {len(found)} reference{'s clash' if len(found) > 1 else ' clashes'}: "
                       + "; ".join(found[:8]) + ("; …" if len(found) > 8 else ""))
    if off := by_ref(rep.silk_off):                             # F106
        printed.append(f"silkscreen: {len(off)} reference{'s' if len(off) > 1 else ''} outside the board, not printed: "
                       + _some(off))
    if rep.no_pin1:                                             # F106
        mm = {x["ref"]: f" ({x['mm']} mm)" if x["mm"] else "" for x in rep.no_pin1}
        printed.append(f"silkscreen: {len(mm)} part{'s' if len(mm) > 1 else ''} with no mark of pin 1, or too small to be "
                       "seen: " + _some([ref + mm[ref] for ref in by_ref(mm)]))
    if len(out) > (room := maximum - len(printed)):
        out = out[:room] + [f"… and {len(out) - room} more (see the JSON)"]
    return out + printed
