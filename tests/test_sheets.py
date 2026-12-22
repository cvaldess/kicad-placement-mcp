"""M8, repeated sheets (4ch-RF-FE, MIT, KiCad 5.1, not in this repository: its four channels are one sheet placed four
times; placed one by one, 18 of their 54 RF parts came out alike): each copy takes the placement of the first."""
import math
from dataclasses import replace

import pytest
from shapely.geometry import box

from kicad_placement.model import Footprint, Pad, Board
from kicad_placement.place import place, sheet_copies
from kicad_placement.verify import decoupling_pads


def _pad(n, net, x, y, w=1.0, h=0.6):
    return Pad(n, net, x, y, w, h, 0.0, "rect", "smd", ("F.Cu",))      # no pin types, as in a KiCad 5 board


def _channel(sheet, n, dx=0.0, dy=0.0, turn=0.0, shift=0.0):
    """One copy of the sheet, as KiCad 5 saves it (a path, no sheetname): connector J, IC U (fixed), a 330 pF in series
    from J:1 to U:1 and a 100 nF on U's +3V3 pin. The copy is the first one turned `turn` (KiCad degrees) and moved by
    (dx, dy); `shift` moves its connector off that by so many mm."""
    a, b = f"SIG{n}", f"IN{n}"
    u = Footprint(f"U{n}", "AMP", "SOT", 10, 10, 0.0, "F",
                  [_pad("1", b, 8.6, 10), _pad("2", "GND", 10, 11.4), _pad("3", "+3V3", 11.4, 10)],
                  box(7.8, 7.8, 12.2, 12.2))
    j = Footprint(f"J{n}", "SMA", "", 2, 10, 0.0, "F", [_pad("1", a, 3, 10), _pad("2", "GND", 1, 10)],
                  box(0.2, 9.0, 3.8, 11.0))
    c, s = math.cos(math.radians(turn)), math.sin(math.radians(turn))
    out = []
    for h, sym in ((j, "1002"), (u, "1001")):
        x, y = h.x * c + h.y * s + dx, -h.x * s + h.y * c + dy           # KiCad turns (y down)
        if h is j:
            x += shift
        out.append(replace(h.move_to(x, y, turn), path=f"/{sheet}/{sym}"))
    for ref, value, nets, sym in ((f"C{2 * n - 1}", "330pF", (a, b), "1003"),
                                  (f"C{2 * n}", "100nF", ("+3V3", "GND"), "1004")):
        out.append(Footprint(ref, value, "", 70, 70, 0.0, "F", [_pad("1", nets[0], 69.5, 70, 0.5, 0.5),
                             _pad("2", nets[1], 70.5, 70, 0.5, 0.5)], box(69, 69.6, 71, 70.4), path=f"/{sheet}/{sym}"))
    return out


def _board(dx, dy, turn, shift=0.0, extra=()):
    return Board("x", "", _channel("5E5AB76A", 1) + _channel("5F1B5C00", 2, dx, dy, turn, shift) + list(extra),
                 box(0, 0, 80, 80))


@pytest.mark.parametrize("dx, dy, turn", [(40, 0, 0.0), (40, 60, 90.0)])
def test_m8_each_copy_of_a_sheet_takes_the_placement_of_the_first(dx, dy, turn):
    """M8: the second copy's passives sit where the first copy's do, moved and turned like its fixed parts, and its
    100 nF decouples its own IC."""
    b = _board(dx, dy, turn)
    ((refs, (f, t)),) = sheet_copies(b, {"C1", "C2", "C3", "C4"})
    assert refs == {"J1": "J2", "U1": "U2", "C1": "C3", "C2": "C4"} and t == turn
    asg = {}
    done, placed, no_room = place(b, improvements=1, assignment=asg)
    why = {c.ref: c.reason for c in placed}
    assert no_room == [] and why["C3"] == "as C1, its twin in the first copy of the sheet"
    assert why["C4"] == "as C2, its twin in the first copy of the sheet"
    assert asg["C2"] == "U1:3" and asg["C4"] == "U2:3"
    hs = done.by_ref()
    for one, two in (("C1", "C3"), ("C2", "C4")):
        x, y = f(hs[one].x, hs[one].y)
        assert math.dist((x, y), (hs[two].x, hs[two].y)) < 1e-6
        assert abs(((hs[two].angle - hs[one].angle - turn) + 180) % 360 - 180) < 1e-6


def test_m8_without_a_sheetname_the_sheet_comes_from_the_path():
    """M8 (F19 in KiCad 5): the 100 nF of one copy only goes to its own IC; on 4ch-RF-FE, which saves no sheetname,
    a 100 nF of channel 0 went to channel 1."""
    b = _board(40, 0, 0.0)
    hs, nets = b.by_ref(), b.nets()
    assert [(h.ref, p.number) for h, p in decoupling_pads(b, hs["C2"], "+3V3", nets)[1]] == [("U1", "3")]
    assert [(h.ref, p.number) for h, p in decoupling_pads(b, hs["C4"], "+3V3", nets)[1]] == [("U2", "3")]


def test_m8_a_copy_that_does_not_fit_keeps_its_own_site():
    """M8: where the copy of the 100 nF would overlap something that is only in the second copy's place, it keeps the
    site it got on its own; the 330 pF is still copied."""
    done, _, _ = place(_board(40, 0, 0.0), improvements=1)
    c2 = done.by_ref()["C2"]
    x, y = c2.x + 40, c2.y
    block = Footprint("Q9", "", "", x, y, 0.0, "F", [_pad(str(i), f"Q{i}", x - 0.5 + 0.5 * i, y + 0.6, 0.3, 0.3)
                                                    for i in range(3)], box(x - 1, y - 1, x + 1, y + 1))
    done, placed, no_room = place(_board(40, 0, 0.0, extra=[block]), improvements=1)
    why = {c.ref: c.reason for c in placed}
    assert no_room == [] and why["C3"].startswith("as C1") and not why["C4"].startswith("as ")
    assert not done.by_ref()["C4"].body().intersects(block.courtyard)


def test_m8_copies_whose_fixed_parts_did_not_move_alike_are_left_alone():
    """M8: if one fixed part of the second copy sits 1 mm off, it is not a copy: each part is placed on its own."""
    b = _board(40, 0, 0.0, shift=1.0)
    assert sheet_copies(b, {"C1", "C2", "C3", "C4"}) == []
    _, placed, _ = place(b, improvements=1)
    assert not any(c.reason.startswith("as ") for c in placed)


@pytest.mark.parametrize("dx, dy, turn", [(40, 0, 0.0), (40, 40, 90.0), (0, 40, 0.0)])
def test_f64_the_pairs_of_each_copy_of_a_sheet(dx, dy, turn):
    """F64 with M8: the two series resistors of a differential pair, placed as one part, on two copies of a sheet; on the
    second one, numbered the other way round."""
    def channel(sheet, n, refs, dx=0.0, dy=0.0, turn=0.0):
        def net(s):
            return f"/ch{n}/{s}"
        u = Footprint(f"U{n}", "", "", 10, 10, 0.0, "F", [_pad(str(i + 1), net(s), 7.6, 9 + i * .5, 0.8, 0.28)
                      for i, s in enumerate(("A", "D_P", "D_N", "B", "C"))], box(7, 7.8, 13, 12.2))
        j = Footprint(f"J{n}", "", "", 1.5, 10, 0.0, "F", [_pad("1", net("X_N"), 1.5, 9.5), _pad("2", net("X_P"), 1.5, 10.5)],
                      box(0.6, 8.8, 2.4, 11.2))
        out = []
        for h, sym in ((j, "1002"), (u, "1001")):
            c, s = math.cos(math.radians(turn)), math.sin(math.radians(turn))
            out.append(replace(h.move_to(h.x * c + h.y * s + dx, -h.x * s + h.y * c + dy, turn), path=f"/{sheet}/{sym}"))
        for ref, s, sym in ((refs[0], "P", "1003"), (refs[1], "N", "1004")):
            out.append(Footprint(ref, "22", "", 70, 70, 0.0, "F", [_pad("1", net(f"D_{s}"), 69.5, 70, .56, .62),
                                 _pad("2", net(f"X_{s}"), 70.5, 70, .56, .62)], box(69, 69.5, 71, 70.5), path=f"/{sheet}/{sym}"))
        return out
    b = Board("x", "", channel("5E5AB76A", 1, ("R1", "R2")) + channel("5F1B5C00", 2, ("R4", "R3"), dx, dy, turn), box(0, 0, 80, 80))
    (_, (f, _)), = sheet_copies(b, {"R1", "R2", "R3", "R4"})
    done, placed, no_room = place(b, improvements=1)
    hs, why = done.by_ref(), {c.ref: c.reason for c in placed}
    assert no_room == [] and why["R4"].endswith("as R1 and R2, its twin in the first copy of the sheet")
    assert math.dist((hs["R1"].x, hs["R1"].y), (hs["R2"].x, hs["R2"].y)) == pytest.approx(1.0)
    for one, two in (("R1", "R4"), ("R2", "R3")):
        assert math.dist(f(hs[one].x, hs[one].y), (hs[two].x, hs[two].y)) < 2e-6
        assert abs(((hs[two].angle - hs[one].angle - turn) + 180) % 360 - 180) < 1e-6
