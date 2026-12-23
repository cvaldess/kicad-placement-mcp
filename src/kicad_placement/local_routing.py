"""Approximate local routing: what a designer "sees" when looking at a small area of the board.

It is not a router: it estimates whether a track can go from one pad to another through the free space and how long it
is, in a small window and on a fine grid. Alternating cross/square wavefront (octagonal metric, ≈ Euclidean ±8 %). It
also tells whether the part itself blocks the straight line between two pads, and how much free space a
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
    numbers for the same global cell."""
    return np.meshgrid((kx + np.arange(i0, i1) + 0.5) * step, (ky + np.arange(j0, j1) + 0.5) * step)


def _range(b, kx: int, ky: int, nx: int, ny: int, step: float = STEP) -> tuple[int, int, int, int]:
    """Cells (j0, j1, i0, i1) of a grid starting at the global (kx, ky), of nx × ny, that cover the box `b`."""
    return (max(0, _cell(b[1], step) - ky), min(ny, _cell(b[3], step) - ky + 2),
            max(0, _cell(b[0], step) - kx), min(nx, _cell(b[2], step) - kx + 2))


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
        b = ((self.kx + i0) * STEP, (self.ky + j0) * STEP, (self.kx + i1) * STEP, (self.ky + j1) * STEP)
        for lst in self.elems.values():               # repaint what touches the cells freed (painting is idempotent):
            # F60: they reach a cell or two beyond the part, and its neighbours lost that edge each time it was lifted
            for k, g, gb in lst:
                if gb[0] <= b[2] and gb[2] >= b[0] and gb[1] <= b[3] and gb[3] >= b[1]:
                    self._paint(k, g, gb)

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
                b = b | self.mask(g.buffer(INFLATE, quad_segs=4))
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


def _front(ini: int, free: int, w: int, step_limit: int):
    """Alternating square/cross wavefront from the cells `ini` through `free`, with rows of `w` bits (`_bits`): the cells
    reached after each step, until nothing new is or there are no more steps. A step is a few shifts of the whole window,
    several times faster than with arrays. It takes two steps without anything new to know: a cross does not go on along
    a pass one cell wide at 45°, and the square after it does (F62)."""
    m, stuck = ini, False
    for k in range(1, step_limit):
        m, last = m | m << 1 | m >> 1, m
        m = (m | m << w | m >> w if k % 2 else m | last << w | last >> w) & free
        if m == last and stuck:
            return
        stuck = m == last
        yield m


def length(v: Window, blocked: np.ndarray, a: BaseGeometry, b: BaseGeometry, limit: float = 30.0) -> float | None:
    """Length (mm) of the shortest track from the border of `a` to the border of `b` through free cells; None if it
    does not get there."""
    ini, end = _bits(v.mask(a)), _bits(v.mask(b))
    if not ini or not end:
        return None
    if ini & end:
        return 0.0
    for k, m in enumerate(_front(ini, _bits(~blocked) | ini | end, v.nx + 1, int(limit / v.step)), 1):
        if m & end:
            return k * v.step
    return None


def path(v: Window, blocked: np.ndarray, a: BaseGeometry, b: BaseGeometry | np.ndarray,
         limit: float = 30.0) -> tuple[float, list[tuple[float, float]]] | None:
    """Like `length`, with the way it goes: (mm, its points on the board, from `b` to `a`). `b` may be the cells to get
    to, any of them."""
    ini, end = _bits(v.mask(a)), _bits(b if isinstance(b, np.ndarray) else v.mask(b))
    if not ini or not end:
        return None
    if ini & end:
        return 0.0, []
    w, steps = v.nx + 1, [ini]                       # the cells reached at each one
    for m in _front(ini, _bits(~blocked) | ini | end, w, int(limit / v.step)):
        steps.append(m)
        if m & end:
            break
    else:
        return None
    k = n = len(steps) - 1
    first = steps[k] & end
    at, last = (first & -first).bit_length() - 1, None
    out, around = [divmod(at, w)], 7 | 7 << w | 7 << 2 * w
    while n > 0:                                     # back, step by step; straight on where it can
        def there(m) -> int:                         # the 3 × 3 cells around `at`
            s = at - w - 1
            return (m >> s if s >= 0 else m << -s) & around
        # a cell reached at step n comes from one of n - 1, or, past a corner, of n - 2 (that step was a cross)
        now, before = there(steps[n - 1]), there(steps[n - 2]) if n > 1 else 0
        near = [(0, -1), (0, 1), (-1, 0), (1, 0)] + ([(-1, -1), (-1, 1), (1, -1), (1, 1)] if n % 2 else [])
        n, _, _, dj, di = min((n - 1 - (before >> bit & 1), (dj, di) != last, abs(dj) + abs(di), dj, di)
                              for dj, di in near if now >> (bit := (dj + 1) * w + di + 1) & 1)
        last, at = (dj, di), at + dj * w + di
        out.append(divmod(at, w))
    return k * v.step, [((v.kx + i + 0.5) * v.step, (v.ky + j + 0.5) * v.step) for j, i in out]


def distances(v: Window, blocked: np.ndarray, a: BaseGeometry, limit: float = 30.0) -> np.ndarray:
    """`length` from the border of `a` to every cell of the window at once (F61): mm, inf where no track gets to."""
    last = ini = _bits(v.mask(a))
    planes: list[int] = []                           # the step each cell is reached at, one integer per binary digit
    for k, m in enumerate(_front(ini, _bits(~blocked) | ini, v.nx + 1, int(limit / v.step)), 1):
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
    for m in _front(ini, _bits(~blocked) | ini, v.nx + 1, 4 * max(v.nx, v.ny)):
        n = m.bit_count()
        if n - n_ini >= cells:
            break
    return float(n - n_ini) * STEP * STEP
