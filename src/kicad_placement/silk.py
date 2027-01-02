"""F97: the reference texts on the silkscreen: which ones clash, and where they fit.

A reference text travels with its part. Placed closer together, the parts take their texts onto the pads, the outlines and
the texts of their neighbours: on the two public boards, placed from scratch, KiCad's DRC gives 64 and 73 such clashes.
`clashes` tells them as the DRC does (`silk_over_copper`, `silk_overlap`, `silk_edge_clearance`), and `relocate` looks for a place next
to its part for each text that clashes because of the move. `apply` takes those places to KiCad in the commit of the parts.
`tidy` (F109) does it on a board that is already placed: the parts stay, and only the texts move.

- What a text covers is its ink, not the box KiCad gives (`get_text_extents`), which leaves 0.3 mm above and below that are
  not there: with it, two chips 0.8 mm apart have no room for a text that fits. GLYPHS holds, for each character of KiCad's
  stroke font, its advance and its ink; the 160 references of the two public boards agree with what KiCad draws to 1 µm. A
  text in another font is measured as if it were in this one.
- Only the texts that clash with something that has moved are touched, or those of the parts that have moved. A clash that was
  there between parts that stay is the user's, who has `tidy` for it. A text that a neighbour covers with its body is looked
  at too: the DRC does not see it, and nobody can read it once the board is assembled.
- A text over the drawings of its own part is not told, though the DRC does: it travels with the part, so no placement makes it
  or mends it, and the box says so of some whose ink does not get there (TP13 and Q1 of BY1515). New places do avoid them.
- Nearest first, level or upright, not nearer to another part than to its own if it can be helped. The texts with fewest
  places choose first; one left without a place may move one or two of the others aside (`_make_way`).
- One with no place stays where it goes with its part, and is told. Smaller or hidden, it would be the user who decides it.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field, replace

import numpy as np
import shapely
from shapely.geometry import Polygon
from shapely.geometry.base import BaseGeometry

from .model import Board, Footprint, _cos_sin

# KiCad's stroke font, for a size of 1 and without the thickness of the stroke: advance, ink from and to (to the right), and
# how far the ink stays below the top of a capital and goes below its foot. From KiCad 11's own drawing (kicad-cli, SVG)
_GLYPHS = {
    '015689S': (0.952, 0.19, 0.762, 0.0, 0.0), 'BDKPR': (1.0, 0.238, 0.81, 0.0, 0.0),
    '7XZ': (0.952, 0.143, 0.81, 0.0, 0.0), 'AVY': (0.857, 0.095, 0.762, 0.0, 0.0),
    'HNU': (1.048, 0.238, 0.81, 0.0, 0.0), '!i': (0.476, 0.19, 0.286, 0.0, 0.0), '23': (0.952, 0.143, 0.762, 0.0, 0.0),
    '<>': (1.238, 0.238, 1.0, 0.333, -0.095), 'CG': (1.0, 0.19, 0.81, 0.0, 0.0), 'Eb': (0.905, 0.238, 0.714, 0.0, 0.0),
    'ce': (0.857, 0.19, 0.667, 0.333, 0.0), 'ft': (0.571, 0.095, 0.476, 0.0, 0.0),
    'gq': (0.905, 0.19, 0.667, 0.333, 0.333), 'nu': (0.905, 0.238, 0.667, 0.333, 0.0),
    'xz': (0.81, 0.143, 0.667, 0.333, 0.0), '"': (0.762, 0.19, 0.571, 0.0, -0.81),
    '#': (1.0, 0.095, 0.905, -0.095, 0.19), '$': (0.952, 0.19, 0.762, -0.143, 0.143),
    '%': (1.143, 0.19, 0.952, 0.0, 0.0), '&': (1.238, 0.238, 1.048, 0.0, 0.0), "'": (0.476, 0.19, 0.286, 0.0, -0.81),
    '(': (0.667, 0.238, 0.524, -0.143, 0.381), ')': (0.667, 0.143, 0.429, -0.143, 0.381),
    '*': (0.762, 0.143, 0.619, 0.0, -0.571), '+': (1.238, 0.238, 1.0, 0.238, 0.0),
    ',': (0.476, 0.19, 0.286, 0.952, 0.143), '-': (1.238, 0.238, 1.0, 0.619, -0.381),
    '.': (0.476, 0.19, 0.286, 0.905, 0.0), '/': (1.048, 0.095, 0.952, -0.048, 0.238),
    '4': (0.952, 0.19, 0.81, -0.048, 0.0), ':': (0.476, 0.19, 0.286, 0.381, 0.0),
    ';': (0.476, 0.19, 0.286, 0.381, 0.143), '=': (1.238, 0.238, 1.0, 0.476, -0.238),
    '?': (0.857, 0.19, 0.667, 0.0, 0.0), '@': (1.286, 0.19, 1.095, 0.19, 0.143), 'F': (0.857, 0.238, 0.714, 0.0, 0.0),
    'I': (0.476, 0.238, 0.238, 0.0, 0.0), 'J': (0.762, 0.143, 0.524, 0.0, 0.0), 'L': (0.81, 0.238, 0.714, 0.0, 0.0),
    'M': (1.143, 0.238, 0.905, 0.0, 0.0), 'O': (1.048, 0.19, 0.857, 0.0, 0.0), 'Q': (1.048, 0.19, 0.905, 0.0, 0.095),
    'T': (0.762, 0.095, 0.667, 0.0, 0.0), 'W': (1.143, 0.143, 1.0, 0.0, 0.0), '[': (0.667, 0.286, 0.524, -0.095, 0.333),
    '\\': (0.667, -0.095, 0.762, -0.095, 0.19), ']': (0.667, 0.143, 0.381, -0.095, 0.333),
    '^': (0.571, 0.095, 0.476, -0.048, -0.905), '_': (0.762, 0.0, 0.762, 1.095, 0.095),
    '`': (0.381, 0.095, 0.238, -0.048, -0.905), 'a': (0.905, 0.19, 0.667, 0.333, 0.0),
    'd': (0.905, 0.19, 0.667, 0.0, 0.0), 'h': (0.905, 0.238, 0.667, 0.0, 0.0), 'j': (0.476, 0.048, 0.286, 0.0, 0.333),
    'k': (0.81, 0.238, 0.619, 0.0, 0.0), 'l': (0.524, 0.238, 0.381, 0.0, 0.0), 'm': (1.333, 0.238, 1.095, 0.333, 0.0),
    'o': (0.905, 0.19, 0.714, 0.333, 0.0), 'p': (0.905, 0.238, 0.714, 0.333, 0.333),
    'r': (0.619, 0.238, 0.524, 0.333, 0.0), 's': (0.81, 0.19, 0.619, 0.333, 0.0),
    'v': (0.762, 0.143, 0.619, 0.333, 0.0), 'w': (1.048, 0.143, 0.905, 0.333, 0.0),
    'y': (0.762, 0.143, 0.619, 0.333, 0.333), '{': (0.667, 0.19, 0.524, -0.143, 0.381),
    '|': (0.952, 0.476, 0.476, -0.095, 0.333), '}': (0.667, 0.143, 0.476, -0.143, 0.381),
    '~': (0.714, 0.095, 0.571, 0.524, -0.381),
}
GLYPHS = {c: v for chars, v in _GLYPHS.items() for c in chars}
OTHER = (1.0, 0.0, 1.0, 0.0, 0.3)          # any other character
SPACE = 0.762
LINE = 1.61                 # from a line of text to the next, in heights
RAISED = (0.0374, 0.051)    # KiCad draws a text a bit above its anchor: this, plus this per stroke width over height

MARGIN = 0.05               # mm from the ink to pads and to other ink, for a new place (or the board's clearance, if larger)
EDGE = 0.2                  # mm from the ink to the edge of the board, for a new place
TOUCH = 0.005               # mm: less than this is not a clash
COVERED = 0.1               # of a text under the body of another part: it cannot be read
REACH, STEP = 2.0, 0.1      # mm from its part, at most, and from one place to the next
SLIDE, SLIDE_STEP = 1.5, 0.25    # mm to each side of the middle of the part; along a long one, as far as its corners
NUDGE = 1.0                 # mm around where it was
UPRIGHT, ASIDE, AWAY = 0.2, 0.4, 0.05    # the cost of a place, in mm: at 90°; per mm off the middle; per mm from where it was
DOUBT = 0.5                 # nearer to another part than to its own; and 1 per mm of difference
INSIDE = 3.0                # over its own part: it cannot be read once assembled, but clashes with nothing
WAY = 300                   # places tried, the cheapest ones, to make way for a text by moving others


# ------------------------------------------------------------------ what there is

@dataclass(frozen=True)
class Text:
    """A text, in the coordinates of its footprint (or of the board)."""
    value: str
    x: float
    y: float
    angle: float             # from the footprint's
    side: str
    width: float
    height: float
    stroke: float
    h: int = 0               # its anchor: -1 at its left, 0 in the middle, 1 at its right
    v: int = 0               # -1 at its top, 0 in the middle, 1 at its foot
    mirrored: bool = False
    upright: bool = False    # KiCad turns it so that it is never upside down
    locked: bool = False
    frame: float = 0.0       # mm around the ink, of a knockout text

    def on_board(self, h: Footprint) -> tuple[float, float, float]:
        """Its anchor and its angle on the board, as KiCad has them: those of a text of `h`."""
        c, s = _cos_sin(h.angle)
        return h.x + self.x * c + self.y * s, h.y - self.x * s + self.y * c, (self.angle + h.angle) % 360

    def moved_to(self, h: Footprint, x: float, y: float, angle: float) -> "Text":
        """The other way round: the text of `h` with its anchor at (x, y) of the board, at `angle`."""
        c, s = _cos_sin(h.angle)
        dx, dy = x - h.x, y - h.y
        return replace(self, x=dx * c - dy * s, y=dx * s + dy * c, angle=(angle - h.angle) % 360)

    def ink(self) -> tuple[float, float, float, float]:
        """What it covers, seen from its anchor before turning it: x0, y0, x1, y1 (y downwards)."""
        lines = [_line(s) for s in self.value.split("\n")]
        off = -self.h * self.stroke / 1.52                     # KiCad's own numbers, here and for 1.17
        x0 = min(a - w * (self.h + 1) / 2 for w, a, _, _, _ in lines) * self.width + off
        x1 = max(b - w * (self.h + 1) / 2 for w, _, b, _, _ in lines) * self.width + off
        if self.mirrored:
            x0, x1 = -x1, -x0
        rest = (len(lines) - 1) * LINE
        top = -(1.17 + rest) * (self.v + 1) / 2 + 0.085 - RAISED[0] - RAISED[1] * self.stroke / self.height
        t = self.stroke / 2 + self.frame
        return x0 - t, (top + lines[0][3]) * self.height - t, x1 + t, (top + rest + 1 + lines[-1][4]) * self.height + t


def _line(s: str) -> tuple[float, float, float, float, float]:
    """A line of text of size 1: its advance, the ink from and to, and that of its characters above and below."""
    at, x0, x1, above, below = 0.0, math.inf, -math.inf, math.inf, -math.inf
    for c in s:
        if not c.isspace():
            _, a, b, up, down = GLYPHS.get(c, OTHER)
            x0, x1, above, below = min(x0, at + a), max(x1, at + b), min(above, up), max(below, down)
        at += GLYPHS.get(c, OTHER)[0] if not c.isspace() else SPACE
    return (at, x0, x1, above, below) if x0 <= x1 else (at, at / 2, at / 2, 0.0, 0.0)


@dataclass(frozen=True)
class Silk:
    """What a footprint (in its own coordinates) or the board has on the silkscreen, and what its texts have to avoid."""
    reference: Text | None = None                                      # if it can be seen
    texts: tuple[Text, ...] = ()                                       # the others
    graphics: dict[str, BaseGeometry] = field(default_factory=dict)    # by side, with the width of their lines
    openings: dict[str, BaseGeometry] = field(default_factory=dict)    # of the solder mask: the pads, with their margin
    body: BaseGeometry | None = None                                   # the part itself, by its Fab layer


def outline(t: Text, h: Footprint | None = None) -> Polygon:
    """The ink of a text on the board, as a box turned like it."""
    x, y, a = (h.x, h.y, h.angle) if h is not None else (0.0, 0.0, 0.0)
    c, s = _cos_sin(a)
    x, y, a = x + t.x * c + t.y * s, y - t.x * s + t.y * c, round((a + t.angle) % 360, 6) % 360
    if t.upright and 90 < a <= 270:
        a -= 180
    c, s = _cos_sin(a)
    u0, v0, u1, v1 = t.ink()
    return Polygon([(x + u * c + v * s, y - u * s + v * c) for u, v in ((u0, v0), (u1, v0), (u1, v1), (u0, v1))])


def _on_board(g: BaseGeometry, h: Footprint) -> BaseGeometry:
    c, s = _cos_sin(h.angle)
    return shapely.transform(g, lambda p: np.stack([h.x + p[:, 0] * c + p[:, 1] * s, h.y - p[:, 0] * s + p[:, 1] * c], axis=1))


PADS, SILK, TEXT, BODY, EDGES = "pads", "silkscreen", "text", "body", "edge"    # what a reference clashes with
BOARD = -1                                                                       # and whose it is: the board's


class _Side:
    """What there is on one side of a board, in pieces, each with what it is and whose (the index of its footprint)."""

    def __init__(self, board: Board, side: str):
        self.board, self.side = board, side
        self.references: dict[int, Text] = {}
        self.boxes: dict[int, Polygon] = {}
        self.bodies: dict[int, BaseGeometry] = {}
        geoms, what, whose = [], [], []

        def add(g, kind, i):
            parts = shapely.get_parts(g)
            geoms.extend(parts)
            what.extend([kind] * len(parts))
            whose.extend([i] * len(parts))

        for i, h in [(BOARD, None), *enumerate(board.footprints)]:
            silk = board.silk if h is None else h.silk
            if silk is None:
                continue
            for kind, there in ((PADS, silk.openings), (SILK, silk.graphics)):
                if side in there:
                    add(there[side] if h is None else _on_board(there[side], h), kind, i)
            for t in silk.texts:
                if t.side == side:
                    add(outline(t, h), SILK, i)
            if h is not None and silk.reference is not None and silk.reference.side == side:
                self.references[i], self.boxes[i] = silk.reference, outline(silk.reference, h)
            if h is not None and h.side == side and silk.body is not None:
                self.bodies[i] = _on_board(silk.body, h)
        self.geoms, self.what, self.whose = np.array(geoms, dtype=object), np.array(what, dtype=object), np.array(whose, dtype=int)
        # a module, a shield or a display with parts under it is over them, not beside them
        at = shapely.points([(h.x, h.y) for h in board.footprints]) if board.footprints else np.array([])
        same = np.array([h.side == side and bool(h.pads) for h in board.footprints], dtype=bool)
        for i, b in list(self.bodies.items()):
            shapely.prepare(b)
            under = shapely.contains(b, at) & same
            under[i] = False
            if under.any():
                del self.bodies[i]

    def clashes(self, bodies: bool = False) -> set[tuple[int, str, int]]:
        """(the part of the reference, with what, whose), as KiCad's DRC sees them; each pair of texts once. With
        `bodies`, also the references that another part covers."""
        out: set[tuple[int, str, int]] = set()
        if not self.boxes:
            return out
        ids = np.array(list(self.boxes))
        grow = self.board.silk_clearance - TOUCH
        boxes = shapely.buffer(np.array(list(self.boxes.values()), dtype=object), grow, join_style="mitre")
        if len(self.geoms):
            for k, g in shapely.STRtree(self.geoms).query(boxes, predicate="intersects").T:
                if self.what[g] == PADS or self.whose[g] != ids[k]:              # its own drawings: see above
                    out.add((int(ids[k]), self.what[g], int(self.whose[g])))
        half = shapely.buffer(np.array(list(self.boxes.values()), dtype=object), self.board.silk_clearance / 2 - TOUCH,
                              join_style="mitre")                               # of the two, each half the clearance (F109)
        for a, b in shapely.STRtree(half).query(half, predicate="intersects").T:
            if a < b:
                out.add((int(ids[a]), TEXT, int(ids[b])))
        if self.board.outline is not None:
            out |= {(int(i), EDGES, BOARD) for i in ids[shapely.intersects(self.board.outline.boundary, boxes)]}
        if bodies and self.bodies:
            of = list(self.bodies)
            geoms = np.array(list(self.bodies.values()), dtype=object)
            for k, g in shapely.STRtree(geoms).query(boxes, predicate="intersects").T:
                i = int(ids[k])
                if of[g] != i and geoms[g].intersection(self.boxes[i]).area > COVERED * self.boxes[i].area:
                    out.add((i, BODY, of[g]))
        return out


def clashes(board: Board, bodies: bool = False) -> list[dict]:
    """The references that KiCad's DRC finds over a pad, over other silkscreen or cut by the edge of the board. With
    `bodies`, also those that another part covers."""
    name = lambda i: "" if i == BOARD else board.footprints[i].ref
    return sorted(({"ref": name(i), "with": name(j), "what": what} for side in "FB"
                   for i, what, j in _Side(board, side).clashes(bodies)), key=lambda c: (c["ref"], c["with"], c["what"]))


def outside(board: Board) -> list[str]:
    """F106: the references that are all outside the board, or in a hole of it: nobody prints them, and the DRC does not tell
    those far from the edge. Only of parts that are on the board: one not placed yet takes its text along."""
    return sorted({board.footprints[i].ref for i in _outside(board)})


def _outside(board: Board) -> set[int]:
    if board.outline is None:
        return set()
    return {i for i, h in enumerate(board.footprints) if h.pads and h.silk is not None and h.silk.reference is not None
            and not board.outline.intersects(outline(h.silk.reference, h)) and not all_outside(board, h)}


def all_outside(board: Board, h: Footprint) -> bool:
    """All of the part is outside the board: it is not placed yet."""
    if board.outline is None or not h.pads:
        return False
    return not board.outline.intersects(h.courtyard if h.courtyard is not None
                                        else shapely.union_all([p.polygon() for p in h.pads]))


# ------------------------------------------------------------------ where they fit

@dataclass(frozen=True)
class Relocation:
    board: Board                       # with the texts in their new places, and the footprints in the order they were
    moved: tuple[int, ...] = ()        # the footprints (by index) whose reference has another place
    no_room: tuple[int, ...] = ()      # and those left clashing: there is no place for them next to their part


def relocate(board: Board, before: Board) -> Relocation:
    """Looks for a place for the references that clash because of the parts that are not where they were in `before`."""
    both = _paired(before.footprints, board.footprints)
    before, board = (replace(b, footprints=[h[k] for h in both]) for k, b in enumerate((before, board)))
    changed = {i for i, (a, b) in enumerate(both) if _pose(a) != _pose(b)}
    texts: dict[int, Text] = {}
    left: list[int] = []
    for side in "FB" if changed else "":
        new, stuck = _Places(_Side(board, side), _Side(before, side), changed).solve()
        texts.update(new)
        left += stuck
    return _relocation(board, texts, left)


def tidy(board: Board) -> Relocation:
    """F109: the same for the references that clash, are outside the board or are covered by another part, with every part
    where it is. Those that have nothing wrong stay. The reference of a locked part moves, unless the text itself is
    locked. Not touched either: those of the parts that share a reference, as `apply` could not tell them apart (F107), and
    those of the parts that are outside the board."""
    twice, off = board.repeated(), {i for i, h in enumerate(board.footprints) if all_outside(board, h)}
    may = replace(board, footprints=[replace(h, locked=h.ref in twice or i in off) for i, h in enumerate(board.footprints)])
    lost = _outside(board)
    texts: dict[int, Text] = {}
    left: list[int] = []
    for side in "FB":
        now = _Side(may, side)
        wrong = lost & set(now.boxes)
        for i, what, j in now.clashes(bodies=True):
            if not off & {i, j}:
                wrong |= {i, j} if what == TEXT else {i}
        if wrong:
            new, stuck = _Places(now, now, wrong).solve()
            texts.update(new)
            left += stuck
    return _relocation(board, texts, left)


def _relocation(board: Board, texts: dict[int, Text], left: list[int]) -> Relocation:
    fps = [h if i not in texts else replace(h, silk=replace(h.silk, reference=texts[i])) for i, h in enumerate(board.footprints)]
    return Relocation(replace(board, footprints=fps) if texts else board, tuple(sorted(texts)), tuple(sorted(left)))


def _pose(h: Footprint) -> tuple[float, float, float]:
    return round(h.x, 5), round(h.y, 5), round(h.angle % 360, 3) % 360


def _paired(before: list[Footprint], now: list[Footprint]) -> list[tuple[Footprint, Footprint]]:
    """Each footprint as it was and as it is, in the order they were: the placer returns them in another, and what is
    decided here cannot depend on it. Several may share a reference: first, those that have not moved."""
    of: dict[str, list[Footprint]] = {}
    for h in now:
        of.setdefault(h.ref, []).append(h)
    found: dict[int, Footprint] = {}
    for still in (True, False):
        for i, a in enumerate(before):
            left = of.get(a.ref, [])
            k = next((k for k, h in enumerate(left) if not still or _pose(h) == _pose(a)), None)
            if i not in found and k is not None:
                found[i] = left.pop(k)
    return [(before[i], found[i]) for i in sorted(found)]


@dataclass
class _Fits:
    """The places where a text fits, whatever the other texts that may move do, the cheapest first."""
    boxes: np.ndarray
    cost: np.ndarray
    turned: np.ndarray           # 1 at 90°, 0 level, -1 as it is now


def _free(boxes: np.ndarray, others: np.ndarray, margin: float) -> np.ndarray:
    """Which of `boxes` leave `margin` to all of `others` (x0, y0, x1, y1)."""
    if not len(others) or not len(boxes):
        return np.ones(len(boxes), dtype=bool)
    a, b = boxes[:, None, :], others[None, :, :]
    return ~((a[..., 0] < b[..., 2] + margin) & (b[..., 0] < a[..., 2] + margin)
             & (a[..., 1] < b[..., 3] + margin) & (b[..., 1] < a[..., 3] + margin)).any(axis=1)


class _Places:
    def __init__(self, now: _Side, before: _Side, changed: set[int]):
        self.now, self.board = now, now.board
        self.margin = max(MARGIN, self.board.silk_clearance)
        fps = self.board.footprints
        free = {i for i, t in now.references.items() if not t.locked and not fps[i].locked}
        self.clash = now.clashes(bodies=True)
        if self.board.outline is not None:           # a text taken out of the board with its part is cut by no edge
            shapely.prepare(self.board.outline)
            self.clash |= {(i, EDGES, BOARD) for i in changed & set(now.boxes) if not self.board.outline.contains(now.boxes[i])}
        was = before.clashes(bodies=True)
        need = {i for i, _, _ in self.clash if i in changed and i in free}
        for i, what, j in self.clash:
            if what == TEXT and j in changed and j in free:
                need.add(j)
        for i, what, j in self.clash - was:          # a part that stays, with something that has moved
            for a, b in ((i, j), (j, i)) if what == TEXT else ((i, j),):
                if a in free and a not in changed and b in changed and not (what == TEXT and b in free):
                    need.add(a)
        self.need = need
        self.may = need | (changed & set(now.boxes) & free)      # the texts that may move, though only for another one
        self.here = {i: np.array(now.boxes[i].bounds) for i in sorted(self.may)}
        self.box = {i: b for i, b in self.here.items() if i not in need}      # what they take: the others, once placed
        self.fits: dict[int, _Fits] = {}
        self.pick: dict[int, int] = {}
        fixed = [i for i in now.boxes if i not in self.may]
        self.hard = np.concatenate([now.geoms, np.array([now.boxes[i] for i in fixed], dtype=object)])
        self.tree = shapely.STRtree(self.hard)
        self.of = list(now.bodies)
        self.bodies = np.array(list(now.bodies.values()), dtype=object)
        self.body_tree = shapely.STRtree(self.bodies)
        self.inside = self.board.outline.buffer(-EDGE) if self.board.outline is not None else None
        if self.inside is not None:
            shapely.prepare(self.inside)

    # -------------------------------------------------------------- the places of one text

    def places(self, i: int) -> _Fits:
        if i not in self.fits:
            self.fits[i] = self._places(i)
        return self.fits[i]

    def _own(self, i: int) -> BaseGeometry:
        h, side = self.board.footprints[i], self.now.side
        mine = [_on_board(g, h) for g in (h.silk.openings.get(side), h.silk.graphics.get(side)) if g is not None]
        if i in self.now.bodies:
            mine.append(self.now.bodies[i])
        return shapely.union_all(mine) if mine else shapely.points(h.x, h.y)

    def _places(self, i: int) -> _Fits:
        t, h, own = self.now.references[i], self.board.footprints[i], self._own(i)
        here = self.here[i]
        cx, cy = (here[0] + here[2]) / 2, (here[1] + here[3]) / 2
        X0, Y0, X1, Y1 = own.bounds
        u0, v0, u1, v1 = t.ink()
        over = i in self.now.bodies and self.now.bodies[i].intersection(self.now.boxes[i]).area > COVERED * self.now.boxes[i].area
        rows = []                                                # x, y of the middle, w, h, turned, cost, over its own part
        for turned, w, d in ((0, u1 - u0, v1 - v0), (1, v1 - v0, u1 - u0)):
            gap = np.arange(self.margin, REACH + 1e-9, STEP)
            for along, a, b, size, depth, sides in ((0, X0, X1, w, d, (Y0, Y1)), (1, Y0, Y1, d, w, (X0, X1))):
                far = max(SLIDE, (b - a + size) / 2)
                n = min(int(far / SLIDE_STEP), 24)
                slide = np.linspace(-n, n, 2 * n + 1) * (SLIDE_STEP if far <= 24 * SLIDE_STEP else far / 24)
                g, s = (m.ravel() for m in np.meshgrid(gap, slide))
                cost = g + ASIDE * np.minimum(np.abs(s), SLIDE) + 0.1 * np.maximum(np.abs(s) - SLIDE, 0)
                for edge, sign in zip(sides, (-1, 1)):
                    p, q = (a + b) / 2 + s, edge + sign * (g + depth / 2)
                    rows.append(np.stack([*((p, q) if along == 0 else (q, p)), cost, np.zeros(len(g))], axis=1))
            k = np.arange(-NUDGE, NUDGE + 1e-9, 0.1)
            dx, dy = (m.ravel() for m in np.meshgrid(k, k))
            rows.append(np.stack([cx + dx, cy + dy, 0.5 * np.hypot(dx, dy), np.full(len(dx), float(over))], axis=1))
            if X1 - X0 > w and Y1 - Y0 > d:                      # over its own part, if nothing else is left
                dx, dy = (m.ravel() for m in np.meshgrid(np.arange(X0 + w / 2, X1 - w / 2, 0.25)[:40],
                                                         np.arange(Y0 + d / 2, Y1 - d / 2, 0.25)[:40]))
                mid = np.hypot(dx - (X0 + X1) / 2, dy - (Y0 + Y1) / 2)
                rows.append(np.stack([dx, dy, INSIDE + 0.1 * mid, np.ones(len(dx))], axis=1))
            rows = [r if r.shape[1] == 7 else np.column_stack([r, np.tile([w, d, turned], (len(r), 1))]) for r in rows]
        r = np.concatenate(rows)
        boxes = np.stack([r[:, 0] - r[:, 4] / 2, r[:, 1] - r[:, 5] / 2, r[:, 0] + r[:, 4] / 2, r[:, 1] + r[:, 5] / 2], axis=1)
        ok = self._clear(i, boxes, r[:, 3] > 0)
        r, boxes = r[ok], boxes[ok]
        cost = r[:, 2] + UPRIGHT * r[:, 6] + AWAY * np.hypot(r[:, 0] - cx, r[:, 1] - cy) + self._doubt(i, own, boxes)
        order = np.argsort(cost, kind="stable")
        boxes, cost, turned = boxes[order], cost[order], r[order, 6]
        if not any(a == i and w != TEXT or w == TEXT and i in (a, b) and (b if a == i else a) not in self.may
                   for a, w, b in self.clash):                   # it only clashes with texts that may move
            boxes, cost, turned = np.vstack([here[None], boxes]), np.append(0.0, cost), np.append(-1.0, turned)
        return _Fits(boxes, cost, turned)

    def _clear(self, i: int, boxes: np.ndarray, over: np.ndarray) -> np.ndarray:
        """Which places clash with nothing that stays: pads, drawings, texts, the bodies of the parts, the edge."""
        ok = np.ones(len(boxes), dtype=bool)
        m = self.margin
        geoms = shapely.box(boxes[:, 0] - m, boxes[:, 1] - m, boxes[:, 2] + m, boxes[:, 3] + m)
        ok[self.tree.query(geoms, predicate="intersects")[0]] = False
        k = np.flatnonzero(ok)
        if self.inside is not None:
            ok[k] = shapely.contains(self.inside, shapely.box(*boxes[k].T))
            k = np.flatnonzero(ok)
        if len(self.of):
            a, b = self.body_tree.query(shapely.box(*boxes[k].T), predicate="intersects")
            own = np.array(self.of)[b] == i
            ok[k[a[~(own & over[k[a]])]]] = False
        return ok

    def _doubt(self, i: int, own: BaseGeometry, boxes: np.ndarray) -> np.ndarray:
        """What it costs to be read as the reference of another part."""
        if not len(boxes):
            return np.zeros(0)
        near = shapely.box(boxes[:, 0].min() - REACH, boxes[:, 1].min() - REACH, boxes[:, 2].max() + REACH, boxes[:, 3].max() + REACH)
        others = [self.bodies[k] for k in self.body_tree.query(near) if self.of[k] != i]
        if not others:
            return np.zeros(len(boxes))
        geoms, others = shapely.box(*boxes.T), shapely.union_all(others)
        shapely.prepare(own)
        shapely.prepare(others)
        more = shapely.distance(own, geoms) - shapely.distance(others, geoms)
        return np.where(more > 0, DOUBT + more, 0.0)

    def _moved(self, i: int, box: np.ndarray, turned: bool) -> Text:
        """The reference of `i` with its ink in the middle of `box`, level or at 90° on the board."""
        t, h = self.now.references[i], self.board.footprints[i]
        u0, v0, u1, v1 = t.ink()
        u, v, x, y = (u0 + u1) / 2, (v0 + v1) / 2, (box[0] + box[2]) / 2, (box[1] + box[3]) / 2
        x, y = (x - v, y + u) if turned else (x - u, y - v)
        return t.moved_to(h, round(float(x), 3), round(float(y), 3), 90.0 if turned else 0.0)

    # -------------------------------------------------------------- all of them

    def _around(self, i: int, but=()) -> np.ndarray:
        return np.array([b for j, b in self.box.items() if j != i and j not in but]).reshape(-1, 4)

    def _take(self, i: int, k: int) -> None:
        self.pick[i], self.box[i] = k, self.places(i).boxes[k]

    def _choose(self, i: int) -> bool:
        """The cheapest of its places that no other text takes."""
        f = self.places(i)
        k = np.flatnonzero(_free(f.boxes, self._around(i), self.margin))
        if not len(k):
            return False
        self._take(i, int(k[np.argmin(f.cost[k])]))
        return True

    def _make_way(self, i: int) -> bool:
        """Gives `i` a place, or a better one, by moving one or two of the texts that take it, at the least cost."""
        f, best = self.places(i), None
        most = f.cost[self.pick[i]] - 1e-9 if i in self.pick else math.inf
        ids = [j for j in self.box if j != i]
        rest = np.array([self.box[j] for j in ids]).reshape(-1, 4)
        for k in range(min(len(f.cost), WAY)):
            if f.cost[k] >= most:
                break
            taken = [ids[m] for m in np.flatnonzero(~_free(rest, f.boxes[k:k + 1], self.margin))]
            if len(taken) > 2 or any(j in self.left for j in taken):
                continue
            total, moves, placed = f.cost[k], [(i, k)], [f.boxes[k]]
            for j in taken:
                g = self.places(j)
                ok = np.flatnonzero(_free(g.boxes, np.vstack([self._around(j, (i, *taken)), *(p[None] for p in placed)]), self.margin))
                if not len(ok):
                    break
                m = int(ok[np.argmin(g.cost[ok])])
                total += g.cost[m] - (g.cost[self.pick[j]] if j in self.pick else 0.0)
                moves.append((j, m))
                placed.append(g.boxes[m])
            else:
                if total < most:
                    best, most = moves, total
        for j, m in best or ():
            self._take(j, m)
        return best is not None

    def solve(self) -> tuple[dict[int, Text], list[int]]:
        """The texts with another place, by footprint, and the ones that have none."""
        self.left: set[int] = set()
        for i in sorted(self.need, key=lambda i: (len(self.places(i).cost), i)):     # those with fewest places, first
            if not self._choose(i) and not self._make_way(i):
                self.left.add(i)
        self.box |= {i: self.here[i] for i in self.left}
        for _ in range(2):                                       # with all of them placed, there may be better ones
            for i in sorted(self.pick, key=lambda i: (-self.places(i).cost[self.pick[i]], i)):
                self._choose(i)
                if self.places(i).cost[self.pick[i]] > DOUBT:
                    self._make_way(i)
            self.left -= {i for i in sorted(self.left) if self._choose(i) or self._make_way(i)}
        # F109: one placed where another then had to stay clashes as before, or worse: it has no place either
        while over := [i for i in sorted(self.pick) if not _free(self.box[i][None], self._around(i), self.margin)[0]]:
            i = over[0]
            del self.pick[i]
            if not self._choose(i) and not self._make_way(i):
                self.left.add(i)
                self.box[i] = self.here[i]
        out = {i: self._moved(i, self.places(i).boxes[k], turned > 0) for i, k in self.pick.items()
               if (turned := self.places(i).turned[k]) >= 0}
        return out, sorted(self.left)
