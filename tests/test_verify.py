"""Synthetic cases for the verifier (no real boards)."""
from dataclasses import replace

from shapely.geometry import box

from kicad_placement.actions import problems
from kicad_placement.model import Footprint, Pad, Board
from kicad_placement.silk import Silk, Text
from kicad_placement.verify import verify


def _pad(n, net, x, y, pin_type="passive"):
    return Pad(n, net, x, y, 0.6, 0.6, 0, "rect", "smd", ("F.Cu",), pin_type=pin_type)


def _ic(x=10.0, y=10.0):
    """4-pin IC: 1 = +3V3 (power_in) on the right, 2 = GND on the left, 3/4 signal."""
    pads = [_pad("1", "+3V3", x + 1, y, "power_in"), _pad("2", "GND", x - 1, y, "power_in"),
            _pad("3", "A", x, y - 1, "input"), _pad("4", "B", x, y + 1, "output")]
    return Footprint("U1", "IC", "QFN", x, y, 0, "F", pads, box(x - 1.5, y - 1.5, x + 1.5, y + 1.5))


def _cap(ref, x, y, vcc_right: bool):
    a, b = (x + 0.8, x - 0.8) if vcc_right else (x - 0.8, x + 0.8)
    pads = [_pad("1", "+3V3", a, y), _pad("2", "GND", b, y)]
    return Footprint(ref, "100n", "C_0603", x, y, 0, "F", pads, box(x - 1.5, y - 0.6, x + 1.5, y + 0.6))


def _board(*hs):
    return Board("synthetic", "0", list(hs), box(0, 0, 30, 30))


def test_decoupling_blocked_and_fine():
    # the capacitor to the right of the +3V3 pin: fine if its +3V3 pad faces the IC (on its left)
    good = _board(_ic(), _cap("C1", 14, 10, vcc_right=False))
    bad = _board(_ic(), _cap("C1", 14, 10, vcc_right=True))
    assert verify(good).summary()["decoupling_blocked"] == 0
    assert verify(bad).summary()["decoupling_blocked"] == 1


def test_overlap_and_edge():
    p = _board(_ic(), _cap("C1", 11.5, 10, vcc_right=False), _cap("C2", 29.6, 20, vcc_right=False))
    r = verify(p).summary()
    assert r["overlaps"] == 1                      # C1 steps on the IC
    assert r["edge"] == 1                          # C2 has copper closer than 0.5 mm to the edge


def test_silkscreen_clashes_are_told_apart_from_the_score():
    """F97: they are counted, but a text out of place does not make a placement worse than another."""
    text = Text("C1", 0.0, -1.4, 0.0, "F", 1.0, 1.0, 0.15)
    c1 = replace(_cap("C1", 20, 11.4, vcc_right=False), silk=Silk(text))
    c2 = replace(_cap("C2", 20, 10, vcc_right=False), silk=Silk(openings={"F": box(-1.1, -0.3, 1.1, 0.3)}))
    r = verify(_board(_ic(), c1, c2))
    hidden = verify(_board(_ic(), replace(c1, silk=Silk()), c2))
    assert r.silk == [{"ref": "C1", "with": "C2", "what": "pads"}] and r.summary()["silk_clashes"] == 1
    assert hidden.summary() == {**r.summary(), "silk_clashes": 0}
    assert "silkscreen: 1 reference clashes: C1 over the pads of C2" in problems(r)


def test_constraints():
    p = _board(_ic(), _cap("C1", 20, 10, vcc_right=False))
    rules = {"constraints": [{"type": "near", "a": "C1:1", "b": "U1:1", "max": 2.0},
                             {"type": "separate", "a": ["C1"], "b": ["U1"], "min": 1.0}]}
    near, separate = verify(p, rules).constraints
    assert near["excess"] > 5                      # C1 is ~8 mm away
    assert separate["excess"] == 0
