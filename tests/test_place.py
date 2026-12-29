"""Placer with synthetic cases: an IC with two +3V3 pins, two capacitors and a resistor."""
import pytest
from shapely.affinity import rotate, translate
from shapely.geometry import box

from kicad_placement.model import Footprint, Pad, Board
from kicad_placement.place import place
from kicad_placement.verify import verify


def _p(n, net, x, y, w, h, pin_type="passive"):
    return Pad(n, net, x, y, w, h, 0, "rect", "smd", ("F.Cu",), pin_type=pin_type)


def _board():
    u1 = Footprint("U1", "IC", "QFN", 20, 20, 0, "F", [
        _p("1", "+3V3", 18.6, 20, 1.0, 0.4, "power_in"),     # left
        _p("2", "GND", 21.4, 20, 1.0, 0.4, "power_in"),      # right
        _p("3", "+3V3", 20, 18.6, 0.4, 1.0, "power_in"),     # top
        _p("4", "A", 20, 21.4, 0.4, 1.0, "output"),          # bottom
    ], box(17.8, 17.8, 22.2, 22.2))
    j1 = Footprint("J1", "con", "Conn", 5, 20, 0, "F", [
        _p("1", "B", 5, 19, 0.8, 0.8), _p("2", "X", 5, 20, 0.8, 0.8), _p("3", "Y", 5, 21, 0.8, 0.8)],
        box(4.2, 18.2, 5.8, 21.8))

    def cap(ref, x):
        return Footprint(ref, "100n", "C_0402", x, 35, 0, "F",
                         [_p("1", "+3V3", x - 0.5, 35, 0.5, 0.5), _p("2", "GND", x + 0.5, 35, 0.5, 0.5)],
                         box(x - 1.0, 34.6, x + 1.0, 35.4))
    r1 = Footprint("R1", "1k", "R_0402", 30, 30, 0, "F",
                   [_p("1", "A", 29.5, 30, 0.5, 0.5), _p("2", "B", 30.5, 30, 0.5, 0.5)], box(29, 29.6, 31, 30.4))
    return Board("synthetic", "0", [u1, j1, cap("C1", 33), cap("C2", 37), r1], box(0, 0, 40, 40))


def test_each_capacitor_to_its_pin_unblocked():
    done, placed, no_room = place(_board(), improvements=1)
    assert no_room == []
    pins = {c.ref: c.reason for c in placed if c.ref.startswith("C")}
    assert {m.split(" ")[2] for m in pins.values()} == {"U1:1", "U1:3"}     # one per pin ("decoupling of U1:1")
    r = verify(done).summary()
    assert r["overlaps"] == 0 and r["decoupling_blocked"] == 0
    assert r["decoupling_route_mean"] < 1.5


def test_near_constraint():
    rules = {"constraints": [{"type": "near", "a": "R1", "b": "J1", "max": 1.0}]}
    done, _, _ = place(_board(), rules, improvements=1)
    (r,) = verify(done, rules).constraints
    assert r["excess"] < 0.1


def test_zone_constraint():
    rules = {"constraints": [{"type": "zone", "refs": ["R1"], "rect": [10, 25, 16, 31]}]}
    done, _, _ = place(_board(), rules, improvements=1)
    x0, y0, x1, y1 = done.by_ref()["R1"].body(0).bounds
    assert x0 >= 10 and y0 >= 25 and x1 <= 16 and y1 <= 31


def test_ic_turned_45_degrees():
    """The IC turned 45° (an RF chip facing its antenna): its capacitors line up with its sides and sit next to their
    pins. The quick filter compared boxes, and the box of a part turned 45° doubles its area: its empty corners are
    where the capacitors go, so they ended up beyond them (mean route 1.6 mm; upright, 0.65)."""
    from dataclasses import replace
    from kicad_placement.model import frame
    b = _board()
    b = replace(b, footprints=[h.move_to(20, 20, 45) if h.ref == "U1" else h for h in b.footprints])
    done, placed, no_room = place(b, improvements=1)
    assert no_room == []
    hs = done.by_ref()
    assert {frame(hs[r].angle) for r in ("C1", "C2")} == {45.0}
    r = verify(done).summary()
    assert r["overlaps"] == 0 and r["decoupling_blocked"] == 0
    assert r["decoupling_route_mean"] < 0.8


@pytest.mark.parametrize("beyond", ["keepout", "edge"])
def test_ic_turned_45_degrees_next_to_a_diagonal(beyond):
    """An RF chip turned 45° with a diagonal parallel to the side of its pin 3, just beyond its courtyard: an antenna
    keepout 1.1 mm away, or the board edge (a chamfer) 1.4 mm away, room for a 0402 lined up with that side, with its
    copper 0.5 mm from the edge. The quick filter measured the turned capacitor with its box, which reaches 1.4 mm from
    its centre along the diagonal instead of 0.4, and threw away every site on that side."""
    import math
    from dataclasses import replace
    from shapely.geometry import Polygon
    from kicad_placement.model import Keepout, frame
    b = _board()
    u1 = b.by_ref()["U1"].move_to(20, 20, -45)
    p3 = next(p for p in u1.pads if p.number == "3")
    nx, ny = (p3.x - 20) / math.hypot(p3.x - 20, p3.y - 20), (p3.y - 20) / math.hypot(p3.x - 20, p3.y - 20)
    d, far = (3.3 if beyond == "keepout" else 3.6), 30.0      # the courtyard side is 2.2 mm from the centre
    corners = [(d, far), (d, -far), (far, -far), (far, far)]
    area = Polygon([(20 + nx * a - ny * t, 20 + ny * a + nx * t) for a, t in corners]).intersection(b.outline)
    assert not any(h.body(0).intersects(area) for h in b.footprints if h.ref in ("J1", "R1"))
    b = replace(b, footprints=[u1 if h.ref == "U1" else h for h in b.footprints])
    if beyond == "keepout":
        b = replace(b, keepouts=[Keepout("ANTENNA", ("F.Cu",), area, frozenset({"footprints"}))])
    else:
        b = replace(b, outline=b.outline.difference(area))
    done, placed, no_room = place(b, improvements=1)
    assert no_room == []
    r = verify(done).summary()
    assert r["in_keepout"] == 0 and r["edge"] == 0 and r["overlaps"] == 0 and r["decoupling_blocked"] == 0
    # in the gap: pad to pin at least 1.2 mm (0.8 of the chip's courtyard beyond the pin, 0.4 of the capacitor's);
    # with the boxes it went beyond the corner (keepout: 2.67 mm away)
    (c,) = [c for c in placed if "U1:3" in c.reason]
    h = done.by_ref()[c.ref]
    pad = next(p for p in h.pads if p.net == "+3V3")
    assert frame(h.angle) == 45.0 and math.dist((pad.x, pad.y), (p3.x, p3.y)) < 1.5, (h.angle, pad, p3)


def test_quick_filter_measures_a_turned_part_by_its_shape():
    """The edge and keepouts, above; here the corner of an "outside" rectangle pointing at a 0402 turned 45°, and a
    barrier strip parallel to its long side, both 0.2–0.3 mm clear of it: the quick filter keeps the site. With its box,
    which reaches 1.4 mm from its centre along the diagonal instead of 0.4, it overlapped both. Moved 0.57 mm towards
    them, it does overlap, and the filter has to say so."""
    import numpy as np
    from shapely.geometry import Polygon
    from kicad_placement.place import _Obstacles, _filter
    b = _board()
    c1 = b.by_ref()["C1"]
    hr = c1.move_to(0.0, 0.0, 45)
    p1 = next(p for p in hr.pads if p.number == "1")
    assert p1.x < 0 < p1.y                                       # its long axis along (1, -1), the short one (1, 1)
    u = lambda s, t: ((s + t) / 2 ** 0.5, (s - t) / 2 ** 0.5)  # s along its short axis, t along its long one
    strip = Polygon([u(0.6, -5), u(0.6, 5), u(1.6, 5), u(1.6, -5)])
    cases = {"outside": ("outside", {"type": "outside", "rect": [0.5, 0.5, 5.5, 5.5]}), "barrier": ("forbidden", strip)}
    for name, r in cases.items():
        def at(x, y):
            return _filter(c1, hr, 45.0, np.array([[x, y]]), _Obstacles([], set()), None, [], {}, None, b, [r])
        assert at(0.0, 0.0) is not None, name
        assert at(0.4, 0.4) is None, name


def test_quick_filter_all_pairs_at_once_says_what_pair_by_pair_says():
    """E: `_real_hits` measures every site × obstacle pair at once, drops a site at its first clash and takes as sure,
    without measuring, the pairs whose inner circles overlap (a board turned 45° placed 18% faster). Among parts at
    random angles, upright and turned, and a through-hole header on the other side (its pads, in pieces), it has to say
    what the separating axes say pair by pair (`_overlap_sat`)."""
    import numpy as np
    from dataclasses import replace
    from kicad_placement.place import _Obstacles, _overlap_sat, _piece, _real_hits
    rng = np.random.default_rng(1)
    b = _board()
    hs = b.by_ref()
    placed = [replace(hs[r].move_to(float(x), float(y), float(a)), ref=f"{r}_{i}") for r in ("U1", "R1", "C2", "J1")
              for i, (x, y, a) in enumerate(rng.uniform([2, 2, 0], [18, 18, 360], size=(3, 3)))]
    placed += [replace(hs[r].move_to(x, y, 90.0), ref=f"{r}_up") for r, x, y in (("R1", 6.0, 14.0), ("U1", 15.0, 5.0))]
    hdr = Footprint("J9", "hdr", "PinHeader_2x05", 10, 10, 0, "B",
                    [Pad(str(i), "", 8.73 + 2.54 * (i % 2), 4.92 + 2.54 * (i // 2), 1.7, 1.7, 0, "circle", "thru_hole",
                         ("*.Cu",)) for i in range(10)], box(7.5, 3.8, 12.5, 16.2))
    placed.append(hdr.move_to(10, 10, 30))
    obst = _Obstacles(placed, set())
    use = [i for i, s in enumerate(obst.sides) if "F" in s]
    assert any(len(obst.pieces(i)) > 1 for i in use)              # the header's pads, on this side
    hr = hs["C1"].move_to(0.0, 0.0, 45)
    X, Y = (a.ravel() for a in np.meshgrid(np.arange(0, 20, 0.23), np.arange(0, 20, 0.23)))
    bx = obst.arrays[0][use]
    x0, y0, x1, y1 = hr.body().bounds
    hit = ((X[:, None] + x0 < bx[None, :, 2]) & (X[:, None] + x1 > bx[None, :, 0]) &
           (Y[:, None] + y0 < bx[None, :, 3]) & (Y[:, None] + y1 > bx[None, :, 1]))
    ok = rng.random(len(X)) < 0.9
    got = _real_hits(hit, hr, X, Y, obst, use, ok)
    mine, want = _piece(hr.body().convex_hull), np.zeros(len(X), dtype=bool)
    for j in use:
        for p in obst.pieces(j):
            want |= _overlap_sat(mine, p, X, Y)
    want &= ok
    assert np.array_equal(got, want), np.flatnonzero(got != want)
    assert want.any() and (ok & hit.any(axis=1) & ~want).any()     # clashes, and boxes that overlap without them


def test_f104_the_boxes_leave_out_nothing_that_overlaps():
    """Most candidates are discarded by their boxes, without looking at the separating axes: it has to say the same as
    the shapes themselves, with a corner inside the other's box, and touching along a side."""
    import numpy as np
    from kicad_placement.place import _overlap_sat, _piece
    a, b = box(-1, -0.5, 1, 0.5), rotate(box(-1.5, -0.4, 1.5, 0.4), 30, origin=(0, 0))
    X, Y = (m.ravel() for m in np.meshgrid(np.arange(-4, 4, 0.13), np.arange(-3, 3, 0.11)))
    got = _overlap_sat(_piece(a), _piece(b), X, Y)
    deep = np.array([translate(a, x, y).intersection(b).area for x, y in zip(X, Y)])
    assert got[deep > 1e-3].all() and not got[deep == 0].any()
    x0, y0, x1, y1 = b.bounds
    boxes = (X - 1 < x1) & (X + 1 > x0) & (Y - 0.5 < y1) & (Y + 0.5 > y0)
    assert got.any() and (boxes & ~got).any() and (~boxes).any()
    side = _overlap_sat(_piece(a), _piece(a), np.array([2.0, 2.0 - 5e-5, 2.0 - 5e-4, -2.0, 0.0]), np.zeros(5))
    assert side.tolist() == [False, False, True, False, True]      # touching is not overlapping


def _test_point(ref, x, y):
    """A TestPoint_Pad_D1.5mm: a round pad and a round courtyard (radius 1), which fill 79% of their box."""
    from shapely.geometry import Point
    return Footprint(ref, "TP", "TestPoint_Pad_D1.5mm", x, y, 0, "F",
                     [Pad("1", "SIG", x, y, 1.5, 1.5, 0, "circle", "smd", ("F.Cu",))], Point(x, y).buffer(1.0))


def test_quick_filter_upright_measures_a_round_body_by_its_shape():
    """Upright, the quick filter measured every part by its box. A body that does not fill its box (a round test point,
    the stepped courtyard of a SOT-23, the pads of a header on the other side) kept parts out of where a designer puts
    them: of the parts that fit in 48 boards of one designer, 107 did not pass the filter where they were; now 47 (most
    of the rest, in the notches of concave courtyards). A 0402 at the corner of the box of a round test point, 0.13 mm
    clear of its courtyard: the filter keeps the site, as the exact check does, and the test point beside the 0402 too;
    moved 0.3 mm towards it, it overlaps, and the filter has to say so."""
    import numpy as np
    from kicad_placement.place import _Obstacles, _clashes_with, _filter
    c1, tp = _board().by_ref()["C1"], _test_point("TP1", 10.0, 10.0)
    for x, y, fits in ((11.8, 11.2, True), (11.5, 10.9, False)):            # its corner at (10.8, 10.8): 1.13 mm away
        obst = _Obstacles([tp], set())
        assert (_clashes_with(c1.move_to(x, y, 0.0), obst) is None) == fits
        assert (_filter(c1, c1.move_to(0.0, 0.0, 0.0), 0.0, np.array([[x, y]]), obst, None, [], {}, None)
                is not None) == fits, (x, y)
        there = _Obstacles([c1.move_to(x, y, 0.0)], set())
        assert (_filter(tp, tp.move_to(0.0, 0.0, 0.0), 0.0, np.array([[10.0, 10.0]]), there, None, [], {}, None)
                is not None) == fits, (x, y)


def test_quick_filter_upright_says_what_the_separating_axes_say():
    """Among upright parts at random, round test points, a stepped SOT-23 and a through-hole header on the other side
    (its pads, in pieces), an upright 0402 and a round test point placed on a grid: the quick filter has to say what the
    separating axes say pair by pair (`_overlap_sat`), and keep sites that the boxes threw away."""
    import numpy as np
    from dataclasses import replace
    from shapely.geometry import Polygon
    from kicad_placement.place import _Obstacles, _filter, _overlap_sat, _piece
    rng = np.random.default_rng(5)
    b = _board()
    hs = b.by_ref()
    cross = Polygon([(-0.7, -1.7), (0.7, -1.7), (0.7, -0.9), (1.7, -0.9), (1.7, 0.9), (0.7, 0.9), (0.7, 1.7),
                     (-0.7, 1.7), (-0.7, 0.9), (-1.7, 0.9), (-1.7, -0.9), (-0.7, -0.9)])
    sot = Footprint("U5", "SOT", "SOT-23", 0, 0, 0, "F", [_p("1", "A", -1.1, -0.95, 0.9, 0.6),
                    _p("2", "B", -1.1, 0.95, 0.9, 0.6), _p("3", "C", 1.1, 0, 0.9, 0.6)], cross)
    hdr = Footprint("J9", "hdr", "PinHeader_2x05", 10, 10, 0, "B",
                    [Pad(str(i), "", 8.73 + 2.54 * (i % 2), 4.92 + 2.54 * (i // 2), 1.7, 1.7, 0, "circle", "thru_hole",
                         ("*.Cu",)) for i in range(10)], box(7.5, 3.8, 12.5, 16.2))
    kinds = [_test_point("TP", 0, 0), sot, hs["R1"], hs["U1"]]
    placed = [replace(h.move_to(float(x), float(y), float(a)), ref=f"{h.ref}_{i}") for i, h in enumerate(kinds * 3)
              for x, y, a in [(*rng.uniform(2, 18, 2), rng.choice([0, 90, 180, 270]))]]
    placed.append(hdr.move_to(4.0, 12.0, 90))
    obst = _Obstacles(placed, set())
    use = [i for i, s in enumerate(obst.sides) if "F" in s]
    X, Y = (a.ravel() for a in np.meshgrid(np.arange(0, 20, 0.23), np.arange(0, 20, 0.23)))
    bx = obst.arrays[0][use]
    for h in (hs["C1"], _test_point("TP9", 0, 0)):
        hr = h.move_to(0.0, 0.0, 0.0)
        out = _filter(h, hr, 0.0, np.column_stack([X, Y]), obst, None, [], {}, None)
        got = np.zeros(len(X), dtype=bool)
        if out is not None:
            got[np.flatnonzero(np.isin(X + 1j * Y, out[0] + 1j * out[1]))] = True
        mine, want = _piece(hr.body()), np.ones(len(X), dtype=bool)
        for j in use:
            for p in obst.pieces(j):
                want &= ~_overlap_sat(mine, p, X, Y)
        assert np.array_equal(got, want), (h.ref, np.flatnonzero(got != want))
        x0, y0, x1, y1 = hr.body().bounds
        hit = ((X[:, None] + x0 < bx[None, :, 2]) & (X[:, None] + x1 > bx[None, :, 0]) &
               (Y[:, None] + y0 < bx[None, :, 3]) & (Y[:, None] + y1 > bx[None, :, 1])).any(axis=1)
        assert (~want).any() and (want & hit).any(), h.ref                # clashes, and sites the boxes threw away
    assert obst.not_boxes[use].any() and not obst.not_boxes[use].all()   # boxes, and bodies that are not


def test_quick_filter_lets_courtyards_touch():
    """Two courtyards that just touch fit (KiCad's DRC and the exact check agree), but the boxes of the quick filter
    compared strictly, and in floating point they overlapped by 1e-14 mm at some coordinates: 7 parts of a designer's
    boards sat where the filter threw them out (two 0805 side by side). Overlapping by less than TOUCH_MM is touching,
    as with the separating axes. A 0402 against another one at many places: always in; 0.01 mm closer, out."""
    import numpy as np
    from kicad_placement.place import _Obstacles, _clashes_with, _filter
    c1 = _board().by_ref()["C1"]
    hr = c1.move_to(0.0, 0.0, 0.0)
    x0, _, x1, _ = hr.body().bounds
    strict = 0
    for x in np.round(np.arange(0.05, 15, 0.05), 2):
        other = c1.move_to(float(x), 5.0, 0.0)
        obst = _Obstacles([other], set())
        X = float(x) + (x1 - x0)
        strict += X + x0 < other.body().bounds[2]                # their boxes overlap, by floating point
        assert _clashes_with(c1.move_to(X, 5.0, 0.0), obst) is None
        assert _filter(c1, hr, 0.0, np.array([[X, 5.0]]), obst, None, [], {}, None) is not None, x
        assert _filter(c1, hr, 0.0, np.array([[X - 0.01, 5.0]]), obst, None, [], {}, None) is None, x
    assert strict > 0


@pytest.mark.parametrize("angle", [0.0, 30.0])
def test_quick_filter_measures_a_concave_body_by_its_pieces(angle):
    """A concave body was measured by its convex hull, which covers its notches, where a designer puts parts: of the
    parts that fit in 48 boards of one designer, 22 sat in one (a capacitor in the step of the courtyard of an MSOP-8,
    0.34 mm deep; resistors in that of an RJ45). Now it is cut in convex pieces (`_convex_parts`). Around a stepped
    SOT-23 and a U-shaped courtyard (whose hull fills its box), with a 0402 and with the SOT-23 itself as the part
    placed, upright and turned 30°: a site that overlaps them by more than 1e-3 mm² (shapely) is out, one more than
    1e-3 mm away is in, and some of those are in the notches of each, and with something in those of the SOT-23."""
    import numpy as np
    import shapely
    from shapely import affinity
    from shapely.geometry import Polygon
    from kicad_placement.place import _Obstacles, _convex_parts, _filter
    cross = Polygon([(-0.7, -1.7), (0.7, -1.7), (0.7, -0.9), (1.7, -0.9), (1.7, 0.9), (0.7, 0.9), (0.7, 1.7),
                     (-0.7, 1.7), (-0.7, 0.9), (-1.7, 0.9), (-1.7, -0.9), (-0.7, -0.9)])
    sot = Footprint("U5", "SOT", "SOT-23", 0, 0, 0, "F", [_p("1", "A", -1.1, -0.95, 0.9, 0.6),
                    _p("2", "B", -1.1, 0.95, 0.9, 0.6), _p("3", "C", 1.1, 0, 0.9, 0.6)], cross)
    u = Polygon([(-2.2, -1.5), (2.2, -1.5), (2.2, 1.5), (1.2, 1.5), (1.2, 0), (-1.2, 0), (-1.2, 1.5), (-2.2, 1.5)])
    cup = Footprint("U6", "U", "U-shaped", 0, 0, 0, "F", [_p("1", "A", -1.7, -0.7, 0.6, 0.6),
                    _p("2", "B", 1.7, -0.7, 0.6, 0.6)], u)
    for g in (cross, u):                                          # the pieces tile it, and each is convex
        parts = [Polygon(v) for v in _convex_parts(g)]
        assert len(parts) > 1 and shapely.union_all(parts).symmetric_difference(g).area < 1e-9
        assert all(abs(p.convex_hull.area - p.area) < 1e-9 for p in parts)
    placed = [sot.move_to(5.0, 5.0, 0.0), cup.move_to(11.0, 5.0, 0.0)]
    obst = _Obstacles(placed, set())
    X, Y = (a.ravel() for a in np.meshgrid(np.arange(1.0, 15.0, 0.11), np.arange(1.0, 9.0, 0.11)))
    for h in (_board().by_ref()["C1"], sot):
        hr = h.move_to(0.0, 0.0, angle)
        out = _filter(h, hr, angle, np.column_stack([X, Y]), obst, None, [], {}, None)
        got = np.isin(X + 1j * Y, out[0] + 1j * out[1])
        mine = np.array([affinity.translate(hr.body(), x, y) for x, y in zip(X, Y)])      # its body at each site
        area = sum(shapely.area(shapely.intersection(mine, o.body())) for o in placed)
        far = np.min([shapely.distance(mine, o.body()) for o in placed], axis=0) > 1e-3
        assert not (got & (area > 1e-3)).any() and got[far].all(), h.ref
        for o in placed:                                          # in the notches of each, and in those of the SOT-23
            assert (got & shapely.intersects(mine, o.body().convex_hull)).any(), (h.ref, o.ref)
        if h is sot:
            hull = np.array([affinity.translate(hr.body().convex_hull, x, y) for x, y in zip(X, Y)])
            in_hull = np.any([shapely.area(shapely.intersection(hull, o.body())) > 1e-3 for o in placed], axis=0)
            assert (got & in_hull).any()


def test_quick_filter_measures_a_through_hole_part_by_its_pads_on_the_other_side():
    """A through-hole part takes up its body on its own side and only its pads on the other (`occupancy`: KiCad's DRC
    compares courtyards side by side), and so does the exact check; the quick filter measured its whole body on both
    sides, and of the parts that fit in 48 boards of one designer it threw out 12 connectors and displays over parts on
    the back. An axial resistor on the front, with 0402s on the back and one on the front: a site that overlaps them by
    more than 1e-3 mm² (its body on the front, its pads on the back) is out, one more than 1e-3 mm away is in, and some
    of those have a 0402 of the back under its body."""
    import numpy as np
    import shapely
    from shapely import affinity
    from kicad_placement.place import _Obstacles, _filter

    def tht(n, x):
        return Pad(n, "AB"[int(n) - 1], x, 0, 1.6, 1.6, 0, "circle", "thru_hole", ("*.Cu", "*.Mask"))

    def cap(ref, x, y, side):
        cu = (f"{side}.Cu",)
        return Footprint(ref, "100n", "C_0402", x, y, 0, side,
                         [Pad("1", "+3V3", x - 0.5, y, 0.5, 0.5, 0, "rect", "smd", cu),
                          Pad("2", "GND", x + 0.5, y, 0.5, 0.5, 0, "rect", "smd", cu)],
                         box(x - 1, y - 0.4, x + 1, y + 0.4))
    r = Footprint("R9", "10k", "R_Axial_P7.62mm", 0, 0, 0, "F", [tht("1", -3.81), tht("2", 3.81)],
                  box(-4.9, -1.4, 4.9, 1.4))
    placed = [cap("C1", 10.0, 5.0, "B"), cap("C2", 20.0, 5.9, "B"), cap("C3", 30.0, 5.0, "F")]
    obst = _Obstacles(placed, set())
    X, Y = (a.ravel() for a in np.meshgrid(np.arange(3.0, 37.0, 0.17), np.arange(1.0, 9.0, 0.17)))
    hr = r.move_to(0.0, 0.0, 0.0)
    out = _filter(r, hr, 0.0, np.column_stack([X, Y]), obst, None, [], {}, None)
    got = np.isin(X + 1j * Y, out[0] + 1j * out[1])
    occ = dict(hr.occupancy())
    assert set(occ) == {"F", "B"}
    mine = {s: np.array([affinity.translate(g, x, y) for x, y in zip(X, Y)]) for s, g in occ.items()}
    area = sum(shapely.area(shapely.intersection(mine[o.side], o.body())) for o in placed)
    far = np.min([shapely.distance(mine[o.side], o.body()) for o in placed], axis=0) > 1e-3
    assert not (got & (area > 1e-3)).any() and got[far].all()
    under = np.any([shapely.intersects(mine["F"], o.body()) for o in placed if o.side == "B"], axis=0)
    assert (got & under).any()


def test_copper_of_a_turned_pad_as_shapely_measures_it():
    """E: the pads of a part turned off the 90° steps are measured against vias and tracks along their own axes, where
    their box hugs them and their cross fits (along the board's, their box was twice their size with no cross, and on a
    board turned 45° shapely measured 1.1 million pairs instead of 74 thousand). Among vias and tracks of its nets and
    of another, `free_at` has to say what shapely says, pad by pad."""
    import numpy as np
    import shapely
    from shapely import affinity
    from shapely.geometry import Point
    from kicad_placement.copper import QUAD_VIA, TOL_MM, BoardCopper
    from kicad_placement.model import Track, Via
    rng = np.random.default_rng(3)
    pads = [Pad(n, net, x, 0, 0.9, 0.95, 0, "roundrect", "smd", ("F.Cu",), rratio=0.25)
            for n, net, x in (("1", "+3V3", -0.8), ("2", "GND", 0.8))]
    c9 = Footprint("C9", "100n", "C_0603", 0, 0, 0, "F", pads, box(-1.5, -0.75, 1.5, 0.75)).move_to(0, 0, 30)
    nets = ["+3V3", "GND", "SIG"]
    vias = [Via(float(x), float(y), 0.6, nets[k], loose=bool(k % 2))
            for x, y, k in zip(*rng.uniform(-4, 4, (2, 14)), rng.integers(0, 3, 14))]
    tracks = [Track(*map(float, rng.uniform(-4, 4, 4)), float(w), layer, nets[k])
              for w, k, layer in zip(rng.uniform(0.15, 0.3, 8), rng.integers(0, 3, 8), ["F.Cu"] * 7 + ["B.Cu"])]
    board = Board("x", "", [], box(-6, -6, 6, 6), vias=vias, tracks=tracks)
    X, Y = (a.ravel() for a in np.meshgrid(np.arange(-4, 4, 0.13), np.arange(-4, 4, 0.13)))
    got = BoardCopper(board).free_at(c9, "C9", X, Y)
    copper = [(Point(v.x, v.y).buffer(v.diameter / 2, quad_segs=QUAD_VIA), 0.0, v.net, True) for v in vias] + \
        [(t.line(), t.width / 2, t.net, False) for t in tracks if t.layer == "F.Cu"]
    want = np.ones(len(X), dtype=bool)
    for p in c9.pads:
        moved = np.array([affinity.translate(p.polygon(), x, y) for x, y in zip(X, Y)])
        for g, half, net, via in copper:
            d = shapely.distance(g, moved) - half
            if net == p.net:
                want &= ~(d <= 0) if via else True                  # its net: a via if it touches it; a track, never
            else:
                want &= ~(d < max(board.clearance(net), board.clearance(p.net)) - TOL_MM)
    assert np.array_equal(got, want), np.flatnonzero(got != want)
    assert want.any() and (~want).any()
