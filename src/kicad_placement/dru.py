"""The isolation clearances of the .kicad_dru: which ones need a "barrier" in the rules, and which one (F94).

`place` refuses while one of them has no "barrier". Only its name and its distance used to be read, so:

- It also refused for a clearance that has nothing to do with where the parts are, and there was no sensible barrier to
  write: one between copper and a zone, whose fill keeps away on its own, or one between two pads of the same part.
  `about_placement` leaves those out.
- The assistant had to translate the condition. `sides` finds the side to isolate, and checks on the pads of the board that
  the barrier keeps apart all that the condition does. What it asks for in excess is said with it.

What is not understood counts as "it could be": with a doubt, `place` goes on refusing.

Conditions are read as KiCad 10 does, tried with its DRC: A and B are interchangeable, `||` goes before `&&`, `==` takes
wildcards and ignores case, `memberOfFootprint` and `hasNetclass` take wildcards but not another case, and a net with a net
class is in Default as well.
"""
from __future__ import annotations

import fnmatch
import glob
import json
import re
from functools import lru_cache
from pathlib import Path
from typing import NamedTuple

from . import sexpr as sx
from .barriers import Barrier
from .model import Board

ISOLATION = 1.0      # mm: from this clearance on, a rule separates two parts of the circuit
MANY = 20            # parts named in a condition: with more, whether both items can be of the same one is not looked at


def clearances(text: str, min_mm: float = ISOLATION) -> tuple[dict[str, float], dict[str, str]]:
    """The rules of a .kicad_dru with `(constraint clearance (min X))` ≥ `min_mm` that depend on where the parts are:
    name → mm, and name → condition."""
    lines = [ln for ln in text.splitlines() if not ln.lstrip().startswith("#")]
    root = sx.parse("(dru " + "\n".join(lines) + ")")
    mm, conditions = {}, {}
    for r in sx.children(root, "rule"):
        condition = sx.value(r, "condition", "")
        for c in sx.children(r, "constraint"):
            m = sx.child(c, "min")
            if len(c) > 1 and c[1] == "clearance" and m is not None and (v := _mm(m[1])) is not None and v >= min_mm \
                    and about_placement(condition):
                mm[r[1]], conditions[r[1]] = v, condition
    return mm, conditions


def _mm(v: str) -> float | None:
    for suf, k in (("mm", 1.0), ("mil", 0.0254), ("in", 25.4), ("um", 0.001)):
        if v.endswith(suf):
            try:
                return float(v[: -len(suf)]) * k
            except ValueError:
                return None
    try:
        return float(v)
    except ValueError:
        return None


# ------------------------------------------------------------------ the condition

_TOKEN = re.compile(r"\s*(?:'([^']*)'|([A-Za-z_]\w*)|(\d[\w.]*)|(&&|\|\||[=!<>]=|[()!<>,.+\-*/]))")

# A node: ("and" | "or", [nodes]), ("not", node), ("is", property, text) for ==, ("same", property) for A.x == B.x,
# ("call", item, function, text) and ("?", items) for what is not understood. A property is (item, name in lower case).


class _Unreadable(Exception):
    pass


@lru_cache(maxsize=256)
def parse(condition: str):
    """The tree of a condition, or None if it cannot be read."""
    tokens, i = [], 0
    condition = condition.strip()
    while i < len(condition):
        if not (m := _TOKEN.match(condition, i)):
            return None
        tokens.append((("text", "name", "number", "op")[m.lastindex - 1], m.group(m.lastindex)))
        i = m.end()
    try:
        tree, i = _all(tokens, 0)
    except _Unreadable:
        return None
    return tree if i == len(tokens) and tree[0] not in ("text", "prop") else None


def _at(tokens, i: int, *ops: str) -> str | None:
    return tokens[i][1] if i < len(tokens) and tokens[i][0] == "op" and tokens[i][1] in ops else None


def _chain(tokens, i: int, op: str, kind: str, part):
    out, i = part(tokens, i)
    several = [out]
    while _at(tokens, i, op):
        out, i = part(tokens, i + 1)
        several.append(out)
    return (several[0] if len(several) == 1 else (kind, several)), i


def _all(tokens, i: int):
    return _chain(tokens, i, "&&", "and", _any)              # `||` goes first: a && b || c is a && (b || c)


def _any(tokens, i: int):
    return _chain(tokens, i, "||", "or", _comparison)


def _comparison(tokens, i: int):
    left, i = _term(tokens, i)
    while _at(tokens, i, "+", "-", "*", "/"):
        right, i = _term(tokens, i + 1)
        left = ("?", _items(left) | _items(right))
    if not (op := _at(tokens, i, "==", "!=", "<", ">", "<=", ">=")):
        return left, i
    right, i = _comparison(tokens, i + 1)
    if left[0] == "text":
        left, right = right, left
    node = ("?", _items(left) | _items(right))
    if op in ("==", "!=") and left[0] == "prop":
        if right[0] == "text":
            node = ("is", left[1:], right[1])
        elif right[0] == "prop" and left[2] == right[2] and {left[1], right[1]} == {"A", "B"}:
            node = ("same", left[2])
    return (("not", node) if op == "!=" and node[0] != "?" else node), i


def _term(tokens, i: int):
    if i >= len(tokens):
        raise _Unreadable
    kind, t = tokens[i]
    if kind == "text":
        return ("text", t), i + 1
    if kind == "number":
        return ("?", frozenset()), i + 1
    if t == "!":
        node, i = _term(tokens, i + 1)
        return ("not", node), i
    if t == "(":
        node, i = _all(tokens, i + 1)
        if not _at(tokens, i, ")"):
            raise _Unreadable
        return node, i + 1
    if kind != "name":
        raise _Unreadable
    if not _at(tokens, i + 1, ".") or i + 2 >= len(tokens) or tokens[i + 2][0] != "name":
        return ("?", frozenset("AB")), i + 1                  # L, the layer
    items, name, i = t, tokens[i + 2][1].lower(), i + 3
    if not _at(tokens, i, "("):
        return (("prop", items, name) if items in ("A", "B") else ("?", frozenset("AB"))), i
    given, i = [], i + 1
    while not _at(tokens, i, ")"):
        node, i = _all(tokens, i)
        given.append(node)
        if _at(tokens, i, ","):
            i += 1
        elif not _at(tokens, i, ")"):
            raise _Unreadable
    if items in ("A", "B") and len(given) == 1 and given[0][0] == "text":
        return ("call", items, name, given[0][1]), i + 1
    return ("?", frozenset(items) & frozenset("AB") or frozenset("AB")), i + 1


def _items(node) -> frozenset[str]:
    """Which of the two items, A and B, a node looks at."""
    kind = node[0]
    if kind in ("and", "or"):
        return frozenset().union(*map(_items, node[1]))
    if kind == "not":
        return _items(node[1])
    if kind == "is":
        return frozenset(node[1][0])
    if kind in ("prop", "call"):
        return frozenset(node[1])
    return {"?": node[1], "same": frozenset("AB")}.get(kind, frozenset())


def _value(node, of) -> bool | None:
    """Whether it holds, or None if that is not known. `of` answers for what is not `&&`, `||` or `!`."""
    if node[0] == "not":
        v = _value(node[1], of)
        return None if v is None else not v
    if node[0] in ("and", "or"):
        ends = node[0] == "or"
        out = not ends
        for x in node[1]:
            if (v := _value(x, of)) is ends:
                return ends
            if v is None:
                out = None
        return out
    return of(node)


@lru_cache(maxsize=4096)
def _pattern(text: str, any_case: bool) -> re.Pattern:
    as_regex = "".join({"*": ".*", "?": "."}.get(c, re.escape(c)) for c in text)
    return re.compile(as_regex, re.S | re.I if any_case else re.S)


def _like(name: str, text: str, any_case: bool) -> bool:
    return _pattern(text, any_case).fullmatch(name) is not None


def about_placement(condition: str) -> bool:
    """Whether the rule can hold between two different parts without one of the items being a zone. If not, it does not
    matter where the parts are."""
    if (tree := parse(condition)) is None:
        return True
    named = {c[3] for c in _calls(tree) if c[2] == "memberoffootprint" and not set("*?:$") & set(c[3])}
    refs = [None, *sorted(named)] if len(named) <= MANY else [None]

    def of(node, at: dict[str, str | None]) -> bool | None:
        if node[0] == "is" and node[1][1] == "type" and _like("Zone", node[2], True) and not _like("Pad", node[2], True):
            return False
        if node[0] == "call" and node[2] == "memberoffootprint" and node[3] in named and len(named) <= MANY:
            return at[node[1]] == node[3]
        return None
    return any(_value(tree, lambda n: of(n, {"A": a, "B": b})) is not False
               for a in refs for b in refs if a is None or a != b)


def _calls(node):
    if node[0] == "call":
        yield node
    for x in node[1] if node[0] in ("and", "or") else [node[1]] if node[0] == "not" else []:
        yield from _calls(x)


# ------------------------------------------------------------------ the side to isolate

class Side(NamedTuple):
    rule: dict                       # the "barrier"
    note: str | None                 # what it does not do as the .kicad_dru says


class Gap(NamedTuple):
    names: list[str]                 # rules of the .kicad_dru with the same answers
    mm: float
    sides: list[Side]                # none if the condition does not tell


class _Item(NamedTuple):
    """The pads of a part on a net: to a condition they are all the same."""
    ref: str
    library: str
    net: str
    net_class: str | None            # None: the net classes are not known (no .kicad_pro)


def gaps(board: Board, rules: dict | None) -> list[Gap]:
    """The clearances of the .kicad_dru that no constraint covers with its "dru", each with the barriers that would."""
    covered: set[str] = set()
    for r in (rules or {}).get("constraints", []):
        d = r.get("dru")
        covered |= {d} if isinstance(d, str) else set(d or [])
    out: list[Gap] = []
    for name, mm in board.dru_clearances.items():
        if name in covered:
            continue
        found = sides(board, mm, board.dru_conditions.get(name, ""))
        same = next((g for g in out if found and (g.mm, g.sides) == (mm, found)), None)     # one per order of A and B
        if same:
            same.names.append(name)
        else:
            out.append(Gap([name], mm, found))
    return [Gap(g.names, g.mm, [Side({"type": "barrier", "dru": g.names[0] if len(g.names) == 1 else g.names, "min": g.mm,
                                      **s.rule}, s.note) for s in g.sides]) for g in out]


def sides(board: Board, mm: float, condition: str) -> list[Side]:
    """The sides that, kept `mm` from everything else, keep apart all that the condition does, first the one that asks for
    the least in excess. If there is none, the one that only leaves out its own nets between them."""
    tree = parse(condition)
    if tree is None:
        return []
    known = bool(board.net_class or board.clearances)
    items = {_Item(h.ref, h.library, p.net, board.net_class.get(p.net, "Default") if known else None)
             for h in board.footprints for p in h.pads if p.copper}
    rules = []
    for named in _named(tree):
        if (r := _side(board, items, named)) and r not in rules:
            rules.append(r)
    if not rules:
        return []
    barriers = [Barrier(board, {"type": "barrier", "min": mm, **r}) for r in rules]
    leaves: list = []
    short = _shorten(tree, leaves)
    # The pads that everything in the condition sees alike, together: a board has thousands, and this leaves a few groups
    groups: dict[tuple, list[_Item]] = {}
    for x in items:
        key = tuple(_value(n, lambda a: _holds(a, x)) for n in leaves), x.net_class, \
            tuple(x.ref in b.footprints or b.net_inside(x.net) for b in barriers)
        groups.setdefault(key, []).append(x)
    pairs = []                                                # (the two groups, whether the rule may hold between them)
    keys = list(groups)
    for i, a in enumerate(keys):
        for b in keys[i:]:
            both = groups[a] + groups[b]
            if len({x.ref for x in both}) > 1 and len({x.net for x in both}) > 1:
                holds = any(_value(short, lambda n: _between(n, p, q)) is not False for p, q in ((a, b), (b, a)))
                pairs.append((a, b, holds))
    whole, partial = [], []
    for k, r in enumerate(rules):
        split = [(a, b, holds) for a, b, holds in pairs if a[2][k] != b[2][k]]
        if not any(holds for *_, holds in split):
            continue
        left_out = [a[2][k] for a, b, holds in pairs if holds and a[2][k] == b[2][k]]
        due, excess = ([(groups[a], groups[b]) if a[2][k] else (groups[b], groups[a]) for a, b, holds in split if holds is h]
                       for h in (True, False))
        size, more = sum(len(a) * len(b) for a, b in excess), _in_excess(excess, due)
        if not left_out:
            whole.append((size, Side(r, more)))
        elif all(left_out):                                   # (between two of the rest, the rule is not about this side)
            less = "it does not keep the nets of this side apart from each other, as the .kicad_dru does"
            partial.append((size, Side(r, f"{less}; {more}" if more else less)))
    return [s for _, s in sorted(whole or partial[:1], key=lambda x: x[0])]


def _shorten(node, leaves: list):
    """The tree with what looks at one item only turned into a leaf, ("leaf", item, number in `leaves`)."""
    if len(at := _items(node)) == 1:
        leaves.append(node)
        return "leaf", *at, len(leaves) - 1
    if node[0] in ("and", "or"):
        return node[0], [_shorten(x, leaves) for x in node[1]]
    return ("not", _shorten(node[1], leaves)) if node[0] == "not" else node


def _between(node, a: tuple, b: tuple) -> bool | None:
    """For two groups as A and B, on different nets: what a leaf was worth in its own, or a comparison of both."""
    if node[0] == "leaf":
        return (a if node[1] == "A" else b)[0][node[2]]
    if node == ("same", "netclass"):
        return None if a[1] is None else a[1] == b[1]
    return False if node in (("same", "net"), ("same", "netname")) else None


def _holds(node, x: _Item) -> bool | None:
    classes = [] if x.net_class is None else [x.net_class, "Default"]          # a net with a class is in Default too
    if node[0] == "is":
        values = {"netname": [x.net], "netclass": classes, "type": ["Pad"]}.get(node[1][1])
        return any(_like(v, node[2], True) for v in values) if values else None
    if node[0] == "call":
        if node[2] == "hasnetclass" and classes:
            return any(_like(c, node[3], False) for c in classes)
        if node[2] == "memberoffootprint" and "$" not in node[3]:
            return _like(x.library if ":" in node[3] else x.ref, node[3], False)
    return None


def _named(node, no: bool = False):
    """What the condition says that an item is, as lists of nodes: one, or those of the same item joined by `||`, such as
    `A.NetName == 'X' || A.NetClass == 'Y'`, and what each part of the `||` says if it looks at both items. What it says that
    an item is not is left out: it is the other side, or an exception. `no`: inside a `!`.

    One part of an `||` about the same item is not a side on its own, even if today the others change nothing on the board:
    after a change in a net class the barrier would fall short, and nothing would say so."""
    if node[0] == "not":
        yield from _named(node[1], not no)
    elif _selects(node):
        if not no:
            yield [node]
    elif node[0] in ("and", "or"):
        each = [(x, named) for x in node[1] for named in _named(x, no)]
        if (node[0] == "or") != no:                           # (a denied `&&` is an `||` of what it denies)
            yield from filter(None, ([n for _, named in each for n in named if n[1][0] == item] for item in "AB"))
            each = [(x, named) for x, named in each if len(_items(x)) == 2]
        yield from (named for _, named in each)


def _selects(node) -> bool:
    return node[0] == "is" and node[1][1] in ("netname", "netclass") \
        or node[0] == "call" and node[2] in ("hasnetclass", "memberoffootprint")


def _side(board: Board, items: set[_Item], named: list) -> dict:
    """The "nets", "footprints" and "classes" of a barrier, as they are on the board: what it does not have is left out."""
    from .verify import by_ref
    all_nets, all_classes = sorted({x.net for x in items if x.net}), sorted(set(board.net_class.values()))
    nets, refs, classes = [], [], []
    for n in named:
        if n[0] == "is" and n[1][1] == "netname":
            on = [x for x in all_nets if _like(x, n[2], True)]
            as_is = on and on == [x for x in all_nets if fnmatch.fnmatchcase(x, n[2])]
            nets += [n[2]] if as_is else [glob.escape(x) for x in on]
        elif n[0] == "call" and n[2] == "memberoffootprint":
            refs += {x.ref for x in items if _holds(n, x)}
        else:
            text, any_case = (n[2], True) if n[0] == "is" else (n[3], False)
            classes += [c for c in all_classes if _like(c, text, any_case)]
    out = {"nets": nets, "footprints": by_ref(set(refs)), "classes": classes}
    return {k: list(dict.fromkeys(v)) for k, v in out.items() if v}


def _in_excess(pairs: list[tuple[list[_Item], list[_Item]]], due: list[tuple[list[_Item], list[_Item]]]) -> str | None:
    """Who the barrier asks for the clearance though the condition does not: the shortest way to say it, better one that does
    not name who does have to keep it (`due`)."""
    if not pairs:
        return None
    from .verify import by_ref
    ways = []
    for i in (1, 0):
        for what, of in ("", "ref"), ("net ", "net"):
            asked, right = ({getattr(x, of) for p in ps for x in p[i]} - {""} for ps in (pairs, due))
            if asked:
                ways.append((bool(asked & right), len(asked), what, asked))
    *_, what, names = min(ways, key=lambda w: w[:2])
    return f"stricter than the .kicad_dru with {what}{_some(sorted(names) if what else by_ref(names))}"


def _some(names: list[str], n: int = 8) -> str:
    return ", ".join(names[:n]) + (f" and {len(names) - n} more" if len(names) > n else "")


def says(side: dict) -> str:
    """The side of a "barrier" in a few words."""
    return "; ".join(f"{k} {_some(side[k], 4)}" for k in ("classes", "nets", "footprints") if side.get(k))


def missing(board: Board, g: Gap) -> str:
    """What to add for a gap, in one sentence: the refusal of `place`, and the warning if there is nothing to choose from."""
    where = f"placement/{Path(board.path).stem}.rules.json" if board.path else "the rules file"
    names = " and ".join(f'"{n}"' for n in g.names)
    them = "it" if len(g.names) == 1 else "them"
    out = f"the .kicad_dru has {names} (clearance {g.mm:g} mm) and the rules do not cover {them}: " \
          f"add to \"constraints\" in {where} "
    if g.sides:
        return out + " or ".join(json.dumps(s.rule, ensure_ascii=False) + (f" ({s.note})" if s.note else "")
                                 for s in g.sides)
    # F29: the exact form, with "min" filled in; "a barrier with dru" was read as a key "barrier" with a field "dru"
    return out + f"{{\"type\": \"barrier\", \"dru\": {json.dumps(g.names[0], ensure_ascii=False)}, \"min\": {g.mm:g}, " \
                 "\"nets\": [...], \"footprints\": [...]}, with the nets and footprints (or net \"classes\") of one side of " \
                 "the rule's condition"
