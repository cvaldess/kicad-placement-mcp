"""Adds rules to the rules file of a board, such as the ones that come with the answers of `questions` (F93).

The assistant used to edit the file by hand. `add` takes a list of `{"rule": {"decoupling": {"C8": "U3:16"}}, "why": "…"}`
and either adds them all or none:

- A rule that names a part, a pad or a net that is not on the board is refused, and so is a capacitor that is not on the
  net of its pin.
- Nothing that is in the file is taken away or changed. A rule that contradicts one of them is refused (`_clash`), and one
  that is already there is not repeated.
- The text is not written again: the new rules are put in it with the layout of what is around them.

The reason goes in the constraint itself, in "_why". A "decoupling" only holds the pin, so its reason goes in a "_why" of
the file, by capacitor; the reason of a "settled" is its value. Anchors and exemptions are not added here: they silence
what the tool checks, so they are left to whoever edits the file.
"""
from __future__ import annotations

import copy
import fnmatch
import json
import re
from itertools import count

import shapely

from .actions import who
from .model import Board, is_ground
from .rules import check, is_note
from .verify import decoupling_warnings, is_connector, mark_switch

ADDS = ("decoupling", "settled", "constraints")
EXAMPLE = '{"rule": {"decoupling": {"C8": "U3:16"}}, "why": "U3 datasheet, section 8"}'
LIMIT = {"near": "max", "separate": "min", "edge": "max", "side": "side"}      # what two rules on the same cannot differ in


def add(board: Board, text: str | None, new) -> tuple[str, list[str], list[str]]:
    """The text of the rules file with the rules of `new` in it, what was added and what was there already. `text`: that of
    a file that follows the format, or None if there is none. A ValueError says all that is wrong, if anything is."""
    board = mark_switch(board)
    now = json.loads(text) if text is not None else {}
    pieces, errs = _pieces(new)
    out, added, there = text if text is not None else "{\n}\n", [], []
    for kind, key, value, why in pieces:
        name = f"decoupling {key} → {value}" if kind == "decoupling" else f"settled {key}" if kind == "settled" \
            else f"{value['type']} {who(value)}"
        if wrong := _not_there(board, kind, key, value):
            errs.append(f"{name}: {wrong}")
        elif _already(now, kind, key, value):
            there.append(name)
        elif wrong := _clash(board, now, kind, key, value):
            errs.append(f"{name}: {wrong}")
        else:
            if kind == "constraints" and "_why" not in value:
                value = {**value, "_why": why}
            puts = [(kind, key, value)]
            if kind == "decoupling":
                puts.append((_why_key(now, key), key, why))
            for k, sub, v in puts:
                now = _with(now, k, sub, v)
                out = _insert(out, k, sub, v)
            added.append(name)
    if errs:
        raise ValueError("nothing added: " + "; ".join(errs))
    if json.loads(out) != now:                                  # should never happen: better not to write it
        raise RuntimeError("nothing added: the rules file would not have come out as it should")
    return out, added, there


def _pieces(new) -> tuple[list[tuple], list[str]]:
    """Each rule on its own, (kind, key, value, why), and what is wrong in how they are given."""
    if not isinstance(new, list) or not new:
        return [], [f"expected a list of rules, each such as {EXAMPLE}"]
    out, errs = [], []
    for i, x in enumerate(new, 1):
        if not isinstance(x, dict) or not isinstance(x.get("rule"), dict) or not x["rule"] or set(x) - {"rule", "why"}:
            errs.append(f"rule {i} must be such as {EXAMPLE}")
            continue
        rule, why = x["rule"], x.get("why")
        if others := [k for k in rule if k not in ADDS]:
            errs.append(f"rule {i}: {', '.join(map(json.dumps, others))} cannot be added here, only {', '.join(ADDS)}"
                        " (the reason goes in \"why\"; anchors and exemptions, in the file by hand)")
        elif wrong := check(rule):
            errs.append(f"rule {i}: {'; '.join(wrong)}")
        elif not (isinstance(why, str) and why.strip()) and (set(rule) - {"settled"} or why is not None):
            errs.append(f"rule {i} needs its reason in \"why\", such as {EXAMPLE}")
        elif blank := [r for r, v in rule.get("settled", {}).items() if not v.strip()]:
            errs.append(f"rule {i}: \"settled\" {', '.join(blank)} needs its reason, such as {{\"R27\": \"why\"}}")
        else:
            out += [(k, ref, v, why) for k in ADDS[:2] for ref, v in rule.get(k, {}).items()]
            out += [("constraints", None, c, why) for c in rule.get("constraints", [])]
    return out, errs


# ------------------------------------------------------------------ what the board has

def _pattern(name: str) -> bool:
    return bool(set("*?[") & set(name))


def _missing(board: Board, name: str, patterns: bool) -> str | None:
    hs = board.by_ref()
    ref, _, n = name.partition(":")
    if patterns and not n and _pattern(name):
        return None if any(fnmatch.fnmatchcase(r, name) for r in hs) else f"no part on the board is {name}"
    if ref not in hs:
        return f"{ref} is not on the board"
    return None if not n or any(p.number == n for p in hs[ref].pads) else f"{name} is not a pad on the board"


def _not_there(board: Board, kind: str, key: str | None, value) -> str | None:
    """What the rule names that the board does not have (`verify.applicable` leaves those rules out with a warning), and why
    a capacitor cannot go with its pin."""
    if kind == "decoupling":
        return next((w.split(": ", 1)[1].removesuffix("; not applied").removesuffix("; check it")
                     for w in decoupling_warnings(board, {"decoupling": {key: value}})), None)
    if kind == "settled":
        return _missing(board, key, True)
    t, c = value["type"], value
    exact = {"near": ("a", "b"), "outside": ("footprint",), "edge": ("ref",), "side": ("ref",), "barrier": ("footprints",)}
    said = [_missing(board, x, False) for k in exact.get(t, ()) for x in _names(c.get(k))]
    said += [_missing(board, x, True) for k in {"separate": ("a", "b"), "outside": ("refs", "except"),
                                                "zone": ("refs",)}.get(t, ()) for x in _names(c.get(k))]
    if t == "barrier":
        nets = board.nets()
        said += [None if any(fnmatch.fnmatchcase(n, x) for n in nets) else f"no net on the board is {x}"
                 for x in c.get("nets", [])]
        said += [None if x in board.net_class.values() else f"no net on the board is of the class {x}"
                 for x in c.get("classes", [])]
    if t == "edge" and board.outline is None:
        said.append("the board has no outline")
    return ", ".join(dict.fromkeys(x for x in said if x)) or None


def _names(v) -> list[str]:
    return [] if v is None else [v] if isinstance(v, str) else v


# ------------------------------------------------------------------ what the rules already say

def _plain(c: dict) -> dict:
    """A constraint without its notes, to compare it with another."""
    out = {k: sorted(_names(v)) if k in ("refs", "except", "nets", "footprints", "classes") or
           c["type"] == "separate" and k in "ab" else v for k, v in c.items() if not is_note(k)}
    if c["type"] == "near":
        out["ends"] = sorted((out.pop("a"), out.pop("b")))
    if c["type"] == "edge":
        out.setdefault("max", 1.0)
    return out


def _already(now: dict, kind: str, key: str | None, value) -> bool:
    """Whether the rule is in the file. The reason does not count: the one that is there stays."""
    if kind == "constraints":
        return any(_plain(c) == _plain(value) for c in now.get(kind, []))
    return key in now.get(kind, {}) and (kind == "settled" or now[kind][key] == value)


def _clash(board: Board, now: dict, kind: str, key: str | None, value) -> str | None:
    """The rule of the file, or of those added before it, that says otherwise."""
    then = _with(now, kind, key, value)
    if kind == "decoupling":
        if key in now.get(kind, {}):
            return f"the rules already have {key} → {now[kind][key]}"
        if s := _settled(now, key):
            return f"{key} is in \"settled\" ({s})"
        return _tied_elsewhere(board, now, then, key)
    if kind == "settled":
        return next((f"there is already a rule for {c}: {c} → {pin}" for c, pin in now.get("decoupling", {}).items()
                     if fnmatch.fnmatchcase(c, key)), None) \
            or next((f"there is already a rule for {r}: near {who(c)}" for c in now.get("constraints", [])
                     for r in _answers(board, c) if fnmatch.fnmatchcase(r, key)), None)
    mine, t = _plain(value), value["type"]
    if lim := LIMIT.get(t):
        for c in now.get(kind, []):
            p = _plain(c)
            if c["type"] == t and p[lim] != mine[lim] and {**p, lim: 0} == {**mine, lim: 0}:
                return f"the rules already have it with \"{lim}\": {json.dumps(p[lim])}"
    if t == "near":
        for r in _answers(board, value):
            if s := _settled(now, r):
                return f"{r} is in \"settled\" ({s})"
        for r in dict.fromkeys(str(value[k]).partition(":")[0] for k in "ab"):
            if wrong := _tied_elsewhere(board, now, then, r):
                return wrong
    for c in now.get(kind, []):
        near, sep = (value, c) if t == "near" else (c, value)
        if (near["type"], sep["type"]) == ("near", "separate") and _apart(board, near, sep):
            return f"the rules already have {c['type']} {who(c)} with \"{LIMIT[c['type']]}\": {c[LIMIT[c['type']]]}"
    return None


def _settled(now: dict, ref: str) -> str | None:
    return next((k for k in now.get("settled", {}) if fnmatch.fnmatchcase(ref, k)), None)


def _answers(board: Board, c: dict) -> list[str]:
    """The parts whose question a "near" answers: those it ties to an IC, a transistor or a connector."""
    if c["type"] != "near":
        return []
    hs = board.by_ref()
    a, b = (str(c[k]).partition(":")[0] for k in "ab")
    return [x for x, y in ((a, b), (b, a)) if y in hs and (hs[y].size > 2 or is_connector(hs[y]))]


def _tied_elsewhere(board: Board, now: dict, then: dict, ref: str) -> str | None:
    """A capacitor whose "decoupling" is one pin and whose "near" are all to others of its net, because of the new rule. One
    to its ground, to an inductor or to a connector says nothing about whose it is."""
    def other(rules: dict) -> tuple[str, list[str]] | None:
        h, hs, dest = board.by_ref().get(ref), board.by_ref(), rules.get("decoupling", {}).get(ref)
        if h is None or dest is None:
            return None
        nets, at = {p.net for p in h.pads if p.net and not is_ground(p.net)}, []
        for c in rules.get("constraints", []):
            if c["type"] != "near":
                continue
            for mine, to in ((c["a"], c["b"]), (c["b"], c["a"])):
                ic, _, n = to.partition(":")
                if mine.partition(":")[0] == ref and ic in hs and hs[ic].size > 2 and not is_connector(hs[ic]) \
                        and any(p.net in nets and n in ("", p.number) for p in hs[ic].pads):
                    at.append(to)
        return (dest, at) if at and not {dest, dest.partition(":")[0]} & set(at) else None

    if (found := other(then)) and not other(now):
        dest, at = found
        return f"the rules would have it both at {dest} and near {', '.join(dict.fromkeys(at))}"
    return None


def _apart(board: Board, near: dict, sep: dict) -> bool:
    """Whether the two cannot be met at once. A "near" to a whole part measures from its outline and a "separate" from its
    copper, so there is room for both up to how far one is from the other."""
    own = {x.partition(":")[0] for x in _names(sep["a"])}

    def named(specs, end: str, but: set[str]) -> bool:
        ref = end.partition(":")[0]
        return any(sp == end if ":" in sp else ref not in but and fnmatch.fnmatchcase(ref, sp) for sp in _names(specs))

    ends = near["a"], near["b"]
    return any(named(sep["a"], x, set()) and named(sep["b"], y, own) for x, y in (ends, ends[::-1])) \
        and sep["min"] > near["max"] + sum(_outline_to_copper(board, x) for x in ends)


def _outline_to_copper(board: Board, end: str) -> float:
    ref, _, n = end.partition(":")
    h = board.by_ref().get(ref)
    if n:
        return 0.0
    pads = [p.polygon() for p in h.pads if p.copper] if h is not None else []
    if not pads:
        return float("inf")
    edge = shapely.points(shapely.get_coordinates(shapely.segmentize(h.body(0).boundary, 0.1)))
    return float(shapely.distance(edge, shapely.union_all(pads)).max())


# ------------------------------------------------------------------ writing

def _why_key(now: dict, ref: str) -> str:
    """The note that holds the reasons of the "decoupling": "_why", or "_why2"… if that one is something else."""
    return next(k for i in count(1) if (k := "_why" if i == 1 else f"_why{i}") not in now
                or isinstance(now[k], dict) and ref not in now[k])


def _with(rules: dict, kind: str, key: str | None, value) -> dict:
    out = copy.copy(rules)
    out[kind] = [*out.get(kind, []), value] if key is None else {**out.get(kind, {}), key: value}
    return out


_DECODER = json.JSONDecoder()
_SPACE = re.compile(r"[ \t\r\n]*")


def _items(s: str, at: int) -> tuple[list[tuple], int]:
    """The members of the object or the list that opens at `at`, and where it closes. Each: (key, end of the comma or bracket
    before it, start, start of the value, end)."""
    def skip(i: int) -> int:
        return _SPACE.match(s, i).end()

    out, after, i, pairs = [], at + 1, skip(at + 1), s[at] == "{"
    while s[i] not in "]}":
        start, key = i, None
        if pairs:
            key, i = _DECODER.raw_decode(s, i)
            i = skip(skip(i) + 1)                                # the colon
        value = i
        i = _DECODER.raw_decode(s, i)[1]
        out.append((key, after, start, value, i))
        i = skip(i)
        if s[i] == ",":
            after = i + 1
            i = skip(after)
    return out, i


def _insert(s: str, kind: str, key: str | None, value) -> str:
    """`s` with `value` at the end of the list `kind`, or as `key` of the object `kind`, which is added if it is missing."""
    top = _SPACE.match(s).end()
    if kind not in [k for k, *_ in _items(s, top)[0]]:
        s = _append(s, top, kind, [] if key is None else {})
    at = [value for k, *_, value, _ in _items(s, top)[0] if k == kind][-1]     # (if repeated, the last one is what counts)
    return _append(s, at, key, value)


def _append(s: str, at: int, key: str | None, value) -> str:
    """`s` with one more member at the end of the object or the list that opens at `at`, laid out as the one before it."""
    top = _SPACE.match(s).end()
    first = _items(s, top)[0]
    lead = s[top + 1:first[0][2]] if first else ""
    unit = lead.rpartition("\n")[2] if "\n" in lead else "  "
    nl = "\r\n" if "\r\n" in s else "\n"
    items, close = _items(s, at)

    def indent(i: int) -> str:
        return re.match(r"[ \t]*", s[s.rfind("\n", 0, i) + 1:]).group()

    if items:
        _, sep, start, val, end = items[-1]
        gap = s[sep:start] if "\n" in s[sep:start] else " "
        body = json.dumps(value, ensure_ascii=False, indent=unit if "\n" in s[val:end] else None)
        body = body.replace("\n", nl + indent(end))
        before, after = s[:end] + "," + gap, s[end:]
    else:
        lines = "\n" in s[top:s.rindex("}")] or not first
        gap = nl + indent(at) + unit if lines else ""
        body = json.dumps(value, ensure_ascii=False)
        before, after = s[:at + 1] + gap, (nl + indent(at) if lines else "") + s[close:]
    return before + ("" if key is None else json.dumps(key, ensure_ascii=False) + ": ") + body + after
