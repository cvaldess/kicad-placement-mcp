"""Apply in KiCad, through the IPC API (kipy), the positions and rotations proposed by `place` and `orient`.

Everything goes in one commit (= one Ctrl+Z in KiCad) and nothing is saved: saving is the user's decision.
1. Before touching anything, the open board has to be the one in the file the tool measured: every footprint where it
   was. Otherwise nothing is applied (`mismatched`): the proposal was computed for another situation. Those that get
   a new position (`place`) do not count: the placer places them from scratch, so where they are changes nothing (a new
   placement can be applied on top of another). Those that are only rotated (`orient`) do: the rotation was computed
   where they are. So do those the proposal leaves where they are in the file (F31): conservative mode lists them in
   `placed` too, and leaving them was decided on where they were in the file; one moved by hand in KiCad would go back
   without a word.
   Nothing is applied either (`routed`) if a part that changes has tracks connected: they would be left unconnected
   (BY1515, already routed: the placer moved 47 parts with no warning at all).
   Each refusal is accepted on its own (F63): `force_mismatched` and `force_routed`. On a routed board the second one is
   always needed, and it says nothing about the first. With the mismatch accepted, the parts moved by hand that the
   proposal leaves or only rotates do go back to where the file has them: `moved_back` lists them.
2. The footprints are moved and rotated in a single commit. Locked ones are not touched. Rotations that are not a
   multiple of 90° (a part next to an IC turned 45°): kipy turns the footprint's rectangles (courtyard, Fab) into
   polygons of the same shape, as KiCad does. With kipy 0.9.2 KiCad received those polygons empty and lost them on
   saving (tested with 10.99, 30-11-2026; the read-back check did not see it); 0.9.3 sends them whole, hence
   `kicad-python>=0.9.3`. All 177 footprints of the two public boards, turned 45°, 45° and back, 45° and then 90°, and
   30° and back, keep their graphics and 3D models in the saved board (10.99, 16-12-2026).
   What is left is the check against the library (`library_mismatch_risk`). The API takes the footprint's points in
   board coordinates, already turned and rounded to the nm; at 45°, about 1 point in 6 has no point in board coordinates
   that turns back exactly to where it was in the footprint, and keeps 1 nm off. KiCad compares each point with the
   library within 10 nm, but (up to 10.0.9 and 11.0.0-rc1) first sorts the graphics by their exact coordinates
   to pair them, so 1 nm can pair a line with the wrong one (as in F27). Measured with the DRC on those 177 footprints:
   KiCad 10.0.8 and 10.0.9 find none different at 45°, some (diodes, SOT-23, connectors) once turned back to a multiple
   of 90°, and nearly all after 30° and back. KiCad 11 (10.99) keeps the graphics in the footprint's own coordinates and
   its editor turns them exactly, but through the API it flags diodes, SOT-23, connectors and ICs at 45° (not chip
   resistors and capacitors); sending only the new angle does not help (it leaves the pads where they were). Hence every
   part turned to or from an angle that is not a multiple of 90° is listed: if the DRC flags it, Update Footprints from
   Library (without ticking any "Reset") puts the library back exactly. KiCad 10.0.10 pairs the graphics within the
   tolerance (#26312), and so will the final KiCad 11 (#26313); until that has been tested here, the list does not
   depend on the KiCad version.
3. Read-back check: the pads of the moved footprints are read again through the API and compared with the model
   (`Footprint.move_to`), which is what confirms that position and rotation are interpreted the same on both sides; and
   each footprint has to keep its graphics, layer by layer, and its 3D models. An empty polygon counts as lost: that is
   how KiCad had the rectangles that kipy 0.9.2 sent (point 2).
4. 3D models (F17): the setter of `FootprintInstance.orientation` in kipy 0.9.3 rebuilds `definition.items` only with
   fields, pads, texts, zones and graphics, so it drops the 3D models (and anything else it cannot rotate), even if the
   angle does not change; KiCad receives the footprint without them and saves it that way (a private board, 01-12: 196 → 192; on
   03-11, with a script of our own, 196 → 1). It happens with any KiCad (tested on 10.99). It is fixed on kipy's main
   branch (ca8af42f, 18-09-2026), but not in 0.9.3, the latest release. Hence: the rotation is only touched if it
   changes; if models are missing after rotating, they are put back (they are relative to the footprint; with a fixed
   kipy this is not needed and they are not duplicated); and if kipy loses anything else when rotating, the footprint
   is not touched (`warnings`). If a model is missing after the commit: `lost_models` and `ok: false` (fix in KiCad:
   Update Footprints from Library, only "Reset 3D models").
5. Exact rotation (F27): the same setter rotates each point with `Vector2.rotate`, which computes int(y·sin + x·cos)
   in floating point: at 90°, cos = 6e-17 and int truncates, so some point ends up 1 nm short and KiCad considers the
   footprint different from the library (`lib_footprint_mismatch` in the DRC; a private board, 03-12: R204 and R88). KiCad
   rotates multiples of 90° without floating point (RotatePoint); here, while kipy rotates, the same. At other angles
   KiCad rotates in floating point and rounds to the nearest nm (KiROUND), where kipy 0.9.3 truncates: turned 45° and
   back, every point of a 0603 ended 1 or 2 nm off (courtyard at −1.479999). Here they are rounded as KiCad does (as
   kipy's main branch already does); then only what rounding twice cannot avoid is left (1 nm on the silkscreen of the
   C_0603, as in KiCad itself). And in the read-back check, each footprint at a multiple of 90° seen from the part
   itself (graphics and pads) has to stay identical, nm by nm: if not, `changed_footprints` and `ok: false`.
6. Polygons closed twice (F90): a footprint converted from another program may repeat the first point of a polygon at its
   end. KiCad 10 drops it when the footprint is updated (11, already when it opens the board): the shape is the same, and
   it does not count as a change. But the library still has it, so the DRC may tell the footprint from it: it goes in
   `library_mismatch_risk`.
   Pads joined on purpose (F99: net ties, bridged jumpers): whatever the footprint, KiCad writes each group it gets through
   the API as "1, 2". Nothing electrical changes, but its DRC compares the text with the library's (10.0.9 and
   11.0.0-rc1), so a part whose group is written another way in the file ("1,2") goes in the list too.
7. Reference texts (F97): they travel with their part, and end over the pads and the silkscreen of its new neighbours. The
   ones that clash because of what has moved get another place next to their part (silk.py), in the same commit; so does
   that of a part that stays, if a part that has moved is now under it. They are looked for on the board as KiCad has it:
   a text moved, hidden or locked by hand since the file was saved counts as it is now. Not touched: the hidden and the
   locked ones, and those of a locked or repeated part. Left where they were, and listed (`texts_no_room`), those with no
   place: they are neither hidden nor made smaller. `keep_texts` moves none.
   A proposal of `texts` (F109) moves no part: each reference goes to the place it gives, also that of a locked part (KiCad
   takes it, and the part stays as it was). The places were looked for on the file, so the parts and the texts that stay have
   to be where the file has them (`mismatched`). Even if that is accepted, a part moved since then keeps its text.
   KiCad 11.0.0-rc1 (and 10.99 before 15-12-2026) saves every text of a footprint that comes through the API at the angle
   of its part, whatever it is sent and whatever it answers when asked: `PCB_TEXT::Deserialize` leaves the angle that is
   saved, relative to the part, at 0. It happens to a part sent as it was, too. KiCad 10 does not have that angle, and
   KiCad mended it on 15-12 (b29b6329): with 10.99 of 17-12 what is saved is what was sent. Nothing sent through the API
   gets round it, so with that version `warnings` names the references that will be saved turned a quarter.

kipy is only imported in here: the rest of the package does not depend on KiCad.
"""
from __future__ import annotations

import math
import re
from collections import Counter
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from pathlib import Path

from .barriers import _on_layer
from .model import Footprint, Board
from .silk import Text, relocate

TOL_MM = 0.001          # 1 µm
TOL_DEG = 0.01
TURNS_TEXTS = "11.0.0-rc1"      # the KiCad that saves the texts at another angle: point 7


@dataclass
class Move:
    ref: str
    angle: float
    x: float | None = None          # None = only rotated (what `orient` gives)
    y: float | None = None


@dataclass
class Report:
    applied: list[str] = field(default_factory=list)
    unchanged: list[str] = field(default_factory=list)
    not_found: list[str] = field(default_factory=list)
    locked_refs: list[str] = field(default_factory=list)
    duplicated: list[str] = field(default_factory=list)         # reference repeated in KiCad or in the file
    mismatched: list[str] = field(default_factory=list)         # the open board does not match the file
    routed: list[str] = field(default_factory=list)             # parts that change and have tracks connected
    refused: list[str] = field(default_factory=list)            # which of those two nobody accepted: nothing is applied
    moved_back: list[str] = field(default_factory=list)         # moved by hand, back to where the file has them (F63)
    lost_models: list[str] = field(default_factory=list)        # without their 3D models after the commit (F17)
    changed_footprints: list[str] = field(default_factory=list)  # the footprint, seen from the part, is not the same (F27)
    library_mismatch_risk: list[str] = field(default_factory=list)  # turned to or from a non-90° angle: point 2; and 6
    texts_moved: list[str] = field(default_factory=list)        # references with another place next to their part (F97)
    texts_no_room: list[str] = field(default_factory=list)      # and those with none, left clashing
    warnings: list[str] = field(default_factory=list)
    commit: str = ""
    max_deviation_um: float = 0.0                               # read-back check, pad by pad
    failures: list[str] = field(default_factory=list)           # pads that did not end up where the model says

    @property
    def ok(self) -> bool:
        return not (self.failures or self.lost_models or self.changed_footprints or self.refused)

    def to_dict(self) -> dict:
        d = {k: v for k, v in self.__dict__.items()}
        d["ok"] = self.ok
        return d


def read_moves(data: dict) -> list[Move]:
    """Moves from the JSON of `place --json` ("placed") or of `orient --json` ("rotations"); none in that of `texts`."""
    if not {"placed", "rotations", "texts"} & set(data):
        raise ValueError("the JSON has none of \"placed\" (place), \"rotations\" (orient) and \"texts\" (texts)")
    moves = [Move(c["ref"], float(c["angle"]), float(c["x"]), float(c["y"])) for c in data.get("placed", [])]
    moves += [Move(g["ref"], float(g["angle_after"])) for g in data.get("rotations", [])]
    return _once(moves)


def read_texts(data: dict) -> list[Move] | None:
    """Where the references go, from the JSON of `texts --json`; None if it is a proposal of moves."""
    if "texts" not in data:
        return None
    return _once([Move(t["ref"], float(t["angle"]), float(t["x"]), float(t["y"])) for t in data["texts"]])


def _once(moves: list[Move]) -> list[Move]:
    rep = [r for r, n in Counter(m.ref for m in moves).items() if n > 1]
    if rep:
        raise ValueError(f"repeated references in the JSON: {', '.join(sorted(rep))}")
    return moves


def connect(socket: str | None = None, timeout_ms: int = 30000):
    """KiCad open (GUI with the IPC server enabled, or `kicad-cli api-server`). Without a socket: KiCad's default one."""
    from kipy import KiCad
    k = KiCad(socket_path=socket, timeout_ms=timeout_ms)
    k.ping()
    return k


def _ref(fp) -> str:
    return fp.reference_field.text.value


def _mm(v) -> tuple[float, float]:
    return v.x / 1e6, v.y / 1e6


def _graphics(fp) -> Counter:
    """Graphics per layer, only those with something in them: kipy 0.9.2 sent the polygons it makes from the rectangles
    of a part turned 45° empty, KiCad took them so and lost them on saving (16-12-2026, 10.99)."""
    from kipy.board_types import BoardPolygon, to_concrete_board_shape
    return Counter(s.layer for s in map(to_concrete_board_shape, fp.definition.shapes)
                   if not isinstance(s, BoardPolygon) or any(p.outline.nodes for p in s.polygons))


def _set_rotation(fp, angle: float) -> int:
    """Rotates with kipy (F17) and returns how many items of the footprint are lost (0 = none). The 3D models that the
    kipy 0.9.3 setter drops are put back (they need no rotating: they are relative to the footprint); the rest, no."""
    from kipy.board_types import Footprint3DModel
    from kipy.geometry import Angle
    models = [Footprint3DModel(proto=m.proto) for m in fp.definition.models]
    n = len(fp.definition.items)
    with _exact_rotation():
        fp.orientation = Angle.from_degrees(angle)
    if len(fp.definition.models) < len(models):
        fp.definition.items = [i for i in fp.definition.items if not isinstance(i, Footprint3DModel)] + models
    return n - len(fp.definition.items)


def _quarters(degrees: float) -> int | None:
    """Rotation in quarter turns (0-3), or None if it is not a multiple of 90°."""
    q = degrees / 90
    return round(q) % 4 if abs(q - round(q)) < 1e-9 else None


def _off_90(before: float, after: float) -> bool:
    """A rotation to or from an angle that is not a multiple of 90°: the DRC may then flag the part as different from
    the library (point 2 of the docstring)."""
    return _quarters(before) is None or _quarters(after) is None


def _rotate(dx: int, dy: int, k: int) -> tuple[int, int]:
    """(dx, dy) rotated k quarter turns, like KiCad's RotatePoint (and kipy's `Vector2.rotate`): no floating point."""
    return ((dx, dy), (dy, -dx), (-dx, -dy), (-dy, dx))[k]


def _round_half_away(v: float) -> int:
    """KiCad's KiROUND (and kipy's main branch): to the nearest integer, halves away from zero."""
    return int(math.copysign(math.floor(abs(v) + 0.5), v))


def _rotate_point(dx: int, dy: int, degrees: float) -> tuple[int, int]:
    """(dx, dy) rotated like KiCad's RotatePoint: quarter turns without floating point; other angles, normalised to
    [0, 360), in floating point and rounded with KiROUND."""
    if (k := _quarters(degrees)) is not None:
        return _rotate(dx, dy, k)
    a = math.radians(degrees % 360)
    s, c = math.sin(a), math.cos(a)
    return _round_half_away(dy * s + dx * c), _round_half_away(dy * c - dx * s)


@contextmanager
def _exact_rotation():
    """F27: while it lasts, kipy's `Vector2.rotate` rotates as KiCad does (see point 5 of the docstring)."""
    from kipy.geometry import Vector2
    original = Vector2.rotate

    def rotate(v, angle, centre):
        v.x, v.y = (a + b for a, b in zip((centre.x, centre.y),
                                          _rotate_point(v.x - centre.x, v.y - centre.y, angle.degrees)))
        return v

    Vector2.rotate = rotate
    try:
        yield
    finally:
        Vector2.rotate = original


def _shape(fp) -> Counter | None:
    """F27: graphics and pads of the footprint seen from the part itself (without its position or rotation), in nm: what
    KiCad compares with the library. None if the footprint is not at a multiple of 90°: then KiCad also rotates in
    floating point, and a part turned and turned back may keep 1 nm off, which its DRC lets pass. Rectangles, as a box:
    KiCad may save them rotated with the other diagonal, and does not mind."""
    from kipy.board_types import (BoardArc, BoardBezier, BoardCircle, BoardPolygon, BoardRectangle, BoardSegment,
                                  to_concrete_board_shape)
    if (k := _quarters(fp.orientation.degrees)) is None:
        return None
    o, k = fp.position, (4 - k) % 4

    def local(v) -> tuple[int, int]:
        return _rotate(v.x - o.x, v.y - o.y, k)

    shape = Counter()
    for s in fp.definition.shapes:
        s = to_concrete_board_shape(s)
        if isinstance(s, BoardSegment):
            pts = tuple(sorted((local(s.start), local(s.end))))
        elif isinstance(s, BoardArc):        # not the mid point: KiCad recomputes it in floating point on receiving it
            pts = tuple(sorted((local(s.start), local(s.end))))
        elif isinstance(s, BoardCircle):
            c, r = local(s.center), local(s.radius_point)
            pts = (c, (r[0] - c[0]) ** 2 + (r[1] - c[1]) ** 2)
        elif isinstance(s, BoardRectangle):
            (x0, y0), (x1, y1) = local(s.top_left), local(s.bottom_right)
            pts = (min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1))
        elif isinstance(s, BoardPolygon):
            pts = tuple(sorted(local(v) for p in s.polygons for v in _outline(p)[0]))
        elif isinstance(s, BoardBezier):
            pts = tuple(local(v) for v in (s.start, s.control1, s.control2, s.end))
        else:
            pts = (type(s).__name__,)
        shape[(s.layer, type(s).__name__, pts)] += 1
    for p in fp.definition.pads:
        shape[("pad", p.number, local(p.position))] += 1
    return shape


def _outline(polygon) -> tuple[list, bool]:
    """The points of a polygon's outline without the repeated ones, one after another or the last and the first (F90),
    and whether there was any."""
    points = [v for n in polygon.outline.nodes for v in ([n.point] if n.has_point else [n.arc.start, n.arc.mid, n.arc.end])]
    kept = [v for k, v in enumerate(points) if (v.x, v.y) != (points[k - 1].x, points[k - 1].y)]
    return kept or points[:1], len(kept) < len(points)


def _closed_twice(fp) -> int:
    """F90: how many polygons of the footprint repeat a point, as the ones closed twice do."""
    from kipy.board_types import BoardPolygon, to_concrete_board_shape
    return sum(any(_outline(p)[1] for p in s.polygons) for s in map(to_concrete_board_shape, fp.definition.shapes)
               if isinstance(s, BoardPolygon))


def _as_kicad_writes(group: str) -> str:
    """F99: a group of joined pads, as KiCad leaves it when the footprint comes through the API."""
    return ", ".join(re.findall(r"[^\s,]+", group))


def _shape_changes(before: Counter, after: Counter) -> str:
    """What changes, for the report: layers (or pads) with different items."""
    from kipy.board_types import BoardLayer
    extra, missing = after - before, before - after
    layers = sorted({c[0] if isinstance(c[0], str) else BoardLayer.Name(c[0]).removeprefix("BL_") for c in extra | missing})
    return f"{max(sum(missing.values()), sum(extra.values()))} different items ({', '.join(layers)})"


def _angle_diff(a: float, b: float) -> float:
    d = (a - b) % 360
    return min(d, 360 - d)


def _mismatch(fp, h: Footprint) -> str | None:
    x, y = _mm(fp.position)
    ang = fp.orientation.degrees
    if math.dist((x, y), (h.x, h.y)) <= TOL_MM and _angle_diff(ang, h.angle) <= TOL_DEG:
        return None
    return f"{h.ref}: in KiCad ({x:.3f}, {y:.3f}) {ang:g}°, in the file ({h.x:.3f}, {h.y:.3f}) {h.angle:g}°"


def _text_mismatch(f, h: Footprint) -> str | None:
    """F109: the reference of a part is not where the file has it, or is not printed on the same side."""
    was = h.silk.reference if h.silk else None
    sides = [{"F": "on the front", "B": "on the back", None: "not printed"}[s] for s in (_printed(f), was and was.side)]
    if sides[0] != sides[1]:
        return f"{h.ref}: its reference, {sides[0]} in KiCad, {sides[1]} in the file"
    if was is None:
        return None
    (x0, y0, a0), (x, y, a) = was.on_board(h), _reference(f, h).on_board(h)
    if math.dist((x, y), (x0, y0)) <= TOL_MM and _angle_diff(a, a0) <= TOL_DEG:
        return None
    return f"{h.ref}: its reference, in KiCad ({x:.3f}, {y:.3f}) {a:g}°, in the file ({x0:.3f}, {y0:.3f}) {a0:g}°"


def _stays(m: Move, h: Footprint | None) -> bool:
    """The move leaves the part as the file has it: same position (or only rotated) and same rotation."""
    if h is None:
        return False
    x, y = (h.x, h.y) if m.x is None else (m.x, m.y)
    return math.dist((x, y), (h.x, h.y)) <= TOL_MM and _angle_diff(m.angle, h.angle) <= TOL_DEG


def connected_tracks(board: Board, h: Footprint) -> int:
    """Track segments with an end on a pad of `h` (same net and layer)."""
    from shapely.geometry import Point
    pads = [(p, p.polygon().bounds) for p in h.pads if p.copper]
    n = 0
    for t in board.tracks:
        for x, y in ((t.x0, t.y0), (t.x1, t.y1)):
            if any(b[0] - t.width <= x <= b[2] + t.width and b[1] - t.width <= y <= b[3] + t.width
                   and (not p.net or t.net == p.net) and _on_layer(p, t.layer)
                   and p.polygon().distance(Point(x, y)) <= t.width / 2 + 1e-6 for p, b in pads):
                n += 1
                break
    return n


def _printed(f) -> str | None:
    """The side on which KiCad prints the reference of a part, if it does."""
    from kipy.board_types import BoardLayer
    t = f.reference_field
    return {BoardLayer.BL_F_SilkS: "F", BoardLayer.BL_B_SilkS: "B"}.get(t.layer) if t.visible and t.text.value.strip() else None


def _reference(f, h: Footprint) -> Text | None:
    """The reference text of `h` as KiCad has it: it may have been moved or hidden by hand since the file was saved."""
    t, was, side = f.reference_field, h.silk.reference if h.silk else None, _printed(f)
    if was is None or side is None:
        return None
    return replace(was.moved_to(h, *_mm(t.text.position), t.text.attributes.angle), side=side, locked=t.text.locked)


def _live(board: Board, kicad: dict, duplicated: list[str]) -> Board:
    """The board of the file with its parts and their references where KiCad has them. A repeated part, as in the file and
    locked: it is not known which is which."""
    fps = []
    for h in board.footprints:
        if h.ref in duplicated:
            fps.append(replace(h, locked=True))
        elif (f := kicad.get(h.ref)) is not None:
            if _mismatch(f, h) is not None:
                h = h.move_to(*_mm(f.position), f.orientation.degrees)
            silk = replace(h.silk, reference=_reference(f, h)) if h.silk else None
            fps.append(replace(h, silk=silk, locked=f.locked))
    return replace(board, footprints=fps)


def apply(board: Board, moves: list[Move], kboard, force_routed: bool = False, force_mismatched: bool = False,
          message: str | None = None, keep_texts: bool = False, version: str = "", texts: list[Move] | None = None) -> Report:
    """Applies `moves` to the board open in KiCad (`kboard`, from kipy) in one commit. `board`: the model of the file.
    `force_routed`: accept that parts leave their tracks behind. `force_mismatched`: accept that the open board is not
    the one in the file. `keep_texts`: the reference texts stay where they are from their part, even if they clash.
    `version`: KiCad's, in full. `texts`: where each reference goes, with `moves` empty: no part moves (F109)."""
    from kipy.geometry import Vector2

    rep = Report()
    if Path(kboard.name).name != Path(board.path).name:
        rep.warnings.append(f"KiCad has '{kboard.name}' open and '{Path(board.path).name}' was measured")
    fps = kboard.get_footprints()
    in_kicad, in_file = Counter(_ref(f) for f in fps), Counter(h.ref for h in board.footprints)
    rep.duplicated = sorted({r for r, n in in_kicad.items() if n > 1} | {r for r, n in in_file.items() if n > 1})
    kicad = {_ref(f): f for f in fps if _ref(f) not in rep.duplicated}
    model = {h.ref: h for h in board.footprints if h.ref not in rep.duplicated}

    # 1) the open board has to be the one in the file (except those that get a new position; F31: not the ones that stay)
    replaced = {m.ref for m in moves if m.x is not None and not _stays(m, model.get(m.ref))}
    going = {t.ref for t in texts or ()}
    for ref in sorted((set(kicad) | set(model)) - replaced):
        f, h = kicad.get(ref), model.get(ref)
        if f is None or h is None:
            rep.mismatched.append(f"{ref}: only in {'the file' if f is None else 'KiCad'}")
        elif (d := _mismatch(f, h)) is not None:
            rep.mismatched.append(d)
        elif texts is not None and ref not in going and (d := _text_mismatch(f, h)) is not None:
            rep.mismatched.append(d)
    # 1b) routed board: whatever changes position or rotation leaves its tracks unconnected
    for m in moves:
        h = model.get(m.ref)
        if h is None or _stays(m, h):
            continue
        if n := connected_tracks(board, h):
            rep.routed.append(f"{m.ref}: {n} track segments")
    rep.refused = [k for k, forced in (("mismatched", force_mismatched), ("routed", force_routed))
                   if getattr(rep, k) and not forced]
    if rep.refused:
        return rep

    # 2) move and rotate, in one commit
    changed, expected, graphics, models, shapes, twice = [], {}, {}, {}, {}, {}
    lost, live = set(), None if keep_texts or texts is not None else _live(board, kicad, rep.duplicated)
    placed = {}                                              # where each reference that moves goes

    def note(ref: str, f) -> None:
        """What the read-back check compares it with."""
        graphics[ref], models[ref], shapes[ref], twice[ref] = _graphics(f), len(f.definition.models), _shape(f), _closed_twice(f)

    def put(h: Footprint) -> None:
        """Takes the reference of `h` to where the model has it. If its part stays, only the text moves."""
        f = kicad[h.ref]
        if h.ref not in expected:
            note(h.ref, f)
            changed.append(f)
            expected[h.ref] = h
        x, y, angle = placed[h.ref] = h.silk.reference.on_board(h)
        t = f.reference_field.text
        t.position = Vector2.from_xy(round(x * 1e6), round(y * 1e6))
        t.attributes.angle = angle

    for m in moves:
        f, h = kicad.get(m.ref), model.get(m.ref)
        if m.ref in rep.duplicated:
            continue
        if f is None or h is None:
            rep.not_found.append(m.ref)
            continue
        if f.locked:
            rep.locked_refs.append(m.ref)
            continue
        x, y = (h.x, h.y) if m.x is None else (m.x, m.y)
        new = h.move_to(x, y, m.angle)
        if _mismatch(f, new) is None:
            rep.unchanged.append(m.ref)
            continue
        note(m.ref, f)
        by_hand = m.ref not in replaced and _mismatch(f, h) is not None
        was_x, was_y = _mm(f.position)
        f.position = Vector2.from_xy(round(x * 1e6), round(y * 1e6))     # position first: the rotation is about it
        before = f.orientation.degrees
        turned = _angle_diff(m.angle, before) > TOL_DEG
        if turned and (n := _set_rotation(f, m.angle)):
            rep.warnings.append(f"{m.ref}: not touched, kipy loses {n} items of the footprint when rotating it")
            lost.add(m.ref)
            continue                                         # only the local copy was changed: it is not sent
        changed.append(f)
        expected[m.ref] = new
        if by_hand:
            rep.moved_back.append(f"{m.ref}: from ({was_x:.3f}, {was_y:.3f}) {before:g}° "
                                  f"to ({x:.3f}, {y:.3f}) {m.angle:g}°")
        if turned and _off_90(before, m.angle):
            rep.library_mismatch_risk.append(f"{m.ref}: {before % 360:g}° → {m.angle % 360:g}°")
    rep.applied = sorted(expected)
    for t in texts or ():                                    # F109: only the references
        f, h = kicad.get(t.ref), model.get(t.ref)
        if t.ref in rep.duplicated:
            continue
        if f is None or h is None or not (h.silk and h.silk.reference):
            rep.not_found.append(t.ref)
            continue
        was = h.silk.reference
        new = replace(h, silk=replace(h.silk, reference=was.moved_to(h, t.x, t.y, t.angle)))
        if _mismatch(f, h) is not None:
            rep.warnings.append(f"{t.ref}: its reference is not touched, as the part is not where the file has it")
        elif _printed(f) != was.side:
            rep.warnings.append(f"{t.ref}: its reference is not touched, as it is hidden in KiCad or on another layer")
        elif f.reference_field.text.locked:
            rep.locked_refs.append(t.ref)
        elif _text_mismatch(f, new) is None:
            rep.unchanged.append(t.ref)
        else:
            put(new)
    if not changed:
        return rep

    # 2b) the references that clash where their parts are now, in the same commit
    if live is not None:
        there = [replace(expected[h.ref], silk=h.silk) if h.ref in expected else
                 replace(h, locked=True) if h.ref in lost else h for h in live.footprints]
        found = relocate(replace(live, footprints=there), live)
        rep.texts_moved, rep.texts_no_room = (sorted(found.board.footprints[i].ref for i in of)
                                              for of in (found.moved, found.no_room))
        for i in found.moved:
            put(found.board.footprints[i])
    else:
        rep.texts_moved = sorted(placed)
    c = kboard.begin_commit()
    try:
        kboard.update_items(changed)
    except Exception:
        kboard.drop_commit(c)
        raise
    rep.commit = message or (f"placement: {len(rep.applied)} parts" if texts is None else
                             f"silkscreen: {len(placed)} reference{'s' if len(placed) > 1 else ''}")
    kboard.push_commit(c, rep.commit)
    if version == TURNS_TEXTS:
        quarter = [ref for ref in sorted(expected) if (t := kicad[ref].reference_field).visible
                   and _angle_diff(2 * t.text.attributes.angle, 2 * expected[ref].angle) > TOL_DEG]     # at 180° it reads the same
        if quarter:
            rep.warnings.append(f"KiCad {version} saves these references turned to the angle of their part, and they may "
                                f"clash: {', '.join(quarter)} (its own fault, mended for the final 11.0.0; KiCad 10 is fine)")

    # 3) read-back check: pads read again against the model
    after = {_ref(f): f for f in kboard.get_footprints() if _ref(f) in expected}
    for ref, h in expected.items():
        f = after.get(ref)
        if f is None:
            rep.failures.append(f"{ref}: disappears after the commit")
            continue
        if (d := _mismatch(f, h)) is not None:
            rep.failures.append(d)
        if ref in placed:
            (x, y), angle = _mm(f.reference_field.text.position), f.reference_field.text.attributes.angle
            if math.dist((x, y), placed[ref][:2]) > TOL_MM or _angle_diff(angle, placed[ref][2]) > TOL_DEG:
                rep.failures.append(f"{ref}: its reference, in ({x:.3f}, {y:.3f}) {angle:g}°, not in "
                                    f"({placed[ref][0]:.3f}, {placed[ref][1]:.3f}) {placed[ref][2]:g}°")
        if (g := _graphics(f)) != graphics[ref]:
            rep.failures.append(f"{ref}: graphics per layer {dict(graphics[ref])} → {dict(g)}")
        if (n := len(f.definition.models)) < models[ref]:
            rep.lost_models.append(f"{ref}: {models[ref]} → {n}")
        if shapes[ref] is not None and (fo := _shape(f)) is not None and fo != shapes[ref]:
            rep.changed_footprints.append(f"{ref}: {_shape_changes(shapes[ref], fo)}")
        if (n := twice[ref] - _closed_twice(f)) > 0:                                        # F90
            rep.library_mismatch_risk.append(f"{ref}: KiCad drops the repeated point of {n} polygon{'s' if n > 1 else ''}")
        if other := [f'"{g}" as "{w}"' for g in h.joined_pads if (w := _as_kicad_writes(g)) != g]:     # F99
            rep.library_mismatch_risk.append(f"{ref}: KiCad writes its joined pads {', '.join(other)}")
        pads = [(p.number, *_mm(p.position)) for p in f.definition.pads]
        for p in h.pads:
            d = min((math.dist((p.x, p.y), (x, y)) for n, x, y in pads if n == p.number), default=math.inf)
            if not math.isfinite(d):
                rep.failures.append(f"{ref}:{p.number}: KiCad does not have that pad")
                continue
            rep.max_deviation_um = max(rep.max_deviation_um, round(d * 1000, 3))
            if d > TOL_MM:
                rep.failures.append(f"{ref}:{p.number} {d * 1000:.1f} µm from where the model says")
    return rep
