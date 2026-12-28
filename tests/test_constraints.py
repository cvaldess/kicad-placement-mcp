"""Constraints "outside" (forbidden zone), "separate" with specific pads and "barrier" (isolated domains)."""
import pytest

from kicad_placement.place import place
from kicad_placement.verify import verify
from boards import BY1515
from test_place import _board


def test_outside_in_placer_and_verifier():
    # without a rule, R1 ends up close to U1 and J1 (x < 20); that strip is forbidden except for the capacitors
    rules = {"constraints": [{"type": "outside", "rect": [0, 0, 22, 40], "refs": ["R*"]}]}
    done, _, _ = place(_board(), rules, improvements=1)
    (r,) = verify(done, rules).constraints
    assert r["excess"] == 0 and r["inside"] == []
    # and the verifier does see it broken if R1 stays inside
    free, _, _ = place(_board(), {}, improvements=1)
    (r,) = verify(free, rules).constraints
    assert r["inside"] == ["R1"] and r["excess"] > 0


def test_outside_with_footprint_courtyard_and_exceptions():
    rules = {"constraints": [{"type": "outside", "footprint": "U1", "margin": 3.0, "refs": ["*"], "except": ["C*"]}]}
    done, _, _ = place(_board(), rules, improvements=1)
    (r,) = verify(done, rules).constraints
    assert r["inside"] == []                       # R1 outside; the Cs may (and must) be next to U1


def test_separate_by_pads():
    rules = {"constraints": [{"type": "separate", "a": ["U1:4"], "b": ["*"], "min": 2.0}]}
    (r,) = verify(_board(), rules).constraints
    assert r["measured"] > 0                       # measured from pad 4 of U1 to the copper of the other footprints


def test_single_pad_part_only_with_a_rule():
    # a GND test point (no net to guide it) that must sit right next to J1: it is placed by the rule
    from shapely.geometry import box
    from kicad_placement.model import Footprint, Pad
    p = _board()
    tp = Footprint("TP9", "TP", "TestPoint", 35, 5, 0, "F",
                   [Pad("1", "GND", 35, 5, 1.5, 1.5, 0, "circle", "smd", ("F.Cu",))], box(34.0, 4.0, 36.0, 6.0))
    p.footprints.append(tp)
    rules = {"movable": ["TP9"], "constraints": [{"type": "near", "a": "TP9", "b": "J1", "max": 0.5}]}
    done, _, no_room = place(p, rules, improvements=1)
    assert "TP9" not in no_room
    (r,) = verify(done, rules).constraints
    assert r["excess"] == 0


# ------------------------------------------------------------------ barrier

def test_barrier_region_and_copper():
    """Domain X/Y/B with its fill on the left: R2 (X–Y) goes inside; the capacitors, ≥ 3 mm from the region."""
    from dataclasses import replace
    from shapely.geometry import box
    from kicad_placement.model import Footprint, Pad, Zone
    p = _board()
    p.footprints.append(Footprint("R2", "1k", "R_0402", 35, 5, 0, "F", [
        Pad("1", "X", 34.5, 5, 0.5, 0.5, 0, "rect", "smd", ("F.Cu",)),
        Pad("2", "Y", 35.5, 5, 0.5, 0.5, 0, "rect", "smd", ("F.Cu",))], box(34, 4.6, 36, 5.4)))
    region = box(0, 10, 10, 30)
    p.zones = [Zone("X", ("F.Cu",), region)]
    rules = {"constraints": [{"type": "barrier", "min": 3.0, "nets": ["X", "Y", "B"]}]}
    done, _, no_room = place(p, rules, improvements=1)
    assert not no_room
    (r,) = verify(done, rules).constraints
    assert r["excess"] == 0 and r["inside"] == []
    hs = done.by_ref()
    assert all(region.contains(q.polygon()) for q in hs["R2"].pads)
    assert all(q.polygon().distance(region) >= 3.0 for c in ("C1", "C2") for q in hs[c].pads)
    # the verifier sees what the placer avoids: C1 in the barrier strip
    bad = replace(done, footprints=[h.move_to(12, 30, 0) if h.ref == "C1" else h for h in done.footprints])
    (r,) = verify(bad, rules).constraints
    assert r["inside"] == ["C1"] and r["excess"] > 0


def test_dru_clearance_warning():
    from kicad_placement.dru import clearances
    text = ('(version 1)\n# a comment (with an unclosed parenthesis\n'
            '(rule "isolated"\n\t(condition "A.NetName == \'X\'")\n\t(constraint clearance (min 3.6mm)))\n'
            '(rule "fine" (condition "A.Type == \'Pad\'") (constraint clearance (min 0.15mm)))')
    assert clearances(text) == ({"isolated": 3.6}, {"isolated": "A.NetName == 'X'"})
    p = _board()
    p.dru_clearances = {"isolated": 3.6}
    assert len(verify(p, {}).warnings) == 1
    rules = {"constraints": [{"type": "barrier", "dru": "isolated", "min": 3.6, "nets": ["X"]}]}
    assert verify(p, rules).warnings == []


BARRIER_TC = {"type": "barrier", "dru": "barrera_tc", "min": 3.6, "footprints": ["U2", "U4", "U5"], "nets": [
    "/GND_TC", "/+5V_TC", "/+3V3_TC", "/FB_TC", "/TC1_P", "/TC1_N", "/TC1_PI", "/TC1_NI", "/TC2_P", "/TC2_N", "/TC2_PI",
    "/TC2_NI", "/CS1_TC", "/CS2_TC", "/SCK_TC", "/SDI_TC", "/SDO_TC", "/E_TC", "/DRDY1", "/DRDY2", "/FLT1", "/FLT2"]}


@pytest.mark.skipif(not BY1515.exists(), reason="missing board")
def test_barrier_tc_of_by1515():
    """The designer's placement complies with the barrier (J1, on the B side, steps on the region with its courtyard
    but not with its pads); where the placer without a barrier put R14, C4, C3, R13 and C20 (30-11-2026), it does not.
    The designer saw the first four in KiCad."""
    from dataclasses import replace
    from kicad_placement.kicad_pcb import read_board
    board = read_board(BY1515)
    rules = {"constraints": [BARRIER_TC]}
    (r,) = verify(board, rules).constraints
    assert r["excess"] == 0, r["inside"]
    bad = {"R14": (68.75, 72.5, 180), "C4": (81.0, 68.0, 90), "C3": (86.0, 68.0, 90), "R13": (84.5, 67.0, 90),
           "C20": (88.25, 68.75, 0)}
    p2 = replace(board, footprints=[h.move_to(*bad[h.ref]) if h.ref in bad else h for h in board.footprints])
    (r,) = verify(p2, rules).constraints
    assert set(bad) <= set(r["inside"])


# ------------------------------------------------------------------ F23 · the moat between the two planes

def _f23_board():
    """Domain X/Y/B (J1) with its plane on the left; the GND plane surrounds it with a 3.4 mm moat (3 mm barrier).
    C1 (foreign) with its pads 3.05 mm from plane X, but the centre in the moat (R34 and R35 of a private board); R2 (of the domain)
    sticks 0.15 mm out of its plane and is 3.25 mm from GND (R39 of the same board)."""
    from dataclasses import replace
    from shapely.geometry import box
    from kicad_placement.model import Footprint, Pad, Zone
    p = _board()
    p.footprints.append(Footprint("R2", "1k", "R_0402", 9.9, 20, 90, "F", [
        Pad("1", "X", 9.9, 19.5, 0.5, 0.5, 0, "rect", "smd", ("F.Cu",)),
        Pad("2", "Y", 9.9, 20.5, 0.5, 0.5, 0, "rect", "smd", ("F.Cu",))], box(9.5, 19.0, 10.3, 21.0)))
    p.footprints = [h.move_to(13.3, 25, 90) if h.ref == "C1" else h for h in p.footprints]
    region = box(0, 10, 10, 30)
    gnd = box(0, 0, 40, 40).difference(region.buffer(3.4, join_style="mitre"))
    p.zones = [Zone("X", ("F.Cu",), region), Zone("GND", ("F.Cu",), gnd)]
    return replace(p), region, gnd


def test_f23_moat_between_planes():
    """`measure` sees the foreign part in the moat even if it keeps 3 mm to the copper, and not the domain part sticking
    a little out of its plane; `conservative` moves only the one in the moat, with its pad centres inside the GND
    plane."""
    from shapely.geometry import Point
    p, region, gnd = _f23_board()
    rules = {"constraints": [{"type": "barrier", "min": 3.0, "nets": ["X", "Y", "B"]}]}
    c1 = p.by_ref()["C1"]
    assert min(q.polygon().distance(region) for q in c1.pads) > 3.0
    (r,) = verify(p, rules).constraints
    assert r["inside"] == ["C1"] and r["why"] == {"C1": "pad 1,2 in the moat"}
    done, placed, no_room = place(p, rules, conservative=True, improvements=1)
    assert not no_room
    reason = {c.ref: c.reason for c in placed}
    assert reason["C1"].startswith("where it was: in the moat")
    assert not reason["R2"].startswith("where it was")            # it complied (if it moves, it is for cost)
    hs = done.by_ref()
    assert all(gnd.contains(Point(q.x, q.y)) or q.polygon().distance(region) > 3.4 + 1.0 for q in hs["C1"].pads)
    (r,) = verify(done, rules).constraints
    assert r["inside"] == []


def test_f23_reserve_without_planes():
    """Without zones (board from scratch), the placer leaves `margin` (1 mm) extra between the movable parts and the
    copper of the other side, so that the planes and the moat fit later; `measure` keeps `min`, like the DRC."""
    from dataclasses import replace
    from shapely.geometry import box
    from shapely.ops import unary_union
    from kicad_placement.model import Footprint, Pad
    p = _board()
    p.footprints.append(Footprint("R3", "10k", "R_0402", 30, 10, 0, "F", [
        Pad("1", "Z", 29.5, 10, 0.5, 0.5, 0, "rect", "smd", ("F.Cu",)),
        Pad("2", "GND", 30.5, 10, 0.5, 0.5, 0, "rect", "smd", ("F.Cu",))], box(29, 9.6, 31, 10.4)))
    rules = {"movable": ["R3"], "constraints": [{"type": "barrier", "min": 3.0, "nets": ["X", "Y", "B"]},
                                                {"type": "near", "a": "R3", "b": "J1", "max": 0.5}]}
    done, _, no_room = place(p, rules, improvements=1)
    assert "R3" not in no_room
    hs = done.by_ref()
    domain = unary_union([q.polygon() for h in done.footprints for q in h.pads if q.net in ("X", "Y", "B")])
    d = min(q.polygon().distance(domain) for q in hs["R3"].pads)
    assert 4.0 - 1e-6 <= d < 5.0                    # next to J1 because of its "near", but with the reserve
    closer = replace(done, footprints=[h.move_to(h.x - (d - 3.5), h.y) if h.ref == "R3" and hs["R3"].x > 5 else h
                                       for h in done.footprints])
    r = next(x for x in verify(closer, rules).constraints if x["type"] == "barrier")
    assert r["excess"] == 0                         # at 3.5 mm it complies: the reserve is only for placing
