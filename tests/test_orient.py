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


def test_rotations_follow_the_part_served():
    """Upright board: the usual four. Next to an IC turned 45°, its four. A pull-up between an upright IC and +3V3
    keeps the usual four even if a turned chip is on +3V3 too: power nets reach every IC."""
    from kicad_placement.orient import ANGLES, rotations
    c1 = _cap("C1", 14, 10, vcc_right=False)
    up = _board(_ic(), c1)
    assert rotations(up, c1, up.nets()) == ANGLES
    u1 = _ic().move_to(10, 10, 45)
    turned = _board(u1, c1)
    assert rotations(turned, c1, turned.nets(), [u1]) == (45, 135, 225, 315)    # its decoupling pin's IC
    assert rotations(turned, c1, turned.nets()) == (45, 135, 225, 315)          # only power nets: the parts on them
    assert rotations(turned, c1, turned.nets(), own=0) == (0, 45, 90, 135, 180, 225, 270, 315)
    u2 = Footprint("U2", "MCU", "QFN", 20, 20, 0, "F", [_pad("1", "SDA", 19, 20, "bidirectional"),
                                                         _pad("2", "+3V3", 21, 20, "power_in"),
                                                         _pad("3", "GND", 20, 21, "power_in")],
                   box(18.5, 18.5, 21.5, 21.5))
    r1 = Footprint("R1", "4k7", "R_0603", 20, 24, 0, "F", [_pad("1", "SDA", 19.2, 24), _pad("2", "+3V3", 20.8, 24)],
                   box(18.5, 23.4, 21.5, 24.6))
    mixed = _board(u1, u2, r1)
    assert rotations(mixed, r1, mixed.nets()) == ANGLES


def test_lines_a_capacitor_up_with_an_ic_turned_45():
    """The capacitor of the +3V3 pin of an IC turned 45°, upright, on the diagonal past the pin and with its ground pad
    towards it: it turns to 225°, along the diagonal, with its +3V3 pad towards the pin (route 1.75 → 0.6 mm). With
    only the 90° steps, the best was 180°: 0.75 mm, and askew to the side of the IC."""
    u1 = _ic().move_to(10, 10, 45)
    d = 3.0 / 2 ** 0.5                                         # 3 mm from the centre, past the +3V3 pin (KiCad: y down)
    c1 = _cap("C1", 10 + d, 10 - d, vcc_right=True)
    p = _board(u1, c1)
    assert verify(p).summary()["decoupling_route_mean"] > 1.7
    q, changes = orient(p)
    assert [(c.ref, c.angle_after) for c in changes] == [("C1", 225)]
    r = verify(q).summary()
    assert r["decoupling_route_mean"] < 0.7 and r["decoupling_blocked"] == 0 and r["overlaps"] == 0
    flipped = verify(_board(u1, c1.move_to(c1.x, c1.y, 180))).summary()
    assert flipped["decoupling_route_mean"] > r["decoupling_route_mean"] + 0.1
