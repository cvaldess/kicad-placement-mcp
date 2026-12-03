"""Approximate local routing: what a designer "sees" when looking at a small area of the board.

It is not a router: it estimates whether a track can go from one pad to another through the free space and how long it
is, in a small window and on a fine grid. Alternating cross/square wavefront (octagonal metric, ≈ Euclidean ±8 %), in
numpy. It also tells whether the part itself blocks the straight line between two pads, and how much free space a
ground pad has for the fill to reach it (GND vias are placed at the end; see DESIGN.md).
"""
from __future__ import annotations

import math

import numpy as np
import shapely
from shapely.geometry.base import BaseGeometry

CLEARANCE = 0.2        # mm copper to copper
HALF_TRACK = 0.1       # 0.2 mm track
STEP = 0.05            # mm per cell
MARGIN = 1.5           # mm around what matters


FREE, SEVERAL = -1, -2
INFLATE = CLEARANCE + HALF_TRACK
INFLATE_FINE = 0.15    # minimum for fine-pitch pins (F7): their same-IC pin rule (0.15) and the track gets narrower


def inflations(h) -> list[float]:
    """How much each pad is inflated: INFLATE, unless the footprint is fine-pitch. Then, at most half the gap to its
    neighbour in the same footprint (minimum INFLATE_FINE): otherwise the inflated neighbours meet over the pad and the
    track cannot get out (LQFP-128 at 0.4 mm pitch: 16 decoupling capacitors "without a route" that are routed on the
    board)."""
    pads = [p.polygon() for p in h.pads]
    if len(pads) < 3:
        return [INFLATE] * len(pads)
    tree = shapely.STRtree(pads)
    out = []
    for i, g in enumerate(pads):
        neighbors = [j for j in tree.query(g.buffer(2 * INFLATE)) if j != i]
        gap = min((g.distance(pads[j]) for j in neighbors), default=math.inf)
        out.append(min(INFLATE, max(INFLATE_FINE, gap / 2)))
    return out


def on_front(p) -> bool:
    return any(c in ("F.Cu", "*.Cu") for c in p.layers)


class Raster:
    """Label grid of the whole board (front side), painted once: in each cell, FREE, the index of the net whose copper
    (inflated by clearance + half track) takes it, or SEVERAL. Removing or adding a part only repaints its area."""

    def __init__(self, board, exclude: set[str] = frozenset(), edge: float | None = None):
        boxes = [h.body(0).bounds for h in board.footprints if h.pads]
        if board.outline is not None:
            boxes.append(board.outline.bounds)
        self.x0 = min(b[0] for b in boxes) - 2.0
        self.y0 = min(b[1] for b in boxes) - 2.0
        self.nx = int((max(b[2] for b in boxes) + 2.0 - self.x0) / STEP) + 1
        self.ny = int((max(b[3] for b in boxes) + 2.0 - self.y0) / STEP) + 1
        self.lab = np.full((self.ny, self.nx), FREE, dtype=np.int32)
        self.ids: dict[str, int] = {}
        self.elems: dict[str, list[tuple[int, BaseGeometry, tuple]]] = {}
        self.outside = np.zeros((self.ny, self.nx), dtype=bool)
        if board.outline is not None:
            interior = board.outline.buffer(-INFLATE)
            for j0 in range(0, self.ny, 512):                       # in strips: do not build the whole grid at once
                X, Y = self._xy(j0, min(self.ny, j0 + 512), 0, self.nx)
                self.outside[j0:j0 + X.shape[0], :] = ~shapely.contains_xy(interior, X, Y)
        self.edge = None                                          # cells farther than `edge` from the board border
        if edge is not None and board.outline is not None:
            interior = board.outline.buffer(-edge)
            self.edge = np.zeros((self.ny, self.nx), dtype=bool)
            for j0 in range(0, self.ny, 512):
                X, Y = self._xy(j0, min(self.ny, j0 + 512), 0, self.nx)
                self.edge[j0:j0 + X.shape[0], :] = shapely.contains_xy(interior, X, Y)
        for h in board.footprints:
            if h.ref not in exclude:
                self.put(h)

    def inside(self, x0, y0, x1, y1) -> np.ndarray:
        """Per box (arrays): are the corners, side midpoints and centre inside the area `edge` away from the border?"""
        ok = np.ones(len(x0), dtype=bool)
        xm, ym = (x0 + x1) / 2, (y0 + y1) / 2
        for x, y in ((x0, y0), (x1, y0), (x0, y1), (x1, y1), (xm, y0), (xm, y1), (x0, ym), (x1, ym), (xm, ym)):
            i = ((x - self.x0) / STEP).astype(int)
            j = ((y - self.y0) / STEP).astype(int)
            out = (i < 0) | (j < 0) | (i >= self.nx) | (j >= self.ny)
            ok &= ~out
            ok[~out] &= self.edge[j[~out], i[~out]]
        return ok

    # -- indices and coordinates
    def _xy(self, j0, j1, i0, i1):
        xs = self.x0 + STEP * (np.arange(i0, i1) + 0.5)
        ys = self.y0 + STEP * (np.arange(j0, j1) + 0.5)
        return np.meshgrid(xs, ys)

    def _range(self, b) -> tuple[int, int, int, int]:
        i0 = max(0, int((b[0] - self.x0) / STEP))
        j0 = max(0, int((b[1] - self.y0) / STEP))
        i1 = min(self.nx, int((b[2] - self.x0) / STEP) + 2)
        j1 = min(self.ny, int((b[3] - self.y0) / STEP) + 2)
        return j0, j1, i0, i1

    def id(self, net: str) -> int:
        return self.ids.setdefault(net, len(self.ids))

    # -- painting
    def _paint(self, k: int, g: BaseGeometry, b):
        j0, j1, i0, i1 = self._range(b)
        if j1 <= j0 or i1 <= i0:
            return
        X, Y = self._xy(j0, j1, i0, i1)
        m = shapely.contains_xy(g, X, Y)
        z = self.lab[j0:j1, i0:i1]
        z[m & (z == FREE)] = k
        z[m & (z != FREE) & (z != k)] = SEVERAL

    def put(self, h):
        el = []
        for p, inf in zip(h.pads, inflations(h)):
            if p.copper and on_front(p):
                g = p.polygon().buffer(inf, quad_segs=4)                 # round clearance, like the DRC
                k = self.id(p.net or f"__{h.ref}:{p.number}")
                el.append((k, g, g.bounds))
                self._paint(k, g, g.bounds)
        self.elems[h.ref] = el

    def lift(self, h):
        el = self.elems.pop(h.ref, [])
        if not el:
            return
        b = (min(e[2][0] for e in el), min(e[2][1] for e in el), max(e[2][2] for e in el), max(e[2][3] for e in el))
        j0, j1, i0, i1 = self._range(b)
        self.lab[j0:j1, i0:i1] = FREE
        for lst in self.elems.values():               # repaint what touches the area (painting is idempotent)
            for k, g, gb in lst:
                if gb[0] <= b[2] and gb[2] >= b[0] and gb[1] <= b[3] and gb[3] >= b[1]:
                    self._paint(k, g, gb)

    def window(self, x0, y0, x1, y1) -> "Window":
        return Window(self, *self._range((x0, y0, x1, y1)))


class Window:
    """A crop of a Raster: what length(), gap() and blocks() see."""

    def __init__(self, r: Raster, j0: int, j1: int, i0: int, i1: int):
        self.r, self.j0, self.i0 = r, j0, i0
        self.ny, self.nx = j1 - j0, i1 - i0
        self.x0 = r.x0 + STEP * i0
        self.y0 = r.y0 + STEP * j0
        self.lab = r.lab[j0:j1, i0:i1]
        self.outside = r.outside[j0:j1, i0:i1]
        self._cache: dict[str, np.ndarray] = {}

    def mask(self, g: BaseGeometry) -> np.ndarray:
        """Cells of the window inside `g` (only the box of `g` is evaluated)."""
        m = np.zeros((self.ny, self.nx), dtype=bool)
        b = g.bounds
        i0 = max(0, int((b[0] - self.x0) / STEP))
        j0 = max(0, int((b[1] - self.y0) / STEP))
        i1 = min(self.nx, int((b[2] - self.x0) / STEP) + 2)
        j1 = min(self.ny, int((b[3] - self.y0) / STEP) + 2)
        if i1 > i0 and j1 > j0:
            xs = self.x0 + STEP * (np.arange(i0, i1) + 0.5)
            ys = self.y0 + STEP * (np.arange(j0, j1) + 0.5)
            X, Y = np.meshgrid(xs, ys)
            m[j0:j1, i0:i1] = shapely.contains_xy(g, X, Y)
        return m

    def blocked(self, net: str, extra: list[tuple[str, BaseGeometry]] = ()) -> np.ndarray:
        """Cells a track of `net` can NOT pass through (copper of other nets + off board)."""
        if net not in self._cache:
            k = self.r.ids.get(net, -99)
            self._cache[net] = ((self.lab != FREE) & (self.lab != k)) | self.outside
        b = self._cache[net]
        for r, g in extra:
            if r != net:
                b = b | self.mask(g.buffer(INFLATE, quad_segs=4))
        return b


def _dilate(m: np.ndarray, square: bool) -> np.ndarray:
    o = m.copy()
    o[1:, :] |= m[:-1, :]
    o[:-1, :] |= m[1:, :]
    o[:, 1:] |= m[:, :-1]
    o[:, :-1] |= m[:, 1:]
    if square:
        o[1:, 1:] |= m[:-1, :-1]
        o[1:, :-1] |= m[:-1, 1:]
        o[:-1, 1:] |= m[1:, :-1]
        o[:-1, :-1] |= m[1:, 1:]
    return o


def _front(reached: np.ndarray, free: np.ndarray, stop, step_limit: int) -> tuple[int | None, np.ndarray]:
    """Alternating cross/square wavefront from `reached` through `free`. Work is done only in the box of the front
    (+1 cell), which grows step by step: it is small at first. `stop(reached, j0, j1, i0, i1)` → True to cut.
    Returns (steps taken, or None if it runs out without stopping; reached)."""
    ny, nx = reached.shape
    jj, ii = np.nonzero(reached)
    j0, j1, i0, i1 = jj.min(), jj.max() + 1, ii.min(), ii.max() + 1
    for k in range(1, step_limit):
        a0, a1, b0, b1 = max(0, j0 - 1), min(ny, j1 + 1), max(0, i0 - 1), min(nx, i1 + 1)
        zone = reached[a0:a1, b0:b1]
        new = _dilate(zone, square=bool(k % 2)) & free[a0:a1, b0:b1]
        if (new == zone).all():
            return None, reached
        reached[a0:a1, b0:b1] = new
        j0, j1, i0, i1 = a0, a1, b0, b1
        if stop(reached, j0, j1, i0, i1):
            return k, reached
    return None, reached


def length(v: Window, blocked: np.ndarray, a: BaseGeometry, b: BaseGeometry, limit: float = 30.0) -> float | None:
    """Length (mm) of the shortest track from the border of `a` to the border of `b` through free cells; None if it
    does not get there."""
    ini, end = v.mask(a), v.mask(b)
    if not ini.any() or not end.any():
        return None
    if (ini & end).any():
        return 0.0
    free = ~blocked | ini | end
    k, _ = _front(ini.copy(), free, lambda m, j0, j1, i0, i1: (m[j0:j1, i0:i1] & end[j0:j1, i0:i1]).any(),
                  int(limit / STEP))
    return None if k is None else k * STEP


def blocks(own: BaseGeometry, a: BaseGeometry, b: BaseGeometry) -> bool:
    """Does pad `own` (of another net, in the same part) stand in the straight line between `a` and `b`?"""
    line = shapely.shortest_line(a, b)
    if line is None or line.length == 0:
        return False
    return line.buffer(HALF_TRACK).intersects(own.buffer(CLEARANCE))


def gap(v: Window, blocked: np.ndarray, pad: BaseGeometry, enough: float = math.inf) -> float:
    """mm² of free space connected to the pad (what the fill could take), inside the window. With `enough`, counting
    stops as soon as that area is reached (all that matters is whether there is enough)."""
    ini = v.mask(pad)
    n_ini = int(ini.sum())
    free = ~blocked | ini
    cells = enough / (STEP * STEP)
    _, reached = _front(ini.copy(), free, lambda m, *_: m.sum() - n_ini >= cells, 4 * max(v.nx, v.ny))
    return float(reached.sum() - n_ini) * STEP * STEP
