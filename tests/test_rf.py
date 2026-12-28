"""RF criteria taken from the 4ch-RF-FE board (MIT, KiCad 5.1, not in this repository), on synthetic boards:
M5, the bias-tee of an RF amplifier; M6, RF series parts along their line; M7, the choke leaves its line as a T.
M9, matching networks laid as a line, from the reference layouts of Semtech (LR2012) and Nordic (nRF54LM20)."""
import math
from dataclasses import replace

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


def _ladder(j=(30, 20)):
    """U1:3 → L1 (2.7 nH) → L2 (2.0 nH) → R1 (0 Ω, the series place of a π left to tune) → J1:1 at `j`, with a shunt
    to ground at each node: C1, C2 and C3 (DNP). The passives start in a pile."""
    jx, jy = j
    j1 = Footprint("J1", "U.FL", "", jx, jy, 0.0, "F", [_pad("1", "N3", jx - 1, jy), _pad("2", "GND", jx + 1, jy)],
                   box(jx - 1.8, jy - 1.0, jx + 1.8, jy + 1.0))
    parts = [_ic("U1", 10, 20, ("X", "GND", "RF0")), j1]
    for i, (ref, v, a, b) in enumerate((("L1", "2n7", "RF0", "N1"), ("C1", "1p5", "N1", "GND"),
                                        ("L2", "2n0", "N1", "N2"), ("C2", "2p0", "N2", "GND"),
                                        ("R1", "0R", "N2", "N3"), ("C3", "DNP", "N3", "GND"))):
        parts.append(_two(ref, v, 5 + 3 * i, 34, a, b))
    return Board("x", "", parts, box(0, 0, 40, 40))


def _on(h, net):
    return next(p for p in h.pads if p.net == net)


def test_m9_a_ladder_is_one_chain():
    """M9: the network is seen whole, from the IC's pin to the connector: three series groups (the 0 Ω one too) and a
    shunt at each node (the DNP one too). M6 saw none of it: each series part has a shunt on both sides."""
    from kicad_placement.verify import rf_chains
    (ch,) = rf_chains(_ladder())
    assert (ch.start[0].ref, ch.start[1].number, ch.end[0].ref, ch.end[1].number) == ("U1", "3", "J1", "1")
    assert [([h.ref for h in grp], net) for grp, net in ch.steps] == [(["L1"], "N1"), (["L2"], "N2"), (["R1"], "N3")]
    assert {net: [h.ref for h in lst] for net, lst in ch.shunts.items()} == {"N1": ["C1"], "N2": ["C2"], "N3": ["C3"]}


def test_m9_one_series_part_or_only_links_is_not_a_network():
    """M9: a single series part with its shunt (a private board: a USB line's 0 Ω with its ESD diode at the
    connector; a crystal's 0 Ω with its load capacitor), or 0 Ω links alone, are not matching networks: laid as a line
    from the IC's pin, the diode would have left the connector. A single series part is M6's."""
    from kicad_placement.verify import rf_chains
    j1 = Footprint("J1", "USB", "", 30, 20, 0.0, "F", [_pad("1", "N2", 29, 20), _pad("2", "GND", 31, 20)],
                   box(28.2, 19.0, 31.8, 21.0))
    one = [_ic("U1", 10, 20, ("X", "GND", "D")), j1, _two("R1", "0R", 5, 34, "D", "N2"),
           _two("D1", "ESD", 8, 34, "N2", "GND")]
    assert rf_chains(Board("x", "", one, box(0, 0, 40, 40))) == []
    links = [_ic("U1", 10, 20, ("X", "GND", "D")), j1, _two("R1", "0R", 5, 34, "D", "N1"),
             _two("R2", "0R", 8, 34, "N1", "N2"), _two("C1", "100p", 11, 34, "N1", "GND")]
    assert rf_chains(Board("x", "", links, box(0, 0, 40, 40))) == []


def test_m9_the_network_is_laid_as_a_line_with_its_shunts_as_a_t():
    """M9 (the LR2012 module and the nRF54LM20 reference: the series parts one after another, straight out of the
    pin, each shunt with its hot pad at its node): before, each part went on its own, scattered around the end."""
    done, placed, no_room = place(_ladder(), improvements=1)
    why = {c.ref: c.reason for c in placed}
    assert no_room == []
    assert [why[r] for r in ("L1", "L2", "R1")] == [f"RF chain U1:3 → J1:1: series {k} of 3" for k in (1, 2, 3)]
    assert {why[r] for r in ("C1", "C2", "C3")} == {"RF chain U1:3 → J1:1: to ground at its node"}
    hs = done.by_ref()
    xs = [hs[r].x for r in ("L1", "L2", "R1")]
    assert xs == sorted(xs) and all(abs(hs[r].y - 20) < 1e-6 and _axis(hs[r]) == 0 for r in ("L1", "L2", "R1"))
    assert math.dist((_on(hs["L1"], "RF0").x, 20), (11.4, 20)) < 1.5               # right at U1:3
    for c, (node, series) in {"C1": ("N1", "L1"), "C2": ("N2", "L2"), "C3": ("N3", "R1")}.items():
        hot, there = _on(hs[c], node), _on(hs[series], node)                   # at the pad that leaves the node
        assert _axis(hs[c]) == 90 and math.dist((hot.x, hot.y), (there.x, there.y)) < 1.0


def test_m9_the_line_turns_towards_an_end_off_its_axis():
    """M9 (the nRF54LM20 reference goes straight out of the chip; on a private board the chip antenna is off to one
    side): when the end is no longer ahead, the line turns towards it instead of running past it."""
    done, placed, no_room = place(_ladder((16, 26)), improvements=1)
    hs = done.by_ref()
    assert no_room == [] and _axis(hs["L1"]) == 0 and _axis(hs["R1"]) == 90
    ends = [math.dist((_on(hs[r], n).x, _on(hs[r], n).y), (15, 26)) for r, n in (("L1", "N1"), ("L2", "N2"), ("R1", "N3"))]
    assert ends == sorted(ends, reverse=True) and ends[-1] < 3.5


def test_m9_a_part_with_a_rule_is_laid_from_the_far_end():
    """M9 (a private board: the series 6.8 nH of a chip antenna, which its datasheet puts in the antenna's clearance):
    the part a rule places elsewhere, and what comes after it, is laid from the far end backwards; its shunt goes to
    the node there."""
    rules = {"constraints": [{"type": "zone", "refs": ["R1"], "rect": [26, 18, 29, 22]}]}
    done, placed, no_room = place(_ladder(), rules, improvements=1)
    hs = done.by_ref()
    assert no_room == [] and 26 < hs["R1"].x < 29 and hs["L2"].x < 17
    far = _on(hs["R1"], "N3")
    assert math.dist((far.x, far.y), (29, 20)) < 1.5
    hot = _on(hs["C3"], "N3")
    assert math.dist((hot.x, hot.y), (far.x, far.y)) < 1.0


def test_f46_an_outside_rule_does_not_lay_a_chain_from_the_far_end():
    """F46 (a private board: an "outside" for C*, L*, R*, to keep a 0.8 mm path free next to another chip): a rule that
    only forbids a place does not place a part elsewhere, so the chain is still laid from the IC's pin. Before, every
    part of every chain counted as ruled and the lines were laid from their antennas backwards, 4 to 6.5 mm from the
    reference layouts."""
    free = place(_ladder(), improvements=1)[0].by_ref()
    rules = {"constraints": [{"type": "outside", "refs": ["C*", "L*", "R*"], "rect": [1, 1, 2, 2]}]}
    done, placed, no_room = place(_ladder(), rules, improvements=1)
    hs = done.by_ref()
    assert no_room == []
    assert {r: (hs[r].x, hs[r].y, hs[r].angle) for r in ("L1", "L2", "R1", "C1", "C2", "C3")} == {
        r: (free[r].x, free[r].y, free[r].angle) for r in ("L1", "L2", "R1", "C1", "C2", "C3")}


def _self_fed(choke="12n"):
    """The LR2012's PA: its regulator output (U1:1, VR, power_out) feeds its own RF pin U1:3 through L4; the line goes on
    through L1 and C1 to J1, C2 to ground. On VR, 47 pF and 1 nF."""
    x, y = 10, 20
    pads = [replace(_pad("1", "VR", x, y - 1.4, 0.6, 1.0), pin_type="power_out"), _pad("2", "GND", x, y + 1.4, 0.6, 1.0),
            _pad("3", "RF0", x + 1.4, y), _pad("4", "X", x - 1.4, y)]
    u1 = Footprint("U1", "IC", "QFN", x, y, 0.0, "F", pads, box(x - 2.2, y - 2.2, x + 2.2, y + 2.2))
    j1 = Footprint("J1", "U.FL", "", 30, 20, 0.0, "F", [_pad("1", "N2", 29, 20), _pad("2", "GND", 31, 20)],
                   box(28.2, 19.0, 31.8, 21.0))
    parts = [u1, j1]
    for i, (ref, v, a, b) in enumerate((("L1", "4n7", "RF0", "N1"), ("C1", "22p", "N1", "N2"), ("C2", "7p5", "N1", "GND"),
                                        ("L4", choke, "VR", "RF0"), ("C5", "47p", "VR", "GND"), ("C6", "1n", "VR", "GND"))):
        parts.append(_two(ref, v, 5 + 3 * i, 34, a, b))
    return Board("x", "", parts, box(0, 0, 40, 40))


def test_m9_a_choke_fed_from_the_ics_own_pin():
    """M9 (the LR2012 module: L1, 12 nH, from VR_PA to RFO, at the start of the line as a T; C1, 47 pF, at its cold
    end; C28, 1 nF, at pin 1): an inductor from the IC's own supply pin was not a choke (a buck's goes back to its VOS
    pin), so it was laid as one more part, and both capacitors went to its cold end, leaving pin 1 without one. Below
    100 nH it is a choke; a buck's (470 nH) still is not."""
    from kicad_placement.verify import rf_choke
    b = _self_fed()
    ic, pin, cold = rf_choke(b.by_ref()["L4"], b.nets())
    assert (ic.ref, pin.number, cold.number) == ("U1", "3", "1")
    b470 = _self_fed("470n")
    assert rf_choke(b470.by_ref()["L4"], b470.nets()) is None
    done, placed, no_room = place(b, improvements=1)
    why = {c.ref: c.reason for c in placed}
    assert no_room == [] and why["L4"] == "RF chain U1:3 → J1:1: RF choke at its node"
    assert why["C5"] == "decoupling of L4:1" and why["C6"] == "decoupling of U1:1"
    hs = done.by_ref()
    assert tee_margin_ok(hs["L4"])


def tee_margin_ok(h):
    """The choke leaves the line (y = 20) as a T: its RF pad nearer the line than its cold one."""
    rf, cold = _on(h, "RF0"), _on(h, "VR")
    return abs(cold.y - 20) - abs(rf.y - 20) >= 0.5


@pytest.mark.parametrize("value, nh", [
    ("LQP03HQ2N4B02D", 2.4), ("LQP03TN24NH02D", 24), ("LQW2BHN33NJ03L", 33), ("LQW18ANR10G00D", 100),
    ("MLG0603P3N3BT000", 3.3), ("MLK1005S33NJT000", 33), ("MHQ1005P2N0BT000", 2.0), ("SDCL1005C10NJTDF", 10),
    ("SDWL1005C18NGSTF", 18), ("HK10053N3S-T", 3.3), ("HKQ0603S10NJ-T", 10), ("0402HP-2N4XJLU", 2.4)])
def test_f96_an_rf_inductor_has_its_value_in_its_part_number(value, nh):
    """F96 (a private board, with the part numbers of its antenna networks as their values): in the series known to be
    RF ones."""
    from kicad_placement.verify import henries
    assert henries(value) == pytest.approx(nh * 1e-9)


@pytest.mark.parametrize("value", [
    "SWPA5040S4R7NT", "SWPA3012S100NT", "CDRH5D28RHPNP-100NC", "FNR3015S1R0MT", "LQM21PN2R2MC0D", "LQH32CN100K53L",
    "LPS3015-472NLB", "XAL4040-103MEC", "DFE201612E-R47M=P2", "SRR6038-3R3Y"])
def test_f96_the_n_of_a_power_inductor_is_its_tolerance(value):
    """F96: SWPA5040S4R7NT is 4.7 µH ±30 %, not 7 nH: read as one, its converter would be lost."""
    from kicad_placement.verify import henries
    assert henries(value) is None


def test_f96_a_radio_is_known_by_the_name_of_its_pin():
    from kicad_placement.verify import is_rf_pin
    pin = _pad("1", "N", 0, 0)
    assert all(is_rf_pin(replace(pin, function=f)) for f in ("RFI_LF", "RFO_HF", "RFIN", "RF_IN", "RF_OUT", "RFIO", "ANT", "LNA_IN"))
    assert not any(is_rf_pin(replace(pin, function=f)) for f in ("", "SW", "LX1", "RFU", "RFSW", "REF", "VR_PA", "VCC_RF", "ANTENNA_DETECT"))


def _radio(function, value="XYZ-123"):
    """U1:3, `function`, → L1, of a part number that says nothing → C1 → J1:1."""
    u1 = _ic("U1", 10, 20, ("+3V3", "GND", "RF0"))
    u1 = replace(u1, pads=[replace(p, function=f, pin_type=t) for p, f, t in zip(
        u1.pads, ("VIN", "GND", function), ("power_in", "power_in", "output"))])
    j1 = Footprint("J1", "U.FL", "", 30, 20, 0.0, "F", [_pad("1", "N2", 29, 20), _pad("2", "GND", 31, 20)],
                   box(28.2, 19.0, 31.8, 21.0))
    return Board("x", "", [u1, j1, _two("L1", value, 5, 34, "RF0", "N1"), _two("C1", "22p", 8, 34, "N1", "N2")],
                 box(0, 0, 40, 40))


def test_f96_the_inductor_of_an_antenna_is_not_a_converters():
    """F96 (a private board: 6 of its 10 switch nodes were the matching inductors of two radios): an inductor whose
    value cannot be read, at a radio's pin, makes no switch node. It is an RF part, and goes at that pin for it. At
    any other pin it still is a converter's."""
    from kicad_placement.verify import switch_nodes, rf_chains, mark_switch, verify
    radio, buck = _radio("RFO_LF"), _radio("SW")
    assert switch_nodes(radio) == [] and verify(radio).switch == []
    assert [d["inductor"] for d in switch_nodes(buck)] == ["L1"]
    assert [[h.ref for h in grp] for grp, _ in rf_chains(mark_switch(radio))[0].steps] == [["L1"], ["C1"]]
    assert rf_chains(mark_switch(buck)) == []
    done, placed, no_room = place(radio, improvements=1)
    why = {c.ref: c.reason for c in placed}
    assert no_room == [] and why["L1"] == "RF chain U1:3 → J1:1: series 1 of 2"
    at = _on(done.by_ref()["L1"], "RF0")
    assert math.dist((at.x, at.y), (11.4, 20)) < 1.5


def test_f96_a_radios_pin_is_decided_on_the_whole_board():
    """F96: the placer works with partial boards, where the radio may be missing: the mark stays."""
    from kicad_placement.verify import mark_switch, rf_henries
    b = mark_switch(_radio("RFI_HF"))
    l1 = b.by_ref()["L1"]
    alone = Board("x", "", [l1], b.outline)
    assert l1.at_rf_pin is True and l1.switch_pads == () and rf_henries(l1, alone.nets()) == 0.0
    assert mark_switch(_radio("SW")).by_ref()["L1"].at_rf_pin is False


def test_f96_ferrites_of_two_more_makers():
    """F96: FH's CBW and Würth's 742792…, and one with a library's name before the maker's. Würth's 744… are inductors."""
    from kicad_placement.verify import is_ferrite
    ferrite = lambda v: is_ferrite(_two("L1", v, 0, 0, "+3V3", "VDDA"))
    assert all(map(ferrite, ("CBW201209U800T", "CBW160808U331T", "742792040", "IND0402_MURATA_BLM15HD182SN1D")))
    assert not any(map(ferrite, ("744043004", "7447789002", "IND_175NH_15%_PULSE_PA2607.181NL")))


@pytest.mark.parametrize("ref, library, yes", [
    ("UFL1", "", True), ("U.FL2", "", True), ("SMA1", "", True), ("IPEX1", "", True),
    ("RF1", "Connector_Coaxial:U.FL_Hirose_U.FL-R-SMT-1_Vertical", True),
    ("RF2", "Connector_Coaxial:SMA_Amphenol_132134_Vertical", True),
    ("D1", "Diode_SMD:D_SMA", False), ("D2", "Diode_SMD:SMA_J", False), ("U7", "Package_SO:SOIC-8", False)])
def test_f96_an_antennas_connector(ref, library, yes):
    """F96: UFL1 counted as one more IC, with pins to decouple. A diode in an SMA case is no connector."""
    from kicad_placement.verify import is_connector
    assert is_connector(replace(_ic(ref, 0, 0, ("A", "GND", "B")), library=library)) is yes


def _typed(b, number, kind):
    """`b` with that type on pin `number` of U1."""
    u1 = b.by_ref()["U1"]
    u1 = replace(u1, pads=[replace(p, pin_type=kind) if p.number == number else p for p in u1.pads])
    return replace(b, footprints=[u1 if h.ref == "U1" else h for h in b.footprints])


def test_f96_the_supply_of_an_ics_own_radio_whatever_its_symbol_says():
    """F96 (a private board with an LR2021: VR_PA is an "output" in its symbol, and a "power_out" in the LR2012's): the
    chokes from it were no chokes, each RF output had two ways on, and its network was not one."""
    from kicad_placement.verify import mark_switch, rf_chains, rf_choke
    kind = lambda b: {p.number: p.pin_type for p in mark_switch(b).by_ref()["U1"].pads}["1"]
    plain = _typed(_self_fed(), "1", "output")
    assert rf_chains(plain) == [] and kind(plain) == "power_out"
    b = mark_switch(plain)
    (ch,) = rf_chains(b)
    assert [[h.ref for h in grp] for grp, _ in ch.steps] == [["L1"], ["C1"]] and rf_choke(b.by_ref()["L4"], b.nets()) is not None
    assert mark_switch(b).by_ref() == b.by_ref()                                          # once is enough
    assert kind(_typed(_self_fed("470n"), "1", "output")) == "output"                    # a buck's inductor
    small = replace(plain, footprints=[replace(h, value="10p") if h.ref in ("C5", "C6") else h for h in plain.footprints])
    assert kind(small) == "output"                                                       # a node of a line, not a supply


def test_f96_a_pin_fed_from_the_boards_supply_makes_none():
    """F96 (a private board: an amplifier's VCC1, fed from +5V through 3.3 nH, with its capacitors): it takes power."""
    from kicad_placement.verify import mark_switch
    b = _typed(_self_fed(), "1", "input")
    b = replace(b, footprints=[_two("L4", "3n3", 14, 34, "VR", "+5V") if h.ref == "L4" else h for h in b.footprints])
    assert {p.number: p.pin_type for p in mark_switch(b).by_ref()["U1"].pads}["1"] == "input"


def test_f96_a_node_that_is_ground_for_rf_ends_the_chain():
    """F96 (a private board: a GNSS module's VCC_RF, 0 Ω, 10 nF to ground and 27 nH to the antenna's connector): that is
    the supply of an active antenna, not its line. A capacitor to ground without a value (not fitted) says nothing."""
    from kicad_placement.verify import rf_chains
    of = lambda value: rf_chains(replace(b := _ladder(), footprints=[
        replace(h, value=value) if h.ref == "C1" else h for h in b.footprints]))
    assert of("10n") == [] and [len(ch.steps) for ch in of("DNP")] == [3] and [len(ch.steps) for ch in of("1p5")] == [3]


def test_f96_a_chain_between_two_ics_belongs_to_the_one_it_matches():
    """F96 (a private board: the radio's input came out of an amplifier with more pins, and its inductor was laid 5 mm
    from the radio): the end that starts with the inductor, as the other has the capacitor that blocks the DC."""
    from kicad_placement.verify import rf_chains
    b = _ladder()
    more = _ic("U2", 30, 20, ("N3", "GND", "Y"))
    more = replace(more, pads=more.pads + [_pad("4", "Z", 30, 18.6)])
    parts = [h for h in b.footprints if h.ref in ("U1", "L1", "C2", "C3")] + [more, _two("C4", "22p", 14, 34, "N1", "N3")]
    ends = lambda parts: [(ch.start[0].ref, ch.end[0].ref) for ch in rf_chains(replace(b, footprints=parts))]
    assert ends(parts) == [("U1", "U2")]
    both = [_two("L2", "2n0", 14, 34, "N1", "N3") if h.ref == "C4" else h for h in parts]       # an inductor at each end
    assert ends(both) == [("U2", "U1")]                                                        # the one with more pins


def test_f96_the_first_part_steps_to_a_side_before_the_line_turns():
    """F96 (a private board: two RF pins 0.5 mm apart, with an 0402 inductor each): the second did not fit straight out
    and its line went off along the edge of the chip, 2.4 mm away. It steps to a side."""
    def part(ref, value, x, y, a, b):                                                      # the courtyard of an 0402
        return replace(_two(ref, value, x, y, a, b), courtyard=box(x - 0.93, y - 0.47, x + 0.93, y + 0.47))

    x, y = 10, 20
    pads = [_pad("1", "A0", x + 1.4, y - 0.25, 0.8, 0.25), _pad("2", "B0", x + 1.4, y + 0.25, 0.8, 0.25),
            _pad("3", "GND", x, y + 1.4, 0.3, 0.8), _pad("4", "X", x - 1.4, y, 0.8, 0.3)]
    parts = [Footprint("U1", "IC", "QFN", x, y, 0.0, "F", pads, box(x - 2.0, y - 2.0, x + 2.0, y + 2.0))]
    for k, (n, jy) in enumerate((("A", 12), ("B", 28))):
        parts.append(Footprint(f"J{k + 1}", "U.FL", "", 30, jy, 0.0, "F", [_pad("1", f"{n}3", 29, jy), _pad("2", "GND", 31, jy)],
                               box(28.2, jy - 1.0, 31.8, jy + 1.0)))
        parts += [part(f"L{k + 1}", "2n7", 5 + 6 * k, 34, f"{n}0", f"{n}1"), part(f"C{k + 1}", "22p", 8 + 6 * k, 34, f"{n}1", f"{n}2"),
                  part(f"C{k + 3}", "22p", 8 + 6 * k, 36, f"{n}2", f"{n}3")]
    done, placed, no_room = place(Board("x", "", parts, box(0, 0, 40, 40)), improvements=1)
    hs = done.by_ref()
    assert no_room == [] and hs["L1"].x == hs["L2"].x < 13.0                              # side by side, both at 0°
    assert _axis(hs["L1"]) == _axis(hs["L2"]) == _axis(hs["C4"]) == 0 and 0.94 <= hs["L2"].y - hs["L1"].y < 1.0


@pytest.mark.parametrize("value", ["6n8", "LQW15AN6N8G80D"])
def test_f96_a_choke_is_decided_on_the_whole_board(value):
    """F96 (a private board: 6.8 nH from +5V to an amplifier's VCC2, with 1 pF to ground there): that capacitor says that
    it is no choke, but the inductor was one on the partial boards of the placer, until it was placed. The 68 pF of the
    amplifier's supply pin went to the inductor, 5.4 mm away. A choke on the whole board still is one on a partial one."""
    from kicad_placement.verify import mark_switch, rf_choke, rf_feeds
    u1 = _ic("U1", 10, 20, ("+5V", "GND", "Net-(U1-VCC2)"))
    u1 = replace(u1, pads=[replace(p, function=f, pin_type="passive") for p, f in zip(u1.pads, ("VSUP1", "GND", "VCC2"))])
    b = Board("x", "", [u1, _two("L1", value, 5, 34, "Net-(U1-VCC2)", "+5V"), _two("C1", "68p", 8, 34, "+5V", "GND"),
                        _two("C2", "1p", 11, 34, "Net-(U1-VCC2)", "GND")], box(0, 0, 40, 40))
    without = lambda b, ref: replace(b, footprints=[h for h in b.footprints if h.ref != ref])
    assert rf_choke(without(b, "C2").by_ref()["L1"], without(b, "C2").nets()) is not None      # what the placer took it for
    part = without(mark_switch(b), "C2")
    assert rf_choke(part.by_ref()["L1"], part.nets()) is None and rf_feeds("+5V", part.nets()) == []
    choke = mark_switch(without(b, "C2"))
    assert rf_choke(choke.by_ref()["L1"], choke.nets()) is not None
    assert [(h.ref, p.number) for h, p in rf_feeds("+5V", choke.nets())] == [("L1", "2")]


def _amplifier(*more, pin="VCC1", kind="passive", value="LQW15AN3N3B80D", cap="1.5nF"):
    """An RF amplifier with its supply pin fed from +5V through an inductor, and a capacitor to ground at the pin."""
    pads = [("1", "+5V", 8.6, 19, "VSUP1"), ("2", "GND", 10, 21.4, "GND"), ("3", "Net-(U1-A)", 11.4, 20, pin),
            ("4", "OUT", 8.6, 21, "ANT"), ("5", "IN", 10, 18.6, "PA_IN")]
    u1 = Footprint("U1", "IC", "SOT", 10, 20, 0.0, "F", [replace(_pad(n, net, x, y), function=f, pin_type="passive" if f != pin
                   else kind) for n, net, x, y, f in pads], box(7.8, 17.8, 12.2, 22.2))
    return Board("x", "", [u1, _two("L1", value, 5, 34, "Net-(U1-A)", "+5V"), _two("C1", cap, 8, 34, "Net-(U1-A)", "GND"),
                           *more], box(0, 0, 40, 40))


@pytest.mark.parametrize("cap", ["1.5nF", "1pF"])
def test_f96_an_inductor_filters_a_supply_pin(cap):
    """F96 (a private board: 3.3 nH and 1.5 nF at VCC1 of an RF amplifier, 6.8 nH and 1 pF at VCC2, with every pin
    "passive" in the symbol): it is the filter of that pin, as a ferrite would be, and its capacitor serves the pin.
    With no criterion of their own, the two went 5 and 6 mm from it. The inductor is no consumer of the rail."""
    from kicad_placement.verify import filter_feed, mark_homes, mark_switch, rf_feeds
    b = mark_homes(mark_switch(_amplifier(cap=cap)))
    h, nets = b.by_ref(), b.nets()
    ic, pin, feed = filter_feed(h["L1"], nets)
    assert (ic.ref, pin.number, feed.number) == ("U1", "3", "1")
    assert h["C1"].homes == (("1", "U1", "3", "serves"),)
    assert rf_feeds("+5V", nets) == []
    part = replace(b, footprints=[x for x in b.footprints if x.ref != "C1"])       # the same on a partial board
    assert filter_feed(part.by_ref()["L1"], part.nets())[1].number == "3"
    alone = replace(b, footprints=[x for x in b.footprints if x.ref != "U1"])
    assert filter_feed(alone.by_ref()["L1"], alone.nets()) is None                 # its IC is not placed yet


@pytest.mark.parametrize("board", [
    _amplifier(value="4u7"),                                                # a converter's, or an audio filter's
    _amplifier(_two("C2", "100p", 11, 34, "Net-(U1-A)", "OUT2")),           # the line goes on
    _amplifier(_ic("U2", 30, 20, ("Net-(U1-A)", "GND", "X"))),              # two ICs
    _amplifier(_two("R1", "10k", 11, 34, "Net-(U1-A)", "GND")),             # something else hangs from it
    _amplifier(pin="SW", kind="output", value="470nH"),                     # a converter's switch pin
], ids=["uH", "goes on", "two ICs", "resistor", "switch"])
def test_f96_what_is_no_filter_of_a_supply_pin(board):
    from kicad_placement.verify import filter_feed, mark_switch
    b = mark_switch(board)
    assert b.by_ref()["L1"].filters is None and filter_feed(b.by_ref()["L1"], b.nets()) is None


def test_f96_the_filter_of_a_supply_pin_is_placed_at_it():
    from kicad_placement.place import place
    b = _amplifier(_two("C3", "10uF", 30, 5, "+5V", "GND"), _ic("U2", 33, 8, ("+5V", "GND", "Z")))
    done, placed, no_room = place(b, improvements=1)
    h, why = done.by_ref(), {c.ref: c.reason for c in placed}
    assert no_room == [] and why["L1"] == "next to the power pin U1:3 it filters"
    at = next(p for p in h["U1"].pads if p.number == "3")
    for ref in ("L1", "C1"):
        p = next(q for q in h[ref].pads if q.number == "1")
        assert p.polygon().distance(at.polygon()) < 2.0, ref


def _active_antenna(*more, feed="33", value="47nH", conn="UFL1", dc="47pF", supply="VCC_RF", kind="passive"):
    """A GNSS module whose VCC_RF feeds the antenna: `feed` → L1 → UFL1:1, with C1 (100 nF) at the cold end of L1 and C2,
    which blocks the DC, from the connector to the module's RF_IN."""
    pads = [("1", "SUP", 8.6, 20, supply), ("2", "GND", 10, 21.4, "GND"), ("3", "RFIN", 11.4, 20, "RF_IN"),
            ("4", "TX", 8.6, 21, "TXD"), ("5", "RX", 8.6, 19, "RXD")]
    u1 = Footprint("U1", "GNSS", "", 10, 20, 0.0, "F", [replace(_pad(n, net, x, y), function=f, pin_type=kind if f == supply
                   else "passive") for n, net, x, y, f in pads], box(7.8, 17.8, 12.2, 22.2))
    j = Footprint(conn, "U.FL", "", 30, 20, 0.0, "F", [_pad("1", "ANT", 29, 20), _pad("2", "GND", 31, 20)],
                  box(28.2, 19.0, 31.8, 21.0))
    fed = [_two("R1", feed, 5, 34, "SUP", "BIAS")] if feed else []
    cold = "BIAS" if feed else "SUP"
    return Board("x", "", [u1, j, *fed, _two("L1", value, 8, 34, "ANT", cold), _two("C1", "100nF", 11, 34, cold, "GND"),
                           _two("C2", dc, 14, 34, "ANT", "RFIN"), *more], box(0, 0, 40, 40))


@pytest.mark.parametrize("feed", ["33", "0R", None])
def test_f96_the_inductor_that_feeds_an_active_antenna(feed):
    """F96 (two boards with a GNSS module: VCC_RF, 33 Ω, 47 nH and the U.FL; a private one with an amplifier's): there is
    no IC on the line of the connector, past the capacitor that blocks the DC, and the inductor hangs off it as any RF
    choke. Its capacitor goes to it, not to the module."""
    from kicad_placement.verify import decoupling_pads, mark_switch, rf_choke
    b = mark_switch(_active_antenna(feed=feed, kind="power_out"))
    h, nets = b.by_ref(), b.nets()
    at, pin, cold = rf_choke(h["L1"], nets)
    assert (at.ref, pin.number, cold.number, h["L1"].bias) == ("UFL1", "1", "2", "2")
    if feed:
        assert [(x.ref, p.number) for x, p in decoupling_pads(b, h["C1"], "BIAS", nets)[0]] == [("L1", "2")]
    part = replace(b, footprints=[x for x in b.footprints if x.ref not in ("R1", "U1")])        # not placed yet
    assert rf_choke(part.by_ref()["L1"], part.nets())[0].ref == "UFL1"


def test_f96_the_supply_of_an_active_antenna_known_by_its_name():
    from kicad_placement.verify import mark_switch
    assert mark_switch(_active_antenna()).by_ref()["L1"].bias == "2"                # VCC_RF, "passive" in its symbol
    assert mark_switch(_active_antenna(supply="CTRL")).by_ref()["L1"].bias == ""


@pytest.mark.parametrize("board", [
    _active_antenna(feed="10k"),                                            # no supply comes through it
    _active_antenna(value="4u7"),                                           # not an RF choke's value
    _active_antenna(conn="J1"),                                             # any other connector
    _active_antenna(_two("C3", "10nF", 17, 34, "ANT", "GND")),              # grounded for RF: a supply that goes out
    _active_antenna(_two("R2", "33", 17, 34, "BIAS", "X")),                 # something else hangs from its cold end
], ids=["10k", "uH", "J1", "grounded", "goes on"])
def test_f96_what_feeds_no_active_antenna(board):
    from kicad_placement.verify import mark_switch, rf_choke
    b = mark_switch(board)
    h = b.by_ref()
    assert h["L1"].bias == "" and rf_choke(h["L1"], b.nets()) is None


def test_f96_the_feed_of_an_active_antenna_is_placed_on_its_line():
    from kicad_placement.place import place
    done, placed, no_room = place(_active_antenna(), improvements=1)
    h, why = done.by_ref(), {c.ref: c.reason for c in placed}
    pad = lambda ref, n: next(p for p in h[ref].pads if p.number == n).polygon()
    assert no_room == [] and "UFL1:1" in why["L1"], why
    assert pad("L1", "1").distance(pad("UFL1", "1")) < 2.0, why
    assert pad("C1", "1").distance(pad("L1", "2")) < 2.0, why
