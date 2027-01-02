"""Reader for .kicad_pcb files (read only) → model. Ignores what it does not know, to survive format changes."""
from __future__ import annotations

import fnmatch
import json
import math
import re
from pathlib import Path

from shapely.geometry import LineString, Point, Polygon
from shapely.geometry.base import BaseGeometry
from shapely.ops import polygonize, unary_union
from shapely.validation import make_valid

from . import sexpr as sx
from .model import TRACK, VIA, Keepout, Footprint, Pad, Board, Track, Via, Zone, assumed_courtyard, to_absolute
from .silk import Silk, Text

CRTYD = {"F.CrtYd", "B.CrtYd"}
N_ARC = 64


def read_board(path: str | Path) -> Board:
    path = Path(path)
    root = sx.parse(path.read_text(encoding="utf-8"))
    if root[0] != "kicad_pcb":
        raise ValueError(f"{path} is not a kicad_pcb")
    setup = sx.child(root, "setup")
    mask = float(sx.value(setup, "pad_to_mask_clearance", 0) or 0) if setup is not None else 0.0
    footprints = [_footprint(n, mask) for n in sx.children(root, "footprint") + sx.children(root, "module")]
    borders = [g for n in root[1:] if isinstance(n, list) and n and n[0].startswith("gr_")
               for g in _graphic_geometry(n, "Edge.Cuts")]
    for n in sx.children(root, "footprint"):         # cutouts inside footprints
        borders += _footprint_graphics(n, {"Edge.Cuts"})
    board = Board(str(path), str(sx.value(root, "version", "")), footprints, _outline(borders),
                  zones=[z for n in sx.children(root, "zone") if (z := _zone(n)) is not None],
                  keepouts=[a for n in sx.children(root, "zone") if (a := _keepout(n)) is not None])
    board.vias, board.tracks = _vias_and_tracks(root)
    board.silk = _silk(root, "gr_")
    board.warnings += outline_warning(board)
    pro = path.with_suffix(".kicad_pro")
    if pro.exists():
        board.net_class = _net_classes(pro, {p.net for h in footprints for p in h.pads if p.net})
        board.clearances, board.widths = _by_class(pro, "clearance"), _by_class(pro, "track_width")
        (board.track, board.min_track), (board.via, board.min_via) = _sizes(pro)
        board.silk_clearance = max(0.0, _least(pro).get("min_silk_clearance", 0.0))
    dru = path.with_suffix(".kicad_dru")
    if dru.exists():
        from .dru import clearances
        board.dru_clearances, board.dru_conditions = clearances(dru.read_text(encoding="utf-8"))
    from .copper import mark_own_routing
    mark_own_routing(board)                         # with the positions as read: whatever moves later keeps it
    return board


OUTLINE_WARNINGS = ("doubtful outline:", "not placed yet:")      # what outline_warning says


def outline_warning(board: Board) -> list[str]:
    """F5: an outline that leaves footprints outside is not the board's. F32: unless they are only parts the placer
    moves, entirely outside: those are not placed yet (KiCad leaves them there after updating the PCB from the
    schematic), and saying "doubtful outline" sent the assistant to check a good Edge.Cuts. It is measured with the
    footprints of `board` as they are: in `place`, the "after" no longer counts the ones that were outside."""
    if board.outline is None:
        return []
    from .verify import by_ref, off_board, unplaced
    zone = board.outline.buffer(1.0)
    loose = by_ref(h.ref for h in board.footprints if unplaced(board, h))
    outside = by_ref(h.ref for h in board.footprints
                     if h.pads and h.ref not in loose and not zone.contains(Point(h.x, h.y)))
    out = []
    if loose:
        out.append(f"not placed yet: {len(loose)} two-pad part{'s lie' if len(loose) > 1 else ' lies'} entirely outside "
                   f"the board ({_some(loose)}), as KiCad leaves new parts after updating the PCB from the schematic; "
                   + ("`place` places those that go with something on the board" if off_board(board) - set(loose)   # F95
                      else "`place` places them"))
    if outside:
        out.append(f"doubtful outline: {len(outside)} footprints lie outside the Edge.Cuts read ({_some(outside)}); "
                   "the edge check is not reliable")
    return out


def _some(refs: list[str], n: int = 8) -> str:
    return ", ".join(refs[:n]) + ("…" if len(refs) > n else "")


# ------------------------------------------------------------------ vias and tracks

def _vias_and_tracks(root: sx.Node) -> tuple[list[Via], list[Track]]:
    """Vias and track pieces (segment, arc). The net is given by name in 10+ and by number (with the `net` table) before."""
    table = {n[1]: n[2] for n in sx.children(root, "net") if len(n) > 2 and isinstance(n[2], str)}

    def net_of(n):
        v = sx.value(n, "net", "")
        return table.get(v, "") if isinstance(v, str) and sx._is_num(v) else (v if isinstance(v, str) else "")

    tracks = []
    for n in sx.children(root, "segment") + sx.children(root, "arc"):
        (x0, y0, _), (x1, y1, _) = sx.xy(sx.child(n, "start")), sx.xy(sx.child(n, "end"))
        mid = sx.xy(sx.child(n, "mid"))[:2] if n[0] == "arc" and sx.child(n, "mid") is not None else None
        tracks.append(Track(x0, y0, x1, y1, float(sx.value(n, "width", 0) or 0), str(sx.value(n, "layer", "")), net_of(n),
                            mid))
    tips = {(round(x, 3), round(y, 3)) for t in tracks for x, y in ((t.x0, t.y0), (t.x1, t.y1))}
    vias = []
    for n in sx.children(root, "via"):
        x, y, _ = sx.xy(sx.child(n, "at"))
        vias.append(Via(x, y, float(sx.value(n, "size", 0) or 0), net_of(n), (round(x, 3), round(y, 3)) not in tips))
    return vias, tracks


# ------------------------------------------------------------------ zones and design rules

def _layers_and_polygon(n: sx.Node) -> tuple[tuple[str, ...], Polygon | None]:
    layers = sx.child(n, "layers") or sx.child(n, "layer")
    pol = sx.child(n, "polygon")
    pts = sx.child(pol, "pts") if pol is not None else None
    xy = [(float(p[1]), float(p[2])) for p in sx.children(pts, "xy")] if pts else []
    return (tuple(c for c in layers[1:] if isinstance(c, str)) if layers else (),
            Polygon(xy).buffer(0) if len(xy) >= 3 else None)


def _zone(n: sx.Node) -> Zone | None:
    """Copper zone with a net (rule areas, without a net, are not). Net: `(net "X")` in 10+, `(net_name "X")` before."""
    net = sx.value(n, "net_name") or sx.value(n, "net")
    if not net or not isinstance(net, str) or sx._is_num(net) or sx.child(n, "keepout") is not None:
        return None
    layers, pol = _layers_and_polygon(n)
    return None if pol is None else Zone(net, layers, pol, str(sx.value(n, "name", "")))


def _keepout(n: sx.Node) -> Keepout | None:
    """Rule area with `(keepout (footprints not_allowed) …)` (F18). `placement` areas without keepout forbid nothing."""
    k = sx.child(n, "keepout")
    if k is None:
        return None
    forbids = frozenset(c[0] for c in k[1:] if isinstance(c, list) and len(c) > 1 and c[1] == "not_allowed")
    layers, pol = _layers_and_polygon(n)
    if not forbids or pol is None:
        return None
    return Keepout(str(sx.value(n, "name", "")), layers, pol, forbids)


# ------------------------------------------------------------------ footprints

def _origin(n: sx.Node) -> tuple[float, float, float]:
    """Position and rotation of the footprint: `(at x y a)` up to 10; in 11, `(transform (translate x y) (rotate a)
    (scale sx sy))`. Pads and graphics stay in local coordinates in both formats."""
    tr = sx.child(n, "transform")
    if sx.child(n, "at") is not None or tr is None:
        return sx.xy(sx.child(n, "at"))
    x, y, _ = sx.xy(sx.child(tr, "translate"))
    return x, y, float(sx.value(tr, "rotate", 0))


def _scale(n: sx.Node) -> tuple[float, float]:
    tr = sx.child(n, "transform")
    sc = sx.child(tr, "scale") if tr is not None else None
    return (float(sc[1]), float(sc[2])) if sc is not None and len(sc) > 2 else (1.0, 1.0)


# F98: the fields that hold the manufacturer's part number, in the order they are looked at, with only their letters. Not
# those of a shop ("LCSC Part", "Supplier Part"): they hold a code of its own.
PART_FIELDS = ("mpn", "manufacturerpartnumber", "manufacturerpart", "mfrpartnumber", "mfrpart", "mfrpn", "mfgpartnumber",
               "mfpn", "manufacturerpn", "partnumber")


def _part(props: dict[str, str]) -> str:
    named = {re.sub(r"[^a-z]", "", k.lower()): v for k, v in props.items() if isinstance(v, str) and v.strip(" ~-")}
    return next((named[k].strip() for k in PART_FIELDS if k in named), "")


def _footprint(n: sx.Node, mask: float = 0.0) -> Footprint:
    x, y, ang = _origin(n)
    layer = sx.value(n, "layer", "F.Cu")
    props = {p[1]: p[2] for p in sx.children(n, "property") if len(p) > 2}
    for t in sx.children(n, "fp_text"):              # old format
        if len(t) > 2 and t[1] in ("reference", "value"):
            props.setdefault(t[1].capitalize(), t[2])
    attr = sx.child(n, "attr")
    is_locked = "locked" in n[1:] or sx.value(n, "locked") == "yes"
    pads = [q for p in sx.children(n, "pad") if _has_copper(q := _pad(p, x, y, ang))]
    lines = _footprint_graphics(n, CRTYD)
    court = _close(lines)
    if court is not None and court.area <= 0:        # F108: drawn, but it encloses nothing
        court = None
    if _scale(n) != (1.0, 1.0) and (pads or court is not None):
        raise ValueError(f"{props.get('Reference', '?')}: footprint with scale {_scale(n)} (KiCad 11): cannot be measured")
    missing = court is None
    h = Footprint(
        ref=props.get("Reference", ""), value=props.get("Value", ""), library=n[1] if len(n) > 1 and isinstance(n[1], str) else "",
        x=x, y=y, angle=ang, side="B" if layer.startswith("B.") else "F", pads=pads, courtyard=court,
        attributes=frozenset(a for a in (attr[1:] if attr else []) if isinstance(a, str)), locked=is_locked, no_courtyard=missing,
        net_tie=missing and _is_net_tie(n),
        joined_pads=tuple(g for g in (sx.child(n, "net_tie_pad_groups") or [])[1:] if isinstance(g, str)),
        sheet=sx.value(n, "sheetname", "") or props.get("Sheetname", ""),
        sheet_file=sx.value(n, "sheetfile", "") or props.get("Sheetfile", ""),
        part=_part(props), description=str(props.get("Description") or props.get("ki_description") or ""),
        path=str(sx.value(n, "path", "") or ""),
        silk=_silk(n, "fp_", ang, props, mask),
    )
    if missing and pads:
        h.courtyard = assumed_courtyard(h)              # F89
    return h


def _is_net_tie(n: sx.Node) -> bool:
    """F76: from KiCad's NetTie library, or (KiCad 7+) one that joins its pads on purpose and is not in the BOM. A
    jumper or a chip antenna joins pads too, but is a part."""
    attr = sx.child(n, "attr")
    return "nettie" in str(n[1] if len(n) > 1 else "").lower() or \
        (bool(sx.value(n, "net_tie_pad_groups", "")) and attr is not None and "exclude_from_bom" in attr)


def _has_copper(p: Pad) -> bool:
    """F41: KiCad's 0201 footprints (and many QFNs) carry the paste apertures as pads of their own, with no number and
    only F.Paste: a 0201 capacitor had four pads, so it was not a two-pad passive and `place` left the 53 of a board
    in the pile. A pad with no copper layer (paste or mask only) is not a pad to the placement; a hole is."""
    return p.kind in ("thru_hole", "np_thru_hole") or any(l.endswith(".Cu") for l in p.layers)


def _pad(p: sx.Node, x0: float, y0: float, ang0: float) -> Pad:
    lx, ly, ang = sx.xy(sx.child(p, "at"))
    ax, ay = to_absolute(x0, y0, ang0, lx, ly)
    size = sx.child(p, "size")
    w, h = (float(size[1]), float(size[2])) if size else (0.0, 0.0)
    net = sx.child(p, "net")
    net_name = net[-1] if net is not None and len(net) > 1 else ""
    layers = sx.child(p, "layers")
    return Pad(number=p[1], net=net_name, x=ax, y=ay, width=w, height=h, angle=ang, shape=p[3] if len(p) > 3 else "",
               kind=p[2] if len(p) > 2 else "", layers=tuple(layers[1:]) if layers else (),
               pin_type=sx.value(p, "pintype", ""), function=sx.value(p, "pinfunction", ""),
               rratio=float(sx.value(p, "roundrect_rratio", 0) or 0), chamfer=float(sx.value(p, "chamfer_ratio", 0) or 0),
               corners=tuple(c for c in (sx.child(p, "chamfer") or [])[1:] if isinstance(c, str)))


def _footprint_graphics(n: sx.Node, layers: set[str]) -> list[BaseGeometry]:
    x0, y0, a0 = _origin(n)

    def t(px: float, py: float) -> tuple[float, float]:
        return to_absolute(x0, y0, a0, px, py)

    out = []
    for g in n[1:]:
        if isinstance(g, list) and g and g[0].startswith("fp_") and g[0] != "fp_text":
            out += _graphic_geometry(g, layers, t)
    return out


def _graphic_geometry(g: sx.Node, layers: str | set[str], t=lambda x, y: (x, y)) -> list[BaseGeometry]:
    """fp_*/gr_* on the requested layers → LineString (open borders) or Polygon (rect, poly, circle)."""
    layers = {layers} if isinstance(layers, str) else layers
    if sx.value(g, "layer") not in layers:
        return []
    kind = g[0][3:]

    def p(name):
        h = sx.child(g, name)
        return (float(h[1]), float(h[2])) if h else None

    if kind == "line":
        return [LineString([t(*p("start")), t(*p("end"))])]
    if kind == "rect":
        (xa, ya), (xb, yb) = p("start"), p("end")
        return [Polygon([t(xa, ya), t(xb, ya), t(xb, yb), t(xa, yb)])]
    if kind == "arc":
        if sx.child(g, "mid") is not None:
            pts = arc_points(p("start"), p("mid"), p("end"))
        else:                                        # old format: (start = centre) (end) (angle)
            (cx, cy), (ex, ey) = p("start"), p("end")
            r, a = math.hypot(ex - cx, ey - cy), math.atan2(ey - cy, ex - cx)
            sweep = math.radians(float(sx.value(g, "angle", 0)))
            pts = [(cx + r * math.cos(a + sweep * i / N_ARC), cy + r * math.sin(a + sweep * i / N_ARC))
                   for i in range(N_ARC + 1)]
        return [LineString([t(*q) for q in pts])]
    if kind == "circle":
        (cx, cy), (ex, ey) = p("center"), p("end")
        c, r = t(cx, cy), math.hypot(ex - cx, ey - cy)
        return [Point(c).buffer(r, quad_segs=16) if r > 0 else LineString([c, c])]      # KiCad prints a dot (F108)
    if kind == "poly":
        pts_n = sx.child(g, "pts")
        q = []
        for e in (pts_n[1:] if pts_n else []):
            if e[0] == "xy":
                q.append(t(float(e[1]), float(e[2])))
            elif e[0] == "arc":
                a = [(float(sx.child(e, k)[1]), float(sx.child(e, k)[2])) for k in ("start", "mid", "end")]
                q += [t(*r) for r in arc_points(*a)]
        return [Polygon(q)] if len(q) >= 3 else []
    return []


def arc_points(a, b, c, n: int = N_ARC) -> list[tuple[float, float]]:
    """Points of the arc from a to c through b."""
    (ax, ay), (bx, by), (cx, cy) = a, b, c
    d = 2 * (ax * (by - cy) + bx * (cy - ay) + cx * (ay - by))
    if abs(d) < 1e-12:
        return [a, c]
    ux = ((ax**2 + ay**2) * (by - cy) + (bx**2 + by**2) * (cy - ay) + (cx**2 + cy**2) * (ay - by)) / d
    uy = ((ax**2 + ay**2) * (cx - bx) + (bx**2 + by**2) * (ax - cx) + (cx**2 + cy**2) * (bx - ax)) / d
    r = math.hypot(ax - ux, ay - uy)
    t0, t1, tm = (math.atan2(q[1] - uy, q[0] - ux) for q in (a, c, b))
    two_pi = 2 * math.pi
    if (tm - t0) % two_pi <= (t1 - t0) % two_pi:
        sweep = (t1 - t0) % two_pi
    else:
        sweep = -((t0 - t1) % two_pi)
    return [(ux + r * math.cos(t0 + sweep * i / n), uy + r * math.sin(t0 + sweep * i / n)) for i in range(n + 1)]


# ------------------------------------------------------------------ silkscreen (F97)

def _silk(n: sx.Node, prefix: str, ang: float = 0.0, props: dict | None = None, mask: float = 0.0) -> Silk:
    """What a footprint, turned `ang`, or the board (`prefix`: "fp_" or "gr_") has on the silkscreen. `mask`: the
    board's margin of the solder mask around the pads."""
    reference, texts = None, []
    graphics, openings, fab = {"F": [], "B": []}, {"F": [], "B": []}, []
    for g in n[1:]:
        if not isinstance(g, list) or not g:
            continue
        if g[0] in ("property", prefix + "text"):
            named = g[0] == "property" or g[1] in ("reference", "value", "user")          # (kind) (text), or only the text
            if (t := _text(g, g[2] if named and len(g) > 2 else g[1], ang, props or {}, prefix == "fp_")) is None:
                continue
            if g[0] == "property" and g[1] == "Reference" or prefix == "fp_" and g[1] == "reference":
                reference = t
            else:
                texts.append(t)
        elif g[0].startswith(prefix):
            layers = [sx.value(g, "layer")] if sx.child(g, "layer") is not None else (sx.child(g, "layers") or [""])[1:]
            for layer in layers:
                if layer in ("F.SilkS", "B.SilkS", "F.Mask", "B.Mask"):
                    (graphics if layer.endswith("SilkS") else openings)[layer[0]] += _drawn(g)
                elif layer in ("F.Fab", "B.Fab"):
                    fab += _graphic_geometry(g, layer)
        elif g[0] == "pad" and prefix == "fp_":
            p = _pad(g, 0.0, 0.0, 0.0)
            p.angle -= ang
            margin = next((float(v) for m in (g, n) if (v := sx.value(m, "solder_mask_margin")) is not None), mask)
            for side in "FB":
                if f"{side}.Mask" in p.layers or "*.Mask" in p.layers or "F&B.Mask" in p.layers:
                    openings[side].append(p.polygon().buffer(margin, join_style="mitre") if margin else p.polygon())
    join = lambda by: {side: g for side, gs in by.items() if gs and not (g := unary_union(gs)).is_empty}
    graphics, openings = join(graphics), join(openings)
    body = _close(fab)
    if body is None or body.area <= 0:                # without a Fab layer: what its pads and its silkscreen span
        body = unary_union([*graphics.values(), *openings.values()]).convex_hull
    return Silk(reference, tuple(texts), graphics, openings, body if body.area > 0 else None)


NO_WIDTH = 0.1          # mm: what KiCad prints a line of width 0 with


def _drawn(g: sx.Node) -> list[BaseGeometry]:
    """A drawing as it is printed: with the width of its line, and empty inside if it is not filled. The outline of a
    logo may cross itself, and shapely does not join it as it is. Without a fill, it is read as a line, which may cross
    itself, and not as a ring: `make_valid` ends in an error with those, even with a rectangle of no width (F108)."""
    stroke = sx.child(g, "stroke")
    width = float(sx.value(stroke if stroke is not None else g, "width", 0) or 0)
    fill = sx.value(g, "fill")
    filled = fill in ("yes", "solid") or fill is None and g[0].endswith("_poly")
    out = []
    for e in _graphic_geometry(g, sx.value(g, "layer")):
        line = not filled or e.geom_type != "Polygon"
        if line and e.geom_type == "Polygon":
            e = LineString(e.exterior.coords)
        if not e.is_valid:
            e = make_valid(e)
        if line or width > 0 or not e.geom_type.endswith("Polygon"):       # the last: without what has no area
            e = e.buffer((width or NO_WIDTH * line) / 2, quad_segs=4)
        out.append(e)
    return out


def _text(n: sx.Node, value: str, ang: float, props: dict, of_footprint: bool) -> Text | None:
    """A text of the silkscreen, or None if it is on another layer or hidden. Its angle in the file is the board's; that
    of the model, its footprint's."""
    layer, effects = sx.child(n, "layer"), sx.child(n, "effects") or []
    side = {"F.SilkS": "F", "B.SilkS": "B"}.get(layer[1] if layer and len(layer) > 1 else "")
    if side is None or "hide" in n or sx.value(n, "hide") == "yes" or "hide" in effects or sx.value(effects, "hide") == "yes":
        return None
    for k, v in (("${REFERENCE}", props.get("Reference", "")), ("${VALUE}", props.get("Value", ""))):
        value = value.replace(k, v)
    value = value.replace("~{", "").replace("}", "") if "~{" in value else value
    if not value.strip():
        return None
    font = sx.child(effects, "font") or []
    size = sx.child(font, "size")
    height, width = (float(size[1]), float(size[2])) if size else (1.0, 1.0)
    bold = "bold" in font or sx.value(font, "bold") == "yes"
    stroke = float(sx.value(font, "thickness", 0) or 0) or min(height, width) / (5 if bold else 8)
    just = (sx.child(effects, "justify") or [])[1:]
    x, y, a = sx.xy(sx.child(n, "at"))
    return Text(value, x, y, (a - ang) % 360, side, width, height, min(stroke, min(height, width) / 4),
                h=("right" in just) - ("left" in just), v=("bottom" in just) - ("top" in just),
                mirrored="mirror" in just, upright=of_footprint and sx.value(n, "unlocked") != "yes",
                locked="locked" in n[1:] or sx.value(n, "locked") == "yes",
                frame=max(stroke, height / 9) if "knockout" in layer else 0.0)


def _areas(geoms: list[BaseGeometry]) -> list[BaseGeometry]:
    """The polygons among `geoms`, as shapely can join them (F108): one that crosses itself, in its parts, and without
    those that have no area."""
    polys = [g if g.is_valid else make_valid(g).buffer(0) for g in geoms if g.geom_type == "Polygon"]
    return [g for g in polys if not g.is_empty]


def _close(geoms: list[BaseGeometry]) -> BaseGeometry | None:
    """Joins polygons and closes outlines made of lines and arcs."""
    polys = _areas(geoms)
    lines = [g for g in geoms if g.geom_type == "LineString"]
    if lines:
        closed = list(polygonize(unary_union(lines)))
        polys += closed if closed else [unary_union(lines).convex_hull]
    return unary_union(polys) if polys else None


JOIN_MM = 0.01          # Edge.Cuts ends that KiCad considers joined (seen on a real board: lines and arcs 1 µm apart)


def _join_ends(lines: list[LineString], tol: float = JOIN_MM) -> list[LineString]:
    """Snaps each end to the first one within `tol` (F5: otherwise `polygonize` does not close the ring)."""
    reps: list[tuple[float, float]] = []

    def snap(p):
        for q in reps:
            if abs(p[0] - q[0]) <= tol and abs(p[1] - q[1]) <= tol:
                return q
        reps.append(p)
        return p

    out = []
    for g in lines:
        c = list(g.coords)
        c[0], c[-1] = snap(c[0]), snap(c[-1])
        out.append(LineString(c))
    return out


def _outline(borders: list[BaseGeometry]) -> BaseGeometry | None:
    polys = _areas(borders)
    lines = [g for g in borders if g.geom_type == "LineString"]
    if lines:
        polys += list(polygonize(unary_union(_join_ends(lines))))
    if not polys:
        return None
    largest = max(polys, key=lambda g: g.area)
    exterior = largest
    for g in polys:                                  # whatever falls inside the exterior is a cutout
        if g is not largest and largest.contains(g.representative_point()):
            exterior = exterior.difference(g)
    return exterior


# ------------------------------------------------------------------ net classes

def _net_classes(pro: Path, nets: set[str]) -> dict[str, str]:
    try:
        ns = json.loads(pro.read_text(encoding="utf-8")).get("net_settings", {})
    except (OSError, ValueError):
        return {}
    out = {}
    assign = ns.get("netclass_assignments") or {}
    patterns = [(d.get("pattern", ""), d.get("netclass", "")) for d in ns.get("netclass_patterns") or []]
    for r in nets:
        if r in assign:
            c = assign[r]
            out[r] = c[0] if isinstance(c, list) and c else c
            continue
        for pat, cls in patterns:
            if fnmatch.fnmatchcase(r, pat):
                out[r] = cls
                break
    return out


def _sizes(pro: Path) -> tuple[tuple[float, float], tuple[float, float]]:
    """Track widths and via diameters in the .kicad_pro: (that of the Default net class, the least the board's rules
    allow) of each."""
    try:
        d = json.loads(pro.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return (TRACK, 0.0), (VIA, 0.0)
    of = next((c for c in d.get("net_settings", {}).get("classes") or []
               if isinstance(c, dict) and c.get("name") == "Default"), {})
    least = _least(pro)
    return tuple((float(of[k]) if isinstance(of.get(k), (int, float)) else usual,
                  float(least[m]) if isinstance(least.get(m), (int, float)) else 0.0)
                 for k, usual, m in (("track_width", TRACK, "min_track_width"), ("via_diameter", VIA, "min_via_diameter")))


def _least(pro: Path) -> dict[str, float]:
    """The numbers of the board's design rules in the .kicad_pro ("min_track_width", "min_silk_clearance"…), in mm."""
    try:
        rules = json.loads(pro.read_text(encoding="utf-8")).get("board", {}).get("design_settings", {}).get("rules", {})
    except (OSError, ValueError):
        return {}
    return {k: float(v) for k, v in rules.items() if isinstance(v, (int, float)) and not isinstance(v, bool)}


def _by_class(pro: Path, what: str) -> dict[str, float]:
    """`what` (copper clearance, track width; mm) of each net class in the .kicad_pro (classes that do not set it
    inherit Default's)."""
    try:
        classes = json.loads(pro.read_text(encoding="utf-8")).get("net_settings", {}).get("classes") or []
    except (OSError, ValueError):
        return {}
    out = {c["name"]: float(c[what]) for c in classes
           if isinstance(c, dict) and c.get("name") and isinstance(c.get(what), (int, float))}
    if "Default" in out:
        for c in classes:
            if isinstance(c, dict) and c.get("name") and c["name"] not in out:
                out[c["name"]] = out["Default"]
    return out
