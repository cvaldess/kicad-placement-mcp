"""Moving and rotating in the model has to give what KiCad gave (IPC test of 30-11-2026: C50 +5 mm and +90°)."""
from shapely.geometry import box

from kicad_placement.model import Footprint, Pad, frame


def _c50():
    pads = [Pad("1", "+5V", 95.49, 116.59, 1.0, 1.45, 180, "roundrect", "smd", ("F.Cu",)),
            Pad("2", "GND", 92.54, 116.59, 1.0, 1.45, 180, "roundrect", "smd", ("F.Cu",))]
    return Footprint("C50", "10u", "C_1206", 94.015, 116.59, 180.0, "F", pads, box(91.69, 115.415, 96.34, 117.765))


def test_move_and_rotate_like_kicad():
    h = _c50().move_to(99.015, 116.59, 270)
    p = {q.number: (round(q.x, 3), round(q.y, 3)) for q in h.pads}
    assert p == {"1": (99.015, 115.115), "2": (99.015, 118.065)}       # what kipy returned after the commit
    x0, y0, x1, y1 = h.courtyard.bounds
    assert (round(x1 - x0, 3), round(y1 - y0, 3)) == (2.35, 4.65)       # the box rotates with the footprint
    assert abs((x0 + x1) / 2 - 99.015) < 1e-9


def test_round_trip():
    h0 = _c50()
    h = h0.move_to(10, 20, 33).move_to(h0.x, h0.y, h0.angle)
    for a, b in zip(h.pads, h0.pads):
        assert abs(a.x - b.x) < 1e-9 and abs(a.y - b.y) < 1e-9


def test_the_same_pose_from_anywhere():
    """F36: a pose depends only on where it goes. Before, the same pose reached from another site or rotation differed
    by 1e-14 mm, enough to break an exact tie between two sites the other way."""
    h0 = _c50()
    ways = [h0.move_to(10, 20, 90), h0.move_to(3.7, -1.3, 0).move_to(10, 20, 90),
            h0.move_to(55.55, 7.25, 33).move_to(-4.1, 17.3, 270).move_to(10, 20, 90)]
    for h in ways[1:]:
        assert [(p.x, p.y, p.angle) for p in h.pads] == [(p.x, p.y, p.angle) for p in ways[0].pads]
        assert h.courtyard.equals_exact(ways[0].courtyard, 0)
    back = ways[2].move_to(h0.x, h0.y, h0.angle)
    assert [(p.x, p.y, p.angle) for p in back.pads] == [(p.x, p.y, p.angle) for p in h0.pads]


def test_frame():
    """Where the axes of a footprint point: 0 at the 90° steps, 45 for a chip turned towards its antenna."""
    assert {frame(a) for a in (0, 90, 180, 270, 360, -90, 89.9999)} == {0.0}
    assert frame(45) == frame(135) == frame(315) == 45.0
    assert frame(30) == frame(120) == 30.0
