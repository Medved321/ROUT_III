"""Smoke: monsters stand on their own floor height (snapshot -> interpolation
-> bridge -> projection -> draw_enemy_sprite).

Regression: ``NetworkClient._blend_state`` used to rebuild interpolated
enemies/players/bullets without their ``z`` key, and the bridge/renderer
defaulted a missing ``z`` to absolute ``0``.  On any sector whose floor was
not 0 (a step, a pit, a floating slab) the monster dropped to world height 0
on every frame between 20 Hz snapshots and snapped back on snapshot frames.
"""
from __future__ import annotations

import math
import os
import sys

os.environ["SDL_VIDEODRIVER"] = "dummy"
os.environ["SDL_AUDIODRIVER"] = "dummy"
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import pygame  # noqa: E402

from engine import game_state as gs  # noqa: E402
from shared.sector_map import (  # noqa: E402
    LineDef, Sector, SectorMap, SideDef, Thing, Vertex,
)


def _vertex(sm, x, y):
    for i, v in enumerate(sm.verts):
        if v.x == x and v.y == y:
            return i
    sm.verts.append(Vertex(float(x), float(y)))
    return len(sm.verts) - 1


def _line(sm, ax, ay, bx, by, front=-1, back=-1):
    f = -1
    if front >= 0:
        f = len(sm.sidedefs)
        sm.sidedefs.append(SideDef(sector=front))
    b = -1
    if back >= 0:
        b = len(sm.sidedefs)
        sm.sidedefs.append(SideDef(sector=back))
    sm.linedefs.append(LineDef(_vertex(sm, ax, ay), _vertex(sm, bx, by),
                               front=f, back=b))


def _room(floor_h=48, ceil_h=256):
    sm = SectorMap()
    sm.sectors.append(Sector(floor_h=floor_h, ceil_h=ceil_h, light=160))
    for (x1, y1), (x2, y2) in zip(
            ((0, 0), (512, 0), (512, 512), (0, 512)),
            ((512, 0), (512, 512), (0, 512), (0, 0))):
        _line(sm, x1, y1, x2, y2, front=0)
    sm.things.append(Thing(64, 256, type="player1"))
    sm.invalidate()
    assert sm.validate() == [], sm.validate()
    return sm


def _state(z):
    """Nine-element WORLD_STATE tuple with one enemy, one remote player, one bullet."""
    return (
        100,
        [{"id": 2, "x": 400.0, "y": 256.0, "angle": 0.0, "z": z,
          "health": 100, "state": 0, "name": "P2", "wpn": 1, "ammo": {}}],
        [{"id": 10, "x": 320.0, "y": 256.0, "z": z, "angle": math.pi,
          "type": 1, "hp": 50, "state": 0}],
        [{"x": 280.0, "y": 256.0, "z": z, "col": (255, 0, 0),
          "from_player": 0}],
        [], "pve", [], [], [],
    )


def test_interpolation_keeps_z():
    from client.network_client import NetworkClient
    from shared.protocol import decode_world_state, encode_world_state

    # The wire itself carries the enemy's support height.
    enc = encode_world_state(100, _state(48)[1], _state(48)[2],
                             _state(48)[3], [], "pve", [], [], [], {})
    dec = decode_world_state(enc)
    assert dec[2][0]["z"] == 48.0, dec[2][0]

    nc = NetworkClient()
    nc.player_id = 1
    nc.snapshots = [(0.0, _state(0.0)), (0.05, _state(48.0))]
    st = nc.interpolated_state(0.025 + 1.0 / nc.tick_rate)
    # t = 0.5 -> halfway up the step, for every interpolated entity kind.
    assert abs(st[1][0]["z"] - 24.0) < 1e-6, st[1][0]
    assert abs(st[2][0]["z"] - 24.0) < 1e-6, st[2][0]
    assert abs(st[3][0]["z"] - 24.0) < 1e-6, st[3][0]

    # Absent z stays unknown (None), never silently pinned to 0.
    no_z = _state(0.0)
    for entity in no_z[1] + no_z[2] + no_z[3]:
        entity.pop("z")
    nc.snapshots = [(0.0, no_z), (0.05, no_z)]
    st = nc.interpolated_state(0.025 + 1.0 / nc.tick_rate)
    assert st[1][0]["z"] is None, st[1][0]
    assert st[2][0]["z"] is None, st[2][0]
    assert st[3][0]["z"] is None, st[3][0]
    print("  interpolation preserves z  OK")


def test_bridge_carries_enemy_z():
    from client.bridge import RenderBridge
    from client.enemy_models import ENEMY_SURFACES

    pygame.init()
    gs.screen = pygame.display.set_mode((1000, 700))
    gs.sprite_provider = None
    gs.enemy_surface_provider = ENEMY_SURFACES
    br = RenderBridge(gs.screen)
    player = {"hp": 100, "wpn": 1}
    st = _state(48.0)
    br.update(64.0, 256.0, 0.0, 100, st[1], st[2], st[3], [], 1,
              {}, 0, "pve", [], [], 0, 60.0, player_z=48.0)
    assert gs.enemies[0]["z"] == 48.0, gs.enemies[0]
    assert gs.players[0]["z"] == 48.0, gs.players[0]
    assert gs.bul[0]["z"] == 48.0, gs.bul[0]
    assert gs.player_z == 48.0

    br.update(64.0, 256.0, 0.0, 100, st[1], [], [], [], 1,
              {}, 0, "pve", [], [], 0, 60.0, player_z=48.0)
    assert gs.enemies == [] and gs.bul == []
    print("  bridge carries enemy z  OK")


def test_enemy_drawn_at_own_floor():
    """Render loop projects the monster from its z; absent z uses sector floor."""
    from engine import rendering, sector_render
    from engine.sector_render import SectorScene

    pygame.init()
    gs.screen = pygame.display.set_mode((1000, 700))
    gs.textures = {}
    gs.flats = {}
    gs.font = pygame.font.Font(None, 28)
    gs.sm_font = pygame.font.Font(None, 20)
    gs.bots = []
    gs.corpses = []
    gs.items = []
    gs.bul = []
    gs.proj = []
    gs.portals = []
    gs.barrels = []
    gs.players = []
    gs.w_tmr = 0
    gs.fire_flag = False
    gs.viewmap = None
    gs.pitch = 0.0
    gs.vh720 = False
    gs.render_scale = 4
    gs.vs_scale = 2
    gs.view_dist = 900
    gs.flat_textured = True
    gs.sector_mode = True
    gs.px, gs.py, gs.pa = 64.0, 256.0, 0.0

    sm = _room(floor_h=48)
    gs.sec_scene = SectorScene(sm)
    assert gs.sec_scene.floor_at(320, 256) == 48
    gs.player_z = 48.0

    enemy = {"id": 10, "x": 320.0, "y": 256.0, "a": True, "dying": 0,
             "hp": 50, "t": "imp", "pa": math.pi, "state": 0}
    seen = []
    real = rendering.draw_enemy_sprite

    def spy(e, sx, sh, curr_t, **kw):
        seen.append((e.get("z"), kw.get("ground_y"), sh))
        return real(e, sx, sh, curr_t, **kw)

    results = {}
    rendering.draw_enemy_sprite = spy
    try:
        for z in (48.0, 0.0, None):
            seen.clear()
            gs.enemies = [dict(enemy, z=z)]
            rendering.render(700, 0)
            assert len(seen) == 1, (z, seen)
            results[z] = seen[0][1]
    finally:
        rendering.draw_enemy_sprite = real
        gs.enemies = []

    g48, g0, gnone = results[48.0], results[0.0], results[None]
    # Analytic check: raising the monster's support by dz shifts its floor
    # line up by dz * FOCAL / perp.
    proj = sector_render.project_object(320.0, 256.0, 50, 700, 0, floor_z=48.0)
    assert proj is not None
    expected_shift = 48.0 * sector_render.FOCAL / proj[3]
    assert abs((g0 - g48) - expected_shift) < 2.0, (g0, g48, expected_shift)
    # Missing z resolves to the sector floor, never to world height 0.
    assert gnone == g48, (gnone, g48, g0)
    print("  enemy drawn at its own floor  OK")


if __name__ == "__main__":
    test_interpolation_keeps_z()
    test_bridge_carries_enemy_z()
    test_enemy_drawn_at_own_floor()
    print("smoke_enemy_floor_height OK")
