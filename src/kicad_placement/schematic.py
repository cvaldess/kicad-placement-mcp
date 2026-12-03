"""Minimal reader for the schematic (.kicad_sch), read only: where each pin is drawn (F19).

It serves as a hint to tell whom a bulk capacitor belongs to: the one drawn next to the buck converter's input belongs
to the buck, even if another IC is closer on the board. The board already says which sheet file holds each footprint
(`sheetfile`), so there is no need to walk the hierarchy. On a repeated sheet (e.g. identical slots on a backplane) the
symbol is the same in every instance and only the reference changes (`instances` block): the positions hold for all.

Pins: from `lib_symbols` (which KiCad copies into each sheet), with the symbol's rotation and mirror composed the way
KiCad does it (`SCH_SYMBOL::SetOrientation`): the default matrix flips y (the library has y pointing up).
"""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from . import sexpr as sx
from .model import Footprint, Board

# KiCad's (x1, y1, x2, y2): transformed point = (x1·x + y1·y, x2·x + y2·y)
_NORMAL = (1, 0, 0, -1)
_CCW = (0, 1, -1, 0)
_CW = (0, -1, 1, 0)
_MIRROR = {"x": (1, 0, 0, -1), "y": (-1, 0, 0, 1)}
_ROTATIONS = {0: (), 90: (_CCW,), 180: (_CCW, _CCW), 270: (_CW,)}


def _compose(m, t):
    """The matrix `m` modified by `t`, as in `SCH_SYMBOL::SetOrientation`."""
    return (m[0] * t[0] + m[2] * t[1], m[1] * t[0] + m[3] * t[1], m[0] * t[2] + m[2] * t[3], m[1] * t[2] + m[3] * t[3])


def matrix(angle: float, mirror: str | None) -> tuple[int, int, int, int]:
    m = _NORMAL
    for t in _ROTATIONS.get(round(angle) % 360, ()):
        m = _compose(m, t)
    if mirror in _MIRROR:
        m = _compose(m, _MIRROR[mirror])
    return m


def _library_pins(root: sx.Node) -> dict[str, list[tuple[int, int, str, float, float]]]:
    """Symbol name → [(unit, style, number, x, y)] (unit 0 = common to all; style 0 = common)."""
    libs = sx.child(root, "lib_symbols")
    out: dict[str, list] = {}
    parents: dict[str, str] = {}
    for s in sx.children(libs, "symbol") if libs is not None else []:
        pins = []
        for u in [s] + sx.children(s, "symbol"):
            unit, style = 0, 0
            if u is not s:
                parts = u[1].rsplit("_", 2)
                if len(parts) == 3 and parts[1].isdigit() and parts[2].isdigit():
                    unit, style = int(parts[1]), int(parts[2])
            for p in sx.children(u, "pin"):
                x, y, _ = sx.xy(sx.child(p, "at"))
                num = sx.child(p, "number")
                if num is not None and len(num) > 1:
                    pins.append((unit, style, num[1], x, y))
        out[s[1]] = pins
        if (e := sx.value(s, "extends")) is not None:
            parents[s[1]] = e
    for name, parent in parents.items():                # derived symbol: the pins are the parent's
        if not out[name]:
            base = next((k for k in out if k == parent or k.endswith(":" + parent)), None)
            out[name] = out.get(base, [])
    return out


@lru_cache(maxsize=32)
def _sheet(path: str, mtime: float) -> dict[str, dict[str, tuple[float, float]]]:
    """Reference → {pin number: (x, y) in mm} for the symbols of a sheet (all their units and references)."""
    root = sx.parse(Path(path).read_text(encoding="utf-8"))
    lib = _library_pins(root)
    out: dict[str, dict[str, tuple[float, float]]] = {}
    for s in sx.children(root, "symbol"):
        name = sx.value(s, "lib_name") or sx.value(s, "lib_id")
        if name is None:
            continue
        sx0, sy0, ang = sx.xy(sx.child(s, "at"))
        m = matrix(ang, sx.value(s, "mirror"))
        unit = int(sx.value(s, "unit", "1"))
        style = 2 if sx.value(s, "convert") == "2" or sx.value(s, "body_style") == "2" else 1
        refs = {p[2] for p in sx.children(s, "property") if len(p) > 2 and p[1] == "Reference"}
        inst = sx.child(s, "instances")
        for pr in sx.children(inst, "project") if inst is not None else []:
            for pa in sx.children(pr, "path"):
                if (r := sx.value(pa, "reference")) is not None:
                    refs.add(r)
        pins = {}
        for u, e, num, px, py in lib.get(name, []):
            if u in (0, unit) and e in (0, style):
                pins[num] = (sx0 + m[0] * px + m[1] * py, sy0 + m[2] * px + m[3] * py)
        for r in refs:
            if r and not r.startswith("#") and not r.endswith("?"):
                out.setdefault(r, {}).update(pins)
    return out


def pins(board: Board, h: Footprint) -> dict[str, tuple[float, float]] | None:
    """Where the pins of `h` are drawn on its sheet (number → (x, y), mm), or None if unknown (board without its
    schematic next to it, footprint without `sheetfile`, or a symbol that is not there)."""
    if not h.sheet_file or not board.path:
        return None
    path = Path(board.path).parent / h.sheet_file
    try:
        sheet = _sheet(str(path), path.stat().st_mtime)
    except (OSError, ValueError):
        return None
    return sheet.get(h.ref)
