"""Contour lines must not decide whether a slab can be entered.

A hand-written (and canonical!) .mts can describe a host with a non-convex
hole and a slab using the same contour.  The old parser guessed each loop's
winding from its centroid, so some shared edges got two same-direction
one-sided linedefs: the slab lost its polygon and became unreachable.  With
ordinary lines removed the host was a plain rectangle and the slab worked.
The written contour order is authoritative; shared edges become two-sided.
"""
from __future__ import annotations

from collections import deque

import shared.text_map as tm

MAP = """\
КОМНАТА Зал
угол 0 0
угол 500 0
угол 500 500
угол 0 500
контур
угол 100 100
угол 100 400
угол 200 400
угол 200 200
угол 400 200
угол 400 100
контур
угол 300 300
угол 300 400
угол 400 400
угол 400 300

КОМНАТА Высокая
угол 100 100
угол 100 400
угол 200 400
угол 200 200
угол 400 200
угол 400 100
пол 64
потолок 56
парит да

КОМНАТА Низкая
угол 300 300
угол 300 400
угол 400 400
угол 400 300
пол 16
потолок 0
парит да

ИГРОК 50 50
"""


def _reachable(sm) -> set[tuple[int, int, float]]:
    step, radius = 4, 6
    start = (50 // step, 50 // step, 0.0)
    queue = deque([start])
    seen = {start}
    while queue:
        cx, cy, z = queue.popleft()
        for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
            cell = (cx + dx, cy + dy)
            if not (0 <= cell[0] * step <= 500
                    and 0 <= cell[1] * step <= 500):
                continue
            x, y = cell[0] * step, cell[1] * step
            if not sm.can_move_px(x, y, radius):
                continue
            nz = sm.support_at(x, y, z)
            if nz is None:
                continue
            state = (cell[0], cell[1], nz)
            if state in seen:
                continue
            seen.add(state)
            queue.append(state)
    return seen


def main() -> None:
    sm = tm.parse(MAP)
    assert sm.validate() == [], sm.validate()

    # No coincident one-sided borders: every shared edge has exactly two
    # sidedefs, whatever way its two contours were written.
    dupes = [ld for ld in sm.linedefs if ld.back < 0]
    assert all(sm.line_blocks(i) for i, ld in enumerate(sm.linedefs)
               if ld.back < 0), "a free wall appeared on a slab border"
    assert len(dupes) == 4, len(dupes)  # only the outer hall

    loops = sm._ensure_polys()
    assert len(loops[0]) == 1 and len(loops[1]) == 1 and len(loops[2]) == 1, (
        [len(x) for x in loops])

    seen = _reachable(sm)
    high = [(x, y, z) for x, y, z in seen
            if 1 in sm.sectors_at(x * 4, y * 4)]
    low = [(x, y, z) for x, y, z in seen
           if 2 in sm.sectors_at(x * 4, y * 4)]
    assert high and {z for _, _, z in high} == {0.0}, (
        "cannot walk under the high slab", len(high))
    assert low and {z for _, _, z in low} == {16.0}, (
        "cannot step onto the low slab", len(low))

    # The host floor survives under both slabs even with the hole contours.
    assert sm.support_at(300, 150, 0.0) == 0.0
    assert sm.support_at(350, 350, 0.0) == 16.0
    print("contour windings keep both slabs reachable OK")


if __name__ == "__main__":
    main()
