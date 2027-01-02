"""Applying through the IPC API. The real thing is tested against KiCad 10.99 without a GUI in Docker (skipped without
Docker or the test image): see docker/test.Dockerfile.
"""
import json
import math
import os
import shutil
import subprocess
from collections import Counter
from dataclasses import replace
from pathlib import Path

import pytest

from kicad_placement.apply import read_moves, read_texts
from kicad_placement.kicad_pcb import read_board
from kicad_placement.silk import relocate
from boards import BY1515

ROOT = Path(__file__).parent.parent
IMAGE = os.environ.get("KICAD_PLACEMENT_TEST_IMAGE", "kicad-placement-test:nightly-20261217")   # or another to try


def test_read_moves():
    m = read_moves({"placed": [{"ref": "C1", "x": 1, "y": 2, "angle": 90, "reason": "x"}],
                    "rotations": [{"ref": "R1", "angle_before": 0, "angle_after": 180}]})
    assert [(x.ref, x.x, x.y, x.angle) for x in m] == [("C1", 1, 2, 90), ("R1", None, None, 180)]
    with pytest.raises(ValueError, match="repeated"):
        read_moves({"placed": [{"ref": "C1", "x": 1, "y": 2, "angle": 0}], "rotations": [{"ref": "C1", "angle_after": 0}]})
    with pytest.raises(ValueError):
        read_moves({"summary": {}})
    assert read_texts({"placed": []}) is None
    texts = {"texts": [{"ref": "C1", "x": 1, "y": 2, "angle": 90, "why": "x"}]}                                         # F109
    assert read_moves(texts) == [] and [(x.ref, x.x, x.y, x.angle) for x in read_texts(texts)] == [("C1", 1, 2, 90)]
    with pytest.raises(ValueError, match="repeated"):
        read_texts({"texts": texts["texts"] * 2})


def test_cli_says_what_it_applied(tmp_path, capsys):
    """The terminal gets one line per part applied or left out and the outcome, not the whole report (the 44 parts that
    stay in a conservative placement of BY1515 filled 66 lines): that goes to --json."""
    from kicad_placement.apply import Report
    from kicad_placement.cli import _applied
    proposal = tmp_path / "place.json"
    proposal.write_text(json.dumps({"placed": [{"ref": "C8", "x": 1, "y": 2.5, "angle": 270},
                                               {"ref": "C9", "x": 3, "y": 4, "angle": 0}],
                                    "rotations": [{"ref": "R5", "angle_after": 180}]}), encoding="utf-8")
    rep = Report(applied=["C8", "R5"], unchanged=["C9"] * 44, locked_refs=["C7"], commit="placement: 2 parts",
                 max_deviation_um=0.001, library_mismatch_risk=["C8: 225° → 270°"])
    _applied(rep, proposal)
    assert capsys.readouterr().out.splitlines() == [
        "C8       (   1.000,    2.500)   270°",
        "R5         180°",
        "locked in KiCad, not touched: C7",
        "may differ from the library, check the DRC (if so, Update Footprints from Library): "
        "C8: 225° → 270°",
        "applied 2, unchanged 44; commit \"placement: 2 parts\", not saved; max deviation 0.001 µm; ok"]
    _applied(Report(refused=["mismatched"],
                    mismatched=["Q4: in KiCad (92.500, 58.000) 180°, in the file (90.500, 58.000) 180°"]), proposal)
    assert capsys.readouterr().out.splitlines() == [
        "does not match the file: Q4: in KiCad (92.500, 58.000) 180°, in the file (90.500, 58.000) 180°",
        "applied 0, unchanged 0; refused, nothing applied (--force-mismatched to apply anyway); NOT ok"]
    _applied(Report(applied=["C8"], texts_moved=["C8", "R2"], texts_no_room=["R7"], commit="placement: 1 parts"), proposal)     # F97
    assert capsys.readouterr().out.splitlines()[1:3] == [
        "reference texts moved, so as not to clash: C8, R2",
        "no place for their reference text next to them, left clashing: R7"]
    proposal.write_text(json.dumps({"texts": [{"ref": "R2", "x": 1, "y": 2.5, "angle": 90}]}), encoding="utf-8")        # F109
    _applied(Report(texts_moved=["R2"], unchanged=["C8"], commit="silkscreen: 1 reference"), proposal)
    assert capsys.readouterr().out.splitlines() == [
        "R2       (   1.000,    2.500)    90°",
        "reference texts moved 1, unchanged 1; commit \"silkscreen: 1 reference\", not saved; max deviation 0 µm; ok"]


def test_f17_rotating_keeps_the_3d_models(monkeypatch):
    """kipy 0.9.2 drops the models when rotating; with a kipy that does not drop them (its main), they are not
    duplicated."""
    pytest.importorskip("kipy")
    from kipy.board_types import Footprint3DModel, FootprintInstance
    from kicad_placement.apply import _set_rotation

    def footprint():
        fp = FootprintInstance()
        m = Footprint3DModel()
        m.filename = "C_0603.step"
        fp.definition.add_item(m)
        return fp

    fp = footprint()
    assert _set_rotation(fp, 90) == 0 and [m.filename for m in fp.definition.models] == ["C_0603.step"]
    monkeypatch.setattr(FootprintInstance, "orientation", property(
        lambda s: s._proto.orientation, lambda s, a: s._proto.orientation.CopyFrom(a.proto)))
    fp = footprint()
    assert _set_rotation(fp, 90) == 0 and len(fp.definition.models) == 1


def test_f27_exact_rotation():
    """R204 of a private board (03-12-2026): from (106.19, 106.98) at 90° to (105.9, 103.5) at 180°. With kipy 0.9.2's
    rotation the silkscreen ended at −0.153639 (library: −0.15364) and KiCad flagged it as different from the
    library."""
    pytest.importorskip("kipy")
    from kipy.board_types import BoardLayer, BoardSegment, FootprintInstance
    from kipy.geometry import Angle, Vector2
    from kicad_placement.apply import _shape_changes, _shape, _set_rotation, _rotate

    def r204():
        fp = FootprintInstance()
        o = (106_190_000, 106_980_000)
        fp.position = Vector2.from_xy(*o)
        fp._proto.orientation.CopyFrom(Angle.from_degrees(90).proto)
        for s, e in (((-153640, -380000), (153641, -380000)), ((-153641, 380000), (153640, 380000))):
            seg = BoardSegment()
            seg.layer = BoardLayer.BL_F_SilkS
            seg.start, seg.end = (Vector2.from_xy(*(a + b for a, b in zip(o, _rotate(*p, 1)))) for p in (s, e))
            fp.definition.add_item(seg)
        return fp, _shape(fp)

    fp, before = r204()
    fp.position = Vector2.from_xy(105_900_000, 103_500_000)
    assert _set_rotation(fp, 180) == 0 and _shape(fp) == before
    assert [(s.start.x - 105_900_000, s.end.x - 105_900_000) for s in fp.definition.shapes] == [
        (153640, -153641), (153641, -153640)]

    fp, before = r204()                         # kipy 0.9.2's rotation, as is: 1 nm short; the check sees it
    fp.position = Vector2.from_xy(105_900_000, 103_500_000)
    fp.orientation = Angle.from_degrees(180)
    if _shape(fp) == before:
        pytest.skip("this kipy already rotates exactly: _exact_rotation is not needed (F27)")
    assert _shape_changes(before, _shape(fp)) == "2 different items (F_SilkS)"


def test_f27_rotation_at_45_rounds_like_kicad():
    """At angles that are not multiples of 90°, KiCad rounds each point to the nearest nm (KiROUND) and kipy 0.9.3
    truncates. BY1515 in Docker (16-12-2026): its 0603 parts turned 45° and back ended 1 or 2 nm off at every point;
    the courtyard corner (−1.48, −0.73) at (−1.479999, −0.729999)."""
    pytest.importorskip("kipy")
    from kipy.board_types import BoardLayer, BoardSegment, FootprintInstance
    from kipy.geometry import Angle, Vector2
    from kicad_placement.apply import _set_rotation

    o = (100_000_000, 80_000_000)

    def courtyard_edge():
        fp = FootprintInstance()
        fp.position = Vector2.from_xy(*o)
        seg = BoardSegment()
        seg.layer = BoardLayer.BL_F_CrtYd
        seg.start, seg.end = (Vector2.from_xy(o[0] + x, o[1] - 730_000) for x in (-1_480_000, 1_480_000))
        fp.definition.add_item(seg)
        return fp

    def local(fp) -> list[tuple[int, int]]:
        return [(v.x - o[0], v.y - o[1]) for s in fp.definition.shapes for v in (s.start, s.end)]

    fp = courtyard_edge()
    assert _set_rotation(fp, 45) == 0
    assert local(fp)[0] == (-1_562_706, 530_330)            # −1 562 705.986…: rounded, not truncated
    assert _set_rotation(fp, 0) == 0 and local(fp) == [(-1_480_000, -730_000), (1_480_000, -730_000)]

    fp = courtyard_edge()                       # kipy's rotation, as is
    fp.orientation = Angle.from_degrees(45)
    fp.orientation = Angle.from_degrees(0)
    if local(fp)[0] == (-1_480_000, -730_000):
        pytest.skip("this kipy already rounds like KiCad: _exact_rotation is not needed at 45° (F27)")
    assert local(fp)[0] == (-1_479_999, -729_999)


def test_turning_to_or_from_45_is_listed_for_the_drc():
    """Through KiCad's API a part turned to or from an angle that is not a multiple of 90° may keep 1 nm off the
    library, and the DRC may flag it (BY1515 and PRUEBA_INA, 16-12-2026: KiCad 10.0.8 and 10.0.9 flagged diodes,
    SOT-23 and connectors turned 45° and back; 10.99 flagged them at 45°). `apply` lists them; 90° steps are exact."""
    from kicad_placement.apply import _off_90
    assert _off_90(90, 45) and _off_90(45, 0) and _off_90(45, 135) and _off_90(0, 30)
    assert not _off_90(90, 180) and not _off_90(0, 270) and not _off_90(-90, 90)


def test_an_empty_polygon_is_a_lost_graphic():
    """kipy 0.9.2 sent the rectangles of a part turned 45° as empty polygons; KiCad lost them on saving and the
    read-back check, which only counted graphics per layer, said ok."""
    pytest.importorskip("kipy")
    from kipy.board_types import BoardLayer, BoardPolygon, BoardRectangle, FootprintInstance
    from kicad_placement.apply import _graphics
    fp = FootprintInstance()
    for kind in (BoardRectangle, BoardPolygon):
        s = kind()
        s.layer = BoardLayer.BL_F_CrtYd
        fp.definition.add_item(s)
    assert _graphics(fp) == {BoardLayer.BL_F_CrtYd: 1}


def _polygon_part(ref: str, *polygons) -> "FootprintInstance":
    """A footprint at (100, 80) with `polygons` on its silkscreen, each a list of points in mm."""
    from kipy.board_types import BoardLayer, BoardPolygon, FootprintInstance
    from kipy.geometry import PolygonWithHoles, PolyLineNode, Vector2
    fp = FootprintInstance()
    fp.reference_field.text.value = ref
    fp.position = Vector2.from_xy(100_000_000, 80_000_000)
    for points in polygons:
        outline = PolygonWithHoles()
        for x, y in points:
            outline.outline.append(PolyLineNode.from_point(Vector2.from_xy(round((100 + x) * 1e6), round((80 + y) * 1e6))))
        s = BoardPolygon()
        s.layer = BoardLayer.BL_F_SilkS
        s._proto.shape.polygon.polygons.append(outline.proto)
        fp.definition.add_item(s)
    return fp


_TRIANGLE = [(0, 0), (1, 0), (0, 1)]


@pytest.mark.parametrize("points, same", [
    (_TRIANGLE + _TRIANGLE[:1], True),                                 # closed twice
    ([(0, 0), (1, 0), (1, 0), (0, 1)], True),
    ([(0, 0), (1, 0), (0, 1.000001)], False),                          # 1 nm off
    ([(0, 0), (1, 0), (1, 1), (0, 1)], False),
])
def test_f90_a_repeated_point_is_the_same_polygon(points, same):
    pytest.importorskip("kipy")
    from kicad_placement.apply import _closed_twice, _shape
    fp, plain = _polygon_part("C97", points), _polygon_part("C97", _TRIANGLE)
    assert (_shape(fp) == _shape(plain)) is same
    assert (_closed_twice(fp), _closed_twice(plain)) == (int(same), 0)


class _KiCad:
    """A board open in KiCad with one footprint, which is left as `after` when it is updated."""
    name = "x.kicad_pcb"

    def __init__(self, before, after):
        self.footprints, self.after = [before], after

    def get_footprints(self):
        return self.footprints

    def begin_commit(self):
        return None

    def push_commit(self, *_):
        pass

    def update_items(self, items):
        self.footprints = [self.after]
        self.after.position = items[0].position


def test_f90_apply_says_ok_when_kicad_drops_the_repeated_point():
    """A private board (25-12-2026), KiCad 10.0.9: C97, converted from another program, has three polygons closed twice.
    KiCad drops the point on updating the footprint, and `apply` said `ok: false` with the board as it had to be."""
    pytest.importorskip("kipy")
    from kicad_placement.apply import Move, apply
    from kicad_placement.model import Board, Footprint
    closed = _TRIANGLE + _TRIANGLE[:1]
    kicad = _KiCad(_polygon_part("C97", closed, closed, _TRIANGLE), _polygon_part("C97", _TRIANGLE, _TRIANGLE, _TRIANGLE))
    board = Board("x.kicad_pcb", "", [Footprint("C97", "", "", 100.0, 80.0, 0.0, "F", [], None)], None)
    rep = apply(board, [Move("C97", 0.0, 102.0, 81.0)], kicad)
    assert rep.ok and rep.applied == ["C97"] and not rep.changed_footprints
    assert rep.library_mismatch_risk == ["C97: KiCad drops the repeated point of 2 polygons"]


@pytest.mark.parametrize("groups, told", [
    ('"1,2"', ['JP1: KiCad writes its joined pads "1,2" as "1, 2"']),
    ('"1, 2"', []),                                                      # as KiCad writes it: the DRC sees no difference
    ('"1,2,26" "3, 4" "5,6"', ['JP1: KiCad writes its joined pads "1,2,26" as "1, 2, 26", "5,6" as "5, 6"']),
])
def test_f99_apply_tells_the_joined_pads_that_kicad_writes_another_way(groups, told):
    """A private board (28-12-2026): after `apply`, the DRC found a bridged jumper different from the library, and the
    report said nothing. Its library writes the group of joined pads "1,2"; KiCad, whatever comes through the API, "1, 2"."""
    pytest.importorskip("kipy")
    from kicad_placement import sexpr as sx
    from kicad_placement.apply import Move, apply
    from kicad_placement.kicad_pcb import _footprint
    from kicad_placement.model import Board
    jumper = _footprint(sx.parse(f'''(footprint "Jumper:SolderJumper-3_Bridged12" (layer "F.Cu") (at 100 80)
        (property "Reference" "JP1") (attr exclude_from_pos_files exclude_from_bom) (net_tie_pad_groups {groups}))'''))
    rep = apply(Board("x.kicad_pcb", "", [jumper], None), [Move("JP1", 0.0, 102.0, 81.0)],
                _KiCad(_polygon_part("JP1"), _polygon_part("JP1")))
    assert rep.ok and rep.applied == ["JP1"] and rep.library_mismatch_risk == told


def _local_graphics(path: Path, refs: list[str]) -> dict[str, Counter]:
    """F27: graphics of each footprint (`fp_line`, `fp_rect`…) in local coordinates, as KiCad saves them, in nm."""
    from kicad_placement import sexpr as sx

    def points(g) -> list[tuple[int, int]]:
        out = []
        for c in g[1:]:
            if isinstance(c, list) and c and c[0] in ("start", "end", "center", "mid", "xy"):
                out.append((round(float(c[1]) * 1e6), round(float(c[2]) * 1e6)))
            elif isinstance(c, list) and c and c[0] == "pts":
                out += points(c)
        return out

    def body(pts) -> tuple:              # KiCad may save the rotated rectangle with the other diagonal: no matter
        xs, ys = zip(*pts)
        return min(xs), min(ys), max(xs), max(ys)

    out = {}
    for n in sx.children(sx.parse(path.read_text(encoding="utf-8")), "footprint"):
        ref = next((p[2] for p in sx.children(n, "property") if len(p) > 2 and p[1] == "Reference"), "")
        if ref in refs:
            gs = [g for g in n[1:] if isinstance(g, list) and g and g[0].startswith("fp_") and g[0] != "fp_text"]
            out[ref] = Counter((g[0], sx.value(g, "layer", ""),
                                body(points(g)) if g[0] == "fp_rect" else tuple(sorted(points(g)))) for g in gs)
    return out


def _unmatched(before: Counter, after: Counter, tol: int = 1) -> list:
    """Graphics (from `_local_graphics`) with no partner on the same layer whose points are all within `tol` nm, from
    both sides. Paired by distance, not by sorting, so 1 nm cannot swap partners (what KiCad's library check did up to
    10.0.9 and still does in KiCad 11, #26312/#26313). A rectangle turned 45° comes back as a polygon with the same 4
    corners."""
    def pts(kind, b) -> list[tuple[int, int]]:
        return [(b[0], b[1]), (b[0], b[3]), (b[2], b[1]), (b[2], b[3])] if kind == "fp_rect" else list(b)

    def near(p, q) -> bool:
        return all(any(max(abs(u - x), abs(v - y)) <= tol for x, y in q) for u, v in p)

    left = [(layer, pts(kind, b), (kind, layer, b)) for kind, layer, b in after.elements()]
    out = []
    for kind, layer, b in before.elements():
        p = pts(kind, b)
        i = next((i for i, (m, q, _) in enumerate(left)
                  if m == layer and len(q) == len(p) and near(p, q) and near(q, p)), None)
        if i is None:
            out.append(("before", kind, layer, b))
        else:
            left.pop(i)
    return out + [("after", *g) for _, _, g in left]


def _docker_ready() -> bool:
    """Docker and the test image are there. With KICAD_PLACEMENT_REQUIRE_DOCKER=1 (the kicad-nightly workflow) they
    have to be: a missing image fails instead of skipping, so a green run means `apply` ran in KiCad."""
    if os.environ.get("KICAD_PLACEMENT_REQUIRE_DOCKER") == "1":
        return True
    if shutil.which("docker") is None:
        return False
    r = subprocess.run(["docker", "image", "inspect", IMAGE], capture_output=True)
    return r.returncode == 0


# Inside the container: headless IPC server; applied twice in the same session. The board is routed: the first one
# goes with --force-routed (otherwise it refuses: `routed`). The second, without it, has to refuse too, because R5
# (rotation only) is no longer as the file says (re-placed parts do not count: the placer puts them from scratch).
SCRIPT = """
kicad-cli-nightly api-server --socket /tmp/api.sock /w/board.kicad_pcb >/dev/null 2>&1 &
for i in $(seq 120); do
  python -c "from kipy import KiCad; KiCad(socket_path='ipc:///tmp/api.sock').ping()" 2>/dev/null && break; sleep 1
done
A="python -X utf8 -m kicad_placement apply /w/board.kicad_pcb /w/moves.json --socket ipc:///tmp/api.sock"
$A --force-routed --save-as /w/saved.kicad_pcb --json /w/rep1.json > /w/out1.txt; echo $? > /w/rc1
$A --json /w/rep2.json > /w/out2.txt; echo $? > /w/rc2
"""


@pytest.mark.skipif(not _docker_ready() or not BY1515.exists(), reason="no Docker, no test image or no board")
def test_apply_in_headless_kicad(tmp_path):
    for ext in (".kicad_pcb", ".kicad_pro"):
        shutil.copy(BY1515.with_suffix(ext), tmp_path / f"board{ext}")
    board = read_board(tmp_path / "board.kicad_pcb").by_ref()
    # 0°/270°/90° with an offset, J2 on the B side (38 pads), rotation only (R5), one that is missing, and 45° turns:
    # a chip capacitor (C10), a SOT-23 (Q3), a part with an arc and circles (U6) and one on the B side with 38 THT pads
    # (J1)
    shift = {"C8": (0.5, -0.3, 0), "R11": (-1.25, 0.7, 270), "J2": (2, 3, 90), "C10": (0.1, 0.1, 45),
             "Q3": (0.2, -0.1, 225), "U6": (-0.3, 0.2, 135), "J1": (0.5, 0.5, 225)}
    at_45 = ["C10", "Q3", "U6", "J1"]
    placed = [{"ref": r, "x": board[r].x + dx, "y": board[r].y + dy, "angle": a} for r, (dx, dy, a) in shift.items()]
    placed.append({"ref": "X99", "x": 1, "y": 1, "angle": 0})
    moves_json = {"placed": placed, "rotations": [{"ref": "R5", "angle_after": (board["R5"].angle + 180) % 360}]}
    (tmp_path / "moves.json").write_text(json.dumps(moves_json), encoding="utf-8")

    subprocess.run(["docker", "run", "--rm", "-v", f"{ROOT}:/src", "-v", f"{tmp_path}:/w", "-e", "PYTHONPATH=/src/src",
                    IMAGE, "sh", "-c", SCRIPT], check=True, capture_output=True, timeout=600)

    rep = json.loads((tmp_path / "rep1.json").read_text(encoding="utf-8"))
    assert (tmp_path / "rc1").read_text().strip() == "0" and rep["ok"], rep
    assert rep["applied"] == sorted([*shift, "R5"]) and rep["not_found"] == ["X99"]
    assert rep["library_mismatch_risk"] == ["C10: 90° → 45°", "Q3: 180° → 225°", "U6: 180° → 135°",
                                            "J1: 180° → 225°"]          # the others stay in 90° steps
    assert not rep["mismatched"] and not rep["failures"] and rep["max_deviation_um"] <= 1.0
    assert not rep["lost_models"]               # F17: kipy dropped them when rotating (C8, R11, J2 and R5: 1 → 0)
    assert {r.split(":")[0] for r in rep["routed"]} == set(rep["applied"])                # reported even when forced
    out = (tmp_path / "out1.txt").read_text(encoding="utf-8").splitlines()
    assert [x.split()[0] for x in out[:len(rep["applied"])]] == rep["applied"] and out[-1].endswith("; ok"), out

    # independent check: the board KiCad saved (format 11), read with the parser, pad by pad
    saved = read_board(tmp_path / "saved.kicad_pcb").by_ref()
    models = [(tmp_path / f).read_text(encoding="utf-8").count("(model ") for f in ("board.kicad_pcb", "saved.kicad_pcb")]
    assert models[0] == models[1] > 0, models                                  # F17
    moves = {m.ref: m for m in read_moves(moves_json) if m.ref in rep["applied"]}
    for ref, h in board.items():
        m = moves.get(ref)
        exp = h if m is None else h.move_to(h.x if m.x is None else m.x, h.y if m.y is None else m.y, m.angle)
        for p in exp.pads:
            d = min(math.dist((p.x, p.y), (q.x, q.y)) for q in saved[ref].pads if q.number == p.number)
            assert d < 1e-3, (ref, p.number, d)
        if exp.courtyard is not None:
            assert exp.courtyard.symmetric_difference(saved[ref].courtyard).area < 1e-4, ref
    # F27: what KiCad compares with the library, the graphics in local coordinates, stays the same to the nm
    assert not rep["changed_footprints"]
    before, after = (_local_graphics(tmp_path / f, rep["applied"]) for f in ("board.kicad_pcb", "saved.kicad_pcb"))
    upright = [r for r in rep["applied"] if r not in at_45]
    assert all(before[r] for r in rep["applied"]) and all(before[r] == after[r] for r in upright)

    # at 45° every graphic keeps its points within 1 nm (rounding twice, on turning and on saving, as in KiCad itself),
    # arcs and circles included, also on the B side; the courtyard and Fab rectangles are polygons with the same corners
    # (kipy 0.9.2: lost on saving)
    assert {(k, l) for k, l, _ in after["C10"]} == {("fp_line", "F.SilkS"), ("fp_poly", "F.CrtYd"),
                                                    ("fp_poly", "F.Fab")}
    assert {k for k, _, _ in before["U6"]} >= {"fp_arc", "fp_circle"} and {l for _, l, _ in before["J1"]} >= {"B.SilkS"}
    for r in at_45:
        assert sum(after[r].values()) == sum(before[r].values()) and not _unmatched(before[r], after[r]), \
            (r, _unmatched(before[r], after[r]))

    # F97: every reference text is saved where `relocate` has it, and nothing else moves. (With a KiCad before 15-12-2026
    # they are saved at the angle of their part: PCB_TEXT::Deserialize)
    were = read_board(tmp_path / "board.kicad_pcb")
    new = replace(were, footprints=[h if (m := moves.get(h.ref)) is None else h.move_to(
        h.x if m.x is None else m.x, h.y if m.y is None else m.y, m.angle) for h in were.footprints])
    found = relocate(new, were)
    assert rep["texts_moved"] == sorted(found.board.footprints[i].ref for i in found.moved) != []
    assert rep["texts_no_room"] == sorted(found.board.footprints[i].ref for i in found.no_room)
    for h in found.board.footprints:
        t, u = h.silk.reference, saved[h.ref].silk.reference
        assert (t is None) == (u is None), h.ref
        if t is not None:
            (x, y, a), (x2, y2, a2) = t.on_board(h), u.on_board(saved[h.ref])
            assert math.dist((x, y), (x2, y2)) < 2e-3 and abs((a - a2 + 180) % 360 - 180) < 0.01, (h.ref, (x, y, a), (x2, y2, a2))

    rep2 = json.loads((tmp_path / "rep2.json").read_text(encoding="utf-8"))
    assert (tmp_path / "rc2").read_text().strip() == "1" and not rep2["ok"] and not rep2["commit"]
    assert [d.split(":")[0] for d in rep2["mismatched"]] == ["R5"] and rep2["routed"]
    assert "refused, nothing applied" in (tmp_path / "out2.txt").read_text(encoding="utf-8")


# F17: if something (before, kipy's `orientation` setter) removes the 3D models from what is sent, `apply` has to see it
# in the read-back check: `lost_models` and `ok: false`. Simulated by removing them in update_items.
SCRIPT_F17 = """
kicad-cli-nightly api-server --socket /tmp/api.sock /w/board.kicad_pcb >/dev/null 2>&1 &
for i in $(seq 120); do
  python -c "from kipy import KiCad; KiCad(socket_path='ipc:///tmp/api.sock').ping()" 2>/dev/null && break; sleep 1
done
python -X utf8 - <<'END'
import json
from kipy.board_types import Footprint3DModel
from kicad_placement.apply import Move, apply, connect
from kicad_placement.kicad_pcb import read_board
board = read_board("/w/board.kicad_pcb"); h = board.by_ref()
kboard = connect("ipc:///tmp/api.sock").get_board()
original, calls = kboard.update_items, []
def without_models(items):
    calls.append(len(items))
    for f in items:
        f.definition.items = [i for i in f.definition.items if not isinstance(i, Footprint3DModel)]
    return original(items)
kboard.update_items = without_models
moves = [Move("C8", h["C8"].angle, h["C8"].x + 0.5, h["C8"].y), Move("R11", 270, h["R11"].x, h["R11"].y + 0.7)]
rep = apply(board, moves, kboard, force_routed=True).to_dict()
rep["calls"] = calls
rep["with_model"] = sum(1 for f in kboard.get_footprints() if f.definition.models)
kboard.save_as("/w/saved.kicad_pcb", overwrite=True, include_project=False)
open("/w/rep.json", "w").write(json.dumps(rep))
END
"""


@pytest.mark.skipif(not _docker_ready() or not BY1515.exists(), reason="no Docker, no test image or no board")
def test_f17_reports_lost_3d_models(tmp_path):
    for ext in (".kicad_pcb", ".kicad_pro"):
        shutil.copy(BY1515.with_suffix(ext), tmp_path / f"board{ext}")
    before = (tmp_path / "board.kicad_pcb").read_text(encoding="utf-8").count("(model ")
    subprocess.run(["docker", "run", "--rm", "-v", f"{ROOT}:/src", "-v", f"{tmp_path}:/w", "-e", "PYTHONPATH=/src/src",
                    IMAGE, "sh", "-c", SCRIPT_F17], check=True, capture_output=True, timeout=600)
    rep = json.loads((tmp_path / "rep.json").read_text(encoding="utf-8"))
    assert rep["applied"] == ["C8", "R11"] and rep["calls"] == [2], rep
    assert rep["lost_models"] == ["C8: 1 → 0", "R11: 1 → 0"] and not rep["ok"] and not rep["failures"], rep
    assert rep["with_model"] == before - 2
