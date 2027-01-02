"""CLI: kicad-placement measure <board.kicad_pcb> [--rules r.json] [--json report.json] [--png view.png]"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import actions
from .rules import TOP, TYPES

RULES_HELP = (f"rules JSON (usually placement/<board>.rules.json) with {', '.join(TOP)}; constraint types: "
              f"{', '.join(TYPES)} (see the README)")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="kicad-placement")
    sub = ap.add_subparsers(dest="command", required=True)
    m = sub.add_parser("measure", help="placement checks and metrics of a board")
    m.add_argument("board")
    m.add_argument("--rules", help=RULES_HELP)
    m.add_argument("--json", help="full report as JSON")
    m.add_argument("--png", help="preview")
    o = sub.add_parser("orient", help="proposes rotations of the 2-pad passives (does not touch the board)")
    o.add_argument("board")
    o.add_argument("--rules", help=RULES_HELP)
    o.add_argument("--only", help="comma-separated references (the rest is not rotated)")
    o.add_argument("--json", help="proposed rotations as JSON")
    o.add_argument("--png", help="view with the rotations applied and marked")
    r = sub.add_parser("place", help="places the 2-pad passives around the anchors (does not touch the board)")
    r.add_argument("board")
    r.add_argument("--rules", help=RULES_HELP)
    r.add_argument("--movable", help="comma-separated references (default: every 2-pad passive)")
    r.add_argument("--conservative", action="store_true",
                   help="start from the current placement: only what breaks something or gains more than --threshold moves")
    r.add_argument("--threshold", type=float, help="mm of cost a part has to gain to move")
    r.add_argument("--force", action="store_true", help="place even if a barrier from the .kicad_dru is missing")
    r.add_argument("--json", help="proposed positions as JSON")
    r.add_argument("--png", help="view with the proposed placement")
    t = sub.add_parser("texts", help="finds another place for the reference texts that clash, are outside the board or are "
                                     "covered by another part (no part moves; does not touch the board)")
    t.add_argument("board")
    t.add_argument("--json", help="the places as JSON")
    n = sub.add_parser("add-rules", help="adds rules to the rules file, such as those in the answers to the questions")
    n.add_argument("board")
    n.add_argument("new", help='JSON with a list of rules, each with its reason: [{"rule": {"decoupling": {"C8": "U3:16"}}, '
                               '"why": "U3 datasheet"}]')
    n.add_argument("--rules", help="rules JSON (default: placement/<board>.rules.json, made if there is none)")
    p = sub.add_parser("apply", help="takes what place, orient or texts propose to KiCad (IPC API), in one commit")
    p.add_argument("board", help="the .kicad_pcb that was measured: the same one KiCad has open")
    p.add_argument("proposal", help="JSON from `place --json`, `orient --json` or `texts --json`")
    p.add_argument("--socket", help="IPC socket (default: KiCad's: KICAD_API_SOCKET or the platform's)")
    p.add_argument("--force-routed", action="store_true",
                   help="apply even if parts that change have tracks connected: they are left behind")
    p.add_argument("--force-mismatched", action="store_true",
                   help="apply even if the open board does not match the file: a part moved by hand that the proposal "
                        "leaves or only rotates goes back to where the file has it")
    p.add_argument("--keep-texts", action="store_true",
                   help="do not move any reference text: by default, those that clash after moving the parts get another "
                        "place next to their part")
    p.add_argument("--save-as", help="save a copy after applying (for headless KiCad: kicad-cli api-server)")
    p.add_argument("--json", help="the whole report as JSON")
    a = ap.parse_args(argv)
    for out in (sys.stdout, sys.stderr):     # F40: redirected on Windows it was cp1252, which has no Δ or →
        if (out.encoding or "").lower().replace("-", "") != "utf8" and hasattr(out, "reconfigure"):
            out.reconfigure(encoding="utf-8")
    try:
        return _run(a)
    except (ValueError, OSError) as e:     # a refusal or a wrong file: the message, not a Python traceback (F29)
        print(f"kicad-placement: error: {e}", file=sys.stderr)
        return 2


def _run(a) -> int:
    if a.command == "apply":
        rep = actions.apply(a.board, a.proposal, a.socket, a.force_routed, a.force_mismatched, a.save_as, a.json,
                            a.keep_texts)
        _applied(rep, a.proposal)
        _warnings(rep)
        return 0 if rep.ok else 1
    if a.command == "add-rules":
        board = Path(a.board)
        res = actions.add_rules(board, json.loads(Path(a.new).read_text(encoding="utf-8")),
                                a.rules or board.parent / "placement" / f"{board.stem}.rules.json")
        for key, label in (("added", "added"), ("already_there", "already there")):
            for x in res[key]:
                print(f"{label}: {x}")
        print(res["rules"])
        return 0
    if a.command == "texts":
        res, after = actions.texts(a.board, a.json)
        for t in res["texts"]:
            print(f"{t['ref']:8s} ({t['x']:8.3f}, {t['y']:8.3f}) {t['angle']:5.0f}°   {t['why']}")
        print(f"reference texts to move: {len(res['texts'])}")
        _texts(res)
        for ref, why in res["not_touched"].items():
            print(f"not touched: {ref}: {why}")
        for x in actions.problems(after):
            print(f"left: {x}")
        _warnings(after)
        return 0
    rules = actions.read_rules(a.rules)
    if a.command == "place":
        movable = set(a.movable.split(",")) if a.movable else None
        res, after = actions.place(a.board, rules, movable, a.json, a.png, a.conservative, a.threshold, a.force)
        for c in res["placed"]:
            if c["ref"] not in res["unchanged"]:
                print(f"{c['ref']:8s} ({c['x']:8.3f}, {c['y']:8.3f}) {c['angle']:5.0f}°  Δ {c['d_mm']:6.2f} mm "
                      f"{c['d_deg']:4.0f}°   {c['reason']}")
        print(f"changed {res['changed']}, unchanged {len(res['unchanged'])}")
        _texts(res)
        for r in res["no_room"]:
            print(f"no room: {r}: {res['no_room_why'].get(r) or '?'}")
        for r, why in res["waiting"].items():
            print(f"waiting: {r}: {why}")
        _warnings(after)
        return 0
    if a.command == "orient":
        only = set(a.only.split(",")) if a.only else None
        res, after = actions.orient(a.board, rules, only, a.json, a.png)
        for c in res["rotations"]:
            print(f"{c['ref']:8s} {c['angle_before']:6.0f}° → {c['angle_after']:4.0f}°   cost {c['cost_before']} → "
                  f"{c['cost_after']}   {c['reason']}")
            print(f"           before: {c['detail_before']}\n           now:    {c['detail_after']}")
        _texts(res)
        _warnings(after)
        return 0
    rep = actions.measure(a.board, rules, a.json, a.png)
    json.dump(rep.summary(), sys.stdout, ensure_ascii=False, indent=1)
    print()
    _warnings(rep)
    return 0


APPLY_LISTS = {"mismatched": "does not match the file", "routed": "tracks connected",
               "moved_back": "had been moved in KiCad, back to where the file has it",
               "locked_refs": "locked in KiCad, not touched",
               "not_found": "not on the board", "duplicated": "repeated reference, not touched",
               "failures": "read-back check", "lost_models": "3D models lost",
               "changed_footprints": "footprint changed",
               "library_mismatch_risk": "may differ from the library, check the DRC (if so, Update Footprints from "
                                        "Library)"}


def _texts(res: dict) -> None:
    """F97: the reference texts that `apply` moves, or will move, and those it cannot."""
    for key, label in (("texts_moved", "reference texts moved, so as not to clash"),
                       ("texts_no_room", "no place for their reference text next to them, left clashing")):
        if res.get(key):
            print(f"{label}: {', '.join(res[key])}")


def _applied(rep, proposal) -> None:
    """What `apply` did, one line per part applied or left out, and the outcome (the whole report: --json)."""
    from .apply import read_moves, read_texts
    data = json.loads(Path(proposal).read_text(encoding="utf-8"))
    texts = read_texts(data)
    moves = {m.ref: m for m in (read_moves(data) if texts is None else texts)}
    done = rep.applied if texts is None else rep.texts_moved
    for ref in done:
        m = moves[ref]
        where = "" if m.x is None else f"({m.x:8.3f}, {m.y:8.3f}) "
        print(f"{ref:8s} {where}{m.angle:5.0f}°")
    for key, label in APPLY_LISTS.items():
        for x in getattr(rep, key):
            print(f"{label}: {x}")
    if texts is None:
        _texts(rep.to_dict())
    end = f"{'applied' if texts is None else 'reference texts moved'} {len(done)}, unchanged {len(rep.unchanged)}"
    if rep.commit:
        end += f"; commit \"{rep.commit}\", not saved; max deviation {rep.max_deviation_um:g} µm"
    elif rep.refused:
        end += f"; refused, nothing applied ({' '.join('--force-' + k for k in rep.refused)} to apply anyway)"
    print(end + ("; ok" if rep.ok else "; NOT ok"))


def _warnings(rep) -> None:
    from .questions import line
    for a in rep.warnings:                   # to stderr: the normal output may be JSON
        print("warning:", a, file=sys.stderr)
    for q in getattr(rep, "questions", []):  # (`apply` has none)
        print("question:", line(q), file=sys.stderr)


if __name__ == "__main__":
    raise SystemExit(main())
