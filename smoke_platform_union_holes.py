"""A host floor under neighbouring plates must survive a simple wall.

When a map has a lone one-sided line, ``_ensure_polys`` cannot close the
ordinary-only contours and retries with every border.  The host then gets an
inner loop that follows *several* plates at once.  That loop is still not a
hole: the plates share edges, so their union covers it.  Dropping it only when
one plate covers all samples carved the whole area out of the host, and the
player could neither walk under the high slab nor step onto the low one.
"""
from __future__ import annotations

import sys

from shared.sector_map import (
    LineDef, Sector, SectorMap, SideDef, Thing, Vertex,
)


def _build() -> SectorMap:
    verts = [Vertex(x, y) for x, y in (
        (0, 0), (600, 0), (600, 600), (0, 600),      # host outline 0..3
        (100, 100), (150, 100),                     # lone wall 4..5
        (200, 200), (400, 200), (500, 200),         # plate top 6..8
        (500, 400), (400, 400), (200, 400),         # plate bottom 9..11
    )]
    sides: list[SideDef] = []
    lines: list[LineDef] = []

    def line(v1: int, v2: int, front: int, back: int | None) -> None:
        f = len(sides)
        sides.append(SideDef(sector=front))
        b = -1
        if back is not None:
            b = len(sides)
            sides.append(SideDef(sector=back))
        lines.append(LineDef(v1, v2, front=f, back=b))

    for a, b in ((0, 1), (1, 2), (2, 3), (3, 0)):
        line(a, b, 0, None)          # closed host outline
    line(4, 5, 0, None)              # simple line: forces the full-edge pass
    line(6, 7, 0, 1)                 # plate A top (high slab)
    line(7, 8, 0, 2)                 # plate B top (low slab)
    line(8, 9, 0, 2)                 # plate B right
    line(9, 10, 0, 2)                # plate B bottom
    line(10, 11, 0, 1)               # plate A bottom
    line(11, 6, 0, 1)                # plate A left
    line(10, 7, 1, 2)                # shared A/B edge

    sectors = [
        Sector(floor_h=0, ceil_h=128),
        Sector(floor_h=80, ceil_h=72, floating=True),
        Sector(floor_h=16, ceil_h=8, floating=True),
    ]
    return SectorMap(verts, lines, sides, sectors,
                     [Thing(100.0, 500.0, "player1")])


def main() -> None:
    sm = _build()
    assert not sm.validate(), sm.validate()

    # The host contour is initially open because of the lone wall, so the
    # full-edge pass is really exercised (not the ordinary-only fast path).
    assert sm.sectors_at(300, 300), "test plate vanished"

    # Under the high slab: the host floor must still be there.
    assert 0 in sm.sectors_at(300, 300), (
        f"host floor was carved into a hole: {sm.sectors_at(300, 300)}")
    assert sm.support_at(300, 300, 0.0) == 0.0, "cannot walk under the slab"

    # Onto the neighbouring low slab: same hole, other half of the union.
    assert 0 in sm.sectors_at(450, 300), sm.sectors_at(450, 300)
    assert sm.support_at(450, 300, 0.0) == 16.0, "cannot step onto the plate"

    print("union of plate borders keeps host floor and both approaches OK")


if __name__ == "__main__":
    main()
