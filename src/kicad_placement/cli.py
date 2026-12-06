"""CLI: kicad-placement measure <board.kicad_pcb> [--rules r.json] [--json report.json] [--png view.png]"""
from __future__ import annotations

import argparse
import json
import sys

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
    p = sub.add_parser("apply", help="takes what place or orient propose to KiCad (IPC API), in one commit")
    p.add_argument("board", help="the .kicad_pcb that was measured: the same one KiCad has open")
    p.add_argument("proposal", help="JSON from `place --json` or `orient --json`")
    p.add_argument("--socket", help="IPC socket (default: KiCad's: KICAD_API_SOCKET or the platform's)")
    p.add_argument("--force", action="store_true",
                   help="apply even if the open board does not match the file")
    p.add_argument("--save-as", help="save a copy after applying (for headless KiCad: kicad-cli api-server)")
    a = ap.parse_args(argv)
    try:
        return _run(a)
    except (ValueError, OSError) as e:     # a refusal or a wrong file: the message, not a Python traceback (F29)
        print(f"kicad-placement: error: {e}", file=sys.stderr)
        return 2


def _run(a) -> int:
    if a.command == "apply":
        rep = actions.apply(a.board, a.proposal, a.socket, a.force, a.save_as)
        json.dump(rep.to_dict(), sys.stdout, ensure_ascii=False, indent=1)
        print()
        return 0 if rep.ok else 1
    rules = actions.read_rules(a.rules)
    if a.command == "place":
        movable = set(a.movable.split(",")) if a.movable else None
        res, after = actions.place(a.board, rules, movable, a.json, a.png, a.conservative, a.threshold, a.force)
        for c in res["placed"]:
            if c["ref"] not in res["unchanged"]:
                print(f"{c['ref']:8s} ({c['x']:8.3f}, {c['y']:8.3f}) {c['angle']:5.0f}°  Δ {c['d_mm']:6.2f} mm "
                      f"{c['d_deg']:4.0f}°   {c['reason']}")
        print(f"changed {res['changed']}, unchanged {len(res['unchanged'])}")
        for r in res["no_room"]:
            print(f"no room: {r}: {res['no_room_why'].get(r) or '?'}")
        _warnings(after)
        return 0
    if a.command == "orient":
        only = set(a.only.split(",")) if a.only else None
        res, after = actions.orient(a.board, rules, only, a.json, a.png)
        for c in res["rotations"]:
            print(f"{c['ref']:8s} {c['angle_before']:6.0f}° → {c['angle_after']:4.0f}°   cost {c['cost_before']} → "
                  f"{c['cost_after']}   {c['reason']}")
            print(f"           before: {c['detail_before']}\n           now:    {c['detail_after']}")
        _warnings(after)
        return 0
    rep = actions.measure(a.board, rules, a.json, a.png)
    json.dump(rep.summary(), sys.stdout, ensure_ascii=False, indent=1)
    print()
    _warnings(rep)
    return 0


def _warnings(rep) -> None:
    for a in rep.warnings:                   # to stderr: the normal output may be JSON
        print("warning:", a, file=sys.stderr)


if __name__ == "__main__":
    raise SystemExit(main())
