"""Orientation step with synthetic cases."""
from shapely.geometry import box

from kicad_placement.model import Footprint, Board
from kicad_placement.orient import _fits, orient
from kicad_placement.verify import verify
from test_verify import _ic, _cap, _pad, _board


def test_straightens_the_blocked_decoupling():
    p = _board(_ic(), _cap("C1", 14, 10, vcc_right=True))         # ground pad towards the IC
    q, changes = orient(p)
    assert [c.ref for c in changes] == ["C1"]
    assert abs(((changes[0].angle_after - changes[0].angle_before) % 360) - 180) < 0.1
    assert verify(q).summary()["decoupling_blocked"] == 0


def test_does_not_trade_one_overlap_for_another():
    # a private board, 30-11: R2 under a module was rotated because it stepped less on the module… and began stepping on
    # D3. Here: rotating R1 lowers its overlap with M1 (3.0 → 2.3 mm²) but creates one with R2 (0.4 mm²). The total
    # drops; it is not valid.
    r1 = Footprint("R1", "1k", "R_0603", 10, 10, 0, "F",
                   [_pad("1", "A", 9.2, 10), _pad("2", "B", 10.8, 10)], box(8.5, 9.4, 11.5, 10.6))
    r2 = Footprint("R2", "1k", "R_0603", 10, 11.8, 0, "F",
                   [_pad("1", "X", 9.2, 11.8), _pad("2", "Y", 10.8, 11.8)], box(8.5, 11.2, 11.5, 12.4))
    m1 = box(0, 0, 20, 10.4)
    rotated = r1.move_to(10, 10, 90)
    neighbours = [m1, r2.body()]
    assert rotated.body().intersection(r2.body()).area > 0.1                 # the case is real
    assert sum(rotated.body().intersection(v).area for v in neighbours) < sum(r1.body().intersection(v).area for v in neighbours)
    assert not _fits(rotated, r1, neighbours, Board("s", "0", [r1, r2], box(0, 0, 30, 30)))


def test_leaves_alone_what_is_fine_and_the_anchors():
    good = _board(_ic(), _cap("C1", 14, 10, vcc_right=False))
    assert orient(good)[1] == []
    bad = _board(_ic(), _cap("C1", 14, 10, vcc_right=True))
    assert orient(bad, {"anchors": ["C1"]})[1] == []


def test_does_not_rotate_into_an_overlap():
    # a vertical resistor with a neighbour right next to each side: laying it down would step on them
    r = Footprint("R1", "1k", "R_0603", 20, 10, 90, "F",
                  [_pad("1", "A", 20, 9.2), _pad("2", "B", 20, 10.8)], box(19.4, 8.5, 20.6, 11.5))
    left = Footprint("R2", "1k", "R_0603", 18.5, 10, 90, "F",
                     [_pad("1", "X", 18.5, 9.2), _pad("2", "Y", 18.5, 10.8)], box(17.9, 8.5, 19.1, 11.5))
    right = Footprint("R3", "1k", "R_0603", 21.5, 10, 90, "F",
                      [_pad("1", "X2", 21.5, 9.2), _pad("2", "Y2", 21.5, 10.8)], box(20.9, 8.5, 22.1, 11.5))
    target = Footprint("J1", "con", "Conn", 10, 10, 0, "F",
                       [_pad("1", "A", 10, 10), _pad("2", "B", 10, 11), _pad("3", "Z", 10, 12)], box(9, 9, 11, 13))
    p = Board("s", "0", [r, left, right, target], box(0, 0, 30, 30))
    assert [c.ref for c in orient(p, {"anchors": ["R2", "R3"]})[1]] == []
