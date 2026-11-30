"""Linear portals: symmetric line pair, crossing, and the view through it.

``special = 8`` (``телепорт``) already exists in the map text format and in
``.mt1``; the mechanic uses only ``special``/``tag`` plus spare ``flags`` bits
and adds no protocol field. A portal pair is any two lines (one- or two-sided)
that point at each other. The server must teleport on a *swept* crossing (a
dash covers 75 px/tick, far more than the 16 px actor radius), and the renderer
must show the paired room in the source wall's band — before the single
upscale, with the source z-buffer kept. A two-sided portal preserves the
approached face (front->front, back->back) unless the author forces the exit
side, and turns an otherwise invisible equal-height opening into a window.
An asymmetric ``portal_one_way`` flag leaves only A -> B; the other endpoint
stays an ordinary wall/doorway, with no window either.
"""
from __future__ import annotations

import math

import pygame

from shared.components import Dash, Player, Position, Rotation, Velocity
from shared.sector_map import (
    PORTAL_EXIT_AUTO, PORTAL_EXIT_BACK, PORTAL_EXIT_BACK_FLAG,
    PORTAL_EXIT_FRONT, PORTAL_EXIT_FRONT_FLAG, PORTAL_FLAG_ONE_WAY,
    LineDef, Sector, SectorMap, SideDef, Thing, Vertex,
)


# Marker textures: a portal wall is red, the paired room is yellow/blue/green.
PORTAL_TEX = (255, 0, 0)
FAR_WALL = (255, 255, 0)
FAR_C = (0, 255, 255)
FLOOR = (0, 255, 0)
CEIL = (0, 0, 255)

_A = 0  # room on the left of x=320
_B = 1  # room on the right of x=600


def _tex(rgb):
    surf = pygame.Surface((64, 64))
    surf.fill(rgb)
    return surf


def _red(color) -> bool:
    """Marker red survives lighting as a dimmer pure red."""
    r, g, b = color[:3]
    return r > 0 and g == 0 and b == 0


def _cyan(color) -> bool:
    r, g, b = color[:3]
    return r == 0 and g > 40 and b > 40


def _yellow(color) -> bool:
    r, g, b = color[:3]
    return r > 40 and g > 40 and b == 0


def _magenta(color) -> bool:
    """Marker for the virtual camera's own room (must not leak into a window)."""
    r, g, b = color[:3]
    return r > 40 and g == 0 and b > 40


def _angle_eq(a: float, b: float) -> bool:
    """Compare directions modulo 2*pi (server normalizes into [0, 2*pi))."""
    return abs((a - b + math.pi) % (2.0 * math.pi) - math.pi) < 1e-6


def _portal_map(player=(160.0, 160.0)) -> SectorMap:
    """Two sealed rooms whose only way through is a symmetric portal pair."""
    sm = SectorMap()
    sm.sectors.append(Sector(floor_h=0, ceil_h=256, light=255,
                             floor_tex="floor", ceil_tex="ceil"))
    sm.sectors.append(Sector(floor_h=0, ceil_h=256, light=255,
                             floor_tex="floor_b", ceil_tex="ceil_b"))

    def vid(x, y):
        for i, v in enumerate(sm.verts):
            if v.x == x and v.y == y:
                return i
        sm.verts.append(Vertex(float(x), float(y)))
        return len(sm.verts) - 1

    def line(x1, y1, x2, y2, sec, mid="wall"):
        side = len(sm.sidedefs)
        sm.sidedefs.append(SideDef(sector=sec, mid=mid))
        sm.linedefs.append(LineDef(vid(x1, y1), vid(x2, y2), front=side))

    # Room A: right wall (linedef 1) faces LEFT into A — front normal (-1, 0).
    line(0, 0, 320, 0, _A)
    line(320, 0, 320, 320, _A, "portal_a")
    line(320, 320, 0, 320, _A)
    line(0, 320, 0, 0, _A)
    # Room B: left wall (linedef 4) faces RIGHT into B — front normal (+1, 0).
    # v1->v2 is downwards so the left normal points into the room.
    line(600, 320, 600, 0, _B, "portal_b")
    line(600, 0, 920, 0, _B)
    line(920, 0, 920, 320, _B, "far")
    line(920, 320, 600, 320, _B)

    sm.linedefs[1].special = 8
    sm.linedefs[1].tag = 4
    sm.linedefs[4].special = 8
    sm.linedefs[4].tag = 1
    sm.things = [Thing(player[0], player[1], "player1")]
    sm.invalidate()
    return sm


def _two_sided_map(player=(160.0, 160.0), *, reverse_dest=False,
                   rotated_dest=False, dest_len=320) -> SectorMap:
    """Four rooms; the portal endpoints are two-sided shared edges.

    A/B share linedef 1 at x=320 (A = west side), C/D share linedef 8. The
    default destination is also vertical with C west; by default its stored
    ``v1 -> v2`` points down, but ``reverse_dest`` points it up and swaps the
    sidedefs accordingly — the map is still valid and the portal must behave
    identically. ``rotated_dest`` puts the destination doorway horizontal at
    y=400 with C on its canonical-front (south) side. Far walls carry distinct
    marker textures so a plain opening and a portal window are pixel-distinct.
    """
    sm = SectorMap()
    for i in range(4):
        sm.sectors.append(Sector(floor_h=0, ceil_h=256, light=255,
                                 floor_tex="floor", ceil_tex="ceil"))

    def vid(x, y):
        for i, v in enumerate(sm.verts):
            if v.x == x and v.y == y:
                return i
        sm.verts.append(Vertex(float(x), float(y)))
        return len(sm.verts) - 1

    def side(sec, mid):
        idx = len(sm.sidedefs)
        sm.sidedefs.append(SideDef(sector=sec, mid=mid))
        return idx

    def one(x1, y1, x2, y2, sec, mid="wall"):
        sm.linedefs.append(LineDef(vid(x1, y1), vid(x2, y2),
                                   front=side(sec, mid)))

    def two(x1, y1, x2, y2, fsec, bsec, fmid="wall", bmid="wall"):
        sm.linedefs.append(LineDef(vid(x1, y1), vid(x2, y2),
                                   front=side(fsec, fmid),
                                   back=side(bsec, bmid)))

    # Rooms A (0) and B (1) around the shared portal edge 1.
    one(0, 0, 320, 0, 0)
    two(320, 0, 320, 320, 0, 1, "portal_a", "portal_b")   # 1
    one(320, 320, 0, 320, 0)
    one(0, 320, 0, 0, 0)
    one(320, 0, 640, 0, 1)
    one(640, 0, 640, 320, 1, "far_b")
    one(640, 320, 320, 320, 1)
    # Rooms C (2) and D (3) around the shared portal edge 8.
    if rotated_dest:
        # Canonical tangent of a horizontal line is +x, its left normal +y,
        # so C is SOUTH of the threshold and D is NORTH of it.
        one(800, 600, 800, 400, 2)  # index 7, keeps the portal at 8
        two(800, 400, 800 + dest_len, 400, 2, 3,
            "portal_a", "portal_b")  # 8
        one(800 + dest_len, 400, 800 + dest_len, 600, 2)
        one(800 + dest_len, 600, 800, 600, 2, "far_c")
        one(800, 400, 800, 200, 3)
        one(800, 200, 800 + dest_len, 200, 3, "far_d")
        one(800 + dest_len, 200, 800 + dest_len, 400, 3)
    else:
        one(0, 400, 320, 400, 2)
        y2 = 400 + dest_len
        if reverse_dest:
            # Downward winding puts D on the left of v1->v2, C on the right.
            two(320, y2, 320, 400, 3, 2, "portal_a", "portal_b")  # 8
        else:
            two(320, 400, 320, y2, 2, 3, "portal_a", "portal_b")  # 8
        one(320, y2, 0, y2, 2)
        one(0, y2, 0, 400, 2, "far_c")
        one(320, 400, 640, 400, 3)
        one(640, 400, 640, y2, 3, "far_d")
        one(640, y2, 320, y2, 3)

    for li, lj in ((1, 8), (8, 1)):
        sm.linedefs[li].special = 8
        sm.linedefs[li].tag = lj
    sm.things = [Thing(player[0], player[1], "player1")]
    sm.invalidate()
    return sm


def _same_room_portal_map() -> SectorMap:
    """Two one-sided portals inside ONE room, as the editor often builds them.

    Both faces point down: the walker stands below the source wall, and the
    legacy transform lands below the destination wall. The virtual camera is
    therefore ABOVE the destination, looking down — straight at the source
    wall, which must not be painted into the destination window.
    """
    sm = SectorMap()
    sm.sectors.append(Sector(floor_h=0, ceil_h=256, light=255,
                             floor_tex="floor", ceil_tex="ceil"))

    def vid(x, y):
        for i, v in enumerate(sm.verts):
            if v.x == x and v.y == y:
                return i
        sm.verts.append(Vertex(float(x), float(y)))
        return len(sm.verts) - 1

    def one(x1, y1, x2, y2, mid="wall"):
        side = len(sm.sidedefs)
        sm.sidedefs.append(SideDef(sector=0, mid=mid))
        sm.linedefs.append(LineDef(vid(x1, y1), vid(x2, y2), front=side))
        return len(sm.linedefs) - 1

    one(0, 0, 1000, 0, "far_c")
    one(1000, 0, 1000, 500, "far_c")
    one(1000, 500, 0, 500, "far_c")
    one(0, 500, 0, 0, "far_c")
    src = one(200, 300, 400, 300, "wall")
    dst = one(600, 100, 800, 100, "far")
    sm.linedefs[src].special = 8
    sm.linedefs[src].tag = dst
    sm.linedefs[dst].special = 8
    sm.linedefs[dst].tag = src
    sm.things = [Thing(300.0, 360.0, "player1")]
    sm.invalidate()
    return sm


def _init_gfx():
    pygame.init()
    from engine import game_state as gs

    gs.screen = pygame.display.set_mode((1000, 700))
    gs.textures = {
        "wall": _tex(PORTAL_TEX),
        "portal_a": _tex(PORTAL_TEX),
        "portal_b": _tex(PORTAL_TEX),
        "far": _tex(FAR_WALL),
        "far_b": _tex(FAR_WALL),
        "far_c": _tex(FAR_C),
        "far_d": _tex((255, 0, 255)),
    }
    gs.flats = {
        "floor": _tex(FLOOR), "ceil": _tex(CEIL),
        "floor_b": _tex((0, 200, 255)), "ceil_b": _tex((200, 0, 255)),
    }
    return gs


def test_model():
    sm = _portal_map()
    assert sm.validate() == [], sm.validate()
    pairs = sm.portal_pairs()
    assert pairs == {1: 4, 4: 1}, pairs

    # Crossing from inside A toward the wall puts the actor inside B, facing
    # away from the destination wall.  A virtual camera goes BEHIND it instead,
    # which is exactly the view seen through the source window.
    p = sm.portal_transform(1, 300.0, 160.0, 0.0, False, pairs)
    assert p is not None and p[0] > 600 and abs(p[1] - 160.0) < 1e-6, p
    assert abs(p[2] - 0.0) < 1e-6, p
    v = sm.portal_transform(1, 300.0, 160.0, 0.0, True, pairs)
    assert v is not None and v[0] < 600 and abs(v[2]) < 1e-6, v

    # Half a link is data corruption, not a degraded portal: validation names
    # it and the runtime must not teleport through it.
    broken = _portal_map()
    broken.linedefs[4].tag = 0
    errs = broken.validate()
    assert errs and any("portal" in e for e in errs), errs
    assert broken.portal_pairs() == {}, broken.portal_pairs()
    print("model: symmetric pairs, view transform, half-link rejection OK")


def test_editor():
    from client.sector_editor import SectorEditor

    sm = _portal_map()
    for ld in sm.linedefs:
        ld.special, ld.tag = 0, 0
    ed = SectorEditor(sm)
    assert ed.link_portal(1, 4) == []
    assert ed.portal_partner(1) == 4 and ed.portal_partner(4) == 1
    assert ed.line_wall_kind(1) == "portal"
    assert len(ed._history) == 1, "link must be one undo step"
    ed.undo()
    assert ed.portal_partner(1) is None and ed.portal_partner(4) is None
    ed.redo()
    assert ed.portal_partner(1) == 4
    # Re-linking an endpoint must clear the old partner in the SAME step.
    assert ed.link_portal(1, 2) == []
    assert ed.portal_partner(4) is None and ed.portal_partner(2) == 1
    ed.undo()
    assert ed.portal_partner(4) == 1 and ed.portal_partner(2) is None
    assert ed.unlink_portal(1)
    assert ed.portal_partner(1) is None and ed.portal_partner(4) is None
    print("editor: link/unlink/undo and stale partner cleanup OK")


def _world(sm):
    from server.game_world import GameWorld

    world = GameWorld(game_map=sm)
    eid = world.add_player(1, "P")
    return world, eid


def _move(world, eid, x, y, dx, *, dy=0.0, angle=0.0, dash=0, state=0,
          z=0.0):
    pos = world.entities.get_component(eid, Position)
    rot = world.entities.get_component(eid, Rotation)
    vel = world.entities.get_component(eid, Velocity)
    d = world.entities.get_component(eid, Dash)
    pl = world.entities.get_component(eid, Player)
    pos.x, pos.y, pos.z = x, y, z
    rot.angle = angle
    vel.dx, vel.dy = dx, dy
    d.ticks = dash
    pl.state = state
    world._apply_movement()
    return pos, rot, d, pl, vel


def test_server_crossing():
    world, eid = _world(_portal_map())
    # Ordinary walk: the trigger is one actor radius short of the wall, not
    # the wall plane itself (which can_move_px would never let the centre reach).
    pos, rot, _d, _pl, _v = _move(world, eid, 300.0, 160.0, 12.5)
    assert pos.x > 600 and abs(pos.y - 160.0) < 1e-6, (pos.x, pos.y)
    assert abs(rot.angle) < 1e-6, rot.angle

    # Dash: one tick is six sub-steps; the crossing must be caught in the
    # sub-step that reaches d = r, and the dash itself must not follow through.
    pos, rot, d, pl, _v = _move(
        world, eid, 280.0, 160.0, 75.0, dash=3, state=3)
    assert pos.x > 600, (pos.x, pos.y)
    assert d.ticks == 0, d.ticks
    assert pl.state == 0, pl.state

    # A portal may join floors far apart: target z comes from the destination
    # floor, never from the source z.
    high = _portal_map()
    high.sectors[_B].floor_h = 64
    w2, e2 = _world(high)
    pos, *_ = _move(w2, e2, 300.0, 160.0, 12.5, z=0.0)
    assert pos.z == 64.0, pos.z

    # Half a link: no portal at all, and the wall still stops the actor.
    broken = _portal_map()
    broken.linedefs[4].tag = 0
    w3, e3 = _world(broken)
    pos, *_ = _move(w3, e3, 300.0, 160.0, 12.5)
    assert pos.x < 320, pos.x
    print("server: walk/dash crossing, target z, dash reset, half-link OK")


def test_server_failed_landing_stops():
    """A refused landing must stop the actor on the small-step path too."""
    world, eid = _world(_portal_map())
    real = world._try_portal
    world._try_portal = lambda *_a, **_kw: False
    try:
        pos, *_ = _move(world, eid, 300.0, 160.0, 12.5)
    finally:
        world._try_portal = real
    assert abs(pos.x - 300.0) < 1e-6, pos.x
    print("server: refused landing stops instead of walking through OK")


def test_two_sided_model():
    sm = _two_sided_map()
    assert sm.validate() == [], sm.validate()
    pairs = sm.portal_pairs()
    assert pairs == {1: 8, 8: 1}, pairs
    assert sm.linedefs[1].back >= 0 and sm.linedefs[8].back >= 0

    # Front face -> front face of the partner (A -> C). Both lines have the
    # same winding, so the actor exits facing away from the new wall: a walk
    # east through line 1 becomes a walk west through line 8.
    p = sm.portal_transform(1, 300.0, 160.0, 0.0, False, pairs)
    assert p is not None and 300 <= p[0] <= 320 and abs(p[1] - 560.0) < 1e-6, p
    assert abs(abs(p[2]) - math.pi) < 1e-6, p
    # Back face -> back face (B -> D), again facing away from the threshold.
    q = sm.portal_transform(1, 340.0, 160.0, math.pi, False, pairs)
    assert q is not None and 320 <= q[0] <= 340 and abs(q[1] - 560.0) < 1e-6, q
    assert abs(q[2]) < 1e-6, q
    # Virtual camera mirrors the face: from A we look into C from D's side.
    v = sm.portal_transform(1, 300.0, 160.0, 0.0, True, pairs)
    assert v is not None and 320 <= v[0] <= 340 and abs(v[2] - math.pi) < 1e-6, v
    print("model: two-sided endpoints, face-preserving transform OK")


def test_two_sided_editor():
    from client.sector_editor import SectorEditor

    sm = _two_sided_map()
    for ld in sm.linedefs:
        ld.special, ld.tag = 0, 0
    ed = SectorEditor(sm)
    assert ed.line_two_sided(1) and ed.line_two_sided(8)
    assert ed.link_portal(1, 8) == [], "two-sided lines must be linkable"
    assert ed.portal_partner(1) == 8 and ed.portal_partner(8) == 1
    assert ed.line_wall_kind(1) == "portal"
    assert len(ed._history) == 1
    ed.undo()
    assert ed.portal_partner(1) is None
    ed.redo()
    assert ed.portal_partner(8) == 1
    assert ed.unlink_portal(8)
    assert ed.portal_partner(1) is None and ed.portal_partner(8) is None
    print("editor: two-sided link/unlink/undo OK")


def test_two_sided_server():
    world, eid = _world(_two_sided_map())
    # Front crossing lands in C, back crossing lands in D.
    pos, rot, *_ = _move(world, eid, 300.0, 160.0, 12.5)
    assert 300 < pos.x < 320 and abs(pos.y - 560.0) < 1e-6, (pos.x, pos.y)
    assert _angle_eq(rot.angle, math.pi), rot.angle
    pos, rot, *_ = _move(world, eid, 340.0, 160.0, -12.5, angle=math.pi)
    assert 320 < pos.x < 340 and abs(pos.y - 560.0) < 1e-6, (pos.x, pos.y)
    assert _angle_eq(rot.angle, 0.0), rot.angle

    # Swept back-face crossing catches the dash sub-step at d = -r.
    pos, _rot, d, pl, *_ = _move(
        world, eid, 360.0, 160.0, -75.0, angle=math.pi, dash=3, state=3)
    assert pos.x > 320, (pos.x, pos.y)
    assert d.ticks == 0 and pl.state == 0

    # A two-sided link may join floors far apart; z comes from the target face.
    high = _two_sided_map()
    high.sectors[3].floor_h = 64
    w2, e2 = _world(high)
    pos, *_ = _move(w2, e2, 340.0, 160.0, -12.5, angle=math.pi)
    assert pos.z == 64.0, pos.z
    print("server: two-sided front/back crossing, dash, target z OK")


def _render(sm, px=160.0, py=160.0, hook=None, pa=0.0):
    from engine import sector_render
    from engine.sector_render import SectorScene
    from engine import game_state as gs

    scene = SectorScene(sm)
    if hook is not None:
        hook(scene)
    gs.sec_scene = scene
    gs.sector_mode = True
    gs.render_scale = 4
    gs.vs_scale = 2
    gs.view_dist = 900
    gs.flat_textured = False
    gs.px, gs.py, gs.pa = px, py, pa
    gs.player_z = None
    gs.vh720 = False
    return sector_render.render_scene(700, 0)


def test_window():
    gs = _init_gfx()
    from engine import portal_render, sector_render
    from engine.framebuffer import depth_col
    from engine.constants import W

    sm = _portal_map()
    real_composite = portal_render.composite
    real_up = sector_render._upscale
    calls = []

    def spy_composite(*a, **kw):
        calls.append("portal")
        return real_composite(*a, **kw)

    def spy_up(*a, **kw):
        calls.append("up")
        return real_up(*a, **kw)

    portal_render.composite = spy_composite
    sector_render._upscale = spy_up
    try:
        # With no portal link the source wall is plain red.
        plain = _portal_map()
        plain.linedefs[1].special = 0
        plain.linedefs[4].special = 0
        _render(plain)
        assert _red(gs.screen.get_at((500, 350))), \
            gs.screen.get_at((500, 350))
        calls.clear()

        z_b = _render(sm)
        assert calls == ["portal", "up"], calls
        assert not _red(gs.screen.get_at((500, 350))), \
            gs.screen.get_at((500, 350))
        # The visible wall still owns the column: distant scenery seen through
        # the window must not pull the sprite z-buffer forward.
        depth = depth_col(z_b, 500, W)
        assert depth >= 0 and 100 < z_b[depth] < 200, z_b[depth]
    finally:
        portal_render.composite = real_composite
        sector_render._upscale = real_up

    # Mutation: without the ignore-line rule the destination threshold itself
    # is painted into the window, so the view is red again.
    real_bands = sector_render._seg_wall_bands

    def no_ignore(bands, scene, tree, si, px, py, pa, F, hc, iw, ih, eye,
                  view, clip_top=None, clip_bot=None, flat_spans=None,
                  view_buf=None, solid_depth=None, clip_hist=None,
                  portal_spans=None, ignore_lines=None, clip_half=None):
        return real_bands(bands, scene, tree, si, px, py, pa, F, hc, iw, ih,
                          eye, view, clip_top, clip_bot, flat_spans, view_buf,
                          solid_depth, clip_hist, portal_spans, None, None)

    sector_render._seg_wall_bands = no_ignore
    try:
        _render(sm)
        assert _red(gs.screen.get_at((500, 350))), \
            gs.screen.get_at((500, 350))
    finally:
        sector_render._seg_wall_bands = real_bands
    print("render: paired room in wall band, one upscale, source depth OK")


def test_same_room_window_hides_source_wall():
    gs = _init_gfx()
    from engine import sector_render

    sm = _same_room_portal_map()
    assert sm.validate() == [], sm.validate()
    assert sm.portal_pairs() == {4: 5, 5: 4}, sm.portal_pairs()

    sees = []
    real = sector_render.bsp_clipped_frame

    def spy(*a, **kw):
        if kw.get("upscale") is False:
            sees.append(set(kw.get("ignore_lines") or ()))
        return real(*a, **kw)

    sector_render.bsp_clipped_frame = spy
    try:
        _render(sm, px=300.0, py=360.0, pa=-math.pi / 2.0)
    finally:
        sector_render.bsp_clipped_frame = real
    assert sees and any({4, 5} <= ignored for ignored in sees), sees
    assert not _red(gs.screen.get_at((500, 350))), gs.screen.get_at((500, 350))
    print("render: same-room portal hides source wall in window OK")


def test_two_sided_window():
    gs = _init_gfx()
    from engine.framebuffer import depth_col
    from engine.constants import W

    # Without the link, an equal-height two-sided edge is just an opening and
    # B's yellow far wall is visible directly.
    plain = _two_sided_map()
    plain.linedefs[1].special = 0
    plain.linedefs[8].special = 0
    _render(plain, px=160.0, py=160.0)
    assert _yellow(gs.screen.get_at((500, 350))), gs.screen.get_at((500, 350))

    # Linked: the opening becomes a window into C, whose far wall is cyan.
    z_b = _render(_two_sided_map(), px=160.0, py=160.0)
    assert _cyan(gs.screen.get_at((500, 350))), gs.screen.get_at((500, 350))
    depth = depth_col(z_b, 500, W)
    assert depth >= 0 and 100 < z_b[depth] < 200, z_b[depth]
    # The reverse face is a window too: standing in B you can see where the
    # doorway leads before stepping through. Face preservation sends the back
    # face to D (magenta), while A above sees C (cyan). A one-way source
    # deliberately loses this view on its inactive face (see test_one_way).
    _render(_two_sided_map(), px=400.0, py=160.0, pa=math.pi)
    assert _magenta(gs.screen.get_at((500, 350))), gs.screen.get_at((500, 350))

    # Mutation: a two-sided portal that is not treated as a window degrades to
    # the plain opening above — the test would pass with the feature disabled.
    _render(_two_sided_map(), hook=lambda sc: sc.portal_lines.clear())
    assert _yellow(gs.screen.get_at((500, 350))), gs.screen.get_at((500, 350))
    print("render: two-sided edge is a window, source depth kept OK")


def test_two_sided_winding():
    """Reversed ``v1 -> v2`` must not flip the walker into the other room."""
    gs = _init_gfx()
    sm = _two_sided_map(reverse_dest=True)
    assert sm.validate() == [], sm.validate()
    pairs = sm.portal_pairs()
    assert sm.linedefs[8].back >= 0
    assert sm.sidedefs[sm.linedefs[8].front].sector == 3, "reversed winding"

    p = sm.portal_transform(1, 300.0, 160.0, 0.0, False, pairs)
    assert p is not None and p[0] < 320.0 and abs(p[1] - 560.0) < 1e-6, p
    assert _angle_eq(p[2], math.pi), p
    v = sm.portal_transform(1, 300.0, 160.0, 0.0, True, pairs)
    assert v is not None and v[0] > 320.0 and _angle_eq(v[2], math.pi), v

    world, eid = _world(sm)
    pos, rot, *_ = _move(world, eid, 300.0, 160.0, 12.5)
    assert pos.x < 320.0 and abs(pos.y - 560.0) < 1e-6, (pos.x, pos.y)
    assert _angle_eq(rot.angle, math.pi), rot.angle

    _render(sm)
    assert _cyan(gs.screen.get_at((500, 350))), gs.screen.get_at((500, 350))
    print("two-sided: reversed winding keeps side, view and crossing OK")


def test_two_sided_rotated():
    """A perpendicular doorway maps to its canonical side, not a mirror."""
    gs = _init_gfx()
    sm = _two_sided_map(rotated_dest=True)
    assert sm.validate() == [], sm.validate()
    pairs = sm.portal_pairs()

    p = sm.portal_transform(1, 300.0, 160.0, 0.0, False, pairs)
    assert p is not None and abs(p[0] - 960.0) < 1e-6, p
    assert 400.0 <= p[1] <= 420.0 and _angle_eq(p[2], math.pi / 2.0), p
    v = sm.portal_transform(1, 300.0, 160.0, 0.0, True, pairs)
    assert v is not None and v[1] <= 400.0, v

    world, eid = _world(sm)
    pos, rot, *_ = _move(world, eid, 300.0, 160.0, 12.5)
    assert abs(pos.x - 960.0) < 1e-6, (pos.x, pos.y)
    assert 400.0 < pos.y <= 420.0 and _angle_eq(rot.angle, math.pi / 2.0), \
        (pos.x, pos.y, rot.angle)

    _render(sm)
    assert _cyan(gs.screen.get_at((500, 350))), gs.screen.get_at((500, 350))
    print("two-sided: rotated doorway maps and renders without mirror OK")


def test_oblique_window():
    """A slanted view must show the destination room, not the camera's own."""
    gs = _init_gfx()
    from engine import sector_render

    sm = _two_sided_map()
    for li in (11, 12, 13):  # the virtual camera's own room (D)
        sm.sidedefs[sm.linedefs[li].front].mid = "far_d"
    px, py = 300.0, 100.0
    pa = math.atan2(160.0 - py, 320.0 - px)

    def leak():
        return any(_magenta(gs.screen.get_at((x, y)))
                   for y in range(0, 700, 2) for x in range(0, 1000, 2))

    _render(sm, px=px, py=py, pa=pa)
    assert not leak(), "virtual camera's own room leaked into the window"

    # Mutation: with the half-plane clip disabled the camera-side room is
    # painted between the camera and the doorway and floods the window.
    real = sector_render._clip_seg_to_half

    def no_clip(ax1, ay1, ax2, ay2, u_off, clip_half):
        return ax1, ay1, ax2, ay2, u_off, True

    sector_render._clip_seg_to_half = no_clip
    try:
        _render(sm, px=px, py=py, pa=pa)
    finally:
        sector_render._clip_seg_to_half = real
    assert leak(), "test would pass with the clip disabled"
    print("render: oblique portal clips the virtual camera's room OK")


def test_unequal_portal_scale():
    """Different doorway widths are a similarity, not a stretched tangent."""
    sm = _two_sided_map(dest_len=160)
    assert sm.validate() == [], sm.validate()
    pairs = sm.portal_pairs()

    p = sm.portal_transform(1, 300.0, 160.0, 0.0, False, pairs)
    assert p is not None and abs(p[0] - 310.0) < 1e-6 \
        and abs(p[1] - 480.0) < 1e-6, p
    v = sm.portal_transform(1, 300.0, 160.0, 0.0, True, pairs)
    assert v is not None and abs(v[0] - 330.0) < 1e-6 \
        and abs(v[1] - 480.0) < 1e-6, v

    world, eid = _world(sm)
    pos, rot, *_ = _move(world, eid, 300.0, 160.0, 12.5)
    assert abs(pos.x - 311.5) < 1e-6 and abs(pos.y - 480.0) < 1e-6, \
        (pos.x, pos.y)
    assert _angle_eq(rot.angle, math.pi), rot.angle
    print("model/server: unequal portal lengths scale perspective OK")


def test_one_sided_short_destination():
    """A shorter one-sided doorway must land OUTSIDE its blocking line.

    The transform scales the crossing distance by len(dst)/len(src). With a
    one-sided destination that can put the actor inside the radius exclusion
    around the destination wall, so can_move_px() refuses the crossing and the
    player sees an impassable brick wall. The landing must be pushed to a full
    radius plus margin; two-sided openings stay passable and keep the scaled
    landing unchanged.
    """
    sm = _portal_map()
    # Line 4 was (600,320)->(600,0): shorten it to 160 while keeping line 1
    # at 320. Both endpoints remain one-sided, so line_blocks(4) is True.
    sm.verts[4].y = 160.0
    sm.invalidate()
    assert sm.validate() == [], sm.validate()
    pairs = sm.portal_pairs()
    assert pairs == {1: 4, 4: 1}, pairs
    assert sm.line_blocks(4)

    world, eid = _world(sm)
    pos, _rot, *_ = _move(world, eid, 300.0, 160.0, 12.5)
    assert pos.x > 600.0, (pos.x, pos.y)
    frame4 = sm._line_frame(4, sm.linedefs, sm.verts)
    dist = ((pos.x - frame4[0]) * frame4[4]
            + (pos.y - frame4[1]) * frame4[5])
    assert dist >= 16.5 - 1e-6, (pos.x, pos.y, dist)
    # Mutation guard: without the push the old landing fails can_move_px.
    assert not world.can_move_px(608.5, 80.0, 16.0)
    print("server: shorter one-sided destination clears blocking line OK")


def test_forced_exit_falls_back_when_void():
    """A forced exit into the void must not turn the portal into a wall.

    The editor lets the author put the exit chip on any line. On a one-sided
    portal the BACK side is outside the only room the line owns, so honouring
    the chip would land the walker in `find_sector_at() == -1` and refuse the
    crossing. The legacy face is still usable, so both the walker and the
    virtual camera must silently use it.
    """
    sm = _portal_map()
    sm.linedefs[1].portal_exit_side = PORTAL_EXIT_BACK
    assert sm.validate() == [], sm.validate()
    pairs = sm.portal_pairs()
    p = sm.portal_transform(1, 300.0, 160.0, 0.0, False, pairs)
    assert p is not None and p[0] > 600.0 and abs(p[1] - 160.0) < 1e-6, p
    assert _angle_eq(p[2], 0.0), p
    # Mutation guard: the raw forced landing really is outside the room.
    assert sm.find_sector_at(584.0, 160.0) == -1

    world, eid = _world(sm)
    pos, rot, *_ = _move(world, eid, 300.0, 160.0, 12.5)
    assert pos.x > 600.0 and abs(pos.y - 160.0) < 1e-6, (pos.x, pos.y)
    assert _angle_eq(rot.angle, 0.0), rot.angle
    print("model/server: forced exit into void falls back to the legacy face OK")


def test_one_way():
    """The flag marks the endpoint that STAYS a source: A -> B, never B -> A."""
    gs = _init_gfx()

    sm = _portal_map()
    sm.linedefs[1].portal_one_way = True
    assert sm.validate() == [], sm.validate()
    assert sm.linedefs[1].flags & PORTAL_FLAG_ONE_WAY
    pairs = sm.portal_pairs()
    assert pairs == {1: 4}, pairs
    p = sm.portal_transform(1, 300.0, 160.0, 0.0, False, pairs)
    assert p is not None and p[0] > 600.0 and abs(p[1] - 160.0) < 1e-6, p
    assert sm.portal_transform(4, 620.0, 160.0, math.pi, False, pairs) is None
    # Both endpoints flagged (or neither) is still the legacy bidirectional
    # pair — the flag is not a "remove this endpoint" switch.
    sm.linedefs[4].portal_one_way = True
    assert sm.portal_pairs() == {1: 4, 4: 1}, sm.portal_pairs()

    # A two-sided source is active only from its FRONT face. From the other
    # room the same edge is a plain doorway: no teleport and no portal window.
    sm = _two_sided_map()
    sm.linedefs[1].portal_one_way = True
    assert sm.portal_pairs() == {1: 8}, sm.portal_pairs()
    world, eid = _world(sm)
    pos, _rot, *_ = _move(world, eid, 300.0, 160.0, 12.5)
    assert abs(pos.y - 560.0) < 1e-6, (pos.x, pos.y)
    world, eid = _world(sm)
    pos, rot, *_ = _move(world, eid, 330.0, 160.0, -25.0, angle=math.pi)
    assert 300.0 < pos.x < 320.0 and abs(pos.y - 160.0) < 1e-6, (pos.x, pos.y)
    assert _angle_eq(rot.angle, math.pi), rot.angle

    _render(sm, px=160.0, py=160.0)
    assert _cyan(gs.screen.get_at((500, 350))), gs.screen.get_at((500, 350))
    _render(sm, px=400.0, py=160.0, pa=math.pi)
    color = gs.screen.get_at((500, 350))
    assert _red(color) and not _cyan(color) and not _magenta(color), color
    print("one-way: source-only pair, front face, no reverse window OK")


def test_exit_side():
    """FRONT/BACK are the destination's sidedefs, not its vertex winding."""
    sm = _two_sided_map()
    pairs = sm.portal_pairs()
    legacy = sm.portal_transform(1, 300.0, 160.0, 0.0, False, pairs)
    assert legacy is not None and 300.0 <= legacy[0] <= 320.0, legacy
    assert _angle_eq(legacy[2], math.pi), legacy

    sm.linedefs[1].portal_exit_side = PORTAL_EXIT_BACK
    assert sm.validate() == [], sm.validate()
    assert sm.linedefs[1].flags & PORTAL_EXIT_BACK_FLAG
    p = sm.portal_transform(1, 300.0, 160.0, 0.0, False, pairs)
    assert p is not None and abs(p[0] - 340.0) < 1e-6 \
        and abs(p[1] - 560.0) < 1e-6, p
    assert _angle_eq(p[2], 0.0), p
    v = sm.portal_transform(1, 300.0, 160.0, 0.0, True, pairs)
    assert v is not None and abs(v[0] - 300.0) < 1e-6, v
    world, eid = _world(sm)
    pos, rot, *_ = _move(world, eid, 300.0, 160.0, 12.5)
    assert abs(pos.x - 336.5) < 1e-6 and abs(pos.y - 560.0) < 1e-6, \
        (pos.x, pos.y)
    assert _angle_eq(rot.angle, 0.0), rot.angle

    sm.linedefs[1].portal_exit_side = PORTAL_EXIT_FRONT
    assert sm.linedefs[1].flags & PORTAL_EXIT_FRONT_FLAG
    assert not sm.linedefs[1].flags & PORTAL_EXIT_BACK_FLAG
    p = sm.portal_transform(1, 300.0, 160.0, 0.0, False, pairs)
    assert p is not None and 300.0 <= p[0] <= 320.0 \
        and _angle_eq(p[2], math.pi), p

    # Reversed v1->v2 swaps which room owns the partner's front side. The exit
    # follows sidedefs, so FRONT lands east here rather than mirroring the old
    # frame.
    rev = _two_sided_map(reverse_dest=True)
    rev.linedefs[1].portal_exit_side = PORTAL_EXIT_FRONT
    p = rev.portal_transform(1, 300.0, 160.0, 0.0, False, rev.portal_pairs())
    assert p is not None and p[0] > 320.0 and _angle_eq(p[2], 0.0), p
    rev.linedefs[1].portal_exit_side = PORTAL_EXIT_BACK
    p = rev.portal_transform(1, 300.0, 160.0, 0.0, False, rev.portal_pairs())
    assert p is not None and p[0] < 320.0 and _angle_eq(p[2], math.pi), p

    # Settings are free-form per line: a raw map with both side bits and a
    # forced side aimed at a one-sided partner is valid data, not a corruption.
    # FRONT wins deterministically when both bits are present.
    free = _two_sided_map()
    free.linedefs[1].flags |= PORTAL_EXIT_FRONT_FLAG | PORTAL_EXIT_BACK_FLAG
    assert free.validate() == [], free.validate()
    assert free.linedefs[1].portal_exit_side == PORTAL_EXIT_FRONT
    free = _portal_map()                       # partner is one-sided
    free.linedefs[1].portal_exit_side = PORTAL_EXIT_BACK
    assert free.validate() == [], free.validate()
    print("exit-side: forced front/back, winding, landing, free settings OK")


def test_portal_flags_editor():
    from client.sector_editor import SectorEditor

    sm = _portal_map()
    ed = SectorEditor(sm)
    assert not ed.set_portal_one_way(1, False)
    assert ed.set_portal_one_way(1, True)
    assert ed.set_portal_exit_side(1, PORTAL_EXIT_FRONT)
    assert len(ed._history) == 2, len(ed._history)
    assert ed.portal_partner(1) == 4
    assert sm.linedefs[1].portal_one_way \
        and sm.linedefs[1].portal_exit_side == PORTAL_EXIT_FRONT
    ed.undo()
    assert sm.linedefs[1].portal_one_way \
        and sm.linedefs[1].portal_exit_side == PORTAL_EXIT_AUTO
    ed.undo()
    assert not sm.linedefs[1].portal_one_way
    ed.redo()
    ed.redo()
    assert sm.linedefs[1].portal_one_way \
        and sm.linedefs[1].portal_exit_side == PORTAL_EXIT_FRONT
    assert not ed.set_portal_exit_side(1, PORTAL_EXIT_FRONT)
    assert not ed.set_portal_exit_side(1, 99)
    # A one-sided partner no longer blocks a forced back exit: the settings
    # belong to this line and are applied as authored when it is crossed.
    assert ed.set_portal_exit_side(1, PORTAL_EXIT_BACK)
    assert sm.linedefs[1].portal_exit_side == PORTAL_EXIT_BACK

    # Flags live on the LINE: unlinking removes only special/tag, so the next
    # partner inherits the author's explicit settings instead of silent ones.
    sm.linedefs[4].portal_one_way = True
    assert ed.unlink_portal(1)
    assert sm.linedefs[1].portal_one_way
    assert sm.linedefs[1].portal_exit_side == PORTAL_EXIT_BACK
    assert sm.linedefs[4].portal_one_way
    assert ed.portal_partner(1) is None

    # An ordinary unlinked line accepts both parameters, including one outside
    # any portal pair. They stay dormant until the line is linked.
    plain = _portal_map()
    for li in (1, 2, 4):
        plain.linedefs[li].special = 0
        plain.linedefs[li].tag = 0
    ed = SectorEditor(plain)
    assert ed.portal_partner(2) is None
    assert ed.set_portal_one_way(2, True)
    assert ed.set_portal_exit_side(2, PORTAL_EXIT_BACK)
    assert ed.set_portal_exit_side(1, PORTAL_EXIT_FRONT)
    assert not ed.set_portal_one_way(999, True)
    assert not ed.set_portal_exit_side(999, PORTAL_EXIT_FRONT)
    assert plain.linedefs[2].portal_one_way
    assert plain.linedefs[2].portal_exit_side == PORTAL_EXIT_BACK
    assert plain.portal_pairs() == {}, plain.portal_pairs()
    ed.undo()
    assert plain.linedefs[1].portal_exit_side == PORTAL_EXIT_AUTO
    print("editor: portal flags are per-line, free, undoable and survive unlink OK")


def test_portal_flags_persistence():
    from shared import text_map
    from shared.text_map import TextMapError

    sm = _portal_map()
    for sec in sm.sectors:                    # names the text format knows
        sec.floor_tex = "floor"
        sec.ceil_tex = "ceiling"
    for sd in sm.sidedefs:
        sd.mid = "wall"
    sm.linedefs[1].portal_one_way = True
    sm.linedefs[1].portal_exit_side = PORTAL_EXIT_FRONT

    text = text_map.render(sm)
    assert "однонаправленный" in text and "выход перед" in text, text
    again = text_map.parse(text)
    assert again.validate() == [], again.validate()
    assert again.portal_pairs() == {1: 7}, again.portal_pairs()
    ld = again.linedefs[1]
    assert ld.portal_one_way and ld.portal_exit_side == PORTAL_EXIT_FRONT
    assert text_map.render(again) == text, "canonical text must stay stable"
    for bad in (text.replace("выход перед", "выход боком"),
                text.replace("выход перед", "выход side")):
        try:
            text_map.parse(bad)
        except TextMapError:
            pass
        else:
            raise AssertionError("invalid portal parameters were accepted")

    mt = type(sm).from_mt1(sm.to_mt1())
    assert mt.validate() == [], mt.validate()
    assert mt.linedefs[1].portal_one_way \
        and mt.linedefs[1].portal_exit_side == PORTAL_EXIT_FRONT
    assert mt.portal_pairs() == {1: 4}, mt.portal_pairs()

    # The same flags live on an ordinary wall with no portal trigger/tag and
    # survive both formats; .mts no longer demands a teleport for the tokens.
    plain = _portal_map()
    for sec in plain.sectors:
        sec.floor_tex = "floor"
        sec.ceil_tex = "ceiling"
    for sd in plain.sidedefs:
        sd.mid = "wall"
    for li in (1, 2, 4):
        plain.linedefs[li].special = 0
        plain.linedefs[li].tag = 0
    plain.linedefs[2].portal_one_way = True
    plain.linedefs[2].portal_exit_side = PORTAL_EXIT_BACK
    text = text_map.render(plain)
    assert "однонаправленный" in text and "выход зад" in text, text
    again = text_map.parse(text)
    assert again.linedefs[2].portal_one_way
    assert again.linedefs[2].portal_exit_side == PORTAL_EXIT_BACK
    assert again.validate() == [], again.validate()
    mt = type(plain).from_mt1(plain.to_mt1())
    assert mt.linedefs[2].portal_one_way
    assert mt.linedefs[2].portal_exit_side == PORTAL_EXIT_BACK
    print("persistence: .mts/.mt1 keep per-line portal flags with no link OK")


def main() -> None:
    test_model()
    test_editor()
    test_server_crossing()
    test_server_failed_landing_stops()
    test_window()
    test_same_room_window_hides_source_wall()
    test_two_sided_model()
    test_two_sided_editor()
    test_two_sided_server()
    test_two_sided_window()
    test_two_sided_winding()
    test_two_sided_rotated()
    test_oblique_window()
    test_unequal_portal_scale()
    test_one_sided_short_destination()
    test_forced_exit_falls_back_when_void()
    test_one_way()
    test_exit_side()
    test_portal_flags_editor()
    test_portal_flags_persistence()
    print("smoke_portal_lines: OK")


if __name__ == "__main__":
    main()
