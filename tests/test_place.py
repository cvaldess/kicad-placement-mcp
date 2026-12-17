"""Placer with synthetic cases: an IC with two +3V3 pins, two capacitors and a resistor."""
import pytest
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
