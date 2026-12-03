"""Minimal reader for KiCad S-expressions. A node is a list [head, child, ...]; atoms and strings are str."""
from __future__ import annotations

import re

_TOKEN = re.compile(r'\(|\)|"((?:[^"\\]|\\.)*)"|[^\s()"]+')
_ESCAPE = re.compile(r"\\(.)")

Node = list


def parse(text: str) -> Node:
    stack: list[list] = [[]]
    for m in _TOKEN.finditer(text):
        t = m.group(0)
        if t == "(":
            stack.append([])
        elif t == ")":
            done = stack.pop()
            stack[-1].append(done)
        elif m.group(1) is not None:
            s = m.group(1)
            stack[-1].append(_ESCAPE.sub(lambda e: "\n" if e.group(1) == "n" else e.group(1), s) if "\\" in s else s)
        else:
            stack[-1].append(t)
    if len(stack) != 1 or not stack[0]:
        raise ValueError("unbalanced S-expression")
    return stack[0][0]


def children(node: Node, name: str) -> list[Node]:
    return [h for h in node[1:] if isinstance(h, list) and h and h[0] == name]


def child(node: Node, name: str) -> Node | None:
    for h in node[1:]:
        if isinstance(h, list) and h and h[0] == name:
            return h
    return None


def value(node: Node, name: str, default=None):
    """First value of (name v ...)."""
    h = child(node, name)
    return h[1] if h is not None and len(h) > 1 else default


def xy(node: Node | None) -> tuple[float, float, float]:
    """(at x y [angle]) → (x, y, angle)."""
    if node is None:
        return 0.0, 0.0, 0.0
    v = [float(a) for a in node[1:4] if isinstance(a, str) and _is_num(a)]
    return v[0], v[1], v[2] if len(v) > 2 else 0.0


def _is_num(s: str) -> bool:
    try:
        float(s)
    except ValueError:
        return False
    return True
