"""The reader has to give the same as KiCad's IPC API (oracle dumped through the API: footprints, pads and courtyards)."""
import json
from collections import Counter

import pytest

from kicad_placement.kicad_pcb import read_board
from boards import BY1515, DATA

CASES = {"BY1515_NUCLEO": (BY1515, DATA / "BY1515_NUCLEO" / "oracle_ipc.json")}
TOL = 0.002  # mm


def _cases():
    for n, (pcb, o) in CASES.items():
        mark = [] if o.exists() and pcb.exists() else [pytest.mark.skip(reason="missing the oracle or the board")]
        yield pytest.param(n, pcb, o, marks=mark, id=n)


def check_against_oracle(name, pcb, oracle):
    ora = json.loads(oracle.read_text(encoding="utf-8"))
    board = read_board(pcb)
    count = Counter(h.ref for h in board.footprints)
    mine = {h.ref: h for h in board.footprints if count[h.ref] == 1}
    unique = [r for r in ora if r in mine]
    assert len(unique) >= len(ora) - sum(1 for c in count.values() if c > 1), "missing footprints"
    errors = []
    for ref in unique:
        o, h = ora[ref], mine[ref]
        if abs(o["pos"][0] - h.x) > TOL or abs(o["pos"][1] - h.y) > TOL:
            errors.append(f"{ref}: position {o['pos']} ≠ {(h.x, h.y)}")
        if abs(((o["rot"] - h.angle) + 180) % 360 - 180) > 0.01:
            errors.append(f"{ref}: angle {o['rot']} ≠ {h.angle}")
        if o["side"] != h.side:
            errors.append(f"{ref}: side {o['side']} ≠ {h.side}")
        pm = sorted((p.number, p.net, round(p.x, 3), round(p.y, 3)) for p in h.pads)
        # F41: the reader leaves out the pads without copper (paste apertures, with no number and no net); the oracle
        # has no layers, so an unnamed pad without a net only counts where the reader has one (a hole)
        po = sorted((n, r, round(x, 3), round(y, 3)) for n, r, x, y in o["pads"]
                    if n or r or any(abs(x - q[2]) <= TOL and abs(y - q[3]) <= TOL for q in pm if not q[0]))
        if len(po) != len(pm) or any(a[:2] != b[:2] or abs(a[2] - b[2]) > TOL or abs(a[3] - b[3]) > TOL
                                     for a, b in zip(po, pm)):
            errors.append(f"{ref}: different pads\n  ipc  {po[:4]}\n  mine {pm[:4]}")
        if o["crtyd"] is not None:
            if h.no_courtyard:
                errors.append(f"{ref}: IPC has a courtyard and the reader does not")
            else:
                b = h.courtyard.bounds
                if any(abs(a - c) > 0.01 for a, c in zip(o["crtyd"], b)):
                    errors.append(f"{ref}: courtyard {o['crtyd']} ≠ {[round(v, 3) for v in b]}")
    assert not errors, f"{len(errors)} differences in {name}:\n" + "\n".join(errors[:15])


@pytest.mark.parametrize("name,pcb,oracle", list(_cases()))
def test_same_as_ipc(name, pcb, oracle):
    check_against_oracle(name, pcb, oracle)
