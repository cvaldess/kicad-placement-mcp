"""F59: tracks that have to go through the same pass between two pads, where they do not fit side by side.

The local routing measures each track alone: on a private board, the ground pad of a capacitor of a radio SoC's DC/DC
left 0.65 mm to the next pin of the SoC, and through it had to go the switch node, the output of the DC/DC and the
supply of the pin next to them. Each had a route; no two of them fitted. The placer scored that way of placing the
capacitor the same as another one with the pass free (246.1 and 246.0).

For each IC, the way of each track leaving it (`verify.fan_tracks`) is found on the local routing's grid, with everything
in place. Between each two pads (of any part) with several nets going through, and nothing else in between, as many fit
as tracks of TRACK mm with CLEARANCE mm on each side do; the rest have to go another way. What that costs is the detour
of those that lose least, with that pass closed to them. If it is short (< LEAST), nothing is said: they had two ways.
Checked against the nine private and public boards already routed or placed by hand: 0 on seven of them; on the other
two, small regulators where the routed board takes one of the tracks to an inner layer.
"""
from __future__ import annotations

import math

import shapely

from .local_routing import STEP, Raster, length, on_front, path
from .model import Board
from .verify import FAN_RADIUS, assign_decoupling, fan_tracks, is_fanned

TRACK = CLEARANCE = 0.15   # mm: what a designer narrows a track to next to a fine-pitch IC, not the wider `local_routing` ones
AROUND = 3.0               # mm round a track where another way is looked for
LEAST = 0.5                # mm: a shorter detour is not worth saying


def fits(gap: float) -> int:
    """How many tracks fit side by side between two pads `gap` mm apart."""
    return max(0, math.floor((gap - CLEARANCE) / (TRACK + CLEARANCE) + 1e-6))


def room(n: int) -> float:
    """mm between two pads for `n` tracks side by side."""
    return n * TRACK + (n + 1) * CLEARANCE


def tight_passes(board: Board, assigned: dict | None = None, raster: Raster | None = None, only=None) -> list[dict]:
    """The tracks leaving an IC that do not fit in the pass they go through, one entry per IC and net, where it costs
    most: {"ic", "track", "between" (the two pads), "mm" (of the pass), "fits" (tracks), "with" (the other tracks
    there), "detour" (mm, None if there is no other way)}. `raster`: one with the whole `board` painted. `only`: the
    references of the ICs to look at."""
    nets, hs = board.nets(), board.by_ref()
    ics = [h for h in board.footprints if is_fanned(h) and (only is None or h.ref in only)]
    if not ics:
        return []
    assigned = assign_decoupling(board, assigned)
    raster = raster or Raster(board)
    pads = [(h.ref, p, p.polygon()) for h in board.footprints for p in h.pads if p.copper and on_front(p)]
    tree = shapely.STRtree([g for _, _, g in pads])
    widest = room(4)                                    # a pass four tracks fit in is not a pass
    out = []
    for ic in ics:
        pins, ways = {p.number: p.polygon() for p in ic.pads}, []
        for t in fan_tracks(ic, nets, assigned):
            ref, n = t.target.split(":", 1)
            a, b = pins[t.pin], next(p for p in hs[ref].pads if p.number == n).polygon()
            if a.distance(b) > FAN_RADIUS:
                continue
            x0, y0, x1, y1 = shapely.union(a, b).bounds
            v = raster.window(x0 - AROUND, y0 - AROUND, x1 + AROUND, y1 + AROUND)
            r = path(v, v.blocked(t.net), a, b)
            if r is not None and len(r[1]) > 1:         # without a route, it already counts as such
                ways.append((t, a, b, v, r[0], shapely.LineString(r[1])))
        shared: dict[tuple, list] = {}
        for w in ways:
            near = [i for i in sorted(tree.query(w[5], predicate="dwithin", distance=widest)) if pads[i][1].net != w[0].net]
            for k, i in enumerate(near):
                for j in near[k + 1:]:
                    if not 1e-6 < pads[i][2].distance(pads[j][2]) < widest:
                        continue
                    if (i, j) in shared:
                        if shared[i, j][0].crosses(w[5]):
                            shared[i, j].append(w)
                    elif (s := shapely.shortest_line(pads[i][2], pads[j][2])).crosses(w[5]):
                        shared[i, j] = [s, w]
        worst: dict[str, tuple] = {}
        for (i, j), (s, *through) in shared.items():
            by: dict[str, list] = {}
            for w in through:
                by.setdefault(w[0].net, []).append(w)
            if len(by) <= max(1, fits(s.length)) or any(k not in (i, j) and pads[k][2].distance(s) < 1e-6
                                                        for k in tree.query(s)):
                continue                                # (another pad in between: the passes on its sides are the ones)
            wall, detour = s.buffer(2 * STEP), {}
            for net, ws in by.items():
                for t, a, b, v, mm, _ in ws:
                    other = length(v, v.blocked(net) | v.mask(wall), a, b)
                    d = math.inf if other is None else other - mm
                    if net not in detour or d > detour[net][0]:
                        detour[net] = (d, t)
            ranked = sorted(detour, key=lambda net: (detour[net][0], net))
            for net in ranked[:len(by) - max(1, fits(s.length))]:
                d, t = detour[net]
                if d >= LEAST and (net not in worst or (-d, s.length) < worst[net][0]):
                    worst[net] = ((-d, s.length), {
                        "ic": ic.ref, "track": f"{ic.ref}:{t.pin} → {t.target}",
                        "between": [f"{pads[k][0]}:{pads[k][1].number}" for k in (i, j)], "mm": round(s.length, 2),
                        "fits": fits(s.length), "with": [f"{ic.ref}:{detour[m][1].pin} → {detour[m][1].target}"
                                                          for m in ranked if m != net],
                        "detour": None if math.isinf(d) else round(d, 2)})
        out += [w for _, w in worst.values()]
    return out
