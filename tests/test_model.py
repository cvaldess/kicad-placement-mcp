"""Moving and rotating in the model has to give what KiCad gave (IPC test of 30-11-2026: C50 +5 mm and +90°)."""
from shapely.geometry import box

from kicad_placement.model import Footprint, Pad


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
