"""MCP server (stdio) of the placement tool: measure, orient, place, texts, add_rules and apply.

It wraps `actions` (the same as the CLI). The proposals are saved next to the board, in `placement/`:
`<board>.measure.json/.png`, `<board>.orient.json/.png`, `<board>.place.json/.png`, `<board>.texts.json` (each call overwrites the last one).
The rules, if not given, are looked for in `placement/<board>.rules.json`.
The tools return a summary and the paths; the image does not go in the answer (the PNG is read when asked for).
`add_rules` adds to the rules file. Only `apply` touches the board: the one open in KiCad, in one commit and without
saving. It is marked as destructive, so that MCP clients ask for permission every time.

Start: `kicad-placement-mcp` (or `python -m kicad_placement.mcp_server`; after `pip install kicad-placement-mcp`).
"""
from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp_types import ToolAnnotations

from . import actions
from .rules import FORMAT

INSTRUCTIONS = """\
Component placement tool for KiCad boards (.kicad_pcb). Workflow:
1. `measure`: metrics and problems of the current placement, and `questions`: what the board does not tell.
2. `place` (places the 2-pad passives around the anchors) or `orient` (only rotates): they propose, they touch nothing.
   Compare the before/after summary and explain to the user what changes and what is still wrong.
   `texts` proposes another place for the reference texts that are wrong on the silkscreen, and no part moves.
3. `apply`: takes the proposal to the board open in KiCad (one commit = one Ctrl+Z; it does not save). Only when the
   user asks for it; KiCad has to be open with the IPC API server enabled and the PCB editor open.
Proposals and views are written to the placement/ folder next to the board. Do not look at the image (PNG) unless the
user asks for it.
Each of the `questions` has the possible answers, those that would move a part the most first, and the rule to add for
each. `mm` (on the board) and `schematic_mm` are hints, not answers. Look first in the schematic and the datasheets, and
add the rule of what they say with `add_rules`, with the reason. Ask the user only what they do not say. Parts in the same
question may have different answers. If what the tool took is right, or no answer fits, put the part in "settled" with the
reason. `place` from scratch may ask more than `measure`, as it does not look at where the parts were: add those rules too
and run it again.
A question about a "barrier" is an isolation clearance of the .kicad_dru that the rules do not have. `place` refuses until
one of its answers is added, and "settled" does not close it. Each answer is a side to keep apart from the rest, and one is
enough. Tell the user its `note`, if it has one: where the barrier and the clearance are not the same.
The board's rules (anchors, decoupling, constraints, isolation barriers) go in placement/<board>.rules.json (format below).
`add_rules` adds "decoupling", "settled" and "constraints" to it. Anchors, exemptions and any change to a rule that is
there are edited in the file, if the user agrees. If `warnings` says the .kicad_dru has a clearance the rules do not cover,
its condition does not tell the sides: fill in the "barrier" it gives and add it before `place`. Any placement the user
considers wrong is a failure of the tool or of the rules: help the user report it
(https://github.com/cvaldess/kicad-placement-mcp/issues) instead of fixing it by hand on the board.

""" + FORMAT

server = MCPServer("kicad-placement", instructions=INSTRUCTIONS)

_PROPOSES = ToolAnnotations(read_only_hint=False, destructive_hint=False, idempotent_hint=True, open_world_hint=False)


QUESTIONS = 10       # in the answer of a tool


@contextmanager
def _clear_errors():
    """Expected errors reach Claude with their message (the SDK hides the message of any other exception)."""
    try:
        yield
    except ToolError:
        raise
    except (ValueError, KeyError, OSError, RuntimeError) as e:
        raise ToolError(f"{type(e).__name__}: {e}") from e


def _board(board: str) -> Path:
    p = Path(board).expanduser()
    if p.suffix == ".kicad_pro":
        p = p.with_suffix(".kicad_pcb")
    if p.suffix != ".kicad_pcb":
        raise ValueError(f"expected the path of a .kicad_pcb, not '{board}'")
    if not p.is_file():
        raise FileNotFoundError(f"{p} does not exist")
    return p.resolve()


def _outputs(p: Path, action: str) -> tuple[Path, Path]:
    d = p.parent / "placement"
    d.mkdir(exist_ok=True)
    return d / f"{p.stem}.{action}.json", d / f"{p.stem}.{action}.png"


def _rules_path(p: Path) -> Path:
    return p.parent / "placement" / f"{p.stem}.rules.json"


def _rules(p: Path, rules: str | None) -> tuple[dict | None, str | None]:
    r = Path(rules).expanduser() if rules else _rules_path(p)
    if rules and not r.is_file():
        raise FileNotFoundError(f"the rules file {r} does not exist")
    return (actions.read_rules(r), str(r)) if r.is_file() else (None, None)


def _questions(rep) -> dict:
    """The questions that matter the most; the rest are in the JSON (a demo board of KiCad has 30)."""
    more = len(rep.questions) - QUESTIONS
    return {"questions": rep.questions[:QUESTIONS]} | ({"more_questions": f"{more} more in the JSON"} if more > 0 else {})


def _refs(text: str | None) -> set[str] | None:
    return {x.strip() for x in text.split(",") if x.strip()} if text else None


@server.tool(annotations=_PROPOSES)
def measure(board: str, rules: str | None = None) -> dict:
    """Measures the placement of a board: overlaps, edge, decoupling, the rules' constraints, route lengths and
    the silkscreen: the reference texts that clash or are outside the board, and the parts with no mark of pin 1.

    board: path of the .kicad_pcb. rules: path of the rules JSON (default: placement/<board>.rules.json if it exists;
    its format is in the server instructions, and a wrong key is an error that names it).
    Returns the summary, the problems (one line each), warnings, questions and the paths of the JSON report and the PNG
    view.
    """
    with _clear_errors():
        p = _board(board)
        r, r_path = _rules(p, rules)
        j, png = _outputs(p, "measure")
        rep = actions.measure(p, r, j, png)
        return {"board": str(p), "rules": r_path, "summary": rep.summary(), "problems": actions.problems(rep),
                "warnings": rep.warnings, **_questions(rep), "json": str(j), "png": str(png)}


@server.tool(annotations=_PROPOSES)
def orient(board: str, rules: str | None = None, only: str | None = None) -> dict:
    """Proposes rotations of the 2-pad passives, decided by local routing. Does not touch the board.

    board: path of the .kicad_pcb. rules: as in `measure`. only: comma-separated references (the rest is not rotated).
    Returns the rotations, the reference texts that `apply` will move or leave clashing (as in `place`), the before/after
    summary, the problems left and the paths; the JSON is the proposal that `apply` reads.
    """
    with _clear_errors():
        p = _board(board)
        r, r_path = _rules(p, rules)
        j, png = _outputs(p, "orient")
        res, after = actions.orient(p, r, _refs(only), j, png)
        rotations = [f"{g['ref']} {g['angle_before']:g}° → {g['angle_after']:g}°: {g['reason']}" for g in res["rotations"]]
        return {"board": str(p), "rules": r_path, "rotations": rotations, "texts_moved": res["texts_moved"],
                "texts_no_room": res["texts_no_room"], "summary": res["summary"],
                "problems": actions.problems(after), "warnings": after.warnings, **_questions(after),
                "proposal": str(j), "png": str(png)}


@server.tool(annotations=_PROPOSES)
def place(board: str, rules: str | None = None, movable: str | None = None, conservative: bool = False,
          threshold: float | None = None, force: bool = False) -> dict:
    """Places the 2-pad passives around the anchors (nothing else moves). Does not touch the board.

    board: path of the .kicad_pcb. rules: as in `measure`. movable: comma-separated references (default: every 2-pad
    passive that is not an anchor). conservative: start from the current placement; what already complies stays and
    only what breaks something or gains more than `threshold` mm of cost (default 3) moves, or up to 0.3 mm to give a
    way out to a pad that has none: for hand placements.
    force: place even if the .kicad_dru has an isolation clearance the rules do not cover (by default it refuses).
    It may take a few minutes on large boards.
    Returns the parts that change (with how much they move), those that stay, those with no room, those waiting (from
    scratch, what goes with an IC or a connector still outside the board stays where it is until the user places that
    one), the before/after summary, the problems left, the questions and the paths; the JSON is the proposal that
    `apply` reads. texts_moved: the parts whose reference text would clash on the silkscreen and gets another place next
    to them; `apply` moves it too, and the summary counts on it. texts_no_room: those left clashing, with no place; tell
    the user, who decides whether to make them smaller or hide them.
    """
    with _clear_errors():
        p = _board(board)
        r, r_path = _rules(p, rules)
        j, png = _outputs(p, "place")
        res, after = actions.place(p, r, _refs(movable), j, png, conservative, threshold, force)
        changed = [f"{c['ref']} ({c['x']:.3f}, {c['y']:.3f}) {c['angle']:g}° ← {c['d_mm']:.2f} mm, "
                   f"{c['d_deg']:g}°, cost {c['cost']['before']:g} → {c['cost']['after']:g}: {c['reason']}"
                   for c in res["placed"] if c["ref"] not in res["unchanged"]]
        return {"board": str(p), "rules": r_path, "changed": changed, "unchanged": res["unchanged"],
                "no_room": [f"{r}: {res['no_room_why'].get(r) or 'no room'}" for r in res["no_room"]],
                "waiting": [f"{r}: {why}" for r, why in res["waiting"].items()],
                "texts_moved": res["texts_moved"], "texts_no_room": res["texts_no_room"],
                "summary": res["summary"], "problems": actions.problems(after), "warnings": after.warnings,
                **_questions(after),
                "proposal": str(j), "png": str(png)}


@server.tool(annotations=_PROPOSES)
def texts(board: str) -> dict:
    """Finds another place, next to their part, for the reference texts that clash on the silkscreen, are outside the board or
    are covered by another part. No part moves, and the texts with nothing wrong stay. Does not touch the board.

    board: path of the .kicad_pcb. For a board that is already placed: `place` and `orient` look after the texts that clash
    because of what they move. The reference of a locked part moves too, unless the text itself is locked.
    Returns the texts to move and what was wrong with each, those with no place next to their part (texts_no_room: the user
    decides whether to make them smaller or hide them), those that are wrong and not touched, and why (not_touched), the
    before/after summary ("covered" is not in the DRC, nor in `measure`), the problems left and the path of the JSON: the
    proposal that `apply` reads.
    """
    with _clear_errors():
        p = _board(board)
        j, _ = _outputs(p, "texts")
        res, after = actions.texts(p, j)
        moved = [f"{t['ref']} ({t['x']:.3f}, {t['y']:.3f}) {t['angle']:g}° ← ({t['from'][0]:.3f}, {t['from'][1]:.3f}) "
                 f"{t['from'][2]:g}°: {t['why']}" for t in res["texts"]]
        return {"board": str(p), **res, "texts": moved, "problems": actions.problems(after), "warnings": after.warnings,
                "proposal": str(j)}


@server.tool(annotations=_PROPOSES)      # (it only adds, and twice is the same as once)
def add_rules(board: str, new: list[dict], rules: str | None = None) -> dict:
    """Adds rules to the rules file of the board, such as those in the answers of `questions`. Does not touch the board.

    board: path of the .kicad_pcb. new: a list of {"rule": …, "why": …}. "rule" is as it comes in the answer, for example
    {"decoupling": {"C8": "U3:16"}}, {"constraints": [{"type": "near", "a": "R27", "b": "Q1:1", "max": 5}]} or
    {"settled": {"R27": "the reason"}}; it may leave out some of the parts of the question. "why" is where the answer comes
    from (the datasheet, the schematic, the user); "settled" has it inside and needs no other. rules: path of the rules
    JSON (default: placement/<board>.rules.json, made if there is none).
    It never changes or removes a rule. If one of them names something that is not on the board, or contradicts a rule that
    is there, none is added and the error says why: tell the user, who decides which one stays.
    Returns the rules added, those that were there already and the path. Then run `measure` or `place` again.
    """
    with _clear_errors():
        p = _board(board)
        if rules and not Path(rules).expanduser().is_file():
            raise FileNotFoundError(f"the rules file {rules} does not exist")
        return {"board": str(p), **actions.add_rules(p, new, Path(rules).expanduser() if rules else _rules_path(p))}


@server.tool(annotations=ToolAnnotations(read_only_hint=False, destructive_hint=True, idempotent_hint=False,
                                         open_world_hint=False))
def apply(board: str, proposal: str, force_routed: bool = False, force_mismatched: bool = False,
          keep_texts: bool = False) -> dict:
    """Takes a proposal from `place`, `orient` or `texts` to the board open in KiCad, in one commit (one Ctrl+Z undoes it).

    It does not save: saving is the user's decision. Only when the user asks for it. Needs KiCad open with the IPC API
    server enabled and the PCB editor open with that board. It refuses if the open board does not match the file
    (`mismatched`) or if a part that changes has tracks connected (`routed`: they would be left unconnected).
    board: the .kicad_pcb that was measured (the same one KiCad has open). proposal: the JSON returned by `place`,
    `orient` or `texts`. force_routed: apply even if parts leave their tracks behind. force_mismatched: apply even if the open
    board is not as the file says; parts moved by hand that the proposal leaves or only rotates go back to where the
    file has them. Each one only if the user accepts that very thing, after seeing the list: accepting the tracks does
    not accept the mismatch. keep_texts: leave every reference text as it is from its part, for a user who places them by
    hand; by default those that clash because of what has moved get another place next to their part.
    Returns the report: applied, refused (which of the two stopped it, if any), locked_refs, read-back check pad by pad.
    texts_moved, texts_no_room: the references with another place, and those left clashing because there is none. With a
    proposal of `texts` no part moves: `applied` is empty, and the open board has to match the file in the texts too.
    moved_back: parts of `applied` that had been moved by hand and are back where the file has them; tell the user.
    Parts turned 45° (next to an IC turned 45°) are applied too; their courtyard and Fab rectangles become polygons of
    the same shape.
    library_mismatch_risk: parts turned to or from an angle that is not a multiple of 90°, or with a polygon that
    repeats a point, which KiCad drops, or with pads joined on purpose whose group KiCad writes another way, "1, 2" for
    "1,2" (ok is not affected; the part looks the same and joins the same pads). In the first case, KiCad's
    API rounds their points to the nm and the DRC may then flag them as different from the library
    (lib_footprint_mismatch; KiCad 10.0.10 and the final KiCad 11 should no longer do so); tell the user to run the DRC
    and, if it flags them, Update Footprints from Library on those parts without ticking any "Reset".
    lost_models: parts left without their 3D models (ok: false; fix in KiCad: Update Footprints from Library, only
    "Reset 3D models"). changed_footprints: parts whose footprint, seen from the part itself, did not stay identical
    (ok: false; the DRC would flag them as different from the library; fix in KiCad: Update Footprints from Library
    without ticking any "Reset").
    """
    with _clear_errors():
        p = _board(board)
        if not Path(proposal).expanduser().is_file():
            raise FileNotFoundError(f"the proposal {proposal} does not exist")
        from kipy.errors import ApiError, ConnectionError as NoConnection
        try:
            rep = actions.apply(p, Path(proposal).expanduser(), force_routed=force_routed,
                                force_mismatched=force_mismatched, keep_texts=keep_texts)
        except NoConnection as e:
            raise RuntimeError(f"no connection with KiCad ({e}): is it open, with the API server enabled "
                               "(Preferences > Plugins)?") from e
        except ApiError as e:
            raise RuntimeError(f"KiCad answers but does not give the board ({e}): is the PCB editor open?") from e
        return {"board": str(p), **rep.to_dict()}


def main() -> None:
    server.run("stdio")


if __name__ == "__main__":
    main()
