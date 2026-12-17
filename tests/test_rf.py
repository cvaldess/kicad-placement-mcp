"""RF criteria taken from the 4ch-RF-FE board (MIT, KiCad 5.1, not in this repository), on synthetic boards:
M5, the bias-tee of an RF amplifier; M6, RF series parts along their line; M7, the choke leaves its line as a T."""
import math

import pytest
from shapely.geometry import box

from kicad_placement.model import Footprint, Pad, Board
from kicad_placement.orient import orient
from kicad_placement.place import place


def _pad(n, net, x, y, w=1.0, h=0.6):
    return Pad(n, net, x, y, w, h, 0.0, "rect", "smd", ("F.Cu",))      # no pin types, as in a KiCad 5 board


def _ic(ref, x, y, nets):
    """Three pins: left, bottom (ground) and right."""
    pads = [_pad("1", nets[0], x - 1.4, y), _pad("2", nets[1], x, y + 1.4), _pad("3", nets[2], x + 1.4, y)]
    return Footprint(ref, "IC", "SOT", x, y, 0.0, "F", pads, box(x - 2.2, y - 2.2, x + 2.2, y + 2.2))


def _two(ref, value, x, y, a, b):
    pads = [_pad("1", a, x - 0.5, y, 0.5, 0.5), _pad("2", b, x + 0.5, y, 0.5, 0.5)]
    return Footprint(ref, value, "", x, y, 0.0, "F", pads, box(x - 1.0, y - 0.4, x + 1.0, y + 0.4))


def _axis(h):
    a, b = h.pads
    return math.degrees(math.atan2(b.y - a.y, b.x - a.x)) % 180


def _bias_tee(u3=(45, 20)):
    """+12V → U1 (regulator) → +5V → L1 (43 nH) → RFOUT, the output of U2 (an RF amplifier without supply pins, like the
    ADL5611); C1 (330 pF) goes on to U3. On +5V, the ladder of the choke (68 pF, 1.2 nF, 1 µF) and two 10 µF for the
    regulator, all in a pile."""
    parts = [_ic("U1", 8, 20, ("+12V", "GND", "+5V")), _ic("U2", 30, 20, ("RFIN", "GND", "RFOUT")),
             _ic("U3", *u3, ("RF2", "GND", "X")),
             _two("L1", "43nH", 20, 34, "+5V", "RFOUT"), _two("C1", "330pF", 23, 34, "RFOUT", "RF2")]
    for i, (ref, v) in enumerate((("C2", "68pF"), ("C3", "1.2nF"), ("C4", "1uF"), ("C5", "10uF"), ("C6", "10uF"))):
        parts.append(_two(ref, v, 26 + 3 * i, 34, "+5V", "GND"))
    return Board("x", "", parts, box(0, 0, 60, 40))


def test_m5_an_rf_choke_is_not_a_buck():
    """M5: L1 is the choke of U2; a 470 nH inductor of a buck whose output goes back to its VOS pin, a 4.7 µH one or
    one with a bootstrap capacitor to the IC are not; nor is an inductor whose value is a part number."""
    from kicad_placement.verify import rf_choke, henries
    b = _bias_tee()
    assert [x.ref if hasattr(x, "ref") else x.number for x in rf_choke(b.by_ref()["L1"], b.nets())] == ["U2", "3", "1"]
    buck = _ic("U4", 30, 10, ("+12V", "SW", "+1V8"))                                   # VOS on its output
    for value, extra in (("470nH", buck), ("4.7uH", _ic("U4", 30, 10, ("+12V", "SW", "FB")))):
        l2 = _two("L2", value, 35, 10, "SW", "+1V8")
        assert rf_choke(l2, Board("x", "", [extra, l2], box(0, 0, 60, 40)).nets()) is None
    boot = [_ic("U4", 30, 10, ("+12V", "SW", "BST")), _two("L2", "470nH", 35, 10, "SW", "+1V8"),
            _two("C9", "100nF", 30, 6, "SW", "BST")]
    assert rf_choke(boot[1], Board("x", "", boot, box(0, 0, 60, 40)).nets()) is None
    assert henries("SRR6038-3R3Y") is None
    assert henries("43nH") == pytest.approx(43e-9) and henries("3R3") == pytest.approx(3.3e-6)


def test_m5_the_ladder_of_a_bias_tee_goes_to_the_choke():
    """M5 (4ch-RF-FE: 68 pF, 1.2 nF and 1 µF 1.7–3.2 mm from the cold end of each 43 nH choke; the three 10 µF at the
    regulator): the choke went next to the amplifier's pin, and its ladder 41–58 mm away to the regulator, the only IC
    pin of +5V (the amplifier was taken for a buck)."""
    done, placed, no_room = place(_bias_tee(), improvements=1)
    why = {c.ref: c.reason for c in placed}
    assert no_room == [] and why["L1"] == "next to the RF pin U2:3"
    assert {why[r] for r in ("C2", "C3", "C4")} == {"decoupling of L1:1"}
    assert {why[r] for r in ("C5", "C6")} == {"decoupling of U1:3"}
    hs = done.by_ref()
    cold = hs["L1"].pads[0]
    assert all(math.dist((p.x, p.y), (cold.x, cold.y)) < 3.0
               for r in ("C2", "C3", "C4") for p in hs[r].pads if p.net == "+5V")
    rf = hs["L1"].pads[1]
    assert math.dist((rf.x, rf.y), (31.4, 20)) < 2.0                    # next to U2:3


def _line(dx, dy, value="330pF"):
    """J1:1 at (10, 20) and U1:1 at (10 + dx, 20 + dy), joined by C1."""
    j1 = Footprint("J1", "SMA", "", 9, 20, 0.0, "F", [_pad("1", "A", 10, 20), _pad("2", "GND", 8, 20)],
                   box(7.2, 19.0, 10.8, 21.0))
    u1 = _ic("U1", 11.4 + dx, 20 + dy, ("B", "GND", "Z"))
    return Board("x", "", [j1, u1, _two("C1", value, 30, 34, "A", "B")], box(0, 0, 40, 40))


@pytest.mark.parametrize("dx, dy, axis", [(10, 10, 45), (10, 3, 0), (10, 5, 45), (-10, 10, 135)])
def test_m6_an_rf_series_part_lies_along_its_line(dx, dy, axis):
    """M6 (4ch-RF-FE: 56 of 64 series capacitors on the line rounded to 45°, the other 8 at 112° like their mirror
    pair; with 20°, all 64): the line rounded to the axis within 20° (3 in 10: 17°), otherwise to the diagonal (5 in
    10: 27°). Every part was at 0/90°, so the capacitor never left the axes."""
    done, placed, no_room = place(_line(dx, dy), improvements=1)
    assert no_room == [] and placed[0].reason == "on the RF line J1:1–U1:1"
    assert _axis(done.by_ref()["C1"]) == pytest.approx(axis, abs=1e-6)


def test_m6_only_rf_values():
    """M6: a 100 nF capacitor in series is not an RF part: it keeps the usual rotations."""
    done, placed, _ = place(_line(10, 10, "100nF"), improvements=1)
    assert placed[0].reason == "pads towards their net" and _axis(done.by_ref()["C1"]) in (0, 90)


def test_m6_orient_lays_it_on_its_line_even_if_it_gains_nothing():
    """M6: across its line, orient leaves a capacitor where it is if turning it gains no route length; along its line
    it is a rule (the 4ch-RF-FE designer laid all 64 so)."""
    b = _line(10, 10)
    c1 = b.by_ref()["C1"].move_to(15, 25, 90.0)                           # in the middle, across the line
    b = Board("x", "", [h if h.ref != "C1" else c1 for h in b.footprints], b.outline)
    _, changes = orient(b)
    (c,) = changes
    assert c.ref == "C1" and _axis(c1.move_to(15, 25, c.angle_after)) == pytest.approx(45, abs=1e-6)


@pytest.mark.parametrize("u3", [(34.4, 34), (38, 33), (31, 34), (45, 30)])
def test_m7_the_choke_leaves_its_line_as_a_t(u3):
    """M7 (4ch-RF-FE: the designer's 8 chokes at 65° from the line, the cold pad 1.6 mm farther from it than the RF
    one): with the line going down from U2:3 through C1 to U3, the choke went upright next to the pin, along the line,
    its cold pad towards it (5 of the 8 on the RF board). Now its axis is at 45° or more from the line, the RF pad
    towards it; the ladder stays at its cold pad."""
    from kicad_placement.verify import rf_line, tee_margin
    b = _bias_tee(u3)
    (ic, pin), (far, q) = rf_line(b.by_ref()["L1"], b.nets())
    assert (ic.ref, pin.number, far.ref, q.number) == ("U2", "3", "U3", "1")       # past C1, the DC block
    done, placed, no_room = place(b, improvements=1)
    why = {c.ref: c.reason for c in placed}
    assert no_room == [] and {why[r] for r in ("C2", "C3", "C4")} == {"decoupling of L1:1"}
    assert tee_margin(done.by_ref()["L1"], "1", (31.4, 20, u3[0] - 1.4, u3[1])) >= 0.0


def test_m7_orient_turns_a_choke_with_its_cold_pad_towards_the_line():
    """M7: a choke along its line, the cold pad towards it, is turned into the T even if no route gets shorter;
    without M7, orient left it so."""
    from kicad_placement.verify import tee_margin
    parts = [_ic("U2", 30, 20, ("RFIN", "GND", "RFOUT")), _ic("U3", 34.4, 34, ("RF2", "GND", "X")),
             _two("L1", "43nH", 0, 0, "+5V", "RFOUT").move_to(32.75, 23.5, 90.0),
             _two("C1", "330pF", 0, 0, "RFOUT", "RF2").move_to(33, 30.75, 270.0),
             _two("C2", "68pF", 0, 0, "+5V", "GND").move_to(36.5, 22, 90.0)]
    b = Board("x", "", parts, box(0, 0, 60, 40))
    seg = (31.4, 20, 33, 34)
    assert tee_margin(b.by_ref()["L1"], "1", seg) < 0.0
    _, changes = orient(b)
    (c,) = [c for c in changes if c.ref == "L1"]
    assert tee_margin(b.by_ref()["L1"].move_to(32.75, 23.5, c.angle_after), "1", seg) >= 0.0
