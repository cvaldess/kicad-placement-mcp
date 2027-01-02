"""Failures seen while using the tool on real projects (F1–F40, M1–M4; see DESIGN.md), pinned down as tests.

This file holds the synthetic cases and those on the public boards (BY1515, PRUEBA_INA). The cases on the author's
private boards are kept outside the repository.
"""
import math
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
from shapely import union_all
from shapely.geometry import LineString, Point, box

from kicad_placement import actions
from kicad_placement.apply import Move, apply, read_moves, read_texts
from kicad_placement.kicad_pcb import read_board
from kicad_placement.model import Footprint, Pad, Board, Via
from kicad_placement.questions import ask, line
from kicad_placement.verify import Report, overlaps, verify
from kicad_placement.copper import pads_on_vias
from boards import BY1515 as BY, BY1515_RULES as RULES_BY, INA

missing_by = pytest.mark.skipif(not BY.exists() or not RULES_BY.exists(), reason="missing BY1515 or its rules")
missing_ina = pytest.mark.skipif(not INA.exists(), reason="missing PRUEBA_INA")


def _pad(n, x, y, net="", kind="smd", w=1.0, h=1.0):
    return Pad(n, net, x, y, w, h, 0.0, "rect", kind, ("F.Cu",) if kind == "smd" else ("*.Cu",))


def _footprint(ref, x, y, pads, side="F", cy=None):
    return Footprint(ref, "", "", x, y, 0.0, side, pads, cy)


# ------------------------------------------------------------------ F1

def test_f1_problems_name_the_parts():
    rep = Report(constraints=[
        {"type": "near", "a": "C19", "b": "D3", "max": 1.5, "measured": 4.1, "excess": 2.6},
        {"type": "separate", "a": ["J7:1"], "b": "U*", "min": 2, "measured": 1, "excess": 1},
        {"type": "outside", "footprint": "J7", "refs": ["*"], "measured": 6.6, "excess": 2.6, "inside": ["C38"]},
        {"type": "edge", "ref": "J1", "edge": "top", "measured": 3, "excess": 2},
        {"type": "zone", "refs": ["C1", "C2"], "rect": [0, 0, 1, 1], "measured": 1, "excess": 1},
        {"type": "side", "ref": "U1", "side": "B", "measured": 1, "excess": 10},
        {"type": "barrier", "dru": "barrera_tc", "min": 3.6, "measured": 1, "excess": 1, "inside": ["R14"]},
    ])
    lines = actions.problems(rep)
    assert len(lines) == 7
    assert not any(" :" in x for x in lines), lines                 # before: "near : measured 4.095…"
    for name in ("C19–D3", "J7:1–U*", "of J7", "J1 (top)", "C1,C2", "U1", "barrera_tc"):
        assert any(name in x for x in lines), name


# ------------------------------------------------------------------ F2

def test_f2_tht_on_the_other_side_only_by_its_pads():
    j = _footprint("J2", 0, 0, [_pad("1", 0, 0, "A", "thru_hole", 1.7, 1.7)], side="B", cy=box(-1.5, -4, 1.5, 4))
    far = _footprint("R6", 0, 2.5, [_pad("1", -0.5, 2.5, "B"), _pad("2", 0.5, 2.5, "C")])      # over its courtyard
    on_top = _footprint("R1", 0, 0.5, [_pad("1", -0.5, 0.5, "B"), _pad("2", 0.5, 0.5, "C")])   # over its pad
    found = overlaps(Board("x", "", [j, far, on_top], None))
    assert [(s["a"], s["b"]) for s in found] in ([("J2", "R1")], [("R1", "J2")])


@missing_by
def test_f2_by1515_by_hand_without_overlaps():
    rep = verify(read_board(BY), actions.read_rules(RULES_BY))
    assert rep.overlaps == []                    # before: R6–J2, R1–J2, TP14–J2, TP3–J1 (KiCad's DRC: 0)


# ------------------------------------------------------------------ F3

def test_f3_pads_on_vias():
    def case(via):
        return pads_on_vias(Board("x", "", [_footprint("C1", 0, 0, [_pad("1", 0, 0, "GND")])], None, vias=[via]))
    # 1×1 pad at the origin; 0.6 mm via: its edge is at x − 0.8 from the pad. Loose ones (stitching): always count
    assert case(Via(0.85, 0, 0.6, "+3V3", loose=True))     # another net at 0.05 mm: wrong
    assert not case(Via(1.05, 0, 0.6, "+3V3", loose=True))  # another net at 0.25 mm: fine
    assert not case(Via(0.81, 0, 0.6, "GND", loose=True))  # its net, at 0.01 mm: fine
    assert case(Via(0.6, 0, 0.6, "GND", loose=True))       # its net, half inside the pad: wrong
    assert not case(Via(0.0, 0, 0.6, "GND", loose=True))   # its net, fully inside: via in pad on purpose
    assert case(Via(0.85, 0, 0.6, "+3V3"))                  # routed, of another net: counts
    assert not case(Via(0.6, 0, 0.6, "GND"))                # routed, of its net: part of its routing, redone (C8)


@missing_by
def test_f3_by1515_vias_tracks_and_warning():
    board = read_board(BY)
    assert (len(board.vias), len(board.tracks), sum(v.loose for v in board.vias)) == (96, 437, 35)
    rep = verify(board, actions.read_rules(RULES_BY))
    assert rep.vias == []                       # the designer's placement puts no pad on a via
    assert any(a.startswith("routed board: 437 track pieces and 96 vias") for a in rep.warnings)


def _kicad(board: Board, moved: dict | None = None):
    """KiCad with `board` open and nothing applied (it fails if `apply` tries). `moved`: {ref: (x, y, angle)}, parts that
    are somewhere else in KiCad than in the file."""
    def where(h):
        x, y, angle = (moved or {}).get(h.ref, (h.x, h.y, h.angle))
        return SimpleNamespace(x=round(x * 1e6), y=round(y * 1e6)), SimpleNamespace(degrees=angle)

    fps = [SimpleNamespace(reference_field=SimpleNamespace(text=SimpleNamespace(value=h.ref)),
                           position=where(h)[0], orientation=where(h)[1], locked=False) for h in board.footprints]

    class KBoard:
        name = Path(board.path).name

        def get_footprints(self):
            return fps

        def begin_commit(self):
            raise AssertionError("it should not have applied")

    return KBoard()


def _kicad_that_applies(board: Board, moved: dict | None = None):
    """Like `_kicad`, but with kipy's own footprints (pads only) and it takes the commit. `where(ref)`: where KiCad has
    the part now."""
    from kipy.board_types import BoardLayer, FootprintInstance, Pad as KiPad
    from kipy.geometry import Angle, Vector2

    def footprint(h):
        fp = FootprintInstance()
        fp.reference_field.text.value = h.ref
        fp.position, fp.orientation = Vector2.from_xy(round(h.x * 1e6), round(h.y * 1e6)), Angle.from_degrees(h.angle)
        fp.locked = h.locked
        for p in h.pads:
            pad = KiPad()
            pad.number, pad.position = p.number, Vector2.from_xy(round(p.x * 1e6), round(p.y * 1e6))
            fp.definition.add_item(pad)
        if h.silk and h.silk.reference:                                    # F97: and their reference texts
            x, y, angle = h.silk.reference.on_board(h)
            fp.reference_field.visible = True
            fp.reference_field.layer = BoardLayer.BL_F_SilkS if h.silk.reference.side == "F" else BoardLayer.BL_B_SilkS
            fp.reference_field.text.position = Vector2.from_xy(round(x * 1e6), round(y * 1e6))
            fp.reference_field.text.attributes.angle = angle
            fp.reference_field.text.locked = h.silk.reference.locked
        return fp

    here = {h.ref: footprint(h.move_to(*moved[h.ref]) if h.ref in (moved or {}) else h) for h in board.footprints}

    class KBoard:
        name = Path(board.path).name
        commits: list[str] = []

        def get_footprints(self):
            return [FootprintInstance(proto=f.proto) for f in here.values()]

        def begin_commit(self):
            return None

        def update_items(self, items):
            here.update({f.reference_field.text.value: f for f in items})

        def push_commit(self, commit, message):
            self.commits.append(message)

        def where(self, ref):
            f = here[ref]
            return f.position.x / 1e6, f.position.y / 1e6, f.orientation.degrees

    return KBoard()


@missing_by
def test_f3_apply_refuses_if_it_breaks_the_routing():
    board = read_board(BY)
    c8 = board.by_ref()["C8"]
    rep = apply(board, [Move("C8", (c8.angle + 90) % 360)], _kicad(board))
    assert rep.routed == ["C8: 6 track segments"] and not rep.ok and not rep.commit


# ------------------------------------------------------------------ M2

@missing_by
def test_m2_place_refuses_without_the_dru_barrier():
    rules = actions.read_rules(RULES_BY)
    rules["constraints"] = [r for r in rules["constraints"] if r["type"] != "barrier"]
    with pytest.raises(ValueError, match="barrera_tc"):
        actions.place(BY, rules)


# ------------------------------------------------------------------ M1

@missing_by
def test_m1_conservative_by1515():
    """On the designer's hand placement: what complies stays; what breaks something moves (with the reason), little
    else."""
    res, rep = actions.place(BY, actions.read_rules(RULES_BY), conservative=True)
    rows = {c["ref"]: c for c in res["placed"]}
    assert len(res["unchanged"]) >= 40 and res["changed"] <= 7 and not res["no_room"]
    for ref, why in (("C8", "blocked"), ("R11", "from Q4"), ("C19", "from D3")):
        assert ref not in res["unchanged"] and why in rows[ref]["reason"], rows[ref]
    # F4: the "near" C19–D3 is fixed by moving only C19 (the least tied one: D3 also goes with J7); D3 stays
    assert "D3" in res["unchanged"] and rows["C19"]["d_mm"] < 6, rows["C19"]
    assert all(rows[r]["d_mm"] == 0 and rows[r]["d_deg"] == 0 for r in res["unchanged"])
    # F97: two pairs whose boxes touched on the designer's board, between parts that stay: told, not touched (the DRC does
    # not give them: the strokes miss each other by less than 0.12 mm)
    assert actions.problems(rep) == [
        "silkscreen: 2 references clash: C10 over the reference of U5; R20 over the reference of C16"]
    # F14: what moves "because it gains" lowers its own cost (the same calculation it is decided with)
    assert all(c["cost"]["after"] <= c["cost"]["before"] + 0.05 for c in res["placed"] if "gains" in c["reason"])


@missing_by
def test_m4_local_cost_in_the_summary():
    res, _ = actions.place(BY, actions.read_rules(RULES_BY), {"C8"}, conservative=True)
    assert set(res["summary"]["local_cost"]) == {"before", "after"}
    assert set(res["placed"][0]["cost"]) == {"before", "after"}


# ------------------------------------------------------------------ F5, F6, F9

def test_f5_nearly_joined_ends_close_the_outline():
    from shapely.geometry import LineString
    from kicad_placement.kicad_pcb import _outline
    sides = [LineString([(0, 0), (10, 0)]), LineString([(10.000001, 0), (10, 5)]),     # 1 µm apart, as on a real board
             LineString([(10, 5), (0, 5.000001)]), LineString([(0, 5), (0, 0)])]
    slot = box(2, 2, 3, 3)
    c = _outline(sides + [slot])
    assert abs(c.area - 49) < 1e-3 and len(c.interiors) == 1      # the board minus the slot (not the slot)


def test_f6_roundrect_and_oval():
    rr = Pad("1", "A", 0, 0, 1.0, 1.0, 0.0, "roundrect", "smd", ("F.Cu",), rratio=0.25)
    assert abs(rr.polygon().area - (1 - (4 - 3.1416) * 0.25 ** 2)) < 0.01   # corners of radius 0.25
    ov = Pad("1", "A", 0, 0, 2.0, 1.0, 90.0, "oval", "smd", ("F.Cu",))
    b = ov.polygon().bounds
    assert abs(b[2] - b[0] - 1.0) < 1e-6 and abs(b[3] - b[1] - 2.0) < 1e-6     # stadium, rotated 90°


def test_f9_edge_same_criterion_in_measure_and_place():
    from kicad_placement.place import _edge_failure
    from kicad_placement.verify import edge
    board = Board("x", "", [], box(0, 0, 20, 20))
    interior = board.outline.buffer(-0.5)
    # D1 of PRUEBA_INA: pads 1.20 mm from the edge and courtyard at 0.35: valid for both
    d1 = _footprint("D1", 10, 1.8, [_pad("1", 8, 1.8, "A", w=1.2, h=1.2), _pad("2", 12, 1.8, "B", w=1.2, h=1.2)],
                    cy=box(6.5, 0.35, 13.5, 3.25))
    assert edge(Board("x", "", [d1], board.outline), 0.5, set()) == [] and _edge_failure(board, d1, interior) is None
    out = _footprint("R1", 10, 1.8, d1.pads, cy=box(6.5, -0.2, 13.5, 3.25))       # its courtyard leaves the board
    assert edge(Board("x", "", [out], board.outline), 0.5, set()) and _edge_failure(board, out, interior)
    j1 = _footprint("J1", 10, 1.8, [_pad(str(i), 8 + i, 1.8, "A") for i in range(3)], cy=box(6.5, -3, 13.5, 3))
    assert edge(Board("x", "", [j1], board.outline), 0.5, set()) == []   # a connector sticks out on purpose


# ------------------------------------------------------------------ F13

@missing_ina
def test_f13_ina_diode_needs_no_capacitor():
    from kicad_placement.verify import pins_without_decoupling
    ina = pins_without_decoupling(read_board(INA))
    assert not any(d["ic"].startswith("D") for d in ina)   # a BAT54S asks for no capacitor (nor a regulator's EN)


# ------------------------------------------------------------------ F18 (KiCad keepout areas)

RAIL = """(zone (net 0) (net_name "") (layers "F.Cu" "B.Cu") (name "{name}")
  (keepout {keepout})
  (placement (enabled no))
  (polygon (pts (xy 50 70) (xy 53 70) (xy 53 147) (xy 50 147))))"""
ALL = "(tracks not_allowed) (vias not_allowed) (pads not_allowed) (copperpour not_allowed) (footprints not_allowed)"


def test_f18_keepout_reader(tmp_path):
    f = tmp_path / "p.kicad_pcb"
    zones = [RAIL.format(name="RAIL_LEFT", keepout=ALL),
             RAIL.format(name="TRACKS_ONLY", keepout="(tracks not_allowed) (footprints allowed)"),
             RAIL.format(name="ALL_ALLOWED", keepout="(tracks allowed)")]
    f.write_text(f"(kicad_pcb (version 20260206) {' '.join(zones)})", encoding="utf-8")
    p = read_board(f)
    assert not p.zones                                     # they are not copper zones
    assert [(a.name, sorted(a.forbids)) for a in p.keepouts] == [
        ("RAIL_LEFT", ["copperpour", "footprints", "pads", "tracks", "vias"]), ("TRACKS_ONLY", ["tracks"])]
    assert p.keepouts[0].layers == ("F.Cu", "B.Cu") and p.keepouts[0].polygon.bounds == (50, 70, 53, 147)


def _keepout(body, layers=("F.Cu", "B.Cu"), forbids=("footprints", "pads")):
    from kicad_placement.model import Keepout
    return Keepout("RAIL", layers, box(*body), frozenset(forbids))


def test_f18_place_stays_out_and_measure_sees_it():
    """Without the area, R1 goes between J1 and U1 (x < 18); with a rail there, neither R1 nor anything goes in, and
    `measure` names it."""
    from test_place import _board
    from kicad_placement.place import place
    free, _, _ = place(_board(), {}, improvements=1)
    free.keepouts = [_keepout((6, 0, 17.5, 40))]
    rep = verify(free)
    assert "R1" in {a["ref"] for a in rep.keepouts} and rep.summary()["in_keepout"] == len(rep.keepouts)
    assert any(x.startswith("R1 in the keepout area RAIL") for x in actions.problems(rep))
    p = _board()
    p.keepouts = [_keepout((6, 0, 17.5, 40))]
    done, _, no_room = place(p, {}, improvements=1)
    assert not verify(done).keepouts and not no_room


def test_f18_side_and_what_it_forbids():
    pads = [_pad("1", 0.5, 0), _pad("2", 1.5, 0)]
    smd = _footprint("C1", 1, 0, pads, cy=box(-0.2, -0.7, 2.2, 0.7))
    assert _keepout((0, -1, 3, 1), layers=("B.Cu",)).inside(smd) is None           # F SMD: a B area does not touch it
    assert _keepout((0, -1, 3, 1), forbids=("tracks", "vias")).inside(smd) is None
    assert _keepout((0, -1, 3, 1), layers=("F.Cu",), forbids=("pads",)).inside(smd)[0] == "pads"
    tht = _footprint("J1", 1, 0, [_pad("1", 1, 0, kind="thru_hole")], side="B", cy=box(0.4, -0.6, 1.6, 0.6))
    assert _keepout((0, -1, 3, 1), layers=("F.Cu",)).inside(tht)[0] == "pads"       # B through-hole: its pads, on F
    assert _keepout((2.2, -1, 3, 1)).inside(smd) is None                         # touching the border is not entering


# ------------------------------------------------------------------ F19-F20 (schematic owners, reserve)

def test_schematic_rotations_like_kicad():
    """Matrix of a symbol (x1, y1, x2, y2) as KiCad composes it: a library pin on top (y > 0) stays on top (y < 0 on the
    sheet) at 0°, on the left at 90° (counter-clockwise), at the bottom at 180° and on the right at 270°."""
    from kicad_placement.schematic import matrix

    def pin(m, x, y):
        return (m[0] * x + m[1] * y, m[2] * x + m[3] * y)
    assert pin(matrix(0, None), 0, 1) == (0, -1)
    assert pin(matrix(90, None), 0, 1) == (-1, 0)
    assert pin(matrix(180, None), 0, 1) == (0, 1)
    assert pin(matrix(270, None), 0, 1) == (1, 0)
    assert pin(matrix(0, "y"), 1, 0) == (-1, 0) and pin(matrix(0, "x"), 0, 1) == (0, 1)


@missing_by
def test_schematic_pins_on_the_wires():
    """The computed pins fall on a wire, a label or another pin (on the public BY1515 schematic)."""
    from kicad_placement import sexpr as sx
    from kicad_placement.schematic import _library_pins, matrix

    def k(x, y):
        return (round(x, 2), round(y, 2))
    ok = tot = 0
    for f in BY.parent.glob("*.kicad_sch"):
        root = sx.parse(f.read_text(encoding="utf-8"))
        lib = _library_pins(root)
        pts = {k(float(p[1]), float(p[2])) for w in sx.children(root, "wire") for p in sx.children(sx.child(w, "pts"), "xy")}
        for t in ("label", "global_label", "hierarchical_label", "no_connect", "junction"):
            pts |= {k(*sx.xy(sx.child(n, "at"))[:2]) for n in sx.children(root, t)}
        every, own = [], []
        for s in sx.children(root, "symbol"):
            x0, y0, ang = sx.xy(sx.child(s, "at"))
            m, u = matrix(ang, sx.value(s, "mirror")), int(sx.value(s, "unit", "1"))
            name = sx.value(s, "lib_name") or sx.value(s, "lib_id")
            ps = [k(x0 + m[0] * px + m[1] * py, y0 + m[2] * px + m[3] * py)
                  for uu, e, _, px, py in lib.get(name, []) if uu in (0, u) and e in (0, 1)]
            every += ps
            if not any(p[1] == "Reference" and p[2].startswith("#") for p in sx.children(s, "property")):
                own += ps
        ok += sum(1 for p in own if p in pts or every.count(p) > 1)
        tot += len(own)
    assert tot > 100 and ok / tot > 0.98, (ok, tot)


def _f19_board():
    """Buck U9 (VIN power_in, SW output: `is_source` does not see it) with its inductor L1 to +3V3, on sheet /a/; an
    isolated U10 from +12V to +5V_ISO on sheet /b/; and U8, which consumes +3V3, on /a/."""
    def p(n, net, x, y, kind="power_in"):
        return Pad(n, net, x, y, 0.6, 0.6, 0.0, "rect", "smd", ("F.Cu",), pin_type=kind)

    def h(ref, value, x, y, pads, sheet):
        return Footprint(ref, value, "", x, y, 0.0, "F", pads, box(x - 2, y - 2, x + 2, y + 2), sheet=sheet)
    u9 = h("U9", "TPS563201", 10, 10, [p("1", "GND", 9, 10), p("2", "SW", 10, 9, "output"), p("3", "+12V", 11, 10),
                                      p("4", "FB", 10, 11, "input")], "/a/")
    l1 = h("L1", "2u2", 10, 4, [p("1", "SW", 9, 4, "passive"), p("2", "+3V3", 11, 4, "passive")], "/a/")
    u10 = h("U10", "B1205S", 30, 10, [p("1", "GND", 29, 10, ""), p("2", "+12V", 29, 11, ""),
                                      p("3", "GND_ISO", 31, 10, ""), p("4", "+5V_ISO", 31, 11, "")], "/b/")
    u8 = h("U8", "MCU", 20, 20, [p("1", "+3V3", 19, 20), p("2", "GND", 21, 20), p("3", "A", 20, 21, "input")], "/a/")

    def c(ref, value, net, sheet):
        return h(ref, value, 40, 40, [p("1", net, 39.5, 40, "passive"), p("2", "GND", 40.5, 40, "passive")], sheet)
    caps = [c("C26", "10u", "+12V", "/a/"), c("C44", "10u", "+12V", "/b/"), c("C29", "22u", "+3V3", "/a/"),
            c("C7", "100n", "+3V3", "/a/"), c("C28", "100n", "+12V", "/a/")]
    return Board("", "0", [u9, l1, u10, u8] + caps, box(0, 0, 50, 50))


def test_f19_buck_and_sheet():
    """F19: the 10 µF at the buck's input go to U9 (not to the isolated one on the other sheet), those at its output to
    the inductor, and the 100 nF ones to the ICs that consume, never to the inductor."""
    from kicad_placement.verify import is_switcher, is_source, decoupling_pads
    p = _f19_board()
    nets, hs = p.nets(), p.by_ref()

    def dest(ref, net):
        pref, every = decoupling_pads(p, hs[ref], net, nets)
        return sorted(f"{a.ref}:{q.number}" for a, q in pref), sorted(f"{a.ref}:{q.number}" for a, q in every)
    assert is_switcher(hs["U9"], nets) and not is_source(hs["U9"]) and not is_switcher(hs["U8"], nets)
    assert dest("C26", "+12V") == (["U9:3"], ["U9:3"])          # before: U10:2 (a source for having no pin types)
    assert dest("C44", "+12V") == (["U10:2"], ["U10:2"])
    assert dest("C29", "+3V3") == (["L1:2"], ["L1:2", "U8:1"])  # before: the nearest +3V3 IC
    assert dest("C7", "+3V3") == (["U8:1"], ["U8:1"])           # a 100 nF does not go to the inductor
    assert dest("C28", "+12V") == (["U9:3"], ["U9:3"])


def test_f20_reserve_decoupling_and_why_no_room():
    """F20: a third capacitor for two pins that already have theirs, forced into a zone more than 5 mm away: before, it
    was left without a site and without saying why; now it goes as a reserve as close as possible. And if not even
    that fits, it says so."""
    from dataclasses import replace
    from test_place import _board
    from kicad_placement.place import place
    p = _board()
    c3 = p.by_ref()["C1"].move_to(20, 35)
    c3 = replace(c3, ref="C3")
    p = replace(p, footprints=p.footprints + [c3])
    far = {"constraints": [{"type": "zone", "refs": ["C3"], "rect": [6, 26, 14, 33]}]}
    rep: dict = {}
    _, placed, no_room = place(p, far, improvements=1, report=rep)
    c = next(c for c in placed if c.ref == "C3")
    assert not no_room and "as a reserve" in c.reason, c.reason
    impossible = {"constraints": [{"type": "zone", "refs": ["C3"], "rect": [37, 37, 39.5, 39.5]}]}
    _, _, no_room = place(p, impossible, improvements=1, report=rep)
    assert no_room == ["C3"] and "nor as a reserve" in rep["no_room"]["C3"]


# ------------------------------------------------------------------ F22: the reset capacitor

def _f22_board():
    """U8 (the micro, NRST on pin 21, bidirectional, called "PG10" in the symbol) on the left; on the right U6 (the
    buffer driving the reset, open_collector) and J6, together. C24 between NRST and GND; C43 between VS (an ADC input
    with its divider R37 far away) and GND."""
    def p(n, net, x, y, kind="passive", function=""):
        return Pad(n, net, x, y, 0.6, 0.6, 0.0, "rect", "smd", ("F.Cu",), pin_type=kind, function=function)

    def h(ref, x, y, pads, value="IC", r=2.0):
        return Footprint(ref, value, "", x, y, 0.0, "F", pads, box(x - r, y - r, x + r, y + r))
    u8 = h("U8", 10, 20, [p("21", "NRST", 12.5, 20, "bidirectional", "PG10"), p("1", "+3V3", 10, 17.5, "power_in"),
                          p("2", "GND", 7.5, 20, "power_in"), p("28", "VS", 10, 22.5, "bidirectional", "PA1")])
    u6 = h("U6", 40, 20, [p("4", "NRST", 37.5, 20, "open_collector"), p("1", "+3V3", 40, 17.5, "power_in"),
                          p("2", "GND", 42.5, 20, "power_in")], "74LVC1G07")
    j6 = h("J6", 40, 26, [p("4", "NRST", 39, 26), p("1", "GND", 41, 26)], "Conn")
    r37 = h("R37", 40, 32, [p("1", "VS", 39.5, 32), p("2", "+3V3", 40.5, 32)], "10k", 0.8)

    def c(ref, net):
        return h(ref, 25, 45, [p("1", net, 24.5, 45), p("2", "GND", 25.5, 45)], "100n", 0.8)
    return Board("f22", "0", [u8, u6, j6, r37, c("C24", "NRST"), c("C43", "VS")], box(0, 0, 50, 50))


def test_f22_reset_pin_and_decoupling():
    """F22: the NRST net is a reset net by its name (the pin is called PG10); it goes to U8:21, not U6:4 (which drives
    it) nor J6; C24 goes to U8:21 and, far away, `measure` reports it as a pin without decoupling. VS is not a reset
    net: C43 is still a passive."""
    from kicad_placement.place import _decoupling_of
    from kicad_placement.verify import decoupling_pads, reset_pin, pins_without_decoupling
    p = _f22_board()
    nets, hs = p.nets(), p.by_ref()
    u, q = reset_pin("NRST", nets)
    assert f"{u.ref}:{q.number}" == "U8:21" and reset_pin("VS", nets) is None
    assert [f"{a.ref}:{b.number}" for a, b in decoupling_pads(p, hs["C24"], "NRST", nets)[0]] == ["U8:21"]
    assert {"ic": "U8", "pin": "21", "net": "NRST"} in pins_without_decoupling(p)
    assert _decoupling_of(hs["C24"], nets) == "NRST" and _decoupling_of(hs["C43"], nets) is None
    assert _decoupling_of(hs["C43"], nets, {"C43": "U8:28"}) == "VS"       # tied by the rules: yes


def test_f22_place_reset_and_rule_on_a_signal_net():
    """Without rules, C24 went next to U6 and J6 (the group with most pads nearby won, 25 mm from U8:21); now it goes
    ≤ 5 mm from U8:21. And the "decoupling" rule on a signal net is honoured (before, it was silently ignored); those
    that cannot be honoured are reported."""
    import math
    from kicad_placement.place import place
    from kicad_placement.verify import DECOUPLING_RADIUS
    p = _f22_board()
    rules = {"decoupling": {"C43": "U8:28"}}
    done, placed, no_room = place(p, rules, improvements=1)
    assert no_room == []
    hs, why = done.by_ref(), {c.ref: c.reason for c in placed}
    for c, ic, n in (("C24", "U8", "21"), ("C43", "U8", "28")):
        pin = next(q for q in hs[ic].pads if q.number == n)
        assert math.dist((hs[c].x, hs[c].y), (pin.x, pin.y)) <= DECOUPLING_RADIUS - 1, (c, why[c])
        assert why[c].startswith(f"decoupling of {ic}:{n}"), why[c]
    rep = verify(done, rules)
    assert rep.no_decoupling == [] and not any(d["blocked"] for d in rep.decoupling)
    bad = {"decoupling": {"C99": "U8:21", "C24": "U8:99", "C43": "U8:21"}}
    w = verify(p, bad).warnings
    assert "\"decoupling\" rule C99 → U8:21: C99 is not on the board; not applied" in w
    assert "\"decoupling\" rule C24 → U8:99: U8:99 is not a pin on the board; not applied" in w
    assert any(a.startswith("\"decoupling\" rule C43 → U8:21: C43 is not on the net of U8:21") for a in w)


def test_f22_shared_reset_warns():
    """A reset that reaches two micros: it is not chosen automatically; a question offers both (F92)."""
    from dataclasses import replace
    from kicad_placement.verify import reset_pin
    p = _f22_board()
    u6 = p.by_ref()["U6"]
    u6 = replace(u6, pads=[replace(q, pin_type="input") if q.number == "4" else q for q in u6.pads])
    p = replace(p, footprints=[u6 if h.ref == "U6" else h for h in p.footprints])
    assert reset_pin("NRST", p.nets()) is None
    q, = [q for q in ask(p, {}, []) if q["about"] == "reset"]
    assert q["refs"] == ["C24"] and {a["to"] for a in q["answers"]} == {"U8:21", "U6:4"} and q["taken"] == {"C24": None}
    for a in q["answers"]:
        assert a["rule"] == {"decoupling": {"C24": a["to"]}}
        assert not any(x["about"] == "reset" for x in ask(p, a["rule"], []))



# ------------------------------------------------------------------ F24: the gate resistor

def _q(ref, x, y, g, s, d, base=False):
    """SOT-23 with pin 1 = gate (or base), 2 = source (emitter), 3 = drain (collector), like the AO3400A."""
    fn = ("B_1", "E_2", "C_3") if base else ("G_1", "S_2", "D_3")
    return Footprint(ref, "AO3400A", "Package_TO_SOT_SMD:SOT-23", x, y, 0, "F", [
        Pad("1", g, x - 0.95, y + 1.0, 0.6, 0.9, 0, "rect", "smd", ("F.Cu",), pin_type="input", function=fn[0]),
        Pad("2", s, x + 0.95, y + 1.0, 0.6, 0.9, 0, "rect", "smd", ("F.Cu",), pin_type="passive", function=fn[1]),
        Pad("3", d, x, y - 1.0, 0.6, 0.9, 0, "rect", "smd", ("F.Cu",), pin_type="passive", function=fn[2])],
        box(x - 1.7, y - 1.7, x + 1.7, y + 1.7))


def _r(ref, a, b, x, y, value="100k"):
    return Footprint(ref, value, "Resistor_SMD:R_0402", x, y, 0, "F", [
        Pad("1", a, x - 0.5, y, 0.5, 0.5, 0, "rect", "smd", ("F.Cu",)),
        Pad("2", b, x + 0.5, y, 0.5, 0.5, 0, "rect", "smd", ("F.Cu",))], box(x - 1.0, y - 0.4, x + 1.0, y + 0.4))


def _f24_board():
    """Like a fan driver: U1:1 (PWM) → R34 (33 Ω, series) → FAN_G → Q2:1; R35 (100k) from FAN_G to GND. U1 on the left,
    Q2 25 mm away."""
    u1 = Footprint("U1", "MCU", "QFN", 5, 20, 0, "F", [
        Pad("1", "PWM", 6.5, 20, 0.8, 0.4, 0, "rect", "smd", ("F.Cu",), pin_type="output"),
        Pad("2", "GND", 3.5, 20, 0.8, 0.4, 0, "rect", "smd", ("F.Cu",), pin_type="power_in")], box(3, 18.5, 7, 21.5))
    j1 = Footprint("J1", "FAN", "Conn", 35, 10, 0, "F", [
        Pad("1", "+12V", 35, 9, 1, 1, 0, "rect", "smd", ("F.Cu",)),
        Pad("2", "FAN_N", 35, 11, 1, 1, 0, "rect", "smd", ("F.Cu",))], box(34, 8, 36, 12))
    return Board("f24", "0", [u1, j1, _q("Q2", 30, 20, "FAN_G", "GND", "FAN_N"), _r("R34", "PWM", "FAN_G", 10, 30, "33"),
                              _r("R35", "FAN_G", "GND", 12, 30)], box(0, 0, 40, 40))


def test_f24_pull_down_next_to_the_gate():
    """R35 (FAN_G–GND) goes next to Q2:1, not next to R34: for the length of FAN_G any point between the two was
    valid."""
    import math
    from kicad_placement.place import place
    from kicad_placement.verify import gate_pin
    p = _f24_board()
    nets, hs = p.nets(), p.by_ref()
    assert [(t.ref, g.number) for h in [hs["R35"]] for q in h.pads if (x := gate_pin(h, q, nets))
            for t, g in [x]] == [("Q2", "1")]
    assert not any(gate_pin(hs["R34"], q, nets) for q in hs["R34"].pads)      # the series one does not: no ground
    done, placed, _ = place(p, {}, improvements=1)
    r35 = done.by_ref()["R35"]
    g = hs["Q2"].pads[0]
    assert min(math.dist((q.x, q.y), (g.x, g.y)) for q in r35.pads) < 2.0
    assert next(c.reason for c in placed if c.ref == "R35") == "next to the control pin Q2:1"


def test_f24_open_drain_pull_up_and_several_gates():
    """If the net has an open-drain output, the resistor is its pull-up (like the FAN pin of an EMC2101); if it reaches
    two gates, none is chosen and a question offers both (F92)."""
    from dataclasses import replace
    from kicad_placement.verify import several_gates, gate_pin
    p = _f24_board()
    u2 = Footprint("U2", "EMC2101", "MSOP-8", 20, 5, 0, "F", [
        Pad("4", "FAN_G", 19, 5, 0.4, 0.8, 0, "rect", "smd", ("F.Cu",), pin_type="open_collector", function="FAN"),
        Pad("5", "GND", 21, 5, 0.4, 0.8, 0, "rect", "smd", ("F.Cu",), pin_type="power_in")], box(18, 4, 22, 6))
    with_od = replace(p, footprints=p.footprints + [u2])
    r35 = with_od.by_ref()["R35"]
    assert not any(gate_pin(r35, q, with_od.nets()) for q in r35.pads)
    two = replace(p, footprints=p.footprints + [_q("Q3", 30, 30, "FAN_G", "GND", "FAN_N")])
    r35 = two.by_ref()["R35"]
    assert not any(gate_pin(r35, q, two.nets()) for q in r35.pads)
    assert [f"{t.ref}:{g.number}" for t, g in several_gates(r35, two.nets())] == ["Q2:1", "Q3:1"]
    q, = [q for q in ask(two, {}, [], scratch=True) if q["about"] == "gate"]
    assert q["question"] == "which control pin on FAN_G does R35 (100k) go next to?" and q["taken"] == {"R35": None}
    assert [a["rule"] for a in q["answers"]] == [
        {"constraints": [{"type": "near", "a": "R35", "b": to, "max": 5.0}]} for to in ("Q2:1", "Q3:1")]
    assert not any(ask(two, a["rule"], [], scratch=True) for a in q["answers"])


@missing_by
def test_f24_by1515_gates():
    """On the designer's hand placement, the resistors with a gate are found."""
    from kicad_placement.verify import several_gates, gate_pin
    p = read_board(BY)
    nets = p.nets()
    out = {h.ref: f"{x[0].ref}:{x[1].number}" for h in p.footprints for q in h.pads if (x := gate_pin(h, q, nets))}
    assert (out, {h.ref for h in p.footprints if several_gates(h, nets)}) == (
        {"R10": "Q3:1", "R7": "Q2:1", "R12": "Q4:1"}, set())


# ------------------------------------------------------------------ F25-F26: pads on foreign copper

def _f25_board(tracks=()):
    c1 = _footprint("C1", 0, 0, [_pad("1", -0.75, 0, "+3V3"), _pad("2", 0.75, 0, "GND")])
    return Board("x", "", [c1], None, tracks=list(tracks))


def test_f25_pads_on_tracks():
    """A track of another net under a pad or closer than the clearance (without a .kicad_pro, KiCad's Default: 0.2):
    a short. Of its own net, on the other side (SMD pad) or farther than the clearance: fine."""
    from kicad_placement.model import Track
    from kicad_placement.copper import pads_on_tracks

    def case(t):
        return [(x["ref"], x["pad"], x["track_net"]) for x in pads_on_tracks(_f25_board([t]))]
    assert case(Track(0.75, -3, 0.75, 3, 0.2, "F.Cu", "SPI_MOSI")) == [("C1", "2", "SPI_MOSI")]   # on top
    assert case(Track(1.45, -3, 1.45, 3, 0.2, "F.Cu", "SPI_MOSI")) == [("C1", "2", "SPI_MOSI")]   # at 0.10
    assert case(Track(1.6, -3, 1.6, 3, 0.2, "F.Cu", "SPI_MOSI")) == []                            # at 0.25
    assert case(Track(0.75, -3, 0.75, 3, 0.2, "B.Cu", "SPI_MOSI")) == []                          # other side
    assert case(Track(0.75, -3, 0.75, 3, 0.2, "F.Cu", "GND")) == []                               # its net
    assert case(Track(0.75, -3, 0.75, 3, 0.2, "F.Cu", "+3V3")) == [("C1", "2", "+3V3")]          # trunk of its other net


def test_f25_own_routing():
    """What leaves its pads up to the first junction is its routing: when rotating it, it does not count (C8 of BY1515);
    the rest of its nets does (the +3V3 trunk under its GND pad is a short). It is marked with the positions before
    moving it."""
    from dataclasses import replace
    from kicad_placement.model import Track
    from kicad_placement.copper import mark_own_routing, pads_on_tracks
    branch = Track(-0.75, 0, -3, 0, 0.2, "F.Cu", "+3V3")                  # from C1:1 to the junction
    trunk = [Track(-3, -5, -3, 0, 0.2, "F.Cu", "+3V3"), Track(-3, 0, -3, 5, 0.2, "F.Cu", "+3V3")]
    p = _f25_board([branch, *trunk])
    mark_own_routing(p)
    assert branch.owners == {"C1"} and not any(t.owners for t in trunk)
    rotated = replace(p, footprints=[p.footprints[0].move_to(0, 0, 180)])
    assert pads_on_tracks(rotated) == []                               # its GND on its own branch: redone
    on_trunk = replace(p, footprints=[p.footprints[0].move_to(-3.75, 0, 0)])   # its GND on the trunk
    assert [(x["pad"], x["track_net"]) for x in pads_on_tracks(on_trunk)] == [("2", "+3V3")]


def test_f25_place_avoids_tracks():
    """With a track of another net where R35 went, the placer puts it elsewhere, with no pads on the track."""
    from dataclasses import replace
    from kicad_placement.model import Track
    from kicad_placement.place import place
    from kicad_placement.copper import pads_on_tracks
    free, _, _ = place(_f24_board(), {}, improvements=1)
    q = free.by_ref()["R35"].pads[0]
    track = Track(q.x - 5, q.y, q.x + 5, q.y, 0.2, "F.Cu", "SPI_MOSI")    # over its pad 1
    assert pads_on_tracks(replace(free, tracks=[track]))                    # control: there it would be a short
    done, _, no_room = place(replace(_f24_board(), tracks=[track]), {}, improvements=1)
    assert not no_room and pads_on_tracks(done) == []


def test_f26_a_short_never_stays():
    """With `conservative`, a site with a pad on foreign copper never "stays": if the minimum (≤ 0.5 mm) is not enough
    and there is no other site, it ends up in `no_room` with the reason. If it is enough, it moves the minimum."""
    from kicad_placement.model import Track
    from kicad_placement.place import place
    wide = Track(0.75, -3, 0.75, 3, 2.0, "F.Cu", "SPI_MOSI")           # under C1:2, 2 mm wide: 0.5 mm is not enough
    report = {}
    _, placed, no_room = place(_f25_board([wide]), {}, {"C1"}, conservative=True, report=report)
    assert no_room == ["C1"] and not placed and "track of another net" in report["no_room"]["C1"]
    thin = Track(1.45, -3, 1.45, 3, 0.2, "F.Cu", "SPI_MOSI")            # 0.10 from C1:2 (needs 0.2): 0.10 is enough
    _, placed, no_room = place(_f25_board([thin]), {}, {"C1"}, conservative=True)
    c = placed[0]
    assert not no_room and c.reason.startswith("moves 0.10 mm") and (c.x, c.y, c.angle) == (-0.1, 0.0, 0)


# ------------------------------------------------------------------ F28

@missing_by
def test_f28_doubtful_owner_says_where_it_went():
    """F28: the doubt about an owner named only the two schematic candidates, not the pin the placer chose. C6 of BY1515
    (candidates U5 and U4) goes, rightly, to U2:1, the regulator's output: the question has it first, and why."""
    from kicad_placement.verify import schematic_owner, why_there
    res, rep = actions.place(BY, actions.read_rules(RULES_BY), {"C6"})
    assert [c["reason"] for c in res["placed"]] == ["decoupling of U2:1"]
    q, = [q for q in rep.questions if q["refs"] == ["C6"]]
    assert q["taken"] == {"C6": "U2:1"} and [a["to"].split(":")[0] for a in q["answers"]] == ["U2", "U5", "U4"]
    assert [a.get("why") for a in q["answers"]] == ["the source of /+3V3_TC", None, None]
    assert [round(a["schematic_mm"]["C6"]) for a in q["answers"][1:]] == [226, 241]
    p = read_board(BY)
    nets, hs = p.nets(), p.by_ref()
    assert schematic_owner(p, hs["C6"], "/+3V3_TC", nets) == (None, ("U5", "U4"))
    assert why_there("U3:16", "/+3V3_TC", nets) == "a power pin of /+3V3_TC"


# ------------------------------------------------------------------ F29

def _by_without_rules(tmp_path):
    """A copy of BY1515 with its .kicad_dru and no placement/ folder: the assistant has to write the rules."""
    import shutil
    for ext in (".kicad_pcb", ".kicad_pro", ".kicad_dru"):
        shutil.copy(BY.with_suffix(ext), tmp_path / f"BY1515_NUCLEO{ext}")
    (tmp_path / "placement").mkdir()
    return tmp_path / "BY1515_NUCLEO.kicad_pcb", tmp_path / "placement" / "BY1515_NUCLEO.rules.json"


@missing_by
def test_f29_rules_written_blind_are_an_error(tmp_path):
    """F29: with only the MCP, an assistant wrote {"barriers": [{"dru": ...}]} and then {"barrier": ...}. Both loaded as
    valid rules and `place` repeated the same refusal word for word. Now they are an error that says where barriers go."""
    import json
    from mcp.server.mcpserver.exceptions import ToolError
    from kicad_placement import mcp_server as m
    board, rules = _by_without_rules(tmp_path)
    for key in ("barriers", "barrier"):
        rules.write_text(json.dumps({key: [{"dru": "barrera_tc"}, {"dru": "barrera_by"}]}), encoding="utf-8")
        for tool in (m.place, m.measure):
            with pytest.raises(ToolError) as e:
                tool(str(board))
            assert f'unknown key "{key}" (barriers go in "constraints", each with "type": "barrier")' in str(e.value)
            assert "not placing" not in str(e.value)


@missing_by
def test_f29_refusal_gives_the_exact_form(tmp_path):
    """F29: "translated into a "barrier" with "dru"" was read as a key "barrier" with a field "dru". The refusal gives the
    constraint as it is written, since F94 whole, and `measure` asks with it."""
    from kicad_placement import mcp_server as m
    board, _ = _by_without_rules(tmp_path)
    with pytest.raises(ValueError) as e:
        actions.place(board)
    for text in ('add to "constraints" in placement/BY1515_NUCLEO.rules.json',
                 '{"type": "barrier", "dru": "barrera_tc", "min": 3.6, "nets": ["/GND_TC", "/+5V_TC", ',
                 '"footprints": ["U2", "U4", "U5"]}',
                 '{"type": "barrier", "dru": "barrera_by", "min": 3.6, "nets": ["/BY_MICRO", "/BY_R12"]}'):
        assert text in str(e.value)
    out = m.measure(str(board))
    assert [q["dru"] for q in out["questions"][:2]] == [["barrera_tc"], ["barrera_by"]]
    assert not any("barrera" in a for a in out["warnings"])


def test_f29_the_server_gives_the_format():
    """F29: the format was only in the README, which an assistant with only the MCP does not see."""
    from kicad_placement.mcp_server import INSTRUCTIONS
    from kicad_placement.rules import TOP, TYPES
    assert '"constraints"' in INSTRUCTIONS and '{"type": "barrier", "dru": ' in INSTRUCTIONS
    assert all(f'"{k}"' in INSTRUCTIONS for k in TOP)
    assert all(f'{{"type": "{t}"' in INSTRUCTIONS for t in TYPES)


def test_f29_rules_check():
    from kicad_placement.rules import check
    assert check({"_note": "free", "source": "free", "constraints": [
        {"type": "barrier", "dru": "x", "min": 3.6, "classes": ["ISO"], "source": "datasheet"}]}) == []
    errors = check({"constraints": [
        {"type": "barrier", "dru": "x"},
        {"dru": "x"},
        {"type": "barriers", "min": 1},
        {"type": "edge", "ref": "J1", "edge": "up", "maximum": 1.0},
        {"type": "barrier", "min": "3.6", "nets": "/GND_ISO"}],
        "anchors": "C1"})
    assert errors[0] == '"anchors" must be a list of strings'
    assert errors[1].startswith('constraint 1 (barrier) is missing "min", needs at least one of "nets", "footprints", '
                                '"classes"; expected {"type": "barrier", "dru": ')
    assert errors[2].startswith('constraint 2 has no "type" (expected near, separate')
    assert errors[3].startswith('constraint 3 has an unknown "type": "barriers"')
    assert errors[4].startswith('constraint 4 (edge) "edge" must be "top", "bottom", "left" or "right", '
                                'has an unknown key "maximum"; expected {"type": "edge"')
    assert errors[5].startswith('constraint 5 (barrier) "min" must be a number, "nets" must be a list of strings;')
    assert check([]) and check({"near": []})[0].startswith(
        'unknown key "near" (constraints go in "constraints", each with "type": "near")')


def test_f29_readme_example_follows_the_format():
    """The README's example and tables cover every key the check knows, and the example passes the check."""
    import json
    import re
    from pathlib import Path
    from kicad_placement.rules import TOP, TYPES, check
    readme = (Path(__file__).parents[1] / "README.md").read_text(encoding="utf-8")
    section = readme[readme.index("## Rules"):readme.index("## Limitations")]
    example = json.loads(re.search(r"```json\n(.*?)```", section, re.S).group(1))
    assert check(example) == []
    assert set(example) == set(TOP) and {c["type"] for c in example["constraints"]} == set(TYPES)


@missing_by
def test_f29_cli_says_it_without_a_traceback(tmp_path, capsys):
    import json
    from kicad_placement.cli import main
    board, rules = _by_without_rules(tmp_path)
    assert main(["place", str(board)]) == 2
    err = capsys.readouterr().err
    assert err.startswith("kicad-placement: error: not placing: ") and "Traceback" not in err
    rules.write_text(json.dumps({"barriers": []}), encoding="utf-8")
    assert main(["measure", str(board), "--rules", str(rules)]) == 2
    assert 'unknown key "barriers"' in capsys.readouterr().err
    rules.write_text("{", encoding="utf-8")
    assert main(["measure", str(board), "--rules", str(rules)]) == 2
    assert "is not valid JSON" in capsys.readouterr().err


# ------------------------------------------------------------------ F30

@missing_by
def test_f30_the_reason_names_the_near():
    """F30: in the full placement, D3, C19 and R11 of BY1515 go where their "near" asks, but the reason only said "pads
    towards their net" (conservative mode did name it, for where the part was). The reason now gives each "near",
    measured where the part ended up: the same figure as `measure`."""
    res, rep = actions.place(BY, actions.read_rules(RULES_BY), {"D3", "C19", "R11"})
    reasons = {c["ref"]: c["reason"] for c in res["placed"]}
    assert reasons == {
        "R11": "next to the control pin Q4:1; near: 0.09 mm from Q4 (max 1.5)",       # F75; 1.49 before
        "D3": "pads towards their net; near: 0.03 mm from J7 (max 5); near: 0.05 mm from C19 (max 1.5)",
        "C19": "pads towards their net; near: 0.05 mm from D3 (max 1.5)"}
    assert {(r["a"], r["b"]): r["measured"] for r in rep.constraints if r["type"] == "near"} == {
        ("D3", "J7"): 0.03, ("C19", "D3"): 0.05, ("R11", "Q4"): 0.09}


def test_f30_a_near_not_met_says_so():
    from kicad_placement.place import _near_note
    c1 = _footprint("C1", 0, 0, [_pad("1", -0.5, 0), _pad("2", 0.5, 0)])
    u1 = _footprint("U1", 5, 0, [_pad("1", 5, 0)])
    board = Board("x", "", [c1, u1], box(-10, -10, 10, 10))
    rules = {"constraints": [{"type": "near", "a": "U1:1", "b": "C1", "max": 1.0},
                             {"type": "near", "a": "C1", "b": "U1", "max": 4}]}
    assert _near_note(board, c1, rules) == "near: 3.50 mm from U1:1 (max 1, not met); near: 3.50 mm from U1 (max 4)"
    assert _near_note(board, c1, {}) == ""


# ------------------------------------------------------------------ F31

@missing_by
def test_f31_apply_sees_a_part_moved_by_hand_that_the_proposal_leaves():
    """F31 (tutorial of `apply`, 08-12-2026): conservative mode lists in `placed` the 44 parts it leaves, with their
    position in the file, and `apply` did not compare them with KiCad: LED1, moved 2 mm by hand and not saved, went back
    to where the file has it, with no warning and in a commit called "placement". Q4 (an anchor) was refused."""
    board = read_board(BY)
    res, _ = actions.place(BY, actions.read_rules(RULES_BY), conservative=True)
    moves = read_moves(res)
    changed = {m.ref for m in moves if m.ref not in res["unchanged"]}
    assert changed == {"R11", "C19", "C8"} and "LED1" in res["unchanged"]
    led1 = board.by_ref()["LED1"]
    rep = apply(board, moves, _kicad(board, {"LED1": (led1.x + 2, led1.y, led1.angle)}))
    assert rep.mismatched == [f"LED1: in KiCad ({led1.x + 2:.3f}, {led1.y:.3f}) {led1.angle:g}°, "
                              f"in the file ({led1.x:.3f}, {led1.y:.3f}) {led1.angle:g}°"]
    assert not rep.ok and not rep.commit
    # the same proposal, already applied: the parts it moves are where it says, and they still do not count
    done = {m.ref: (m.x, m.y, m.angle) for m in moves if m.ref in changed}
    assert not apply(board, moves, _kicad(board, done)).mismatched


# ------------------------------------------------------------------ F32

def _just_updated(board):
    """The board as KiCad leaves it after updating the PCB from the schematic, when the passives have no site yet: each
    one outside the outline, below the board, in rows 1 mm apart, with its rotation. Without tracks, vias or zones."""
    from kicad_placement.place import is_movable
    from kicad_placement.verify import by_ref
    x0, _, x1, y1 = board.outline.bounds
    hs = board.by_ref()
    x, y, tall = x0, y1 + 5, 0.0
    for ref in by_ref(r for r, h in hs.items() if is_movable(h, {})):
        h = hs[ref]
        bx0, by0, bx1, by1 = h.courtyard.bounds
        if x + bx1 - bx0 > x1:
            x, y, tall = x0, y + tall + 1, 0.0
        hs[ref] = h.move_to(x - bx0 + h.x, y - by0 + h.y)
        x, tall = x + bx1 - bx0 + 1, max(tall, by1 - by0)
    board.footprints = [hs[h.ref] for h in board.footprints]
    board.tracks, board.vias, board.zones = [], [], []
    return board


@missing_ina
def test_f32_parts_not_placed_yet():
    """F32 (tutorial "a board from start to finish", 10-12-2026): right after updating the PCB from the schematic, the 61
    passives of PRUEBA_INA lie below the board. `measure` said "doubtful outline" (the outline is fine), and its 61
    edge lines pushed past the cut at 40 the 11 "IC without decoupling", which are the list of what is missing."""
    p = _just_updated(read_board(INA))
    rep = verify(p)
    s = rep.summary()
    assert (s["edge"], s["pins_without_decoupling"], s["score"]) == (61, 11, 2034.1)       # the metrics do not change
    assert rep.warnings == [
        "not placed yet: 61 two-pad parts lie entirely outside the board (C1, C2, C3, C4, C5, C6, C7, C8…), as KiCad "
        "leaves new parts after updating the PCB from the schematic; `place` places them"]
    lines = actions.problems(rep)
    assert lines[0].startswith("edge: 61 two-pad parts entirely outside the board, not placed yet: C1, C2, C3, C4, ")
    assert lines[0].endswith(", C23, D1, R1, R2, R3, R4, R5, R6, R7, R8, R9, R10, R11, R12, R13, R14, R15, R16, R17, "
                             "R18, R19, R20, R21, R22, R23, R24, R25, R26, R27, R28, R29, R30, R31, R32, R33, R34, R35, "
                             "R36, R37")
    assert lines[1:] == ["IC without decoupling: U1:1 (/+10V_G)", "IC without decoupling: U4:6 (/+10V_G)",
                         "IC without decoupling: U2:1 (/+5V5_A)", "IC without decoupling: U5:8 (/+5V5_A)",
                         "IC without decoupling: U8:7 (/+5V5_A)", "IC without decoupling: U7:7 (/+5V5_A)",
                         "IC without decoupling: U2:8 (+12V)", "IC without decoupling: U3:8 (+12V)",
                         "IC without decoupling: U1:8 (+12V)", "IC without decoupling: U6:8 (/+10V_AF)",
                         "IC without decoupling: U3:1 (/VSRC)"]
    # an anchor outside, or a passive half out and centred 2.5 mm off the board, still cast doubt on the outline; a
    # passive across the edge is an edge problem, with its area outside
    x0, _, _, y1 = p.outline.bounds                       # the left edge, x0, and the bottom one, y1, are straight
    hs = p.by_ref()
    hs["U1"] = hs["U1"].move_to(x0 + 20, y1 + 40)
    hs["D1"] = hs["D1"].move_to(x0 - 2.5, y1 - 25)        # courtyard 7 × 3.5: 1 mm of it inside
    hs["R1"] = hs["R1"].move_to(x0 + 40, y1)
    p.footprints = [hs[h.ref] for h in p.footprints]
    rep = verify(p)
    assert rep.warnings[0].startswith("not placed yet: 59 two-pad parts") and rep.warnings[1:] == [
        "doubtful outline: 2 footprints lie outside the Edge.Cuts read (D1, U1); the edge check is not reliable"]
    lines = actions.problems(rep)
    assert lines[0].startswith("edge: 59 two-pad parts entirely outside the board, not placed yet: C1, ")
    assert "edge D1 courtyard: 21.0 mm² outside the board" in lines and "edge R1 courtyard: 2.161 mm² outside the board" in lines


def test_f32_edge_gives_the_distance_in_mm_and_the_area_outside_in_mm2():
    """F32: for a courtyard or a pad outside the board, `edge` gave the area outside in "mm" ("pad courtyard at -4.322
    mm"): now `mm2`, and the line says what it is. A part entirely outside is not placed yet."""
    from kicad_placement.verify import edge
    r1 = _footprint("R1", 10, 1, [_pad("1", 9, 1, "A"), _pad("2", 11, 1, "B")], cy=box(7, -0.2, 13, 2.2))
    r2 = _footprint("R2", 10, 30, [_pad("1", 9, 30, "A"), _pad("2", 11, 30, "B")], cy=box(7, 29, 13, 31))
    u1 = _footprint("U1", 18, 10, [_pad("1", 19.75, 10, "A"), _pad("2", 18, 12, "B"), _pad("3", 18, 8, "C")])
    u2 = _footprint("U2", 10, 18, [_pad("1", 10, 19.2, "A")])
    found = edge(Board("x", "", [r1, r2, u1, u2], box(0, 0, 20, 20)), 0.5, set())
    assert found == [{"ref": "R1", "pad": "courtyard", "mm2": 1.2}, {"ref": "R2", "unplaced": True},
                     {"ref": "U1", "pad": "1", "mm2": 0.25}, {"ref": "U2", "pad": "1", "mm": 0.3}]
    assert actions.problems(Report(edge=found)) == [
        "edge: 1 two-pad part entirely outside the board, not placed yet: R2",
        "edge R1 courtyard: 1.2 mm² outside the board", "edge U1 pad 1: 0.25 mm² outside the board",
        "edge U2 pad 1 at 0.3 mm from the edge"]


# ------------------------------------------------------------------ F33

def test_f33_enable_pins():
    from kicad_placement.verify import is_enable
    pins = {n: Pad("5", "+12V", 0, 0, 1, 1, 0, "rect", "smd", ("F.Cu",), function=n, pin_type=t)
            for n, t in (("EN_5", "input"), ("ON_4", "input"), ("~{SHDN}", "input"), ("EN/UVLO", "passive"),
                         ("IN_8", "power_in"), ("OUT_8", "passive"), ("CHIP_PU", "input"), ("EN", "power_in"))}
    assert [n for n, p in pins.items() if is_enable(p)] == ["EN_5", "ON_4", "~{SHDN}", "EN/UVLO"]


@missing_ina
def test_f33_each_regulator_input_gets_its_capacitor():
    """F33 (tutorial "a board from start to finish"): the three TLV767 of PRUEBA_INA have EN tied to +12V, and the
    placer took EN for a pin to decouple: C3 and C2 went to EN and U3:8 (IN) got no 1 µF. The datasheet asks for the
    capacitor on IN; EN is a logic input. Also, C2 (100 nF) took U2:8 first, and a pin with a small capacitor counted as
    served for the 1 µF ones. Now each IN gets one 1 µF, as the designer did, without rules."""
    from kicad_placement.place import place
    from kicad_placement.verify import decoupling_pins
    board = read_board(INA)
    assert sorted(f"{h.ref}:{p.number}" for h, p in decoupling_pins("+12V", board.nets(), None)) == [
        "U1:8", "U2:8", "U3:8"]
    p = _just_updated(board)
    asg: dict = {}
    new, placed, no_room = place(p, {}, assignment=asg)
    reason = {c.ref: c.reason for c in placed}
    # one each: the three regulators and the three capacitors are the same (F101: C3 and C7 the other way round)
    assert sorted(reason[r] for r in ("C3", "C5", "C7")) == [f"decoupling of {u}:8" for u in ("U1", "U2", "U3")]
    assert reason["C11"] == "decoupling of U4:6"
    assert not no_room and not any(f"{u}:5" in r for r in reason.values() for u in ("U1", "U2", "U3"))
    s = verify(new, {"decoupling": asg}).summary()
    # F44: 41.3 before, with 4 tracks crossing leaving the regulators and U7; now 1. F56: 41.6 → 41.7, R5 (10 Ω, the
    # RC filter of U6:8) at its pin, its filtered pad 1.6 mm from it (the designer: 3.4; 6.0 before). F75: 41.8, R19
    # at the gate of Q2. F77: 42.0, the two dividers at the pins that read them, their nodes 1.1 and 1.5 mm long. F82:
    # 42.7, the resistors of the three RC filters at their capacitors, 0.6 to 0.8 mm (one was at 14). F101: 42.5. F111:
    # 42.0, R34, R36 and C18 2 to 3 mm from where the designer has them (10.5 to 11 before)
    assert (s["pins_without_decoupling"], s["decoupling_blocked"], s["score"]) == (0, 0, 42.0)
    hs = new.by_ref()
    assert max(hs[r].pads[1].polygon().distance(hs[c].pads[0].polygon())
               for r, c in (("R27", "C16"), ("R32", "C17"), ("R36", "C18"))) < 1.0


@missing_by
def test_f33_two_capacitors_of_one_pin():
    """F33: without EN, C4 and C5 of BY1515 share U2:8 (IN). C5, the smaller one, took first the site at the pin, which
    only fits rotated 90°; C4 had only U1:4 left, with no room, and went as a reserve 18 mm away. Now it shares the pin
    instead of going far. Until the concave courtyards were cut in convex pieces, C4 was then blocked by C5 and the two
    were placed again the other way round (`_the_other_way_round`, next test): C4 at the pin, as the designer has
    it. Now C4 has a site of its own that is not blocked, 5.5 mm from the pin, and C5 stays there; same score, and R14
    0.4 mm from where the designer put it (8 mm before)."""
    pin = {d["ref"]: f"{d['ic']}:{d['pin']}" for d in verify(read_board(BY)).decoupling}
    assert pin["C4"] == pin["C5"] == "U2:8"                     # as the designer placed them; C5 was taken to EN
    res, rep = actions.place(BY, actions.read_rules(RULES_BY))
    c = {x["ref"]: x for x in res["placed"]}
    assert (c["C4"]["x"], c["C4"]["y"], c["C4"]["angle"]) == (68.0, 77.0, 270.0)
    assert (c["C5"]["x"], c["C5"]["y"], c["C5"]["angle"]) == (71.0, 74.0, 90.0)
    assert c["C4"]["reason"] == "decoupling of U2:8: no room next to U1:4, so it shares the pin"
    assert c["C5"]["reason"] == "decoupling of U2:8"
    # F44: 59.0 before, with 3 tracks crossing leaving U2 and U5; now none. F64: 59.9 before, with the filter resistors
    #      of each thermocouple 2.4 and 2.5 mm apart; now they are side by side. F75: 59.8 before.
    #      F101: 59.2 before. F104: 59.1 before, with LED1 and its resistor R5 at the other end of the +5V of R5: from
    #      there it is as near to it, and R5 is placed before LED1, which is the only one that ties it to a place.
    #      F111: 64.1 before; lifted together they go back, 41 and 36 mm, to the net that drives LED1
    assert res["summary"]["decoupling_blocked"]["after"] == 0 and res["summary"]["score"]["after"] == 59.3
    designer = read_board(BY).by_ref()
    assert all(math.dist((c[r]["x"], c[r]["y"]), (designer[r].x, designer[r].y)) < 5 for r in ("R5", "LED1"))


@missing_by
def test_f33_two_capacitors_of_one_pin_the_other_way_round(monkeypatch):
    """F33, the case above as it was with concave bodies measured by their convex hulls: C4 shares the pin, blocked by
    C5 at it, with no other site; the two are placed again the other way round, C4 first, at the pin (as the designer
    has it), and neither is blocked. No board of the tests needs it any more: this keeps `_the_other_way_round`
    tested."""
    import importlib
    P = importlib.import_module("kicad_placement.place")

    def hulls(g, cache, eps=1e-4):
        key = ("hulls", id(g))
        if key not in cache:
            cache[key] = sorted((P._piece(p) for p in getattr(g, "geoms", [g]) if not p.is_empty),
                                key=lambda q: q.box[0])
        return cache[key]
    monkeypatch.setattr(P, "_pieces", hulls)
    res, rep = actions.place(BY, actions.read_rules(RULES_BY))
    c = {x["ref"]: x for x in res["placed"]}
    assert (c["C4"]["x"], c["C4"]["y"], c["C4"]["angle"]) == (71.0, 74.5, 270.0)
    assert (c["C5"]["x"], c["C5"]["y"], c["C5"]["angle"]) == (71.5, 71.0, 180.0)
    assert c["C4"]["reason"] == ("decoupling of U2:8 (placed again before C5, of the same pin, so that neither "
                                 "blocks the other)")
    # the score: F44, F64, F75, F101, F104, F111
    assert res["summary"]["decoupling_blocked"]["after"] == 0 and res["summary"]["score"]["after"] == 58.6


# ------------------------------------------------------------------ F34

@missing_ina
def test_f34_a_near_to_something_that_is_not_an_ic_rules():
    """F34 (tutorial "a board from start to finish"): in PRUEBA_INA, C1 (input, next to the protection diode D1) and C2
    (next to C1) have a "near" with a passive. The placer still took them for the decoupling of the nearest regulator
    pin and searched only within 5 mm of it: C2 ended up 2.3 mm from C1 (max 1), as C1 went as a reserve 8.5 mm from
    U2:8. Now the "near" rules and they stop being decoupling, unless a "decoupling" rule ties them to a pin.
    The score failed on two GitHub runners (41.7): ties among candidates fell in an order that depended on the CPU. Now
    a tie goes to the candidate generated first, the same on every machine."""
    from kicad_placement.place import place
    from kicad_placement.verify import mark_not_decoupling
    near = [{"type": "near", "a": "C1", "b": "D1", "max": 1}, {"type": "near", "a": "C2", "b": "C1", "max": 1}]
    board = read_board(INA)

    def marked(rules):
        return {h.ref for h in mark_not_decoupling(board, rules).footprints if h.not_decoupling}
    assert marked({"constraints": near}) == {"C1", "C2"}
    assert marked({"constraints": near, "decoupling": {"C1": "U1:8", "C2": "U2:8"}}) == set()
    assert marked({"constraints": [{"type": "near", "a": "C3", "b": "U1:8", "max": 2}]}) == set()   # an IC pin
    asg: dict = {}
    new, placed, no_room = place(_just_updated(board), {"constraints": near}, assignment=asg)
    rep = verify(new, {"constraints": near, "decoupling": asg})
    assert [c["excess"] for c in rep.constraints] == [0, 0]
    assert not {"C1", "C2"} & (set(asg) | {d["ref"] for d in rep.decoupling})
    s = rep.summary()
    # the score: F44, F56, F75, F77, F82, F101, F111
    assert (s["pins_without_decoupling"], s["decoupling_blocked"], len(no_room), s["score"]) == (0, 0, 0, 42.0)


# ------------------------------------------------------------------ F35

@missing_ina
def test_f35_a_decoupling_rule_to_a_passive_waits_for_it():
    """F35 (tutorial "a board from start to finish"): in PRUEBA_INA, C1 (470 µF) and C2 (100 nF) are the 12 V input
    filter after R37. The rules tied both to R37:2 with "decoupling", and C1 to R37:2 with a "near" of at most 3 mm.
    Decoupling goes first, so C2 and C1 were placed before R37, without their pin (C2 as the decoupling of U3:8), and
    R37 came after them: C1 ended up 4.66 mm away (score 57.6) and its rule was never used. Without the "decoupling"
    rules, C1 is at 0.92 mm. Now a capacitor tied to a pin of a part placed in the same run waits for that part."""
    from kicad_placement.place import place
    rules = {"decoupling": {"C1": "R37:2", "C2": "R37:2"},
             "constraints": [{"type": "near", "a": "R37", "b": "D1", "max": 2.0},
                             {"type": "near", "a": "C1", "b": "R37:2", "max": 3.0},
                             {"type": "near", "a": "C2", "b": "R37:2", "max": 2.0}]}
    asg: dict = {}
    new, placed, no_room = place(_just_updated(read_board(INA)), rules, assignment=asg)
    rep = verify(new, {**rules, "decoupling": asg})
    assert [c["excess"] for c in rep.constraints] == [0, 0, 0]
    reason = {c.ref: c.reason.split(";")[0] for c in placed}
    assert (reason["C1"], reason["C2"]) == ("decoupling of R37:2", "decoupling of R37:2")
    s = rep.summary()
    # the score: F44, F56, F75, F77, F82, F101, F111
    assert (s["pins_without_decoupling"], s["decoupling_blocked"], len(no_room), s["score"]) == (0, 0, 0, 42.0)


def test_f35_its_pin_without_a_site():
    """F35: if the part with the pin finds no site, the capacitor tied to it does not go elsewhere as the decoupling of
    another pin: it has no site either, and says why."""
    from kicad_placement.place import place

    def p(n, net, x, y, kind="passive"):
        return Pad(n, net, x, y, 0.6, 0.6, 0.0, "rect", "smd", ("F.Cu",), pin_type=kind)

    def h(ref, x, y, pads):
        return Footprint(ref, "100n" if ref[0] == "C" else "10R", "", x, y, 0.0, "F", pads,
                         box(x - 1, y - 0.6, x + 1, y + 0.6))
    u1 = Footprint("U1", "LDO", "", 10, 10, 0.0, "F", [p("1", "+5V", 9, 10, "power_in"), p("2", "GND", 10, 11, "power_in"),
                                                       p("3", "+3V3", 11, 10, "power_out")], box(8, 8, 12, 12))
    r1 = h("R1", 40, 40, [p("1", "+12V", 39.5, 40), p("2", "+5V", 40.5, 40)])
    c1 = h("C1", 40, 44, [p("1", "+5V", 39.5, 44), p("2", "GND", 40.5, 44)])
    rules = {"decoupling": {"C1": "R1:2"}, "constraints": [{"type": "zone", "refs": "R1", "rect": [60, 60, 61, 61]}]}
    report: dict = {}
    _, placed, no_room = place(Board("x", "0", [u1, r1, c1], box(0, 0, 30, 30)), rules, report=report)
    assert not placed and no_room == ["R1", "C1"]           # before F35, C1 went to U1:1 as its decoupling
    assert report["no_room"]["C1"] == "its \"decoupling\" pin R1:2 has no site: R1 is not placed"


# ------------------------------------------------------------------ F36

def test_f36_the_route_grid_does_not_depend_on_the_board_extent():
    """F36: the local routes were measured on a grid that started 2 mm before the leftmost footprint, parts not placed
    yet included. Rotating those parts shifted it by a fraction of a cell, and the same capacitor at the same site cost
    1.125 or 1.05 (PRUEBA_INA). Here, R9 far away and not painted changed the route of C1 from 1.875 to 1.8 mm. Now
    the cells are those of a global grid."""
    from kicad_placement.local_routing import Raster
    from kicad_placement.orient import _evaluate, _targets, _window

    def p(n, net, x, y, w=0.6, h=0.6, kind="power_in"):
        return Pad(n, net, x, y, w, h, 0.0, "rect", "smd", ("F.Cu",), pin_type=kind)
    u1 = Footprint("U1", "IC", "", 10, 10, 0.0, "F", [p("1", "+3V3", 9.03, 10), p("2", "GND", 10.97, 10),
                                                      p("3", "A", 10, 11.2, kind="output")], box(8.5, 8.5, 11.5, 11.5))
    c1 = Footprint("C1", "100n", "", 7.3, 11.1, 90.0, "F", [p("1", "+3V3", 7.3, 10.62, 0.55, 0.5, "passive"),
                                                           p("2", "GND", 7.3, 11.58, 0.55, 0.5, "passive")],
                   box(6.9, 10.2, 7.7, 12.0))
    costs = []
    for dx in (None, 0.0, 0.005, 0.025):
        far = [] if dx is None else [_footprint("R9", -7 - dx, 31, [_pad("1", -7.5 - dx, 31, "D"),
                                                                    _pad("2", -6.5 - dx, 31, "E")])]
        b = Board("x", "", [u1, c1] + far, box(0, 0, 20, 20))
        objs, _ = _targets(b, c1, b.nets(), "U1:1")
        costs.append(round(_evaluate(_window(b, c1, objs, Raster(b, exclude={"C1", "R9"})), c1, objs)[0], 4))
    assert costs == [1.875] * 4


@missing_ina
def test_f36_the_proposal_does_not_depend_on_how_the_parts_lie():
    """F36 (tutorial "a board from start to finish"): placing every passive of PRUEBA_INA from the same pile, with the
    rotations of the finished board or all at 0°, left 21 parts a few millimetres apart, with the same reasons and
    score; from the pile of KiCad and from that of the tests, R9 and R34. Ties broken by how the parts lay before:
    now the proposal is the same (from the pile KiCad left too, checked outside the tests)."""
    from kicad_placement.place import place, is_movable
    piles = [_just_updated(read_board(INA)), _just_updated(read_board(INA))]
    piles[1].footprints = [h.move_to(h.x, h.y, 0.0) if is_movable(h, {}) else h for h in piles[1].footprints]
    proposals = [{c.ref: (c.x, c.y, c.angle, c.reason) for c in place(p)[1]} for p in piles]
    assert len(proposals[0]) == 61 and proposals[0] == proposals[1]


# ------------------------------------------------------------------ F37-F40
# Found placing the passives of the 4ch-RF-FE board (MIT, KiCad 5.1, not in this repository) around its fixed ICs.

def _qfn(ref, x, side="F", kind="power_in", second=True):
    """IC at (x, 20): +3V3 on the left (pin 1) and, if `second`, on top (3); GND on the right (2); a signal
    below (4)."""
    def p(n, net, dx, dy, w, h, t=kind):
        return Pad(n, net, x + dx, 20 + dy, w, h, 0.0, "rect", "smd", (f"{side}.Cu",), pin_type=t)
    return Footprint(ref, "IC", "QFN", x, 20, 0.0, side,
                     [p("1", "+3V3", -1.4, 0, 1.0, 0.4), p("2", "GND", 1.4, 0, 1.0, 0.4),
                      p("3", "+3V3" if second else "N" + ref, 0, -1.4, 0.4, 1.0),
                      p("4", "S" + ref, 0, 1.4, 0.4, 1.0, "output" if kind else "")], box(x - 2.2, 17.8, x + 2.2, 22.2))


def _two_pads(ref, x, y, nets=("+3V3", "GND"), side="F", angle=0.0):
    def p(n, net, dx):
        return Pad(n, net, x + dx, y, 0.5, 0.5, 0.0, "rect", "smd", (f"{side}.Cu",), pin_type="passive")
    h = Footprint(ref, "100n" if ref[0] == "C" else "1k", "", x, y, 0.0, side,
                  [p("1", nets[0], -0.5), p("2", nets[1], 0.5)], box(x - 1.0, y - 0.4, x + 1.0, y + 0.4))
    return h.move_to(x, y, angle)


def test_f37_a_capacitor_that_does_not_move_already_decouples_its_pin():
    """F37: with only the passives of one channel movable, the capacitors left where they are did not count as the
    decoupling of their pin, and C38 went to a pin of another channel, 120 mm away, which had its own 2.4 mm away.
    Here C1 stays 3 mm from U1:1 and leaves the best site free; R1, above U1:3, makes that pin's sites worse: C2 went to
    U1:1 and left U1:3 without any."""
    from kicad_placement.place import place
    b = Board("x", "", [_qfn("U1", 20), _two_pads("C1", 15.5, 20, angle=180.0), _two_pads("C2", 37, 35),
                        _two_pads("R1", 20, 16.8, nets=("A", "B"))], box(0, 0, 40, 40))
    _, placed, no_room = place(b, movable={"C2"}, improvements=1)
    assert no_room == [] and [(c.ref, c.reason) for c in placed] == [("C2", "decoupling of U1:3")]


@pytest.mark.parametrize("x_top, x_bottom", [(12, 28), (28, 12)])
def test_f38_a_capacitor_decouples_an_ic_on_its_own_side_first(x_top, x_bottom):
    """F38: with an IC on each side, each capacitor went to the one on the other side, where it can sit right under the
    pin (the via is not counted): C38 and C44 of 4ch-RF-FE, on top, to the IC underneath, and theirs left without."""
    from kicad_placement.place import place
    b = Board("x", "", [_qfn("U1", x_top, second=False), _qfn("U2", x_bottom, side="B", second=False),
                        _two_pads("C1", 18, 35), _two_pads("C2", 22, 35, side="B")], box(0, 0, 40, 40))
    _, placed, no_room = place(b, improvements=1)
    assert no_room == [] and {c.ref: c.reason for c in placed} == {"C1": "decoupling of U1:1",
                                                                   "C2": "decoupling of U2:1"}


def test_f39_a_resistor_array_is_not_an_ic_to_decouple():
    """F39: without pin types (a KiCad 5 board), the pull-ups of a resistor array on +3V3 counted as IC pins: two
    capacitors went to RN1 and U1:1 was left without any (4ch-RF-FE: six, to RN1-RN5). `measure` counted them too."""
    from kicad_placement.place import place
    from kicad_placement.verify import assign_decoupling
    rn = Footprint("RN1", "4x10k", "Resistor_SMD:R_Array_Convex_4x0402", 30, 12, 0.0, "F",
                   [Pad(str(i + 1), f"P{i}", 29.25 + 0.5 * i, 11.4, 0.3, 0.5, 0.0, "rect", "smd", ("F.Cu",))
                    for i in range(4)] +
                   [Pad(str(8 - i), "+3V3", 29.25 + 0.5 * i, 12.6, 0.3, 0.5, 0.0, "rect", "smd", ("F.Cu",))
                    for i in range(4)], box(28.8, 10.9, 31.2, 13.1))
    b = Board("x", "", [_qfn("U1", 20, kind=""), rn, _two_pads("C1", 33, 35), _two_pads("C2", 36, 35),
                        _two_pads("C3", 36, 30)], box(0, 0, 40, 40))
    done, placed, no_room = place(b, improvements=1)
    pins = {c.reason.split(" ")[2] for c in placed}
    assert no_room == [] and pins == {"U1:1", "U1:3"}
    assert all(v.startswith("U1:") for v in assign_decoupling(done).values())


@missing_ina
def test_f40_the_cli_writes_into_a_file_on_windows():
    """F40: with its output going to a file on Windows, the CLI wrote in cp1252, which has no Δ or →: `place` and
    `orient` stopped at the first line ("error: 'charmap' codec can't encode", exit 2). Now it writes UTF-8."""
    import os
    import subprocess
    import sys
    env = {**os.environ, "PYTHONIOENCODING": "cp1252"}
    env.pop("PYTHONUTF8", None)
    r = subprocess.run([sys.executable, "-c", "import sys; from kicad_placement.cli import main; sys.exit(main())",
                        "orient", str(INA), "--only", "R31"], capture_output=True, env=env, timeout=120)
    assert r.returncode == 0, r.stderr.decode("utf-8", "replace")
    assert "R31" in r.stdout.decode("utf-8") and "→" in r.stdout.decode("utf-8")


# ------------------------------------------------------------------ F41

C0201 = """(footprint "Capacitor_SMD:C_0201_0603Metric" (layer "F.Cu") (at 10 20)
  (property "Reference" "C1" (at 0 -1 0))
  (property "Value" "100n" (at 0 1 0))
  (pad "" smd roundrect (at -0.345 0) (size 0.318 0.36) (layers "F.Paste") (roundrect_rratio 0.25))
  (pad "" smd roundrect (at 0.345 0) (size 0.318 0.36) (layers "F.Paste") (roundrect_rratio 0.25))
  (pad "1" smd roundrect (at -0.32 0) (size 0.46 0.4) (layers "F.Cu" "F.Mask") (roundrect_rratio 0.25)
    (net "+3V3") (pintype "passive"))
  (pad "2" smd roundrect (at 0.32 0) (size 0.46 0.4) (layers "F.Cu" "F.Mask") (roundrect_rratio 0.25)
    (net "GND") (pintype "passive"))
  (fp_rect (start -0.7 -0.35) (end 0.7 0.35) (layer "F.CrtYd"))
)
(footprint "Connector:Holes" (layer "F.Cu") (at 30 20)
  (property "Reference" "J1" (at 0 -1 0))
  (pad "" np_thru_hole circle (at -2.89 -1.23) (size 0.65 0.65) (drill 0.65) (layers "*.Cu" "*.Mask"))
  (pad "1" smd rect (at 0 0) (size 1 1) (layers "F.Cu" "F.Mask") (net "+3V3"))
  (fp_rect (start -3.5 -2) (end 3.5 2) (layer "F.CrtYd"))
)"""


def test_f41_paste_only_pads_are_not_pads(tmp_path):
    """F41: KiCad's 0201 footprints (and many QFNs) carry their paste apertures as pads of their own, with no number
    and only F.Paste: a 0201 capacitor had four pads, so it was not a two-pad passive, and `place` left the 53 of a
    private board in the pile (and `measure` called them a "doubtful outline"). A hole without copper still counts."""
    from kicad_placement.place import is_movable
    f = tmp_path / "f41.kicad_pcb"
    f.write_text(f"(kicad_pcb (version 20260206) {C0201})", encoding="utf-8")
    c1, j1 = read_board(f).footprints
    assert [p.number for p in c1.pads] == ["1", "2"] and is_movable(c1, {})
    assert [p.kind for p in j1.pads] == ["np_thru_hole", "smd"]


# ------------------------------------------------------------------ F42

def test_f42_the_letter_as_the_decimal_point():
    """F42: values with the multiplier letter as the decimal point (IEC 60062): "4n3" was no inductance, so L432 of a
    private board (4.3 nH between a SAW filter and the GNSS input) was no RF series part, and "1p5", "7p5" or "2u2"
    were read as 1 pF, 7 pF and 2 µF."""
    from kicad_placement.verify import farads, henries, rf_series_ends
    assert henries("4n3") == pytest.approx(4.3e-9) and henries("2u2") == pytest.approx(2.2e-6)
    assert henries("3R3") == pytest.approx(3.3e-6) and henries("SRR6038-3R3Y") is None
    assert farads("1p5") == pytest.approx(1.5e-12) and farads("4u7 10V") == pytest.approx(4.7e-6)
    assert farads("100n C0G") == pytest.approx(1e-7) and farads("DNP") == math.inf
    saw = _footprint("FL1", 10, 10, [_pad("1", 9, 10, "IN"), _pad("2", 10, 11, "GND"), _pad("4", 11, 10, "OUT")])
    l1 = _footprint("L1", 14, 10, [_pad("1", 13.5, 10, "OUT", w=0.5), _pad("2", 14.5, 10, "LNA_IN", w=0.5)])
    l1.value = "4n3"
    u1 = _footprint("U1", 20, 10, [_pad("1", 18.6, 10, "LNA_IN"), _pad("2", 20, 11.4, "GND"), _pad("3", 21.4, 10, "X")])
    ends = rf_series_ends(l1, Board("x", "", [saw, l1, u1], box(0, 0, 30, 20)).nets())
    assert [(h.ref, p.number) for h, p in ends] == [("FL1", "4"), ("U1", "1")]


# ------------------------------------------------------------------ F43

def _f43_board(c1, c2=None):
    """U1:1 (VCC) on the right of the IC; C1 (1 µF, placed) at pose `c1` and, if given, C2 (100 nF, fixed) at `c2`."""
    from dataclasses import replace as rep
    def cap(ref, value, pose):
        pads = [Pad("1", "VCC", -0.5, 0, 0.5, 0.5, 0.0, "rect", "smd", ("F.Cu",)),
                Pad("2", "GND", 0.5, 0, 0.5, 0.5, 0.0, "rect", "smd", ("F.Cu",))]
        return Footprint(ref, value, "", 0, 0, 0.0, "F", pads, box(-1.0, -0.4, 1.0, 0.4)).move_to(*pose)
    u1 = Footprint("U1", "IC", "QFN", 10, 20, 0.0, "F",
                   [rep(Pad("1", "VCC", 11.4, 20, 1.0, 0.3, 0.0, "rect", "smd", ("F.Cu",)), pin_type="power_in"),
                    rep(Pad("2", "GND", 8.6, 20, 1.0, 0.3, 0.0, "rect", "smd", ("F.Cu",)), pin_type="power_in"),
                    rep(Pad("3", "X", 10, 21.4, 0.3, 1.0, 0.0, "rect", "smd", ("F.Cu",)), pin_type="input")],
                   box(8, 18, 12, 22))
    parts = [u1, cap("C1", "1u", c1)] + ([cap("C2", "100n", c2)] if c2 else [])
    return Board("x", "", parts, box(0, 0, 30, 30))


@pytest.mark.parametrize("c1, c2", [((14.5, 21.5, 270.0), (13.0, 20.0, 0.0)),     # C2, fixed, blocked by C1
                                    ((13.5, 20.8, 180.0), None)])                    # C1 blocked by its own pad
def test_f43_a_blocked_capacitor_turns_where_it_is(c1, c2):
    """F43 (a private board: C403 was re-placed because it was blocked, and then C404, of the next pin, was blocked by
    its own other pad; C404 also blocked C416, an anchor under a TCXO; turning C404 a quarter freed both): after F21,
    the capacitors left blocked, and those placed next to a blocked fixed one on its net, try their other quarter turns
    where they are. Nothing measured again after F21, and only a blocked capacitor itself was ever moved."""
    from kicad_placement.local_routing import Raster
    from kicad_placement.place import Placed, _turn_in_place
    from kicad_placement.verify import decoupling
    b = _f43_board(c1, c2)
    assert any(d["blocked"] for d in decoupling(b))
    done = {"C1": Placed("C1", *c1, "decoupling of U1:1", "")}
    out = _turn_in_place(b, b, done, {"C1"}, {"C1": "U1:1", "C2": "U1:1"}, Raster(b), b.outline.buffer(-0.5), set(),
                         lambda ref, f, rest: [])
    c = out.by_ref()["C1"]
    assert (c.x, c.y) == c1[:2] and c.angle != c1[2] and done["C1"].angle == c.angle
    assert not any(d["blocked"] for d in decoupling(out)) and "turned where it was" in done["C1"].reason


# ------------------------------------------------------------------ F44, F45

def _f44_board(c1, c2, c3):
    """U1 with three supply pins on its right side, top to bottom: 1 (VIN, a rail that goes on to U2), 2 (VDDA) and 3
    (VDDB), these two ending at their capacitors; C1, C2 and C3 (one each) at poses `c1`, `c2`, `c3`."""
    from dataclasses import replace as rep

    def cap(ref, net, pose):
        pads = [Pad("1", net, -0.5, 0, 0.5, 0.5, 0.0, "rect", "smd", ("F.Cu",)),
                Pad("2", "GND", 0.5, 0, 0.5, 0.5, 0.0, "rect", "smd", ("F.Cu",))]
        return Footprint(ref, "100n", "", 0, 0, 0.0, "F", pads, box(-1.0, -0.4, 1.0, 0.4)).move_to(*pose)

    def pin(n, net, x, y, w, h, kind="power_in"):
        return rep(Pad(n, net, x, y, w, h, 0.0, "rect", "smd", ("F.Cu",)), pin_type=kind)
    u1 = Footprint("U1", "IC", "QFN", 10, 10, 0.0, "F",
                   [pin("1", "VIN", 11.4, 9.6, 1.0, 0.3), pin("2", "VDDA", 11.4, 10.0, 1.0, 0.3),
                    pin("3", "VDDB", 11.4, 10.4, 1.0, 0.3), pin("4", "GND", 8.6, 9.8, 1.0, 0.3),
                    pin("5", "IO", 8.6, 10.2, 1.0, 0.3, "input")], box(8, 8, 12, 12))
    u2 = Footprint("U2", "REG", "SOT", 25, 25, 0.0, "F",
                   [pin(str(k + 1), net, 24 + k * 0.5, 25, 0.3, 1.0, "power_out" if net == "VIN" else "passive")
                    for k, net in enumerate(("VIN", "GND", "A", "B", "C"))], box(23.5, 24, 27, 26))
    return Board("x", "", [u1, u2, cap("C1", "VIN", c1), cap("C2", "VDDA", c2), cap("C3", "VDDB", c3)],
                 box(0, 0, 30, 30))


F44_RULES = {"decoupling": {"C1": "U1:1", "C2": "U1:2", "C3": "U1:3"}}
F44_IN_ORDER = ((13.5, 8.5, 0.0), (13.5, 10.0, 0.0), (13.5, 11.5, 0.0))
F44_CROSSED = ((13.5, 11.5, 0.0), (13.5, 10.0, 0.0), (13.5, 8.5, 0.0))       # C1 and C3 swapped


@pytest.mark.parametrize("poses, expected", [
    (F44_IN_ORDER, set()),
    # C1's rail goes on to U2: out of the order of the pins it crosses both; C2 and C3 end at them: their stretches cross
    (F44_CROSSED, {("U1:1 → C1:1", "U1:2 → C2:1"), ("U1:1 → C1:1", "U1:3 → C3:1"), ("U1:2 → C2:1", "U1:3 → C3:1")}),
    # C3 beyond C2, a little above it: out of order, but both end there and its track goes round C2
    ((F44_IN_ORDER[0], F44_IN_ORDER[1], (16.0, 9.9, 0.0)), set()),
])
def test_f44_measure_counts_the_tracks_that_cross_leaving_an_ic(poses, expected):
    """F44 (a private board: the 4.7 µF input capacitor of pin 21 of a QFN stayed on its right, its rail going on to its
    source, while the inductor and the capacitors of pins 22-24 went below it: crossings in the loop of its DC/DC,
    which nothing measured)."""
    rep = verify(_f44_board(*poses), F44_RULES)
    assert {(c["a"], c["b"]) for c in rep.fanout} == expected
    assert rep.summary()["fanout_crossings"] == len(expected)


def test_f44_crossed_parts_are_placed_again_together():
    """F44: re-placing one part at a time cannot reorder two crossed ones (each one's site is taken by the other); the
    pair is placed again, in either order, and stays the way it costs least."""
    from kicad_placement.local_routing import Raster
    from kicad_placement.place import Placed, _untangle
    from kicad_placement.verify import fanout_crossings
    b = _f44_board(*F44_CROSSED)
    done = {r: Placed(r, *p, f"decoupling of U1:{r[1]}", "") for r, p in zip(("C1", "C2", "C3"), F44_CROSSED)}
    out = _untangle(b, b, done, set(done), dict(F44_RULES["decoupling"]), Raster(b), b.outline.buffer(-0.5), set(),
                    set(), lambda ref, f, rest: [])
    assert fanout_crossings(out, F44_RULES["decoupling"]) == []
    assert any("tracks crossed leaving U1" in d.reason for d in done.values())


def test_f44_a_crossing_costs_in_the_placer():
    """F44: the cost a part is placed with counts its crossings, so the placer keeps away from them."""
    from kicad_placement.place import CROSS_PENALTY, _costs
    crossed = _costs(_f44_board(*F44_CROSSED), ["C1"], F44_RULES["decoupling"], F44_RULES, set())["C1"]
    in_order = _costs(_f44_board(*F44_IN_ORDER), ["C1"], F44_RULES["decoupling"], F44_RULES, set())["C1"]
    assert crossed - in_order >= 2 * CROSS_PENALTY - 1e-6


def test_f45_orienting_does_not_take_the_pad_of_a_near_away():
    """F45 (a private board: C405, VCORE, with "near" C405:1–L401:2 max 0.5, was placed with its VCORE pad at L401:2,
    and the orientation at the end turned it towards its pin and left 1.35 mm): `orient` does not take a rotation that
    makes a "near" of the part worse."""
    from dataclasses import replace as rep
    from kicad_placement.orient import orient
    b = _f44_board(*F44_IN_ORDER)
    rules = {**F44_RULES, "constraints": [{"type": "near", "a": "C2:1", "b": "C1:2", "max": 0.5}]}
    c2 = b.by_ref()["C2"].move_to(13.5, 9.3, 180.0)          # its VDDA pad right under C1's ground pad, away from U1:2
    b = rep(b, footprints=[c2 if h.ref == "C2" else h for h in b.footprints])
    free, _ = orient(b, F44_RULES, only={"C2"})
    assert free.by_ref()["C2"].angle != 180.0                   # without the rule, it turns its pad towards its pin
    kept, _ = orient(b, rules, only={"C2"})
    assert verify(kept, rules).constraints[0]["excess"] <= verify(b, rules).constraints[0]["excess"]


def test_f44_conservative_does_not_move_for_crossings_alone():
    """F44: `conservative` keeps what complies where the designer put it; the crossings leaving an IC alone do not move
    it (the designer's finished boards keep 0 to 22 of them). Counting them, C1 and C2 moved here, and on a private
    routed board a capacitor that complied moved 2.5 mm. Placing freely, they are untangled."""
    from kicad_placement.place import place
    b = _f44_board(*F44_CROSSED)
    done, placed, _ = place(b, F44_RULES, conservative=True)
    assert all(c.reason == "stays: already complies where it is" for c in placed)
    assert verify(done, F44_RULES).summary()["fanout_crossings"] == 3
    done, placed, _ = place(b, F44_RULES)
    assert verify(done, F44_RULES).summary()["fanout_crossings"] == 0


# ------------------------------------------------------------------ F47

def _f47_board():
    """U1, a converter at (10, 10): on its right side, pin 1 VIN (power_in), 2 SW (power_out, as some symbols draw a
    DC/DC's output) and 3 VOUT (power_in, the voltage it regulates); 4 GND and 5 RFO on its left. L1 (2.2 µH) from SW
    to VOUT, C1 (10 µF) on VOUT, C2 (4.7 µF) on VIN; L2 (4.7 nH) in series from RFO; L3 (2.2 µH) with C3 a filter
    after VIN. The passives start in a pile below the board."""
    from dataclasses import replace as rep

    def pin(n, net, x, y, kind):
        return rep(Pad(n, net, x, y, 1.0, 0.3, 0.0, "rect", "smd", ("F.Cu",)), pin_type=kind)

    def two(ref, value, x, nets, size=(0.5, 0.5), pitch=1.0):
        pads = [Pad(str(k + 1), net, x + (k - 0.5) * pitch, 34, *size, 0.0, "rect", "smd", ("F.Cu",))
                for k, net in enumerate(nets)]
        half = pitch / 2 + size[0] / 2 + 0.25
        return Footprint(ref, value, "", x, 34, 0.0, "F", pads, box(x - half, 34 - size[1] / 2 - 0.25,
                                                                    x + half, 34 + size[1] / 2 + 0.25))
    u1 = Footprint("U1", "DCDC", "QFN", 10, 10, 0.0, "F",
                   [pin("1", "VIN", 11.4, 9.4, "power_in"), pin("2", "SW", 11.4, 10.0, "power_out"),
                    pin("3", "VOUT", 11.4, 10.6, "power_in"), pin("4", "GND", 8.6, 9.8, "power_in"),
                    pin("5", "RFO", 8.6, 10.2, "output")], box(8, 8, 12, 12))
    return Board("x", "", [u1, two("L1", "2u2", 4, ("SW", "VOUT"), (1.0, 1.6), 2.4),
                           two("C1", "10u", 9, ("VOUT", "GND")), two("C2", "4u7", 12, ("VIN", "GND")),
                           two("L2", "4n7", 15, ("RFO", "RF1")), two("L3", "2u2", 18, ("VIN", "VIN_F"), (1.0, 1.6), 2.4),
                           two("C3", "1u", 23, ("VIN_F", "GND"))], box(0, 0, 30, 30))


def test_f47_measure_sees_the_switch_node_of_a_converter():
    """F47 (a private board: the inductor of a GNSS chip's DC/DC, whose DX_OUT pin is power_out in the symbol, was
    placed like any part, its switch pad 3.9 mm from the pin; the design notes ask for it next to the pin). The switch
    node joins an IC pin and a power inductor, and has no capacitor to ground: not the RF inductor (nH) nor the filter
    on a supply, which has capacitors on both sides."""
    from kicad_placement.verify import switch_nodes
    found = switch_nodes(_f47_board())
    assert [(d["ic"], d["pin"], d["inductor"], d["pad"]) for d in found] == [("U1", "2", "L1", "1")]
    assert verify(_f47_board()).summary()["switch_node_mm"] == found[0]["mm"]


def test_f47_the_inductor_goes_to_its_switch_pin_before_the_capacitors():
    """F47: the inductor's switch pad pulls to its pin like a feedback resistor (F8), and the inductor is placed before
    the decoupling capacitors, which took the front of the switch pin: on the private board it ended up 1.2 mm away
    even with a "near" of 1 mm."""
    from kicad_placement.place import place
    from kicad_placement.verify import switch_nodes
    done, placed, no_room = place(_f47_board(), {})
    why = {c.ref: c.reason for c in placed}
    assert no_room == [] and why["L1"] == "next to the switch pin U1:2"
    (sw,) = switch_nodes(done)
    rep = verify(done).summary()
    assert sw["mm"] < 1.0 and rep["overlaps"] == 0 and rep["decoupling_blocked"] == 0     # 2.3 mm before


def test_f47_the_output_is_not_a_switch_node_while_its_capacitors_wait():
    """F47: the placer works with the parts already placed. On a private board the inductor went first, before its
    output capacitors, and the output (which reaches the enable pin of an LDO, an input) looked like a second switch
    node: the inductor was pulled to the LDO too. Which pads are on a switch node is decided on the whole board."""
    from dataclasses import replace as rep
    from kicad_placement.place import place
    from kicad_placement.verify import mark_switch, switch_nodes, switch_pin

    def pin(n, net, x, y, kind):
        return rep(Pad(n, net, x, y, 1.0, 0.3, 0.0, "rect", "smd", ("F.Cu",)), pin_type=kind)
    u2 = Footprint("U2", "LDO", "SOT", 20, 20, 0.0, "F",
                   [pin("1", "VOUT", 18.6, 19.4, "input"), pin("2", "VOUT", 18.6, 20.0, "power_in"),
                    pin("3", "GND", 18.6, 20.6, "power_in"), pin("4", "VLDO", 21.4, 20.0, "power_out")],
                   box(18, 18, 22, 22))
    b = _f47_board()
    b = rep(b, footprints=b.footprints + [u2])
    assert [(d["inductor"], d["pad"]) for d in switch_nodes(b)] == [("L1", "1")]
    without_c1 = [h for h in b.footprints if h.ref != "C1"]
    l1 = b.by_ref()["L1"]
    partial = rep(b, footprints=without_c1).nets()
    assert switch_pin(l1, l1.pads[1], partial) is not None                 # the trap: VOUT has no capacitor yet
    marked = mark_switch(b).by_ref()["L1"]
    assert marked.switch_pads == ("1",) and switch_pin(marked, marked.pads[1], partial) is None
    done, placed, no_room = place(b, {}, improvements=0, orient_at_end=False)    # the greedy pass: the improvement,
    assert {c.ref: c.reason for c in placed}["L1"] == "next to the switch pin U1:2"   # with all placed, hid it


def test_f47_the_input_capacitors_go_before_the_inductor():
    """F47: the input capacitor of a converter closes its hot loop: it is bound to the input pin and goes before the
    inductor, and the other capacitors after it. On a private board the inductor of a buck went first and took the
    room of the input capacitors, which went 8 and 14 mm away. The input is the power_in pin of the IC nearest the
    switch pin, off the inductor's nets: VIN of a buck, PVDD of a PMIC, VDD of a SoC's DC/DC, VBAT of a radio. Only
    one, bulk if there is one: on another private board the input was the main rail, and with all its capacitors first
    the parts tied by a rule to the microcontroller's pins lost their sites (2 more "near" broken)."""
    from dataclasses import replace as rep
    from kicad_placement.place import _hot_loops, _order, place
    from kicad_placement.verify import mark_switch
    b = _f47_board()
    c2 = b.by_ref()["C2"]
    c4 = rep(c2, ref="C4", value="100n", x=27, pads=[rep(q, x=q.x + 15) for q in c2.pads])
    b = mark_switch(rep(b, footprints=b.footprints + [c4]))
    pend = {h.ref: h for h in b.footprints if h.ref != "U1"}
    hot = _hot_loops(b, pend, {})
    assert hot == {"C2": ("U1:1", "L1", ("U1", "4"))}   # the 4.7 µF, not the 100 nF; F49: its ground pad to GND
    order = _order(b, pend, [b.by_ref()["U1"]], {"C2": "U1:1"}, {}, first=list(hot))
    assert order.index("C2") < order.index("L1") < min(order.index("C1"), order.index("C4"))
    done, placed, no_room = place(_f47_board(), {})
    assert {c.ref: c.reason for c in placed}["C2"].startswith("decoupling of U1:1")


def _f48_board():
    """U1 at (10, 10) with VDD on both sides (pin 1 left, by GND pin 2; pin 3 right) and two 100 nF in a pile."""
    from dataclasses import replace as rep

    def pin(n, net, x, y, kind):
        return rep(Pad(n, net, x, y, 1.0, 0.3, 0.0, "rect", "smd", ("F.Cu",)), pin_type=kind)

    def cap(ref, x):
        pads = [Pad(str(k + 1), net, x + (k - 0.5), 34, 0.5, 0.5, 0.0, "rect", "smd", ("F.Cu",))
                for k, net in enumerate(("VDD", "GND"))]
        return Footprint(ref, "100n", "", x, 34, 0.0, "F", pads, box(x - 1.0, 33.5, x + 1.0, 34.5))
    u1 = Footprint("U1", "MCU", "QFN", 10, 10, 0.0, "F",
                   [pin("1", "VDD", 8.6, 9.7, "power_in"), pin("2", "GND", 8.6, 10.3, "power_in"),
                    pin("3", "VDD", 11.4, 10.0, "power_in")], box(8, 8, 12, 12))
    return Board("x", "", [u1, cap("C1", 5), cap("C2", 9)], box(0, 0, 30, 30))


def test_f48_a_near_to_an_ic_chooses_the_capacitors_pin():
    """F48 (a private board: C105, "near" its ground pad to PVSS1 of a PMIC, was given another pin of its net 4 mm away
    and broke the rule, and another capacitor took the pin by PVSS1). A "near" from a decoupling capacitor to an IC
    names its pin: the one of its net on that IC nearest to what the rule names. Before, the pins were shared out as
    if the rule did not exist: C1 went to the free pin 3, on the other side."""
    from kicad_placement.place import place
    from kicad_placement.verify import near_decoupling
    rules = {"decoupling": {"C2": "U1:1"}, "constraints": [{"type": "near", "a": "C1:2", "b": "U1:2", "max": 1.0}]}
    assert near_decoupling(_f48_board(), rules) == {"C1": "U1:1"}
    done, placed, no_room = place(_f48_board(), rules)
    assert {c.ref: c.reason for c in placed}["C1"].startswith("decoupling of U1:1")
    rep = verify(done, rules)
    assert {d["ref"]: d["pin"] for d in rep.decoupling}["C1"] == "1"
    assert rep.summary()["constraints_broken"] == 0


def _f49_board(load2: bool = True, gpio: bool = False, ep: bool = False, rim_ground: bool = True):
    """U1, a PMIC at (20, 20) with two bucks on its left side (pitch 0.5): 1 VOUT1 (power_out, it senses V1), 2 PVSS1,
    3 SW1, 4 PVDD, 5 SW2, 6 PVSS2; 7 VOUT2 (power_out) on its top side, far from SW2, as on the nPM1300. L1 and L2
    (2.2 µH), C1 and C2 (10 µF) on PVDD, C3 on V1 and C4 on V2 (10 µF). U2 and U3 take V1 and V2 elsewhere (`load2`:
    False, V2 feeds no other IC). `gpio`: 8 EN and 9 INT below PVSS2 (GNSS_EN and PMIC_INT on the private board);
    `ep`: an exposed ground pad 33; `rim_ground`: False, pins 2 and 6 are not there (ground only on the exposed pad).
    The passives start in a pile below the board."""
    from dataclasses import replace as rep

    def pin(n, net, x, y, kind, w=0.8, h=0.25):
        return rep(Pad(n, net, x, y, w, h, 0.0, "rect", "smd", ("F.Cu",)), pin_type=kind)

    def two(ref, value, x, nets, size=(0.8, 0.9), pitch=1.6):
        pads = [Pad(str(k + 1), net, x + (k - 0.5) * pitch, 44, *size, 0.0, "rect", "smd", ("F.Cu",))
                for k, net in enumerate(nets)]
        half = pitch / 2 + size[0] / 2 + 0.25
        return Footprint(ref, value, "", x, 44, 0.0, "F", pads, box(x - half, 44 - size[1] / 2 - 0.25,
                                                                    x + half, 44 + size[1] / 2 + 0.25))

    def load(ref, net, y):
        return Footprint(ref, "LOAD", "SOT", 34, y, 0.0, "F",
                         [pin("1", net, 33, y, "power_in"), pin("2", "GND", 35, y, "power_in"),
                          pin("3", f"X{ref}", 34, y + 1, "input")], box(32, y - 1, 36, y + 2))
    left = [("1", "V1", "power_out"), ("2", "GND", "power_in"), ("3", "SW1", "passive"), ("4", "VSYS", "power_in"),
            ("5", "SW2", "passive"), ("6", "GND", "power_in"), ("8", "EN", "bidirectional"), ("9", "INT", "bidirectional")]
    left = left[:6 + 2 * gpio]
    u1 = Footprint("U1", "PMIC", "QFN", 20, 20, 0.0, "F",
                   [pin(n, net, 17.6, 18.75 + 0.5 * k, kind) for k, (n, net, kind) in enumerate(left)
                    if rim_ground or net != "GND"]
                   + [pin("7", "V2", 21.5, 17.6, "power_out", 0.25, 0.8)]
                   + ([pin("33", "GND", 20, 20, "power_in", 3.5, 3.5)] if ep or not rim_ground else []), box(17, 17, 23, 23))
    parts = [u1, two("L1", "2u2", 4, ("SW1", "V1"), (1.0, 1.6), 2.4), two("L2", "2u2", 9, ("SW2", "V2"), (1.0, 1.6), 2.4),
             two("C1", "10u", 14, ("VSYS", "GND")), two("C2", "10u", 18, ("VSYS", "GND")),
             two("C3", "10u", 22, ("V1", "GND")), two("C4", "10u", 26, ("V2", "GND")), load("U2", "V1", 8)]
    return Board("x", "", parts + ([load("U3", "V2", 32)] if load2 else []), box(0, 0, 40, 50))


def test_f49_a_pmic_senses_its_outputs_and_each_buck_has_its_ground():
    """F49 (a private board, nPM1300; its reference layout, fig. 59, 65 and 69 of the PS v1.3). A converter IC's
    power_out pin on the output of its own inductor senses it (a tap): no capacitor of its own, its output capacitors
    go at the inductor, where the current is, and a "decoupling" rule tying one to it gets a warning. Not when the
    output feeds only that IC (a radio SoC's DC/DC into its DECD: the load is inside, its capacitor goes at the pin).
    Each converter knows its ground: the IC's ground pin nearest its switch pin (PVSS1, PVSS2), on its rim: not the
    exposed pad under it, reached through vias (on a private board, with it as the target, a GNSS chip's input
    capacitor pushed the next pin's 1 mm further). With ground only on the exposed pad, no converter marks."""
    from kicad_placement.verify import mark_switch, decoupling_warnings, pins_without_decoupling, decoupling_pads
    b = mark_switch(_f49_board())
    hs = b.by_ref()
    assert hs["U1"].taps == ("1", "7") and hs["U1"].returns == (("4", "2", "3"), ("4", "6", "5"))
    assert (hs["L1"].loop, hs["L2"].loop) == (("U1", "2"), ("U1", "6"))
    assert [d["pin"] for d in pins_without_decoupling(b) if d["ic"] == "U1"] == ["4"]     # its capacitors are in the pile
    nets = b.nets()
    assert [(h.ref, p.number) for h, p in decoupling_pads(b, hs["C4"], "V2", nets)[0]] == [("L2", "2")]
    assert any("U1:7 senses the output" in w for w in decoupling_warnings(b, {"decoupling": {"C4": "U1:7"}}))
    assert mark_switch(_f49_board(load2=False)).by_ref()["U1"].taps == ("1",)
    ep = mark_switch(_f49_board(ep=True)).by_ref()
    assert (ep["L1"].loop, ep["L2"].loop) == (("U1", "2"), ("U1", "6"))
    only = mark_switch(_f49_board(rim_ground=False)).by_ref()
    assert (only["L1"].loop, only["L2"].loop, only["U1"].returns, only["U1"].taps) == (None, None, (), ())


def test_f49_one_input_capacitor_per_converter_its_ground_at_its_own():
    """F49: two converters on one input pin take one input capacitor each, its ground pad at its converter's ground
    (on the private board, with one for both, the other buck's loop closed through the plane); they go against the
    pins, over the exits of the switch pins, and the inductors outside (the reference: SW tracks of ~2.5-3 mm, under
    the capacitors), and each output capacitor right after
    its inductor, its ground towards the same pad. `measure` reports the loops (`loops`, `loop_mm`)."""
    from kicad_placement.place import place
    done, placed, no_room = place(_f49_board(), {})
    why = {c.ref: c.reason for c in placed}
    rep = verify(done)
    loops = {d["inductor"]: d for d in rep.loops}
    assert {loops["L1"]["input"], loops["L2"]["input"]} == {"C1", "C2"}
    assert max(loops["L1"]["input_mm"], loops["L2"]["input_mm"]) <= 2.0       # the nPM1300 notes
    assert (loops["L1"]["output"], loops["L2"]["output"]) == ("C3", "C4")
    assert max(loops["L1"]["output_mm"], loops["L2"]["output_mm"]) <= 3.0
    assert why["C3"].startswith("decoupling of L1:2") and why["C4"].startswith("decoupling of L2:2")
    assert max(d["mm"] for d in rep.switch) <= 3.2
    s = rep.summary()
    assert (s["overlaps"], s["decoupling_blocked"], s["fanout_crossings"]) == (0, 0, 0)
    assert s["loop_mm"] == max(d["input_mm"] for d in rep.loops)


def test_f49_a_converters_capacitors_may_cover_its_ics_pin_exits():
    """F49: a converter's input and output capacitors may sit over the exits of its IC's pins: the datasheet puts the
    loops first, and those pins leave by a via. With two GPIOs below PVSS2 (GNSS_EN and PMIC_INT on the private
    board), their exits (3 of cost each) kept the input capacitor of buck 2 behind the other one, its ground 2.25 mm
    from PVSS2 on the private board (the notes: ≤ 2); in front of the GPIOs it is 0.75 mm. The same for the output one
    of buck 1 and the exit of VOUT2's sense pin: 1.55 mm from its inductor (≤ 1)."""
    from dataclasses import replace
    from kicad_placement.place import place, _Obstacles, _steps_on_exits
    done, placed, no_room = place(_f49_board(gpio=True, ep=True), {})
    rep = verify(done)
    loops = {d["inductor"]: d for d in rep.loops}
    assert (loops["L1"]["ground"], loops["L2"]["ground"]) == ("2", "6")
    assert max(loops["L1"]["input_mm"], loops["L2"]["input_mm"]) <= 1.0, loops       # against the pins (2.0 before)
    hs = done.by_ref()
    c2 = hs[loops["L2"]["input"]]
    assert _steps_on_exits(replace(c2, loop=None), _Obstacles([hs["U1"]], set())) == 2   # EN and INT: it covers them
    s = rep.summary()
    assert not no_room and (s["overlaps"], s["decoupling_blocked"], s["fanout_crossings"]) == (0, 0, 0)


# ------------------------------------------------------------------ F50, F51

def _f50_board(fb1=(25.5, 21.5, 90.0), fb2=(30.0, 34.0, 0.0), rail=False):
    """U1, a radio at (20, 20): on its left, top to bottom, 1 VREG (power_out, its own regulator), 2 GND, 3 VDDA, 4 VDDB
    and 5 VDDIO, each with its capacitor on the left; on its right 6 VDD_PA (with C1) and 8 EN. FB1 (120R@100MHz) from
    VREG to VDD_PA, at pose `fb1`; FB2 from the +3V3 rail of U2, far below, to VDDIO, at `fb2` (in the pile); R1 a
    pull-up from VREG to EN. `rail`: VREG is a rail that also feeds U3, far away."""
    from dataclasses import replace as rep

    def pin(n, net, x, y, kind):
        return rep(Pad(n, net, x, y, 1.0, 0.3, 0.0, "rect", "smd", ("F.Cu",)), pin_type=kind)

    def two(ref, value, nets, pose):
        pads = [Pad("1", nets[0], -0.5, 0, 0.5, 0.5, 0.0, "rect", "smd", ("F.Cu",)),
                Pad("2", nets[1], 0.5, 0, 0.5, 0.5, 0.0, "rect", "smd", ("F.Cu",))]
        return Footprint(ref, value, "", 0, 0, 0.0, "F", pads, box(-1.0, -0.4, 1.0, 0.4)).move_to(*pose)
    u1 = Footprint("U1", "RADIO", "QFN", 20, 20, 0.0, "F",
                   [pin("1", "VREG", 16.6, 18.0, "power_out"), pin("2", "GND", 16.6, 19.0, "power_in"),
                    pin("3", "VDDA", 16.6, 20.0, "power_in"), pin("4", "VDDB", 16.6, 21.0, "power_in"),
                    pin("5", "VDDIO", 16.6, 22.0, "power_in"), pin("6", "VDD_PA", 23.4, 20.0, "power_in"),
                    pin("8", "EN", 23.4, 18.0, "input")], box(16, 16, 24, 24))
    u2 = Footprint("U2", "LDO", "SOT", 34, 34, 0.0, "F",
                   [pin("1", "+3V3", 33.0, 34.0, "power_out"), pin("2", "GND", 34.0, 34.0, "power_in"),
                    pin("3", "VIN", 35.0, 34.0, "power_in")], box(32, 33, 36, 35))
    parts = [u1, u2, two("C2", "1u", ("VREG", "GND"), (14.0, 18.0, 180.0)),
             two("C3", "100n", ("VDDA", "GND"), (14.0, 20.0, 180.0)),
             two("C4", "100n", ("VDDB", "GND"), (14.0, 21.0, 180.0)),
             two("C5", "100n", ("VDDIO", "GND"), (14.0, 22.0, 180.0)),
             two("C1", "100n", ("VDD_PA", "GND"), (25.5, 20.0, 0.0)),
             two("R1", "10k", ("VREG", "EN"), (25.5, 17.0, 0.0)),
             two("FB1", "120R@100MHz", ("VREG", "VDD_PA"), fb1),
             two("FB2", "600R@100MHz", ("+3V3", "VDDIO"), fb2)]
    if rail:
        parts.append(rep(u2, ref="U3", pads=[rep(q, net={"+3V3": "VREG"}.get(q.net, q.net), pin_type="power_in", y=4.0)
                                            for q in u2.pads], y=4.0, courtyard=box(32, 3, 36, 5)))
    return Board("x", "", parts, box(0, 0, 40, 40))


def test_f50_the_longer_track_of_a_ferrite_between_two_pins_leaves_by_a_via():
    """F50 (a private board: a LoRa radio's ferrites from its DC/DC output to its PA and analogue supplies, on the other
    side of the IC). Of the two tracks of a ferrite of a supply filter between two pins of one IC, on nets of its own,
    one goes round the IC wherever the ferrite is: the longer one leaves by a via (a supply on an inner layer) and
    crosses nothing, near or far. Counted within 6 mm and not beyond, the placer had moved two such ferrites just out;
    counted round the IC past every part of the pins between, it was 10 of the radio's 15 crossings, and a decoupling
    capacitor went from 0.95 to 2.2 mm of its pin to dodge it. Not from a rail with other ICs on it (another private
    board: a microcontroller's VDD pins and the ferrite of its VDDA), nor a pull-up between two pins (R1)."""
    from dataclasses import replace
    from kicad_placement.place import _crossings_of
    from kicad_placement.verify import filter_feed, via_pads
    b = _f50_board()                                    # FB1 at VDD_PA, below the middle of the right side
    hs, nets = b.by_ref(), b.nets()
    assert [(f[0].ref, f[1].number, f[2].number) for f in (filter_feed(hs[r], nets) for r in ("FB1", "FB2"))] \
        == [("U1", "6", "2"), ("U1", "5", "2")]
    assert filter_feed(hs["R1"], nets) is None and filter_feed(hs["C1"], nets) is None
    assert via_pads(hs["U1"], nets) == {("FB1", "1")}
    rep = verify(b)
    assert rep.fanout == [] and rep.summary()["overlaps"] == 0     # round the bottom, past pins 3-5's capacitors: 3
    rest = replace(b, footprints=[h for h in b.footprints if h.ref != "C3"])
    assert _crossings_of(rest, rest.nets(), hs["C3"], ("U1", "3"), {}) == 0      # nor does it push C3 from its pin
    left = _f50_board(fb1=(13.0, 17.0, 0.0))            # at VREG: the track to VDD_PA is the longer one
    assert via_pads(left.by_ref()["U1"], left.nets()) == {("FB1", "2")}
    rail = _f50_board(rail=True)                        # VREG, a rail to U3 too, reaches the ferrite anywhere
    assert via_pads(rail.by_ref()["U1"], rail.nets()) == set()


def test_f51_a_supply_ferrite_goes_at_the_pin_it_feeds():
    """F51 (the same private board: the radio's ferrite from the 3.3 V rail went 16 mm from its pin). A ferrite whose
    one side holds only power pins of one IC and their capacitors filters that IC's supply: that pad pulls to the pin
    and its capacitors as a capacitor to its pin, and the rail does not pull. Before, both pads pulled to their nets
    equally, and any point between the capacitor and the rail's source cost the same: here it went 7.4 mm from its pin.
    Not with a feedback resistor's weight (F8): on the private board it took the place of the next pin's 1 nF."""
    import math
    from kicad_placement.place import place
    done, placed, no_room = place(_f50_board(), {}, movable={"FB2"})
    assert not no_room and [c.reason for c in placed] == ["next to the power pin U1:5 it filters"]
    hs = done.by_ref()
    feed, pin = hs["FB2"].pads[1], hs["U1"].pads[4]
    assert math.dist((feed.x, feed.y), (pin.x, pin.y)) <= 1.5 and verify(done).summary()["overlaps"] == 0


def _pin(n, net, x, y, kind, w=0.8, h=0.25):
    from dataclasses import replace as rep
    return rep(Pad(n, net, x, y, w, h, 0.0, "rect", "smd", ("F.Cu",)), pin_type=kind)


def _two(ref, value, x, nets, size=(0.5, 0.5), pitch=1.0, y=44):
    pads = [Pad(str(k + 1), net, x + (k - 0.5) * pitch, y, *size, 0.0, "rect", "smd", ("F.Cu",))
            for k, net in enumerate(nets)]
    half = pitch / 2 + size[0] / 2 + 0.25
    return Footprint(ref, value, "", x, y, 0.0, "F", pads,
                     box(x - half, y - size[1] / 2 - 0.25, x + half, y + size[1] / 2 + 0.25))


def _small(ref, value, nets, half, pad, court, at=(30.0, 44.0, 0.0)):
    """A 0201 or 0402 with its pads `half` from its centre, `pad` (w, h) and a courtyard of half sizes `court`."""
    pads = [Pad(str(k + 1), net, (2 * k - 1) * half, 0.0, *pad, 0.0, "rect", "smd", ("F.Cu",))
            for k, net in enumerate(nets)]
    return Footprint(ref, value, "", 0.0, 0.0, 0.0, "F", pads,
                     box(-court[0], -court[1], court[0], court[1])).move_to(*at)


def _f52_board():
    """U1, a radio with a single-inductor converter at (20, 20): on its left (pitch 0.5) 1 VDCC and 2 VPAX (power_out),
    3 LXB, 4 GND, 5 LXA, 6 VBAT; 7 VREG (power_out) on its right. L1 (2.2 µH) from LXA to LXB; C1 on VBAT, C2 on VDCC,
    C3 on VPAX, C4 on VREG, in a pile below."""
    left = [("1", "VDCC", "power_out"), ("2", "VPAX", "power_out"), ("3", "LXB", "passive"), ("4", "GND", "power_in"),
            ("5", "LXA", "passive"), ("6", "VBAT", "power_in")]
    u1 = Footprint("U1", "RADIO", "QFN", 20, 20, 0.0, "F",
                   [_pin(n, net, 17.6, 18.75 + 0.5 * k, kind) for k, (n, net, kind) in enumerate(left)]
                   + [_pin("7", "VREG", 22.4, 20.0, "power_out")], box(17, 17, 23, 23))
    parts = [u1, _two("L1", "2u2", 4, ("LXA", "LXB"), (0.8, 0.9), 1.6), _two("C1", "4u7", 9, ("VBAT", "GND")),
             _two("C2", "1u", 12, ("VDCC", "GND")), _two("C3", "2u2", 15, ("VPAX", "GND")),
             _two("C4", "1u", 18, ("VREG", "GND"))]
    return Board("x", "", parts, box(0, 0, 40, 50))


def test_f52_the_outputs_of_a_converter_go_against_their_pins_before_its_inductor():
    """F52 (a private board: a LoRa radio whose SIMO converter has its inductor from LXA to LXB, with its outputs VDCC
    and VPAX next to them; the inductor went first (F47), in front of VPAX, and its 1 µF went 2.9 mm away). An inductor
    between two switch pins goes outside its converter's capacitors: the input one does not leave it its site (F47),
    and the output pins within OUTPUT_REACH of a switch pin get their capacitor before it. Not the regulator on the far
    side (C4). Without it C3 went to 2.45 mm; the inductor now ends 1.5-1.7 mm from the pins (the radio's notes ask for
    1.5 at least)."""
    from kicad_placement.place import place
    done, placed, no_room = place(_f52_board(), {})
    order = [c.ref for c in placed]
    why = {c.ref: c.reason for c in placed}
    assert no_room == [] and order.index("C2") < order.index("L1") and order.index("C3") < order.index("L1")
    assert order.index("C4") > order.index("L1") and why["C3"] == "decoupling of U1:2"
    rep = verify(done)
    route = {d["ref"]: d["pin_route"] for d in rep.decoupling}
    assert route["C2"] <= 0.5 and route["C3"] <= 1.5                          # 2.45 before
    (lp,) = rep.loops
    assert lp["input"] == "C1" and lp["input_mm"] <= 0.5
    assert all(x["mm"] <= 2.0 for x in rep.switch)
    s = rep.summary()
    assert s["overlaps"] == 0 and s["fanout_crossings"] == 0 and s["decoupling_blocked"] == 0


def _f53_board():
    """U1 at (20, 20): on its top side 1 VDD (power_in) and 2 SENSE; A and B on its right, GND on its left. Y1, a crystal
    on A and B (fixed), 2 mm above U1; B1 and B2 (fixed, 0201) close the gap between them at both ends. TH1 (an NTC on
    SENSE, "near" Y1 ≤ 1 mm) and C1 (2.2 µF on VDD) start in the pile."""
    top = [("1", "VDD", "power_in", 20.0), ("2", "SENSE", "input", 20.5)]
    u1 = Footprint("U1", "IC", "QFN", 20, 20, 0.0, "F",
                   [_pin(n, net, x, 17.6, kind, 0.25, 0.8) for n, net, kind, x in top]
                   + [_pin("3", "A", 22.4, 18.5, "input"), _pin("4", "B", 22.4, 19.0, "input"),
                      _pin("5", "GND", 17.6, 20.0, "power_in")], box(17, 17, 23, 23))
    y1 = Footprint("Y1", "32MHz", "XTAL", 20.25, 14.2, 0.0, "F",
                   [Pad(n, net, x, y, 0.75, 0.6, 0.0, "rect", "smd", ("F.Cu",)) for n, net, x, y in
                    (("1", "B", 19.7, 14.6), ("2", "GND", 20.8, 14.6), ("3", "A", 20.8, 13.8), ("4", "GND", 19.7, 13.8))],
                   box(19.0, 13.4, 21.5, 15.0))
    o201 = dict(half=0.32, pad=(0.46, 0.4), court=(0.7, 0.35))
    return Board("x", "", [u1, y1, _small("B1", "1n", ("N1", "GND"), at=(18.9, 15.7, 90.0), **o201),
                           _small("B2", "1n", ("N2", "GND"), at=(21.85, 15.7, 90.0), **o201),
                           _small("TH1", "100k NTC", ("SENSE", "GND"), **o201),
                           _small("C1", "2u2", ("VDD", "GND"), 0.48, (0.56, 0.62), (0.91, 0.46), (34, 44, 0))],
                 box(0, 0, 40, 50))


def test_f53_a_part_tied_by_a_rule_leaves_room_for_a_decoupling_capacitor():
    """F53 (a private board: the NTC "glued to the crystal", placed before the decoupling, took the only gap in front
    of the radio's VPAX2, and its 2.2 µF went 2.7 mm away; the designer: 1.75, the NTC on the other side of the
    crystal). A part a rule ties to another one leaves free the site of a capacitor whose pin is near what the rule
    names, if it keeps its rule so, and not by crossing that capacitor's track with its own. Without it TH1 took the
    middle of the gap and C1 went 1.65 mm from its pin."""
    from kicad_placement.place import place
    rules = {"constraints": [{"type": "near", "a": "TH1", "b": "Y1", "max": 1.0}]}
    done, placed, no_room = place(_f53_board(), rules, movable={"TH1", "C1"}, improvements=0)
    why = {c.ref: c.reason for c in placed}
    assert no_room == [] and "leaves room for C1" in why["TH1"] and why["C1"] == "decoupling of U1:1"
    for d in (done, place(_f53_board(), rules, movable={"TH1", "C1"})[0]):      # the improvements keep it
        rep = verify(d, rules)
        assert [x["pin_route"] for x in rep.decoupling] == [0.5]                  # 1.65 before
        s = rep.summary()
        assert s["constraints_broken"] == 0 and s["overlaps"] == 0 and s["fanout_crossings"] == 0


def _f54_board():
    """U1 at (8, 10): pin 1 VDD at x = 9.99 on its right side. C1 (100 nF 0402, VDD) in the pile."""
    u1 = Footprint("U1", "IC", "QFN", 8, 10, 0.0, "F",
                   [_pin("1", "VDD", 9.99, 10.0, "power_in", 0.25, 0.25), _pin("2", "GND", 6.0, 10.0, "power_in", 0.25, 0.25)],
                   box(5.8, 8.0, 10.2, 12.0))
    c1 = _small("C1", "100n", ("VDD", "GND"), 0.48, (0.56, 0.62), (0.91, 0.46), (30, 30, 0))
    return Board("x", "", [u1, c1], box(0, 0, 40, 40))


def test_f54_a_near_met_off_the_grid():
    """F54 (a private board: a capacitor left 2.19 mm from its pin, the rule 2.1, when a valid site 0.1 mm away was
    2.01). The candidates go on a grid of 0.25 mm and, next to what a "near" names, of 0.1: a pocket off both was
    missed. With a "near" broken at the site chosen, the placer looks round it on a grid of 0.025 mm. Here only
    x = 10.675 meets 0.255 mm (0.275 on the grid)."""
    from kicad_placement.place import place
    rules = {"constraints": [{"type": "near", "a": "C1:1", "b": "U1:1", "max": 0.255}]}
    done, placed, no_room = place(_f54_board(), rules)
    rep = verify(done, rules)
    assert no_room == [] and rep.constraints[0]["measured"] <= 0.255                      # 0.275 before
    assert rep.summary()["constraints_broken"] == 0 and rep.summary()["overlaps"] == 0


def _f55_board():
    """U1, a radio SoC at (20, 20) with its DC/DC on the left (pitch 0.4): 1 VDD (power_in), 2 DCC, 3 DECD (power_out),
    4 VSS; L1 (4.7 µH, 0603) from DCC to DECD, C1 (10 µF, 0402) on VDD, C2 (2.2 µF, 0201) on DECD, in the pile."""
    left = [("1", "VDD", "power_in"), ("2", "DCC", "power_out"), ("3", "DECD", "power_out"), ("4", "GND", "power_in")]
    u1 = Footprint("U1", "SOC", "QFN", 20, 20, 0.0, "F",
                   [_pin(n, net, 17.6, 18.8 + 0.4 * k, kind, 0.8, 0.2) for k, (n, net, kind) in enumerate(left)]
                   + [_pin("5", "IO", 22.4, 20.0, "bidirectional", 0.8, 0.2)], box(17.0, 17.0, 23.0, 23.0))
    return Board("x", "", [u1, _small("L1", "4u7", ("DCC", "DECD"), 0.787, (0.88, 0.94), (1.48, 0.73), (30, 44, 0)),
                           _small("C1", "10u", ("VDD", "GND"), 0.48, (0.56, 0.62), (0.91, 0.46), (34, 44, 0)),
                           _small("C2", "2u2", ("DECD", "GND"), 0.32, (0.46, 0.4), (0.7, 0.35), (38, 44, 0))],
                 box(0, 0, 50, 50))


def test_f55_a_socs_dcdc_output_capacitor_goes_at_its_own_pin():
    """F55 (a private board: the DC/DC of a radio SoC, from DCC to its own DECD through the inductor; its 2.2 µF went at
    the inductor (F49), 2.1 mm from DECD, and the input capacitor, bound to VSS (the ground pin next to DECD, beyond
    DCC), lay across DCC's front: the inductor 1.75 mm from it; Nordic's reference: 1.29, the capacitor 0.73 from DECD
    and from VSS). For an inductor back to an output pin of its own IC the output capacitor goes after it, as F49, but
    bound to that pin; the input one is not bound to the converter's ground pad. Before, here C2 at 0.90 / 1.11 mm
    from DECD / VSS and C1 across DCC."""
    from kicad_placement.place import place
    done, placed, no_room = place(_f55_board(), {})
    why = {c.ref: c.reason for c in placed}
    assert no_room == [] and [c.ref for c in placed] == ["C1", "L1", "C2"]
    assert why["L1"] == "next to the switch pin U1:2" and why["C2"] == "decoupling of U1:3"
    hs = done.by_ref()
    pin = {q.number: q.polygon() for q in hs["U1"].pads}
    pad = lambda ref, n: next(p.polygon() for p in hs[ref].pads if p.number == n)
    assert pad("C2", "1").distance(pin["3"]) <= 0.6 and pad("C2", "2").distance(pin["4"]) <= 0.6     # 0.90, 1.11
    assert pad("L1", "1").distance(pin["2"]) <= 1.5 and pad("C1", "1").distance(pin["1"]) <= 0.6
    s = verify(done).summary()
    assert s["overlaps"] == 0 and s["fanout_crossings"] == 0


def test_f56_a_supply_filter_resistor_goes_at_the_pin_it_feeds():
    """F56 (a private board: the 2.2 Ω in series before the VBUS pin of a radio SoC, with its 4.7 µF at the pin, stayed
    34 mm away, by the PMIC at the other end of the line). A resistor above 0 Ω and up to FILTER_R_MAX in series with a
    supply, one side holding only power pins of one IC and their capacitors, filters it: placed as a supply ferrite
    (F51). Not a 0 Ω jumper or a 10 kΩ. Here (F51's board, FB2 as R2 = 2.2 Ω) it went 5.6 mm from its pin."""
    import math
    from dataclasses import replace as rep
    from kicad_placement.place import place
    from kicad_placement.verify import filter_feed
    b = _f50_board()
    b = rep(b, footprints=[rep(h, ref="R2", value="2R2") if h.ref == "FB2" else h for h in b.footprints])
    r2 = b.by_ref()["R2"]
    assert filter_feed(rep(r2, value="0R"), b.nets()) is None and filter_feed(rep(r2, value="10k"), b.nets()) is None
    done, placed, no_room = place(b, {}, movable={"R2"})
    assert not no_room and [c.reason for c in placed] == ["next to the power pin U1:5 it filters"]
    hs = done.by_ref()
    feed, pin = hs["R2"].pads[1], hs["U1"].pads[4]
    assert math.dist((feed.x, feed.y), (pin.x, pin.y)) <= 1.5 and verify(done).summary()["overlaps"] == 0


def _f57_board():
    """U1 at (20, 20) with VDD on its left, at x = 17.6; Y1, a crystal that does not move, 1.6 mm in front of that pin,
    a little below; C1 (100 nF 0402, VDD) in the pile."""
    u1 = Footprint("U1", "IC", "QFN", 20, 20, 0.0, "F",
                   [_pin("1", "VDD", 17.6, 20.0, "power_in", 0.8, 0.2), _pin("2", "GND", 22.4, 20.0, "power_in", 0.8, 0.2),
                    _pin("3", "IO", 22.4, 20.4, "bidirectional", 0.8, 0.2)], box(17.0, 17.0, 23.0, 23.0))
    y1 = Footprint("Y1", "32 MHz", "", 15.0, 21.6, 0.0, "F",
                   [_pin("1", "XA", 14.4, 21.6, "passive", 0.6, 0.6), _pin("2", "XB", 15.6, 21.6, "passive", 0.6, 0.6)],
                   box(13.8, 21.0, 16.2, 22.2))
    c1 = _small("C1", "100n", ("VDD", "GND"), 0.48, (0.56, 0.62), (0.91, 0.46), (30, 30, 0))
    return Board("x", "", [u1, y1, c1], box(0, 0, 40, 40))


@pytest.mark.parametrize("a, b", [("C1", "Y1"), ("Y1", "C?"), (["Y1:2"], ["*"])])
def test_f57_a_separate_counts_while_placing(a, b):
    """F57 (a private board: a 10 nF 0.75 mm from the 32 MHz crystal of a radio SoC, the rule at least 0.8, and the
    inductor of its DC/DC at 1.4 with a minimum of 2). `measure` reported a broken "separate", but the placer did not
    look at it: it met one by chance. Now it weighs like a "near" (100 per mm), for the parts on either side of it."""
    from kicad_placement.place import place
    rules = {"movable": ["C1"], "anchors": ["Y1"], "constraints": [{"type": "separate", "a": a, "b": b, "min": 1.5}]}
    free, _, _ = place(_f57_board(), {"movable": ["C1"], "anchors": ["Y1"]})
    assert verify(free, rules).constraints[0]["measured"] < 1.3                            # as it was
    done, placed, no_room = place(_f57_board(), rules)
    rep = verify(done, rules)
    assert no_room == [] and rep.constraints[0]["measured"] >= 1.5 - 1e-3
    assert rep.summary()["constraints_broken"] == 0 and rep.summary()["overlaps"] == 0
    assert rep.decoupling[0]["pin_route"] < 2.0                                              # still at its pin
    impossible = {**rules, "constraints": [{"type": "separate", "a": "C1", "b": "U1", "min": 9.0}]}
    _, placed, _ = place(_f57_board(), impossible)
    assert "mm from U1 (min 9, not met)" in placed[0].reason                               # what it breaks, it says


def test_f57_orient_does_not_turn_a_pad_towards_what_a_separate_names():
    """F57, like F45 for a "near": the orientation pass does not bring a pad closer than a "separate" allows. C1 has its
    GND pad towards the pin; turned, VDD goes to the pin and GND from 2.8 to 1.84 mm of the crystal."""
    from kicad_placement.orient import orient
    b = _f57_board()
    b.footprints[:] = [h.move_to(16.0, 20.0, 0.0) if h.ref == "C1" else h.move_to(12.5, 20.0, 0.0) if h.ref == "Y1" else h
                       for h in b.footprints]
    rules = {"constraints": [{"type": "separate", "a": "C1:2", "b": "Y1", "min": 2.5}]}
    turned, changes = orient(b, {}, only={"C1"})
    assert [(c.ref, c.angle_after) for c in changes] == [("C1", 180)]
    assert verify(turned, rules).constraints[0]["measured"] < 2.0
    kept, _ = orient(b, rules, only={"C1"})
    assert verify(kept, rules).constraints[0]["measured"] >= 2.5


def _f58_board(n, pitch=0.4):
    """U1 at (20, 20) with `n` supplies of its own on its left, `pitch` mm apart, and a 100 nF 0402 for each in a pile."""
    ys = [20 + (i - (n - 1) / 2) * pitch for i in range(n)]
    u1 = Footprint("U1", "IC", "QFN", 20, 20, 0.0, "F",
                   [_pin(str(i + 1), f"V{i + 1}", 17.6, y, "power_in", 0.8, 0.2) for i, y in enumerate(ys)]
                   + [_pin("20", "GND", 22.4, 20.0, "power_in", 0.8, 0.2),
                      _pin("21", "IO", 22.4, 20.4, "bidirectional", 0.8, 0.2)], box(17.0, 17.0, 23.0, 23.0))
    caps = [_small(f"C{i + 1}", "100n", (f"V{i + 1}", "GND"), 0.48, (0.56, 0.62), (0.91, 0.46), (30, 30 + 2 * i, 0))
            for i in range(n)]
    return Board("x", "", [u1, *caps], box(0, 0, 40, 40))


@pytest.mark.parametrize("n, most", [(3, 0.6), (4, 0.8)])
def test_f58_parts_whose_rules_compete_are_placed_at_once(n, most, monkeypatch):
    """F58 (a private board: four capacitors and the inductor of a radio SoC, tied by "near" rules to five pins 0.4 mm
    apart: two rules broken by 0.15 and 0.27 mm, and no single move fixed one without breaking another). One at a time,
    the first ones take the front of their neighbours' pins; searched together, they all fit."""
    from kicad_placement import together
    from kicad_placement.place import place
    rules = {"constraints": [{"type": "near", "a": f"C{i + 1}:1", "b": f"U1:{i + 1}", "max": most} for i in range(n)]}
    with monkeypatch.context() as m:
        m.setattr(together, "place_together", lambda board, result, *rest: result)
        alone, _, _ = place(_f58_board(n), rules)
    assert verify(alone, rules).summary()["constraints_broken"] >= 1                         # as it was
    done, placed, no_room = place(_f58_board(n), rules)
    s = verify(done, rules).summary()
    assert no_room == [] and (s["constraints_broken"], s["overlaps"], s["decoupling_blocked"]) == (0, 0, 0)
    assert all(d["pin_route"] <= most + 0.1 for d in verify(done, rules).decoupling)         # and with a way to each pin
    told = {c.ref: c for c in placed}
    hs = done.by_ref()
    assert any("placed together with" in c.reason for c in placed)
    assert all((round(hs[r].x, 3), round(hs[r].y, 3), hs[r].angle) == (c.x, c.y, c.angle) for r, c in told.items())


def test_f58_what_no_way_improves_stays():
    """F58: a rule nothing can meet (the pad of C1 on that of its pin) moves nobody else out of theirs."""
    from kicad_placement.place import place
    rules = {"constraints": [{"type": "near", "a": "C1:1", "b": "U1:1", "max": 0.0},
                             {"type": "near", "a": "C2:1", "b": "U1:2", "max": 1.0}]}
    done, _, no_room = place(_f58_board(2), rules)
    rep = verify(done, rules)
    assert no_room == [] and rep.summary()["overlaps"] == 0 and rep.summary()["decoupling_blocked"] == 0
    assert [c["a"] for c in rep.constraints if c["excess"] > 1e-3] == ["C1:1"]


def _f59_board(caps=((30, 30, 0), (30, 32, 0), (30, 34, 0))):
    """U1 at (20, 20), on its left (pitch 0.4) 1 S1, 2 VB, 3 S2, 4 S3, 5 VA, 6 VC; R1-R3, fixed, take the signals S1-S3 to
    the left; R10, of other nets, is in the way of the last pins; C1-C3 are the capacitors of VB, VA and VC."""
    left = [("S1", "bidirectional"), ("VB", "power_in"), ("S2", "bidirectional"), ("S3", "bidirectional"),
            ("VA", "power_in"), ("VC", "power_in")]
    u1 = Footprint("U1", "IC", "QFN", 20, 20, 0.0, "F",
                   [_pin(str(i + 1), net, 17.6, 19 + 0.4 * i, kind, 0.8, 0.2) for i, (net, kind) in enumerate(left)]
                   + [_pin("20", "GND", 22.4, 20.0, "power_in", 0.8, 0.2),
                      _pin("21", "IO", 22.4, 20.4, "bidirectional", 0.8, 0.2)], box(17.0, 17.0, 23.0, 23.0))
    parts = [("R1", "10k", ("S1", "X0"), (14.5, 18.4, 180.0)), ("R2", "10k", ("S2", "X1"), (13.1, 20.1, 180.0)),
             ("R3", "10k", ("S3", "X2"), (13.2, 21.5, 180.0)), ("R10", "10k", ("Y0", "Z0"), (16.0, 22.5, 90.0)),
             *((f"C{i + 1}", "100n", (net, "GND"), at) for i, (net, at) in enumerate(zip(("VB", "VA", "VC"), caps)))]
    return Board("x", "", [u1, *(_small(ref, value, nets, 0.48, (0.56, 0.62), (0.91, 0.46), at)
                                 for ref, value, nets, at in parts)], box(0, 0, 40, 40))


def test_f59_tracks_that_do_not_fit_side_by_side():
    """F59 (a private board: the switch node, the output and the supply of a radio SoC's DC/DC, through 0.65 mm between
    the ground pad of a capacitor and a pin; each had a route of its own, and nothing said that they did not fit)."""
    from kicad_placement.local_routing import Raster, length, path
    from kicad_placement.passes import fits, room
    assert [fits(mm) for mm in (0.1, 0.44, 0.45, 0.65, 0.75, 1.03, 1.05)] == [0, 0, 1, 1, 2, 2, 3]
    assert all(fits(room(n)) == n for n in range(1, 6))
    # S2 and S3 both go between C1 and C2, 0.61 mm apart: one of them has to go round
    rep = verify(_f59_board(((16.5, 18.5, 90.0), (15.5, 20.5, 90.0), (17.75, 23.5, 0.0))))
    assert rep.summary()["tight_passes"] == 1 and rep.summary()["decoupling_blocked"] == 0
    tight = rep.passes[0]
    assert (tight["ic"], tight["track"], tight["mm"], tight["fits"]) == ("U1", "U1:4 → R3:1", 0.61, 1)
    assert set(tight["between"]) == {"C1:1", "C2:2"} and tight["with"] == ["U1:3 → R2:1"] and tight["detour"] > 1.5
    # with C2 0.3 mm farther, both fit
    assert verify(_f59_board(((16.5, 18.5, 90.0), (15.5, 20.8, 90.0), (17.75, 23.5, 0.0)))).passes == []
    # the way `path` returns is as long as `length` says, and goes from one pad to the other
    board = _f59_board()
    hs, v = board.by_ref(), Raster(board).window(10, 15, 20, 25)
    a, b = hs["U1"].pads[3].polygon(), hs["R3"].pads[0].polygon()
    mm, way = path(v, v.blocked("S3"), a, b)
    assert mm == length(v, v.blocked("S3"), a, b)
    assert all(math.dist(p, q) < 0.08 for p, q in zip(way, way[1:]))
    assert b.distance(Point(way[0])) < 0.05 and a.distance(Point(way[-1])) < 0.05


def test_f60_a_part_lifted_and_put_back_leaves_the_raster_as_it_was():
    """F60: lifting a part freed a cell or two beyond its copper, and only what touched its copper was painted again: the
    edge of a neighbour was lost each time (a private board: 71 cells after measuring its capacitors once, and a track
    went through where it does not fit)."""
    from kicad_placement.local_routing import Raster
    board = read_board(BY)
    raster = Raster(board)
    fresh = raster.lab.copy()
    for h in board.footprints:
        raster.lift(h)
        raster.put(h)
        assert (raster.lab == fresh).all(), h.ref


def test_f59_the_placer_leaves_the_pass_wide_enough(monkeypatch):
    """F59: placed one at a time, C1 and C2 leave 0.61 mm for the tracks of the two pins between theirs; no rule is broken
    and nothing is blocked, so nothing looked at it again."""
    from kicad_placement import together
    from kicad_placement.place import place
    caps = ["C1", "C2", "C3"]
    with monkeypatch.context() as m:
        m.setattr(together, "tight_passes", lambda *a, **k: [])
        m.setattr(together, "LAID_GROUPS", 0)                                                # (F62 opens it too)
        m.setattr(together._Group, "left_out", lambda *a: 0)
        before, _, _ = place(_f59_board(), {}, movable=caps)
    assert verify(before).summary()["tight_passes"] == 1                                    # as it was
    done, placed, no_room = place(_f59_board(), {}, movable=caps)
    s = verify(done).summary()
    assert no_room == [] and s["tight_passes"] == 0
    assert (s["overlaps"], s["decoupling_blocked"], s["fanout_crossings"]) == (0, 0, 0)
    assert any("U1:4–R3:1 did not fit between" in c.reason for c in placed)


def _f61_board(at=((30, 28, 0), (30, 30, 0), (30, 32, 0))):
    """U1 at (20, 20), on its left (pitch 0.4) 1 S1, 2 S2, 3 V1; R1 and R2, in series with the signals, and C1, the
    capacitor of V1; W1, fixed and of other nets, below the pins, where C1 would have gone round."""
    u1 = Footprint("U1", "IC", "QFN", 20, 20, 0.0, "F",
                   [_pin("1", "S1", 17.6, 19.6, "bidirectional", 0.8, 0.2),
                    _pin("2", "S2", 17.6, 20.0, "bidirectional", 0.8, 0.2),
                    _pin("3", "V1", 17.6, 20.4, "power_in", 0.8, 0.2),
                    _pin("20", "GND", 22.4, 20.0, "power_in", 0.8, 0.2),
                    _pin("21", "IO", 22.4, 20.4, "bidirectional", 0.8, 0.2)], box(17.0, 17.0, 23.0, 23.0))
    parts = [_small(ref, value, nets, 0.48, (0.56, 0.62), (0.91, 0.46), xy) for ref, value, nets, xy in zip(
        ("C1", "R1", "R2"), ("100n", "33", "33"), (("V1", "GND"), ("S1", "X1"), ("S2", "X2")), at)]
    wall = _small("W1", "0", ("Y0", "Z0"), 0.48, (0.56, 1.2), (0.86, 0.7), (15.5, 22.3, 0.0))
    return Board("x", "", [u1, *parts, wall], box(0, 0, 40, 40))


F61_RULES = {"anchors": ["W1"], "constraints": [{"type": "near", "a": "R1:1", "b": "U1:1", "max": 1.2},
                                                {"type": "near", "a": "R2:1", "b": "U1:2", "max": 1.2},
                                                {"type": "near", "a": "C1:1", "b": "U1:3", "max": 2.0}]}


def test_f61_a_near_met_with_its_track_going_round(monkeypatch):
    """F61 (a private board: a decoupling capacitor and the series resistors of a radio's SPI, tied to pins next to each
    other; the capacitor ended up 2 mm from its pin, as its rule asked, behind another part: 6 mm of track, or none).
    No rule was broken, so nothing looked at it again."""
    from kicad_placement import together
    from kicad_placement.place import place

    def c1(done):
        rep = verify(done, F61_RULES)
        s = rep.summary()
        assert (s["constraints_broken"], s["overlaps"], s["decoupling_blocked"]) == (0, 0, 0)
        hs = done.by_ref()
        return (next(d["pin_route"] for d in rep.decoupling if d["ref"] == "C1"),
                hs["C1"].pads[0].polygon().distance(hs["U1"].pads[2].polygon()))
    with monkeypatch.context() as m:
        m.setattr(together, "_round_about", lambda *a: [])
        before, _, _ = place(_f61_board(), F61_RULES)
    mm, straight = c1(before)
    assert straight <= 2.0 and mm > straight + together.DETOUR                               # as it was
    done, placed, no_room = place(_f61_board(), F61_RULES)
    mm, straight = c1(done)
    assert no_room == [] and mm <= 1.0
    assert any("C1 was near U1:3 but its track had to go round" in c.reason for c in placed)


def test_f61_the_wide_group_reaches_those_that_compete_with_its_parts():
    """F61: five parts were not enough on that board, where six resistors and a capacitor share a row of pins; the wide
    group follows the pins of the row, up to GROUP_WIDE. With no rule broken, only a track that goes round forms one."""
    from kicad_placement.local_routing import Raster
    from kicad_placement.place import _constraints_of
    from kicad_placement.together import GROUP_MAX, GROUP_WIDE, _group
    n = 10
    rules = {"constraints": [{"type": "near", "a": f"C{i + 1}:1", "b": f"U1:{i + 1}", "max": 60} for i in range(n)]}
    movable = {f"C{i + 1}" for i in range(n)}
    nears = {ref: [r for r in _constraints_of(ref, rules) if r[0] == "near"] for ref in movable}
    pin = (16.0, 18.2, 180.0)                                  # in front of U1:1, and farther, behind C2-C5
    behind = {"C1": (12.5, 18.2, 180.0), **{f"C{i + 2}": (16.0, 15.4 + 1.9 * i, 90.0) for i in range(4)}}
    pile = _f58_board(n)
    board = replace(pile, footprints=[h.move_to(*behind.get(h.ref, (h.x, h.y, h.angle))) for h in pile.footprints])
    raster = Raster(board)
    small, _, why = _group(board, "C1", movable, nears, nears["C1"], raster)
    assert small == [f"C{i + 1}" for i in range(GROUP_MAX)] and "C1 was near U1:1 but its track had to go round" in why
    assert _group(board, "C1", movable, nears, nears["C1"], raster, GROUP_WIDE)[0] == [f"C{i + 1}" for i in range(GROUP_WIDE)]
    assert _group(board, "C1", movable, nears, nears["C1"]) is None                          # it breaks no rule
    back = replace(board, footprints=[replace(h, pads=[replace(p, layers=("B.Cu",)) for p in h.pads])
                                      if h.ref in ("C1", "U1") else h for h in board.footprints])
    assert _group(back, "C1", movable, nears, nears["C1"], Raster(back)) is None             # the raster is of the front
    done = replace(pile, footprints=[h.move_to(*pin) if h.ref == "C1" else h for h in pile.footprints])
    assert _group(done, "C1", movable, nears, nears["C1"], Raster(done)) is None             # nor goes round anything


def test_f61_distances_to_everywhere_are_those_of_one_track():
    """F61: the map of distances from a pin says the same as the route measured to each pad."""
    from kicad_placement.local_routing import Raster, distances, length
    board = _f61_board(((15.2, 18.9, 90.0), (16.5, 18.7, 90.0), (16.0, 20.3, 180.0)))
    hs, v = board.by_ref(), Raster(board).window(10, 13, 25, 26)
    for pin, ref in ((0, "R1"), (1, "R2"), (2, "C1")):
        a, b = hs["U1"].pads[pin], hs[ref].pads[0]
        blocked = v.blocked(a.net)
        mm = distances(v, blocked, a.polygon())[v.mask(b.polygon())].min()
        assert mm == pytest.approx(length(v, blocked, a.polygon(), b.polygon()))
    assert mm > 3.0                                                                          # C1's goes round R2


def _f62_board(at=((30, 26, 0), (30, 28, 0), (30, 30, 0), (30, 32, 0), (30, 34, 0))):
    """U1 at (20, 20), on its left (pitch 0.5) 1 V1, 2 S2, 3 S3, 4 V4, 5 S5; J1, a connector 3.3 mm in front of them, with
    the signals S2, S3 and S5 past R2, R3 and R5; C1 and C4 are the capacitors of V1 and V4."""
    left = [("V1", "power_in"), ("S2", "bidirectional"), ("S3", "bidirectional"), ("V4", "power_in"), ("S5", "bidirectional")]
    u1 = Footprint("U1", "IC", "QFN", 20, 20, 0.0, "F",
                   [_pin(str(i + 1), net, 17.6, 19 + 0.5 * i, kind, 0.8, 0.2) for i, (net, kind) in enumerate(left)]
                   + [_pin("20", "GND", 22.4, 20.0, "power_in", 0.8, 0.2),
                      _pin("21", "IO", 22.4, 20.4, "bidirectional", 0.8, 0.2)], box(17.0, 17.0, 23.0, 23.0))
    j1 = Footprint("J1", "CONN", "", 13.5, 20, 0.0, "F",
                   [_pin(str(i + 1), net, 13.5, 19.5 + 0.5 * i, "passive", 0.8, 0.3) for i, net in enumerate(("X2", "X3", "X5"))]
                   + [_pin("9", "GND", 13.5, 24.0, "passive", 0.8, 0.3)], box(12.9, 17.0, 14.1, 24.5))
    parts = [("C1", "100n", ("V1", "GND")), ("R2", "33", ("S2", "X2")), ("R3", "33", ("S3", "X3")),
             ("C4", "100n", ("V4", "GND")), ("R5", "33", ("S5", "X5"))]
    return Board("x", "", [u1, j1, *(_small(ref, value, nets, 0.48, (0.56, 0.62), (0.91, 0.46), xy)
                                     for (ref, value, nets), xy in zip(parts, at))], box(0, 0, 40, 40))


F62_RULES = {"anchors": ["J1"], "constraints": [{"type": "near", "a": "C1:1", "b": "U1:1", "max": 2.0},
                                                {"type": "near", "a": "R2:1", "b": "U1:2", "max": 1.5},
                                                {"type": "near", "a": "C4:1", "b": "U1:4", "max": 1.0},
                                                {"type": "near", "a": "R5:1", "b": "U1:5", "max": 3.0}]}
F62_BEFORE = ((16.5, 18.25, 90), (15.1, 19.2, 180), (12.25, 20.25, 90), (16.5, 21.3, 270), (15.1, 21.8, 180))
F62_AFTER = ((16.525, 18.475, 90), (15.15, 19.175, 180), (15.15, 20.1, 180), (16.525, 21.025, 270), (15.15, 21.025, 180))


def test_f62_tracks_that_each_have_a_way_but_not_all_of_them():
    """F62 (a private board: seven parts in front of a radio; every track but one had a route of its own, and three could
    not be laid once the others were there)."""
    from kicad_placement.joint import CUT, LONGER, NECK, lay, links
    tied = [(("C1", "1"), ("U1", "1")), (("C4", "1"), ("U1", "4"))]
    before = verify(_f62_board(F62_BEFORE), F62_RULES)
    assert before.summary()["tracks_left_out"] == 1 and before.summary()["tight_passes"] == 0        # nothing else saw it
    out, = before.left_out
    assert out["track"] == "U1:3 → R3:1" and 4.0 < out["mm"] < 6.0 and set(out["with"]) == {"U1:4 → C4:1", "J1:3 → R5:2"}
    assert verify(_f62_board(F62_AFTER), F62_RULES).left_out == []
    for at in (F62_BEFORE, F62_AFTER):                         # what it lays keeps every clearance
        board = _f62_board(at)
        todo = lay(board, links(board, {}, tied))
        assert len(todo) == 8 and all(q.alone is not None for q in todo)
        done = [q for q in todo if q.mm is not None]
        assert all(q.mm <= q.alone + LONGER + 1e-9 for q in done)
        lines = [(q, LineString(q.line)) for q in done]
        for i, (q, g) in enumerate(lines):
            assert g.distance(q.a[1].polygon()) < 0.03 and g.distance(q.b[1].polygon()) < 0.03
            assert all(g.distance(p.polygon()) >= 0.2 + NECK / 2 - CUT for h in board.footprints for p in h.pads
                       if p.net != q.net)
            assert all(g.distance(o) >= 0.2 + NECK - 2 * CUT for r, o in lines[i + 1:] if r.net != q.net)


def test_f62_the_placer_makes_room_for_all_the_tracks(monkeypatch):
    """F62: R3, the only one without a rule, was placed last and went behind the connector: its track to the pin had to
    go past those of C4 and R5, that left no room for it. Placed at once, the three resistors make a row."""
    from kicad_placement import together
    from kicad_placement.place import place
    with monkeypatch.context() as m:
        m.setattr(together, "LAID_GROUPS", 0)
        m.setattr(together._Group, "left_out", lambda *a: 0)
        before, _, _ = place(_f62_board(), F62_RULES)
    assert verify(before, F62_RULES).summary()["tracks_left_out"] == 1                       # as it was
    done, placed, no_room = place(_f62_board(), F62_RULES)
    s = verify(done, F62_RULES).summary()
    assert no_room == [] and s["tracks_left_out"] == 0
    assert (s["constraints_broken"], s["overlaps"], s["decoupling_blocked"], s["fanout_crossings"], s["tight_passes"]) == (0,) * 5
    assert any("U1:3–R3:1 did not fit with the tracks beside it" in c.reason for c in placed)


def test_f62_a_pass_one_cell_wide_at_45_degrees():
    """F62: the wavefront gave up after one step that reached nothing new; along a diagonal one cell wide every other
    step, the cross, is like that, and the tracks that needed it had "no route"."""
    from kicad_placement.joint import _Area
    from kicad_placement.local_routing import STEP, distances, length, path
    v, n = _Area((0.0, 0.0, 1.0, 1.0), STEP), 15
    blocked = np.ones((v.ny, v.nx), dtype=bool)
    blocked[range(2, 2 + n), range(2, 2 + n)] = False
    a, b = (box((k + 0.1) * STEP, (k + 0.1) * STEP, (k + 0.9) * STEP, (k + 0.9) * STEP) for k in (2, 1 + n))
    mm = length(v, blocked, a, b)
    assert mm == pytest.approx((2 * (n - 1) - 1) * STEP) == distances(v, blocked, a)[1 + n, 1 + n]
    far, way = path(v, blocked, a, b)
    assert far == mm and len(way) == n and all(x == pytest.approx(y) for x, y in way)
    blocked[8, 8] = True                                       # shut, it has none
    assert length(v, blocked, a, b) is None and path(v, blocked, a, b) is None


# ------------------------------------------------------------------ F63

@missing_by
def test_f63_accepting_loose_tracks_does_not_accept_a_board_that_changed():
    """F63 (issue #1): on a routed board `apply` always needs forcing, and the same `--force` also accepted parts moved
    by hand: C20, 1 mm away in KiCad, went back to where the file has it inside the commit, and the report did not tell
    it from the parts the proposal moves. Q4 (an anchor, not in the proposal) stayed where it was."""
    board = read_board(BY)
    h = board.by_ref()
    res, _ = actions.place(BY, actions.read_rules(RULES_BY), conservative=True)
    moves = read_moves(res)
    changed = {m.ref for m in moves if m.ref not in res["unchanged"]}
    assert "C20" in res["unchanged"] and "Q4" not in {m.ref for m in moves}
    by_hand = {r: (h[r].x + 1, h[r].y, h[r].angle) for r in ("C20", "Q4")}

    rep = apply(board, moves, _kicad(board, by_hand))                   # `_kicad` fails if anything is applied
    assert rep.refused == ["mismatched", "routed"] and not rep.ok
    rep = apply(board, moves, _kicad(board, by_hand), force_routed=True)
    assert rep.refused == ["mismatched"] and [x.split(":")[0] for x in rep.mismatched] == ["C20", "Q4"] and not rep.ok
    rep = apply(board, moves, _kicad(board, by_hand), force_mismatched=True)
    assert rep.refused == ["routed"] and {x.split(":")[0] for x in rep.routed} == changed and not rep.ok

    kboard = _kicad_that_applies(board, by_hand)
    rep = apply(board, moves, kboard, force_routed=True, force_mismatched=True)
    assert rep.ok and rep.refused == [] and set(rep.applied) == changed | {"C20"} and len(kboard.commits) == 1
    c20 = h["C20"]
    assert rep.moved_back == [f"C20: from ({c20.x + 1:.3f}, {c20.y:.3f}) {c20.angle:g}° "
                              f"to ({c20.x:.3f}, {c20.y:.3f}) {c20.angle:g}°"]
    assert kboard.where("C20") == pytest.approx((c20.x, c20.y, c20.angle))
    assert kboard.where("Q4") == pytest.approx(by_hand["Q4"])

    # a board that is as the file says: accepting the tracks is enough, and nothing goes back
    rep = apply(board, moves, _kicad_that_applies(board), force_routed=True)
    assert rep.ok and set(rep.applied) == changed and rep.moved_back == []


@missing_by
def test_f63_a_rotation_also_puts_back_a_part_moved_by_hand():
    """`orient` gives only the angle, so a part moved by hand goes back to its position in the file, turned."""
    board = read_board(BY)
    c20 = board.by_ref()["C20"]
    turned = (c20.angle + 180) % 360
    kboard = _kicad_that_applies(board, {"C20": (c20.x + 1, c20.y, c20.angle)})
    rep = apply(board, [Move("C20", turned)], kboard, force_routed=True, force_mismatched=True)
    assert rep.ok and rep.applied == ["C20"] and [x.split(":")[0] for x in rep.moved_back] == ["C20"]
    assert kboard.where("C20") == pytest.approx((c20.x, c20.y, turned))


@missing_by
def test_f63_nothing_left_to_apply_is_not_a_refusal():
    """The mismatch was accepted and the proposal is already in KiCad: no commit, but nothing was refused either."""
    board = read_board(BY)
    h = board.by_ref()
    c8 = h["C8"]
    kboard = _kicad_that_applies(board, {r: (h[r].x + 1, h[r].y, h[r].angle) for r in ("C8", "Q4")})
    rep = apply(board, [Move("C8", c8.angle, c8.x + 1, c8.y)], kboard, force_routed=True, force_mismatched=True)
    assert rep.ok and rep.unchanged == ["C8"] and not rep.commit and kboard.commits == []


def test_f63_the_command_line_names_the_option_that_is_missing(tmp_path, capsys):
    from kicad_placement import cli
    from kicad_placement.apply import Report as Applied
    proposal = tmp_path / "place.json"
    proposal.write_text('{"placed": []}', encoding="utf-8")
    for refused, options in ((["routed"], "--force-routed"), (["mismatched"], "--force-mismatched"),
                             (["mismatched", "routed"], "--force-mismatched --force-routed")):
        cli._applied(Applied(refused=refused), proposal)
        assert f"refused, nothing applied ({options} to apply anyway); NOT ok" in capsys.readouterr().out
    # the old option accepted both things at once: now it is an error, and says which ones there are
    with pytest.raises(SystemExit) as e:
        cli.main(["apply", "b.kicad_pcb", str(proposal), "--force"])
    err = capsys.readouterr().err
    assert e.value.code == 2 and "--force-routed" in err and "--force-mismatched" in err


# ------------------------------------------------------------------ F64

def _f64_part(ref, x, y, pads, cy, value=""):            # pads: (number, dx, dy, net, width, height)
    return Footprint(ref, value, "", x, y, 0.0, "F", [_pad(n, x + dx, y + dy, net, w=w, h=h) for n, dx, dy, net, w, h in pads],
                     box(x - cy[0], y - cy[1], x + cy[0], y + cy[1]))


def _f64_r(ref, x, y, a, b, value=""):
    return _f64_part(ref, x, y, [("1", -.48, 0, a, .56, .62), ("2", .48, 0, b, .56, .62)], (.93, .47), value)


def _f64_board(extra=(), **at):
    """The board of issue #2: two pairs on neighbouring pins of an IC, each line with its resistor to a connector."""
    def connector(ref, x, p, n):
        return _f64_part(ref, x, -14, [("1", -.5, 0, p, .6, 1), ("2", .5, 0, n, .6, 1), ("3", 2.5, 0, "GND", 1, 1)], (3.2, 1))
    u1 = _f64_part("U1", 0, 0, [(str(i + 1), -.75 + .5 * i, -3, n, .28, .8) for i, n in enumerate(("A_P", "A_N", "B_P", "B_N"))]
                   + [("9", 0, 1, "GND", 3, 3)], (3.5, 3.6))
    rs = {"R1": (-4, 8, "A_P", "JA_P"), "R2": (-7, 8, "A_N", "JA_N"), "R3": (4, 8, "B_P", "JB_P"), "R4": (7, 8, "B_N", "JB_N")}
    return Board("x", "", [u1, connector("J1", -5, "JA_P", "JA_N"), connector("J2", 5, "JB_P", "JB_N"),
                           *(_f64_r(r, *at.get(r, v[:2]), *v[2:]) for r, v in rs.items()), *extra], box(-12, -16, 12, 12))


def _f64_apart(board, a, b):
    """(how much further along one is than the other, how far apart their centres are across) or None: another turn."""
    h, m = (board.by_ref()[r] for r in (a, b))
    if (h.angle - m.angle) % 360:
        return None
    dx, dy = m.x - h.x, m.y - h.y
    along, across = (dx, dy) if h.angle % 180 == 0 else (dy, dx)
    return round(abs(along), 3), round(abs(across), 3)


def test_f64_the_series_parts_of_a_pair_go_side_by_side(monkeypatch):
    """F64 (issue #2): the two resistors of a pair, placed one at a time, ended up 3.3 mm apart and one behind the other."""
    from kicad_placement import place as P
    with monkeypatch.context() as m:
        m.setattr(P, "find_pairs", lambda board: [])
        before, _, _ = P.place(_f64_board())
    assert verify(before).summary()["pairs_apart"] == 2                       # as it was: R1 and R2, 0.25 mm off level
    assert _f64_apart(before, "R3", "R4")[0] > 3.0
    assert any("R3 and R4" in x and "not side by side" in x for x in actions.problems(verify(before)))
    done, placed, no_room = P.place(_f64_board())
    assert no_room == [] and sorted(c.ref for c in placed) == ["R1", "R2", "R3", "R4"]
    assert _f64_apart(done, "R1", "R2") == _f64_apart(done, "R3", "R4") == (0.0, 1.0)         # their courtyards: 0.94
    s = verify(done).summary()
    assert (s["pairs_apart"], s["overlaps"], s["fanout_crossings"], s["tracks_left_out"]) == (0,) * 4
    hs = done.by_ref()
    assert hs["R1"].x < hs["R2"].x < hs["R3"].x < hs["R4"].x                                   # in the order of the pins
    assert all(len(h.pads) == (5 if r == "U1" else 3 if r[0] == "J" else 2) and not h.twins for r, h in hs.items())
    row = next(c for c in placed if c.ref == "R4")
    assert row.reason.startswith("side by side with R3") and (row.x, row.y, row.angle) == (hs["R4"].x, hs["R4"].y, hs["R4"].angle)
    assert row.cost["after"] < row.cost["before"]


def test_f64_the_names_of_the_two_lines():
    from kicad_placement.pairs import complements
    for a, b in (("/USB_P", "/USB_N"), ("/D+", "/D-"), ("TX0_P_1", "TX0_N_1"), ("/USB_DP", "/USB_DM"), ("CLKP", "CLKN"),
                 ("Net-(U1-USB_DP)", "Net-(U1-USB_DN)"), ("Net-(J1-D+)", "Net-(J1-D-)"), ("sense_p", "sense_n")):
        assert b in complements(a) and a in complements(b), (a, b)
    # the inputs of an op amp, a ball and a port of an IC, and nothing that ends like a pair
    for a in ("Net-(U2A-+)", "Net-(U2A--)", "Net-(U1-PadP1)", "/PP12", "/SDA", "/P", "/LED_R"):
        assert complements(a) == [], a


def test_f64_what_is_not_a_pair():
    from kicad_placement.pairs import find

    def pairs(*parts):
        ends = [_f64_part("U1", 0, 0, [(str(i), i, 0, n, .5, .5) for i, n in enumerate(("D_P", "D_N", "VCM", "A", "B"))], (6, 1)),
                _f64_part("J1", 0, 9, [("1", 0, 9, "X", 1, 1), ("2", 2, 9, "Y", 1, 1), ("3", 4, 9, "D_P", 1, 1)], (6, 1))]
        return [(x.a, x.b) for x in find(Board("x", "", ends + list(parts), None))]
    r1, r2 = _f64_r("R1", 0, 4, "D_P", "X", "22"), _f64_r("R2", 0, 6, "Y", "D_N", "22")
    assert pairs(r1, r2) == [("R1", "R2")]                                    # whatever its pads, and nets with no name
    assert pairs(r1, replace(r2, value="33")) == pairs(r1, replace(r2, side="B")) == []
    assert pairs(r1, r2, _f64_r("R3", 3, 4, "D_N", "Y", "22")) == []          # which of the two?
    assert pairs(_f64_r("R1", 0, 4, "D_P", "D_N"), _f64_r("R2", 0, 6, "D_N", "D_P")) == []              # across the pair
    assert pairs(_f64_r("R1", 0, 4, "D_P", "VCM"), _f64_r("R2", 0, 6, "D_N", "VCM")) == []              # its termination
    assert pairs(_f64_r("R1", 0, 4, "D_P", "GND"), _f64_r("R2", 0, 6, "D_N", "GND")) == []
    # a resistor and a capacitor on each line, with nets nobody named between them
    assert pairs(_f64_r("R1", 0, 4, "D_P", "N1"), _f64_r("R2", 0, 6, "D_N", "N2"), _f64_r("C1", 3, 4, "N1", "X"),
                 _f64_r("C2", 3, 6, "N2", "Y")) == [("R1", "R2")]


def test_f64_beside_the_one_that_does_not_move():
    from kicad_placement.place import place
    at = {"R3": (3, -9), "R4": (7, 8)}
    done, placed, _ = place(_f64_board(**at), {"anchors": ["R3"]})
    hs = done.by_ref()
    assert (hs["R3"].x, hs["R3"].y) == (3, -9) and _f64_apart(done, "R3", "R4") == (0.0, 1.0)
    assert "does not move" in next(c for c in placed if c.ref == "R4").reason
    walls = [_f64_part(f"U{i}", 3, y, [("1", 0, 0, "GND", .5, .5)] * 3, (2, .9)) for i, y in ((8, -10.4), (9, -7.6))]
    done, _, no_room = place(_f64_board(walls, **at), {"anchors": ["R3"]})        # no room there: like any other part
    assert no_room == [] and verify(done).summary()["overlaps"] == 0 and verify(done).summary()["pairs_apart"] == 1


def test_f64_conservative_keeps_a_pair_together_and_leaves_one_that_is_apart():
    """F64: two filter resistors 1 mm off level on a finished board are not a reason to move anything there."""
    from kicad_placement.place import place

    def board(**at):
        b = _f64_board(R3=(3, -10), R4=(5, -7.5), **at)
        return replace(b, footprints=[h.move_to(h.x, h.y, 90.0) if h.ref[0] == "R" else h for h in b.footprints])
    b = board(R1=(-4.2, -10.3), R2=(-2.87, -10.3))
    assert [(x["a"], x["b"], x["along"]) for x in verify(b).pairs] == [("R3", "R4", 2.5)]
    done, placed, _ = place(b, conservative=True)
    was, hs = b.by_ref(), done.by_ref()
    assert all((hs[r].x, hs[r].y, hs[r].angle) == (was[r].x, was[r].y, was[r].angle) for r in ("R1", "R2", "R3", "R4"))
    b = board(R1=(-4.2, -12.6), R2=(-2.87, -12.6))                          # on the connector: they leave it together
    assert {x["a"] for x in verify(b).overlaps} | {x["b"] for x in verify(b).overlaps} == {"R1", "R2", "J1"}
    done, placed, _ = place(b, conservative=True)
    assert verify(done).overlaps == [] and _f64_apart(done, "R1", "R2") == (0.0, 1.33)
    assert "side by side with R2" in next(c.reason for c in placed if c.ref == "R1")


def test_f64_the_rules_of_each_part_of_a_pair():
    from kicad_placement.place import place

    def measured(done, rules):
        return [c["excess"] for c in verify(done, rules).constraints]
    near = {"constraints": [{"type": "near", "a": "R4:1", "b": "U1:4", "max": 2.0}, {"type": "near", "a": "J2", "b": "R3", "max": 9.0},
                            {"type": "near", "a": "R3", "b": "R4", "max": 0.5},
                            {"type": "separate", "a": ["R4:2"], "b": ["U1"], "min": 2.0},
                            {"type": "zone", "refs": ["R2"], "rect": [-9, -12, -2, -5]}]}
    done, placed, _ = place(_f64_board(), near)
    assert measured(done, near) == [0.0] * 5 and verify(done).summary()["pairs_apart"] == 0
    assert any("mm from U1:4 (max 2)" in c.reason for c in placed) and not any("/" in c.reason for c in placed)
    # rules that ask for each one in its place: they rule
    away = {"constraints": [{"type": "near", "a": "R3", "b": "J1", "max": 0.3}, {"type": "near", "a": "R4", "b": "J2", "max": 0.3}]}
    done, _, no_room = place(_f64_board(), away)
    assert no_room == [] and measured(done, away) == [0.0, 0.0]
    assert verify(done, away).summary()["pairs_apart"] == 1


def test_f64_the_two_as_one_part():
    from kicad_placement.pairs import find, flipped, join, like, split
    board = _f64_board(R3=(4, 8), R4=(4.013, 9.4))
    hs, pair = board.by_ref(), find(board)[1]
    assert (pair.a, pair.b) == ("R3", "R4")
    kept = join(board, hs["R3"], hs["R4"], pair, keep=True)
    assert split(kept)[0] is hs["R3"] and split(kept)[1] is hs["R4"]                              # as they are, exactly
    one = join(board, hs["R3"], hs["R4"], pair)
    assert [p.number for p in one.pads] == ["R3/1", "R3/2", "R4/1", "R4/2"] and one.size == 2
    for angle in (0, 45, 90, 180, 270):
        c = one.move_to(1.25, -3.5, angle)
        for f in (c, flipped(c)):
            a, b = split(f)
            assert math.dist((a.x, a.y), (b.x, b.y)) == pytest.approx(1.0, abs=3e-6) and a.angle == b.angle == angle
            assert ((a.x + b.x) / 2, (a.y + b.y) / 2) == (pytest.approx(1.25), pytest.approx(-3.5))
            for p, q in zip(a.pads + b.pads, f.pads):
                assert math.dist((p.x, p.y), (q.x, q.y)) < 2e-6 and p.net == q.net
            assert f.courtyard.buffer(1e-3).contains(a.courtyard.union(b.courtyard))
        (a, b), (d, e) = split(c), split(flipped(c))
        assert math.dist((a.x, a.y), (e.x, e.y)) < 2e-6 and math.dist((b.x, b.y), (d.x, d.y)) < 2e-6
        assert like(c, flipped(one)).twins[0][1:] == flipped(c).twins[0][1:] and like(c, one) is c


def test_f64_the_routing_of_either_part_is_that_of_the_pair():
    """F64: with the tracks of its pair as an obstacle, a routed one was sent away from where the designer had it (the
    USB resistors of OpenAir Max)."""
    from kicad_placement.model import Track
    from kicad_placement.pairs import find, join, joined, separated
    board = _f64_board(R3=(4, 8), R4=(4, 9.4))
    board = replace(board, tracks=[Track(3.52, 8, 3.52, 5, .2, "F.Cu", "B_P"), Track(3.52, 9.4, 2, 9.4, .2, "F.Cu", "B_N"),
                                   Track(-9, -9, -8, -9, .2, "F.Cu", "JA_P")])
    hs, pair = board.by_ref(), find(board)[1]
    one = joined(board, {"R3": join(board, hs["R3"], hs["R4"], pair)})
    assert [set(t.owners) for t in one.tracks] == [{"R3"}, {"R3"}, set()]
    back = separated(one, board, [pair], board.footprints)
    assert [set(t.owners) for t in back.tracks] == [{"R3", "R4"}, {"R3", "R4"}, set()]
    assert [set(t.owners) for t in board.tracks] == [{"R3"}, {"R4"}, set()]


@missing_by
def test_f64_the_filters_of_the_thermocouples_of_by1515():
    """F64: 120 Ω on each line of the two thermocouples. The designer has them side by side; the placer left them 2.4 and
    2.5 mm apart, not level."""
    from kicad_placement.pairs import find
    from kicad_placement.place import place
    board = read_board(BY)
    assert [(x.a, x.b) for x in find(board)] == [("R17", "R18"), ("R19", "R20")] and verify(board).pairs == []
    done, _, _ = place(board, actions.read_rules(RULES_BY), {"R17", "R18", "R19", "R20"})
    assert verify(done).pairs == [] and _f64_apart(done, "R17", "R18")[0] == _f64_apart(done, "R19", "R20")[0] == 0.0


# ------------------------------------------------------------------ F65

def _f65_board(c8=(24.1, 20.2, 0), l1=(24.6, 21.4, 0), **others):
    """U1 at (20, 20), a chip with a converter; on its right, pitch 0.4, 21 VG, 22 SW, 23 VC and 24 VB between pins with
    nothing on them; L1 from SW to VC, and the capacitors C4 (VG), C5 (VC, at L1) and C8 (VB) in front of them."""
    right = [("N19", "no_connect"), ("N20", "no_connect"), ("VG", "power_in"), ("SW", "power_out"), ("VC", "power_in"),
             ("VB", "power_out"), ("N25", "no_connect"), ("N26", "no_connect")]
    u1 = Footprint("U1", "IC", "QFN", 20, 20, 0.0, "F",
                   [_pin(str(19 + i), net, 22.44, 22.6 - 0.4 * i, kind, 0.82, 0.2) for i, (net, kind) in enumerate(right)]
                   + [_pin("1", "GND", 17.56, 20.0, "power_in", 0.82, 0.2),
                      _pin("2", "IO", 17.56, 20.4, "bidirectional", 0.82, 0.2),
                      _pin("41", "GND", 20, 20, "power_in", 3.5, 3.5)], box(17.05, 17.05, 22.95, 22.95))

    def cap(ref, net, at):
        return _small(ref, "1uF", (net, "GND"), 0.48, (0.56, 0.62), (0.91, 0.46), at)
    return Board("x", "", [u1, _small("L1", "2.2uH", ("SW", "VC"), 0.785, (0.87, 0.95), (1.42, 0.73), l1),
                           cap("C8", "VB", c8), cap("C5", "VC", (25.5, 19.7, 90)), cap("C4", "VG", (23.45, 23.1, 270))],
                 box(0, 0, 40, 40), **{"clearances": {"Default": 0.15}, "via": 0.6, "min_via": 0.45} | others)


F65_RULES = {"constraints": [{"type": "near", "a": "C8:1", "b": "U1:24", "max": 1.0},
                             {"type": "near", "a": "C5:1", "b": "L1:2", "max": 0.5},
                             {"type": "near", "a": "C4:1", "b": "U1:21", "max": 1.0},
                             {"type": "near", "a": "L1:1", "b": "U1:22", "max": 1.0}]}


def test_f65_a_pin_with_no_room_for_its_track_nor_for_a_via():
    """F65 (a private board: the supply pin of a radio, between those of its inductor and of another capacitor; its track
    did not fit on the front, and by hand it was seen that a via did not either: the board had no solution)."""
    rep = verify(_f65_board())
    s = rep.summary()
    assert (s["tracks_left_out"], s["pads_shut_in"]) == (1, 1)
    assert (s["overlaps"], s["decoupling_blocked"], s["fanout_crossings"], s["tight_passes"]) == (0,) * 4     # nothing else saw it
    out, = rep.left_out
    assert out["track"] == "U1:23 → L1:2" and out["vias"]["U1:23"] is None and out["vias"]["L1:2"] is not None
    assert out["shut"] == {"U1:23": ["U1:24 → C8:1"]}
    assert [x for x in actions.problems(rep) if "shut in" in x] == [
        "U1:23 shut in: no room for a via, and its track to L1:2 does not fit on the front with U1:22 → L1:1 and "
        "U1:21 → C4:1 there"]
    assert verify(_f65_board(c8=(24.1, 20.15, 0))).left_out == []                  # 0.05 mm are enough


def test_f65_the_vias_keep_every_clearance():
    """F65: where it says that a via fits, it does: as far as it must be from the pads, on either side, and from the
    tracks laid, and out of the pads of its own net."""
    from kicad_placement.joint import CUT, NECK, REACH, VIA, lay, links
    tied = [(("C1", "1"), ("U1", "1")), (("C4", "1"), ("U1", "4"))]
    behind = Footprint("C9", "1u", "", 18.2, 19.9, 0.0, "B",
                       [Pad("1", "Z", 18.2, 19.9, 0.5, 0.5, 0.0, "rect", "smd", ("B.Cu",))], box(17.9, 19.6, 18.5, 20.2))
    free, taken = _f62_board(F62_BEFORE), _f62_board(F62_BEFORE)
    taken.footprints.append(behind)                            # on the back, where the first via would go
    places = []
    for board in (free, taken):
        todo = lay(board, links(board, {}, tied), vias=True)
        out, = [q for q in todo if q.mm is None]
        assert set(out.vias) == {"U1:3", "R3:1"} and out.shut == {}
        lines = [(q.net, LineString(q.line)) for q in todo if q.mm is not None]
        assert len(lines) == 7
        for (h, p), at in zip((out.a, out.b), out.vias.values()):
            at = Point(at)
            assert p.polygon().distance(at) <= REACH
            assert all(at.distance(x.polygon()) >= VIA / 2 + (0.2 if x.net != out.net else 0.0) - CUT
                       for f in board.footprints for x in f.pads)
            assert all(at.distance(g) >= VIA / 2 + 0.2 + NECK / 2 - 2 * CUT for net, g in lines if net != out.net)
        places.append(out.vias["U1:3"])
    assert Point(places[0]).distance(behind.pads[0].polygon()) < VIA / 2 + 0.2 <= \
        Point(places[1]).distance(behind.pads[0].polygon()) + CUT


def test_f65_what_forbids_a_via_and_what_needs_none():
    """F65: a keepout for vias shuts the pin in, one for parts does not; a through-hole pad needs no via, and a part still
    off the board is not shut in by anything."""
    def out(board):
        x, = [x for x in verify(board, F62_RULES).left_out if x["track"] == "U1:3 → R3:1"]
        return x
    for forbids, shut in (("vias",), {"U1:3": [], "R3:1": []}), (("footprints",), {}):
        board = _f62_board(F62_BEFORE)
        board.keepouts = [_keepout((0, 0, 40, 40), forbids=forbids)]
        assert out(board)["shut"] == shut
    board = _f62_board(F62_BEFORE)
    board.keepouts = [_keepout((0, 0, 40, 40), forbids=("vias",))]
    r3 = board.by_ref()["R3"]
    r3.pads[0] = replace(r3.pads[0], kind="thru_hole", layers=("*.Cu",))
    assert out(board)["vias"] == {"U1:3": None}
    board = _f62_board(F62_BEFORE)
    board.outline = box(14, 0, 40, 40)                         # R3 is at x = 12.25
    assert "R3:1" not in out(board)["vias"]


def test_f65_the_via_is_that_of_the_project(tmp_path):
    """F65: the diameter in the .kicad_pro, that of the Default class and the least allowed; the smaller of that and
    0.45 mm, that any fab makes, is what has to fit."""
    import json
    from kicad_placement.joint import CUT
    from kicad_placement.kicad_pcb import _sizes
    pro = tmp_path / "x.kicad_pro"
    assert _sizes(pro) == ((0.2, 0.0), (0.6, 0.0))                          # without it, KiCad's
    pro.write_text(json.dumps({"net_settings": {"classes": [{"name": "Fat", "via_diameter": 1.0},
                                                            {"name": "Default", "track_width": 0.15, "via_diameter": 0.5}]},
                               "board": {"design_settings": {"rules": {"min_via_diameter": 0.4}}}}), encoding="utf-8")
    assert _sizes(pro) == ((0.15, 0.0), (0.5, 0.4))
    gaps = []
    for least, mm in (0.0, 0.45), (0.45, 0.45), (1.2, 1.2):
        board = replace(_f62_board(F62_BEFORE), min_via=least)
        out, = verify(board, F62_RULES).left_out
        gaps.append(min(Point(out["vias"]["U1:3"]).distance(p.polygon()) for h in board.footprints for p in h.pads
                        if p.net != "S3"))
        assert gaps[-1] >= mm / 2 + 0.2 - CUT
    assert gaps[0] == gaps[1] < 1.2 / 2 + 0.2 - CUT


def test_f65_the_placer_leaves_a_way_out_of_each_pin(monkeypatch):
    """F65: C8 and L1, each as near its pin as it could, shut in the one between them. L1 alone was too near, and it did
    not move: a track that can take a via is no reason to move a converter's inductor (F62), but this one cannot. It
    gives way as little as it can: free to move, on a private board it went from 0.67 to 2.26 mm of its pin."""
    from kicad_placement import joint, together
    from kicad_placement.place import place
    movable = {"C8", "L1"}
    with monkeypatch.context() as m:                           # as it was: a track left out, and nothing about its via
        m.setattr(together, "lay", lambda *a, vias=False, **k: joint.lay(*a, **k))
        before, _, _ = place(_f65_board(), F65_RULES, movable)
    was = verify(before, F65_RULES).summary()
    assert was["pads_shut_in"] == 1
    done, placed, no_room = place(_f65_board(), F65_RULES, movable)
    s = verify(done, F65_RULES).summary()
    assert no_room == [] and (s["tracks_left_out"], s["pads_shut_in"]) == (0, 0)
    assert (s["constraints_broken"], s["overlaps"], s["decoupling_blocked"], s["fanout_crossings"], s["tight_passes"]) == (0,) * 5
    assert was["switch_node_mm"] < s["switch_node_mm"] <= was["switch_node_mm"] + together.GIVE
    assert all("U1:23–L1:2 did not fit with the tracks beside it, nor a via at U1:23" in c.reason for c in placed)


def test_f65_a_pad_whose_part_is_still_to_come():
    """F65: while the parts are placed one by one, the pins of those to come need a way out too; without looking at them,
    every combination kept had one shut in before its part came."""
    from kicad_placement.joint import Link, lay, links
    def shut(board):
        less = replace(board, footprints=[h for h in board.footprints if h.ref != "C5"])
        u1 = less.by_ref()["U1"]
        pin = Link("VC", (u1, next(p for p in u1.pads if p.number == "23")), None)
        todo = lay(less, [q for q in links(less, {"C8": "U1:24", "C4": "U1:21"}) if q.net != "VC"] + [pin], vias=True)
        assert pin.name == "U1:23" and pin.mm is None and all(q.mm is not None for q in todo if q is not pin)
        return set(pin.shut)
    assert shut(_f65_board()) == {"U1:23"} and shut(_f65_board(c8=(24.1, 19.8, 0))) == set()


@missing_by
@missing_ina
def test_f65_no_pin_is_shut_in_on_the_public_boards():
    """F65: both are routed, so every pad has a way out (41 boards were measured, 28 of them routed: none on those)."""
    for path in (BY, INA):
        assert verify(read_board(path)).summary()["pads_shut_in"] == 0


# ------------------------------------------------------------------ F66

F66_RULES = {"anchors": ["J1"], "constraints": [{"type": "near", "a": "C2:1", "b": "U1:2", "max": 1.5},
                                                {"type": "near", "a": "C3:1", "b": "U1:3", "max": 2.0},
                                                {"type": "near", "a": "R4:1", "b": "U1:4", "max": 3.0},
                                                {"type": "near", "a": "R5:1", "b": "U1:5", "max": 1.5}]}


def _f66_board():
    """U1, with a capacitor or a resistor on each of its pins 2 to 6, all of them placed but R5."""
    left = [("V1", "power_in"), ("V2", "power_in"), ("V3", "power_in"), ("S4", "bidirectional"), ("S5", "bidirectional"),
            ("S6", "bidirectional")]
    u1 = Footprint("U1", "IC", "QFN", 20, 20, 0.0, "F",
                   [_pin(str(i + 1), net, 17.6, 19 + 0.4 * i, kind, 0.8, 0.2) for i, (net, kind) in enumerate(left)]
                   + [_pin("20", "GND", 22.4, 20.0, "power_in", 0.8, 0.2),
                      _pin("21", "IO", 22.4, 20.4, "bidirectional", 0.8, 0.2)], box(17.0, 17.0, 23.0, 23.0))
    j1 = Footprint("J1", "CONN", "", 11.5, 20, 0.0, "F",
                   [_pin(str(i + 1), net, 11.5, 19.0 + i, "passive", 0.8, 0.3) for i, net in enumerate(("X4", "X5", "X6"))]
                   + [_pin("9", "GND", 11.5, 24.0, "passive", 0.8, 0.3)], box(10.9, 17.0, 12.1, 24.5))
    parts = [("C2", "100n", ("V2", "GND"), (15.5, 18.9, 90)), ("C3", "100n", ("V3", "GND"), (16.5, 22.1, 270)),
             ("R4", "33", ("S4", "X4"), (14.1, 19.6, 180)), ("R5", "33", ("S5", "X5"), (30, 30, 0)),
             ("R6", "33", ("S6", "X6"), (14.75, 22.5, 180))]
    return Board("x", "", [u1, j1, *(_small(ref, value, nets, 0.48, (0.56, 0.62), (0.91, 0.46), at)
                                     for ref, value, nets, at in parts)], box(0, 0, 40, 40))


def test_f66_a_part_a_little_aside_lets_a_track_through(monkeypatch):
    """F66 (one of 160 random boards): R5 went where it costs least, and its track did not fit beside that of R4. The
    search of F62 looks at the sites of a grid and placed nothing better; R5 0.05 mm aside is enough."""
    from kicad_placement import together
    from kicad_placement.place import place
    board, rules = _f66_board(), F66_RULES
    with monkeypatch.context() as m:
        m.setattr(together._Group, "nudges", lambda *a: ())
        before, _, _ = place(board, rules, {"R5"})
    done, _, no_room = place(board, rules, {"R5"})
    was, s = verify(before, rules).summary(), verify(done, rules).summary()
    assert no_room == [] and (was["tracks_left_out"], s["tracks_left_out"]) == (1, 0)
    assert all(s[k] == was[k] for k in ("constraints_broken", "overlaps", "decoupling_blocked", "fanout_crossings",
                                        "tight_passes", "pads_shut_in"))
    a, b = before.by_ref()["R5"], done.by_ref()["R5"]
    assert a.angle == b.angle and 0 < abs(a.x - b.x) + abs(a.y - b.y) <= max(together.NUDGE) + 1e-6


# ------------------------------------------------------------------ F67

def test_f67_rules_that_cannot_all_be_met_are_met_as_far_as_they_can(monkeypatch):
    """F67 (one of 160 random boards): five capacitors, each at 0.5 or 0.8 mm from its pin, the pins 0.4 mm apart. There is
    no room for that, and the group search looked for each part only where its rule can be met: it found no way, and left
    three rules broken as they were. Now each part may also go a little further, or stay where it is."""
    from kicad_placement import together
    from kicad_placement.place import place
    u1 = Footprint("U1", "IC", "QFN", 20, 20, 0.0, "F",
                   [_pin(str(i), f"V{i}", 17.6, 18.8 + 0.4 * i, "power_in", 0.8, 0.2) for i in range(1, 6)]
                   + [_pin("20", "GND", 22.4, 20.0, "power_in", 0.8, 0.2),
                      _pin("21", "IO", 22.4, 20.4, "bidirectional", 0.8, 0.2)], box(17.0, 17.0, 23.0, 23.0))
    m1 = Footprint("M1", "", "", 15.823, 16.978, 0.0, "F", [_pin("1", "M0", 15.823, 16.978, "passive", 0.904, 0.904)],
                   box(14.919, 16.075, 16.726, 17.882))
    parts = [_small(f"C{i}", "100n", (f"V{i}", "GND"), 0.48, (0.56, 0.62), (0.91, 0.46), (30, 24 + 2 * i, 0))
             for i in range(1, 6)]
    board = Board("x", "", [u1, m1, *parts], box(0, 0, 40, 40), clearances={"Default": 0.15})
    rules = {"constraints": [{"type": "near", "a": f"C{i}:1", "b": f"U1:{i}", "max": mm}
                             for i, mm in enumerate((0.8, 0.8, 0.5, 0.8, 0.5), 1)]}
    ways = together._Group.ways
    with monkeypatch.context() as m:
        m.setattr(together._Group, "ways", lambda self, around, laid, shut, stay, reads:
                  () if stay else ways(self, around, laid, shut, reads=reads))
        before, _, _ = place(board, rules)
    done, _, no_room = place(board, rules)
    was, s = verify(before, rules).summary(), verify(done, rules).summary()
    assert no_room == [] and (was["constraints_broken"], s["constraints_broken"]) == (3, 1)
    assert was["constraints_excess_mm"] > 1.5 and s["constraints_excess_mm"] < 0.7
    assert (s["tracks_left_out"], s["overlaps"], s["decoupling_blocked"], s["fanout_crossings"], s["tight_passes"]) == (0,) * 5


def test_f67_a_part_with_no_other_site_stays_and_the_others_go_on(monkeypatch):
    """F67 (a private board, already routed): one part of the group had no site that passes the filter, not even its own, and
    the whole group was given up. It is the board of F62, with R5 the part without a site."""
    from kicad_placement import together
    from kicad_placement.place import place
    sites, solve, groups = together._sites, together._Group.solve, []

    def none_for_r5(board, nets, h, *a, **k):
        s, fan = sites(board, nets, h, *a, **k)
        return (s[:0] if h.ref == "R5" else s), fan

    def noted(self, *a, **k):
        best = solve(self, *a, **k)
        groups.append((set(self.group), {h.ref: (h.x, h.y, h.angle) for h in self.footprints}, best is not None))
        return best
    monkeypatch.setattr(together, "_sites", none_for_r5)
    monkeypatch.setattr(together._Group, "solve", noted)
    done, _, no_room = place(_f62_board(), F62_RULES)
    s = verify(done, F62_RULES).summary()
    assert no_room == [] and (s["tracks_left_out"], s["constraints_broken"], s["overlaps"], s["fanout_crossings"]) == (0,) * 4
    *given_up, (group, was, worked) = groups
    assert given_up and all("R5" in g and not w for g, _, w in given_up)                     # as it was: nothing moved
    assert worked and group == set(given_up[0][0]) - {"R5"}
    r5 = done.by_ref()["R5"]
    assert (r5.x, r5.y, r5.angle) == was["R5"]


# ------------------------------------------------------------------ F68

def _f68_board(x=15.2, more=(), pin4=("BUSY", "bidirectional"), **others):
    """U1, a microcontroller at (20, 20) with a pitch of 0.4: on its left 1 DEC, 2 XL1, 3 XL2, 4 BUSY, 5 VDD. Y1, at `x`,
    is its crystal, upright, on XL1 and XL2; C1 the capacitor of VDD, C2 that of DEC. Pin 4 goes to U2, 15 mm away."""
    left = [("DEC", "passive"), ("XL1", "passive"), ("XL2", "passive"), pin4, ("VDD", "power_in")]
    u1 = Footprint("U1", "IC", "QFN", 20, 20, 0.0, "F",
                   [_pin(str(i + 1), net, 17.04, 18.5 + 0.4 * i, kind, 0.77, 0.2) for i, (net, kind) in enumerate(left)]
                   + [_pin("20", "GND", 22.96, 20.0, "power_in", 0.77, 0.2),
                      _pin("21", "GND", 20, 20, "power_in", 4.6, 4.6)], box(16.4, 16.4, 23.6, 23.6))
    u2 = Footprint("U2", "IC", "SOIC", 35, 20, 0.0, "F",
                   [_pin("1", pin4[0], 34, 20, "passive", 0.8, 0.4), _pin("2", "GND", 36, 20, "passive", 0.8, 0.4)],
                   box(33, 18, 37, 22))
    y1 = Footprint("Y1", "32.768kHz", "", x, 20.1, 0.0, "F",
                   [_pin("1", "XL2", x, 20.85, "passive", 1.5, 0.8), _pin("2", "XL1", x, 19.35, "passive", 1.5, 0.8)],
                   box(x - 1.0, 18.7, x + 1.0, 21.5))
    caps = [_small(ref, "100n", (net, "GND"), 0.24, (0.4, 0.46), (0.5, 0.3), at)
            for ref, net, at in (("C1", "VDD", (15.6, 22.0, 180)), ("C2", "DEC", (15.6, 18.2, 180)))]
    return Board("x", "", [u1, u2, y1, *caps, *more], box(0, 0, 40, 40),
                 **{"clearances": {"Default": 0.15}, "via": 0.6, "min_via": 0.45} | others)


def test_f68_a_pin_of_a_long_net_with_no_way_out():
    """F68 (a private board, its placement finished and its routing begun): the track of a crystal went past the next pin,
    0.7 mm from it, and left no room for a via there. The other end of that pin's net was far away, so none of the
    checks looked at it. The crystal 0.05 mm further is enough."""
    rep = verify(_f68_board())
    s = rep.summary()
    assert rep.left_out == [] and s["pads_shut_in"] == 1
    assert (s["overlaps"], s["decoupling_blocked"], s["fanout_crossings"], s["tight_passes"]) == (0,) * 4     # nothing else saw it
    assert rep.shut_in == [{"pad": "U1:4", "net": "BUSY", "with": ["U1:3 → Y1:1"]}]
    assert [x for x in actions.problems(rep) if "shut in" in x] == [
        "U1:4 (BUSY) shut in: no way out on the front, and no room for a via, with U1:3 → Y1:1 there"]
    assert verify(_f68_board(15.15)).summary()["pads_shut_in"] == 0


def test_f68_the_ways_out_of_a_pad():
    """F68: a via, a track that leaves on the front, or another pad of the net that has one of the two."""
    no_vias = {"keepouts": [_keepout((0, 0, 40, 40), forbids=("vias",))]}
    assert [x["pad"] for x in verify(_f68_board(**no_vias)).shut_in] == ["U1:4"]
    assert verify(_f68_board(12.0, **no_vias)).shut_in == []                       # it leaves on the front
    j9 = Footprint("J9", "", "", 15.6, 19.7, 0.0, "F",
                   [Pad("1", "VDDA", 15.6, 19.7, 0.8, 0.8, 0.0, "circle", "thru_hole", ("*.Cu",))], box(15.1, 19.2, 16.1, 20.2))

    def shut(*more):                                           # a board so narrow there that nothing leaves on the front
        board = _f68_board(12.0, more, ("VDDA", "power_in"), **no_vias)
        return {x["pad"] for x in verify(replace(board, outline=box(15, 18, 40, 22))).shut_in}
    assert "U1:4" in shut() and "U1:4" not in shut(j9)         # a pad of its supply that goes through


def test_f68_what_is_not_told():
    """F68: a pad that its own part shuts in, since no placement would mend it; the parts still in a pile, on top of one
    another or off the board; and the ground, that is left to the pour."""
    grid = [_pin(f"{c}{r}", f"N{c}{r}", 10 + 0.4 * i, 30 + 0.4 * r, "bidirectional", 0.25, 0.25)
            for i, c in enumerate("ABCDE") for r in range(5)]
    ball = Footprint("U5", "IC", "BGA", 10.8, 30.8, 0.0, "F", grid, box(9.5, 29.5, 12.1, 32.1))
    far = Footprint("J5", "", "", 30, 34, 0.0, "F", [_pin(str(k), p.net, 20 + 0.8 * k, 36, "passive", 0.4, 1.0)
                                                      for k, p in enumerate(grid)], box(19, 35, 40, 37))
    assert verify(_f68_board(12.0, more=[ball, far])).shut_in == []                # its inner balls have no way out
    pile = [_small(f"R{k}", "1k", ("BUSY", f"A{k}"), 0.48, (0.56, 0.62), (0.91, 0.46), (30, 30 + 0.1 * k, 0)) for k in range(5)]
    off = [_small(f"R{k + 5}", "1k", (f"A{k}", "IO"), 0.48, (0.56, 0.62), (0.91, 0.46), (50, 30 + 3 * k, 0)) for k in range(5)]
    assert verify(_f68_board(12.0, more=pile + off)).shut_in == []


# ------------------------------------------------------------------ F69

def test_f69_the_part_that_shuts_a_pin_in_moves_a_little(monkeypatch):
    """F69 (the private board of F68): the crystal complied where it was, so `conservative` left it there, with the next
    pin shut in. Now it gives way, only as much as it takes, and says why. The others stay."""
    from kicad_placement import together
    from kicad_placement.place import place
    keep = {"conservative": True, "threshold": 20.0}
    with monkeypatch.context() as m:                           # as it was
        m.setattr(together, "shut_in", lambda *a: [])
        before, placed, _ = place(_f68_board(), {}, {"Y1", "C1", "C2"}, **keep)
    assert verify(before).summary()["pads_shut_in"] == 1 and all(c.reason.startswith("stays") for c in placed)
    done, placed, no_room = place(_f68_board(), {}, {"Y1", "C1", "C2"}, **keep)
    s = verify(done).summary()
    assert no_room == [] and (s["pads_shut_in"], s["tracks_left_out"], s["overlaps"], s["decoupling_blocked"]) == (0,) * 4
    y1 = done.by_ref()["Y1"]
    assert (y1.x, y1.y, y1.angle) == (15.15, 20.1, 0.0)
    assert {c.ref: c.reason for c in placed} == {
        "C1": "stays: already complies where it is", "C2": "stays: already complies where it is",
        "Y1": "moves 0.05 mm: where it was, U1:4 was shut in by U1:3–Y1:1"}
    fixed, _, _ = place(_f68_board(), {}, {"C1", "C2"}, **keep)                    # what may not move does not
    assert fixed.by_ref()["Y1"].x == 15.2 and [x["pad"] for x in verify(fixed).shut_in] == ["U1:4"]


def test_f69_what_stays_does_not_move_for_a_track_that_can_take_a_via(monkeypatch):
    """F69: in `conservative`, only a pad shut in is worth moving a part that complies."""
    from kicad_placement import together
    from kicad_placement.place import place
    with monkeypatch.context() as m:
        m.setattr(together._Group, "nudges", lambda *a: ())
        before, _, _ = place(_f66_board(), F66_RULES, {"R5"})  # (R5 0.05 mm aside would let its track through: F66)
    s = verify(before, F66_RULES).summary()
    assert (s["tracks_left_out"], s["pads_shut_in"]) == (1, 0)
    done, _, _ = place(before, F66_RULES, {"R5"}, conservative=True, threshold=20.0)
    a, b = before.by_ref()["R5"], done.by_ref()["R5"]
    assert (a.x, a.y, a.angle) == (b.x, b.y, b.angle)


def test_f69_the_placer_leaves_a_way_out_of_the_pins_of_long_nets(monkeypatch):
    """F69 (one of 120 random boards): two capacitors, each as near its pin as it could, shut in the pin between them, of a
    net that goes across the board."""
    from kicad_placement import together
    from kicad_placement.place import place
    kinds = "LLLVLVL"
    u1 = Footprint("U1", "IC", "QFN", 20, 20, 0.0, "F",
                   [_pin(str(i + 1), f"{c}{i + 1}", 17.04, 18.8 + 0.4 * i, "power_in" if c == "V" else "bidirectional", 0.77, 0.2)
                    for i, c in enumerate(kinds)]
                   + [_pin("20", "GND", 22.96, 20.0, "power_in", 0.77, 0.2),
                      _pin("21", "GND", 20, 20, "power_in", 4.4, 4.4)], box(16.4, 16.4, 23.6, 23.6))
    j1 = Footprint("J1", "CONN", "", 2, 20, 0.0, "F",
                   [_pin(str(i + 1), f"L{i + 1}", 2, 14 + 1.6 * i, "passive", 0.8, 0.5) for i, c in enumerate(kinds) if c == "L"],
                   box(1, 12, 3, 28))
    caps = [_small(f"C{i}", "100n", (f"V{i}", "GND"), 0.48, (0.56, 0.62), (0.91, 0.46), (30, 26 + 2 * i, 0)) for i in (4, 6)]
    board = Board("x", "", [u1, j1, *caps], box(0, 0, 40, 60), clearances={"Default": 0.15}, via=0.6, min_via=0.45)
    rules = {"anchors": ["J1"], "constraints": [{"type": "near", "a": "C4:1", "b": "U1:4", "max": 1.5}]}
    with monkeypatch.context() as m:
        m.setattr(together, "shut_in", lambda *a: [])
        before, _, _ = place(board, rules)
    done, placed, no_room = place(board, rules)
    was, now = verify(before, rules), verify(done, rules)
    assert [x["pad"] for x in was.shut_in] == ["U1:5"] and (no_room, now.shut_in) == ([], [])
    a, s = was.summary(), now.summary()
    assert all(s[k] == a[k] for k in ("constraints_broken", "overlaps", "decoupling_blocked", "fanout_crossings",
                                      "tight_passes", "tracks_left_out"))
    assert any("U1:5 was shut in by " in c.reason for c in placed)


def test_f69_a_track_let_through_at_the_cost_of_a_pad_goes_back(monkeypatch):
    """F69: what frees a track may shut in a pad, to be freed next. If nothing frees it, the parts go back to where they
    were, and so does what is told of them. Here, any move of R5 would shut one in."""
    from kicad_placement import joint, together
    from kicad_placement.place import place
    with monkeypatch.context() as m:
        m.setattr(together._Group, "nudges", lambda *a: ())
        before, told, _ = place(_f66_board(), F66_RULES, {"R5"})
    r5, seen = before.by_ref()["R5"], []

    def shut_in(board, todo, kept):
        h = board.by_ref()["R5"]
        seen.append((h.x, h.y))
        u1 = board.by_ref()["U1"]
        return [] if (h.x, h.y) == (r5.x, r5.y) else [joint.Link("V1", (u1, u1.pads[0]), None, shut={"U1:1": []})]
    monkeypatch.setattr(together, "shut_in", shut_in)
    done, placed, _ = place(_f66_board(), F66_RULES, {"R5"})
    assert len(set(seen)) == 2                                 # it moved, and went back
    h = done.by_ref()["R5"]
    assert (h.x, h.y, h.angle) == (r5.x, r5.y, r5.angle)
    assert [(c.ref, c.x, c.y, c.angle, c.reason) for c in placed] == [(c.ref, c.x, c.y, c.angle, c.reason) for c in told]


# ------------------------------------------------------------------ F70

def _f70_cap(ref, v1, gnd):
    pads = [_pin("1", "V1", *v1, "passive", 0.5, 0.4), _pin("2", "GND", *gnd, "passive", 0.5, 0.4)]
    x, y = (v1[0] + gnd[0]) / 2, (v1[1] + gnd[1]) / 2
    return Footprint(ref, "100n", "C_0402", x, y, 0.0, "F", pads, box(x - 0.6, y - 0.6, x + 0.6, y + 0.6))


@pytest.mark.parametrize("kind, blocked", [("power_in", []), ("power_out", ["C1"])])
def test_f70_a_part_does_not_feed_the_net_it_takes_its_power_from(kind, blocked):
    """F70 (a private board, routed): a module with a power output counted as the source of the net it only consumes, so
    the capacitor of one of its pins was blocked towards that of another, by its own ground pad. That one still pulls,
    but no power comes from there. At the module's output, it does."""
    from kicad_placement.verify import decoupling
    u1 = Footprint("U1", "IC", "QFN", 20, 20, 0.0, "F",
                   [_pin("1", "V1", 17, 18, kind, 0.8, 0.3), _pin("3", "V1", 17, 22, kind, 0.8, 0.3),
                    _pin("2", "V2", 23, 20, "power_out", 0.8, 0.3), _pin("4", "GND", 23, 21, "power_in", 0.8, 0.3)],
                   box(16.4, 16.4, 23.6, 23.6))
    board = Board("x", "", [u1, _f70_cap("C1", (15.5, 18), (15.5, 18.8)), _f70_cap("C2", (15.5, 22), (15.5, 22.8))],
                  box(0, 0, 40, 40))
    out = decoupling(board)
    assert {d["ref"]: d["pin"] for d in out} == {"C1": "1", "C2": "3"}
    assert [d["ref"] for d in out if d["blocked"]] == blocked
    assert all("rail" in d["detail"] and ("BLOCKED" in d["detail"]) == (d["ref"] in blocked) for d in out)


STRAIGHT = [(20, 20, 18.5, 19.6)]


def _f70_board(points, layer="F.Cu", width=0.2, net="V1", c2=((18.5, 19.6), (17.4, 19.6))):
    from kicad_placement.model import Track
    u1 = Footprint("U1", "IC", "QFN", 25, 20, 0.0, "F",
                   [_pin("1", "V1", 22, 20, "power_in", 0.8, 0.3), _pin("2", "GND", 28, 20, "power_in", 0.8, 0.3),
                    _pin("3", "A", 25, 17, "input", 0.3, 0.8)], box(21.4, 16.4, 28.6, 23.6))
    return Board("x", "", [u1, _f70_cap("C1", (20, 20), (20, 19.35)), _f70_cap("C2", *c2)],
                 box(0, 0, 40, 40), tracks=[Track(*p, width, layer, net) for p in points])


@pytest.mark.parametrize("points, layer, width, blocked", [
    ([], "F.Cu", 0.2, True),
    (STRAIGHT, "F.Cu", 0.2, False),
    ([(20, 20, 19.3, 19.85), (19.3, 19.8, 18.5, 19.6)], "F.Cu", 0.2, False),              # two pieces that overlap
    ([(20, 20, 19.3, 19.9), (19.3, 19.68, 18.5, 19.6)], "F.Cu", 0.2, True),               # and two that do not
    ([(20, 20, 20.6, 20), (20.6, 20, 20.6, 18.8), (20.6, 18.8, 18.5, 18.8), (18.5, 18.8, 18.5, 19.6)], "F.Cu", 0.2, True),
    (STRAIGHT, "B.Cu", 0.2, True),
], ids=["none", "straight", "overlapping", "cut", "round", "back"])
def test_f70_a_track_laid_straight_is_not_blocked(points, layer, width, blocked):
    """F70 (the same board): the track from one capacitor to the next of the same pin was laid, straight, and `measure`
    still said that the ground pad was in the way. One that goes round the pad is what the warning is for."""
    from kicad_placement.verify import decoupling
    c1 = next(d for d in decoupling(_f70_board(points, layer, width)) if d["ref"] == "C1")
    assert "rail C2" in c1["detail"] and c1["blocked"] == blocked


def test_f70_the_tracks_of_a_part_that_moved_do_not_count():
    """F70: the routing of a part that moves is redone, so a track laid for where it was proves nothing."""
    from kicad_placement.copper import mark_own_routing
    from kicad_placement.verify import decoupling
    board = _f70_board(STRAIGHT)
    mark_own_routing(board)
    for ref in ("C1", "C2"):
        moved = replace(board, footprints=[h.move_to(h.x, h.y - 0.04, h.angle) if h.ref == ref else h
                                           for h in board.footprints])
        assert [next(d for d in decoupling(b) if d["ref"] == "C1")["blocked"] for b in (board, moved)] == [False, True]


def test_f70_orient_leaves_what_is_laid_straight():
    """F70: nor does `orient` turn it. A track of another net there proves nothing."""
    from kicad_placement.orient import orient

    def turned(points, net="V1"):
        b = _f70_board(points, net=net, c2=((17.6, 19.6), (17.6, 18.8)))
        u1, *caps = b.footprints
        return orient(replace(b, footprints=[u1.move_to(17.9, 25.8, 270), *caps]), only={"C1"})[1]    # its pin 1, above C2
    way = [(20, 20, 17.6, 19.6)]
    for changes in (turned([]), turned(way, "A")):
        assert [c.ref for c in changes] == ["C1"] and "BLOCKED" in changes[0].detail_before
    assert turned(way) == []


@missing_by
def test_f70_a_track_that_goes_round_the_pad_still_counts():
    """F70: the board is routed, and the track from C8 to its pin goes round its ground pad (3.3 mm for 2.5)."""
    rep = verify(read_board(BY), actions.read_rules(RULES_BY))
    assert [d["ref"] for d in rep.decoupling if d["blocked"]] == ["C8"]


# ------------------------------------------------------------------ F71

def _f71_board(room, classes=None, of=None):
    """C1 with the edge of its ground pad at `room` mm from the line between its supply pad and pin 1 of U1 (round
    pads: there is only one shortest line), 1.6 mm apart."""
    def dot(n, x, kind):
        return replace(_pin(n, "V1", x, 20, kind, 0.4, 0.4), shape="circle")
    u1 = Footprint("U1", "IC", "QFN", 25, 20, 0.0, "F",
                   [dot("1", 22, "power_in"), _pin("2", "GND", 28, 20, "power_in", 0.8, 0.4),
                    *(_pin(n, n, x, 17, "input", 0.3, 0.8) for n, x in (("3", 24), ("4", 25), ("5", 26)))],
                   box(21.4, 16.4, 28.6, 23.6))
    c1 = Footprint("C1", "100n", "C_0201", 20, 20, 0.0, "F",
                   [dot("1", 20, "passive"), _pin("2", "GND", 20.3, 20.2 + room, "passive", 1.2, 0.4)],
                   box(19.6, 19.7, 21, 20.9))
    classes = classes or {}
    return Board("x", "", [u1, c1], box(0, 0, 40, 40), net_class=of or {},
                 clearances={k: c for k, (c, _) in classes.items()}, widths={k: w for k, (_, w) in classes.items()})


@pytest.mark.parametrize("room, classes, of, blocked", [
    (0.28, None, None, True),                                                  # no project: KiCad's 0.2 and 0.2 mm
    (0.30, None, None, False),
    (0.28, {"Default": (0.15, 0.2)}, None, False),                             # 0.15 of clearance is enough
    (0.24, {"Default": (0.15, 0.2)}, None, True),
    (0.28, {"Default": (0.15, 0.2), "FAT": (0.15, 0.3)}, {"V1": "FAT"}, True),      # but not for a wider track
    (0.28, {"Default": (0.15, 0.2), "HV": (0.3, 0.2)}, {"V1": "HV"}, True),         # nor with more clearance,
    (0.28, {"Default": (0.15, 0.2), "HV": (0.3, 0.2)}, {"GND": "HV"}, True),        # whichever of the two asks for it
    (0.36, {"Default": (0.15, 0.2), "FAT": (0.15, 2.0)}, {"V1": "FAT"}, False),     # a track is no wider than its pads
    (0.34, {"Default": (0.15, 0.2), "FAT": (0.15, 2.0)}, {"V1": "FAT"}, True),
])
def test_f71_the_own_pad_blocks_by_the_rules_of_the_board(room, classes, of, blocked):
    """F71 (private boards): the part's other pad was in the way if a track of 0.2 mm did not go past it with 0.2 mm of
    clearance, whatever the board. With 0.15, seven straight tracks of a routed board were told as blocked; with a
    supply class of 0.4 mm, two that go round were not."""
    from kicad_placement.verify import decoupling
    d, = decoupling(_f71_board(room, classes, of))
    assert d["pin_route"] is not None and d["blocked"] == blocked, d["detail"]


def test_f71_the_search_together_goes_by_the_same_rules():
    """F71: the group search (F58) looks at it with boxes, before the exact check: it has to ask for the same room."""
    from kicad_placement import together
    from kicad_placement.verify import mark_not_decoupling

    def costs(classes):
        board = mark_not_decoupling(_f71_board(0.28, classes), {})
        nets, (u1, c1) = board.nets(), board.footprints
        c2 = replace(c1, ref="C2")                             # to its left: its ground pad, under the way to C1
        here, left = np.array([[20.0, 20.0, 0.0, 0.0]]), np.array([[18.0, 20.0, 0.0, 0.0]])
        fan = together.P._fan(board, c1, nets, {"C1": "U1:1"}, [("U1", "1")])
        obst = together.P._Obstacles([u1], set())
        alone = replace(board, footprints=[u1])
        sites, _ = together._sites(alone, alone.nets(), c1, obst, together.P.Raster(alone), {"C1": "U1:1"}, set(), (),
                                   here[:, :2], angles=[0.0])
        assert fan and len(sites) == 1
        return float(sites[0, 3]), float(together._pair_costs(board, c1, c2, here, left, [], [], {}, set(), nets)[0, 0])
    (alone, pair), (alone15, pair15) = costs(None), costs({"Default": (0.15, 0.2)})
    assert round(alone - alone15, 6) == together.BLOCKED and round(pair - pair15, 6) == 2 * together.BLOCKED  # (both ground pads)


def test_f71_nothing_is_blocked_where_there_is_no_way():
    """F71 (a private board with its parts still beside it): 42 of 43 capacitors were "blocked", 46 to 82 mm away from
    their pins, and `orient` turned some of them. How far it is, or that it has no route, is another matter."""
    from kicad_placement.orient import orient
    from kicad_placement.verify import decoupling
    board, rules = _f71_board(0.1), {"decoupling": {"C1": "U1:1"}}
    assert [d["blocked"] for d in decoupling(board, rules["decoupling"])] == [True]
    u1, c1 = board.footprints
    away = replace(board, footprints=[u1, c1.move_to(8, 20)])                       # 14 mm
    d, = decoupling(away, rules["decoupling"])
    assert (d["blocked"], d["pin_route"]) == (False, 13.6) and orient(away, rules)[1] == []
    wall = Footprint("J1", "", "Conn", 21, 20, 0.0, "F", [_pin(str(i), f"N{i}", 21.15, 16 + 0.5 * i, "passive", 0.1, 0.45)
                                                          for i in range(17)], box(21.1, 15.7, 21.2, 24.3))
    d, = decoupling(replace(board, footprints=[u1, c1, wall]), rules["decoupling"])
    assert (d["blocked"], d["pin_route"]) == (False, None) and "no route" in d["detail"]


def test_f71_the_track_width_of_each_class_is_read(tmp_path):
    """F71: from the .kicad_pro; a class that does not set it takes Default's, and a net without a class too."""
    import json
    from kicad_placement.kicad_pcb import _by_class
    pro = tmp_path / "x.kicad_pro"
    assert _by_class(pro, "track_width") == {}
    pro.write_text(json.dumps({"net_settings": {"classes": [
        {"name": "Default", "track_width": 0.15, "clearance": 0.1}, {"name": "FAT", "track_width": 0.5},
        {"name": "HV", "clearance": 0.6}]}}), encoding="utf-8")
    widths, clearances = _by_class(pro, "track_width"), _by_class(pro, "clearance")
    assert widths == {"Default": 0.15, "FAT": 0.5, "HV": 0.15} and clearances == {"Default": 0.1, "FAT": 0.1, "HV": 0.6}
    board = Board("x", "", [], None, net_class={"A": "FAT", "B": "HV"}, widths=widths, track=0.15)
    assert [board.width(n) for n in ("A", "B", "C", "")] == [0.5, 0.15, 0.15, 0.15]
    assert Board("x", "", [], None).width("A") == 0.2


@missing_by
def test_f71_a_public_board_has_the_width_of_its_classes():
    """F71: read with the board."""
    b = read_board(BY)
    assert b.widths == {"Default": 0.2, "ALIM": 0.4, "P12V": 0.5} and {b.width(n) for n in b.nets()} == {0.2, 0.4, 0.5}


def _f72_board():
    """F55's board, with C3 (100 nF, 0201) on the converter's input pin, VDD, too."""
    from dataclasses import replace as rep
    b = _f55_board()
    return rep(b, footprints=b.footprints + [
        _small("C3", "100n", ("VDD", "GND"), 0.32, (0.46, 0.4), (0.7, 0.35), (42, 44, 0))])


def _f72_gaps(board):
    """mm from C1 (10 µF) and from C3 (100 nF) to the input pin, U1:1."""
    from kicad_placement.place import pin_gap
    hs = board.by_ref()
    return tuple(pin_gap(hs[c], hs["U1"], "1") for c in ("C1", "C3"))


def test_f72_the_small_input_capacitor_goes_nearer_the_pin():
    """F72 (a private board, the DC/DC of a radio SoC: the 10 µF took the site at the input pin and the 100 nF went
    behind it, 1.95 mm from the pin). On finished boards the small one is nearer at 10 of 11 converter input pins. When
    the bulk one ends up nearer, both are placed again as a pair, the small one nearer. Here: 0.44 and 1.08 mm before."""
    from kicad_placement.place import place
    done, placed, no_room = place(_f72_board(), {})
    big, small = _f72_gaps(done)
    assert not no_room and small <= 0.6 and small < big <= 1.3
    why = {c.ref: c.reason for c in placed}
    assert "nearer its pin than C1" in why["C3"] and "behind C3" in why["C1"]
    at = {h.ref: (round(h.x, 3), round(h.y, 3), h.angle) for h in done.footprints}
    assert all((c.x, c.y, c.angle) == at[c.ref] for c in placed)
    rep = verify(done)
    assert rep.summary()["overlaps"] == 0 and not [d for d in rep.decoupling if d["blocked"]]
    hs = done.by_ref()
    assert hs["L1"].pads[0].polygon().distance(hs["U1"].pads[1].polygon()) <= 1.5            # F55, as without C3


@pytest.mark.parametrize("ref, most", [("C1", 0.6), ("C3", 2.0)])
def test_f72_a_near_rule_says_which_goes_nearer(ref, most):
    """F72: with a "near" rule on either of the two, they stay where the search for the rules left them."""
    from kicad_placement.place import place
    rules = {"constraints": [{"type": "near", "a": f"{ref}:1", "b": "U1:1", "max": most}]}
    done, placed, _ = place(_f72_board(), rules)
    big, small = _f72_gaps(done)
    assert big < small and verify(done, rules).summary()["constraints_broken"] == 0
    assert not [c for c in placed if "converter's input" in c.reason]


def test_f72_only_the_input_pins_of_converters_and_the_parts_placed_now():
    """F72: only where the bulk one is nearer by more than SAME_GAP, both were placed in this run, and the pin is the
    input of a converter (at the others the small one is nearer too, but less often: 53 of 76 pins in all)."""
    from dataclasses import replace as rep
    from kicad_placement.place import _big_nearer
    from kicad_placement.verify import mark_switch
    b = mark_switch(_f72_board())
    hs = b.by_ref()
    near, far = hs["C1"].move_to(16.0, 18.5, 180.0), hs["C3"].move_to(16.25, 17.5, 180.0)
    put = lambda *new: rep(b, footprints=[next((n for n in new if n.ref == h.ref), h) for h in b.footprints])
    pins, both = {"C1": "U1:1", "C3": "U1:1"}, {"C1", "C3"}
    assert _big_nearer(put(near, far), pins, both) == [("U1:1", "C1", "C3")]
    assert _big_nearer(put(near, far), pins, {"C1"}) == [] == _big_nearer(put(near, far), {"C1": "U1:1"}, both)
    assert _big_nearer(put(near, hs["C3"].move_to(16.25, 18.5, 180.0)), pins, both) == []       # as near
    no = rep(b, footprints=[rep(h, returns=()) for h in put(near, far).footprints])
    assert _big_nearer(no, pins, both) == []                                                  # not a converter's input


@pytest.mark.parametrize("name, value", [("BEHIND", 0.5), ("MIN_GAIN", -1.0)])
def test_f72_the_bulk_one_stays_right_behind_and_the_pair_costs_no_more(monkeypatch, name, value):
    """F72: on two private boards the small capacitor got nearer a buck's pin and the bulk one, that closes its loop, went
    3 mm away, or its ground 0.5 mm farther. The pair is taken only if the bulk one is at most BEHIND farther than the
    small one (here 0.75 mm) and it costs no more than what was there (here 0.13 more, within MIN_GAIN)."""
    from kicad_placement import place, together
    monkeypatch.setattr(together if name == "BEHIND" else place, name, value)
    calls, real = [], together.small_first
    monkeypatch.setattr(together, "small_first", lambda *a: calls.append(real(*a)) or calls[-1])
    done, _, _ = place.place(_f72_board(), {})
    big, small = _f72_gaps(done)
    assert calls == [None] and big < small


F73_RULES = {
    "anchors": ["C9"], "movable": ["TP3"], "overlap_exempt": ["J7", "J2–J3"], "edge_exempt": ["J1"],
    "decoupling": {"C1": "U1:1"},
    "constraints": [
        {"type": "near", "a": "C1", "b": "U1:1", "max": 1}, {"type": "separate", "a": ["J7:1"], "b": ["*"], "min": 2},
        {"type": "outside", "footprint": "J7", "margin": 0.5, "refs": ["C*"]},
        {"type": "outside", "rect": [0, 0, 5, 5], "refs": ["C*"]}, {"type": "zone", "refs": ["R1?"], "rect": [0, 0, 5, 5]},
        {"type": "edge", "ref": "J1", "edge": "left", "max": 1}, {"type": "side", "ref": "U4", "side": "F"},
        {"type": "barrier", "min": 3.6, "nets": ["/GND_ISO"], "footprints": ["U2"]}]}
F73_OUTLINE = '(gr_rect (start 0 0) (end 30 20) (stroke (width 0.05) (type default)) (fill no) (layer "Edge.Cuts"))'
F73_LOGO = ('(footprint "x:logo" (layer "F.Cu") (at 10 10) (property "Reference" "G1" (at 0 0) (layer "F.SilkS")) '
            '(fp_rect (start -1 -0.5) (end 1 0.5) (stroke (width 0.05) (type default)) (fill no) (layer "F.CrtYd")))')


@pytest.mark.parametrize("rules", [None, F73_RULES], ids=["no_rules", "rules"])
@pytest.mark.parametrize("what", ["", F73_OUTLINE, F73_LOGO, F73_OUTLINE + F73_LOGO],
                         ids=["empty", "outline", "logo", "outline_logo"])
def test_f73_a_board_without_parts_says_so(tmp_path, what, rules):
    """F73 (8 boards as KiCad creates them with the project, before Update PCB from Schematic): `measure`, `orient` and
    `place` stopped with an error of shapely's ("Array should be of object dtype") or of Python's ("min() iterable
    argument is empty"). Now they say that there are no parts and what to do, and nothing else, whatever the rules."""
    from kicad_placement import actions
    pcb, png, out = (tmp_path / n for n in ("x.kicad_pcb", "x.png", "x.json"))
    pcb.write_text(f'(kicad_pcb (version 20260206) (generator "pcbnew") (generator_version "10.0") {what})', encoding="utf-8")
    for run in (lambda: actions.measure(pcb, rules, out, png), lambda: actions.orient(pcb, rules, None, out, png)[1],
                lambda: actions.place(pcb, rules, None, out, png)[1],
                lambda: actions.place(pcb, rules, None, out, png, conservative=True)[1]):
        rep = run()
        assert len(rep.warnings) == 1 and "no parts" in rep.warnings[0] and "(F8)" in rep.warnings[0]
        assert png.is_file() and out.is_file()
        png.unlink(), out.unlink()


def test_f73_all_the_parts_exempt_from_overlaps():
    """F73: the same error with parts on the board, if the rules exempt them all from the overlaps."""
    b = _f55_board()
    rep = verify(b, {"overlap_exempt": [h.ref for h in b.footprints]})
    assert rep.overlaps == [] and not [w for w in rep.warnings if "no parts" in w]


@pytest.mark.parametrize("rule, told", [
    ({"type": "near", "a": "C9", "b": "U1", "max": 1}, '"near" rule C9–U1: C9 is not on the board; not applied'),
    ({"type": "near", "a": "C1", "b": "U1:99", "max": 1}, '"near" rule C1–U1:99: U1:99 is not a pad on the board; not applied'),
    ({"type": "outside", "footprint": "J7", "refs": ["C*"]}, '"outside" rule J7: J7 is not on the board; not applied'),
    ({"type": "edge", "ref": "J1", "edge": "left"}, '"edge" rule J1: J1 is not on the board; not applied'),
    ({"type": "side", "ref": "U4", "side": "F"}, '"side" rule U4: U4 is not on the board; not applied'),
    ({"type": "separate", "a": "J7:1", "b": ["*"], "min": 1}, '"separate" rule: J7 is not on the board; not applied')])
def test_f73_a_rule_naming_what_is_not_there_is_told_and_the_others_go_on(rule, told):
    """F73: a constraint naming a part (or a pad) that is not on the board stopped everything with a KeyError that gave
    only the reference. As with "decoupling", it is told and not applied, and the other rules are."""
    from kicad_placement.orient import orient
    from kicad_placement.place import place
    good = {"type": "near", "a": "C1:1", "b": "U1:1", "max": 2.0}
    rules = {"constraints": [rule, good]}
    done, placed, no_room = place(_f55_board(), rules)
    rep = verify(orient(done, rules)[0], rules)
    assert not no_room and [w for w in rep.warnings if "rule" in w] == [told]
    assert [(c["type"], c["excess"]) for c in rep.constraints] == [("near", 0.0)]


def test_f73_a_separate_goes_on_with_the_rest_and_patterns_and_barriers_are_kept():
    """F73: a "separate" is applied to the names that are there; a pattern that matches nothing is not told; a barrier is
    never left out; an "edge" on a board without outline is told too; and the rules of a pair joined as one part (F64)
    name parts that are there."""
    from dataclasses import replace as rep
    from kicad_placement.verify import applicable
    b = _f55_board()
    sep = {"type": "separate", "a": ["C1", "J7"], "b": ["L1:1", "R*"], "min": 0.5}
    rules, told = applicable(b, {"constraints": [sep]})
    assert rules["constraints"] == [{**sep, "a": ["C1"]}]
    assert told == ['"separate" rule: J7 is not on the board; applied to the others it names']
    keep = {"constraints": [{"type": "barrier", "min": 3, "footprints": ["U9"]}, {"type": "zone", "refs": ["R*"], "rect": [0, 0, 1, 1]},
                            {"type": "separate", "a": ["J*"], "b": ["*"], "min": 1}]}
    assert applicable(b, keep) == (keep, []) and applicable(b, None) == ({}, [])
    edge = {"constraints": [{"type": "edge", "ref": "U1", "edge": "left"}]}
    assert applicable(b, edge)[1] == [] and "no outline" in applicable(rep(b, outline=None), edge)[1][0]
    c1, c2 = (h for h in b.footprints if h.ref in ("C1", "C2"))
    pair = rep(c1, twins=((c1,), (c2,)), pads=[rep(p, number=f"{h.ref}/{p.number}") for h in (c1, c2) for p in h.pads])
    joined = rep(b, footprints=[pair if h.ref == "C1" else h for h in b.footprints if h.ref != "C2"])
    names = [{"type": "near", "a": f"C1:C2/{n}", "b": "U1", "max": 9} for n in ("1", "")] + \
        [{"type": "separate", "a": [x], "b": ["U1"], "min": 0} for x in ("C1:1", "C2:1", "C2")]
    assert applicable(joined, {"constraints": names})[1] == []


def _f74_board(c1=(40, 5, 0.0), r1=(40, 10, 0.0), pocket=True):
    """U1 at (10, 10) with VDD and SIG on its right, before a gap where R1 (1206) just fits, and nothing else with it.
    C1 (100 nF, 0402) is placed first, at VDD, in the middle of it. `pocket`: a second gap below, only for C1."""
    def block(ref, x0, y0, x1, y1):
        x, y = (x0 + x1) / 2, (y0 + y1) / 2
        return Footprint(ref, "", "WALL", x, y, 0.0, "F", [_pin("1", "", x, y, "no_connect")], box(x0, y0, x1, y1))
    u1 = Footprint("U1", "", "IC", 10, 10, 0.0, "F",
                   [_pin("1", "VDD", 11.6, 9.75, "power_in"), _pin("2", "SIG", 11.6, 10.25, "bidirectional"),
                    _pin("3", "GND", 8.4, 10, "power_in")], box(7.8, 8, 12.2, 12))
    walls = [block("U2", 12.3, 1, 19, 8.95), block("U3", 16.9, 9, 19, 19), block("U4", 1, 1, 7.7, 19), block("U5", 7.8, 1, 12.2, 7.9),
             block("U6", 12.3, 11.05, 16.8, 12.4 if pocket else 19), block("U7", 7.8, 12.1, 12.2, 19)]
    if pocket:
        walls += [block("U8", 12.3, 13.6, 16.8, 19), block("U9", 14.6, 12.45, 16.8, 13.55)]
    return Board("x", "", [u1, *walls, _small("C1", "100n", ("VDD", "GND"), 0.48, (0.56, 0.62), (0.91, 0.46), c1),
                           _small("R1", "10", ("SIG", "OUT"), 1.45, (1.0, 1.75), (2.2, 1.0), r1)], box(0, 0, 20, 20))


@pytest.mark.parametrize("at", [{}, {"c1": (13.45, 13.0, 0.0), "r1": (14.55, 10.0, 0.0)}], ids=["beside_the_board", "finished"])
def test_f74_a_large_part_without_a_site_lifts_the_small_one_in_it(at):
    """F74 (two private boards, already routed, placed again from scratch): the small parts, placed first, took the room
    of the large ones. These were left where they were, and since no one counted on them, the others went on top: 14
    overlaps on one of the boards. Now the large part takes its site and the small one looks for another."""
    from kicad_placement.place import place
    board = _f74_board(**at)
    done, placed, no_room = place(board, {})
    why = {c.ref: c.reason for c in placed}
    assert no_room == [] and verify(done).overlaps == [] and set(why) == {"C1", "R1"}
    hs = done.by_ref()
    assert hs["R1"].y < 11 < 12.4 < hs["C1"].y and "R1 needed the room" in why["C1"]


def test_f74_what_does_not_fit_beside_the_board_changes_nothing():
    """F74: with room for only one of the two, and R1 beside the board, the one placed is the same as before."""
    from kicad_placement.place import place
    done, placed, no_room = place(_f74_board(pocket=False), {})
    assert (no_room, [c.ref for c in placed]) == (["R1"], ["C1"]) and verify(done).overlaps == []


def test_f74_a_part_that_stays_for_lack_of_a_site_is_an_obstacle():
    """F74: with room for only one, and C1 there without a site that meets its rules, C1 stays where it was and R1, that
    went on top of it, does not: the report tells both."""
    from kicad_placement.place import place
    board, rep = _f74_board(c1=(14.5, 10.0, 0.0), pocket=False), {}
    rules = {"constraints": [{"type": "zone", "refs": ["C1"], "rect": [1, 1, 5, 5]}]}
    done, placed, no_room = place(board, rules, report=rep)
    assert no_room == ["C1", "R1"] and not placed and verify(done).overlaps == []
    assert "it stays where it was, and the others go round it" in rep["no_room"]["C1"]
    assert done.by_ref()["C1"] == board.by_ref()["C1"] and "stays" not in rep["no_room"]["R1"]


# ------------------------------------------------------------------ F75

def _f75_board(*parts, types=("output", "bidirectional", "input", "bidirectional"), far=("input", "input")):
    """U1, with LINE, A, B and S on its right side, and U2 25 mm away, with OUT and X; `parts` between them."""
    def ic(ref, x, at, nets, kinds):
        pads = [Pad(str(i + 1), n, at, 16.0 + 1.27 * i, 1.5, 0.6, 0, "rect", "smd", ("F.Cu",), pin_type=k)
                for i, (n, k) in enumerate(zip(nets, kinds))]
        pads += [Pad(str(i), "GND", 2 * x - at, 16.0 + 1.27 * (i - 5), 1.5, 0.6, 0, "rect", "smd", ("F.Cu",),
                     pin_type="power_in") for i in range(5, 9)]
        return Footprint(ref, "", "SOIC-8", x, 17.9, 0, "F", pads, box(x - 3.7, 15, x + 3.7, 20.8))
    u1 = ic("U1", 6, 8.7, ("LINE", "A", "B", "S"), types)
    u2 = ic("U2", 34, 31.3, ("OUT", "X", "", ""), far + ("passive", "passive"))
    return Board("f75", "0", [u1, u2, *parts], box(0, 0, 40, 40))


def _f75_homes(board, rules=None):
    from kicad_placement.verify import mark_homes
    return {h.ref: [f"{n} {ic}:{q} {why}" for n, ic, q, why in h.homes]
            for h in mark_homes(board, rules).footprints if h.homes}


@pytest.mark.parametrize("value, types, far, homes", [
    ("33", "output", "input", ["1 U1:1 drives"]),
    ("33R", "tri_state", "bidirectional", ["1 U1:1 drives"]),
    ("33", "input", "output", ["2 U2:1 drives"]),
    ("33", "bidirectional", "bidirectional", None),           # either end may drive it
    ("33", "output", "output", None),
    ("33", "open_collector", "input", None),
    ("1k", "output", "input", None),                          # it does not end the line
    ("0R", "output", "input", ["1 U1:1 drives"]),             # the place left for one (F80)
    ("R0402_4R7_1%_0.0625W", "output", "input", ["1 U1:1 drives"]),
    ("0R", "bidirectional", "input", None),
])
def test_f75_a_series_resistor_belongs_at_the_pin_that_drives_the_line(value, types, far, homes):
    b = _f75_board(_r("R1", "LINE", "OUT", 20, 30, value), types=(types, "input", "input", "input"), far=(far, "input"))
    assert _f75_homes(b).get("R1") == homes


def test_f75_the_series_resistor_goes_to_its_driver():
    """F75 (a private board): the 33 Ω in series with four clocks went 6, 11, 15 and 59 mm from the pins that drive
    them (the designer: 1.4 to 3.4), as any point of the line costs the same in track length. Now, 1.7 to 2.8 mm."""
    from kicad_placement.place import place
    done, placed, no_room = place(_f75_board(_r("R1", "LINE", "OUT", 28, 8, "33")), {})
    hs = done.by_ref()
    assert not no_room and hs["R1"].pads[0].polygon().distance(hs["U1"].pads[0].polygon()) < 1.2
    assert [c.reason for c in placed] == ["next to U1:1, which drives it"]


def test_f75_what_a_capacitor_joins_or_serves():
    """A capacitor between two pins of one IC goes at both (a bootstrap one, a differential filter); one to ground on
    the net of a single pin that reads it, at that pin. Not if the net has something else it may belong to."""
    between, filt = _r("C1", "A", "B", 20, 30, "100n"), _r("C2", "S", "GND", 20, 34, "1n")
    r2 = _r("R2", "S", "OUT", 24, 34, "1k")
    assert _f75_homes(_f75_board(between, filt, r2)) == {
        "C1": ["1 U1:2 joins", "2 U1:3 joins"], "C2": ["1 U1:4 serves"], "R2": ["1 C2:1 filters"]}       # R2: F82
    for other in (_r("Y1", "S", "OUT", 24, 38, "32.768k"), _r("L1", "S", "OUT", 24, 38, "10u"),
                  _r("C3", "S", "OUT", 24, 38, "100n"), _r("J1", "S", "OUT", 24, 38, "")):
        assert "C2" not in _f75_homes(_f75_board(filt, r2, other)), other.ref
    assert _f75_homes(_f75_board(filt, _r("C3", "S", "A", 24, 38, "100n"))) == {      # C3 joins two of its pins
        "C2": ["1 U1:4 serves"], "C3": ["1 U1:4 joins", "2 U1:2 joins"]}
    out = ("output", "bidirectional", "input", "output")
    assert "C2" not in _f75_homes(_f75_board(filt, r2, types=out))                    # a load on an output
    b = _f75_board(_r("C2", "X", "GND", 20, 34, "1n"))
    both = replace(b, footprints=[replace(h, pads=[replace(q, net="X") if q.net == "S" else q for q in h.pads])
                                  for h in b.footprints])
    assert _f75_homes(b) == {"C2": ["1 U2:2 serves"]} and not _f75_homes(both)         # two ICs read it


def test_f75_the_capacitors_go_to_their_pins():
    """F75 (private boards): the filter of an ADC input went 24 mm from its pin (the designer: 1.0), at the other end
    of its net; now 0.9. The bootstrap capacitor of a buck, 5.1 and 5.5 mm; now 2.7 and 1.7."""
    from kicad_placement.place import place
    b = _f75_board(_r("C1", "A", "B", 28, 8, "100n"), _r("C2", "S", "GND", 28, 34, "1n"), _r("R2", "S", "X", 28, 30, "1k"))
    done, placed, no_room = place(b, {})
    hs, why = done.by_ref(), {c.ref: c.reason for c in placed}
    gap = lambda c, p, q: hs[c].pads[p].polygon().distance(hs["U1"].pads[q].polygon())
    assert not no_room and max(gap("C1", 0, 1), gap("C1", 1, 2)) < 1.5 and gap("C2", 0, 3) < 1.5
    assert why["C1"] == "between the pins it joins, U1:2 and U1:3" and why["C2"] == "next to the pin it serves, U1:4"


def test_f75_the_rules_rule():
    """A "near" to something else, or a "decoupling" rule, says where the part goes; one to the same IC changes
    nothing, unless it puts the part at a pin already (F80)."""
    b = _f75_board(_r("R1", "LINE", "OUT", 20, 30, "33"), _r("C2", "S", "GND", 20, 34, "1n"))
    near = lambda a, o: {"constraints": [{"type": "near", "a": a, "b": o, "max": 3}]}
    assert set(_f75_homes(b)) == {"R1", "C2"} == set(_f75_homes(b, near("R1", "U1:1")))
    assert set(_f75_homes(b, near("R1", "U2"))) == {"C2"} == set(_f75_homes(b, near("U2:1", "R1:2")))
    assert set(_f75_homes(b, {"decoupling": {"C2": "U1:4"}})) == {"R1"}


def test_f75_a_resistor_in_series_with_a_gate():
    """F24 covers the resistor from a gate to ground; this is the one in series with it, that goes at the gate even
    when the other end drives the line. With two gates on the net, or something else that drives it, none."""
    b = _f24_board()
    assert _f75_homes(b) == {"R34": ["2 Q2:1 gate"]}
    two = replace(b, footprints=b.footprints + [_q("Q3", 30, 30, "FAN_G", "GND", "FAN_N")])
    assert not _f75_homes(two)
    driven = replace(b, footprints=[replace(h, pads=[replace(q, pin_type="output") if h.ref == "J1" else q
                                                     for q in h.pads]) for h in b.footprints]
                     + [_footprint("U9", 20, 5, [replace(_pad("1", 20, 5, "FAN_G"), pin_type="output")])])
    assert "R34" not in _f75_homes(driven)


@pytest.mark.parametrize("x, moves", [(12.5, False), (16.0, True)])
def test_f75_conservative_leaves_what_is_near_enough(x, moves):
    """In conservative mode a part that complied has to gain three times as much, as the cost counts its pin three
    times: without that, four capacitors 2.3 mm from their pins moved to 0.6 on a finished board."""
    from kicad_placement.place import place
    b = _f75_board(_r("C2", "S", "GND", x, 19.8, "1n"))         # 2.3 and 5.8 mm from its pin
    done, _, _ = place(b, {}, conservative=True)
    a, z = b.by_ref()["C2"], done.by_ref()["C2"]
    assert ((a.x, a.y, a.angle) != (z.x, z.y, z.angle)) == moves


def test_f75_a_pair_goes_to_the_pins_that_drive_it():
    """The two series resistors of a differential pair (F64) go as one part to the pins that drive the two lines."""
    from kicad_placement.pairs import find
    from kicad_placement.place import place
    b = _f75_board(_r("R1", "LINE", "OUT", 28, 6, "33"), _r("R2", "A", "X", 28, 8, "33"),
                   types=("output", "output", "input", "input"))
    names = {"LINE": "D_P", "A": "D_N", "OUT": "O_P", "X": "O_N"}
    b = replace(b, footprints=[replace(h, pads=[replace(q, net=names.get(q.net, q.net)) for q in h.pads])
                               for h in b.footprints])
    assert [(x.a, x.b) for x in find(b)] == [("R1", "R2")]
    done, placed, no_room = place(b, {})
    hs = done.by_ref()
    assert not no_room and max(hs[c].pads[0].polygon().distance(hs["U1"].pads[i].polygon())
                               for i, c in enumerate(("R1", "R2"))) < 2.0, [(c.ref, c.x, c.y, c.reason) for c in placed]


@missing_by
def test_f75_by1515():
    """On BY1515, the resistor in series with the fan's gate went 10.4 mm from it and the 100 nF across each
    thermocouple's input 4.9 mm from its pins (the designer: 1.4, 0.7); now 0.6 and 0.7 on the whole board."""
    homes = _f75_homes(read_board(BY), actions.read_rules(RULES_BY))
    assert homes["R9"] == ["2 Q3:1 gate"] and homes["C13"] == ["1 U4:4 joins", "2 U4:3 joins"]
    assert set(homes) == {"R3", "R6", "R9", "R11", "C13", "C14", "C16", "C17", "R17", "R18", "R19", "R20"}      # R1x: F82


# ------------------------------------------------------------------ F76

def _tie(ref, x, y, nets=("VIN", "SENSE"), angle=0.0, side="F"):
    """KiCad's NetTie-2_SMD_Pad0.5mm, as the reader gives it: two round pads 1 mm apart, with no courtyard."""
    pads = [Pad(n, net, x + dx, y, 0.5, 0.5, 0, "circle", "smd", (side + ".Cu",)) for n, net, dx in
            zip("12", nets, (-0.5, 0.5))]
    h = Footprint(ref, "", "NetTie:NetTie-2_SMD_Pad0.5mm", x, y, 0, side, pads, box(x - 1, y - 0.5, x + 1, y + 0.5),
                  no_courtyard=True, net_tie=True)
    return h.move_to(x, y, angle)


def _shunt(x=10, y=10, nets=("VIN", "VOUT")):
    pads = [Pad(n, net, x + dx, y, 1.5, 3, 0, "rect", "smd", ("F.Cu",)) for n, net, dx in zip("12", nets, (-3, 3))]
    return Footprint("R1", "10m", "R_2512", x, y, 0, "F", pads, box(x - 4, y - 1.8, x + 4, y + 1.8))


@pytest.mark.parametrize("name, attr, more, expected", [
    ("NetTie:NetTie-2_SMD_Pad0.5mm", "exclude_from_pos_files", "", True),                         # KiCad 6
    ("mine:kelvin", "exclude_from_bom", '(net_tie_pad_groups "1, 2")', True),
    ("mine:shunt_4_pads", "smd", '(net_tie_pad_groups "1, 2")', False),                           # a part: in the BOM
    ("mine:kelvin", "exclude_from_bom", "", False),
    ("NetTie:NetTie-2_SMD_Pad0.5mm", "exclude_from_bom",
     '(fp_rect (start -1 -1) (end 1 1) (stroke (width 0.05) (type solid)) (layer "F.CrtYd"))', False)])   # it asks for room
def test_f76_what_is_a_net_tie(name, attr, more, expected):
    from kicad_placement import sexpr
    from kicad_placement.kicad_pcb import _footprint as read_footprint
    h = read_footprint(sexpr.parse(f"""(footprint "{name}" (layer "F.Cu") (at 5 5) (attr {attr}) {more}
        (pad "1" smd circle (at -0.5 0) (size 0.5 0.5) (layers "F.Cu") (net 1 "A"))
        (pad "2" smd circle (at 0.5 0) (size 0.5 0.5) (layers "F.Cu") (net 2 "B")))"""))
    assert h.net_tie is expected and h.move_to(1, 2, 90).net_tie is expected


@pytest.mark.parametrize("ties, expected", [
    ([_tie("NT1", 20, 10, ("A", "B")), _tie("NT2", 20, 10.3, ("C", "D"))], True),       # four nets joined (a private board)
    ([_tie("NT1", 20, 10, ("A", "B")), _tie("NT2", 20, 10, ("C", "D"), 90)], True),     # crossed, no pad on a pad
    ([_tie("NT1", 20, 10, ("A", "B")), _tie("NT2", 21, 10, ("B", "C"))], False),        # they touch by B
    ([_tie("NT1", 20, 10, ("A", "B")), _tie("NT2", 20, 10.3, ("C", "D"), side="B")], False),
    ([_tie("NT1", 8.2, 10)], False),                 # between the pads of the shunt, touching VIN: how it is sensed
    ([_tie("NT1", 7.0, 10)], True),                  # SENSE on VIN, outside the net tie
    ([_tie("NT1", 11.6, 10)], True),                 # SENSE on VOUT
    ([_tie("NT1", 13.0, 10)], True),                 # VIN on VOUT
    ([_tie("NT1", 13.0, 10, side="B")], False)])
def test_f76_measure_sees_the_net_ties(ties, expected):
    """F76: `measure` did not look at the net ties at all, as they have no body: two of them, one on the other, joined
    four nets on a private board. Nothing is soldered on them, so what counts is their copper: under a part, or touching
    their own net, they are fine."""
    assert bool(overlaps(Board("f76", "0", [_shunt(), *ties], box(0, 0, 30, 20)))) is expected


@pytest.mark.parametrize("a, b, most", [("NT1", "R1", 0.3), ("NT1:1", "R1:1", 0.2)])
def test_f76_place_does_not_join_nets_with_a_net_tie(a, b, most):
    """F76: with two net ties to place at a shunt, both went to the same site, pad on pad. Between parts, "near" leaves
    them outside its courtyard; between pads, they have to go in."""
    from kicad_placement.place import place
    ties = [_tie("NT1", 24, 4), _tie("NT2", 24, 6, ("VOUT", "SENSE2"))]
    u1 = Footprint("U1", "", "", 20, 15, 0, "F", [_pad("1", 19, 15, "SENSE"), _pad("2", 21, 15, "SENSE2"),
                                                 _pad("3", 20, 17, "GND")], box(18, 14, 22, 18))
    rules = {"movable": ["NT1", "NT2"], "constraints": [
        {"type": "near", "a": a, "b": b, "max": most},
        {"type": "near", "a": a.replace("NT1", "NT2"), "b": b.replace(":1", ":2"), "max": most}]}
    done, placed, no_room = place(Board("f76", "0", [_shunt(), u1, *ties], box(0, 0, 30, 20)), rules, movable={"NT1", "NT2"})
    rep, hs = verify(done, rules), done.by_ref()
    assert {c.ref for c in placed} == {"NT1", "NT2"} and not no_room
    assert rep.overlaps == [] and [c["excess"] for c in rep.constraints] == [0, 0]
    inside = [any(p.polygon().intersects(hs["R1"].courtyard) for p in hs[r].pads) for r in ("NT1", "NT2")]
    assert inside == [":" in a] * 2


def test_f76_no_part_on_top_of_a_net_tie():
    """F76: nor did `place` see them as obstacles: C1 went on top of the net tie next to its pin."""
    from kicad_placement.place import place
    u1 = Footprint("U1", "", "", 10, 10, 0, "F", [_pad("1", 12, 10, "VCC", w=0.5, h=0.5), _pad("2", 8, 10, "GND"),
                                                 _pad("3", 8, 12, "SENSE")], box(7, 7, 12.5, 13))
    c1 = _footprint("C1", 20, 4, [_pad("1", 19.5, 4, "VCC", w=0.5, h=0.5), _pad("2", 20.5, 4, "GND", w=0.5, h=0.5)],
                    cy=box(19, 3.5, 21, 4.5))
    nt = _tie("NT1", 13.5, 10, ("SENSE", "A"))
    done, placed, _ = place(Board("f76", "0", [u1, nt, c1], box(0, 0, 30, 20)), {})
    assert [c.ref for c in placed] == ["C1"] and overlaps(done) == []
    assert not any(p.polygon().intersects(done.by_ref()["C1"].courtyard) for p in nt.pads)


def test_f76_a_part_does_not_turn_its_other_pad_onto_a_net_tie():
    """F76: R2 would turn to face U1, and its other pad would end up on the net tie it touches."""
    from kicad_placement.orient import orient
    u1 = _footprint("U1", 16, 10, [_pad("1", 14, 10, "A"), _pad("2", 18, 10, "GND"), _pad("3", 18, 12, "GND")],
                    cy=box(13, 8, 19, 13))
    r2 = _footprint("R2", 10, 10, [_pad("1", 9, 10, "A"), _pad("2", 11, 10, "GND")], cy=box(8, 9, 12, 11))
    turned = lambda *more: orient(Board("f76", "0", [u1, r2, *more], box(0, 0, 30, 20)), {})[0]
    assert turned().by_ref()["R2"].angle == 180
    beside = turned(_tie("NT1", 12, 10, ("GND", "AGND")))
    assert beside.by_ref()["R2"].angle != 180 and overlaps(beside) == []


def test_f76_a_net_tie_on_a_via_of_its_net():
    """F76: a pad half on a via of its net loses its solder down the hole; a net tie takes no solder."""
    via = Via(9.7, 10, 0.6, "VIN", loose=True)
    b = lambda h: Board("f76", "0", [h], box(0, 0, 30, 20), vias=[via])
    assert [v["ref"] for v in pads_on_vias(b(replace(_tie("R9", 10.5, 10), net_tie=False)))] == ["R9"]
    assert pads_on_vias(b(_tie("NT1", 10.5, 10))) == []
    assert [v["ref"] for v in pads_on_vias(b(_tie("NT1", 10.5, 10, ("X", "Y"))))] == ["NT1"]


def test_f76_conservative_does_not_break_a_rule_it_met_for_one_it_cannot():
    """F76: R1 is at U1, as a rule asks, and far from U2, where another wants it too. Conservative moved it halfway:
    nearer in all, but with both rules broken."""
    from kicad_placement.place import place
    ic = lambda ref, x, net: _footprint(ref, x, 10, [_pad("1", x, 9, net), _pad("2", x, 11, "GND"), _pad("3", x + 1, 9, "")],
                                        cy=box(x - 2, 8, x + 2, 12))
    r1 = _footprint("R1", 5, 7.2, [_pad("1", 4.5, 7.2, "A", w=0.5, h=0.5), _pad("2", 5.5, 7.2, "B", w=0.5, h=0.5)],
                    cy=box(4, 6.7, 6, 7.7))
    board = Board("f76", "0", [ic("U1", 5, "A"), ic("U2", 25, "B"), r1], box(0, 0, 30, 20))
    rules = {"constraints": [{"type": "near", "a": "R1", "b": "U1", "max": 0.4},
                             {"type": "near", "a": "R1", "b": "U2", "max": 0.4},
                             {"type": "outside", "rect": [6.1, 5.5, 20, 14.5], "refs": ["R1"], "margin": 0}]}
    broken = lambda b: [c["b"] for c in verify(b, rules).constraints if c["excess"] > 0]
    done, _, _ = place(board, rules, conservative=True)
    assert broken(board) == ["U2"] == broken(done)


# ------------------------------------------------------------------ F77

@pytest.mark.parametrize("extra, types, homes", [
    ((), "input", ["1 U1:4 reads"]),
    ((), "bidirectional", ["1 U1:4 reads"]),
    ((), "output", None),                                               # a load on an output
    ((), "open_collector", None),                                       # its pull-up
    ((), "power_in", None),
    ((("C9", "S", "GND", "100n"),), "input", ["1 U1:4 reads"]),         # the filter of the node
    ((("C9", "S", "A", "1n"),), "input", ["1 U1:4 reads"]),             # between two pins of U1
    ((("C9", "S", "OUT", "100n"),), "input", None),                     # in series: a signal comes in
    ((("TP1", "S", "", ""), ("D1", "S", "GND", "")), "input", ["1 U1:4 reads"]),
    ((("R9", "S", "OUT", "33"),), "input", None),                       # something strong holds the net
    ((("R9", "S", "OUT", "DNP"),), "input", None),
    ((("J1", "S", "GND", ""),), "input", None),
    ((("SW1", "S", "GND", ""),), "input", None),
    ((("Q1", "S", "GND", ""),), "input", None),
])
def test_f77_a_node_that_only_resistors_hold(extra, types, homes):
    b = _f75_board(_r("R1", "S", "VIN", 20, 30, "10k"), _r("R2", "S", "GND", 20, 34, "4k7"),
                   *(_r(r, p, q, 26, 26 + 3 * i, v) for i, (r, p, q, v) in enumerate(extra)),
                   types=("input", "input", "input", types))
    got = _f75_homes(b)
    assert (got.get("R1"), got.get("R2")) == (homes, homes)


def test_f77_what_is_such_a_node():
    """Not one resistor alone (to a supply: F80), nor with two pins that read the net, nor a supply or a feedback pin, and a resistor
    between two such nodes goes at neither. The inverting input of an op amp is one, and so is a three-pin IC's."""
    r1, r2 = _r("R1", "S", "VIN", 20, 30, "10k"), _r("R2", "S", "GND", 20, 34, "10k")
    assert not _f75_homes(_f75_board(r1))
    assert not _f75_homes(_f75_board(r1, _r("R2", "S", "GND", 20, 34, "470")))        # below NODE_OHMS
    rename = lambda b, a, z: replace(b, footprints=[replace(h, pads=[replace(q, net=z) if q.net == a else q
                                                                     for q in h.pads]) for h in b.footprints])
    assert not _f75_homes(rename(_f75_board(r1, r2), "X", "S"))                       # U2 reads it too
    assert not _f75_homes(rename(_f75_board(r1, r2), "S", "+3V3"))
    assert not _f75_homes(rename(_f75_board(r1, r2), "S", "VFB"))                     # F8
    b = _f75_board(r1, r2, _r("R3", "S", "X", 20, 26, "10k"), _r("R4", "X", "GND", 20, 22, "10k"))
    assert _f75_homes(b) == {"R1": ["1 U1:4 reads"], "R2": ["1 U1:4 reads"], "R4": ["1 U2:2 reads"]}
    amp = _f75_board(r1, _r("R2", "S", "A", 20, 34, "10k"), _r("C9", "S", "A", 20, 38, "100p"),
                     types=("input", "output", "input", "input"))                     # an op amp and its feedback
    assert _f75_homes(amp) == {"R1": ["1 U1:4 reads"], "R2": ["1 U1:4 reads"], "C9": ["1 U1:4 joins", "2 U1:2 joins"]}
    small = _footprint("U3", 20, 10, [replace(_pad(n, 19 + i, 10, net), pin_type=k) for i, (n, net, k) in enumerate(
        (("1", "GND", "power_in"), ("2", "OUT2", "output"), ("3", "S", "input")))])
    b = rename(_f75_board(r1, r2), "S", "")
    b = replace(b, footprints=[h for h in b.footprints if h.ref[0] == "U"] + [r1, r2, small])
    assert _f75_homes(b) == {"R1": ["1 U3:3 reads"], "R2": ["1 U3:3 reads"]}          # a supervisor with three pins


def test_f77_the_resistors_go_to_the_pin_that_reads_them():
    """F77 (private boards): the pull-down and the series resistor of a boot pin went 32 and 34 mm from it, at the
    connector its other end comes from, and the divider of an ADC input 22 mm (the designers: 1.2 and 2.3; 5.2). For
    track length, a weak node and the line that feeds it are the same. Now 5.3 and 4.2, and 6.2."""
    from kicad_placement.place import place
    b = _f75_board(_r("R1", "S", "X", 28, 30, "10k"), _r("R2", "S", "GND", 28, 34, "10k"))
    done, placed, no_room = place(b, {})
    hs = done.by_ref()
    assert not no_room and max(hs[r].pads[0].polygon().distance(hs["U1"].pads[3].polygon()) for r in ("R1", "R2")) < 1.5
    assert {c.reason for c in placed} == {"next to the pin that reads its node, U1:4"}
    near = {"constraints": [{"type": "near", "a": "R1", "b": "U2", "max": 2}]}                    # the rules rule
    done, _, _ = place(b, near)
    assert set(_f75_homes(b, near)) == {"R2"} and not [c for c in verify(done, near).constraints if c["excess"] > 0]


@pytest.mark.parametrize("x2, moves", [(20.0, False), (10.8, True)])
def test_f77_conservative_moves_one_only_if_the_node_gets_shorter(x2, moves):
    """Two resistors side by side, 10 mm from the pin: with one of them at it, the track still has to go to the other.
    With the other one at the pin already, it is worth it."""
    from kicad_placement.place import place
    b = _f75_board(_r("R1", "S", "OTHER", 20, 21, "10k"), _r("R2", "S", "GND", x2, 19.8, "10k"))
    done, _, _ = place(b, {}, movable={"R1"}, conservative=True)
    a, z = b.by_ref()["R1"], done.by_ref()["R1"]
    assert ((a.x, a.y, a.angle) != (z.x, z.y, z.angle)) == moves


@missing_ina
def test_f77_prueba_ina():
    """The two dividers of PRUEBA_INA: from scratch, the node of one went from 5.8 to 1.5 mm of track (3.9 in the
    designer's placement), and that of the other from 2.7 to 1.1 (3.0)."""
    homes = _f75_homes(read_board(INA))
    assert {r: w for r, w in homes.items() if "reads" in w[0]} == {
        "R21": ["2 U5:5 reads"], "R22": ["1 U5:5 reads"], "R30": ["2 U7:1 reads"], "R31": ["1 U7:1 reads"]}


# ------------------------------------------------------------------ F78

def _f78_board():
    """U1, with four supply pins 0.4 mm apart on its left; C1, C3 and C4 tied to pins 1, 3 and 4, and C2, without a rule,
    of pin 2."""
    u1 = Footprint("U1", "IC", "QFN", 20, 20, 0.0, "F",
                   [_pin(str(i), f"V{i}", 17.6, 19.0 + 0.4 * i, "power_in", 0.8, 0.2) for i in range(1, 5)]
                   + [_pin("20", "GND", 22.4, 20.0, "power_in", 0.8, 0.2),
                      _pin("21", "IO", 22.4, 20.4, "bidirectional", 0.8, 0.2)], box(17.0, 17.0, 23.0, 23.0))
    parts = [_small(f"C{i}", "100n", (f"V{i}", "GND"), 0.48, (0.56, 0.62), (0.91, 0.46), at)
             for i, at in ((1, (30, 26, 0)), (3, (30, 30, 0)), (4, (30, 32, 0)), (2, (34, 26, 0)))]
    return Board("x", "", [u1, *parts], box(0, 0, 40, 40), clearances={"Default": 0.15})


F78_RULES = {"constraints": [{"type": "near", "a": f"C{i}:1", "b": f"U1:{i}", "max": 0.5} for i in (1, 3, 4)]}


def test_f78_a_rule_is_worth_a_detour():
    """F78 (one of 160 random boards): three capacitors at 0.5 mm from pins 1, 3 and 4, and a loose one on pin 2. The group
    search found how to meet the three rules, but the track of the loose one went round something, and it did not take
    it: C4 stayed at 0.82 mm."""
    from kicad_placement.place import place
    done, _, no_room = place(_f78_board(), F78_RULES)
    s = verify(done, F78_RULES).summary()
    assert no_room == [] and s["constraints_broken"] == 0
    assert (s["tracks_left_out"], s["overlaps"], s["decoupling_blocked"], s["fanout_crossings"], s["tight_passes"]) == (0,) * 5


def test_f78_the_capacitor_between_is_placed_with_them():
    """F78 (one of 60 random boards): three resistors in series, at 0.3, 0.5 and 0.5 mm from pins 1, 4 and 5, and the
    capacitor of pin 3, without a rule. Placed after them it had no room, so two rules stayed broken. There is no way of
    meeting the three: now only one is missed, by 0.07 mm."""
    from kicad_placement.place import place
    nets = ("S1", "V2", "V3", "S4", "S5")
    u1 = Footprint("U1", "IC", "QFN", 20, 20, 0.0, "F",
                   [_pin(str(i), n, 17.6, 18.8 + 0.4 * i, "power_in" if n[0] == "V" else "bidirectional", 0.8, 0.2)
                    for i, n in enumerate(nets, 1)]
                   + [_pin("20", "GND", 22.4, 20.0, "power_in", 0.8, 0.2),
                      _pin("21", "IO", 22.4, 20.4, "bidirectional", 0.8, 0.2)], box(17.0, 17.0, 23.0, 23.0))
    j1 = Footprint("J1", "CONN", "", 11.0, 20, 0.0, "F",
                   [_pin(str(k), f"X{i}", 11.0, 18.4 + 0.8 * k, "passive", 0.8, 0.3) for k, i in enumerate((1, 4, 5), 1)]
                   + [_pin("9", "GND", 11.0, 24, "passive", 0.8, 0.3)], box(10.4, 17.0, 11.6, 24.5))
    parts = [_small(ref, value, two, 0.48, (0.56, 0.62), (0.91, 0.46), at) for ref, value, two, at in (
        ("R1", "33", ("S1", "X1"), (30, 26, 0)), ("C3", "100n", ("V3", "GND"), (30, 30, 0)),
        ("R4", "33", ("S4", "X4"), (36, 32, 0)), ("R5", "33", ("S5", "X5"), (30, 34, 0)))]
    rules = {"anchors": ["J1"], "constraints": [{"type": "near", "a": f"R{i}:1", "b": f"U1:{i}", "max": mm}
                                                for i, mm in ((1, 0.3), (4, 0.5), (5, 0.5))]}
    done, _, no_room = place(Board("x", "", [u1, j1, *parts], box(0, 0, 40, 40), clearances={"Default": 0.15}), rules)
    s = verify(done, rules).summary()
    assert no_room == [] and s["constraints_broken"] == 1 and s["constraints_excess_mm"] < 0.1
    assert (s["tracks_left_out"], s["overlaps"], s["decoupling_blocked"], s["fanout_crossings"], s["tight_passes"]) == (0,) * 5


def test_f78_the_capacitors_of_the_pins_between():
    """F78 (a private board): the rules tied series resistors to the pins on both sides of a supply pin, and its capacitors,
    placed after them, had no way to it. Those of the pins beyond, or on another side, are not among them."""
    from kicad_placement.together import _among
    u1 = Footprint("U1", "IC", "QFN", 20, 20, 0.0, "F",
                   [_pin(str(i), f"N{i}", 17.6, 19.0 + 0.4 * i, "passive", 0.8, 0.2) for i in range(1, 6)]
                   + [_pin("6", "N6", 19.0, 22.4, "passive", 0.2, 0.8)], box(17.0, 17.0, 23.0, 23.0))
    of = {"C1": "U1:1", "C3": "U1:3", "C4": "U1:4", "C5": "U1:5", "C6": "U1:6", "C7": "U1:3", "C9": "U9:3"}
    hs = {"U1": u1, **dict.fromkeys(of)}
    assert _among(hs, {"U1:2", "U1:4"}, of) == ["C3", "C7"]
    assert _among(hs, {"U1:2", "U1:5"}, of) == ["C3", "C4", "C7"]
    assert _among(hs, {"U1:3"}, of) == [] == _among(hs, {"U1:2", "U9:4"}, of)


# ------------------------------------------------------------------ F79

def _f79_board(*parts, line="LINE", receiver="U1"):
    """J1 on the left edge, with the line on two of its pads (as a USB-C one), and its receiver 26 mm away."""
    def pads(x, *nets):
        return [_pin(str(i), n, x, 18.0 + 1.0 * i, "passive", 0.8, 0.4) for i, n in enumerate(nets, 1)]
    j1 = Footprint("J1", "", "", 4, 20, 0, "F", pads(6.0, line, "GND", line), box(1, 18, 6.6, 22))
    u1 = Footprint(receiver, "", "", 34, 20, 0, "F", pads(32.0, "LINE", "GND", "OUT"), box(31.4, 18, 37, 22))
    return Board("f79", "0", [j1, u1, *parts], box(0, 0, 40, 40))


def _esd(ref="D1", net="LINE", value="ESD5Z6.0T1G", at=(24, 30, 0), other="GND"):
    return _small(ref, value, (net, other), 0.7, (0.6, 0.6), (1.1, 0.6), at)


@pytest.mark.parametrize("value, library, it_is", [
    ("ESD5Z6.0T1G", "", True), ("LESD5D5.0CT1G", "", True), ("PESD3V3S1UB", "", True), ("D_TVS", "", True),
    ("SMBJ18CA", "", True), ("SMAJ440A", "", True), ("P6KE18CA", "", True), ("RClamp2271ZC", "", True),
    ("5V", "mine:TVS_SOD-523", True),
    ("SS14", "Diode_SMD:D_SMA", False), ("1N4148W", "", False), ("BZT52C5V1", "", False), ("SMBT3904", "", False)])
def test_f79_what_is_a_protection(value, library, it_is):
    from kicad_placement.verify import is_protection
    d = replace(_esd(value=value), library=library)
    assert is_protection(d) == it_is
    assert is_protection(replace(d, ref="CR1")) == it_is                              # a diode too, on some boards
    assert not is_protection(replace(d, ref="R1")) and not is_protection(replace(d, ref="J1"))
    assert not is_protection(replace(_esd(value=value, other="+5V"), library=library))        # not to ground


def test_f79_where_the_line_comes_in():
    """At its only connector (never a test point), whatever pad; behind a fuse, at the fuse; with a button on the line, at
    the button, that is what someone touches. With two connectors there is no telling. The rules rule."""
    tp = Footprint("TP1", "", "", 20, 10, 0, "F", [_pad("1", 20, 10, "LINE")], box(19, 9, 21, 11))
    assert _f75_homes(_f79_board(_esd(), tp)) == {"D1": ["1 J1:1 protects"]}
    assert _f75_homes(_f79_board(_esd(value="SS14"))) == {}
    assert _f75_homes(_f79_board(_esd(), receiver="J2")) == {}
    f1 = _r("F1", "IN", "LINE", 12, 20, "1A")
    assert _f75_homes(_f79_board(_esd(), f1, line="IN")) == {"D1": ["1 F1:2 protects"]}
    assert _f75_homes(_f79_board(_esd(), line="IN")) == {}
    sw = Footprint("SW1", "", "", 20, 10, 0, "F", [_pad("1", 18, 10, "LINE"), _pad("2", 22, 10, "GND")], box(17, 8, 23, 12))
    assert _f75_homes(_f79_board(_esd(), sw)) == {"D1": ["1 SW1:1 protects"]}
    near = lambda b: {"constraints": [{"type": "near", "a": "D1", "b": b, "max": 2}]}
    assert _f75_homes(_f79_board(_esd()), near("U1")) == {}
    assert _f75_homes(_f79_board(_esd()), near("J1")) == {"D1": ["1 J1:1 protects"]}


def test_f79_the_protection_goes_to_the_connector():
    """F79 (private boards): for track length, any point of the line costs the same, and the ESD diodes of two USB
    connectors went 50 to 76 mm from them, where they protect nothing, unless a rule tied each one. The designers put
    them at 0 to 5 mm on nearly all the finished boards looked at."""
    from kicad_placement.place import place
    b = _f79_board(_esd(), _r("R1", "LINE", "OUT", 26, 26, "1k"))
    far, = verify(b).protections
    assert (far["ref"], far["at"], far["far"]) == ("D1", "J1:3", True) and far["mm"] > 15
    assert verify(b).summary()["protections_far"] == 1
    assert [p for p in actions.problems(verify(b)) if p.startswith("protection D1 (LINE)")]
    done, placed, no_room = place(b, {})
    now, = verify(done).protections
    assert not no_room and now["mm"] < 1.5 and not now["far"] and verify(done).summary()["protections_far"] == 0
    assert next(c.reason for c in placed if c.ref == "D1").startswith("where the line it protects comes in, J1:")


def test_f79_one_with_several_lines_is_measured_too():
    """An array (USBLC6, RClamp…) is an anchor, with more than two pads: `measure` tells how far it is too."""
    u9 = Footprint("U9", "USBLC6-2SC6", "", 20, 30, 0, "F", [_pad("1", 18, 30, "LINE"), _pad("2", 20, 30, "GND"),
                                                             _pad("3", 22, 30, "OUT")], box(17, 28, 23, 32))
    x, = verify(_f79_board(u9)).protections
    assert (x["ref"], x["net"], x["at"], x["far"]) == ("U9", "LINE", "J1:3", True)
    assert not verify(_f79_board(u9.move_to(9.5, 23, 0))).protections[0]["far"]


# ------------------------------------------------------------------ F98

@pytest.mark.parametrize("value, it_is", [
    ("PUSB3F96X", True), ("D5V0H1B2LP-7B", True), ("SM712.TCT", True), ("SZSMF4L5.0AT3G", True), ("1.5KE33CA", True),
    ("SP3012-06UTG", True), ("IP4220CZ6", True), ("GSOT05C", True), ("AZ1045-04F.R7G", True), ("1.0SMBJ12A", True),
    ("MAX3232ESD+T", False), ("TPSM8S6C24MOYR", False), ("SMBJ5342B-TP", False), ("SMF10N65", False), ("SR560", False),
    ("SMF47A", True), ("SMF4754", False), ("BAT54S", False), ("BAR66", False), ("SS14", False), ("BZT52H-C5V1", False),
    ("SML-H12V8TT86", False)])
def test_f98_the_families_of_the_catalogues(value, it_is):
    """Half of the names of the catalogues were missing. Nor an RS-232 driver in a reel of its maker (ESD+T), a module, a
    Zener called SMBJ5xxx, a MOSFET, a rectifier or a clamp."""
    from kicad_placement.verify import is_protection
    assert is_protection(_esd(value=value)) == it_is
    assert not is_protection(replace(_esd(value="x"), library="Package_SO:TVSOP-14_3.6x4.4mm_P0.4mm", ref="U3"))


def test_f98_the_part_number_and_the_description_say_it_too():
    """A public board: the value is the voltage of the diode, "5V", its footprint D_0402, and only the MPN tells what it
    is. A description is looked at only on a diode: those of many ICs boast of their own protection."""
    from kicad_placement.verify import is_protection
    d = replace(_esd(value="5V"), library="Diode_SMD:D_0402_1005Metric")
    assert not is_protection(d) and is_protection(replace(d, part="D5V0H1B2LP-7B"))
    says = lambda text, ref="D1": is_protection(replace(d, ref=ref, description=text))
    assert says("Bidirectional transient-voltage-suppression diode") and says("TVS diode") and says("ESD protection diode")
    assert not says("RS-485 transceiver, 15 kV ESD protection", "U1") and not says("Schottky diode with surge protection")
    assert not says("RGB LED with ESD protection") and not says("Schottky diode")


def test_f98_the_fields_with_the_part_number():
    from kicad_placement.kicad_pcb import _part
    assert _part({"Value": "5V", "MPN": "D5V0H1B2LP-7B"}) == _part({"Manufacturer Part Number": " D5V0H1B2LP-7B "}) == "D5V0H1B2LP-7B"
    assert _part({"MPN": "~", "Mfr. Part #": "SMAJ12A"}) == _part({"Part Number": "X", "MPN": "SMAJ12A"}) == "SMAJ12A"
    assert _part({"LCSC Part": "C12345", "Supplier Part": "C12345", "MPN": ""}) == ""


def test_f98_the_part_number_is_read_from_the_board(tmp_path):
    f = tmp_path / "b.kicad_pcb"
    f.write_text('''(kicad_pcb (version 20241229) (net 0 "") (net 1 "LINE") (net 2 "GND")
      (footprint "Diode_SMD:D_0402" (layer "F.Cu") (at 5 5)
        (property "Reference" "D1") (property "Value" "5V") (property "MPN" "D5V0H1B2LP-7B") (property "Description" "a diode")
        (pad "1" smd rect (at -0.5 0) (size 0.5 0.5) (layers "F.Cu") (net 1 "LINE"))
        (pad "2" smd rect (at 0.5 0) (size 0.5 0.5) (layers "F.Cu") (net 2 "GND")))
      (gr_rect (start 0 0) (end 10 10) (layer "Edge.Cuts")))''', encoding="utf-8")
    d, = read_board(f).footprints
    assert (d.part, d.description) == ("D5V0H1B2LP-7B", "a diode")


def _f98_connector(ref, library, x, net="LINE"):
    return Footprint(ref, "", library, x, 6, 0, "F", [_pad("1", x, 5, net), _pad("2", x, 7, "GND")], box(x - 1, 4, x + 1, 8))


def test_f98_the_line_comes_in_through_a_part_in_series():
    """A link of 0 Ω, a shunt or a ferrite lets a discharge through as a fuse does; 22 Ω do not, and are a protection
    themselves; and nothing comes in by a part that goes to no connector."""
    at = lambda *parts, line="IN": _f75_homes(_f79_board(_esd(), *parts, line=line)).get("D1")
    for ref, value in (("R1", "0"), ("R1", "0R"), ("R1", "10m"), ("R1", "5 mΩ"), ("R1", "R010"), ("FB1", "600R@100MHz"), ("F1", "1A")):
        assert at(_r(ref, "IN", "LINE", 12, 20, value)) == [f"1 {ref}:2 protects"], value
    assert all(at(_r("R1", "IN", "LINE", 12, 20, value)) is None for value in ("22R", "10M", "1", "DNP", "0R DNP"))
    assert at(replace(_r("R1", "IN", "LINE", 12, 20, "0"), attributes=frozenset({"smd", "dnp"}))) is None
    assert at(_r("R1", "OTHER", "LINE", 12, 20, "0")) is None
    assert at(_r("R1", "OTHER", "LINE", 12, 20, "0"), line="LINE") == ["1 J1:1 protects"]              # straight at one, there
    two = _r("R1", "IN", "LINE", 12, 20, "0"), _r("R2", "IN", "LINE", 12, 30, "0")
    assert at(*two) is None                                                                            # either: it is asked


def test_f98_of_several_connectors_the_one_with_a_cable():
    """Between a USB connector and that of a module, the discharge comes in by the USB one. With two of them, or none that
    tells it, there is no telling."""
    usb, module = "Connector_USB:USB_C_Receptacle_HRO_TYPE-C-31-M-12", "Connector_JST:JST_PH_B2B-PH-K_1x02"
    at = lambda *libraries: _f75_homes(_f79_board(_esd(), *(_f98_connector(f"J{i}", x, 5 * i) for i, x in enumerate(libraries, 2)),
                                                  line="ELSE")).get("D1")
    assert at(module, usb) == ["1 J3:1 protects"] and at(usb, module) == ["1 J2:1 protects"]
    assert at(usb, usb) is None and at(module, module) is None and at(module) == ["1 J2:1 protects"]


def _f98_array(x, y, *nets, value="TPD4E05U06DQA"):
    pads = [_pad(str(i), x + 1.0 * i, y, n) for i, n in enumerate((*nets, "GND"), 1)]
    return Footprint("U9", value, "", x, y, 0, "F", pads, box(x, y - 1, x + len(pads) + 1, y + 1))


def test_f98_the_worst_line_of_an_array():
    """Each line is protected on its own: an array by the pad of one of them left the other 22 mm away, and nothing was
    said. Its supply pin does not count, that may be on a rail that comes in elsewhere."""
    j2 = _f98_connector("J2", "", 38, "OUT")
    x, = verify(_f79_board(_f98_array(8, 20, "LINE", "OUT"), j2)).protections
    assert (x["net"], x["at"], x["far"]) == ("OUT", "J2:1", True) and x["mm"] > 20
    x, = verify(_f79_board(_f98_array(8, 20, "LINE", "+5V"), _f98_connector("J2", "", 38, "+5V"))).protections
    assert (x["net"], x["at"][:3], x["far"]) == ("LINE", "J1:", False)
    x, = verify(_f79_board(_f98_array(8, 20, "+5V"), _f98_connector("J2", "", 38, "+5V"))).protections   # nothing else: it does
    assert (x["net"], x["at"], x["far"]) == ("+5V", "J2:1", True)


def test_f98_an_ic_before_the_protection_is_told():
    """A private board: a transistor 3.3 mm from the fuse, and the TVS at 8.5. It is not far, but the discharge meets the
    transistor first."""
    q1 = Footprint("Q1", "", "", 9, 20, 0, "F", [_pad("1", 9, 20, "LINE"), _pad("2", 9, 22, "GND"), _pad("3", 10, 22, "Y")], box(8, 19, 11, 23))
    b = _f79_board(_esd(at=(13, 20, 0)), q1)
    x, = verify(b).protections
    assert not x["far"] and x["after"]["pad"] == "Q1:1" and x["after"]["net"] == "LINE" and x["after"]["mm"] < x["mm"] - 1
    assert [p for p in actions.problems(verify(b)) if p.startswith("protection D1 after Q1:1 on LINE: ")]
    assert verify(b).summary()["protections_after"] == 1
    far = verify(_f79_board(_esd(at=(24, 30, 0)), q1))                                          # told once
    assert far.protections[0]["after"] and far.summary()["protections_after"] == 0 and far.summary()["protections_far"] == 1
    assert len([p for p in actions.problems(far) if p.startswith("protection D1")]) == 1
    for ok in (_f79_board(_esd(at=(8, 24, 0)), q1.move_to(16, 20, 0)),                        # the diode first
               _f79_board(_esd(at=(13, 20, 0)), replace(q1, ref="J5", library="Connector:X")),     # a connector is an entry too
               _f79_board(_esd(at=(13, 20, 0)), replace(q1, value="SM712"))):                       # another protection
        assert all(x["after"] is None for x in verify(ok).protections)


# ------------------------------------------------------------------ F80


@pytest.mark.parametrize("ref, library, it_is", [
    ("DC1", "easyeda2kicad:DC-IN-SMD_DC-045A-13A", True), ("U6", "x:DC-IN-TH_XKB_DC-005-2.5A-2.5-SMT", True),
    ("RJ2", "x:RJ45-TH_HR873168AE", True), ("TF1", "x:TF-SMD_TF-012", True), ("CE1", "x:CONN-SMD_HC-1.25-8PWT", True),
    ("TB201", "TerminalBlock:Altech_AK300_1x02_P5.00mm_45-Degree", True), ("W4", "x:PinHeader_1x02_P2.54mm_Vertical", True),
    ("USB1", "x:TYPEC-305", True), ("P3", "x:subclick", True), ("CON2", "", True), ("X1", "Connector_Card:odd", True),
    ("U1", "Package_TO_SOT_SMD:SOT-23-6", False), ("U2", "Package_SON:VSONP-8-1EP_5x6_P1.27mm", False), ("U3", "x:USBLC6-2SC6", False),
    ("U4", "usb-connector-board:SOT-223", False), ("C1", "usb-connector-board:C_0603", False), ("D1", "x:USB-C_TVS", False),
    ("Q1", "x:SOT-23", False), ("U5", "x:MOLEX_2.4GHZ_ANTENNA", False), ("SW1", "x:SW_SPST", False)])
def test_f100_a_connector_whatever_its_reference(ref, library, it_is):
    from kicad_placement.verify import _comes_in, is_connector
    h = _f98_connector(ref, library, 5)
    assert (is_connector(h), _comes_in(h)) == (it_is, it_is)


def test_f100_a_test_point_and_a_solder_jumper_bring_no_line_in():
    from kicad_placement.verify import _comes_in
    assert not any(_comes_in(_f98_connector(ref, "Connector_Pin:Pin_D1.0mm", 5)) for ref in ("TP1", "JP1"))


def test_f100_the_protection_of_a_jack_called_dc1():
    """A demo board: the TVS of its power jack was not measured, nor taken to it. Its line goes on to a header, that is for a
    panel; the jack is the one with a cable."""
    jack, panel = _f98_connector("DC1", "x:DC-IN-SMD_DC-045A-13A", 10), _f98_connector("Solarpower1", "x:HDR-TH_2P-P2.54-V-F", 15)
    b = _f79_board(_esd(), panel, jack, line="ELSE")
    x, = verify(b).protections
    assert x["at"] == "DC1:1" and _f75_homes(b)["D1"] == ["1 DC1:1 protects"]


def test_f100_a_connector_asks_for_no_decoupling():
    """A private board and a demo: nine supply pins of a USB1 and a USB701 were told as an IC's with no capacitor close."""
    def usb(ref, library):
        pads = [replace(_pad(str(i), 10 + i, 10, net), pin_type="power_in") for i, net in enumerate(("+5V", "GND", "+5V"), 1)]
        return Board("f100", "0", [Footprint(ref, "", library, 10, 10, 0, "F", pads, box(9, 8, 15, 12)),
                                   _r("C1", "+5V", "GND", 35, 35, "10u")], box(0, 0, 40, 40))
    pins = lambda *a: len(verify(usb(*a)).no_decoupling)
    assert pins("U1", "x:SOT-23") == 2 and pins("USB1", "x:SOT-23") == pins("U1", "x:USB-C-SMD_KH-TYPE-C-16P") == 0


@pytest.mark.parametrize("value, is_", [
    ("R0402_10K_1%_0.0625W_100PPM", 10e3), ("R0402_4R7_1%_0.0625W_200PPM", 4.7), ("R1206_91R_1%_0.25W_100PPM", 91),
    ("R0402_2K87_1%", 2870), ("R_0R_0402", 0), ("R_49R9_0402", 49.9), ("R_100k_0402", 100e3), ("R_0R001_0805", 0.001),
    ("RES_10k", 10e3), ("R100", 0.1), ("4k7", 4700), ("200R 1%", 200), ("47", 47), ("0R", 0),
    ("DNP", None), ("R0402_DNP", None), ("NCP15XH103F0SRC", None)])
def test_f80_a_value_with_the_name_of_a_library(value, is_):
    """F80: two libraries put the size before the value. "R0402_10K_1%" was read as 0.0402 Ω (R as the decimal point) and
    "R_10k_0402" as nothing: on one of KiCad's demos all its 591 resistors passed for filters of a supply (F56)."""
    from kicad_placement.verify import ohms
    assert ohms(value) == (is_ if is_ is None else pytest.approx(is_))


@pytest.mark.parametrize("value, other, extra, kind, homes", [
    ("909", "GND", (), "output", ["1 U1:4 sets"]),                       # a current limit, typed as an output
    ("44.2k", "GND", (), "passive", ["1 U1:4 sets"]),
    ("6k19", "GND", (("C9", "S", "GND", "1n"),), "passive", ["1 U1:4 sets"]),
    ("6k19", "GND", (("TP1", "S", "", ""),), "passive", ["1 U1:4 sets"]),
    ("10k", "VIN", (), "input", None),                                   # a pull-up
    ("NCP15XH103", "GND", (), "passive", None),                          # a thermistor goes where it measures
    ("6k19", "GND", (("R9", "S", "OUT", "33"),), "passive", None),
    ("6k19", "GND", (("J1", "S", "GND", ""),), "passive", None),
    ("6k19", "GND", (("Q1", "S", "GND", ""),), "passive", None),
    ("6k19", "GND", (), "power_out", None),
])
def test_f80_the_resistor_that_sets_a_pin(value, other, extra, kind, homes):
    b = _f75_board(_r("R1", "S", other, 20, 30, value), *(_r(r, p, q, 26, 26, v) for r, p, q, v in extra),
                   types=("input", "input", "input", kind))
    assert _f75_homes(b).get("R1") == homes


def test_f80_it_goes_to_its_pin():
    """F80 (a private board): the resistor of a current limit went 10 mm from its pin (the designer: 2.5; the other three
    like it, 0.9 to 1.1), as its ground pad finds ground anywhere. On 13 boards, 35 of 36 such resistors are within 3 mm."""
    from kicad_placement.place import place
    done, placed, no_room = place(_f75_board(_r("R1", "S", "GND", 28, 8, "909"), types=("input",) * 3 + ("passive",)), {})
    hs = done.by_ref()
    assert not no_room and hs["R1"].pads[0].polygon().distance(hs["U1"].pads[3].polygon()) < 1.2
    assert [c.reason for c in placed] == ["next to the pin it sets, U1:4"]


def test_f80_a_near_that_leaves_it_at_the_pin():
    """A "near" to a pin, of 2 mm or less, leaves the part at it already. Pulling harder than that took the room of its
    neighbours, and on a private board a capacitor five pins away was left without a route. Not one that
    names only the IC, nor a loose one: by itself, it would leave the part farther than with no rule."""
    b = _f75_board(_r("R1", "LINE", "OUT", 20, 30, "0R"), types=("output", "input", "input", "input"))
    near = lambda a, z, mm=1.5: {"constraints": [{"type": "near", "a": a, "b": z, "max": mm}]}
    for rules in (near("R1", "U1"), near("R1:1", "U1"), near("R1", "U1:1", 5)):
        assert _f75_homes(b, rules) == {"R1": ["1 U1:1 drives"]}
    assert not _f75_homes(b, near("R1", "U1:1")) and not _f75_homes(b, near("U1:1", "R1"))


# ------------------------------------------------------------------ F82

RC = ["1 C2:1 filters"]


@pytest.mark.parametrize("value, other, extra, kind, homes", [
    ("1k", "OUT", (), "input", RC),
    ("10k", "+3V3", (("C9", "+3V3", "GND", "100n"),), "bidirectional", RC), # the delay of a reset pin
    ("R_10R_0402", "OUT", (), "passive", RC),
    ("4R7", "OUT", (), "input", None),
    ("0R", "OUT", (), "input", None),
    ("DNP", "OUT", (), "input", None),
    ("1k", "OUT", (), "output", None),                                      # a load on an output
    ("1k", "OUT", (), "open_collector", None),
    ("1k", "OUT", (), "power_in", None),                                    # the decoupling of a filtered supply
    ("1k", "OUT", (("C9", "S", "GND", "100p"),), "input", ["1 C9:1 filters"]),              # the smallest
    ("1k", "OUT", (("C9", "S", "A", "1n"),), "input", RC),                  # between two pins of U1
    ("1k", "OUT", (("C9", "S", "X", "1n"),), "input", None),                # in series: a signal comes in
    ("1k", "OUT", (("TP1", "S", "", ""), ("D1", "S", "GND", ""), ("J1", "S", "GND", "")), "input", RC),
    ("1k", "OUT", (("R9", "S", "X", "33"),), "input", None),
    ("1k", "OUT", (("L1", "S", "X", "10u"),), "input", None),
    ("1k", "OUT", (("Q1", "S", "GND", ""),), "input", None),
    ("1k", "OUT", (("Y1", "S", "GND", ""),), "input", None),
    ("1k", "OUT", (("X1", "S", "GND", ""),), "input", None),
    ("1k", "OUT", (("F1", "S", "X", ""),), "input", None),
    ("1k", "LIT", (("LD1", "LIT", "GND", ""),), "input", None),             # an LED's resistor
    ("1k", "OUT", (("LD1", "OUT", "GND", ""),), "input", RC),               # an LED on a line does not make it one
])
def test_f82_the_resistor_of_an_rc(value, other, extra, kind, homes):
    b = _f75_board(_r("R1", "S", other, 20, 30, value), _r("C2", "S", "GND", 20, 34, "10n"),
                   *(_r(r, p, q, 26, 26 + 3 * i, v) for i, (r, p, q, v) in enumerate(extra)),
                   types=("input", "input", "input", kind))
    assert _f75_homes(b).get("R1") == homes


def test_f82_what_else_it_is_not():
    """In parallel with the capacitor of a shield, the resistor can be anywhere: 20 mm apart on a private
    board. The criteria of the pins go first. Between two capacitors, it goes at both. The rules rule."""
    c2 = _r("C2", "S", "GND", 20, 34, "10n")
    shield = _f75_board(_r("R1", "SH", "GND", 20, 30, "1M"), _r("C2", "SH", "GND", 20, 34, "1n"),
                        _r("J1", "SH", "GND", 26, 26, ""))
    assert "R1" not in _f75_homes(shield)
    line = _f75_board(_r("R1", "LINE", "S", 20, 30, "33"), c2)                                  # LINE is an output
    assert _f75_homes(line)["R1"] == ["1 U1:1 drives"]
    assert _f75_homes(_f75_board(_r("R1", "S", "GND", 20, 30, "10k"), c2))["R1"] == ["1 U1:4 sets"]
    b = _f75_board(_r("R1", "S", "X", 20, 30, "1k"), c2, _r("C3", "X", "GND", 20, 38, "1n"))
    assert _f75_homes(b)["R1"] == ["1 C2:1 filters", "2 C3:1 filters"]
    weak = replace(b, footprints=b.footprints + [_r("R2", "S", "GND", 26, 30, "10k")])          # F77: S is read by U1:4
    assert _f75_homes(weak)["R1"] == ["1 U1:4 reads"]
    near = lambda z: {"constraints": [{"type": "near", "a": "R1", "b": z, "max": 3}]}
    assert "R1" not in _f75_homes(b, near("U2")) and "R1" in _f75_homes(b, near("C2"))
    assert "R1" not in _f75_homes(replace(b, footprints=[replace(h, pads=[replace(q, net="VFB") if q.net == "S" else q
                                                                          for q in h.pads]) for h in b.footprints
                                                         if h.ref != "C3"]))                    # F8


def test_f82_it_goes_to_its_capacitor():
    """F82 (a private board): the resistors of three of the four RC filters of an ADC went 5, 19 and 20 mm from their
    capacitors, at the other end of the line (the designer: 1.9, 1.1 and 4.9). Now 2.8, 1.2 and 0.7."""
    from kicad_placement.place import place
    b = _f75_board(_r("R1", "S", "X", 28, 8, "1k"), _r("C2", "S", "GND", 28, 34, "1n"))
    done, placed, no_room = place(b, {})
    hs, why = done.by_ref(), {c.ref: c.reason for c in placed}
    assert not no_room and hs["R1"].pads[0].polygon().distance(hs["C2"].pads[0].polygon()) < 1.2
    assert why == {"C2": "next to the pin it serves, U1:4", "R1": "next to the capacitor it makes an RC with, C2:1"}


def test_f82_its_capacitor_goes_first():
    """The resistor, with its two nets on the board already, went before its capacitor, that then had to go where it
    could. Now the capacitor goes when it is the turn of the resistor, and the resistor next: with the resistor waiting
    for the turn of the capacitor, on a private board a decoupling capacitor lost its site."""
    from kicad_placement.place import _order
    from kicad_placement.verify import mark_homes
    b = mark_homes(_f75_board(_r("R1", "S", "X", 28, 8, "1k"), _r("C2", "S", "GND", 28, 34, "1n"),
                              _r("R5", "A", "OUT", 28, 12, "1k"), _r("R0", "A", "FAR", 28, 16, "1k")))
    hs = b.by_ref()
    order = lambda *refs, **asg: _order(b, {r: hs[r] for r in refs}, [hs["U1"], hs["U2"]], asg, {})
    assert order("R1", "C2", "R5", "R0") == ["R5", "C2", "R1", "R0"]
    assert order("R1", "R5", "R0") == ["R5", "R1", "R0"]                     # C2 is not placed in this run
    assert order("R1", "C2", "R5", "R0", C2="R0:1") == ["R5", "R1", "R0", "C2"]     # F35: C2 waits for R0


def test_f82_away_from_its_capacitor():
    """With a rule that keeps it 17 mm away from its capacitor, it is placed all the same, by its other end."""
    from kicad_placement.place import place
    b = _f75_board(_r("R1", "S", "X", 20, 38, "1k"), _r("C2", "S", "GND", 11.5, 19.8, "1n"))
    rules = {"constraints": [{"type": "zone", "refs": ["R1"], "rect": [28.5, 5, 39, 39]}]}
    done, _, no_room = place(b, rules, movable={"R1"})
    r1 = done.by_ref()["R1"]
    assert not no_room and not [c for c in verify(done, rules).constraints if c["excess"] > 0]
    assert r1.pads[1].polygon().distance(done.by_ref()["U2"].pads[1].polygon()) < 3


@pytest.mark.parametrize("at, moves", [((13.0, 21.8), False), ((22.0, 30.0), True), ((11.5, 21.5), False)])
def test_f82_conservative(at, moves):
    from kicad_placement.place import place
    b = _f75_board(_r("R1", "S", "FAR", *at, "1k"), _r("C2", "S", "GND", 12, 19.8, "1n"))
    done, _, _ = place(b, {}, movable={"R1"}, conservative=True)
    a, z = b.by_ref()["R1"], done.by_ref()["R1"]
    assert ((a.x, a.y, a.angle) != (z.x, z.y, z.angle)) == moves


def test_f82_conservative_counts_the_track_of_the_node():
    """At the pin of the node, with the capacitor 12 mm away: next to the capacitor its own track would be shorter, but
    not the node."""
    from kicad_placement.place import place
    b = _f75_board(_r("R1", "S", "FAR", 11.5, 21.0, "1k"), _r("C2", "S", "GND", 24, 19.8, "1n"))
    done, _, _ = place(b, {}, movable={"R1"}, conservative=True)
    a, z = b.by_ref()["R1"], done.by_ref()["R1"]
    assert (a.x, a.y, a.angle) == (z.x, z.y, z.angle)


@missing_ina
def test_f82_prueba_ina():
    """The three RC filters of PRUEBA_INA go to a connector, not to a pin. Placed with the whole board, one resistor
    went 14 mm from its capacitor (the designer: 1.6)."""
    from kicad_placement.place import place
    b = read_board(INA)
    rc = {"R27": "C16", "R32": "C17", "R36": "C18"}
    homes = _f75_homes(b)
    assert {r: homes[r] for r in homes if "filters" in homes[r][0]} == {r: [f"2 {c}:1 filters"] for r, c in rc.items()}
    away = replace(b, footprints=[h.move_to(h.x + 200, h.y, h.angle) if h.ref in rc else h for h in b.footprints])
    done, _, no_room = place(away, {}, movable=set(rc))
    hs = done.by_ref()
    mm = {r: hs[r].pads[1].polygon().distance(hs[c].pads[0].polygon()) for r, c in rc.items()}
    assert not no_room and max(mm.values()) < 2.0, mm


# ------------------------------------------------------------------ F83

ONLY = ["1 U1:1 only"]
OUT_J1 = ("J1", "OUT", "GND", "")


@pytest.mark.parametrize("value, kind, far, extra, homes", [
    ("33", "bidirectional", "OUT", (OUT_J1,), ONLY),                         # a line of a bus that leaves the board
    ("0R", "bidirectional", "OUT", (OUT_J1,), ONLY),                         # the place left for one
    ("120", "bidirectional", "OUT", (OUT_J1,), ONLY),
    ("1k", "bidirectional", "OUT", (OUT_J1,), None),                         # the protection of a pin
    ("DNP", "bidirectional", "OUT", (OUT_J1,), None),
    ("33", "input", "OUT", (OUT_J1,), None),
    ("33", "passive", "OUT", (OUT_J1,), None),                               # it does not say what it is
    ("33", "open_collector", "OUT", (OUT_J1,), None),
    ("33", "power_out", "OUT", (OUT_J1,), None),
    ("33", "output", "OUT", (OUT_J1,), ["1 U1:1 drives"]),                   # F75
    ("33", "bidirectional", "IN", (), ONLY),                                 # only an input
    ("0R", "bidirectional", "IN", (), None),                                 # a link: it may go at either end
    ("33", "bidirectional", "IO", (), None),                                 # either end may drive it
    ("33", "bidirectional", "IO", (("J1", "IO", "GND", ""),), None),
    ("33", "bidirectional", "NOWHERE", (), None),
    ("33", "bidirectional", "IN", (("SW1", "IN", "GND", ""),), None),
    ("33", "bidirectional", "IN", (("Q1", "IN", "GND", ""),), None),
    ("33", "bidirectional", "OUT", (OUT_J1, ("J2", "LINE", "GND", "")), None),              # a connector at each end
    ("33", "bidirectional", "OUT", (OUT_J1, ("TP1", "LINE", "", ""), ("D1", "OUT", "GND", "ESD5Z5.0T1G")), ONLY),
    ("33", "bidirectional", "OUT", (OUT_J1, ("U3", "OUT", "GND", "USBLC6-2SC6")), ONLY),    # a protection of 6 pads
    ("33", "bidirectional", "OUT", (OUT_J1, ("D3", "OUT", "GND", "BAT54S")), ONLY),
    ("33", "bidirectional", "OUT", (OUT_J1, ("RN1", "OUT", "+3V3", "4k7")), ONLY),
    ("33", "bidirectional", "OUT", (OUT_J1, ("U3", "OUT", "GND", "")), None),               # a pin without a type
    ("33", "bidirectional", "OUT", (OUT_J1, ("C1", "OUT", "GND", "10p")), ONLY),            # before F82
])
def test_f83_the_only_pin_that_can_drive_the_line(value, kind, far, extra, homes):
    """OUT reaches nothing but what `extra` has on it, IN an input of U2 and IO a bidirectional pin."""
    def part(ref, a, z, at, v):
        h = _r(ref, a, z, 26, at, v)
        more = 4 if ref in ("U3", "D3", "RN1") else 0
        return replace(h, pads=h.pads + [replace(h.pads[0], number=str(3 + k), net="", y=at + 1 + k)
                                         for k in range(more)])

    b = _f75_board(_r("R1", "LINE", far, 20, 30, value),
                   *(part(r, p, q, 24 + 3 * i, v) for i, (r, p, q, v) in enumerate(extra)),
                   types=(kind, "input", "input", "input"), far=("input", "bidirectional"))
    b = replace(b, footprints=[replace(h, pads=[replace(q, net={"OUT": "IN", "X": "IO"}.get(q.net, q.net))
                                                for q in h.pads]) if h.ref == "U2" else h for h in b.footprints])
    assert _f75_homes(b).get("R1") == homes


@pytest.mark.parametrize("line, far, homes", [
    ({"U1:1": "bidirectional"}, {}, ONLY),
    ({"U1:1": "bidirectional", "U2:1": "bidirectional"}, {}, None),                  # two on the same side
    ({"U1:1": "bidirectional"}, {"U2:1": "open_collector"}, None),                   # an interrupt
    ({"U1:1": "bidirectional"}, {"U2:1": "power_out"}, None),
    ({"U1:1": "bidirectional"}, {"U2:1": "tri_state", "U2:2": "tri_state"}, None),   # two chips drive it in turns
    ({"U1:1": "bidirectional"}, {"U2:1": "input", "U2:2": "input"}, ONLY),
])
@pytest.mark.parametrize("turned", [False, True])
def test_f83_what_else_drives_it(line, far, homes, turned):
    """A line from U1 to a connector, with other pins on it; the resistor, either way round."""
    ends = ("OUT", "LINE") if turned else ("LINE", "OUT")
    b = _f75_board(_r("R1", *ends, 20, 30, "33"), _r("J1", "OUT", "GND", 26, 24, ""))
    at = {**{k: ("LINE", t) for k, t in line.items()}, **{k: ("OUT", t) for k, t in far.items()}}
    pads = lambda h: [replace(q, net=at[k][0], pin_type=at[k][1]) if (k := f"{h.ref}:{q.number}") in at
                      else replace(q, net="") if q.net != "GND" else q for q in h.pads]
    b = replace(b, footprints=[replace(h, pads=pads(h)) if h.ref in ("U1", "U2") else h for h in b.footprints])
    assert _f75_homes(b).get("R1") == (homes and [homes[0].replace("1", "2", 1) if turned else homes[0]])


def _f83_line(at, value="33"):
    """The bidirectional pin 1 of U1 and a connector 28 mm away, with a resistor between them."""
    b = _f75_board(_r("R1", "LINE", "OUT", *at, value), _r("J1", "OUT", "GND", 37, 30, ""),
                   types=("bidirectional", "input", "input", "input"))
    return replace(b, footprints=[h for h in b.footprints if h.ref != "U2"])


def test_f83_a_near_rules():
    """A rule on the resistor is what counts, whatever it names: the parts with a "near" go before the decoupling, and
    at their pins they took the room of its capacitors on a private board."""
    b = _f83_line((20, 30))
    near = lambda a, z, mm: {"constraints": [{"type": "near", "a": a, "b": z, "max": mm}]}
    for rules in (near("R1", "U1", 1), near("U1", "R1", 5), near("R1", "U1:1", 5), near("R1", "J1", 3)):
        assert not _f75_homes(b, rules)
    assert _f75_homes(b, near("J1", "U1", 40)) == {"R1": ONLY}


def test_f83_it_goes_to_its_pin():
    """F83 (a private board): of the resistors in series between the pins of a processor and its connectors, placed
    without rules, one went 59 mm from its pin. Here it went 5.4 mm from it; now 0.6."""
    from kicad_placement.place import place
    done, placed, no_room = place(_f83_line((28, 8)), {})
    hs = done.by_ref()
    assert not no_room and hs["R1"].pads[0].polygon().distance(hs["U1"].pads[0].polygon()) < 1.2
    assert [c.reason for c in placed] == ["next to U1:1, the only pin that can drive its line"]


@pytest.mark.parametrize("at, moves", [((12.0, 16.0), False), ((15.5, 25.0), True)])
def test_f83_conservative(at, moves):
    from kicad_placement.place import place
    done, _, _ = place(_f83_line(at), {}, movable={"R1"}, conservative=True)
    r1 = done.by_ref()["R1"]
    assert ((r1.x, r1.y, r1.angle) != (*at, 0)) == moves


def _f83_aisle(start=11.3):
    """U1 with its supply pin and a bidirectional one facing an aisle for one part, that starts 5 mm from them: only its
    first site is still within 6 mm of the supply pin."""
    def pin(n, net, x, y, kind):
        return Pad(n, net, x, y, 1.0, 0.5, 0, "rect", "smd", ("F.Cu",), pin_type=kind)

    def wall(ref, x0, y0, x1, y1):
        x, y = (x0 + x1) / 2, (y0 + y1) / 2
        return Footprint(ref, "", "Block", x, y, 0, "F",
                         [Pad("1", "", x, y, 0.4, 0.4, 0, "rect", "smd", ("F.Cu",))], box(x0, y0, x1, y1))

    u1 = Footprint("U1", "", "SOT-23-5", 5, 20, 0, "F",
                   [pin("1", "VDD", 6.6, 20, "power_in"), pin("2", "SIG", 6.6, 21, "bidirectional"),
                    *(pin(str(i), "GND", 3.4, 16 + i, "power_in") for i in (3, 4, 5))], box(2.9, 18, 7.1, 22))
    walls = [wall("M1", 0.6, 0.6, 20, 17.9), wall("M2", 0.6, 22.1, 20, 39.4), wall("M3", 7.3, 18, start, 22),
             wall("M4", start, 17.9, 20, 19.55), wall("M5", start, 20.45, 20, 22.1), wall("M6", 0.6, 17.9, 2.8, 22.1)]
    return Board("f83", "0", [u1, *walls, _r("J1", "OUT", "GND", 37, 20.5, ""), _r("C1", "VDD", "GND", 30, 10, "100n"),
                              _r("R1", "SIG", "OUT", 30, 14, "33")], box(0, 0, 40, 40))


def test_f83_the_capacitor_of_a_rule_does_not_go_last():
    """A capacitor without a site within 5 mm of its pin went after every resistor, as a reserve. On a private board,
    the only one of a supply pin had a site left at 5.6 mm by chance, until a resistor went to its own pin (F83) and
    took it: 6.9 mm, and the pin without decoupling. With its pin said by a rule, it takes that site in its turn. Not
    without a rule: on another private board, that took a capacitor of another pin from 0.7 to 6.9 mm."""
    from kicad_placement.place import place
    b, rules = _f83_aisle(), {"decoupling": {"C1": "U1:1"}}
    done, placed, no_room = place(b, rules, movable={"C1", "R1"})
    hs, why = done.by_ref(), {c.ref: c.reason for c in placed}
    assert not no_room and verify(done, rules).no_decoupling == [] and hs["C1"].x < hs["R1"].x
    assert why["C1"] == "decoupling of U1:1: does not fit at ≤ 5 mm (centre to pin tip); as a reserve, 5.4 mm from U1:1"
    done, _, _ = place(b, {}, movable={"C1", "R1"})
    assert done.by_ref()["R1"].x < done.by_ref()["C1"].x


def test_f83_only_the_first_capacitor_of_the_pin():
    """A second one waits for the resistors, as before: here the wall before U1 is a large capacitor of that pin."""
    from kicad_placement.place import place
    b = _f83_aisle()
    c2 = replace(_r("C2", "VDD", "GND", 9.3, 20, "10u"), courtyard=box(7.3, 18, 11.3, 22))
    b = replace(b, footprints=[c2 if h.ref == "M3" else h for h in b.footprints])
    done, _, _ = place(b, {"decoupling": {"C1": "U1:1", "C2": "U1:1"}}, movable={"C1", "R1"})
    assert done.by_ref()["R1"].x < done.by_ref()["C1"].x


def test_f83_nor_where_it_would_not_decouple_its_pin():
    """With the aisle 1 mm farther, its first site is 6.9 mm from the pin: it waits. In `conservative` it stays where it
    was, as before."""
    from kicad_placement.place import place
    rules = {"decoupling": {"C1": "U1:1"}}
    done, _, _ = place(_f83_aisle(12.3), rules, movable={"C1", "R1"})
    assert done.by_ref()["R1"].x < done.by_ref()["C1"].x
    done, _, _ = place(_f83_aisle(), rules, movable={"C1", "R1"}, conservative=True)
    assert (done.by_ref()["C1"].x, done.by_ref()["C1"].y) == (30, 10)


# ------------------------------------------------------------------ F84

def _f84_part(ref, value, nets, at, w, h, d, pad):
    """A two-pad part `at` (x, y, angle): courtyard of ±`w` × ±`h`, pads of size `pad` at ±`d`."""
    pads = [Pad(n, net, x, 0, *pad, 0.0, "rect", "smd", ("F.Cu",)) for n, net, x in zip("12", nets, (-d, d))]
    return Footprint(ref, value, "", 0, 0, 0.0, "F", pads, box(-w, -h, w, h)).move_to(*at)


def _f84_cap(ref, net, at):
    return _f84_part(ref, "10u", (net, "GND"), at, 2.3, 1.15, 1.48, (1.15, 1.8))                # 1206


def _f84_ic(ref, x, y, pins):
    """`pins`: {number: (net, dx, dy, type)}."""
    pads = [Pad(n, net, x + dx, y + dy, 0.4, 0.4, 0.0, "rect", "smd", ("F.Cu",), pin_type=kind)
            for n, (net, dx, dy, kind) in pins.items()]
    return Footprint(ref, "", "", x, y, 0.0, "F", pads, box(x - 1.5, y - 1.5, x + 1.5, y + 1.5))


def _f84_input(monkeypatch, *more, drawn=(), ic="U1", kind="power_in", q="passive"):
    """Q1 passes +12V on to VIN, which feeds the IC, 20 mm away. On the sheet, C1 is drawn 10 mm from Q1 and 50 mm from
    the IC. `more`: other parts of VIN; `drawn`: where, {ref: x}; `kind`, `q`: the type of the pin of each on VIN."""
    from kicad_placement import schematic
    u1 = _f84_ic(ic, 30, 20, {"1": ("VIN", -1, 0, kind), "2": ("GND", 1, 0, "passive"), "3": ("A", 0, 1, "input")})
    q1 = _f84_ic("Q1", 10, 20, {"1": ("G1", -1, 1, "input"), "2": ("VIN", 1, 0, q),
                                "3": ("+12V", -1, -1, "passive")})
    c1 = _f84_cap("C1", "VIN", (20, 35, 0))
    at = {"C1": 0, "Q1": 10, ic: 50, **dict(drawn)}
    monkeypatch.setattr(schematic, "pins",
                        lambda b, h: {p.number: (at[h.ref], 0.0) for p in h.pads} if h.ref in at else None)
    return Board("x", "", [u1, q1, c1, *more], box(0, 0, 45, 45))


def _f84_owner(board):
    """→ (its owner in the schematic, the pads it may go to)."""
    from kicad_placement.verify import decoupling_pads, schematic_owner
    nets, c1 = board.nets(), board.by_ref()["C1"]
    return (schematic_owner(board, c1, "VIN", nets)[0],
            sorted(f"{h.ref}:{p.number}" for h, p in decoupling_pads(board, c1, "VIN", nets)[0]))


@pytest.mark.parametrize("ic, kind, owner, pads", [
    ("U1", "power_in", "U1", ["U1:1"]),
    ("M1", "power_in", "M1", ["M1:1"]),                 # a module: the type of the pin says it
    ("M1", "power_out", "M1", ["M1:1"]),                # the source of the net, before the switch
    ("U1", "unspecified", "U1", ["U1:1"]),              # without pin types, a U or an IC
    ("IC1", "", "IC1", ["IC1:1"]),
    ("TF1", "unspecified", "Q1", ["Q1:2"]),             # a card socket after a load switch
    ("U1", "input", "Q1", ["Q1:2"]),                    # it only senses the net
    ("U1", "passive", "Q1", ["Q1:2"]),
])
def test_f84_a_transistor_does_not_keep_the_capacitor_of_an_ic(monkeypatch, ic, kind, owner, pads):
    """F84 (a private board: the 10 µF of the two inputs of a power multiplexer, drawn by the transistors those come
    through, went to them, 13 and 4 mm from its pins; the designer, 0.6): with an IC that takes its supply from the net,
    the capacitor is not of the transistor that passes it on."""
    assert _f84_owner(_f84_input(monkeypatch, ic=ic, kind=kind)) == (owner, pads)


def test_f84_who_else_does_not_keep_it(monkeypatch):
    """Nor of a resistor network on the rail (KiCad's interf_u demo), drawn closer still. A connector does: what comes
    in there may need it. And between two ICs drawn as near one as the other, without the transistor, there is doubt.
    A transistor is not an IC, whatever the type of its pins."""
    from kicad_placement.verify import schematic_owner
    net = {"1": ("VIN", -1, 0, "passive"), "2": ("A", 1, 0, "passive"), "3": ("B", 0, 1, "passive")}
    rn = _f84_ic("RN1", 40, 40, net)
    assert _f84_owner(_f84_input(monkeypatch, rn, drawn={"RN1": 5})) == ("U1", ["U1:1"])
    assert _f84_owner(_f84_input(monkeypatch, kind="input", q="power_in")) == ("Q1", ["Q1:2"])
    b = _f84_input(monkeypatch)                          # the IC on another sheet: only the transistor is drawn by it
    away = [replace(h, sheet="/other/") if h.ref == "U1" else h for h in b.footprints]
    assert _f84_owner(replace(b, footprints=away))[0] == "Q1"
    j1 = _f84_ic("J1", 40, 40, net)
    assert _f84_owner(_f84_input(monkeypatch, j1, drawn={"J1": 5})) == ("J1", ["J1:1"])
    u2 = _f84_ic("U2", 40, 40, {**net, "1": ("VIN", -1, 0, "power_in")})
    b = _f84_input(monkeypatch, u2, drawn={"U2": 55})
    assert schematic_owner(b, b.by_ref()["C1"], "VIN", b.nets()) == (None, ("U1", "U2"))


def test_f84_the_capacitor_goes_to_the_ic(monkeypatch):
    from kicad_placement.place import pin_gap, place
    done, placed, no_room = place(_f84_input(monkeypatch), {}, movable={"C1"})
    hs = done.by_ref()
    assert not no_room and [c.reason for c in placed] == ["decoupling of U1:1"]
    assert pin_gap(hs["C1"], hs["U1"], "1") < 1.0


def _f84_untangle(monkeypatch, away=None, top=7):
    """U1's pin 2 (VIN) with its capacitor right below; its pin 3, at the corner, reads the node of the divider R1–R2,
    and the track to R1, below the capacitor, crosses the one to the capacitor. All around, other parts; the one above
    U1 starts at x = `top`. → (mm from C1 to its pin before and after `_untangle`, crossings before and after)."""
    from kicad_placement import place as P
    from kicad_placement.local_routing import Raster
    from kicad_placement.verify import fanout_crossings, mark_homes
    if away is not None:
        monkeypatch.setattr(P, "UNTANGLE_AWAY", away)

    def pin(n, net, x, y, w, h, kind="input"):
        return Pad(n, net, x, y, w, h, 0.0, "rect", "smd", ("F.Cu",), pin_type=kind)

    def wall(ref, x0, y0, x1, y1):
        x, y = (x0 + x1) / 2, (y0 + y1) / 2
        pads = [_pad(str(k), x, y + 0.6 * k, f"{ref}_{k}", w=0.4, h=0.4) for k in (-1, 0, 1)]
        return Footprint(ref, "", "", x, y, 0.0, "F", pads, box(x0, y0, x1, y1))
    u1 = Footprint("U1", "", "", 10, 10, 0.0, "F", [
        pin("1", "OUT", 9.65, 10.67, 0.4, 1.05, "power_out"), pin("2", "VIN", 10.35, 10.67, 0.4, 1.05, "power_in"),
        pin("3", "NODE", 11.15, 10.75, 0.6, 0.2), pin("4", "OV", 11.15, 10.25, 0.6, 0.2),
        pin("5", "GND", 8.85, 10.75, 0.6, 0.2, "power_in")], box(8.75, 9, 11.25, 11))
    r = [_f84_part(ref, value, nets, at, 1.68, 0.95, 0.91, (1.025, 1.4)) for ref, value, nets, at in (      # 0805
        ("R1", "63k", ("VIN", "NODE"), (13, 14.8, 180)), ("R2", "10k", ("NODE", "GND"), (26, 4, 0)))]
    parts = [u1, _f84_cap("C1", "VIN", (12.25, 12.55, 0)), *r, _f84_cap("C5", "OUT", (8.8, 13.8, 270)),
             wall("J1", 12.8, 6, 15, 9.9), wall("J2", top, 4.3, 12.7, 8.9)]
    b = mark_homes(Board("x", "", parts, box(0, 0, 30, 30)), {})
    done = {h.ref: P.Placed(h.ref, h.x, h.y, h.angle, "", "") for h in b.footprints if h.ref in ("C1", "R1")}
    out = P._untangle(b, b, done, set(done), {"C1": "U1:2"}, Raster(b), b.outline.buffer(-0.5), set(), set(),
                      lambda ref, f, rest: [])
    gap = [P.pin_gap(x.by_ref()["C1"], u1, "2") for x in (b, out)]
    return *gap, *(len(fanout_crossings(x, {"C1": "U1:2"})) for x in (b, out))


def test_f84_a_crossing_is_not_worth_the_place_of_a_capacitor(monkeypatch):
    """F84 (the same circuit on another private board: the capacitor, at 0.4 mm from its pin, was placed again with a
    resistor of the divider beside it, which took its site, and ended at 4.1 mm): a part that is not a capacitor does
    not drive one more than 2 mm from its pin. Here the resistor turns, and nothing crosses either."""
    before, after, crossed, left = _f84_untangle(monkeypatch)
    assert before < 0.5 and after < 0.5 and (crossed, left) == (1, 0)
    before, after, crossed, left = _f84_untangle(monkeypatch, away=math.inf)            # without the limit
    assert after - before > 2.0 and (crossed, left) == (1, 0)


def test_f84_a_step_back_is(monkeypatch):
    """With room above U1, the capacitor ends 1.3 mm farther: the pair is placed again, as before."""
    before, after, crossed, left = _f84_untangle(monkeypatch, top=9)
    assert 1.0 < after - before < 2.0 and (crossed, left) == (1, 0)


@pytest.mark.parametrize("other, assigned, mm", [
    ("R1", {"C1": "U1:1"}, 3.0), ("R1", {"C1": "U1:1", "R1": "U1:3"}, 3.0),
    ("C2", {"C1": "U1:1"}, 0.0),                # between two capacitors, their costs say which one gives way
    ("R1", {}, 0.0),                            # it decouples nothing
    ("R1", {"C1": "U9:1"}, 0.0), ("R1", {"C1": "U1:3"}, 0.0),        # a part that is missing, a pin on another net
])
def test_f84_which_capacitor_is_driven_away(other, assigned, mm):
    from kicad_placement.place import _driven_away
    u1 = _f84_ic("U1", 10, 10, {"1": ("VIN", 1, 0, "power_in"), "2": ("GND", -1, 0, "passive"),
                               "3": ("A", 0, 1, "input")})
    c1 = _f84_cap("C1", "VIN", (14, 10, 0))
    x = _f84_part(other, "1k", ("VIN", "A"), (14, 14, 0), 1.0, 0.5, 0.5, (0.5, 0.5))
    pair = c1.move_to(17, 10, 0), x.move_to(14, 10, 0)
    for p in (pair, pair[::-1]):
        assert _driven_away([u1, c1, x], p, assigned) == pytest.approx(mm)


# ------------------------------------------------------------------ F85

def _f85_board(at=((30, 24), (30, 26), (30, 28), (30, 30)), pitch=0.5):
    """U1, with D1 and D2 on two pins of its left side, that read a divider each (R1 and R2, R3 and R4), between two supply
    pins, the first with its 10 µF, C1, that does not move; the tops of the dividers come from J1."""
    u1 = Footprint("U1", "IC", "QFN", 20, 20, 0.0, "F",
                   [_pin("1", "D1", 17.6, 20 - pitch / 2, "input", 0.8, 0.2), _pin("2", "D2", 17.6, 20 + pitch / 2, "input", 0.8, 0.2),
                    _pin("3", "VA", 17.6, 19.25, "power_in", 0.8, 0.2), _pin("4", "GND", 22.4, 20, "power_in", 0.8, 0.2),
                    _pin("5", "VB", 17.6, 20.75, "power_in", 0.8, 0.2)],
                   box(17, 17, 23, 23))
    j1 = Footprint("J1", "CONN", "", 6, 20, 0.0, "F",
                   [_pin(str(k + 1), n, 6, 16 + 2.54 * k, "passive", 1.5, 1.5) for k, n in enumerate(("V1", "V2", "GND"))],
                   box(5, 14.5, 7, 22.6))
    c1 = _small("C1", "10u", ("VA", "GND"), 0.95, (1.0, 1.45), (1.7, 0.98), (14.9, 18.35, 180))
    rs = [_small(f"R{k + 1}", value, two, 0.48, (0.56, 0.62), (0.91, 0.46), (*at[k], 0)) for k, (value, two) in enumerate(
        (("47k", ("D1", "V1")), ("10k", ("D1", "GND")), ("47k", ("D2", "V2")), ("10k", ("D2", "GND"))))]
    return Board("x", "", [u1, j1, c1, *rs], box(0, 0, 40, 40), clearances={"Default": 0.15})


F85_RULES = {"anchors": ["J1", "C1"]}


def _f85_mm(board):
    """From R1 to R4 to the pin that reads each, in mm."""
    hs = board.by_ref()
    return [hs[f"R{k + 1}"].pads[0].polygon().distance(hs["U1"].pads[k // 2].polygon()) for k in range(4)]


def test_f85_the_dividers_of_neighbouring_pins_are_placed_at_once(monkeypatch):
    """F85 (a private board: four dividers read by four pins of a power multiplexer, 0.5 mm apart). One at a time, the
    first resistor stood in front of three of the pins, and those of the others ended up 5 to 7 mm away."""
    from kicad_placement import together
    from kicad_placement.place import place
    with monkeypatch.context() as m:
        m.setattr(together, "_readers", lambda *a: [])
        alone, _, _ = place(_f85_board(), F85_RULES)
    done, placed, no_room = place(_f85_board(), F85_RULES)
    was, now = _f85_mm(alone), _f85_mm(done)
    assert max(was) > 3.4 and max(now) < 2.4 and sum(now) < sum(was) - 1.0, (was, now)
    before, after = verify(alone, F85_RULES).summary(), verify(done, F85_RULES).summary()
    keys = ("overlaps", "tracks_left_out", "fanout_crossings", "tight_passes", "decoupling_blocked")
    assert no_room == [] and [after[k] for k in keys] == [before[k] for k in keys] == [0] * 5
    assert any("(placed together with" in c.reason and "one at a time, R1 was 3.4 mm from its pin" in c.reason for c in placed)


@pytest.mark.parametrize("limit, moved", [(None, ["R1", "R2", "R3", "R4"]), ("READ_GAIN", []), ("crossings", []), ("C2", [])])
def test_f85_what_the_search_may_move(limit, moved, monkeypatch):
    """F85: only the resistors are lifted, not the capacitor of a pin beside them; and a way that brings them less than READ_GAIN mm nearer, or with more tracks
    that cross, is not taken. On a private board, one brought six resistors 10 mm nearer with three crossings more."""
    from kicad_placement import together
    from kicad_placement.place import place
    solve, seen = together._Group.solve, []

    def noted(self, *how):
        best = solve(self, *how)
        if how[-1]:                                            # `reads`
            seen.append((sorted(self.refs), sorted(h.ref for h, was in zip(best or self.footprints, self.footprints)
                                                   if (h.x, h.y, h.angle) != (was.x, was.y, was.angle))))
        return best
    monkeypatch.setattr(together._Group, "solve", noted)
    board = _f85_board()
    c2 = _small("C2", "100n", ("VB", "GND"), 0.48, (0.56, 0.62), (0.91, 0.46), (30, 32, 0))
    if limit == "C2":
        board = replace(board, footprints=[*board.footprints, c2])
    elif limit == "READ_GAIN":
        monkeypatch.setattr(together, "READ_GAIN", 2.0)
    elif limit:
        n = iter([0])
        monkeypatch.setattr(together._Group, "crossings", lambda self, fps: next(n, 1))
    place(board, F85_RULES)
    assert seen == [(["R1", "R2", "R3", "R4"], moved)]


def test_f85_where_each_one_is_looked_for(monkeypatch):
    """F85: each one, all around its pin and as far as it is now, or where it is: R3 finds no other site, and the others
    are placed without it."""
    from kicad_placement import together
    from kicad_placement.place import place
    solve, sites, looked, seen = together._Group.solve, together._sites, {}, []

    def none_for_r3(board, nets, h, obst, raster, assigned, served, restr, cand, *a):
        looked.setdefault(h.ref, []).append(cand)
        s, fan = sites(board, nets, h, obst, raster, assigned, served, restr, cand, *a)
        here = (s[:, 0] == h.x) & (s[:, 1] == h.y) & (len(cand) < 200)                       # not on the first grid
        return (s[here] if h.ref == "R3" else s), fan

    def noted(self, *how):
        if not how[-1]:
            return solve(self, *how)
        with monkeypatch.context() as m:
            m.setattr(together, "_sites", none_for_r3)
            best = solve(self, *how)
        seen.append(({h.ref: (h.x, h.y) for h in self.footprints}, best and {h.ref: (h.x, h.y) for h in best}))
        return best
    monkeypatch.setattr(together._Group, "solve", noted)
    place(_f85_board(), F85_RULES)
    (was, now), = seen
    assert now and was["R3"] == now["R3"] and was["R1"] != now["R1"]
    for ref, y in (("R1", 19.75), ("R3", 20.25)):
        grid = looked[ref][0]
        lo, hi = grid.min(axis=0), grid.max(axis=0)
        reach = max(4.0, math.dist(was[ref], (17.6, y)) + 1.0)
        assert np.allclose((lo + hi) / 2, (17.6, y), atol=0.13) and np.allclose((hi - lo) / 2, reach, atol=0.26)
        assert min(np.diff(np.unique(grid[:, 0]))) == pytest.approx(0.25)
    fine = looked["R1"][-1]                                    # and then, the gaps of that grid
    assert np.ptp(fine[:, 0]) == pytest.approx(0.25) and min(np.diff(np.unique(np.round(fine[:, 0], 6)))) < 0.03


def _f85_groups(board, movable=("R1", "R2", "R3", "R4"), near=(), only=False):
    from kicad_placement.together import _readers
    from kicad_placement.verify import mark_homes
    b = mark_homes(board)
    nears = {h.ref: [("near",)] if h.ref in near else [] for h in b.footprints}
    got = _readers(b, set(movable), nears)
    return got if only else [(refs, sorted(pins)) for refs, _, pins, _ in got]


def test_f85_which_resistors_are_placed_at_once():
    """F85: those read by pins of one IC up to READ_NEXT mm apart, when one of them is far; the farthest first."""
    near = ((15.5, 19.4), (15.5, 20.0), (15.5, 20.6), (15.5, 21.2))
    assert _f85_groups(_f85_board(near)) == []                                               # all by their pins
    far = _f85_board((*near[:3], (12, 22)))
    (refs, at, pins, why), = _f85_groups(far, only=True)
    assert (refs[0], sorted(refs), sorted(pins)) == ("R4", ["R1", "R2", "R3", "R4"], ["U1:1", "U1:2"])
    assert (round(at.x, 3), round(at.y, 3)) == (17.6, 20.0) and why == "one at a time, R4 was 5.6 mm from its pin"
    assert _f85_groups(far, movable=("R1", "R2", "R3")) == []                                # R4 is not to be moved
    assert _f85_groups(far, movable=("R1", "R4")) == [(["R4", "R1"], ["U1:1", "U1:2"])]
    assert _f85_groups(far, near=("R4",)) == []                                              # its rule says where
    assert _f85_groups(far, near=("R1", "R2")) == []                                         # one pin only
    assert _f85_groups(far, movable=("R1", "R2", "R3", "R4", "U1")) == []                    # its pins may go elsewhere
    r5 = _small("R5", "33", ("VC", "X"), 0.48, (0.56, 0.62), (0.91, 0.46), (30, 30, 0))
    pin = _pin("6", "VC", 17.6, 21.0, "output", 0.8, 0.2)
    more = [replace(h, pads=[*h.pads, pin]) if h.ref == "U1" else
            replace(h, pads=[*h.pads, _pin("4", "X", 6, 26, "input")]) if h.ref == "J1" else h for h in _f85_board(near).footprints]
    b = replace(_f85_board(near), footprints=[*more, r5])
    assert _f85_groups(b, movable=("R1", "R2", "R3", "R4", "R5")) == []                      # far, but nothing reads it
    split = {h.ref: h for h in far.footprints}                                               # D2, on an IC on the back
    u1, back = split["U1"], ("B.Cu",)
    split["U1"] = replace(u1, pads=[q for q in u1.pads if q.net != "D2"])
    split["U2"] = replace(u1, ref="U2", side="B", pads=[replace(q, layers=back) for q in u1.pads if q.net != "D1"])
    assert _f85_groups(replace(far, footprints=list(split.values()))) == []
    assert len(_f85_groups(_f85_board((*near[:3], (12, 22)), pitch=1.0))) == 1
    assert _f85_groups(_f85_board((*near[:3], (12, 22)), pitch=1.1)) == []                   # not next to each other


def test_f85_a_row_of_pins_and_the_farthest_eight():
    """F85: the pins of a group may be a row, each up to READ_NEXT mm from the next, whatever their order; and no more
    than GROUP_WIDE resistors are placed at once, those that ended up farthest."""
    ys = {"1": 18.4, "2": 21.4, "3": 19.4, "4": 20.4, "5": 21.9}
    u1 = Footprint("U1", "IC", "QFN", 20, 20, 0.0, "F", [_pin(n, f"D{n}", 17.6, y, "input", 0.8, 0.2) for n, y in ys.items()]
                   + [_pin("9", "GND", 22.4, 20, "power_in", 0.8, 0.2)], box(17, 17, 23, 23))
    rs = [_small(f"R{2 * int(n) - 1 + k}", ("47k", "10k")[k], (f"D{n}", ("VIN", "GND")[k]), 0.48, (0.56, 0.62), (0.91, 0.46),
                 (16 - 2 * int(n) - k, y, 0)) for n, y in ys.items() for k in (0, 1)]
    got, = _f85_groups(Board("x", "", [u1, *rs], box(0, 0, 40, 40)), movable=[h.ref for h in rs])
    assert got == ([f"R{k}" for k in range(10, 2, -1)], [f"U1:{n}" for n in "12345"])


def _f86_board(net="BUCK_OUT", sw="SW", kind="output", *more):
    """U1, a buck at (20, 20), its GND, SW and VIN on the left as on a SOT-23-6 (pins 1 to 3), FB on the right (4);
    `more`: other pins of it. L1 (4.7 µH) from `sw`, a pin of type `kind`, to `net`, its output, with C2 and C3 (22 µF)
    and C4 (100 nF) on it; R1 (0 Ω) takes it on to +5V, where U2 is; C1 (10 µF) on VIN; R2 and R3, the divider of FB.
    The passives start in a pile below the board."""
    size = (1.0, 0.6)
    u1 = Footprint("U1", "BUCK", "SOT", 20, 20, 0.0, "F",
                   [_pin("1", "GND", 18.7, 19.05, "power_in", *size), _pin("2", sw, 18.7, 20, kind, *size),
                    _pin("3", "VIN", 18.7, 20.95, "power_in", *size), _pin("4", "FB", 21.3, 20.95, "input", *size),
                    *more], box(17.9, 18.3, 22.1, 21.7))
    u2 = Footprint("U2", "LOAD", "SOT", 34, 8, 0.0, "F",
                   [_pin("1", "+5V", 33, 8, "power_in"), _pin("2", "GND", 35, 8, "power_in"),
                    _pin("3", "X", 34, 9, "input")], box(32, 7, 36, 10))
    big = {"size": (1.0, 1.3), "pitch": 1.9}
    parts = [u1, u2, _two("L1", "4u7", 5, (sw, net), (1.2, 3.0), 3.2, y=46),
             _two("C1", "10u", 10, ("VIN", "GND"), **big), _two("C2", "22u", 14, (net, "GND"), **big),
             _two("C3", "22u", 18, (net, "GND"), **big), _two("C4", "100n", 22, (net, "GND")),
             _two("R2", "52k3", 28, (net, "FB")), _two("R3", "10k", 31, ("FB", "GND"))]
    if net != "+5V":
        parts.insert(-2, _two("R1", "0R", 25, (net, "+5V")))
    return Board("x", "", parts, box(0, 0, 40, 50))


def test_f86_the_output_of_a_converter_needs_no_power_name():
    """F86 (a private board: two bucks whose outputs, U3_VOUT and U4_VOUT, go on to the rail through a 0 Ω). A net was a
    supply by its name or by a power pin on it, and these have neither: their 22 µF were placed last, as plain parts,
    their ground 7.8 and 13.2 mm from the converter's. The output of a converter is the pad of its inductor away from
    the switch node, whatever its name: its bulk capacitors go there, the first one right after the inductor (F49)."""
    from kicad_placement.place import place
    done, placed, no_room = place(_f86_board(), {})
    order = [c.ref for c in placed]
    why = {c.ref: c.reason for c in placed}
    assert no_room == [] and why["C2"].startswith("decoupling of L1:2") and why["C3"].startswith("decoupling of L1:2")
    assert order.index("C1") < order.index("L1") < min(order.index("C2"), order.index("C3"))
    assert max(order.index("C2"), order.index("C3")) < min(order.index(r) for r in ("C4", "R1", "R2", "R3"))
    rep = verify(done)
    (loop,) = rep.loops
    assert loop["output"] in ("C2", "C3") and loop["output_mm"] <= 2.6                       # 3.45 mm before
    s = rep.summary()
    assert (s["overlaps"], s["decoupling_blocked"]) == (0, 0)


def test_f86_only_the_bulk_capacitors_of_a_converters_output():
    """F86: not the 100 nF (the inductor is no pin that needs it: a plain part, as before), nor a capacitor on the
    switch node (a snubber), nor one behind an inductor that no converter drives (a filter), nor one a "near" ties to
    something else (F34); and never without the inductor on the board, which is where they go."""
    from dataclasses import replace as rep
    from kicad_placement.place import _decoupling_of
    from kicad_placement.verify import converter_output, mark_not_decoupling, mark_switch
    b = _f86_board()
    snubber = _two("C5", "1u", 34, ("SW", "GND"))
    lc = [_two("L2", "4u7", 5, ("+5V", "AFTER"), (1.2, 3.0), 3.2, y=40), _two("C6", "22u", 14, ("AFTER", "GND"), y=40)]
    b = mark_switch(rep(b, footprints=b.footprints + lc))
    b = rep(b, footprints=b.footprints + [snubber])                          # after: on the switch node, it hides it
    nets, hs = b.nets(), b.by_ref()
    assert hs["L1"].switch_pads == ("1",) and hs["L2"].switch_pads == ()
    assert [n for n in ("BUCK_OUT", "SW", "AFTER", "+5V", "GND") if converter_output(n, nets)] == ["BUCK_OUT"]
    assert {c: _decoupling_of(hs[c], nets) for c in ("C2", "C3", "C4", "C5", "C6")} == \
        {"C2": "BUCK_OUT", "C3": "BUCK_OUT", "C4": None, "C5": None, "C6": None}
    near = mark_not_decoupling(b, {"constraints": [{"type": "near", "a": "C3", "b": "R1", "max": 1.0}]})
    assert _decoupling_of(near.by_ref()["C3"], near.nets()) is None
    alone = rep(b, footprints=[h for h in b.footprints if h.ref != "L1"])
    assert _decoupling_of(hs["C2"], alone.nets()) is None
    rf = [_two("L3", "4n7", 5, ("RFO", "RF1"), y=36), _two("C7", "DNP", 14, ("RF1", "GND"), y=36)]     # a matching
    u1 = b.by_ref()["U1"]                                                                            # network, no buck
    u1 = rep(u1, pads=[*u1.pads, _pin("5", "RFO", 21.3, 19.05, "output", 1.0, 0.6)])
    match = mark_switch(rep(b, footprints=[u1, *(h for h in b.footprints if h.ref != "U1"), *rf]))
    assert _decoupling_of(match.by_ref()["C7"], match.nets()) is None


def _f86_pads(board, ref="C2", net="+5V"):
    from kicad_placement.verify import decoupling_pads, mark_switch
    b = mark_switch(board)
    return [f"{h.ref}:{p.number}" for h, p in decoupling_pads(b, b.by_ref()[ref], net, b.nets())[0]]


@pytest.mark.parametrize("sw, kind", [("SW", "output"), ("SW", "power_out"), ("5V_SW", "passive")])
def test_f86_a_switch_node_that_looks_like_a_supply(sw, kind):
    """F86: many symbols draw SW as power_out, and some schematics call its net 5V_SW: it was taken for a supply, not
    for a switch node, the output was no converter's, and its bulk capacitors went to the load. The mark of the inductor
    (F47) tells. On nine such converters of finished boards, eight have them about 1 mm from the inductor."""
    from kicad_placement.place import place
    b = _f86_board("+5V", sw, kind)
    assert _f86_pads(b) == ["L1:2"] and _f86_pads(b, "C4") == ["U2:1"]                       # the 100 nF, to the load
    done, placed, no_room = place(b, {})
    why = {c.ref: c.reason for c in placed}
    (loop,) = verify(done).loops
    assert no_room == [] and why["C2"].startswith("decoupling of L1:2") and loop["output_mm"] <= 3.5


def test_f86_not_when_the_load_is_inside():
    """F86: a microcontroller's own converter, SW as power_out, back to its core supply (power_in): the load is inside,
    and the capacitors go at its pin, as with a radio's DC/DC (F55). On a small board, at the inductor, six more parts
    were left without room. A pin that only senses the output is no load."""
    assert _f86_pads(_f86_board("VCORE", "SW", "power_out", _pin("5", "VCORE", 21.3, 19.05, "power_in", 1.0, 0.6)),
                     net="VCORE") == ["U1:5"]
    sense = _pin("5", "+5V", 21.3, 19.05, "input", 1.0, 0.6)
    assert _f86_pads(_f86_board("+5V", "SW", "power_out", sense)) == ["L1:2"]
    supply = _pin("5", "+5V", 21.3, 19.05, "power_in", 1.0, 0.6)                # SW as an output: both, as before F86
    assert _f86_pads(_f86_board("+5V", "SW", "output", supply)) == ["U1:5", "L1:2"]


def test_f86_the_outputs_of_a_pmic_and_of_a_buck_grounded_below():
    """F86: the pin where a PMIC senses an output of its own is no load either (a tap, F49), with its SW pins as
    power_out: the output is still the inductor's. Without marks, only a switch node that does not look like a supply
    is seen: a board not marked yet, or a converter with its ground only on the pad below it (F49)."""
    from kicad_placement.verify import converter_output, mark_switch, switched_outputs
    outputs = lambda b, net: [f"{h.ref}:{p.number}" for h, p in switched_outputs(net, b.nets())]
    b = _f49_board()
    typed = [replace(q, pin_type="power_out") if q.net in ("SW1", "SW2") else q for q in b.by_ref()["U1"].pads]
    b = mark_switch(replace(b, footprints=[replace(h, pads=typed) if h.ref == "U1" else h for h in b.footprints]))
    assert b.by_ref()["U1"].taps == ("1", "7") and (outputs(b, "V1"), outputs(b, "V2")) == (["L1:2"], ["L2:2"])
    assert outputs(_f86_board("+5V"), "+5V") == ["L1:2"] and outputs(_f86_board("+5V", "5V_SW"), "+5V") == []
    for kind, seen in (("output", ["L1:2"]), ("power_out", [])):
        b = _f86_board("+5V", "SW", kind, _pin("5", "EN", 21.3, 19.05, "input", 1.0, 0.6))
        below = [replace(q, x=20.0, y=20.0) if q.net == "GND" else q for q in b.by_ref()["U1"].pads]
        b = mark_switch(replace(b, footprints=[replace(h, pads=below) if h.ref == "U1" else h for h in b.footprints]))
        assert b.by_ref()["L1"].loop is None and not converter_output("+5V", b.nets()) and outputs(b, "+5V") == seen


def test_f86_the_owner_is_the_converter(monkeypatch):
    """F86: the schematic draws an output capacitor nearest the pin where the converter senses its output: its owner is
    the converter, and it went to that pin. It goes to the converter's inductor on that net."""
    from kicad_placement import schematic
    from kicad_placement.verify import schematic_owner
    b = _f86_board("+5V", "5V_SW", "passive", _pin("5", "+5V", 21.3, 19.05, "passive", 1.0, 0.6))
    at = {"C2": 0, "U1": 10, "L1": 40, "U2": 90}
    monkeypatch.setattr(schematic, "pins",
                        lambda b, h: {p.number: (at[h.ref], 0.0) for p in h.pads} if h.ref in at else None)
    assert schematic_owner(b, b.by_ref()["C2"], "+5V", b.nets()) == ("U1", ())
    assert _f86_pads(b) == ["L1:2"]
    at.update(U1=90, U2=10)
    assert _f86_pads(b) == ["U2:1"]                                                         # drawn at the load: its own


@pytest.mark.parametrize("value, bead", [("BLM21PG121SN", True), ("MPZ1608S221A", True), ("MMZ1005", True),
                                         ("FBMH3216HM221NT", True), ("4u7", False), ("XGL4020-102M", False)])
def test_f86_a_bead_is_no_converter(value, bead):
    """F86: a ferrite bead with L as its reference (L1, a BLM21PG121SN, from a module's supply pin to +5V) is no
    converter's inductor: its other side is not an output for the capacitors to go to."""
    from kicad_placement.verify import is_ferrite, mark_switch
    b = _f86_board("+5V", "VSYS", "power_out")
    b = replace(b, footprints=[replace(h, value=value) if h.ref == "L1" else h for h in b.footprints])
    l1 = mark_switch(b).by_ref()["L1"]
    assert is_ferrite(l1) is bead and l1.switch_pads == (() if bead else ("1",)) and (l1.loop is None) is bead
    assert _f86_pads(b) == (["U2:1"] if bead else ["L1:2"])


# ------------------------------------------------------------------ F87

def _f87_board(value="1k", kinds=("output", "input"), extra=(), at=(20, 30), pads=(8, 8), refs=("U1", "U2")):
    """Pin 1 of U1 and pin 1 of U2, 23 mm away, on LINE; R1 from LINE to FAR. `extra`: more parts, (ref, net, net, how
    many pads, type of the first one, value); `pads`, how many U1 and U2 have; `refs`, how they are called."""
    b = _f75_board(_r("R1", "LINE", "FAR", *at, value), types=(kinds[0], "passive", "passive", "passive"),
                   far=(kinds[1], "passive"))
    nets = {"U1:1": "LINE", "U2:1": "LINE"}
    ics = [replace(h, ref=ref, pads=[replace(q, net=nets.get(f"{h.ref}:{q.number}", "GND" if q.number == "5" else ""))
                                     for q in h.pads[:n]])
           for h, n, ref in zip(b.footprints, pads, refs)]
    more = []
    for i, (ref, a, z, n, kind, v) in enumerate(extra):
        h = _r(ref, a, z, 14 + 5 * i, 36, v)
        first = replace(h.pads[0], pin_type=kind)
        more.append(replace(h, pads=[first, h.pads[1]] + [replace(first, number=str(3 + k), net="", y=first.y - 1 - k)
                                                          for k in range(n - 2)]))
    return replace(b, footprints=[h for h in (*ics, b.by_ref()["R1"], *more) if len(h.pads)])


SW1 = ("SW1", "FAR", "GND", 2, "passive", "")
BRANCH_1, BRANCH_2 = ["1 U1:1 branch"], ["1 U2:1 branch"]


@pytest.mark.parametrize("value, kinds, pads, homes", [
    ("1k", ("output", "input"), (8, 8), BRANCH_2),                    # at the pin that receives the line
    ("1k", ("input", "output"), (8, 8), BRANCH_1),
    ("1k", ("tri_state", "bidirectional"), (8, 6), BRANCH_2),
    ("1k", ("bidirectional", "input"), (6, 8), BRANCH_2),             # no output: at the input
    ("1k", ("bidirectional", "bidirectional"), (8, 6), BRANCH_2),     # nor inputs: at the smallest
    ("1k", ("passive", "passive"), (6, 8), BRANCH_1),
    ("1k", ("bidirectional", "bidirectional"), (8, 8), None),         # no telling which
    ("1k", ("output", "output"), (8, 6), None),
    ("1k", ("bidirectional", "open_collector"), (8, 6), None),        # a slow line
    ("0R", ("output", "input"), (8, 8), BRANCH_2),
    ("33", ("output", "input"), (8, 8), BRANCH_2),                    # not in series with its driver: a branch
    ("R010", ("bidirectional", "input"), (8, 8), None),               # it senses a current
    ("DNP", ("output", "input"), (8, 8), None),
    ("1k", ("output", "input"), (8, 0), None),                        # one IC: no line to hang from
])
@pytest.mark.parametrize("turned", [False, True])
def test_f87_the_branch_of_a_button(value, kinds, pads, homes, turned):
    b = _f87_board(value, kinds, (SW1,), pads=pads)
    if turned:
        b = replace(b, footprints=[replace(h, pads=[replace(h.pads[0], net="FAR"), replace(h.pads[1], net="LINE")])
                                   if h.ref == "R1" else h for h in b.footprints])
        homes = homes and [homes[0].replace("1", "2", 1)]
    assert _f75_homes(b).get("R1") == homes


@pytest.mark.parametrize("value, extra, homes", [
    ("1k", (("D1", "FAR", "GND", 2, "passive", "LED"),), BRANCH_2),
    ("1k", (("Q1", "FAR", "GND", 3, "passive", ""),), BRANCH_2),                         # the collector of a transistor
    ("49R9", (("C1", "FAR", "GND", 2, "passive", "100n"),), BRANCH_2),                   # the termination of the line
    ("1k", (("J1", "FAR", "GND", 6, "passive", ""),), BRANCH_2),                         # a header
    ("120", (("J1", "FAR", "GND", 6, "passive", ""),), ["1 U1:1 drives"]),       # in series: at its driver
    ("120", (("P3", "FAR", "GND", 6, "passive", ""),), ["1 U1:1 drives"]),
    ("1k", (("P3", "FAR", "GND", 6, "passive", ""),), BRANCH_2),
    ("1k", (("U3", "FAR", "GND", 6, "input", ""),), None),                               # the line goes on to an IC
    ("1k", (("U3", "FAR", "GND", 3, "output", ""),), None),                              # a supervisor of 3 pads
    ("1k", (("Y1", "FAR", "GND", 4, "output", ""),), None),                              # an oscillator
    ("1k", (SW1, ("U3", "FAR", "GND", 6, "passive", "USBLC6-2SC6")), BRANCH_2),          # with its protection
    ("1k", (SW1, ("C1", "FAR", "GND", 2, "passive", "100n")), BRANCH_2),                 # with its debounce capacitor
    ("1k", (SW1, ("C1", "LINE", "GND", 2, "passive", "100n")), None),                    # a slow line
    ("1k", (SW1, ("Q1", "LINE", "GND", 3, "open_collector", "")), None),                 # another one
    ("1k", (SW1, ("R2", "LINE", "+3V3", 2, "passive", "10k"), ("TP1", "LINE", "", 2, "passive", "")), BRANCH_2),
    ("1k", (SW1, ("U3", "LINE", "GND", 8, "input", "")), BRANCH_2),                      # the farthest from the output
])
def test_f87_where_the_branch_goes(value, extra, homes):
    assert _f75_homes(_f87_board(value, extra=extra)).get("R1") == homes


@pytest.mark.parametrize("ref, pads, kind, homes", [
    ("U2", 8, "passive", BRANCH_1), ("Y2", 4, "passive", BRANCH_1),                      # an oscillator drives its line
    ("U2", 4, "output", BRANCH_1), ("P2", 8, "passive", None), ("J2", 8, "passive", None),
    ("T2", 8, "passive", None), ("L2", 8, "passive", None), ("D2", 8, "passive", None), ("Q2", 8, "passive", None),
    ("SW2", 8, "passive", None), ("X2", 2, "passive", None),
])
def test_f87_what_is_at_the_other_end_of_the_line(ref, pads, kind, homes):
    """A line needs an IC at each end, or a supervisor or an oscillator of 3 or 4 pads; not a connector, a transformer, a
    choke or a double transistor, nor a crystal."""
    b = _f87_board(kinds=("bidirectional" if kind != "output" else "input", kind), extra=(SW1,), pads=(6, pads),
                   refs=("U1", ref))
    assert _f75_homes(b).get("R1") == homes


def test_f87_a_pull_up_is_no_branch():
    b = _f87_board("10k")
    b = replace(b, footprints=[replace(h, pads=[h.pads[0], replace(h.pads[1], net="+3V3")]) if h.ref == "R1" else h
                               for h in b.footprints])
    assert not _f75_homes(b)


def _f87_far_button(at):
    """The button 20 mm from the line, below U1."""
    b = _f87_board(extra=(SW1,), at=at)
    return replace(b, footprints=[h.move_to(6, 37, 0) if h.ref == "SW1" else h for h in b.footprints])


def test_f87_it_goes_to_the_line():
    """F87 (a private board): the 1 kΩ of the BOOT button hangs from a line of the Ethernet PHY that is a strap of the
    processor too. For track length any place between them is the same: it went to the button, and left a stub of
    49 mm on a 50 MHz line (the designer: 4.9)."""
    from kicad_placement.place import place
    done, placed, no_room = place(_f87_far_button((14, 30)), {}, movable={"R1"})
    hs = done.by_ref()
    assert not no_room and hs["R1"].pads[0].polygon().distance(hs["U2"].pads[0].polygon()) < 1.2
    assert [c.reason for c in placed] == ["at the line it branches from, by U2:1"]


@pytest.mark.parametrize("at, moves", [((10.0, 33.0), True), ((20.0, 16.5), False), ((28.0, 14.5), False)])
def test_f87_conservative(at, moves):
    """At the button it moves; halfway along the line it leaves no stub, however far the pin is, and stays."""
    from kicad_placement.place import place
    done, _, _ = place(_f87_far_button(at), {}, movable={"R1"}, conservative=True)
    r1 = done.by_ref()["R1"]
    assert ((r1.x, r1.y, r1.angle) != (*at, 0)) == moves


# ------------------------------------------------------------------ F88

def _f88_left_out():
    """Four capacitors at pins 0.4 mm apart, with rules that do not all fit, and a resistor whose track is left out."""
    u1 = Footprint("U1", "IC", "QFN", 20, 20, 0.0, "F",
                   [_pin("1", "S1", 17.6, 19.2, "bidirectional", 0.8, 0.2)]
                   + [_pin(str(i), f"V{i}", 17.6, 18.8 + 0.4 * i, "power_in", 0.8, 0.2) for i in range(2, 6)]
                   + [_pin("20", "GND", 22.4, 20.0, "power_in", 0.8, 0.2),
                      _pin("21", "IO", 22.4, 20.4, "bidirectional", 0.8, 0.2)], box(17.0, 17.0, 23.0, 23.0))
    j1 = Footprint("J1", "CONN", "", 14, 20, 0.0, "F",
                   [_pin("1", "X1", 14, 20, "passive", 0.8, 0.3), _pin("9", "GND", 14, 24, "passive", 0.8, 0.3)],
                   box(13.4, 17.0, 14.6, 24.5))
    parts = [_small(ref, value, nets, 0.48, (0.56, 0.62), (0.91, 0.46), (30, 24 + 2 * i, 0)) for i, (ref, value, nets) in
             enumerate([("R1", "33", ("S1", "X1"))] + [(f"C{k}", "100n", (f"V{k}", "GND")) for k in range(2, 6)], 1)]
    return Board("x", "", [u1, j1, *parts], box(0, 0, 40, 40), clearances={"Default": 0.15}), \
        {"anchors": ["J1"], "constraints": [{"type": "near", "a": f"C{k}:1", "b": f"U1:{k}", "max": 0.5}
                                            for k in range(2, 6)]}


def test_f88_a_way_that_frees_no_track_but_meets_the_rules_better(monkeypatch):
    """F88 (one of 240 random boards): four capacitors at 0.5 mm from pins 0.4 mm apart, and a track left out. The search
    for that track frees it in no way, but it lifts the parts around it, and finds how to leave them nearer to their
    rules: it was thrown away. On its own, without the searches for the broken rules, it leaves one broken instead of
    two, and by 0.11 mm instead of 1.38."""
    from kicad_placement import together
    from kicad_placement.place import place
    solve = together._Group.solve

    def last(self, for_pass, around, laid, hot, nudge, stay, *more):
        return solve(self, for_pass, around, laid, hot, nudge, stay, *more) if laid and stay else None
    board, rules = _f88_left_out()
    monkeypatch.setattr(together._Group, "solve", lambda self, *a, **k: None)
    before, _, _ = place(board, rules)
    monkeypatch.setattr(together._Group, "solve", last)
    done, placed, no_room = place(board, rules)
    was, s = verify(before, rules).summary(), verify(done, rules).summary()
    assert no_room == [] and (was["constraints_broken"], s["constraints_broken"]) == (2, 1)
    assert was["constraints_excess_mm"] > 1.3 and s["constraints_excess_mm"] < 0.2
    assert was["tracks_left_out"] == s["tracks_left_out"] == 1
    assert (s["overlaps"], s["decoupling_blocked"], s["fanout_crossings"], s["tight_passes"]) == (0,) * 4
    assert any("nearer to their rules; " in c.reason for c in placed)


@pytest.mark.parametrize("ways, moved", [((0.03,), 0), ((0.3,), 0.3), ((0.03, None), 0.03), ((None, 0.03), 0),
                                         ((0.03, None, 0.03), 0.03), ((0.03, 0.03, 0.03, 0.03), 0.12)])
def test_f88_a_few_hundredths_are_not_worth_it_unless_a_track_is_freed(monkeypatch, ways, moved):
    """F88: the searches for tracks left out leave a capacitor these mm nearer to its pin, or free a track (None). A few
    hundredths are not worth moving it, unless in the room they leave a later search frees a track: on a private board,
    asking for 0.1 mm there and then lost that track, and left the rules worse than before."""
    from kicad_placement import together
    from kicad_placement.place import place
    board, rules = _f88_left_out()
    monkeypatch.setattr(together._Group, "solve", lambda self, *a, **k: None)
    before, _, _ = place(board, rules)
    calls, hs = [], before.by_ref()
    gap = {f"C{k}": hs[f"C{k}"].pads[0].polygon().distance(hs["U1"].pads[k - 1].polygon()) for k in range(2, 6)}
    far = max(gap, key=gap.get)
    (x, y), (px, py) = ((q.x, q.y) for q in (hs[far].pads[0], hs["U1"].pads[int(far[1]) - 1]))
    in_the_way = together._in_the_way

    def fewer(*how):                                           # one part less each time: no group is searched twice
        g = in_the_way(*how)
        return g and (([far] + sorted({"R1", *gap} - {far}))[:5 - len(calls)], *g[1:])

    def last(self, for_pass, around, laid, hot, nudge, stay, *more):
        if not laid or not stay or len(calls) == len(ways):
            return None
        mm = ways[len(calls)]
        calls.append(mm)
        self.nearer, d = mm is not None, (mm or 0) / math.dist((x, y), (px, py))
        was = next(h for h in self.footprints if h.ref == far)
        new = was.move_to(was.x + d * (px - x), was.y + d * (py - y), was.angle)
        self.raster.lift(was)
        self.raster.put(new)
        return [new if h is was else h for h in self.footprints]
    monkeypatch.setattr(together._Group, "solve", last)
    monkeypatch.setattr(together, "_in_the_way", fewer)
    done, _, _ = place(board, rules)
    assert tuple(calls) == ways
    assert math.dist(*((b.by_ref()[far].x, b.by_ref()[far].y) for b in (before, done))) == pytest.approx(moved, abs=0.002)


def _f88_board(only=""):
    """Four parts at pins 0.5 mm apart, three of them (or `only` one) with a rule: 0.3 mm is less than two in a row allow."""
    u1 = Footprint("U1", "IC", "QFN", 20, 20, 0.0, "F",
                   [_pin("1", "S1", 17.6, 19.25, "bidirectional", 0.8, 0.2),
                    _pin("2", "V2", 17.6, 19.75, "power_in", 0.8, 0.2),
                    _pin("3", "V3", 17.6, 20.25, "power_in", 0.8, 0.2),
                    _pin("4", "S4", 17.6, 20.75, "bidirectional", 0.8, 0.2),
                    _pin("20", "GND", 22.4, 20.0, "power_in", 0.8, 0.2),
                    _pin("21", "IO", 22.4, 20.4, "bidirectional", 0.8, 0.2)], box(17.0, 17.0, 23.0, 23.0))
    j1 = Footprint("J1", "CONN", "", 14, 20, 0.0, "F",
                   [_pin("1", "X1", 14, 19.6, "passive", 0.8, 0.3), _pin("2", "X4", 14, 20.4, "passive", 0.8, 0.3),
                    _pin("9", "GND", 14, 24, "passive", 0.8, 0.3)], box(13.4, 17.0, 14.6, 24.5))
    parts = [_small(ref, value, nets, 0.48, (0.56, 0.62), (0.91, 0.46), (30, 24 + 2 * i, 0)) for i, (ref, value, nets) in
             enumerate([("R1", "33", ("S1", "X1")), ("C2", "100n", ("V2", "GND")), ("C3", "100n", ("V3", "GND")),
                        ("R4", "33", ("S4", "X4"))], 1)]
    return Board("x", "", [u1, j1, *parts], box(0, 0, 40, 40), clearances={"Default": 0.15}), \
        {"anchors": ["J1"], "constraints": [{"type": "near", "a": f"{ref}:1", "b": f"U1:{ref[1]}", "max": mm}
                                            for ref, mm in (("C2", 0.8), ("C3", 0.3), ("R4", 0.3)) if only in ref]}


def _f88_place(monkeypatch, at_the_end, only=""):
    """`place` with only the searches for one part at the end, by `at_the_end(solve, group, the rest)`."""
    from kicad_placement import together
    from kicad_placement.place import place
    solve = together._Group.solve

    def last(self, *how):
        assert not how[6] or len(self.group) == 1 and self.loose == []
        return at_the_end(solve, self, *how) if how[6] else None
    with monkeypatch.context() as m:
        m.setattr(together._Group, "solve", last)
        board, rules = _f88_board(only)
        done, placed, no_room = place(board, rules)
    assert no_room == []
    return verify(done, rules).summary(), {h.ref: (h.x, h.y, h.angle) for h in done.footprints}, \
        {c.ref: c.reason for c in placed}


def test_f88_the_parts_that_break_a_rule_are_looked_at_again_at_the_end(monkeypatch):
    """F88 (another of those boards): nothing looked again at the parts that broke a rule once the others were settled.
    On its own, that turns C3, 0.02 mm nearer to its pin, and in the room it leaves R4 goes from 1.06 mm of its pin to
    0.38. No part that meets its rule moves."""
    was, before, _ = _f88_place(monkeypatch, lambda *a: None)
    s, after, why = _f88_place(monkeypatch, lambda solve, group, *how: solve(group, *how))
    assert was["constraints_excess_mm"] > 0.8 and s["constraints_excess_mm"] < 0.2
    assert {ref for ref in after if after[ref] != before[ref]} == {"C3", "R4"}
    assert "R4 broke a rule, and now there is room" in why["R4"]
    assert (s["tracks_left_out"], s["overlaps"], s["decoupling_blocked"], s["fanout_crossings"]) == (0,) * 4


def test_f88_a_part_already_looked_at_on_its_own_is_looked_at_again(monkeypatch):
    """F88: a search is not made twice, but what was there the first time may have moved."""
    from kicad_placement import together
    expected = _f88_place(monkeypatch, lambda solve, group, *how: solve(group, *how))
    asked = []
    passes = [{"track": "C3:1 → U1:3", "between": ["C2:1", "R4:1"]}]                    # (it asks for them once)
    monkeypatch.setattr(together, "tight_passes", lambda *a: [passes.pop()] if passes else [])
    monkeypatch.setattr(together, "_in_the_pass",
                        lambda *a: asked.append(1) or (["C3"], box(17.5, 20, 17.7, 20.5), {"U1:3"}))
    assert _f88_place(monkeypatch, lambda solve, group, *how: solve(group, *how)) == expected and asked


def test_f88_at_the_end_nothing_moves_for_a_few_hundredths(monkeypatch):
    """F88: with a rule for C3 alone, those 0.02 mm would be all there is to gain, and it would still break it."""
    asked = []

    def as_always(solve, group, *how):
        asked.append(solve(group, *how))
        return asked[-1]
    before = _f88_place(monkeypatch, lambda *a: None, only="C3")
    assert _f88_place(monkeypatch, as_always, only="C3") == before
    assert any(asked) and before[0]["constraints_broken"] == 1


@pytest.mark.parametrize("ref, other, dx, dy", [("C3", "R4", 0, -0.3), ("R4", "C3", 0.15, 0)])        # C3 goes first
def test_f88_at_the_end_a_part_that_leaves_more_tracks_out_goes_back(monkeypatch, ref, other, dx, dy):
    """F88: each search sees only the tracks around its part. If it leaves more tracks out on the board, all is as it
    was: the parts, what is told of them, and what the next searches see. Here `other` comes nearer to its pin."""
    seen = []

    def put(group, was, x, y):
        moved = was.move_to(x, y, was.angle)
        group.raster.lift(was)
        group.raster.put(moved)
        return [moved if h is was else h for h in group.footprints]

    def run(bad):
        def at_the_end(solve, group, *how):
            hs = {h.ref: h for h in group.footprints}
            seen.append((group.group, group.raster.lab.copy(), how[5]))
            if group.group == [other]:
                return put(group, hs[other], hs[other].x + dx, hs[other].y + dy)
            return put(group, hs[ref], hs["C2"].x, hs["C2"].y) if bad else None            # on the pads of another one
        return _f88_place(monkeypatch, at_the_end)
    expected, before = run(False), seen[-1]
    assert [stay for g, _, stay in seen if g == [ref]] == [False, True]                    # (the second, F67's)
    assert run(True) == expected
    assert seen[-1][0] == before[0] == ["R4"] and (seen[-1][1] == before[1]).all()
    assert "now there is room" in expected[2][other] and "now there is room" not in expected[2][ref]


FREES, NEARER = (99.0, 0, 1.4), (50.0, 1, 0.5)                 # cost, tracks left out, mm its rules are missed by


@pytest.mark.parametrize("ways, stay, chosen, nearer", [
    ((NEARER,), True, NEARER, True),
    ((NEARER,), False, None, False),                           # only in the last search: another one may free the track
    ((FREES, NEARER), True, FREES, False), ((NEARER, FREES), True, FREES, False),               # to free it goes first
    (((50.0, 2, 0.5),), True, None, False),                    # one more left out
    (((50.0, 1, 1.4),), True, None, False),                    # no nearer: the parts do not move for that
    (((50.0, 1, 1.38),), True, (50.0, 1, 1.38), True),         # (if it was not worth it in all, they go back later)
    (((101.0, 1, 0.5),), True, None, False),                   # it costs more
    ((NEARER, (49.0, 1, 0.6)), True, (49.0, 1, 0.6), True),
])
def test_f88_which_way_is_kept(ways, stay, chosen, nearer):
    assert _f88_solve(ways, laid=True, stay=stay) == (chosen, nearer)


@pytest.mark.parametrize("ways, chosen", [
    ((NEARER,), NEARER), ((FREES,), FREES),
    (((50.0, 1, 1.39),), (50.0, 1, 1.39)),                     # (here too)
    (((50.0, 2, 0.5),), None),                                 # one more left out
    (((50.0, 2, 0.5), (60.0, 1, 0.6)), (60.0, 1, 0.6)),
    (((50.0, 1, 1.5),), None),                                 # farther
    (((101.0, 1, 0.5),), None),                                # it costs more
])
def test_f88_which_way_is_kept_for_a_part_at_the_end(ways, chosen):
    for stay in (False, True):
        assert _f88_solve(ways, alone=True, stay=stay) == (chosen, False)
    assert _f88_solve(((50.0, 2, 0.5),)) == ((50.0, 2, 0.5), False)       # the searches before that do not look at it


def _f88_solve(ways, **how):
    """The way chosen of these, and whether it is told as one nearer to its rules."""
    from kicad_placement import together
    g = object.__new__(together._Group)
    before = (100.0, 1, 1.4)
    g.footprints, g.refs, g.was, g.nearer = [SimpleNamespace(ref=before)], [], {}, False
    g.total = lambda fps, refs: (fps[0].ref[0], 0, 0, [], set(), fps[0].ref[1], (0, 0))
    g.broken = lambda fps: (2, fps[0].ref[2])
    g.ways = lambda *a: [[SimpleNamespace(ref=w)] for w in ways]
    best = g.solve(**how)
    assert g.vias == (how.get("laid") or how.get("alone") or False)
    return best and best[0].ref, g.nearer


# ------------------------------------------------------------------ F89

def _f89_bare(ref, x, y, pads, angle=0.0, nets=("VCC", "GND")):
    """A part whose footprint has no courtyard, as the reader gives it. `pads`: (x, y, width, height) from its centre."""
    from kicad_placement.model import assumed_courtyard
    h = Footprint(ref, "100nF", "", 0.0, 0.0, 0.0, "F",
                  [Pad(str(k + 1), nets[k] if k < len(nets) else "", *at, 0.0, "roundrect", "smd", ("F.Cu",), rratio=0.25)
                   for k, at in enumerate(pads)], None, no_courtyard=True)
    h.courtyard = assumed_courtyard(h)
    return h.move_to(x, y, angle)


_0402 = [(-0.48, 0, 0.56, 0.62), (0.48, 0, 0.56, 0.62)]                    # KiCad's; its courtyard: ±0.91, ±0.46
_0603 = [(-0.775, 0, 0.9, 0.95), (0.775, 0, 0.9, 0.95)]                    # KiCad's; its courtyard: ±1.48, ±0.73
_1206 = [(-1.475, 0, 1.15, 1.8), (1.475, 0, 1.15, 1.8)]
_SOT23 = [(-0.94, -0.95, 1.48, 0.6), (-0.94, 0.95, 1.48, 0.6), (0.94, 0, 1.48, 0.6)]
_QFP = [(x, y, 1.5, 0.3) for x in (-4.16, 4.16) for y in np.arange(-2.75, 3, 0.5)] + \
       [(x, y, 0.3, 1.5) for y in (-4.16, 4.16) for x in np.arange(-2.75, 3, 0.5)]


@pytest.mark.parametrize("pads, measured, placed", [
    (_0402, (0.86, 0.41), (0.91, 0.46)), (_0603, (1.325, 0.575), (1.475, 0.725)), (_1206, (2.3, 1.15), (2.3, 1.15)),
    (_SOT23, (1.93, 1.5), (1.93, 1.5)), (_QFP, (5.16, 5.16), (5.16, 5.16))])
def test_f89_the_outline_of_a_part_without_a_courtyard(pads, measured, placed):
    """Its pads and a margin: around a chip, the least (reference layouts have them at 0.2 mm from each other); for a new
    site, that of KiCad's own footprints."""
    h = _f89_bare("C1", 10, 20, pads)
    for g, (x, y) in ((h.courtyard, measured), (h.with_room().courtyard, placed)):
        assert g.bounds == pytest.approx((10 - x, 20 - y, 10 + x, 20 + y))


def test_f89_the_outline_turns_with_the_part_and_covers_its_body():
    """It was a box in the axes of the board: around a 0603 at 45°, 2.4 times as big. Only a part with pads on its four
    sides loses its corners: the hull of a SOT-23 would leave out two of its body (2.9 x 1.3 mm)."""
    from kicad_placement.model import assumed_courtyard
    flat, turned = (_f89_bare("C1", 10, 20, _0603, a) for a in (0.0, 45.0))
    assert assumed_courtyard(turned).area == pytest.approx(flat.courtyard.area, rel=1e-6)
    assert assumed_courtyard(turned).symmetric_difference(turned.courtyard).area < 1e-6
    assert _f89_bare("Q1", 0, 0, _SOT23).courtyard.contains(box(-0.65, -1.45, 0.65, 1.45))
    qfp = _f89_bare("U1", 0, 0, _QFP).courtyard
    assert qfp.contains(box(-3.5, -3.5, 3.5, 3.5)) and not qfp.contains(Point(4.8, 4.8))


def test_f89_chips_of_a_reference_layout_do_not_overlap():
    """A private board with the footprints of a reference design (25-12-2026): 160 of 245 have no courtyard, and chips at
    0.225 mm from each other came out as 73 overlaps, with the only one KiCad saw lost among them. `measure` tells which
    outlines are assumed, after the overlaps that are certain."""
    row = [_f89_bare(f"C{k + 1}", 5, 5 + k * (0.62 + 0.225), _0402) for k in range(4)]
    close = [_f89_bare("C8", 12, 5, _0402), _f89_bare("C9", 12, 5.7, _0402)]                    # 0.08 mm
    drawn = [_footprint(r, x, 15, [_pad("1", x, 15)], cy=box(x - 1, 14, x + 1, 16)) for r, x in (("U1", 5), ("U2", 6.99))]
    rep = verify(Board("f89", "0", row + close + drawn, box(0, 0, 30, 20)))
    assert [(o["a"], o["b"], o["assumed"]) for o in rep.overlaps] == [("U1", "U2", []), ("C8", "C9", ["C8", "C9"])]
    assert rep.overlaps[0]["mm2"] < rep.overlaps[1]["mm2"]
    out = actions.problems(rep)
    assert out[0] == "overlap U1–U2 0.02 mm²" and "C8 and C9 without a courtyard: outline assumed from the pads" in out[1]
    assert [w for w in rep.warnings if w.startswith("6 of 8 footprints have no courtyard (C1, C2, C3, C4, C8, C9)")]
    assert not [w for w in verify(Board("f89", "0", drawn, box(0, 0, 30, 20))).warnings if "courtyard" in w]


@pytest.mark.parametrize("conservative", [False, True])
def test_f89_a_new_site_leaves_the_room_of_kicads_footprints(conservative):
    """Where they are, chips may be at 0.2 mm; `place` does not put them so: 0.25 mm, what a 0402 has around it in KiCad
    and the least of the other one. In conservative, two that are at 0.225 stay, and a third one a rule brings does not."""
    from kicad_placement.place import place
    u1 = Footprint("U1", "", "", 10, 10, 0, "F", [replace(_pad(str(k + 1), 12, 9.6 + k * 0.4, "VCC", w=0.6, h=0.25),
                                                          pin_type="power_in") for k in range(3)]
                   + [_pad(str(k + 4), 8, 9 + k * 0.5, "GND", w=0.6, h=0.25) for k in range(3)], box(7.4, 7.5, 12.6, 12.5))
    caps = [_f89_bare("C1", 13.7, 9.2, _0402), _f89_bare("C2", 13.7, 9.2 + 0.62 + 0.225, _0402),
            _f89_bare("C3", 25, 17, _0402)]
    board = Board("f89", "0", [u1, *caps], box(0, 0, 30, 20))
    rules = {"constraints": [{"type": "near", "a": "C3", "b": "U1", "max": 2.0}]}
    done, placed, no_room = place(board, rules, conservative=conservative)
    hs = done.by_ref()
    assert not no_room and overlaps(done) == [] and math.dist((hs["C3"].x, hs["C3"].y), (12, 10)) < 6
    if conservative:
        assert [(hs[r].x, hs[r].y) for r in ("C1", "C2")] == [(c.x, c.y) for c in caps[:2]]
    gaps = [min(p.polygon().distance(q.polygon()) for p in hs[a].pads for q in hs[b].pads)
            for a, b in (("C1", "C2"), ("C1", "C3"), ("C2", "C3"))]
    assert min(gaps[conservative:]) >= 0.25 - 1e-6
    for r in ("C1", "C2", "C3"):                               # what comes out is measured as if read from the file
        assert hs[r].courtyard.area == pytest.approx(caps[0].courtyard.area)


def test_f89_a_part_outside_the_board_is_said_so():
    """In conservative, 94 parts not placed yet said "a pad closer than 0.5 mm to the edge"."""
    from kicad_placement.place import place
    u1 = Footprint("U1", "", "", 10, 10, 0, "F", [replace(_pad("1", 12, 10, "VCC", w=0.6, h=0.25), pin_type="power_in"),
                                                 _pad("2", 8, 10, "GND"), _pad("3", 8, 12, "GND")], box(7.4, 7.5, 12.6, 12.5))
    _, placed, _ = place(Board("f89", "0", [u1, _f89_bare("C1", 60, 10, _0402)], box(0, 0, 30, 20)), {}, conservative=True)
    assert "outside the board" in placed[0].reason and "closer than" not in placed[0].reason


# ------------------------------------------------------------------ F91: which of two ICs a capacitor decouples

def _f91_board(*caps) -> Board:
    """U1:1 at (10, 10) and U2:1 at (16, 10), on VCC, and capacitors with their VCC pad on their left."""
    ics = [_footprint(r, x, 13, [replace(_pad("1", x, 10, "VCC", w=0.6, h=0.6), pin_type="power_in"),
                                 _pad("2", x - 1, 14, "GND"), _pad("3", x + 1, 14, "GND")], cy=box(x - 1.5, 9.5, x + 1.5, 15))
           for r, x in (("U1", 10), ("U2", 16))]
    return Board("f91", "0", ics + [Footprint(r, "100n", "", x, y, 0, "F", [_pad("1", x - 0.5, y, "VCC", w=0.5, h=0.6),
                                                                            _pad("2", x + 0.5, y, "GND", w=0.5, h=0.6)],
                                              box(x - 1, y - 0.5, x + 1, y + 0.5)) for r, x, y in caps], box(0, 0, 30, 25))


def _f91_ask(board, rules=None) -> list[str]:
    return [line(q) for q in ask(board, rules, verify(board, rules).decoupling)]


def test_f91_measure_says_which_two_pins_a_capacitor_may_decouple():
    """Since F13 every capacitor has a pin, and the doubt was only looked for in those without one: `measure` never said
    it, on 64 boards where 35 capacitors have a pin of another IC less than 1 mm farther than theirs."""
    board = _f91_board(("C1", 12.8, 8.0))                                               # 3.44 mm from U1:1, 3.77 from U2:1
    rep = verify(board)
    d, = rep.decoupling
    assert (d["ic"], d["pin"], d["pin_mm"], d["other"], d["other_mm"]) == ("U1", "1", 3.44, "U2:1", 3.77)
    assert rep.summary()["decoupling_ambiguous"] == 1
    assert _f91_ask(board) == ["which part does C1 (100n) go with on VCC? U1:1 (3.4 mm away, taken) or U2:1 (3.8 mm away)"]
    for rules in ({"decoupling": {"C1": "U1:1"}}, {"decoupling": {"C1": "U2:1"}},       # a rule settles it, whichever it is,
                  {"constraints": [{"type": "near", "a": "C1", "b": "U2:1", "max": 5}]}):   # and so does a "near" (F48)
        rep = verify(board, rules)
        assert rep.summary()["decoupling_ambiguous"] == 0 and _f91_ask(board, rules) == []
        assert (rep.decoupling[0]["other"], rep.decoupling[0]["other_mm"]) == (None, None)
    clear = _f91_board(("C1", 12.3, 8.0))                                               # 3.05 and 4.21 mm
    assert verify(clear).summary()["decoupling_ambiguous"] == 0 and _f91_ask(clear) == []


def test_f91_in_doubt_too_when_the_other_ic_is_nearer():
    """The matching gives U1 the only capacitor left, though it lies closer to U2, which has its own."""
    rep = verify(_f91_board(("C1", 13.5, 8.0), ("C2", 16.0, 8.5)))
    assert {d["ref"]: (d["ic"], d["other"]) for d in rep.decoupling} == {"C1": ("U1", "U2:1"), "C2": ("U2", None)}
    d = rep.decoupling[0]
    assert d["other_mm"] < d["pin_mm"]


def test_f91_place_keeps_the_doubt_of_a_pin_read_from_the_position(tmp_path, monkeypatch):
    """In conservative, the pin of a capacitor is read from where it is: in doubt, whether it stays or not, and the
    capacitor counts as the one of that pin. From scratch the placer chooses the pin: there is no doubt left."""
    board = _f91_board(("C1", 12.8, 8.0))
    monkeypatch.setattr(actions, "read_board", lambda _: board)
    res, rep = actions.place("x", conservative=True)
    assert res["summary"]["decoupling_ambiguous"] == {"before": 1, "after": 1}
    q, = rep.questions
    assert rep.decoupling[0]["ic"] == "U1" and q["taken"] == {"C1": "U1:1"} and res["questions"] == [q]
    assert q["answers"][0]["mm"] == {"C1": 3.4}                                         # on the board that was read
    res, rep = actions.place("x")
    assert res["changed"] == 1 and res["summary"]["decoupling_ambiguous"] == {"before": 1, "after": 0}
    assert rep.questions == []
    res, rep = actions.place("x", {"anchors": ["C1"]})                                  # it cannot move: as it was
    assert res["summary"]["decoupling_ambiguous"] == {"before": 1, "after": 1} and rep.questions


@missing_by
def test_f91_on_a_public_board():
    """BY1515: C8 is 2.45 mm from U3:16 and 3.34 from U5:8 (the README's example of a "decoupling" rule)."""
    rules = actions.read_rules(RULES_BY)
    q, = [q for q in actions.measure(BY, rules).questions if q["refs"] == ["C8"]]
    assert [(a["to"], a["mm"]["C8"]) for a in q["answers"]] == [("U3:16", 2.4), ("U5:8", 3.3)]
    assert not any("C8" in q["refs"] for q in actions.measure(BY, {**rules, **q["answers"][0]["rule"]}).questions)


# ------------------------------------------------------------------ F92: what the board does not tell, with the rule for each answer

def _f92_board(monkeypatch, drawn: dict, *caps) -> Board:
    """U1, a regulator's load, at (10, 10) and U2 at (40, 10) on VCC; bulk capacitors at `caps` (ref, x, y); `drawn`: how far
    along the sheet each part is."""
    from kicad_placement import schematic
    ics = [_footprint(r, x, 13, [replace(_pad("1", x, 10, "VCC", w=0.6, h=0.6), pin_type="power_in"),
                                 _pad("2", x - 1, 14, "GND"), _pad("3", x + 1, 14, "GND")], cy=box(x - 1.5, 9.5, x + 1.5, 15))
           for r, x in (("U1", 10), ("U2", 40))]
    cs = [Footprint(r, "10u", "", x, y, 0, "F", [_pad("1", x - 0.5, y, "VCC", w=0.5, h=0.6),
                                                 _pad("2", x + 0.5, y, "GND", w=0.5, h=0.6)],
                    box(x - 1, y - 0.5, x + 1, y + 0.5)) for r, x, y in caps]
    monkeypatch.setattr(schematic, "pins",
                        lambda b, h: {p.number: (drawn[h.ref], 0.0) for p in h.pads} if h.ref in drawn else None)
    return Board("f92", "0", ics + cs, box(0, 0, 50, 30))


def test_f92_a_doubtful_owner_is_asked_with_the_rule_of_each_answer(monkeypatch):
    board = _f92_board(monkeypatch, {"C1": 0, "C2": 0, "U1": 50, "U2": 60}, ("C1", 25, 20), ("C2", 26, 24))
    q, = ask(board, {}, [])                                      # the two capacitors, in one question
    assert (q["about"], q["refs"], q["net"], q["moves_mm"]) == ("decoupling", ["C1", "C2"], "VCC", 30.0)
    assert q["question"] == "which part do C1 and C2 (10u) go with on VCC?" and q["taken"] == {"C1": None, "C2": None}
    assert [(a["to"], a["schematic_mm"], a["rule"]) for a in q["answers"]] == [
        (f"{u}:1", {"C1": mm, "C2": mm}, {"decoupling": {"C1": f"{u}:1", "C2": f"{u}:1"}}) for u, mm in (("U1", 50), ("U2", 60))]
    q, = ask(board, {"decoupling": {"C1": "U2:1"}}, [])          # each may have its own answer
    assert q["refs"] == ["C2"]
    assert ask(board, {"decoupling": {"C1": "U2:1", "C2": "U1:1"}}, []) == []


def test_f92_not_asked_if_the_board_answers_unless_from_scratch(monkeypatch):
    """By one of the candidates and far from the other, whoever placed it knew. `place` from scratch does not look at that."""
    drawn = {"C1": 0, "U1": 50, "U2": 60}
    board = _f92_board(monkeypatch, drawn, ("C1", 13, 10))
    assert ask(board, {}, []) == []
    q, = ask(board, {}, [], scratch=True)
    assert [a["mm"]["C1"] for a in q["answers"]] == [3.0, 27.0]
    assert ask(board, {}, [], placed=set(), scratch=True) == []                          # not among those placed
    monkeypatch.setattr(actions, "read_board", lambda _: board)
    assert actions.measure("x").questions == [] == actions.place("x", conservative=True)[1].questions
    res, rep = actions.place("x")
    assert [q["refs"] for q in rep.questions] == [["C1"]] and res["questions"] == rep.questions
    for x, asked in ((24, True), (26, False)):                    # 5 mm from U1:1; at 9 from U2:1 it is asked, at 11 it is not
        two = _f92_board(monkeypatch, drawn, ("C1", 15, 10))
        two = replace(two, footprints=[h.move_to(x, h.y, 0) if h.ref == "U2" else h for h in two.footprints])
        assert bool(ask(two, {}, [])) == asked
    clear = _f92_board(monkeypatch, {**drawn, "U2": 80}, ("C1", 25, 20))                 # the schematic answers
    assert ask(clear, {}, [], scratch=True) == []


def test_f92_not_placed_yet_has_no_distance(monkeypatch):
    """In the pile KiCad leaves outside the board, how far it is from a pin means nothing."""
    q, = ask(_f92_board(monkeypatch, {"C1": 0, "U1": 50, "U2": 60}, ("C1", 60, 10)), {}, [])
    assert [a["mm"] for a in q["answers"]] == [{"C1": None}] * 2
    assert line(q) == "which part does C1 (10u) go with on VCC? U1:1 (50 in the schematic) or U2:1 (60 in the schematic)"


def test_f92_settled_closes_a_question(monkeypatch):
    from kicad_placement.rules import check
    board = _f92_board(monkeypatch, {"C1": 0, "U1": 50, "U2": 60}, ("C1", 25, 20))
    rules = {"settled": {"C1": "the reserve of the whole rail"}}
    assert check(rules) == [] and check({"settled": ["C1"]}) == ['"settled" must be an object such as {"R27": "why"}']
    assert ask(board, {}, []) and ask(board, rules, []) == ask(board, {"settled": {"C?": "why"}}, []) == []
    doubt = _f91_board(("C1", 12.8, 8.0))                                                 # also those of F91
    rep = verify(doubt, rules)
    assert rep.summary()["decoupling_ambiguous"] == 0 and rep.decoupling[0]["other"] is None and _f91_ask(doubt, rules) == []
    assert verify(doubt).summary()["decoupling_ambiguous"] == 1
    assert '"settled" C9: not on the board' in verify(doubt, {"settled": {"C9": "why"}}).warnings


def test_f92_a_protection_with_several_connectors():
    """A line that goes on from one connector to another: which one a discharge comes in by, the board does not tell."""
    d1 = Footprint("D1", "SMAJ12A", "Diode_SMD:D_SMA", 25, 10, 0, "F", [_pad("1", 23, 10, "VIN", w=1, h=1), _pad("2", 27, 10, "GND", w=1, h=1)],
                   box(22, 9, 28, 11))
    js = [Footprint(r, "", "Connector:X", x, 10, 0, "F", [_pad("1", x, 10, "VIN", w=1, h=1), _pad("2", x, 12, "GND", w=1, h=1),
                                                          _pad("3", x, 14, "GND", w=1, h=1)], box(x - 1, 9, x + 1, 15))
          for r, x in (("J1", 3), ("J2", 45))]
    board = Board("f92", "0", [d1, *js], box(0, 0, 50, 30))
    q, = ask(board, {}, [])
    assert q["question"] == "where does the line that D1 (SMAJ12A) protects on VIN come in?"
    assert [a["rule"]["constraints"] for a in q["answers"]] == [
        [{"type": "near", "a": "D1", "b": f"{j}:1", "max": 5.0}] for j in ("J1", "J2")]
    assert ask(board, q["answers"][1]["rule"], []) == []
    assert ask(replace(board, footprints=[d1, js[0]]), {}, []) == []                      # one: there it comes in
    assert ask(replace(board, footprints=[d1]), {}, []) == []                             # none: no answer to offer


def test_f92_those_that_move_a_part_the_most_go_first(monkeypatch):
    """C8, between two pins 6 mm apart, after C1, between two 30 mm apart."""
    board = _f92_board(monkeypatch, {"C1": 0, "U1": 50, "U2": 60}, ("C1", 25, 20))
    near = _footprint("U3", 16, 13, [replace(_pad("1", 16, 10, "VCC", w=0.6, h=0.6), pin_type="power_in"),
                                     _pad("2", 15, 14, "GND"), _pad("3", 17, 14, "GND")], cy=box(14.5, 9.5, 17.5, 15))
    board = replace(board, footprints=[*board.footprints, near, _f91_board(("C8", 12.8, 8.0)).by_ref()["C8"]])
    qs = ask(board, {}, verify(board).decoupling)
    assert [(q["refs"], q["moves_mm"]) for q in qs] == [(["C1"], 30.0), (["C8"], 6.0)]


@missing_by
def test_f92_every_answer_on_a_public_board_closes_its_question():
    from kicad_placement.rules import check
    board = read_board(BY)
    qs = [q for q in ask(board, {}, [], scratch=True) if q["about"] != "barrier"]          # (those, in test_dru.py)
    assert len(qs) >= 3 and all(len(q["answers"]) > 1 for q in qs)
    for q in qs:
        for a in q["answers"]:
            assert check(a["rule"]) == []
            assert not {r for x in ask(board, a["rule"], [], scratch=True) for r in x["refs"]} & set(q["refs"])


def test_f92_the_answer_of_a_tool_has_the_first_ten(monkeypatch):
    from types import SimpleNamespace
    from kicad_placement.mcp_server import _questions
    qs = [{"refs": [f"C{i}"]} for i in range(12)]
    assert _questions(SimpleNamespace(questions=qs)) == {"questions": qs[:10], "more_questions": "2 more in the JSON"}
    assert _questions(SimpleNamespace(questions=qs[:10])) == {"questions": qs[:10]}


@missing_by
def test_f92_the_command_line_says_them(capsys):
    from kicad_placement.cli import main
    assert main(["measure", str(BY), "--rules", str(RULES_BY)]) == 0
    err = capsys.readouterr().err
    assert "question: which part does C8 (100nF) go with on +3V3_TC? U3:16 (2.4 mm away, " in err


# ------------------------------------------------------------------ F95

def _f95_place(*args, **options):
    from kicad_placement.place import place
    return place(*args, **options)


def _f95_board(buck=(80.0, 15.0), more=()):
    """U1, a microcontroller on a board of 50 × 30, and U2, a buck, and U3, a memory, still outside, as all the passives.
    C1 to C3 on the supply of the two pins of U1 and the one of U3; R1 pulls up a line of U1."""
    def ic(ref, x, y, pads):
        return Footprint(ref, "", "", x, y, 0.0, "F", [replace(_pad(n, x + dx, y + dy, net, w=0.6, h=0.6), pin_type=kind)
                                                       for n, dx, dy, net, kind in pads], box(x - 3, y - 3, x + 3, y + 3))
    u1 = ic("U1", 25.0, 15.0, [("1", -2.5, -2, "+3V3", "power_in"), ("2", -2.5, 0, "GND", "power_in"), ("3", -2.5, 2, "SDA", "bidirectional"),
                               ("4", 2.5, 2, "EN", "output"), ("5", 2.5, 0, "GND", "power_in"), ("6", 2.5, -2, "+3V3", "power_in")])
    u2 = ic("U2", *buck, [("1", -2.5, -1, "+5V", "power_in"), ("2", -2.5, 1, "GND", "power_in"), ("3", 2.5, 1, "FB", "input"),
                          ("4", 2.5, -1, "SW", "power_out"), ("5", 0, 2.5, "ILIM", "input")])
    u3 = ic("U3", 95.0, 15.0, [("1", -2.5, 0, "+3V3", "power_in"), ("2", 2.5, 0, "GND", "power_in"), ("3", 0, 2.5, "SDA", "bidirectional")])
    parts = [("C1", "100n", ("+3V3", "GND")), ("C2", "100n", ("+3V3", "GND")), ("C3", "100n", ("+3V3", "GND")),
             ("C4", "22u", ("VOUT", "GND")), ("L1", "2.2u", ("SW", "VOUT")), ("R1", "4k7", ("+3V3", "SDA")),
             ("R2", "10k", ("ILIM", "X")), ("R3", "10k", ("X", "GND")), *more]
    return Board("f95", "0", [u1, u2, u3] + [_two(r, v, 5 + 4 * k, nets, y=60) for k, (r, v, nets) in enumerate(parts)],
                 box(0, 0, 50, 30))


def test_f95_what_goes_with_an_ic_not_placed_yet_waits_for_it():
    """On a private board with U6, a converter, still outside, its inductor, its capacitors and its resistors were placed
    at the edge of the board, up to 94 mm from it, "next to the switch pin U6:7"; and the ICs outside took capacitors
    that were for the ones on the board. A resistor goes with those next to it, too: R3, by R2, with U2."""
    from kicad_placement.verify import off_board
    board = _f95_board()
    assert off_board(board) == {h.ref for h in board.footprints} - {"U1"}
    rep, asg = {}, {}
    result, listing, no_room = _f95_place(board, report=rep, assignment=asg)
    assert no_room == [] and rep["waiting"] == {"C3": "U3 is not placed yet"} | dict.fromkeys(("C4", "L1", "R2", "R3"),
                                                                                              "U2 is not placed yet")
    was, now = board.by_ref(), result.by_ref()
    assert sorted(now) == sorted(was)
    assert {r for r in was if (was[r].x, was[r].y) != (now[r].x, now[r].y)} == {c.ref for c in listing} == {"C1", "C2", "R1"}
    assert {asg["C1"], asg["C2"]} == {"U1:1", "U1:6"} and off_board(result) == {"U2", "U3", "C3", "C4", "L1", "R2", "R3"}


def test_f95_with_its_ic_on_the_board_it_enters():
    rep = {}
    result, listing, no_room = _f95_place(_f95_board(buck=(40.0, 15.0)), report=rep)
    assert rep["waiting"] == {"C3": "U3 is not placed yet"} and no_room == [] and len(listing) == 7


def test_f95_a_part_tied_to_one_on_the_board_enters():
    """A "near" to a part that is there decides, and a "decoupling" to one that is not."""
    rep, asg = {}, {}
    rules = {"constraints": [{"type": "near", "a": "R2", "b": "U1", "max": 5}], "decoupling": {"C1": "U3:1"}}
    result, listing, _ = _f95_place(_f95_board(), rules, report=rep, assignment=asg)
    assert {c.ref for c in listing} == {"C2", "C3", "R1", "R2", "R3"} and set(rep["waiting"]) == {"C1", "C4", "L1"}
    assert asg["C1"] == "U3:1" and verify(result, rules).constraints[0]["excess"] == 0


def test_f95_one_on_the_board_that_waits_stays_and_the_others_go_round_it():
    board = _f95_board()
    at = board.by_ref()["L1"].move_to(21.0, 13.0)                                  # in front of U1:1
    board = replace(board, footprints=[at if h.ref == "L1" else h for h in board.footprints])
    rep = {}
    result, listing, _ = _f95_place(board, report=rep)
    assert "L1" in rep["waiting"] and (result.by_ref()["L1"].x, result.by_ref()["L1"].y) == (21.0, 13.0)
    assert {c.ref for c in listing} == {"C1", "C2", "R1"} and verify(result).overlaps == []


def test_f95_a_pair_waits_as_one():
    """F64: the two series parts of a differential pair are placed as one."""
    board = _f95_board(more=[("R8", "22", ("USB_P", "D+")), ("R9", "22", ("USB_N", "D-"))])
    hs = board.by_ref()
    hs["U2"] = replace(hs["U2"], pads=hs["U2"].pads + [_pad("6", 78, 17.5, "USB_P", w=0.6, h=0.6), _pad("7", 79, 17.5, "USB_N", w=0.6, h=0.6)])
    hs["J1"] = Footprint("J1", "", "Connector:X", 90, 15, 0, "F", [_pad("1", 90, 14, "D+"), _pad("2", 90, 16, "D-"), _pad("3", 90, 18, "GND")],
                         box(88, 12, 92, 19))
    rep = {}
    _f95_place(replace(board, footprints=list(hs.values())), report=rep)
    assert {"R8", "R9"} <= set(rep["waiting"]) and rep["waiting"]["R8"] == rep["waiting"]["R9"]


def test_f95_most_of_the_anchors_outside_is_a_doubtful_outline():
    """F5: then the outline read may be that of something else, and nothing changes."""
    from kicad_placement.verify import off_board
    board = _f95_board()
    ics = [replace(board.by_ref()["U2"].move_to(80 + 10 * k, 15), ref=f"U{k + 4}") for k in range(2)]
    many = replace(board, footprints=board.footprints + ics)
    assert off_board(many) == set() and off_board(replace(board, footprints=board.footprints + ics[:1])) >= {"U2", "U3", "U4", "L1"}
    rep = {}
    _f95_place(many, report=rep)
    assert rep["waiting"] == {}


def test_f95_in_conservative_none_waits():
    """There, what is outside looks for a site only next to where it is, and stays, as before."""
    rep = {}
    _, listing, _ = _f95_place(_f95_board(), conservative=True, report=rep)
    assert rep["waiting"] == {} and {c.reason for c in listing if c.ref == "L1"} == {
        "stays: outside the board, but there is no site where it complies"}


def test_f95_a_converter_not_placed_yet_is_not_measured():
    """The longest switch node of a private board, 43 mm, was of a converter still outside, and hid the others."""
    board = _f95_board()
    hs = board.by_ref()
    hs["L1"] = hs["L1"].move_to(40.0, 15.0)
    inside = replace(board, footprints=[h.move_to(33, 15) if h.ref == "U2" else h for h in hs.values()])
    assert [d["inductor"] for d in verify(inside).switch] == ["L1"]
    rep = verify(replace(board, footprints=list(hs.values())))
    assert rep.switch == [] and rep.loops == []


def test_f95_the_tools_say_which_wait(tmp_path, monkeypatch, capsys):
    """In a list of their own, in the JSON, the command line and the server."""
    from kicad_placement import actions as A
    from kicad_placement.cli import main
    monkeypatch.setattr(A, "read_board", lambda _: _f95_board())
    p = tmp_path / "f95.kicad_pcb"
    p.write_text("", encoding="utf-8")
    res, rep = A.place(p)
    assert res["no_room"] == [] and list(res["waiting"]) == ["C3", "C4", "L1", "R2", "R3"]
    assert rep.warnings[0].endswith("`place` places those that go with something on the board")
    assert main(["place", str(p)]) == 0
    assert "waiting: L1: U2 is not placed yet" in capsys.readouterr().out


@missing_ina
def test_f95_a_board_just_updated_with_an_ic_still_outside():
    """F32's board, with U1 outside too: the ICs on it get their capacitors, and none of the parts goes to the edge."""
    board = _just_updated(read_board(INA))
    x0, _, _, y1 = board.outline.bounds
    board.footprints = [h.move_to(x0 + 20, y1 + 60) if h.ref == "U1" else h for h in board.footprints]
    rep = {}
    result, listing, no_room = _f95_place(board, report=rep)
    assert rep["waiting"] and set(rep["waiting"].values()) == {"U1 is not placed yet"}
    assert not {c.ref for c in listing} & rep["waiting"].keys()
    assert not any("U1:" in c.reason for c in listing)


# ------------------------------------------------------------------ F97

def _f97_part(ref, x, y, text=(0.0, -1.4), angle=0.0, text_angle=0.0, side="F", drawing=None, locked=False, text_locked=False):
    """A chip 0603, with its reference above it unless `text` says otherwise (None: hidden). `drawing`: its silkscreen."""
    from kicad_placement.silk import Silk, Text
    h = Footprint(ref, "100n", "C_0603", 0.0, 0.0, 0.0, side, [_pad("1", -0.8, 0, "A", w=0.8, h=0.9), _pad("2", 0.8, 0, "B", w=0.8, h=0.9)],
                  box(-1.5, -0.75, 1.5, 0.75), locked=locked)
    silk = Silk(Text(ref, *text, text_angle, side, 1.0, 1.0, 0.15, locked=text_locked) if text else None,
                graphics={side: drawing} if drawing is not None else {},
                openings={side: box(-1.2, -0.45, -0.4, 0.45).union(box(0.4, -0.45, 1.2, 0.45))}, body=box(-0.8, -0.4, 0.8, 0.4))
    return replace(h, silk=silk).move_to(x, y, angle)


def _f97_board(*parts, silk=None):
    return Board("f97.kicad_pcb", "", list(parts), box(0, 0, 30, 30), silk=silk)


def _f97_moved(board, **where):
    return replace(board, footprints=[h.move_to(*where[h.ref]) if h.ref in where else h for h in board.footprints])


def _f97_told(board):
    from kicad_placement.silk import clashes
    return {(c["ref"], c["with"], c["what"]) for c in clashes(board)}


def _f97_text(board, ref):
    h = board.by_ref()[ref]
    return pytest.approx(h.silk.reference.on_board(h))


def test_f97_what_a_reference_clashes_with():
    """As KiCad's DRC tells them: pads (its own too), silkscreen, another text and the edge of the board; on its side."""
    from shapely.affinity import translate
    from kicad_placement.silk import Silk, Text
    line_ = LineString([(-1, 0), (1, 0)]).buffer(0.06)
    r1 = _f97_part("R1", 10, 10)                                             # its reference, from y 8.0 to 9.2
    assert _f97_told(_f97_board(r1)) == set()
    assert _f97_told(_f97_board(r1, _f97_part("R2", 10, 8.6, text=None))) == {("R1", "R2", "pads")}
    assert _f97_told(_f97_board(r1, _f97_part("R2", 10, 8.6, text=None, side="B"))) == set()
    assert _f97_told(_f97_board(_f97_part("R1", 10, 10, text=(0.8, 0.0)))) == {("R1", "R1", "pads")}
    assert _f97_told(_f97_board(r1, _f97_part("R2", 10, 7.2, text=(0.3, 1.4)))) == {("R1", "R2", "text")}
    far = _f97_part("R2", 10, 5, text=None, drawing=translate(line_, 0, 3.6))
    assert _f97_told(_f97_board(r1, far)) == {("R1", "R2", "silkscreen")}
    assert _f97_told(_f97_board(r1, silk=Silk(texts=(Text("REV A", 11.0, 8.6, 0.0, "F", 1.0, 1.0, 0.15),)))) == {("R1", "", "silkscreen")}
    assert _f97_told(_f97_board(_f97_part("R1", 10, 1.4))) == {("R1", "", "edge")}
    # over a line of its own part: it goes wherever the part goes, and no placement makes it or mends it
    assert _f97_told(_f97_board(_f97_part("R1", 10, 10, drawing=translate(line_, 0, -1.4)))) == set()


def test_f97_a_logo_that_crosses_itself(tmp_path):
    """The outlines of a logo on a private board cross themselves, and shapely cannot join them as they are: reading the
    board, and so every command, ended in an error."""
    zigzag = "(xy 0 0) (xy 4 0) (xy 4 4) (xy 0 4) (xy 0 0) (xy 1 1) (xy 1 3) (xy 3 1) (xy 3 3) (xy 1 1)"
    logo = "".join(f'(gr_poly (pts {pts}) (stroke (width 0) (type solid)) (fill yes) (layer "F.SilkS"))' for pts in (
        zigzag, "(xy 2 2) (xy 6 6) (xy 6 2) (xy 2 6)", "(xy 1 2) (xy 5 2) (xy 1 2.5) (xy 5 2.5)"))
    f = tmp_path / "logo.kicad_pcb"
    f.write_text(f'(kicad_pcb (version 20241229) (generator "test") {logo})', encoding="utf-8")
    drawn = read_board(f).silk.graphics["F"]
    assert drawn.is_valid and drawn.area > 0 and drawn.bounds == (0, 0, 6, 6)


def test_f97_parts_not_placed_yet_have_no_clashes():
    """F32: a board just updated from its schematic has its new parts in rows below it, each on the text of the next. That
    says nothing of the placement."""
    row = [_f97_part(f"R{n}", 5 + n, 40) for n in (1, 2, 3)]
    assert _f97_told(_f97_board(*row)) and verify(_f97_board(*row)).silk == []
    placed = _f97_board(_f97_part("R1", 10, 10, text=(0.8, 0.0)), *row[1:])
    assert [(c["ref"], c["with"]) for c in verify(placed).silk] == [("R1", "R1")]


@pytest.mark.parametrize("width", [0.0, 0.3])
def test_f97_the_clearance_of_the_silkscreen(width):
    """The board's own, from the .kicad_pro: 0.2 mm from the ink to the pad is a clash if it asks for 0.3."""
    board = _f97_board(_f97_part("R1", 10, 10), _f97_part("R2", 10, 7.35, text=None))
    assert _f97_told(replace(board, silk_clearance=width)) == ({("R1", "R2", "pads")} if width else set())


def test_f97_a_part_takes_its_reference_onto_its_neighbour():
    """R1 goes just below R2, and its reference falls on R2's pads: it gets another place, and R2 keeps its own."""
    from kicad_placement.silk import relocate
    board = _f97_board(_f97_part("R1", 20, 20), _f97_part("R2", 10, 10))
    new = _f97_moved(board, R1=(10, 11.6, 0))
    assert _f97_told(new) == {("R1", "R2", "pads")}
    found = relocate(new, board)
    assert (found.moved, found.no_room) == ((0,), ()) and _f97_told(found.board) == set()
    r1 = found.board.by_ref()["R1"]
    x, y, angle = r1.silk.reference.on_board(r1)
    assert math.dist((x, y), (r1.x, r1.y)) < 3 and angle % 90 == 0 and (r1.x, r1.y, r1.angle) == (10, 11.6, 0)
    assert found.board.by_ref()["R2"].silk == board.by_ref()["R2"].silk
    assert relocate(found.board, found.board).moved == ()                    # and once there, it stays


def test_f97_a_part_that_stays_with_another_under_its_reference():
    """R2 has not moved, but R1 is now under its reference."""
    from kicad_placement.silk import relocate
    board = _f97_board(_f97_part("R1", 20, 20, text=None), _f97_part("R2", 10, 10))
    new = _f97_moved(board, R1=(10, 8.5, 0))
    found = relocate(new, board)
    assert _f97_told(new) == {("R2", "R1", "pads")} and found.moved == (1,) and _f97_told(found.board) == set()


def test_f97_what_was_there_is_not_touched():
    """R3 and R4 clashed before, and none of them moves: theirs is the user's. Nor is a text that does not clash."""
    from kicad_placement.silk import relocate
    board = _f97_board(_f97_part("R1", 20, 20), _f97_part("R3", 10, 10), _f97_part("R4", 10, 8.6))
    new = _f97_moved(board, R1=(20, 22, 0))
    found = relocate(new, board)
    assert _f97_told(board) == {("R3", "R4", "pads")} == _f97_told(found.board)
    assert (found.moved, found.no_room) == ((), ()) and found.board.by_ref()["R1"].silk == board.by_ref()["R1"].silk
    assert relocate(board, board).moved == ()


@pytest.mark.parametrize("how", [{"text": None}, {"text_locked": True}, {"locked": True}])
def test_f97_hidden_and_locked_ones_stay(how):
    from kicad_placement.silk import relocate
    board = _f97_board(_f97_part("R1", 20, 20), _f97_part("R2", 10, 10, **how))
    found = relocate(_f97_moved(board, R1=(10, 8.4, 0)), board)
    assert 1 not in found.moved + found.no_room and found.board.by_ref()["R2"].silk == board.by_ref()["R2"].silk


def test_f97_with_no_room_it_stays_and_is_told():
    """In the middle of a big pad there is no place 2 mm around: neither hidden nor made smaller, it goes with its part."""
    from kicad_placement.silk import relocate
    pad = replace(_f97_part("J1", 10, 10, text=None), pads=[_pad("1", 10, 10, "C", w=16, h=16)])
    pad = replace(pad, silk=replace(pad.silk, openings={"F": box(-8, -8, 8, 8)}, body=None))
    board = _f97_board(_f97_part("R1", 25, 25), pad)
    found = relocate(_f97_moved(board, R1=(10, 10, 90)), board)
    assert (found.moved, found.no_room) == ((), (0,))
    assert found.board.by_ref()["R1"].silk == board.by_ref()["R1"].silk


def test_f97_a_text_makes_way_for_another():
    """R1, between two wide parts, has only one place left, and the text of R2 takes it: R2's goes to another."""
    from kicad_placement.silk import relocate
    parts = [_f97_part(f"R{k}", 3 + 2.6 * k, 25) for k in range(1, 9)]
    board = _f97_board(*parts)
    new = _f97_moved(board, **{f"R{k}": (10 + 3.05 * (k % 3), 10 + 1.55 * (k // 3), 0) for k in range(1, 9)})
    found = relocate(new, board)                                             # 3 × 3, 0.05 mm between the courtyards
    assert len(_f97_told(new)) >= 5 and found.no_room == () and _f97_told(found.board) == set()


def test_f97_the_order_of_the_footprints_does_not_matter():
    """The placer returns them in another order, and apply reads them in the board's: both have to say the same."""
    from kicad_placement.silk import relocate
    board = _f97_board(*(_f97_part(f"R{k}", 3 + 2.6 * k, 25) for k in range(1, 9)))
    new = _f97_moved(board, **{f"R{k}": (10 + 3.05 * (k % 3), 10 + 1.55 * (k // 3), 0) for k in range(1, 9)})
    one, other = relocate(new, board), relocate(replace(new, footprints=new.footprints[::-1]), board)
    assert one.moved == other.moved and all(_f97_text(one.board, h.ref) == h.silk.reference.on_board(h) for h in other.board.footprints)


def _f97_case():
    board = _f97_board(_f97_part("R1", 20, 20), _f97_part("R2", 10, 10), _f97_part("R3", 25, 5))
    return board, [Move("R1", 90.0, 10.0, 8.0)]


def test_f97_apply_moves_the_texts_in_the_same_commit():
    """R1 goes on the reference of R2, which stays: R2 is sent too, with its text in another place, in the one commit."""
    from kicad_placement.silk import relocate
    board, moves = _f97_case()
    kboard = _kicad_that_applies(board)
    rep = apply(board, moves, kboard)
    found = relocate(_f97_moved(board, R1=(10, 8, 90)), board)
    assert rep.ok and rep.applied == ["R1"] and "R2" in rep.texts_moved and rep.texts_no_room == []
    assert rep.texts_moved == sorted(found.board.footprints[i].ref for i in found.moved) and _f97_told(found.board) == set()
    assert kboard.commits == ["placement: 1 parts"] and kboard.where("R2") == pytest.approx((10, 10, 0))
    for f in kboard.get_footprints():
        t = f.reference_field.text
        assert _f97_text(found.board, t.value) == (t.position.x / 1e6, t.position.y / 1e6, t.attributes.angle % 360)


def test_f97_apply_can_leave_the_texts():
    board, moves = _f97_case()
    kboard = _kicad_that_applies(board)
    rep = apply(board, moves, kboard, keep_texts=True)
    assert rep.ok and rep.applied == ["R1"] and rep.texts_moved == rep.texts_no_room == []
    r2 = next(f for f in kboard.get_footprints() if f.reference_field.text.value == "R2")
    assert (r2.reference_field.text.position.x, r2.reference_field.text.position.y) == (10_000_000, 8_600_000)


@pytest.mark.parametrize("hand", ["hidden", "locked", "moved"])
def test_f97_apply_looks_at_the_texts_as_kicad_has_them(hand):
    """Hidden, locked or taken away by hand in KiCad since the file was saved: that of R2 is not touched."""
    from kipy.geometry import Vector2
    board, moves = _f97_case()
    kboard = _kicad_that_applies(board)
    r2 = next(f for f in kboard.get_footprints() if f.reference_field.text.value == "R2")
    if hand == "hidden":
        r2.reference_field.visible = False
    elif hand == "locked":
        r2.reference_field.text.locked = True
    else:
        r2.reference_field.text.position = Vector2.from_xy(10_000_000, 11_400_000)
    kboard.update_items([r2])
    rep = apply(board, moves, kboard)
    assert rep.ok and rep.applied == ["R1"] and "R2" not in rep.texts_moved + rep.texts_no_room


def test_f97_apply_reads_the_texts_back():
    """If KiCad does not leave a text where it was sent, `apply` says so."""
    from kipy.geometry import Vector2
    board, moves = _f97_case()
    kboard = _kicad_that_applies(board)
    update = kboard.update_items

    def elsewhere(items):
        for f in items:
            if f.reference_field.text.value == "R2":
                f.reference_field.text.position = Vector2.from_xy(1_000_000, 1_000_000)
        update(items)

    kboard.update_items = elsewhere
    rep = apply(board, moves, kboard)
    assert not rep.ok and [x.split(":")[0] for x in rep.failures] == ["R2"] and "its reference, in (1.000, 1.000)" in rep.failures[0]


@pytest.mark.parametrize("version, told", [("11.0.0-rc1", True), ("11.0.0", False), ("10.0.9", False)])
def test_f97_the_release_candidate_turns_the_texts(version, told):
    """KiCad 11.0.0-rc1 saves the texts that come through the API at the angle of their part (`PCB_TEXT::Deserialize`),
    and says they are as they were sent: only a warning can tell. The reference of R1 goes across its part; that of R2,
    along it."""
    board, moves = _f97_case()
    board = replace(board, footprints=[_f97_part("R1", 20, 20, text_angle=90.0)] + board.footprints[1:])
    rep = apply(board, moves, _kicad_that_applies(board), version=version)
    turned = [a for a in rep.warnings if "saves these references turned" in a]
    assert rep.ok and bool(turned) is told and (not told or turned[0].split(": ")[1].startswith("R1 ("))


@pytest.mark.parametrize("path, conservative", [pytest.param(BY, False, marks=missing_by), pytest.param(BY, True, marks=missing_by),
                                                pytest.param(INA, False, marks=missing_ina), pytest.param(INA, True, marks=missing_ina)])
def test_f97_the_public_boards(path, conservative):
    """From scratch, KiCad's DRC gave 64 and 73 clashes of references; in conservative, 1 and 5 new ones. Now, those that
    were there: two of BY1515 between parts that stay."""
    from kicad_placement.silk import clashes
    before = clashes(read_board(path))
    res, after = actions.place(path, actions.read_rules(RULES_BY) if path == BY else None, conservative=conservative)
    assert res["texts_moved"] and res["texts_no_room"] == [] and res["summary"]["silk_clashes"]["after"] == len(after.silk)
    assert after.silk == [] if not conservative else all(c in before for c in after.silk)


# ------------------------------------------------------------------ F101

@pytest.mark.parametrize("others, exits, centre", [("unconnected-(U1-P{0}-Pad{0})", 1, 1.4), ("SIG{0}", 8, 1.8)])
def test_f101_a_pin_that_goes_nowhere_needs_no_exit(others, exits, centre):
    """The capacitor of a pin among others without a net (KiCad calls it "unconnected-…") goes right in front of it, as no
    track will leave them. On a private board one went 15.6 mm away: beside its pin it covered two of these."""
    from kicad_placement.place import place, _Obstacles, _steps_on_exits
    pins = [_pad(str(i + 1), 2.0, 0.5 * i - 1.75, "VREF" if i == 3 else others.format(i + 1), h=0.3) for i in range(8)]
    u1 = _footprint("U1", 0, 0, pins + [_pad("9", 0, 0, "GND", w=2, h=2)], cy=box(-2.6, -2.6, 2.6, 2.6))
    c1 = _footprint("C1", 12, 8, [_pad("1", 11.5, 8, "VREF", w=0.6, h=0.8), _pad("2", 12.5, 8, "GND", w=0.6, h=0.8)],
                    cy=box(11, 7.4, 13, 8.6))
    board = Board("x", "", [replace(u1, value="MCU"), replace(c1, value="100nF")], box(-15, -15, 15, 15))
    around = _Obstacles([board.footprints[0]], set())
    assert len(around.exits) == exits
    assigned = {}
    found, _, no_room = place(board, {}, assignment=assigned)
    c1, pin = found.by_ref()["C1"], pins[3]
    assert no_room == [] and assigned == {"C1": "U1:4"}
    assert math.dist((c1.x, c1.y), (pin.x, pin.y)) < centre
    assert _steps_on_exits(c1, around) == (0 if exits == 1 else 1)      # a signal keeps its room: it stays off all but one


# ------------------------------------------------------------------ F102

def test_f102_a_round_pad_drawn_as_an_oval():
    """KiCad's axial resistors have their pad 2 as an oval as wide as it is tall: with tracks on the board, `place` ended
    in an error (five of KiCad's demos). It is worked with as the same pad drawn as a circle."""
    from kicad_placement.copper import _cross
    from kicad_placement.model import Track
    from kicad_placement.place import place

    def placed(shape):
        pads = [replace(_pad("1", 8, 0, "A", "thru_hole", 1.6, 1.6), shape="circle"),
                replace(_pad("2", 15.6, 0, "B", "thru_hole", 1.6, 1.6), shape=shape)]
        r1 = _footprint("R1", 11.8, 0, pads, cy=box(6.9, -1.5, 16.7, 1.5))
        ics = [_footprint(ref, x, 8, [_pad("1", x, 8, net), _pad("2", x + 2, 8, "GND")], cy=box(x - 1, 7, x + 3, 9))
               for ref, x, net in (("U1", -6, "A"), ("U2", 3, "B"))]
        tracks = [Track(-10, y, 10, y, 0.25, "F.Cu", "GND") for y in (3.0, 5.0)]
        found, _, no_room = place(Board("x", "", [r1, *ics], box(-20, -15, 20, 15), tracks=tracks), {})
        assert no_room == [] and verify(found, {}).overlaps == []
        r1 = found.by_ref()["R1"]
        return r1.pads[1], (r1.x, r1.y, r1.angle)

    pad, where = placed("oval")
    assert _cross(pad) == [] and where == placed("circle")[1]


# ------------------------------------------------------------------ F103

def _f103_board(*extra, value="BZX84C5V1", rval="560", series="S", far="VIN", pin="input", d=("CL", "GND")):
    """U1, whose pin 1 is on CL, 20 mm from J1, where VIN comes in; the Zener D1 on CL; R1 from CL to S and D2 from S to VIN."""
    u1 = _footprint("U1", 0, 0, [replace(_pad("1", 2, 0, "CL"), pin_type=pin), _pad("2", 2, 1.27, "GND")],
                    cy=box(-3, -3, 3, 3))
    j1 = _footprint("J1", 0, 20, [_pad("1", 0, 20, "VIN"), _pad("2", 2.54, 20, "GND")], cy=box(-2, 18, 5, 22))
    parts = [_r("D1", *d, 20, -8, value), _r("R1", "CL", series, 26, -8, rval), _r("D2", series, far, 32, -8, "1N4148W"),
             *(_r(r, a, b, 38, -8 + 3 * i, v) for i, (r, a, b, v) in enumerate(extra))]
    return Board("x", "", [replace(u1, value="MCU"), j1, *parts], box(-15, -15, 45, 30))


@pytest.mark.parametrize("name, zener", [
    ("BZX84C5V1", True), ("MMBZ5231B", True), ("1N4733A", True), ("1N4148W", False), ("1N5819", False), ("1N5408", False),
    ("1SMA5919BT3G", True), ("MMSZ5V1", True), ("BZT52-C12", True), ("BAV99", False), ("SS14", False), ("SMAJ5.0A", False),
    ("MM3Z3V3", True), ("ZMM5V6", True), ("Zener 12V", True), ("PZU5.1", True), ("BAT54", False), ("D", False)])
def test_f103_the_names_of_the_zeners(name, zener):
    from kicad_placement.verify import is_zener
    assert is_zener(_r("D1", "CL", "GND", 0, 0, name)) is zener
    assert is_zener(_r("D1", "CL", "X", 0, 0, name)) is False                     # not to ground: a gate's, for one
    assert is_zener(_r("R1", "CL", "GND", 0, 0, name)) is False


def test_f103_a_zener_by_its_description():
    from kicad_placement.verify import is_zener
    d = _r("D1", "CL", "GND", 0, 0, "D")
    assert is_zener(replace(d, description="Zener diode")) and not is_zener(replace(d, description="LED with Zener diode"))
    assert not is_zener(replace(d, description="Schottky diode"))


@pytest.mark.parametrize("kw, extra, fed", [
    ({}, (), True),
    ({"rval": "4R7"}, (), False),                                                   # in series with a supply
    ({"value": "1N4148W"}, (), False),
    ({"value": "SMAJ5.0A"}, (), False),                                             # a protection (F79)
    ({"pin": "output"}, (), False),                                                 # something else feeds the net
    ({"pin": "power_out"}, (), False),
    ({"pin": "power_in"}, (), True),                                                # what the Zener supplies
    ({}, (("R2", "CL", "X", "1k"),), False),
    ({}, (("R2", "CL", "GND", "10k"),), True),                                      # its load
    ({}, (("L1", "CL", "X", "10u"),), False),
    ({}, (("J2", "CL", "GND", ""),), False),
    ({}, (("C1", "CL", "GND", "1u"), ("D3", "CL", "X", "BAV99"), ("TP1", "CL", "GND", "")), True),
    ({}, (("D4", "CL", "GND", "BZX84C5V1"),), False),                               # two: which one?
])
def test_f103_the_resistor_that_feeds_a_zener(kw, extra, fed):
    from kicad_placement.verify import mark_homes
    homes = mark_homes(_f103_board(*extra, **kw), {}).by_ref()["R1"].homes
    assert any(why == "zener" for *_, why in homes) is fed
    assert not fed or homes == (("1", "D1", "1", "zener"),)


def test_f103_the_zener_its_resistor_and_the_diode_in_series():
    """On a private board, the nets of the Zener and of the supply cross all the board, and each part went to the nearest
    point of its own: the resistor and the diode in series over 80 mm from the Zener. The three go one after the other,
    and the resistor on the side where the supply comes from."""
    from kicad_placement.place import _order, place
    from kicad_placement.verify import mark_homes
    b = mark_homes(_f103_board(), {})
    fixed = [h for h in b.footprints if h.ref in ("U1", "J1")]
    assert _order(b, {r: b.by_ref()[r] for r in ("D2", "R1", "D1")}, fixed, {}, {}) == ["D1", "R1", "D2"]
    done, placed, no_room = place(_f103_board(), {})
    hs, why = done.by_ref(), {c.ref: c for c in placed}
    gap = lambda a, i, z, k: hs[a].pads[i].polygon().distance(hs[z].pads[k].polygon())
    assert no_room == [] and gap("R1", 0, "D1", 0) < 2 and gap("R1", 1, "D2", 0) < 2
    assert why["R1"].reason == "next to the Zener it feeds, D1:1" and "VIN" not in why["R1"].detail
    assert why["D2"].reason == "next to the resistor of a Zener, in series with it, R1:2"
    assert hs["D1"].y < hs["R1"].y < hs["D2"].y < hs["J1"].y


@pytest.mark.parametrize("extra, kw, home", [
    ((), {}, (("1", "R1", "2", "series"),)),
    ((("C1", "S", "GND", "1n"),), {}, ()),                                          # the node goes somewhere else too
    ((), {"far": "GND"}, ()),
    ((), {"far": "S"}, ()),                                                         # shorted: in series with nothing
    ((), {"value": "1N4148W"}, ()),                                                 # no Zener
])
def test_f103_what_is_in_series_with_the_resistor(extra, kw, home):
    from kicad_placement.verify import mark_homes
    assert mark_homes(_f103_board(*extra, **kw), {}).by_ref()["D2"].homes == home


def test_f103_a_resistor_in_series_with_the_resistor():
    from kicad_placement.verify import mark_homes
    b = _f103_board()
    b = replace(b, footprints=[h if h.ref != "D2" else _r("R2", "S", "VIN", 32, -8, "560") for h in b.footprints])
    hs = mark_homes(b, {}).by_ref()
    assert hs["R1"].homes == (("1", "D1", "1", "zener"),) and hs["R2"].homes == (("1", "R1", "2", "series"),)


def test_f103_where_the_resistor_goes_with_its_diode_to_place():
    """With the diode still to be placed, its other side goes towards the net behind it, as if the diode were a wire."""
    from kicad_placement.place import _through
    from kicad_placement.verify import mark_homes
    b = mark_homes(_f103_board(), {})
    r1, every = b.by_ref()["R1"], b.nets()
    there = {n: [(h, p) for h, p in m if h.ref in ("U1", "J1", "D1")] for n, m in every.items()}
    seen = _through(r1, {"R1", "D2"}, every, there)
    assert [(h.ref, p.number) for h, p in seen["S"]] == [("J1", "1")] and seen["CL"] == there["CL"]
    assert there["S"] == []
    assert _through(r1, {"R1"}, every, there) is there                              # D2 is on the board already


def test_f103_a_shorted_part_that_the_rules_let_move_does_not_stop_place():
    from kicad_placement.place import place
    assert place(_f103_board(far="S"), {"movable": ["D2"]})[2] == []


def test_f103_the_resistor_does_not_step_on_the_copper_of_the_net_behind():
    """On a private board: looking for its site as if its pad were on the supply, the resistor went on a via of it."""
    from kicad_placement.place import place
    b = _f103_board()
    done, _, _ = place(b, {})
    p = done.by_ref()["R1"].pads[1]
    b = replace(b, vias=[Via(p.x + 0.7, p.y, 0.6, "VIN")])
    done, _, no_room = place(b, {})
    assert no_room == [] and pads_on_vias(done) == []
    assert done.by_ref()["R1"].pads[0].polygon().distance(done.by_ref()["D1"].pads[0].polygon()) < 2


# ------------------------------------------------------------------ F104: tracks that no longer join anything

BRANCHED = [(0, 0, 5, 0), (5, 0, 10, 0), (5, 0, 5, 5)]         # from A to B, and a branch to C


def _f104_net(lines, gone=(), pads=(("A", 0, 0), ("B", 10, 0), ("C", 5, 5)), vias=(), zones=(), back=()):
    """Net N, with a pad in each of `pads` and these tracks (those of `back`, on B.Cu) → which vias and tracks nothing
    needs, once read, without the parts `gone`."""
    from kicad_placement.copper import left_behind
    from kicad_placement.model import Track
    tracks = [Track(*p, 0.2, "B.Cu" if i in back else "F.Cu", "N") for i, p in enumerate(lines)]
    b = Board("x", "", [_footprint(r, x, y, [_pad("1", x, y, "N", w=0.6, h=0.6)]) for r, x, y in pads], None,
              tracks=tracks, vias=[Via(x, y, 0.6, "N", loose) for x, y, loose in vias], zones=list(zones))
    assert not left_behind(b).any()                                # with every part in its place, all of them count
    out = left_behind(replace(b, footprints=[h for h in b.footprints if h.ref not in gone]))
    return [f"v{i}" if i < len(vias) else i - len(vias) for i in map(int, np.flatnonzero(out))]


@pytest.mark.parametrize("gone, behind", [("C", [2]), ("B", [1]), ("BC", [0, 1, 2]), ("ABC", [0, 1, 2])])
def test_f104_a_track_counts_while_it_joins_two_ends(gone, behind):
    assert _f104_net(BRANCHED, gone) == behind


def test_f104_what_the_tracks_of_a_net_join():
    from kicad_placement.model import Zone
    through = (("A", 0, 0), ("C", 5, 0), ("B", 10, 0))
    assert _f104_net(BRANCHED[:2], "C", through) == []             # C was half way: its tracks go on from A to B
    # they touch by their width only, end to end and side by side
    aside = (("A", 0, 0), ("B", 10, 0), ("C", 2, 5))
    for a, b in ((5, 5), (6, 4)):
        assert _f104_net([(0, 0, a, 0), (b, 0.15, 10, 0.15), (2, 0, 2, 5)], "C", aside) == [2]
        assert _f104_net([(0, 0, a, 0), (b, 0.15, 10, 0.15), (2, 0, 2, 5)], "B", aside) == [1]
    assert _f104_net([(0, 0, 4.7, 0), (5, 0, 10, 0)], "B") == [1]  # they do not touch: the first goes to an end of its own
    # a loop between A and B, with C on one of its sides
    loop = [(0, 0, 5, 5), (5, 5, 10, 0), (0, 0, 10, 0)]
    assert _f104_net(loop, "C") == [] and _f104_net(loop, "BC") == [0, 1, 2]
    # a routing half done: an open end is something to join, and a via whose plane is not drawn yet, too
    assert _f104_net([*BRANCHED, (5, 5, 5, 9)], "C") == []
    assert _f104_net(BRANCHED, "C", vias=[(5, 5, False)]) == []
    assert _f104_net([(0, 0, 3, 0)], "A", vias=[(3, 0, False)]) == ["v0", 0]
    # through two vias and the other side; then, down to a zone
    under = [(0, 0, 3, 0), (3, 0, 7, 0), (7, 0, 10, 0)]
    assert _f104_net(under, "C", vias=[(3, 0, False), (7, 0, False)], back={1}) == []
    assert _f104_net(under, "BC", vias=[(3, 0, False), (7, 0, False)], back={1}) == ["v0", "v1", 0, 1, 2]
    plane = [Zone("N", ("B.Cu",), box(2, -2, 12, 2))]
    down = [(0, 0, 3, 0), (10, 0, 11, 0)]
    assert _f104_net(down, "B", vias=[(3, 0, False), (11, 0, False), (6, 1, True)], zones=plane) == ["v1", 1]
    for x, gone in ((6, "ABC"), (10, "B")):                        # a loose via always counts, also that of a pad
        assert _f104_net([], gone, vias=[(x, 0, True)], zones=plane) == []


def test_f104_a_pad_is_there_if_one_of_its_net_is():
    """The part may turn round, or another take its place: what matters is a pad of that net at the end of the track."""
    from kicad_placement.copper import left_behind
    from kicad_placement.model import Track
    r1 = _r("R1", "N", "N", 5, 0)
    b = Board("x", "", [r1, _footprint("U1", 0, 0, [_pad("1", 0, 0, "N")])], None,
              tracks=[Track(0, 0, 4.5, 0, 0.2, "F.Cu", "N")])
    assert not left_behind(b).any()
    turned, moved = (replace(b, footprints=[r1.move_to(x, 0, 180), b.footprints[1]]) for x in (5, 5.3))
    assert [left_behind(p).tolist() for p in (turned, moved)] == [[False], [True]]


def _f104_board(r1=(16, 14), out=()):
    """U1 with VDD and SIG on its right. The track of SIG goes to R1 past the front of VDD, where C1 (100 nF) goes. `out`:
    the tracks of the other side of R1."""
    from kicad_placement.model import Track
    u1 = Footprint("U1", "", "IC", 10, 20, 0.0, "F",
                   [_pin("1", "VDD", 12.5, 20, "power_in", 0.8, 0.4), _pin("2", "GND", 7.5, 20, "power_in", 0.8, 0.4),
                    _pin("3", "SIG", 12.5, 21, "output", 0.8, 0.4)], box(7, 17, 13, 23))
    j1 = Footprint("J1", "", "Conn", 35, 30, 0.0, "F", [_pin("1", "OUT", 34, 30, "passive", 1, 1),
                                                         _pin("2", "GND", 36, 30, "passive", 1, 1)], box(33, 29, 37, 31))
    x, y = r1
    way = [(12.5, 21, 13.8, 21), (13.8, 21, 13.8, y), (13.8, y, x - 0.5, y)]
    return Board("x", "", [u1, j1, _r("R1", "SIG", "OUT", x, y, "33"), _r("C1", "VDD", "GND", 25, 10, "100n")],
                 box(0, 0, 40, 40), tracks=[Track(*p, 0.2, "F.Cu", "SIG") for p in way]
                 + [Track(*p, 0.2, "F.Cu", "OUT") for p in out])


def _f104_gap(board):
    hs = board.by_ref()
    return hs["C1"].pads[0].polygon().distance(hs["U1"].pads[0].polygon())


def test_f104_the_tracks_of_what_moves_are_not_in_the_way():
    """F104 (a private board, routed, placed again from scratch): the input capacitors of a converter went 7 and 11 mm
    from it. There was no room at its pins, between tracks that joined them only to parts that had moved too."""
    from kicad_placement.copper import BoardCopper, pads_on_tracks
    from kicad_placement.place import place
    b = _f104_board()
    clear, _, _ = place(replace(b, tracks=[]), {})
    done, _, no_room = place(b, {})
    assert no_room == [] and [(h.ref, h.x, h.y, h.angle) for h in done.footprints] == [
        (h.ref, h.x, h.y, h.angle) for h in clear.footprints]
    assert _f104_gap(done) < 0.6 and pads_on_tracks(done) == []
    # with R1 in its place, the track is needed: C1 goes round it. With `conservative`, all of them count, as R1 moves
    # only if it is worth it
    near = {"constraints": [{"type": "near", "a": "C1", "b": "U1:1", "max": 3}]}
    for rules, kw in (({}, {"movable": {"C1"}}), ({}, {"conservative": True}), (near, {"conservative": True})):
        kept, _, no_room = place(b, rules, **kw)
        assert no_room == [] and _f104_gap(kept) > _f104_gap(done) + 0.3
        assert next(BoardCopper(b).clashes(kept.by_ref()["C1"]), None) is None


def test_f104_a_part_that_ends_up_where_it_was_needs_its_tracks():
    """R1 has no site that meets its rule and stays: its track counts again, and C1, which was on it, moves away."""
    from kicad_placement.copper import pads_on_tracks
    from kicad_placement.place import place
    b, rep = _f104_board(), {}
    done, placed, no_room = place(b, {"constraints": [{"type": "zone", "refs": ["R1"], "rect": [8, 18, 9, 19]}]}, report=rep)
    assert no_room == ["R1"] and done.by_ref()["R1"] == b.by_ref()["R1"] and "it stays where it was" in rep["no_room"]["R1"]
    assert [c.ref for c in placed] == ["C1"] and pads_on_tracks(done) == [] and verify(done).overlaps == []
    assert "placed again: R1, without another site, stays there" in placed[0].reason


@pytest.mark.parametrize("improvements", [0, 2])
def test_f104_the_best_site_of_a_part_may_be_the_one_it_had(improvements):
    """R1 goes back to its very site, chosen after that of C1, on the track of the other side of R1: it counts again."""
    from kicad_placement.copper import pads_on_tracks
    from kicad_placement.place import place
    b = _f104_board((14, 21.5), out=[(14.5, 21.5, 14.5, 15), (14.5, 15, 34, 15), (34, 15, 34, 30)])
    clear, _, _ = place(replace(b, tracks=[]), {}, improvements=improvements)
    done, placed, no_room = place(b, {}, improvements=improvements)
    r1, c1 = (done.by_ref()[r] for r in ("R1", "C1"))
    assert no_room == [] and (r1.x, r1.y, r1.angle) == (14, 21.5, 0) and c1 != clear.by_ref()["C1"]
    assert pads_on_tracks(replace(clear, tracks=b.tracks, routing=b.routing)) != [] == pads_on_tracks(done)
    assert _f104_gap(done) < 3 and verify(done).overlaps == []


def test_f104_the_warning_tells_what_to_delete():
    from kicad_placement.place import place
    from kicad_placement.verify import routed_warning
    b = _f104_board()
    done, _, _ = place(b, {})
    assert len(routed_warning(b)) == 1 and "that still join something" in routed_warning(b)[0]
    assert routed_warning(done)[1].startswith("with the parts moved, 3 track pieces and 0 vias no longer join anything")
    assert "delete them before routing again (nets SIG)" in routed_warning(done)[1]


def _f104_room(end, half, *caps, outputs=()):
    """U1 with VA, VO and VB on its right, in a field of vias. The only room there is as far as x = `end`, `half` mm up
    and down. The parts, (ref, net, value), come from outside the field. `outputs`: which of the three is not a supply."""
    from kicad_placement.place import place
    u1 = Footprint("U1", "", "IC", 10, 20, 0.0, "F",
                   [_pin(n, n, 12.5, y, "output" if n in outputs else "power_in", 0.8, 0.4)
                    for n, y in (("VA", 18.8), ("VO", 20.0), ("VB", 21.2))]
                   + [_pin("4", "GND", 7.5, 20, "power_in", 0.8, 0.4)], box(7, 17, 13, 23))
    field = [Via(float(x), float(y), 0.6, "W", True) for x in np.arange(5, 22, 0.8) for y in np.arange(10.4, 30, 0.8)
             if not (6.6 < x < 13.4 and 16.6 < y < 23.4) and not (13 < x < end and abs(y - 20) < half)]
    parts = [_r(ref, net, "GND", 30, 8 + 4 * k, value) for k, (ref, net, value) in enumerate(caps)]
    done, log, no_room = place(Board("x", "", [u1, *parts], box(0, 0, 40, 40), vias=field), {})
    pads = {p.net: p.polygon() for p in done.by_ref()["U1"].pads}
    assert no_room == []
    return ({ref: done.by_ref()[ref].pads[0].polygon().distance(pads[net]) for ref, net, _ in caps},
            [c.ref for c in log if "needed the room" in c.reason])


@pytest.mark.parametrize("end, far", [(16.2, []), (15.4, ["C3"])])
def test_f104_the_part_of_least_value_does_not_split_the_room_of_two(end, far):
    """F104 (a private board): among the vias of a routed board, the only room at three pins was that of two 1 µF. The
    1 nF of the pin in the middle goes first, stood across both and sent them 17 and 19 mm away. The 1 µF go now first,
    and the 1 nF behind them, or farther if there is no room for the three."""
    mm, again = _f104_room(end, 1.0, ("C1", "VA", "1u"), ("C2", "VB", "1u"), ("C3", "VO", "1n"))
    assert [r for r, d in mm.items() if d > 6] == far and mm["C1"] < 0.5 and mm["C2"] < 0.5
    assert again == (far or ["C1", "C3"])


def test_f104_with_room_for_one_the_first_one_keeps_it():
    """C2 would fit where C1 is, but then C1 would be the one far away: nothing is gained, and all stays as it was."""
    mm, again = _f104_room(15.4, 0.7, ("C1", "VA", "1u"), ("C2", "VB", "1u"))
    assert mm["C1"] < 1 and mm["C2"] > 6 and again == []


@pytest.mark.parametrize("end, half, parts, far", [
    (15.4, 0.7, [("C1", "VA", "1u"), ("R1", "VO", "10k")], "R1"),
    (15.0, 1.1, [("R1", "VA", "10k"), ("C1", "VB", "1u"), ("C2", "VB", "1u")], "R1"),                  # the second one of VB
    (16.2, 1.0, [("C1", "VA", "10u"), ("C2", "VA", "100n"), ("C3", "VA", "100n"), ("C4", "VO", "100n")], "C1")])     # C4's pin
def test_f104_a_second_turn_does_not_take_the_capacitor_of_a_pin(end, half, parts, far):
    """F104 (a private board): a resistor went nearer to its pin on the site of the only 10 µF of a supply input, which
    ended up 6.9 mm away. Nor does another capacitor of a pin that has one already leave a pin without its only one."""
    mm, again = _f104_room(end, half, *parts, outputs={net for ref, net, _ in parts if ref[0] == "R"})
    assert [r for r, d in mm.items() if d > 6] == [far] and again == []


def test_f104_a_board_with_tracks_can_be_pickled():
    """What the tracks join goes with the board: a board that was read is saved and sent to other processes."""
    import pickle
    from kicad_placement.copper import BoardCopper
    b = _f104_board()
    BoardCopper(b)
    again = pickle.loads(pickle.dumps(b))
    assert b.routing is not None and again.tracks == b.tracks and [h.ref for h in again.footprints] == [h.ref for h in b.footprints]


def test_f104_with_the_source_taken_a_doubtful_owner_is_one_of_the_two(monkeypatch):
    """A 10 µF drawn between two ICs goes to the source of its net (F28). If another one is there, to one of those two:
    on a private board, with the tracks out of the way, it went to a gate with the room next to it."""
    from kicad_placement.place import _target_pins
    b = _f92_board(monkeypatch, {"C1": 0, "U1": 50, "U2": 60}, ("C1", 25, 20), ("C2", 26, 24))
    more = [_footprint(r, x, 23, [replace(_pad("1", x, 23, "VCC", w=0.6, h=0.6), pin_type=kind), _pad("2", x, 25, "GND"),
                                  _pad("3", x + 1, 25, "GND")], cy=box(x - 1.5, 22, x + 2, 26))
            for r, x, kind in (("U3", 10, "power_out"), ("U4", 40, "power_in"))]
    b = replace(b, footprints=b.footprints + more)

    def to(assigned):
        served = {tuple(v.split(":")) for v in assigned.values()}
        return sorted(k[0] for k, _ in _target_pins(b, b.nets(), b.by_ref()["C1"], "VCC", assigned, served))
    assert to({}) == ["U3"] and to({"C2": "U3:1"}) == ["U1", "U2"]
    assert to({"C2": "U3:1", "C1": "U4:1"}) == ["U4"]                                       # a rule comes first


def _f105_board(w, h, fixed, output):
    """A buck converter, its parts around it and what cannot move (x, y, width, height)."""
    x, y = w / 2, h / 2
    pins = (("1", "GND", "power_in", -1.25, -0.95), ("2", "SW", "power_out", -1.25, 0), ("3", "VIN", "power_in", -1.25, 0.95),
            ("4", "FB", "input", 1.25, 0.95), ("5", "EN", "input", 1.25, 0), ("6", "BST", "passive", 1.25, -0.95))
    u1 = Footprint("U1", "", "SOT-23-6", x, y, 0.0, "F",
                   [_pin(n, net, x + dx, y + dy, kind, 0.9, 0.5) for n, net, kind, dx, dy in pins], box(x - 2, y - 1.7, x + 2, y + 1.7))
    small, large = (dict(size=s, pitch=p, y=h + 10) for s, p in (((0.8, 0.95), 1.6), ((1.15, 1.8), 3.0)))
    parts = [_two("L1", "4u7", 4, ("SW", "VOUT"), (1.5, 4.0), 3.75, y=h + 10), _two("C1", "10u", 12, ("VIN", "GND"), **large),
             _two("C3", "100n", 30, ("BST", "SW"), **small), _two("R1", "53k6", 34, ("VOUT", "FB"), **small),
             _two("R2", "10k", 38, ("FB", "GND"), **small)] + [_two("C2", "22u", 20, ("VOUT", "GND"), **large)] * output
    parts += [Footprint(f"J{k}", "", "Conn", a + c / 2, b + d / 2, 0.0, "F",
                        [_pin("1", "", a + c / 2, b + d / 2, "passive", 0.5, 0.5)], box(a, b, a + c, b + d))
              for k, (a, b, c, d) in enumerate(fixed, 1)]
    return Board("x", "", [u1, *parts], box(0, 0, w, h))


_F105 = [(16, 12, [(10, 2, 6, 1.5), (4.5, 3.5, 1, 1.5)], True),              # this one, only from the opposite order
         (16, 12, [(4, 8, 2, 3.5)], True),                                   # only from what there is, and the input loop grows
         (18, 14, [(3.5, 1, 6, 4)], True),                                   # none far from its pin: nothing to do
         (16, 12, [], False)]                                                # the input capacitor, in the improvement after it


def _f105_mm(done):
    at = {p.net: (p.x, p.y) for p in done.by_ref()["U1"].pads}
    return {ref: max(math.dist((p.x, p.y), at[p.net]) for p in done.by_ref()[ref].pads if p.net in nets) for ref, nets in
            (("L1", {"SW"}), ("C1", {"VIN"}), ("C3", {"SW", "BST"}), ("R1", {"FB"}), ("R2", {"FB"}))}


@pytest.mark.parametrize("it", _F105)
def test_f105_the_parts_of_a_converter_keep_their_room_at_it(it):
    """F105 (a private board): the bootstrap capacitor and the feedback of a buck converter go last in the greedy order,
    and found the room at their pins taken by the inductor and the input capacitor. On these small boards it is the
    inductor that was left far from its pin: placed again together, it goes from 6.3, 6.1 and 7 mm to 3.1, pad to pad."""
    from kicad_placement.place import place
    done, _, no_room = place(_f105_board(*it), {})
    mm = _f105_mm(done)
    assert no_room == [] and verify(done).overlaps == []
    assert max(mm.values()) < 6 and mm["C1"] < 4.5, mm                        # not at the expense of the input capacitor


def test_f105_never_at_the_expense_of_the_input_loop():
    """On a public board, the parts of a converter placed again together took its input loop from 2 to 4.2 mm for next to
    nothing. Here the inductor would come from 6.1 to 3.1 mm from its pin, with the input loop from 0.7 to 5.4 mm."""
    from kicad_placement.place import place
    from kicad_placement.together import _hot
    loops = {k[1]: mm for k, mm in _hot(place(_f105_board(16, 12, [(1.5, 9, 5.5, 3)], True), {})[0]).items()}
    assert loops["input_mm"] < 1, loops


def test_f105_with_a_single_improvement_and_never_in_the_conservative_mode():
    from kicad_placement.place import place
    assert max(_f105_mm(place(_f105_board(*_F105[1]), {}, improvements=1)[0]).values()) < 6
    greedy = place(_f105_board(*_F105[0]), {}, improvements=0)[0]
    assert max(_f105_mm(greedy).values()) > 6                                 # it has what to do
    kept = place(greedy, {}, conservative=True)[0]
    assert [(h.ref, h.x, h.y, h.angle) for h in kept.footprints] == [(h.ref, h.x, h.y, h.angle) for h in greedy.footprints]


def test_f105_no_capacitor_is_left_with_its_way_blocked(monkeypatch):
    """On a public board, the parts of a converter placed again together left an output capacitor with the way to its pin
    blocked, and no other site for it. Here C1 moves unless told that it would be blocked anywhere else."""
    from kicad_placement import place as p
    measured, had = p.decoupling, []

    def only_there(board, *args, **more):
        out, c1 = measured(board, *args, **more), board.by_ref().get("C1")
        if more.get("only") is not None and c1 is not None:                  # the first time, what there was
            had.append((c1.x, c1.y, c1.angle))
            out = [{**d, "blocked": d["ref"] == "C1" and had[-1] != had[0]} for d in out]
        return out

    def c1():
        h = p.place(_f105_board(*_F105[0]), {})[0].by_ref()["C1"]
        return h.x, h.y, h.angle
    free = c1()
    monkeypatch.setattr(p, "decoupling", only_there)
    assert c1() == had[0] != free


def test_f107_parts_that_share_a_reference():
    """F107 (public boards: a panel and one with 133 stitching vias named STITCH1): since F49 `measure` saw all of them
    where the last one is, with thousands of overlaps that do not exist, and `place` and `orient` lost them."""
    from kicad_placement.copper import left_behind
    from kicad_placement.model import Track
    from kicad_placement.orient import orient
    from kicad_placement.place import place
    holes = [_footprint("TP", x, y, [_pad("1", x, y, "GND")]) for x, y in ((14, 24), (30, 5), (5, 35))]
    b = _f104_board((14, 21.5), out=[(14.5, 21.5, 14.5, 15), (14.5, 15, 34, 15), (34, 15, 34, 30)])
    b = replace(b, footprints=[*holes[:2], *b.footprints, holes[2]],
                tracks=[*b.tracks, *(Track(*p, 0.2, "F.Cu", "GND") for p in ((30, 5, 38, 5), (38, 5, 38, 30), (38, 30, 36, 30)))])
    assert b.repeated() == {"TP"} and verify(b).overlaps == [] and not any("share a ref" in w for w in verify(b).warnings)
    pair = {"constraints": [{"type": "near", "a": "C1", "b": "R1", "max": 5}]}
    for done in (orient(b, {})[0], place(b, {})[0], place(b, pair)[0], place(b, {}, conservative=True)[0]):
        assert [(h.x, h.y) for h in done.footprints if h.ref == "TP"] == [(14, 24), (30, 5), (5, 35)]
        assert len(done.footprints) == len(b.footprints) and verify(done).overlaps == []
        assert not left_behind(done)[6:].any()                     # nor are the tracks of the one at (30, 5) left behind
    two = _f64_board(extra=[_footprint("TP", x, 9, [_pad("1", x, 9, "GND")]) for x in (-10, 10)])           # with pairs
    assert [h.x for h in place(two, {})[0].footprints if h.ref == "TP"] == [-10, 10]
    # two resistors with one reference, the wrong way round: `apply` could not tell which one to move
    b = _f104_board()
    b = replace(b, footprints=[*b.footprints, *(_r("R9", "OUT", "SIG", 20, y, "33") for y in (24, 26))])
    assert any("share a reference (R9)" in w for w in verify(b).warnings)
    for done, changes in (orient(b, {}), place(b, {})[:2]):
        assert [(h.x, h.y, h.angle) for h in done.footprints if h.ref == "R9"] == [(20, 24, 0), (20, 26, 0)]
        assert "R9" not in {c.ref for c in changes}


def test_f106_references_outside_the_board():
    """A private board went to be ordered with three names on no silkscreen: KiCad's DRC only tells those that the edge cuts."""
    from kicad_placement.actions import problems
    there = _f97_part("R1", 10, 10)
    out, cut = _f97_part("R2", 10, 1.6, text=(0.0, -2.8)), _f97_part("R3", 20, 1.4)
    away, hidden = _f97_part("R4", 45, 10), _f97_part("R5", 15, 1.6, text=None)          # R4 is not placed yet: F32
    logo = replace(_f97_part("G1", 25, 1.6, text=(0.0, -2.8)), pads=[])
    r = verify(_f97_board(there, out, cut, away, hidden, logo))
    assert r.silk_off == ["R2"] and r.summary()["silk_off_board"] == 1 and {c["ref"] for c in r.silk} == {"R3"}
    assert "silkscreen: 1 reference outside the board, not printed: R2" in problems(r)
    hole = replace(_f97_board(there), outline=box(0, 0, 30, 30).difference(box(7, 6, 13, 9.24)))
    assert verify(hole).silk_off == ["R1"]                                   # its text, in a hole of the board
    assert verify(replace(_f97_board(out), outline=None)).silk_off == []


_F106_QFN = [(str(k + 1), *xy) for k, xy in enumerate([(-1.5, -0.5), (-1.5, 0.5), (-0.5, 1.5), (0.5, 1.5), (1.5, 0.5), (1.5, -0.5),
                                                      (0.5, -1.5), (-0.5, -1.5)])]
_F106_SOT = [("1", -1.1, -0.95), ("2", -1.1, 0), ("3", -1.1, 0.95), ("4", 1.1, 0.95), ("5", 1.1, -0.95)]


def _f106_part(ref="U1", mark=None, pads=_F106_QFN, angle=0.0, side="F", texts=(), library="Mine:QFN-8", **first):
    """A part whose pads and outline are the same turned 90°, unless `mark` is drawn. `first`: of its pad 1."""
    from kicad_placement.silk import Silk
    drawn = box(-2, -2, 2, 2).exterior.buffer(0.06)
    h = Footprint(ref, "", library, 0.0, 0.0, 0.0, side, [_pad(n, x, y, f"N{n}", w=0.4, h=0.4) for n, x, y in pads], box(-2, -2, 2, 2))
    h.pads[0] = replace(h.pads[0], **first)
    silk = Silk(texts=tuple(texts), graphics={side: drawn if mark is None else drawn.union(mark)},
                openings={side: union_all([p.polygon() for p in h.pads])})
    return replace(h, silk=silk).move_to(10, 10, angle)


def _f106_told(*parts, silk=None):
    from kicad_placement.pin1 import unmarked
    return {x["ref"]: x["mm"] for x in unmarked(_f97_board(*parts, silk=silk))}


def _dot(size, x=-2.5, y=-0.5):
    return Point(x, y).buffer(size / 2)


@pytest.mark.parametrize("angle, side", [(0, "F"), (90, "F"), (37.5, "F"), (180, "B")])
def test_f106_a_mark_of_pin_1_that_can_be_seen(angle, side):
    """The user's own measure: a dot of 0.14 or 0.2 mm cannot be told apart, one of 0.25 can."""
    told = lambda mark: _f106_told(_f106_part(mark=mark, angle=angle, side=side))
    assert told(None) == {"U1": None}
    assert told(_dot(0.14)) == {"U1": pytest.approx(0.14, abs=0.011)} and told(_dot(0.2)) == {"U1": pytest.approx(0.2, abs=0.011)}
    assert told(_dot(0.25)) == told(_dot(0.5)) == {}
    assert told(_dot(0.5, -1.5)) == {"U1": None}                             # over the pad: the mask leaves none of it
    assert told(box(-3, -0.54, -2.5, -0.46)) == {"U1": None}                 # a line of 0.08 mm is not printed
    assert told(box(-3, -0.56, -2.06, -0.44)) == {}


def test_f106_what_is_a_mark_and_what_needs_none():
    from kicad_placement.silk import Silk, Text
    one = Text("1", -2.5, -0.5, 0.0, "F", 0.5, 0.5, 0.1)
    assert _f106_told(_f106_part(texts=[one])) == {} and _f106_told(_f106_part(texts=[replace(one, value="REV")])) == {"U1": None}
    assert _f106_told(_f106_part(shape="circle", kind="thru_hole")) == {} != _f106_told(_f106_part(shape="circle"))
    open_corner = _f106_part()
    open_corner.silk.graphics["F"] = open_corner.silk.graphics["F"].difference(box(-2.1, -2.1, -1.4, -1.4))
    assert _f106_told(open_corner) == {}
    # a T: what it has at each side of its stem is small, but they are seen together
    t = union_all([box(-0.08, -0.3, 0.08, 0.3), box(-0.225, 0.15, 0.225, 0.3)])
    assert _f106_told(_f106_part(mark=t)) == {}
    # drawn on the board, next to the part: all of it, and on its side
    assert _f106_told(_f106_part(), silk=Silk(graphics={"F": _dot(0.4, 7.9, 9.5)})) == {}
    for silk in (Silk(graphics={"B": _dot(0.4, 7.9, 9.5)}), Silk(graphics={"F": _dot(0.4, 5, 9.5)}),
                 Silk(graphics={"F": box(0, 7, 20, 7.9)})):
        assert _f106_told(_f106_part(), silk=silk) == {"U1": None}
    # it goes in one way only, or either way will do
    assert _f106_told(_f106_part(pads=_F106_SOT)) == {}
    for ref in ("J1", "RN1", "SW2", "FL1", "JP3", "L4"):
        assert _f106_told(_f106_part(ref)) == {}
    for ref in ("X1", "Y2", "D3", "Q4", "IC5", "T6", "LED7"):
        assert _f106_told(_f106_part(ref)) == {ref: None}
    assert _f106_told(_f97_part("D1", 10, 10)) == {}                         # of two pads: the cathode is another matter


def test_f106_a_mark_on_a_layer_that_is_not_printed(tmp_path):
    """Read from the file: the marks of two chips of a private board were on User.3, and nobody saw it until the end."""
    from kicad_placement.actions import measure, problems
    pads = "".join(f'(pad "{n}" smd rect (at {x} {y}) (size 0.4 0.4) (layers "F.Cu" "F.Mask"))' for n, x, y in _F106_QFN)
    dot = lambda layer, r: (f'(fp_circle (center -2.5 -0.5) (end {-2.5 + r} -0.5) (stroke (width 0) (type solid)) (fill yes) '
                            f'(layer "{layer}"))')
    part = lambda ref, x, marks: (f'(footprint "Mine:QFN-8" (layer "F.Cu") (at {x} 10) (property "Reference" "{ref}" (at 0 -3) '
                                  f'(layer "F.SilkS")) {pads} {marks})')
    f = tmp_path / "f106.kicad_pcb"
    f.write_text('(kicad_pcb (gr_rect (start 0 0) (end 40 20) (stroke (width 0.1) (type solid)) (fill no) (layer "Edge.Cuts"))'
                 + part("U1", 10, dot("User.3", 0.3)) + part("U2", 20, dot("F.SilkS", 0.07)) + part("U10", 30, dot("F.SilkS", 0.15))
                 + ")", encoding="utf-8")
    r = measure(f)
    assert r.no_pin1 == [{"ref": "U1", "mm": None}, {"ref": "U2", "mm": pytest.approx(0.14, abs=0.011)}]
    assert r.summary()["no_pin1_mark"] == 2
    assert [x for x in problems(r) if "silkscreen" in x] \
        == [f"silkscreen: 2 parts with no mark of pin 1, or too small to be seen: U1, U2 ({r.no_pin1[1]['mm']} mm)"]


def test_f106_what_is_told_of_the_silkscreen_is_not_cut():
    """With over 200 problems, most of them overlaps, the limit of 40 lines left out the three of the silkscreen."""
    from kicad_placement.actions import problems
    from kicad_placement.verify import Report
    rep = Report(overlaps=[{"a": f"C{k}", "b": "U1", "mm2": 1.0, "assumed": []} for k in range(50)], silk_off=["SW10", "SW2"],
                 silk=[{"ref": "R1", "with": "R2", "what": "text"}], no_pin1=[{"ref": "U2", "mm": None}])
    told = problems(rep)
    assert len(told) == 41 and told[36].startswith("overlap C36") and told[37] == "… and 13 more (see the JSON)"
    assert [x.split(":")[1].strip() for x in told[38:]] == ["1 reference clashes", "2 references outside the board, not printed",
                                                           "1 part with no mark of pin 1, or too small to be seen"]
    assert "SW2, SW10" in told[39] and problems(rep, 100)[:50] == problems(replace(rep, silk=[], silk_off=[], no_pin1=[]), 100)


_F108_EDGE = '(gr_rect (start 0 0) (end 20 20) (stroke (width 0.1) (type solid)) (fill no) (layer "Edge.Cuts"))'
_F108_FLAT = {"no width": ("rect", "(start 0 1) (end 0 2)"), "no height": ("rect", "(start -0.5 1) (end 0.5 1)"),
              "in a line": ("poly", "(pts (xy 0 1) (xy 0 2) (xy 0 1.5))")}
_F108_DOT = {"rectangle": ("rect", "(start 0 1) (end 0 1)"), "circle": ("circle", "(center 0 1) (end 0 1)"),
             "line": ("line", "(start 0 1) (end 0 1)"), "polygon": ("poly", "(pts (xy 0 1) (xy 0 1) (xy 0 1))")}


def _f108_drawing(shape, layer, width=0.12, fill="no", of="fp"):
    kind, points = shape
    return f'({of}_{kind} {points} (stroke (width {width}) (type solid)) (fill {fill}) (layer "{layer}"))'


def _f108_read(tmp_path, drawings="", board="", edge=_F108_EDGE, pads=(("1", -0.5, 0), ("2", 0.5, 0))):
    """A board read from its file, with a part at (10, 10) that has those `drawings`."""
    f = tmp_path / "f108.kicad_pcb"
    f.write_text(f'(kicad_pcb {edge} {board} (footprint "Mine:X" (layer "F.Cu") (at 10 10) (property "Reference" "U1" (at 0 -3) '
                 '(layer "F.SilkS")) ' + "".join(f'(pad "{n}" smd rect (at {x} {y}) (size 0.4 0.4) (layers "F.Cu" "F.Mask") '
                                                 f'(net "N{n}"))' for n, x, y in pads) + f" {drawings}))", encoding="utf-8")
    return read_board(f)


@pytest.mark.parametrize("name", _F108_FLAT)
def test_f108_a_drawing_with_no_area_is_the_line_that_is_printed(tmp_path, name):
    """The leads of the 43 LED_THT:LED_*_Horizontal_* of KiCad are rectangles of no width, and no board with one was read."""
    silk = lambda fill, width: _f108_read(tmp_path, _f108_drawing(_F108_FLAT[name], "F.SilkS", width, fill)).footprints[0].silk.graphics
    (ax, ay), (bx, by) = ((-0.5, 1), (0.5, 1)) if name == "no height" else ((0, 1), (0, 2))
    line = LineString([(ax, ay), (bx, by)])
    for fill in ("no", "yes"):
        assert silk(fill, 0.12)["F"].symmetric_difference(line.buffer(0.06)).area < 1e-3
    assert silk("no", 0)["F"].symmetric_difference(line.buffer(0.05)).area < 1e-3      # KiCad prints it, with 0.1 mm
    assert silk("yes", 0) == {}                                                        # and nothing of this one


@pytest.mark.parametrize("name", _F108_DOT)
def test_f108_a_drawing_on_one_point_is_a_dot(tmp_path, name):
    got = _f108_read(tmp_path, _f108_drawing(_F108_DOT[name], "F.SilkS")).footprints[0].silk.graphics["F"]
    assert got.symmetric_difference(Point(0, 1).buffer(0.06)).area < 1e-3


def test_f108_an_outline_that_crosses_itself(tmp_path):
    """A figure of eight that is not filled ended in the same error as the LED: it is drawn with its line, empty inside."""
    eight = ("poly", "(pts (xy -1 1) (xy 1 2) (xy 1 1) (xy -1 2))")
    got = lambda **k: _f108_read(tmp_path, _f108_drawing(eight, "F.SilkS", **k)).footprints[0].silk.graphics["F"]
    line = LineString([(-1, 1), (1, 2), (1, 1), (-1, 2), (-1, 1)])
    assert got().symmetric_difference(line.buffer(0.06)).area < 1e-3 and not got().covers(Point(0.8, 1.5))
    assert got(width=0, fill="yes").area == pytest.approx(1.0)
    # as a courtyard and as the edge of the board: its two halves
    h = _f108_read(tmp_path, _f108_drawing(eight, "F.CrtYd", 0.05)).footprints[0]
    assert h.courtyard.area == pytest.approx(1.0) and not h.no_courtyard
    edge = ("poly", "(pts (xy 0 0) (xy 20 20) (xy 20 0) (xy 0 20))")
    assert _f108_read(tmp_path, edge=_f108_drawing(edge, "Edge.Cuts", of="gr")).outline.area == pytest.approx(200)


@pytest.mark.parametrize("shape", [*_F108_FLAT.values(), *_F108_DOT.values()])
def test_f108_a_courtyard_or_a_hole_with_no_area_is_as_if_not_drawn(tmp_path, shape):
    from kicad_placement.place import place
    bare, b = _f108_read(tmp_path), _f108_read(tmp_path, _f108_drawing(shape, "F.CrtYd", 0.05), _f108_drawing(shape, "Edge.Cuts", 0.1, of="gr"))
    assert b.footprints[0].no_courtyard and b.footprints[0].courtyard.equals(bare.footprints[0].courtyard)
    assert b.outline.equals(box(0, 0, 20, 20)) and verify(b).summary() == verify(bare).summary()
    place(b, {})
    assert _f108_read(tmp_path, edge=_f108_drawing(shape, "Edge.Cuts", 0.1, of="gr")).outline is None


@pytest.mark.parametrize("shape, fill", [(_F108_FLAT["no width"], "no"), (_F108_DOT["line"], "no"),
                                         (("poly", "(pts (xy -1 1) (xy 1 1) (xy 1 2) (xy 1 3) (xy 1 2) (xy -1 2))"), "yes")])
def test_f108_a_mask_drawn_with_a_line_of_no_width(tmp_path, shape, fill):
    """What had no area was left in the mask, and with no silkscreen in the part, looking for its mark of pin 1 (F106) ended
    in an error."""
    b = _f108_read(tmp_path, _f108_drawing(shape, "F.Mask", 0, fill), pads=_F106_QFN)
    assert [x["ref"] for x in verify(b).no_pin1] == ["U1"]
    assert {g.geom_type for g in b.footprints[0].silk.openings["F"].geoms} == {"Polygon"}


# ------------------------------------------------------------------ F109

def _f109_board(**r1):
    """The reference of R1 is on the pads of R2; that of R3, outside the board; that of R4, under U1, between its pads. The
    one of R5 has nothing wrong. No courtyard is on another."""
    u1 = replace(_f97_part("U1", 20, 20, text=None), pads=[_pad("1", 16, 20, "A"), _pad("2", 24, 20, "B")], courtyard=box(15, 17, 25, 23))
    u1 = replace(u1, silk=replace(u1.silk, body=box(-4, -3, 4, 3), openings={"F": box(-4.5, -0.5, -3.5, 0.5).union(box(3.5, -0.5, 4.5, 0.5))}))
    return _f97_board(_f97_part("R1", 10, 10, **r1), _f97_part("R2", 10, 8.4, text=None), _f97_part("R3", 20, 1.6, text=(0.0, -2.8)),
                      _f97_part("R4", 20, 24, text=(0.0, -2.0)), u1, _f97_part("R5", 5, 20))


def _f109_texts(monkeypatch, board):
    """What `texts` says of a board that is in no file."""
    monkeypatch.setattr(actions, "read_board", lambda path: board)
    return actions.texts("f109.kicad_pcb")


def test_f109_the_references_move_and_no_part_does(monkeypatch):
    """On a board with its tracks, `measure` told these three and nothing moved them: `place` and `orient` only look at
    what they have moved themselves."""
    from kicad_placement.silk import clashes, outside, relocate, tidy
    board = _f109_board()
    found = tidy(board)
    assert relocate(board, board).moved == () and (found.moved, found.no_room) == ((0, 2, 3), ())
    assert clashes(found.board, bodies=True) == [] == outside(found.board)
    for h, now in zip(board.footprints, found.board.footprints):
        assert (h.x, h.y, h.angle, h.pads) == (now.x, now.y, now.angle, now.pads)
        assert (h.silk == now.silk) is (h.ref not in ("R1", "R3", "R4"))
    assert tidy(found.board).moved == ()                                     # and once there, they stay
    res, after = _f109_texts(monkeypatch, board)
    assert [(x["ref"], x["why"]) for x in res["texts"]] == [("R1", "covered by R2; over the pads of R2"), ("R3", "outside the board"),
                                                            ("R4", "covered by U1")]
    assert res["texts"][1]["from"] == [20.0, -1.2, 0.0]
    for x in res["texts"]:
        assert _f97_text(found.board, x["ref"]) == (x["x"], x["y"], x["angle"])
    assert res["texts_no_room"] == [] and res["not_touched"] == {} and after.silk == after.silk_off == []
    assert res["summary"] == {"silk_clashes": {"before": 1, "after": 0}, "silk_off_board": {"before": 1, "after": 0},
                              "covered": {"before": 2, "after": 0}}


def test_f109_that_of_a_locked_part_moves_and_a_locked_one_does_not(monkeypatch):
    """To lock a part is not to lock its text: on a board with its tracks the connectors are usually locked."""
    res, _ = _f109_texts(monkeypatch, _f109_board(locked=True))
    assert [x["ref"] for x in res["texts"]] == ["R1", "R3", "R4"] and res["not_touched"] == {}
    res, after = _f109_texts(monkeypatch, _f109_board(text_locked=True))
    assert [x["ref"] for x in res["texts"]] == ["R3", "R4"] and res["not_touched"] == {"R1": "that text is locked"}
    assert res["summary"]["silk_clashes"] == {"before": 1, "after": 1} and {c["ref"] for c in after.silk} == {"R1"}


def test_f109_what_it_cannot_move_is_told(monkeypatch):
    """Two parts called R1 (F107): `apply` could not tell one from the other. And the parts that are not placed yet (F32)
    say nothing of the board."""
    board = _f109_board()
    twins = replace(board, footprints=[replace(h, ref="R1") if h.ref == "R5" else h for h in board.footprints])
    res, _ = _f109_texts(monkeypatch, twins)
    assert [x["ref"] for x in res["texts"]] == ["R3", "R4"] and res["not_touched"] == {"R1": "several parts share that reference"}
    row = [_f97_part("C1", 40, 10), _f97_part("C2", 40, 8.4, text=None)]
    res, _ = _f109_texts(monkeypatch, replace(board, footprints=board.footprints + row))
    assert [x["ref"] for x in res["texts"]] == ["R1", "R3", "R4"] and set(res["not_touched"].values()) <= {"its part is outside the board"}


@pytest.mark.parametrize("gap, clash", [(0.1, True), (0.2, False), (0.28, False)])
def test_f109_the_clearance_between_two_references(gap, clash):
    """Each was taken with all the clearance around, so two of them were asked for twice what KiCad's DRC asks: on two
    private boards, 14 clashes that the DRC does not give."""
    from kicad_placement.silk import outline
    r1 = _f97_part("R1", 10, 10)
    x0, _, x1, _ = outline(r1.silk.reference, r1).bounds
    board = _f97_board(r1, _f97_part("R2", 14, 10, text=(x1 - x0 + gap - 4, -1.4)))
    assert _f97_told(replace(board, silk_clearance=0.15)) == ({("R1", "R2", "text")} if clash else set())


def test_f109_a_reference_does_not_go_on_one_that_stays():
    """The only hole in the drawing of the board is next to R1, and the text of J100, which does not fit in it, is there. It
    has no place, so R1 has none either: it was told as moved, and it was on the other one."""
    from kicad_placement.silk import Silk, tidy
    hole = box(8.7, 7.6, 11.3, 9.4)
    wall = Silk(graphics={"F": box(1, 1, 29, 29).difference(hole)})
    r1, j100 = _f97_part("R1", 10, 10, text=(0.0, 3.0)), _f97_part("J100", 10, 20, text=(0.0, -11.5))
    alone = tidy(_f97_board(r1, silk=wall))
    assert alone.moved == (0,) and hole.contains(Point(alone.board.footprints[0].silk.reference.on_board(r1)[:2]))
    found = tidy(_f97_board(r1, j100, silk=wall))
    assert (found.moved, found.no_room) == ((), (0, 1))


def _f109_applied(monkeypatch, board, kboard, **options):
    places = read_texts(_f109_texts(monkeypatch, board)[0])
    return apply(board, [], kboard, texts=places, **options), places


def test_f109_apply_moves_only_the_texts_in_one_commit(monkeypatch):
    board = _f109_board(locked=True)
    kboard = _kicad_that_applies(board)
    rep, places = _f109_applied(monkeypatch, board, kboard)
    assert rep.ok and rep.texts_moved == ["R1", "R3", "R4"] and rep.applied == rep.mismatched == rep.warnings == []
    assert kboard.commits == ["silkscreen: 3 references"] == [rep.commit]
    there = {f.reference_field.text.value: f for f in kboard.get_footprints()}
    for h in board.footprints:
        assert kboard.where(h.ref) == pytest.approx((h.x, h.y, h.angle)) and there[h.ref].locked is h.locked
    for m in places:
        t = there[m.ref].reference_field.text
        assert (t.position.x / 1e6, t.position.y / 1e6, t.attributes.angle % 360) == pytest.approx((m.x, m.y, m.angle))
    again, _ = _f109_applied(monkeypatch, board, kboard)                     # the file is still the old one: not saved
    assert again.ok and again.unchanged == ["R1", "R3", "R4"] and again.texts_moved == [] and len(kboard.commits) == 1


@pytest.mark.parametrize("hand, told", [("moved", "R5: its reference, in KiCad (5.000, 21.400) 0°, in the file (5.000, 18.600) 0°"),
                                        ("hidden", "R5: its reference, not printed in KiCad, on the front in the file")])
def test_f109_apply_wants_the_other_texts_where_they_were(monkeypatch, hand, told):
    """The places were looked for among the texts of the file: with others in KiCad, they may no longer be free."""
    from kipy.geometry import Vector2
    board = _f109_board()
    kboard = _kicad_that_applies(board)
    r5 = next(f for f in kboard.get_footprints() if f.reference_field.text.value == "R5")
    if hand == "moved":
        r5.reference_field.text.position = Vector2.from_xy(5_000_000, 21_400_000)
    else:
        r5.reference_field.visible = False
    kboard.update_items([r5])
    rep, _ = _f109_applied(monkeypatch, board, kboard)
    assert rep.refused == ["mismatched"] and rep.mismatched == [told] and not kboard.commits
    rep, _ = _f109_applied(monkeypatch, board, kboard, force_mismatched=True)
    assert rep.ok and rep.texts_moved == ["R1", "R3", "R4"] and len(kboard.commits) == 1


def test_f109_apply_leaves_what_has_changed_in_kicad(monkeypatch):
    """R1 has been moved by hand since the file was saved, R3 has its text hidden now, and that of R4 is locked: none goes
    where it was going, even if the board is accepted as it is."""
    board = _f109_board()
    kboard = _kicad_that_applies(board, {"R1": (5, 10, 0)})
    fps = {f.reference_field.text.value: f for f in kboard.get_footprints()}
    fps["R3"].reference_field.visible, fps["R4"].reference_field.text.locked = False, True
    kboard.update_items([fps["R3"], fps["R4"]])
    rep, _ = _f109_applied(monkeypatch, board, kboard, force_mismatched=True)
    assert rep.texts_moved == [] and rep.locked_refs == ["R4"] and not kboard.commits and not rep.commit
    assert [w.split(":")[0] for w in rep.warnings] == ["R1", "R3"] and all("its reference is not touched" in w for w in rep.warnings)


def test_f109_a_proposal_of_texts_without_its_texts(tmp_path):
    f = tmp_path / "t.json"
    f.write_text('{"texts": [{"ref": "R1", "x": 1, "y": 2, "angle": 0}]}', encoding="utf-8")
    with pytest.raises(ValueError, match="only moves reference texts"):
        actions.apply("f109.kicad_pcb", f, keep_texts=True)


@missing_by
def test_f109_a_public_board():
    """BY1515 as its designer left it: two of its references clash and another two are under a part with no room around."""
    from kicad_placement.silk import clashes
    res, after = actions.texts(BY)
    assert [x["ref"] for x in res["texts"]] == ["C16", "U5"] and res["texts_no_room"] == ["R15", "R16"]
    assert len(clashes(read_board(BY))) == res["summary"]["silk_clashes"]["before"] == 2 and res["summary"]["silk_clashes"]["after"] == 0
    assert [(c["ref"], c["what"]) for c in after.silk] == [("R15", "body"), ("R16", "body")]


# ------------------------------------------------------------------ F110

def _f110_chip(ref, x, y, nets):
    """An 0201 of a reference design: no courtyard, and its pads are plain rectangles, 0.78 mm from end to end."""
    from kicad_placement.model import assumed_courtyard
    h = _f89_bare(ref, x, y, [(-0.265, 0, 0.25, 0.34), (0.265, 0, 0.25, 0.34)], nets=nets)
    h = replace(h, pads=[replace(p, shape="rect") for p in h.pads])
    return replace(h, courtyard=assumed_courtyard(h))


def _f110_gap(a, b) -> float:
    return min(p.polygon().distance(q.polygon()) for p in a.pads for q in b.pads)


@pytest.mark.parametrize("apart, mm2", [(1.1, 0), (0.78, 0), (0.73, 0.02 * 0.34), (0.53, 0.25 * 0.34 * 0.9)])
def test_f110_a_pad_on_top_of_another_of_its_net_is_an_overlap(apart, mm2):
    """In a line, each with a pad on N1. Touching is no overlap (F11); one on top of the other is: both parts cannot be
    soldered there. The outline assumed for a chip (F89) is as wide as the contact forgiven, and both came out as 0."""
    a = _f110_chip("L1", 10, 10, ("N0", "N1"))
    b = _f110_chip("C1", 10 + apart, 10, ("N1", "N2"))
    found = overlaps(Board("f110", "0", [a, b], box(0, 0, 20, 20)))
    assert bool(found) is bool(mm2)
    if mm2:
        assert found[0]["mm2"] >= round(mm2, 3) and found[0]["assumed"] == ["L1", "C1"]


def _f110_ladder():
    """A matching network whose 0201 have no courtyard, as those of a reference design."""
    pads = [_pad("1", 11.4, 10, "N0", w=0.8, h=0.25), _pad("2", 10, 11.4, "GND", w=0.3, h=0.8),
            _pad("3", 8.6, 10, "X", w=0.8, h=0.3)]
    parts = [("L1", "2n7", "N0", "N1"), ("C1", "1p", "N1", "GND"), ("L2", "3n3", "N1", "N2"),
             ("C2", "1p5", "N2", "GND"), ("C3", "22p", "N2", "N3"), ("C4", "1p", "N3", "GND")]
    return [Footprint("U1", "IC", "QFN", 10, 10, 0.0, "F", pads, box(8, 8, 12, 12)),
            Footprint("J1", "U.FL", "", 25, 10, 0.0, "F", [_pad("1", 24, 10, "N3"), _pad("2", 26, 10, "GND")],
                      box(23.2, 9, 26.8, 11)),
            *(replace(_f110_chip(r, 4 + 3 * k, 17, (a, b)), value=v) for k, (r, v, a, b) in enumerate(parts))]


def test_f110_a_matching_network_leaves_room_between_its_parts():
    """On a private board with the footprints of a reference design, eight pairs of parts of the matching networks
    went pad against pad, three of them one on top of the other: the lines took the parts as the board had them, with no
    room for a new site (F89), and the exact check forgives contact between pads of the same net (F11)."""
    from kicad_placement.place import place
    done, placed, no_room = place(Board("f110", "0", _f110_ladder(), box(0, 0, 30, 20)), improvements=1)
    assert not no_room and sum(p.reason.startswith("RF chain") for p in placed) == 6
    hs = [h for h in done.footprints if h.size == 2 and h.ref[0] in "LC"]
    assert min(_f110_gap(a, b) for i, a in enumerate(hs) for b in hs[:i]) >= 0.3 - 1e-6
    assert overlaps(done) == []


def test_f110_contact_is_kept_where_it_is_and_not_chosen():
    """Two parts that touch by their net where they are fit there (F11), and may turn or step aside; a new site in
    contact does not. With a courtyard drawn as tight as the pads too."""
    from kicad_placement.place import _Obstacles, _clashes_with
    for tight in (False, True):
        a, b = (_f110_chip(r, x, 10, n) for r, x, n in (("L1", 10, ("N0", "N1")), ("C1", 10.78, ("N1", "N2"))))
        if tight:
            a, b = (replace(h, no_courtyard=False, courtyard=box(h.x - 0.39, 9.83, h.x + 0.39, 10.17)) for h in (a, b))
        on = _Obstacles([a], set())
        aside, off, over = (b.move_to(x, 10, 0) for x in (10.79, 11.2, 10.7))
        assert _clashes_with(b, on, b) is _clashes_with(aside, on, b) is _clashes_with(off, on) is None
        assert _clashes_with(b, on) == _clashes_with(aside, on, off) == _clashes_with(over, on, b) == "L1"


def test_f110_conservative_leaves_contact_and_moves_what_is_on_top():
    from kicad_placement.place import place
    for apart, stays in ((0.78, True), (0.6, False)):
        hs = [*_f110_ladder()[:2], _f110_chip("R1", 15, 15, ("A", "B")), _f110_chip("R2", 15 + apart, 15, ("B", "C"))]
        done, placed, no_room = place(Board("f110", "0", hs, box(0, 0, 30, 20)), conservative=True)
        r1, r2 = (done.by_ref()[r] for r in ("R1", "R2"))
        assert not no_room and overlaps(done) == [] and ((r1.x, r2.x) == (15, 15 + apart)) is stays


# ------------------------------------------------------------------ F111

def _f111_board(size, u2, pins, *passives) -> Board:
    """Two SO-8, U1 at the left and U2 at `u2`, with a net each (`pins`: (chip, pin) → net), and 0603 `passives`."""
    def chip(ref, x, y):
        nets = {4: "GND", 8: "VCC", **{n: net for (u, n), net in pins.items() if u == ref}}
        return Footprint(ref, "", "SOIC-8", x, y, 0.0, "F", [
            _pin(str(n), nets.get(n, f"{ref}_{n}"), x + (-2.7 if n <= 4 else 2.7), y + ((n - 2.5) if n <= 4 else (6.5 - n)) * 1.27,
                 "power_in" if n in (4, 8) else "bidirectional", 1.5, 0.6) for n in range(1, 9)],
            box(x - 3.7, y - 2.7, x + 3.7, y + 2.7))
    parts = [*passives, ("C2", ("VCC", "GND"))]
    return Board("f111", "0", [chip("U1", 6, size[1] / 2), chip("U2", *u2),
                               *(_two(ref, "100n" if ref[0] == "C" else "47", 4 * k, nets, (0.8, 0.95), 1.6, y=size[1] + 10)
                                 for k, (ref, nets) in enumerate(parts, 1))], box(0, 0, *size))


def _f111_mm(board: Board) -> float:
    """What the nets in series, A, B and C, take in a straight line from pad to pad."""
    total = 0.0
    for net in "ABC":
        reached, *left = [(p.x, p.y) for _, p in board.nets().get(net, [])] or [None]
        reached = [reached]
        while left:
            mm, nearest = min((math.dist(a, b), b) for a in reached for b in left)
            total += mm
            left.remove(nearest)
            reached.append(nearest)
    return total


_F111 = {"two in series": ((20, 16), (14.4, 8), {("U1", 6): "A", ("U2", 7): "C"}, ("R1", ("A", "B")), ("R2", ("B", "C"))),
         "an attenuator": ((24, 12), (18, 7), {("U1", 3): "A", ("U2", 7): "B"}, ("R1", ("A", "B")), ("R2", ("A", "GND")))}


@pytest.mark.parametrize("it, mm", [("two in series", 12), ("an attenuator", 17.5)])
def test_f111_two_in_series_do_not_hold_each_other_far_from_what_they_join(it, mm):
    """On a private board, the two resistors at the input of an amplifier stayed 5 mm from their site, which was free: each
    took the other for the end of its net. On these small boards, 13.3 and 18.5 mm of nets go down to 11.4 and 17. The
    second one, only if the improvement that comes after does not take the resistor back to the other."""
    from kicad_placement.place import place
    done, _, no_room = place(_f111_board(*_F111[it]), {})
    assert no_room == [] and verify(done).overlaps == []
    assert _f111_mm(done) < mm


def test_f111_not_in_the_conservative_mode():
    from kicad_placement.place import place
    greedy = place(_f111_board(*_F111["two in series"]), {}, improvements=0)[0]
    kept = place(greedy, {}, conservative=True)[0]
    assert _f111_mm(greedy) > 12                                              # it has what to do
    assert [(h.ref, h.x, h.y, h.angle) for h in kept.footprints] == [(h.ref, h.x, h.y, h.angle) for h in greedy.footprints]
