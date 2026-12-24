"""F81: the placer does not compute what does not change the result. Each shortcut is checked here against the whole
computation, written in the simplest way: they have to give exactly the same, not nearly.
"""
import json
import math

import numpy as np
import pytest
import shapely
from shapely.geometry import Point, Polygon, box

from kicad_placement.kicad_pcb import read_board
from kicad_placement.model import Board, Footprint, Pad, is_ground
from boards import BY1515 as BY, BY1515_RULES as RULES_BY, INA

public = pytest.mark.parametrize("path", [
    pytest.param(p, marks=pytest.mark.skipif(not p.exists(), reason=f"missing {p.stem}"), id=p.stem) for p in (BY, INA)])


# ------------------------------------------------------------------ shapes seen in squares

SHAPES = {
    "a board with a chamfer and a hole": Polygon([(0, 0), (30, 0), (30, 14), (24, 20), (0, 20)],
                                                 [[(10, 8), (14, 8), (14, 12), (10, 12)]]),
    "an L": Polygon([(5, 5), (25, 5), (25, 9), (9, 9), (9, 18), (5, 18)]),
    "a round one": Point(15, 10).buffer(6),
    "a sliver": Polygon([(3, 3), (27, 3.02), (27, 3.05), (3, 3.03)]),
}


@pytest.mark.parametrize("name", SHAPES)
def test_boxes_against_a_shape_seen_in_squares(name):
    """Most boxes are told to be inside a shape, or outside it, by the squares they are on. Boxes at random, and on a
    grid, that share sides with the shape and with its squares."""
    from kicad_placement.local_routing import Tiles
    g, rng = SHAPES[name], np.random.default_rng(1)
    tiles = Tiles(g)
    x, y = rng.uniform(-3, 33, 6000), rng.uniform(-3, 23, 6000)
    x[:2000], y[:2000] = np.round(x[:2000] * 4) / 4, np.round(y[:2000] * 4) / 4
    x[2000:3000] = tiles.x + np.round((x[2000:3000] - tiles.x) / tiles.step) * tiles.step
    w, h = (np.where(rng.random(6000) < 0.5, rng.uniform(0.05, 6, 6000), rng.choice([0.5, 1.0, 2.0], 6000)) for _ in "xy")
    boxes = shapely.box(x, y, x + w, y + h)
    assert np.array_equal(tiles.contains(x, y, x + w, y + h), shapely.contains(g, boxes))
    area, wide = shapely.area(shapely.intersection(g, boxes)), np.minimum(w, h) > 0.1     # (these, by their corners too)
    for most in (1e-6, 1e-3, 0.5):
        for i in (slice(None), wide):
            assert np.array_equal(tiles.enters(x[i], y[i], (x + w)[i], (y + h)[i], most), area[i] > most), most
    assert (area > 1e-3).any() and (area == 0).any()


# ------------------------------------------------------------------ the wavefront

def _steps(ini, free, most):
    """The cells reached after each step, over the whole window and to the end: a square, a cross, a square..."""
    out = [ini]
    for k in range(1, most):
        m = np.pad(out[-1], 1)
        cross = m[1:-1, 1:-1] | m[:-2, 1:-1] | m[2:, 1:-1] | m[1:-1, :-2] | m[1:-1, 2:]
        corners = m[:-2, :-2] | m[:-2, 2:] | m[2:, :-2] | m[2:, 2:]
        out.append((cross | corners if k % 2 else cross) & free)
    return out


def _back(steps, end):
    """The way from `end` to the first step: the first cell reached, and back, straight on where it can."""
    k = n = next((k for k, m in enumerate(steps) if (m & end).any()), None)
    if n is None:
        return None
    at, last = tuple(int(c) for c in np.argwhere(steps[n] & end)[0]), None
    out = [at]

    def reached(n, j, i):
        return n >= 0 and 0 <= j < end.shape[0] and 0 <= i < end.shape[1] and steps[n][j, i]
    while n > 0:
        near = [(0, -1), (0, 1), (-1, 0), (1, 0)] + ([(-1, -1), (-1, 1), (1, -1), (1, 1)] if n % 2 else [])
        # a cell reached at step n comes from one of n - 1, or, past a corner, of n - 2 (that step was a cross)
        n, _, _, *last = min((n - 1 - bool(reached(n - 2, at[0] + dj, at[1] + di)), [dj, di] != last, abs(dj) + abs(di),
                              dj, di) for dj, di in near if reached(n - 1, at[0] + dj, at[1] + di))
        at = at[0] + last[0], at[1] + last[1]
        out.append(at)
    return k, out


@pytest.mark.parametrize("seed", range(40))
def test_the_wavefront_looks_only_where_it_can_get_there(seed):
    """`length`, `path`, `distances` and `gap` crop the window to where the track can still get in time. On a maze, with
    a limit it meets or not, the same as over the whole window: the way too, cell by cell."""
    from kicad_placement.joint import _Area
    from kicad_placement.local_routing import STEP, distances, gap, length, path
    rng = np.random.default_rng(seed)
    nx, ny = (int(n) for n in rng.integers(12, 90, 2))
    v = _Area((0.0, 0.0, nx * STEP, ny * STEP), STEP)
    ny, nx = v.ny, v.nx
    blocked = rng.random((ny, nx)) < rng.choice([0.0, 0.2, 0.35, 0.45])
    for _ in range(3):                                                             # and some walls with a gap
        j, i = int(rng.integers(ny)), int(rng.integers(nx))
        blocked[j, :] |= np.arange(nx) != i
    a, b = (box(x, y, x + 2 * STEP, y + 3 * STEP) for x, y in rng.uniform(0, ((nx - 3) * STEP, (ny - 4) * STEP), (2, 2)))
    ini, end = v.mask(a), v.mask(b)
    assert ini.any() and end.any()
    for limit in (30.0, float(rng.uniform(0.2, 1.5)) * math.dist(a.centroid.coords[0], b.centroid.coords[0]) + 2 * STEP):
        most = int(limit / STEP)
        want = _back(_steps(ini, ~blocked | ini | end, most), end)
        assert length(v, blocked, a, b, limit) == (None if want is None else want[0] * STEP)
        got = path(v, blocked, a, b, limit)
        assert path(v, blocked, a, end, limit) == got                              # to a pad, or to its cells
        if want is None:
            assert got is None
        else:
            points = [((i + 0.5) * STEP, (j + 0.5) * STEP) for j, i in want[1]] if want[0] else []
            assert got == (want[0] * STEP, points)
        steps = np.array(_steps(ini, ~blocked | ini, most))
        want = np.where(steps.any(axis=0), steps.argmax(axis=0) * STEP, np.inf)
        assert np.array_equal(distances(v, blocked, a, limit), want)
    reached = _steps(ini, ~blocked | ini, 4 * max(nx, ny))[-1]
    assert gap(v, blocked, a) == float(reached.sum() - ini.sum()) * STEP * STEP


@pytest.mark.parametrize("turned", [False, True])
@pytest.mark.parametrize("other", [False, True])
def test_the_wavefront_with_just_the_steps_it_needs(turned, other):
    """A straight way, and one that goes round the end of a wall, with the limit they need and one step less: at each
    crop, the way is at its very edge."""
    from kicad_placement.joint import _Area
    from kicad_placement.local_routing import STEP, length, path
    for n, wall in ((70, False), (30, True)):
        m = np.zeros((80, 80), dtype=bool)
        ini, end, blocked = m.copy(), m.copy(), m.copy()
        if wall:                                        # back to back, on either side of the wall, open at one end
            ini[39, 5 + n], end[41, 5 + n], blocked[40, 6:] = True, True, True
        else:
            ini[4, 40], end[4 + n, 40] = True, True
        ini, end, blocked = (x[:, ::-1] if other and wall else x[::-1] if other else x for x in (ini, end, blocked))
        ini, end, blocked = (x.T if turned else x for x in (ini, end, blocked))
        v = _Area((0.0, 0.0, 80 * STEP, 80 * STEP), STEP)
        a, b = (Point(*((np.argwhere(x)[0][::-1] + 0.5) * STEP)).buffer(STEP / 4) for x in (ini, end))
        assert np.array_equal(v.mask(a), ini) and np.array_equal(v.mask(b), end)
        k, way = _back(_steps(ini, ~blocked | ini | end, 200), end)
        assert k >= 2 * n - 2 if wall else k == n
        limit = (k + 1.5) * STEP
        assert length(v, blocked, a, b, limit) == k * STEP and length(v, blocked, a, b, limit - STEP) is None
        assert path(v, blocked, a, b, limit) == (k * STEP, [((i + 0.5) * STEP, (j + 0.5) * STEP) for j, i in way])
        assert path(v, blocked, a, b, limit - STEP) is None


@public
def test_the_raster_as_painted_pad_by_pad(path):
    """The cells of each part are kept, and those inside the outline shared by all the rasters of a board."""
    from kicad_placement.local_routing import FREE, INFLATE, SEVERAL, Raster, inflations, on_front
    board = read_board(path)
    raster = Raster(board, edge=0.5)
    X, Y = np.meshgrid((raster.kx + np.arange(raster.nx) + 0.5) * 0.05, (raster.ky + np.arange(raster.ny) + 0.5) * 0.05)
    want, names = np.full(raster.lab.shape, FREE), {k: net for net, k in raster.ids.items()}
    for h in board.footprints:
        for p, inf in zip(h.pads, inflations(h)):
            if p.copper and on_front(p):
                g, k = p.polygon().buffer(inf, quad_segs=4), raster.ids[p.net or f"__{h.ref}:{p.number}"]
                x0, y0, x1, y1 = g.bounds
                j, i = np.ogrid[slice(*np.searchsorted(Y[:, 0], (y0, y1))), slice(*np.searchsorted(X[0], (x0, x1)))]
                m, z = shapely.contains_xy(g, X[j, i], Y[j, i]), want[j, i]
                want[j, i] = np.where(m, np.where((z == FREE) | (z == k), k, SEVERAL), z)
    assert names and np.array_equal(raster.lab, want)
    assert np.array_equal(raster.outside, ~shapely.contains_xy(board.outline.buffer(-INFLATE), X, Y))
    assert np.array_equal(raster.edge, shapely.contains_xy(board.outline.buffer(-0.5), X, Y))


# ------------------------------------------------------------------ the sites of a part

@pytest.mark.parametrize("seed", range(20))
def test_the_cheapest_sites_without_checking_them_all(seed, monkeypatch):
    """The sites come out by cost, the ones that pass the slow checks, as if all had been checked and sorted: ties, sites
    that fail, and what the slow checks add to a cost."""
    from kicad_placement import place as P
    rng = np.random.default_rng(seed)
    monkeypatch.setattr(P, "FIRST_CHECKED", int(rng.integers(1, 9)))
    looked, rows, costs, more = [], [], [], []
    for n in rng.integers(0, 60, 4):
        costs.append(np.round(rng.uniform(0, 5, n), int(rng.integers(0, 3))))
        more.append(np.where(rng.random(n) < 0.4, np.inf, rng.choice([0.0, 0.0, 3.0, 6.0], n)))
        rows.append((np.zeros(n), (lambda m: lambda i: (looked.extend(i), m[i])[1])(more[-1])))
    cost = np.concatenate(costs)
    whole = cost + np.concatenate(more)
    want = [i for i in np.argsort(np.round(whole, 9), kind="stable") if np.isfinite(whole[i])]
    assert list(P._cheapest(cost.copy(), rows)) == want
    looked.clear()
    if want:
        assert next(P._cheapest(cost.copy(), rows)) == want[0] and len(looked) <= len(cost)


@public
@pytest.mark.parametrize("some", [0, 1, 2, 3])
def test_the_cheapest_sites_of_a_real_board(path, some, monkeypatch):
    """The same with the parts of a real board, its isolation barriers, its tracks and its bodies: at each part placed,
    the sites looked at are the first ones of all of them, checked and sorted."""
    from kicad_placement import place as P
    rules = json.loads(RULES_BY.read_text(encoding="utf-8")) if path == BY and RULES_BY.exists() else {}
    lazy, seen = P._cheapest, []

    def both(cost, rows):
        whole = cost + np.concatenate([f[-1](np.arange(len(f[0]))) for f in rows])
        order = np.argsort(np.round(whole, 9), kind="stable")
        want = iter(order[np.isfinite(whole[order])].tolist())
        for i in lazy(cost, rows):
            assert i == next(want) and cost[i] == whole[i]
            seen.append(np.isfinite(whole).mean())
            yield i
    monkeypatch.setattr(P, "_cheapest", both)
    board = read_board(path)
    small = sorted(h.ref for h in board.footprints if len(h.pads) == 2 and h.ref[0] in "RC")[some::4]
    P.place(board, rules, movable=set(small), improvements=0, orient_at_end=False)
    assert len(seen) > 100 and min(seen) < 1.0                                      # and some did not pass


def test_what_is_left_to_check_some_sites_at_a_time():
    """The slow checks, and the tracks crossed, say the same of a site whatever others are asked with it: a capacitor
    that may go to either of two supply pins, with a signal between them, next to a keepout and a round test point."""
    from kicad_placement import place as P
    from kicad_placement.model import Keepout
    pin = lambda n, net, y, kind, x=17.6: Pad(n, net, x, y, 0.8, 0.2, 0.0, "rect", "smd", ("F.Cu",), pin_type=kind)
    two = lambda ref, nets, x, y: Footprint(ref, "", "", x, y, 0.0, "F", [
        Pad(n, net, x + d, y, 0.5, 0.5, 0.0, "rect", "smd", ("F.Cu",)) for n, net, d in zip("12", nets, (-0.5, 0.5))],
        box(x - 0.9, y - 0.5, x + 0.9, y + 0.5))
    u1 = Footprint("U1", "IC", "QFN", 20, 20, 0.0, "F", [pin("1", "V", 19.0, "power_in"), pin("2", "S", 20.0, "output"),
                                                         pin("3", "V", 21.0, "power_in"), pin("5", "IO", 19, "output", 22.4),
                                                         pin("4", "GND", 21, "power_in", 22.4)], box(17, 17, 23, 23))
    tp = Footprint("TP1", "", "", 13.5, 18.5, 0.0, "F", [Pad("1", "T", 13.5, 18.5, 1, 1, 0, "circle", "smd", ("F.Cu",))],
                   Point(13.5, 18.5).buffer(0.8))
    c1, r1 = two("C1", ("V", "GND"), 30, 30), two("R1", ("X", "S"), 13.5, 22.3)
    area = Keepout("", ("F.Cu",), box(10, 23, 14, 26), frozenset({"footprints"}))
    board = Board("x", "", [u1, tp, c1, r1], box(0, 0, 40, 40), keepouts=[area])
    nets = {net: [(h, p) for h, p in lst if h is not c1] for net, lst in board.nets().items()}
    pins = [(("U1", n), (17.6, y)) for n, y in (("1", 19.0), ("3", 21.0))]
    fan = P._fan(board, c1, nets, {}, [k for k, _ in pins])
    X, Y = (a.ravel() for a in np.meshgrid(np.arange(11, 17, 0.25), np.arange(15, 26, 0.25)))
    *_, ip, rest = P._first_filter(c1, c1.move_to(0, 0, 0), 0.0, np.column_stack([X, Y]), P._Obstacles([u1, tp, r1], set()),
                                   None, pins, {}, "V", board, [("keepout", area)], False, fan)
    whole = rest(np.arange(len(ip)))
    said = [set(whole[ip == k].tolist()) for k in (0, 1)]            # sites that do not pass, and to pin 3, that cross S
    assert said == [{0.0, np.inf}, {0.0, P.CROSS_PENALTY, np.inf}]
    rng = np.random.default_rng(8)
    for n in (1, 7, 100, len(ip)):
        i = rng.permutation(len(ip))[:n]
        assert np.array_equal(rest(i), whole[i])


def test_boxes_of_the_sites_column_by_column():
    from kicad_placement.place import TOUCH_MM, _boxes_hit
    rng = np.random.default_rng(2)
    X, Y = (a.ravel() for a in np.meshgrid(np.arange(0, 20, 0.25), np.arange(0, 12, 0.25)))
    lo = np.round(rng.uniform(0, 18, (30, 2)) * 4) / 4
    obstacles = np.column_stack([lo, lo + rng.choice([0.5, 1.0, 2.3], (30, 2))])
    x0, y0, x1, y1 = -1.0, -0.5, 1.0, 0.5
    want = np.array([[x + x0 < o[2] - TOUCH_MM and x + x1 > o[0] + TOUCH_MM and y + y0 < o[3] - TOUCH_MM
                      and y + y1 > o[1] + TOUCH_MM for o in obstacles] for x, y in zip(X, Y)])
    assert np.array_equal(_boxes_hit((x0, y0, x1, y1), X, Y, obstacles), want) and want.any()


@pytest.mark.parametrize("angle", [0.0, 30.0])
def test_copper_on_the_layers_of_the_part(angle):
    """The placer looks only at the copper on the layers of the pads, and measures with shapely only what it needs; a
    part on the front, one on the back and a through-hole one, against vias, tracks and arcs on four layers. The same as
    `measure` (`clashes`), site by site."""
    from kicad_placement.copper import BoardCopper
    from kicad_placement.model import Track, Via
    rng = np.random.default_rng(4)
    nets = ["A", "B", "C"]
    vias = [Via(*map(float, rng.uniform(-4, 4, 2)), 0.6, nets[k]) for k in rng.integers(0, 3, 8)]
    layers = ["F.Cu", "B.Cu", "In1.Cu", "In2.Cu"]
    tracks = [Track(*map(float, rng.uniform(-4, 4, 4)), 0.25, layers[n % 4], nets[n % 3],
                    mid=tuple(map(float, rng.uniform(-4, 4, 2))) if n % 5 == 0 else None) for n in range(20)]
    copper = BoardCopper(Board("x", "", [], box(-6, -6, 6, 6), vias=vias, tracks=tracks))
    X, Y = (a.ravel() for a in np.meshgrid(np.arange(-4, 4, 0.37), np.arange(-4, 4, 0.37)))
    for side, on in (("F", ("F.Cu",)), ("B", ("B.Cu",)), ("F", ("*.Cu",))):
        kind = "thru_hole" if on == ("*.Cu",) else "smd"
        pads = [Pad(n, net, x, 0, 0.9, 0.95, 0, "roundrect", kind, on, rratio=0.25)
                for n, net, x in (("1", "A", -0.8), ("2", "B", 0.8))]
        hr = Footprint("C9", "", "", 0, 0, 0, side, pads, box(-1.5, -0.75, 1.5, 0.75)).move_to(0, 0, angle)
        got = copper.free_at(hr, "C9", X, Y)
        want = [not list(copper.clashes(hr.move_to(float(x), float(y), angle))) for x, y in zip(X, Y)]
        assert np.array_equal(got, want) and got.any() and not got.all(), on


# ------------------------------------------------------------------ what is kept from one time to the next

def _said(todo):
    return [(q.name, q.alone, q.mm, q.line, sorted(q.vias), sorted(q.shut)) for q in todo]


@public
def test_short_tracks_laid_again_with_what_was_kept(path, monkeypatch):
    """Laid with what an earlier call left (the walls round each track, the cells inside the board), the short tracks go
    as when laid anew; also with hardly any room to keep the walls."""
    from kicad_placement import joint
    board = read_board(path)
    want = _said(joint.lay(board, joint.links(board, {}), vias=True))
    assert len(want) > 10 and any(mm for _, _, mm, *_ in want)
    kept = {}
    for walls in (joint.WALLS, 2):
        monkeypatch.setattr(joint, "WALLS", walls)
        assert _said(joint.lay(board, joint.links(board, {}), kept=kept, vias=True)) == want


def test_tracks_that_run_into_each_other_laid_with_what_was_kept(monkeypatch):
    """The same where the tracks have to go round one another (F62), as its parts move from one site to another and
    back; and the lines that clash are those that the distances say, with no look at their boxes."""
    from kicad_placement import joint
    from test_field_failures import F62_BEFORE, _f62_board
    ties = [(("C1", "1"), ("U1", "1")), (("C4", "1"), ("U1", "4"))]
    boards = [_f62_board(F62_BEFORE[:n] + ((x, 18.5 + 0.7 * n, 0),) + F62_BEFORE[n + 1:])
              for n in range(5) for x in (12.25, 15.1)]
    kept, went_round = {}, 0
    for board in [_f62_board(F62_BEFORE), *boards, *boards[::-1], _f62_board(F62_BEFORE)]:
        with monkeypatch.context() as m:
            m.setattr(joint, "_farther", lambda a, b, d: False)
            want = _said(joint.lay(board, joint.links(board, {}, ties), vias=True))
        assert _said(joint.lay(board, joint.links(board, {}, ties), kept=kept, vias=True)) == want
        went_round += sum(mm is None or mm > alone for _, alone, mm, *_ in want if alone is not None)
    assert went_round > 20


def test_cells_of_a_shape_in_blocks():
    from kicad_placement.joint import _Area
    g, kept = SHAPES["a board with a chamfer and a hole"], {}
    for x, y, w, h in ((-1, -1, 5, 4), (9.3, 7.1, 6, 3), (22, 12, 9, 9.7), (9.3, 7.1, 6, 3)):
        v = _Area((x, y, x + w, y + h), 0.025)
        assert np.array_equal(v.cells_in(g, kept, 100), v.mask(g))


def test_boxes_farther_apart_than_a_distance():
    """What the boxes say is farther than `d` is never nearer."""
    from kicad_placement.joint import _farther
    rng = np.random.default_rng(6)
    lines = [shapely.LineString(np.round(rng.uniform(0, 5, 2) + rng.uniform(-1, 1, (3, 2)), 1)) for _ in range(60)]
    far = [(_farther(a.bounds, b.bounds, d), a.distance(b) >= d) for a in lines for b in lines for d in (0.2, 0.5)]
    assert not any(boxes and not really for boxes, really in far) and sum(boxes for boxes, _ in far) > 1000


@public
def test_the_nets_that_go_on_past_the_small_parts(path):
    from kicad_placement.verify import fan_through
    board = read_board(path)
    nets, found = board.nets(), set()
    for ic in (h for h in board.footprints if len(h.pads) > 4):
        mine = {p.net for p in ic.pads if p.net and not is_ground(p.net)}
        hang = {h.ref for net in mine for h, _ in nets.get(net, []) if h is not ic and len(h.pads) <= 4}
        beyond = lambda net: any(h is not ic and h.ref not in hang for h, _ in nets.get(net, []))
        want = {net: beyond(net) or any(
            beyond(q.net) for h, _ in nets.get(net, []) if h.ref in hang for q in h.pads
            if q.net and q.net != net and q.net not in mine and not is_ground(q.net)) for net in mine}
        assert fan_through(ic, nets) == want
        found |= set(want.values())
    assert found == {True, False}


@pytest.mark.skipif(not BY.exists() or not RULES_BY.exists(), reason="missing BY1515 or its rules")
def test_the_pads_on_each_side_of_a_barrier():
    """Kept for each part and for the last sets of parts: moving one and back, as those of a barrier just made."""
    from kicad_placement.barriers import barriers_of
    board, rules = read_board(BY), json.loads(RULES_BY.read_text(encoding="utf-8"))
    kept = barriers_of(board, rules, reserve=True)
    assert kept
    moved = [h.move_to(h.x + 1, h.y, h.angle) if h.ref[0] == "C" else h for h in board.footprints]
    for fps in (board.footprints, moved, board.footprints, moved[:40]):
        for b, new in zip(kept, barriers_of(board, rules, reserve=True)):
            for inside in (True, False):
                got, want = b.pads(fps, inside, "F"), new.pads(fps, inside, "F")
                assert (got is None and want is None) or got.equals_exact(want, 0.0)
