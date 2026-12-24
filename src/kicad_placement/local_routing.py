"""Approximate local routing: what a designer "sees" when looking at a small area of the board.

It is not a router: it estimates whether a track can go from one pad to another through the free space and how long it
is, in a small window and on a fine grid. Alternating cross/square wavefront (octagonal metric, ≈ Euclidean ±8 %). It
also tells whether the part itself blocks the straight line between two pads, and how much free space a
ground pad has for the fill to reach it (GND vias are placed at the end; see DESIGN.md).
"""
from __future__ import annotations

import math
from functools import lru_cache

import numpy as np
import shapely
from shapely.geometry.base import BaseGeometry

CLEARANCE = 0.2        # mm copper to copper
HALF_TRACK = 0.1       # 0.2 mm track
STEP = 0.05            # mm per cell
MARGIN = 1.5           # mm around what matters


FREE, SEVERAL = -1, -2
ROWS_EVERY = 12        # steps of a wavefront from one crop of its rows to the next
INFLATE = CLEARANCE + HALF_TRACK
INFLATE_FINE = 0.15    # minimum for fine-pitch pins (F7): their same-IC pin rule (0.15) and the track gets narrower


def inflations(h) -> list[float]:
    """How much each pad is inflated: INFLATE, unless the footprint is fine-pitch. Then, at most half the gap to its
    neighbour in the same footprint (minimum INFLATE_FINE): otherwise the inflated neighbours meet over the pad and the
    track cannot get out (LQFP-128 at 0.4 mm pitch: 16 decoupling capacitors "without a route" that are routed on the
    board)."""
    pads = [p.polygon() for p in h.pads]
    if h.size < 3:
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


def _cell(v: float, step: float = STEP) -> int:
    """Global index of the cell holding coordinate `v`."""
    return math.floor(v / step)


def _centres(kx: int, ky: int, j0: int, j1: int, i0: int, i1: int, step: float = STEP):
    """Centres of the cells [j0, j1) × [i0, i1) of a grid whose first cell is the global (kx, ky): always the same
    numbers for the same global cell. The columns' x as one row and the rows' y as one column (they broadcast)."""
    return (kx + np.arange(i0, i1) + 0.5)[None] * step, (ky + np.arange(j0, j1) + 0.5)[:, None] * step


def _range(b, kx: int, ky: int, nx: int, ny: int, step: float = STEP) -> tuple[int, int, int, int]:
    """Cells (j0, j1, i0, i1) of a grid starting at the global (kx, ky), of nx × ny, that cover the box `b`."""
    return (max(0, _cell(b[1], step) - ky), min(ny, _cell(b[3], step) - ky + 2),
            max(0, _cell(b[0], step) - kx), min(nx, _cell(b[2], step) - kx + 2))


class Tiles:
    """A shape seen in squares of a grid, each wholly inside it, wholly outside or neither: most boxes are inside or
    outside with a few sums, and only the rest are measured with shapely, with the same answer (F81)."""

    def __init__(self, g: BaseGeometry, across: int = 64):
        shapely.prepare(g)
        x0, y0, x1, y1 = g.bounds
        self.g, self.step = g, max((x1 - x0) / across, (y1 - y0) / across, 0.1)
        self.x, self.y = x0 - self.step, y0 - self.step                       # with a ring of squares outside
        nx, ny = (math.ceil(d / self.step) + 2 for d in (x1 - x0, y1 - y0))
        X, Y = np.meshgrid(self.x + np.arange(nx) * self.step, self.y + np.arange(ny) * self.step)
        e = 1e-9                                                              # (a square too large errs on neither side)
        squares = shapely.box(X - e, Y - e, X + self.step + e, Y + self.step + e)
        touched = shapely.intersects(g, squares)
        full = touched.copy()
        full[touched] = shapely.contains(g, squares[touched])
        self.full = full
        self.touched, self.not_full = (np.pad(m.cumsum(axis=0).cumsum(axis=1), ((1, 0), (1, 0))) for m in (touched, ~full))

    def _any(self, sums: np.ndarray, x0, y0, x1, y1) -> np.ndarray:
        """Is any of the squares counted in `sums` under each box?"""
        ny, nx = sums.shape
        i0, i1 = (np.clip(np.floor((x - self.x) / self.step).astype(int), 0, nx - 2) for x in (x0, x1))
        j0, j1 = (np.clip(np.floor((y - self.y) / self.step).astype(int), 0, ny - 2) for y in (y0, y1))
        return sums[j1 + 1, i1 + 1] - sums[j0, i1 + 1] - sums[j1 + 1, i0] + sums[j0, i0] > 0

    def contains(self, x0, y0, x1, y1) -> np.ndarray:
        """Per box: does the shape contain it?"""
        out = ~self._any(self.not_full, x0, y0, x1, y1)
        i = np.flatnonzero(~out)
        out[i] = shapely.contains(self.g, shapely.box(x0[i], y0[i], x1[i], y1[i]))
        return out

    def enters(self, x0, y0, x1, y1, most: float) -> np.ndarray:
        """Per box: is more than `most` mm² of it inside the shape?"""
        out = np.zeros(len(x0), dtype=bool)
        i = np.flatnonzero(self._any(self.touched, x0, y0, x1, y1))
        d = 0.05                             # a point this far inside the box, in a square inside the shape: d² at least
        if most < d * d / 2 and len(i) and min((x1 - x0)[i].min(), (y1 - y0)[i].min()) > 2 * d:
            ny, nx = self.full.shape
            for x, y in ((x0 + d, y0 + d), (x1 - d, y0 + d), (x0 + d, y1 - d), (x1 - d, y1 - d)):
                u = np.clip(np.floor((x[i] - self.x) / self.step).astype(int), 0, nx - 1)
                v = np.clip(np.floor((y[i] - self.y) / self.step).astype(int), 0, ny - 1)
                out[i[self.full[v, u]]] = True
            i = i[~out[i]]
        boxes = shapely.box(x0[i], y0[i], x1[i], y1[i])
        cut = shapely.intersects(self.g, boxes)
        out[i[cut]] = shapely.area(shapely.intersection(self.g, boxes[cut])) > most
        return out


def _copper_cells(h) -> list[tuple[str, int, int, np.ndarray]]:
    """The cells that the front copper of `h` takes, inflated (`inflations`): (its net or a name for none, the global row
    and column of the first cell, the cells) of each pad. Kept in the part, like its shapes (F81)."""
    if "cells" not in h._boxes:
        out = []
        for p, inf in zip(h.pads, inflations(h)):
            if p.copper and on_front(p):
                g = p.polygon().buffer(inf, quad_segs=4)                 # round clearance, like the DRC
                x0, y0, x1, y1 = (_cell(v) for v in g.bounds)
                out.append((p.net or f"__{h.ref}:{p.number}", y0, x0,
                            shapely.contains_xy(g, *_centres(x0, y0, 0, y1 - y0 + 2, 0, x1 - x0 + 2))))
        h._boxes["cells"] = out
    return h._boxes["cells"]


@lru_cache(maxsize=4)
def _inside_outline(outline: bytes, d: float) -> tuple[int, int, np.ndarray]:
    """The cells inside an outline (WKB), farther than `d` from it: (global row and column of the first one, cells). A run
    makes a dozen rasters of the same board (F81)."""
    g = shapely.from_wkb(outline)
    x0, y0, x1, y1 = (_cell(v) for v in g.bounds)
    interior, out = g.buffer(-d), np.zeros((y1 - y0 + 1, x1 - x0 + 1), dtype=bool)
    for j in range(0, out.shape[0], 512):                         # in strips: do not build the whole grid at once
        out[j:j + 512] = shapely.contains_xy(interior, *_centres(x0, y0, j, min(j + 512, out.shape[0]), 0, out.shape[1]))
    out.flags.writeable = False
    return y0, x0, out


class Raster:
    """Label grid of the whole board (front side), painted once: in each cell, FREE, the index of the net whose copper
    (inflated by clearance + half track) takes it, or SEVERAL. Removing or adding a part only repaints its area.

    The cells are those of a global grid: cell n spans [n·STEP, (n+1)·STEP) on each axis, whatever the extent of the
    board. Before, the grid started 2 mm before the leftmost footprint, so parts not placed yet, lying below the board,
    shifted it by a fraction of a cell when rotated, and the route lengths and the proposal changed with them."""

    def __init__(self, board, exclude: set[str] = frozenset(), edge: float | None = None):
        self.board = board                                       # for its net classes only (`track_room`): its parts move
        boxes = [h.body(0).bounds for h in board.footprints if h.pads]
        if board.outline is not None:
            boxes.append(board.outline.bounds)
        boxes = boxes or [(0.0, 0.0, 0.0, 0.0)]                  # F73: nothing on the board
        self.kx = _cell(min(b[0] for b in boxes) - 2.0)          # global index of the first column and row
        self.ky = _cell(min(b[1] for b in boxes) - 2.0)
        self.nx = _cell(max(b[2] for b in boxes) + 2.0) - self.kx + 1
        self.ny = _cell(max(b[3] for b in boxes) + 2.0) - self.ky + 1
        self.lab = np.full((self.ny, self.nx), FREE, dtype=np.int32)
        self.ids: dict[str, int] = {}
        self._tiles: dict[int, Tiles] = {}                        # by id: they keep the shape
        self.elems: dict[str, list[tuple[int, int, int, np.ndarray]]] = {}      # (label, first row and column, cells)
        self.outside = np.zeros((self.ny, self.nx), dtype=bool)
        if board.outline is not None:
            self.outside = ~self._inside_board(INFLATE)
        self.edge = None                                          # cells farther than `edge` from the board border
        if edge is not None and board.outline is not None:
            self.edge = self._inside_board(edge)
        for h in board.footprints:
            if h.ref not in exclude:
                self.put(h)

    def _inside_board(self, d: float) -> np.ndarray:
        """The cells of the grid farther than `d` from the edge of the board."""
        j, i, cells = _inside_outline(shapely.to_wkb(self.board.outline), d)
        out = np.zeros((self.ny, self.nx), dtype=bool)
        j, i = j - self.ky, i - self.kx                           # (the grid goes 2 mm beyond the board)
        out[j:j + cells.shape[0], i:i + cells.shape[1]] = cells
        return out

    def tiles(self, g: BaseGeometry) -> Tiles:
        """`g`, a shape of the board that does not change, as `Tiles`."""
        if id(g) not in self._tiles:
            self._tiles[id(g)] = Tiles(g)
        return self._tiles[id(g)]

    def inside(self, x0, y0, x1, y1) -> np.ndarray:
        """Per box (arrays): are the corners, side midpoints and centre inside the area `edge` away from the border?"""
        xm, ym = (x0 + x1) / 2, (y0 + y1) / 2
        return self._all_inside(((x0, y0), (x1, y0), (x0, y1), (x1, y1), (xm, y0), (xm, y1), (x0, ym), (x1, ym),
                                 (xm, ym)), len(x0))

    def inside_points(self, X, Y, pts) -> np.ndarray:
        """Per position (X, Y) of a part: are its points `pts` (relative to it) inside that area? For a part turned off
        the 90° steps, whose box is much larger than itself (`place._samples`)."""
        return self._all_inside(((X + dx, Y + dy) for dx, dy in pts), len(X))

    def _all_inside(self, points, n: int) -> np.ndarray:
        ok = np.ones(n, dtype=bool)
        for x, y in points:
            i = np.floor(x / STEP).astype(int) - self.kx
            j = np.floor(y / STEP).astype(int) - self.ky
            out = (i < 0) | (j < 0) | (i >= self.nx) | (j >= self.ny)
            ok &= ~out
            ok[~out] &= self.edge[j[~out], i[~out]]
        return ok

    # -- indices and coordinates
    def _xy(self, j0, j1, i0, i1):
        return _centres(self.kx, self.ky, j0, j1, i0, i1)

    def _range(self, b) -> tuple[int, int, int, int]:
        return _range(b, self.kx, self.ky, self.nx, self.ny)

    def id(self, net: str) -> int:
        return self.ids.setdefault(net, len(self.ids))

    # -- painting
    def _paint(self, k: int, j: int, i: int, cells: np.ndarray, box=None):
        """Labels the `cells`, whose first one is (j, i) of this grid, with `k`; only those in `box` (rows and columns, as
        `_range`), if given."""
        r0, r1, c0, c1 = box or (0, self.ny, 0, self.nx)
        j0, j1, i0, i1 = max(r0, j), min(r1, j + cells.shape[0]), max(c0, i), min(c1, i + cells.shape[1])
        if j1 <= j0 or i1 <= i0:
            return
        m, z = cells[j0 - j:j1 - j, i0 - i:i1 - i], self.lab[j0:j1, i0:i1]
        free = z == FREE
        z[m & ~free & (z != k)] = SEVERAL
        z[m & free] = k

    def put(self, h):
        el = self.elems[h.ref] = [(self.id(net), j - self.ky, i - self.kx, cells) for net, j, i, cells in _copper_cells(h)]
        for e in el:
            self._paint(*e)

    def lift(self, h):
        el = self.elems.pop(h.ref, [])
        if not el:
            return
        # F60: its cells reach one or two beyond the part, and its neighbours lost that edge each time it was lifted
        b = (max(0, min(j for _, j, _, _ in el)), min(self.ny, max(j + c.shape[0] for _, j, _, c in el)),
             max(0, min(i for _, _, i, _ in el)), min(self.nx, max(i + c.shape[1] for _, _, i, c in el)))
        self.lab[b[0]:b[1], b[2]:b[3]] = FREE
        for lst in self.elems.values():               # what else is in the cells freed is painted again
            for e in lst:
                self._paint(*e, b)

    def window(self, x0, y0, x1, y1) -> "Window":
        return Window(self, *self._range((x0, y0, x1, y1)))


class Window:
    """A crop of a Raster: what length(), gap() and blocks() see."""

    step = STEP

    def __init__(self, r: Raster, j0: int, j1: int, i0: int, i1: int):
        self.r, self.j0, self.i0 = r, j0, i0
        self.ny, self.nx = j1 - j0, i1 - i0
        self.kx, self.ky = r.kx + i0, r.ky + j0
        self.lab = r.lab[j0:j1, i0:i1]
        self.outside = r.outside[j0:j1, i0:i1]
        self._cache: dict[str, np.ndarray] = {}
        self._grown: dict[int, tuple[BaseGeometry, np.ndarray]] = {}     # by id: the shape, kept, and its cells

    def mask(self, g: BaseGeometry) -> np.ndarray:
        """Cells of the window inside `g` (only the box of `g` is evaluated)."""
        m = np.zeros((self.ny, self.nx), dtype=bool)
        j0, j1, i0, i1 = self.range(g.bounds)
        if i1 > i0 and j1 > j0:
            m[j0:j1, i0:i1] = shapely.contains_xy(g, *self.centres(j0, j1, i0, i1))
        return m

    def range(self, b) -> tuple[int, int, int, int]:
        return _range(b, self.kx, self.ky, self.nx, self.ny, self.step)

    def centres(self, j0: int, j1: int, i0: int, i1: int):
        return _centres(self.kx, self.ky, j0, j1, i0, i1, self.step)

    def blocked(self, net: str, extra: list[tuple[str, BaseGeometry]] = ()) -> np.ndarray:
        """Cells a track of `net` can NOT pass through (copper of other nets + off board)."""
        if net not in self._cache:
            k = self.r.ids.get(net, -99)
            self._cache[net] = ((self.lab != FREE) & (self.lab != k)) | self.outside
        b = self._cache[net]
        for r, g in extra:
            if r != net:
                if id(g) not in self._grown:
                    self._grown[id(g)] = g, self.mask(g.buffer(INFLATE, quad_segs=4))
                b = b | self._grown[id(g)][1]
        return b


def _bits(m: np.ndarray) -> int:
    """The cells of `m` as one integer, row after row, each with a spare bit at its end that is always 0: so a step left
    or right does not come out at the other side of the window."""
    w = np.zeros((m.shape[0], m.shape[1] + 1), dtype=bool)
    w[:, :-1] = m
    return int.from_bytes(np.packbits(w, bitorder="little").tobytes(), "little")


def _cells(bits: int, ny: int, nx: int) -> np.ndarray:
    """The opposite of `_bits`."""
    n = ny * (nx + 1)
    b = np.frombuffer(bits.to_bytes((n + 7) // 8, "little"), dtype=np.uint8)
    return np.unpackbits(b, count=n, bitorder="little").reshape(ny, nx + 1)[:, :-1].astype(bool)


def _rows(bits: int, w: int) -> tuple[int, int]:
    """The first and the last row with a cell of `bits`, in rows of `w`."""
    return ((bits & -bits).bit_length() - 1) // w, (bits.bit_length() - 1) // w


def _front(ini: int, free: int, w: int, step_limit: int, end: int = 0):
    """Alternating square/cross wavefront from the cells `ini` through `free`, with rows of `w` bits (`_bits`): after each
    step, the cells reached, as (cells, how many bits before the first of them), until nothing new is or there are no more
    steps. A step is a few shifts of the whole window, several times faster than with arrays. It takes two steps without
    anything new to know: a cross does not go on along a pass one cell wide at 45°, and the square after it does (F62).
    Every few steps it keeps only the rows that the next ones can reach and, given the `end` it goes to, those from where
    the steps left can get there: the others change nothing (F81)."""
    lo, hi = _rows(ini, w)
    to = _rows(end, w) if end else None
    m, k, steps = ini, 0, step_limit - 1
    while k < steps:
        n = min(ROWS_EVERY, steps - k)
        r0, r1 = max(0, lo - k - n), hi + k + n
        if to:
            r0, r1 = max(r0, to[0] - (steps - k)), min(r1, to[1] + steps - k)
            if r1 < r0:
                return
        s, some = r0 * w, (1 << (r1 - r0 + 1) * w) - 1
        m, f, last, stuck = m >> s & some, free >> s & some, None, False
        for k in range(k + 1, k + n + 1):
            m, last = m | m << 1 | m >> 1, m
            m = (m | m << w | m >> w if k % 2 else m | last << w | last >> w) & f
            if m == last and stuck:
                return
            stuck = m == last
            yield m, s
        m <<= s


def length(v: Window, blocked: np.ndarray, a: BaseGeometry, b: BaseGeometry, limit: float = 30.0) -> float | None:
    """Length (mm) of the shortest track from the border of `a` to the border of `b` through free cells; None if it
    does not get there."""
    ini, end = _bits(v.mask(a)), _bits(v.mask(b))
    if not ini or not end:
        return None
    if ini & end:
        return 0.0
    for k, (m, s) in enumerate(_front(ini, _bits(~blocked) | ini | end, v.nx + 1, int(limit / v.step), end), 1):
        if m & end >> s:
            return k * v.step
    return None


@lru_cache(maxsize=1 << 16)
def _step_back(now: int, before: int, last: tuple[int, int] | None, square: int) -> tuple[int, tuple[int, int]]:
    """For `path`: from a cell reached at step n, one of those around it reached at n - 1 (`now`: 3 × 3 cells, as bits),
    or, past a corner, at n - 2 (`before`; that step was a cross) → (how many steps back, which one). The same way as the
    `last` one, if it can."""
    near = [(0, -1), (0, 1), (-1, 0), (1, 0)] + ([(-1, -1), (-1, 1), (1, -1), (1, 1)] if square else [])
    first, _, _, dj, di = min((-(before >> bit & 1), (dj, di) != last, abs(dj) + abs(di), dj, di)
                              for dj, di in near if now >> (bit := (dj + 1) * 3 + di + 1) & 1)
    return 1 - first, (dj, di)


def path(v: Window, blocked: np.ndarray, a: BaseGeometry, b: BaseGeometry | np.ndarray,
         limit: float = 30.0) -> tuple[float, list[tuple[float, float]]] | None:
    """Like `length`, with the way it goes: (mm, its points on the board, from `b` to `a`). `b` may be the cells to get
    to, any of them."""
    c0, c1, most = 0, v.nx, int(limit / v.step)
    if not isinstance(b, np.ndarray):                # the columns from where it can get there in time (F81)
        (*_, a0, a1), (*_, b0, b1) = v.range(a.bounds), v.range(b.bounds)
        c0, c1 = max(0, min(a0, b0, (a0 + b0 - most) // 2)), min(v.nx, max(a1, b1, (a1 + b1 + most) // 2 + 1))
    ini, end = _bits(v.mask(a)[:, c0:c1]), _bits((b if isinstance(b, np.ndarray) else v.mask(b))[:, c0:c1])
    if not ini or not end:
        return None
    if ini & end:
        return 0.0, []
    w, steps = c1 - c0 + 1, [(ini, 0)]               # the cells reached at each one
    for m, s in _front(ini, _bits(~blocked[:, c0:c1]) | ini | end, w, most, end):
        steps.append((m, s))
        if m & end >> s:
            break
    else:
        return None
    k = n = len(steps) - 1
    first = (steps[k][0] << steps[k][1]) & end
    at, last = (first & -first).bit_length() - 1, None
    out, around = [divmod(at, w)], 7 | 7 << w | 7 << 2 * w

    def there(m: int, before: int) -> int:           # the 3 × 3 cells around `at`, as 9 bits
        s = at - w - 1 - before
        m = (m >> s if s >= 0 else m << -s) & around
        return m & 7 | m >> w - 3 & 56 | m >> 2 * w - 6 & 448

    while n > 0:                                     # back, step by step; straight on where it can
        back, last = _step_back(there(*steps[n - 1]), there(*steps[n - 2]) if n > 1 else 0, last, n % 2)
        n, at = n - back, at + last[0] * w + last[1]
        out.append(divmod(at, w))
    return k * v.step, [((v.kx + c0 + i + 0.5) * v.step, (v.ky + j + 0.5) * v.step) for j, i in out]


def distances(v: Window, blocked: np.ndarray, a: BaseGeometry, limit: float = 30.0) -> np.ndarray:
    """`length` from the border of `a` to every cell of the window at once (F61): mm, inf where no track gets to."""
    last = ini = _bits(v.mask(a))
    planes: list[int] = []                           # the step each cell is reached at, one integer per binary digit
    for k, (m, s) in enumerate(_front(ini, _bits(~blocked) | ini, v.nx + 1, int(limit / v.step)), 1) if ini else ():
        m <<= s
        planes += [0] * (k.bit_length() - len(planes))
        for d in range(len(planes)):
            if k >> d & 1:
                planes[d] |= m ^ last
        last = m
    at = sum((_cells(p, v.ny, v.nx) * float(1 << d) for d, p in enumerate(planes)), np.zeros((v.ny, v.nx)))
    return np.where(_cells(last, v.ny, v.nx), at * v.step, np.inf)


def track_room(board, a, b, own, supply: bool) -> float:
    """mm there have to be from pad `own` to the middle of a track between pads `a` and `b` (F71): the clearance of their
    net classes, plus half of the track. On the way of the `supply` (a decoupling capacitor's), it is as wide as its class
    says; what only takes a little from the rail (a feedback resistor) gets by with the Default one. Never wider than the
    pads it joins."""
    width = min(board.width(a.net) if supply else min(board.width(a.net), board.track), a.width, a.height, b.width, b.height)
    return max(board.clearance(a.net), board.clearance(own.net)) + width / 2


def blocks(own: BaseGeometry, a: BaseGeometry, b: BaseGeometry, room: float) -> bool:
    """Does pad `own` (of another net, in the same part) stand in the straight line between `a` and `b`? That is, closer
    to it than `room` mm (`track_room`)."""
    line = shapely.shortest_line(a, b)
    return line is not None and line.length > 0 and line.distance(own) < room - 1e-6


def gap(v: Window, blocked: np.ndarray, pad: BaseGeometry, enough: float = math.inf) -> float:
    """mm² of free space connected to the pad (what the fill could take), inside the window. With `enough`, counting
    stops as soon as that area is reached (all that matters is whether there is enough)."""
    ini = _bits(v.mask(pad))
    n_ini = n = ini.bit_count()
    cells = enough / (STEP * STEP)
    for m, _ in _front(ini, _bits(~blocked) | ini, v.nx + 1, 4 * max(v.nx, v.ny)) if ini else ():
        n = m.bit_count()
        if n - n_ini >= cells:
            break
    return float(n - n_ini) * STEP * STEP
