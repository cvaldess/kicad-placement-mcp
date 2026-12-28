"""The rules file (`placement/<board>.rules.json`): its format, and the check that a file follows it.

Keys the tool did not know used to be ignored without a word, so a misspelt rule looked accepted (F29: an assistant
wrote `{"barriers": [{"dru": "barrera_tc"}]}`, the file loaded as valid rules and `place` kept refusing for the missing
barrier, with no clue of what was wrong). Now every key is known: the error names what it does not understand and shows
what it expects. `FORMAT` is the short description the MCP server gives the assistant.
"""
from __future__ import annotations

import json

_NUM = "a number"
_STR = "a string"
_STRS = "a string or a list of strings"
_LIST = "a list of strings"
_RECT = "[x0, y0, x1, y1]"

TOP = {"anchors": _LIST, "movable": _LIST, "decoupling": 'an object such as {"C8": "U3:16"}',
       "decoupling_exempt": _LIST, "overlap_exempt": "a list", "edge_exempt": _LIST, "edge_mm": _NUM,
       "settled": 'an object such as {"R27": "why"}', "constraints": "a list of objects, each with a \"type\""}

# type → (required keys, optional keys, example). A tuple of keys in `required` means "at least one of them".
TYPES: dict[str, tuple[dict, dict, str]] = {
    "near": ({"a": _STR, "b": _STR, "max": _NUM}, {},
             '{"type": "near", "a": "C19", "b": "D3", "max": 1.5}'),
    "separate": ({"a": _STRS, "b": _STRS, "min": _NUM}, {},
                 '{"type": "separate", "a": ["J7:1", "J7:2"], "b": ["*"], "min": 2.0}'),
    "outside": ({("footprint", "rect"): None}, {"footprint": _STR, "rect": _RECT, "margin": _NUM, "refs": _STRS,
                                                 "except": _STRS},
                '{"type": "outside", "footprint": "J7" or "rect": [x0, y0, x1, y1], "margin": 0.5, '
                '"refs": ["C*"], "except": ["J1"]}'),
    "zone": ({"refs": _STRS, "rect": _RECT}, {},
             '{"type": "zone", "refs": ["R1?"], "rect": [x0, y0, x1, y1]}'),
    "edge": ({"ref": _STR, "edge": '"top", "bottom", "left" or "right"'}, {"max": _NUM},
             '{"type": "edge", "ref": "J1", "edge": "left", "max": 1.0}'),
    "side": ({"ref": _STR, "side": '"F" or "B"'}, {},
             '{"type": "side", "ref": "U4", "side": "F"}'),
    "barrier": ({"min": _NUM, ("nets", "footprints", "classes"): None},
                {"nets": _LIST, "footprints": _LIST, "classes": _LIST, "dru": _STRS, "margin": _NUM},
                '{"type": "barrier", "dru": "<.kicad_dru rule>", "min": 3.6, "nets": ["/GND_ISO"], '
                '"footprints": ["U2"], "classes": ["ISO"]}'),
}

FORMAT = """\
Rules file: a JSON object; every key is optional. Distances in mm, edge to edge. References accept * and ? wildcards;
"U2:31" is pad 31 of U2. "source" or any key starting with "_" holds free notes. Unknown keys are an error.
- "anchors": ["C1"] (2-pad parts that must not move), "movable": ["TP3"] (other parts that may move)
- "decoupling": {"C8": "U3:16"} (the pin a capacitor decouples), "decoupling_exempt": ["U10:5"]
- "overlap_exempt": ["J7", "J2–J3"], "edge_exempt": ["J1"], "edge_mm": 0.5
- "settled": {"R27": "why"} (parts whose question is closed: what the tool does with them is right)
- "constraints": a list of objects, each with a "type":
""" + "\n".join(f"  {ex}" for _, _, ex in TYPES.values()) + """
A barrier comes from an isolation clearance rule of the .kicad_dru: "dru" is the rule's name, "min" its clearance, and
"nets", "footprints" and net "classes" those of one side of its condition (at least one of the three)."""


def _kind(v, expected: str) -> bool:
    if expected == _NUM:
        return isinstance(v, (int, float)) and not isinstance(v, bool)
    if expected == _STR:
        return isinstance(v, str)
    if expected == _STRS:
        return isinstance(v, str) or isinstance(v, list) and all(isinstance(x, str) for x in v)
    if expected == _LIST:
        return isinstance(v, list) and all(isinstance(x, str) for x in v)
    if expected == _RECT:
        return isinstance(v, list) and len(v) == 4 and all(_kind(x, _NUM) for x in v)
    if expected.startswith("an object"):
        return isinstance(v, dict) and all(isinstance(x, str) for x in v.values())
    if expected.startswith("a list"):
        return isinstance(v, list)
    return v in [x.strip('"') for x in expected.replace(" or ", ", ").split(", ")]      # one of the quoted values


def _q(k) -> str:
    return json.dumps(k, ensure_ascii=False)


def is_note(k: str) -> bool:
    return k == "source" or k.startswith("_")


def _constraint(i: int, c) -> str | None:
    if not isinstance(c, dict):
        return f"constraint {i} is not an object"
    t = c.get("type")
    if not isinstance(t, str) or t not in TYPES:
        what = "has no \"type\"" if t is None else f"has an unknown \"type\": {_q(t)}"
        return f"constraint {i} {what} (expected {', '.join(TYPES)})"
    required, optional, example = TYPES[t]
    errs = []
    for k in required:
        if isinstance(k, tuple):
            if not any(x in c for x in k):
                errs.append(f"needs at least one of {', '.join(map(_q, k))}")
        elif k not in c:
            errs.append(f"is missing {_q(k)}")
    known = {k for k in required if isinstance(k, str)} | set(optional) | {"type"}
    for k, v in c.items():
        if k not in known and not is_note(k):
            errs.append(f"has an unknown key {_q(k)}")
        elif (kind := required.get(k) or optional.get(k)) and not _kind(v, kind):
            errs.append(f"{_q(k)} must be {kind}")
    return f"constraint {i} ({t}) {', '.join(errs)}; expected {example}" if errs else None


def check(rules) -> list[str]:
    """What is wrong in the rules (empty if nothing)."""
    if not isinstance(rules, dict):
        return ["the rules must be a JSON object, such as {\"anchors\": [\"C1\"], \"constraints\": [...]}"]
    errs = []
    for k, v in rules.items():
        if k not in TOP and not is_note(k):
            hint = " (barriers go in \"constraints\", each with \"type\": \"barrier\")" if k.startswith("barrier") else \
                f" (constraints go in \"constraints\", each with \"type\": \"{k}\")" if k in TYPES else ""
            errs.append(f"unknown key {_q(k)}{hint}; expected {', '.join(TOP)}")
        elif k in TOP and not _kind(v, TOP[k]):
            errs.append(f"{_q(k)} must be {TOP[k]}")
    if isinstance(rules.get("constraints"), list):
        errs += [e for i, c in enumerate(rules["constraints"], 1) if (e := _constraint(i, c))]
    return errs
