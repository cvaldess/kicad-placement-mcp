"""The reader has to understand the KiCad 11 format (20261025): the footprint carries `(transform ...)` instead of
`(at ...)`."""
import pytest

from kicad_placement.kicad_pcb import read_board

FOOTPRINT = """(footprint "C_0603"
  (layer "F.Cu")
  {origin}
  (property "Reference" "C1" (at 0 -1.4 90))
  (pad "1" smd roundrect (at -0.775 0 90) (size 0.9 0.95) (layers "F.Cu") (net 1 "+3V3"))
  (pad "2" smd roundrect (at 0.775 0 90) (size 0.9 0.95) (layers "F.Cu") (net 2 "GND"))
  (fp_rect (start -1.48 -0.73) (end 1.48 0.73) (layer "F.CrtYd"))
)"""
K10 = "(at 10 20 90)"
K11 = "(transform (translate 10 20) (rotate 90) (scale {sx} {sy}))"


def _board(tmp_path, origin, version):
    f = tmp_path / f"p{version}.kicad_pcb"
    f.write_text(f"(kicad_pcb (version {version}) {FOOTPRINT.format(origin=origin)})", encoding="utf-8")
    return read_board(f)


def test_transform_same_as_at(tmp_path):
    a = _board(tmp_path, K10, 20260206).footprints[0]
    b = _board(tmp_path, K11.format(sx=1, sy=1), 20261025).footprints[0]
    assert (b.x, b.y, b.angle) == (a.x, a.y, a.angle) == (10, 20, 90)
    for p, q in zip(a.pads, b.pads):
        assert (round(p.x, 6), round(p.y, 6)) == (round(q.x, 6), round(q.y, 6))
    assert {(round(p.x, 3), round(p.y, 3)) for p in b.pads} == {(10, 20.775), (10, 19.225)}
    assert a.courtyard.symmetric_difference(b.courtyard).area < 1e-9


def test_scale_not_supported(tmp_path):
    with pytest.raises(ValueError, match="scale"):
        _board(tmp_path, K11.format(sx=2, sy=2), 20261025)
