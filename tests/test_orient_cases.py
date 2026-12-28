"""Real cases that pin down what was learned (30-11-2026), on the public BY1515 board.

- C8: the designer would rotate it to 0° (+3V3 pad under the tip of pin 16 of U3, rail straight towards C12, ground on
  the right). The first rule (straight line) proposed 270°, which blocks the rail with its own ground pad.
- C10: at 90° (as it is) it blocks nothing; the first rule rotated it to 270°, which blocks the rail towards C9.
"""
import pytest

from kicad_placement import actions
from kicad_placement.kicad_pcb import read_board
from kicad_placement.orient import orient
from boards import BY1515

missing_by = pytest.mark.skipif(not BY1515.exists(), reason="missing BY1515")


@missing_by
def test_c8_as_the_designer_would_rotate_it():
    _, changes = orient(read_board(BY1515), only={"C8"})
    c8 = {c.ref: c for c in changes}["C8"]
    # the designer rotated it to 0°; with F12 (01-12-2026) the rail towards C12 (of U5, farther from the source U2) no
    # longer counts and 270° comes out, which also unblocks its pin (the designer's call). What is caught is 90°: it
    # blocked the path to U3:16
    assert round(c8.angle_after) % 360 in (0, 270) and "BLOCKED" not in c8.detail_after


@missing_by
def test_c8_with_explicit_assignment_does_not_warn():
    """Without the rule, the doubt is said by the report of the board (F91), not by the reason of each rotation."""
    said = [[w for w in actions.orient(BY1515, rules, {"C8"})[1].warnings if "C8 (U3:16 at" in w]
            for rules in (None, {"decoupling": {"C8": "U3:16"}})]
    assert len(said[0]) == 1 and said[1] == []


@missing_by
def test_c10_stays_as_it_is():
    _, changes = orient(read_board(BY1515), only={"C10"})
    assert changes == []
