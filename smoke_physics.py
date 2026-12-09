"""Smoke: server jump + gravity (vertical physics).

The vertical model is deliberately small: the server integrates one scalar
height per actor and the client only displays it.

* walking owns ``z`` while grounded and keeps its ``support_at`` /
  ``STEP_HEIGHT`` rule (no falling off ledges, no climbing tall steps);
* a jump is a one-shot request (``INPUT_FLAG_JUMP``) that starts a hop; holding
  the key is not buffered, and a request that arrives mid-air is discarded;
* gravity integrates ``dz``, a ceiling (a slab underside included) stops the
  head, and the fall ends on the highest surface under the feet *before* the
  step, so a fast fall cannot tunnel through a platform;
* the airborne horizontal test is height-aware (walls and shut doors still
  block, a floor step does not), which is what makes a tall ledge jumpable.

Run: ``py -3.12 smoke_physics.py``.
"""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from shared.components import (  # noqa: E402
    DEFAULT_GRAVITY_PX_PER_SEC2, CollisionData, Gravity, JumpState, Position,
    Velocity,
)
from shared.protocol import (  # noqa: E402
    INPUT_FLAG_DASH, INPUT_FLAG_JUMP, INPUT_FLAG_USE, decode_player_input,
    decode_world_state, encode_player_input, encode_world_state,
)
from shared.sector_map import (  # noqa: E402
    ACTOR_HEIGHT, STEP_HEIGHT, LineDef, Sector, SectorMap, SideDef, Thing,
    Vertex,
)
from server.game_data import (  # noqa: E402
    GRAVITY_PX_PER_SEC2, JUMP_SPEED_PX_PER_SEC, MOVE_SPEED_PX,
    jump_cooldown_ticks,
)
from server.game_world import GameWorld  # noqa: E402


# ---------------------------------------------------------------------------
# Map builders (editor convention: the box interior is the BACK side)
# ---------------------------------------------------------------------------

def _vertex(sm, x, y):
    for i, v in enumerate(sm.verts):
        if v.x == x and v.y == y:
            return i
    sm.verts.append(Vertex(float(x), float(y)))
    return len(sm.verts) - 1


def _line(sm, ax, ay, bx, by, front=-1, back=-1, mid="-"):
    a, b = _vertex(sm, ax, ay), _vertex(sm, bx, by)
    f = -1
    if front >= 0:
        f = len(sm.sidedefs)
        sm.sidedefs.append(SideDef(sector=front, mid=mid))
    bk = -1
    if back >= 0:
        bk = len(sm.sidedefs)
        sm.sidedefs.append(SideDef(sector=back, mid=mid))
    sm.linedefs.append(LineDef(a, b, front=f, back=bk))
    return len(sm.linedefs) - 1


def _box(sm, x0, y0, x1, y1, front, back=-1, mid="-"):
    _line(sm, x0, y0, x1, y0, front, back, mid=mid)
    _line(sm, x1, y0, x1, y1, front, back, mid=mid)
    _line(sm, x1, y1, x0, y1, front, back, mid=mid)
    _line(sm, x0, y1, x0, y0, front, back, mid=mid)


def _room(ceil_h=256, w=1024, h=512):
    sm = SectorMap()
    sm.sectors.append(Sector(floor_h=0, ceil_h=ceil_h, light=255))
    _box(sm, 0, 0, w, h, 0, mid="wall")
    sm.things.append(Thing(256, 256))
    assert not sm.validate(), sm.validate()
    return sm


def _raised(step_h=48):
    """Room with a raised sector in the middle - a step taller than STEP_HEIGHT."""
    sm = SectorMap()
    sm.sectors.append(Sector(floor_h=0, ceil_h=160, light=255))
    sm.sectors.append(Sector(floor_h=step_h, ceil_h=160, light=255))
    _box(sm, 0, 0, 512, 512, 0, mid="wall")
    _box(sm, 192, 192, 320, 448, 0, 1, mid="lower")
    sm.things.append(Thing(256, 100))
    assert not sm.validate(), sm.validate()
    return sm


def _pit(depth=-64):
    """Room around a sunken sector - a drop taller than STEP_HEIGHT."""
    sm = SectorMap()
    sm.sectors.append(Sector(floor_h=0, ceil_h=128, light=255))
    sm.sectors.append(Sector(floor_h=depth, ceil_h=128, light=255))
    _box(sm, 0, 0, 512, 512, 0, mid="wall")
    _box(sm, 192, 192, 320, 448, 0, 1, mid="lower")
    sm.things.append(Thing(256, 100))
    assert not sm.validate(), sm.validate()
    return sm


def _slab(top=48, under=32):
    """Host room with a floating slab: walk under is blocked, jump onto works."""
    sm = SectorMap()
    sm.sectors.append(Sector(floor_h=0, ceil_h=256, light=255))
    sm.sectors.append(Sector(floor_h=top, ceil_h=under, light=255,
                             floating=True))
    _box(sm, 0, 0, 1024, 512, 0, mid="wall")
    _box(sm, 512, 128, 896, 384, 0, 1, mid="side")
    sm.things.append(Thing(470, 256))
    assert not sm.validate(), sm.validate()
    return sm


def _two_rooms():
    """Two flat rooms divided by one two-sided line (a door plane)."""
    sm = SectorMap()
    sm.sectors.append(Sector(floor_h=0, ceil_h=256, light=255))
    sm.sectors.append(Sector(floor_h=0, ceil_h=256, light=255))
    _line(sm, 0, 0, 512, 0, 0)
    _line(sm, 512, 512, 0, 512, 0)
    _line(sm, 0, 512, 0, 0, 0)
    _line(sm, 512, 0, 1024, 0, 1)
    _line(sm, 1024, 0, 1024, 512, 1)
    _line(sm, 1024, 512, 512, 512, 1)
    li = _line(sm, 512, 0, 512, 512, 0, 1, mid="door")
    sm.things.append(Thing(256, 256))
    assert not sm.validate(), sm.validate()
    return sm, li


# ---------------------------------------------------------------------------
# World helpers
# ---------------------------------------------------------------------------

def _world(sm, x=None, y=None):
    world = GameWorld(mode='pve', game_map=sm)
    eid = world.add_player(1, 'P')
    pos = world.entities.get_component(eid, Position)
    if x is not None:
        pos.x, pos.y = float(x), float(y)
        pos.z = world._ground_z(pos.x, pos.y)
        world._player_start[1] = (pos.x, pos.y)
    return world, eid


def _drive(world, eid, dx, dy, ticks, jump_at=None):
    """Run ``ticks`` ticks with fixed plane velocity; returns the apex height."""
    pos = world.entities.get_component(eid, Position)
    vel = world.entities.get_component(eid, Velocity)
    apex = pos.z
    for t in range(ticks):
        if jump_at is not None and t == jump_at:
            world.apply_jump_input(eid, True)
        vel.dx, vel.dy = dx, dy
        world.update()
        apex = max(apex, pos.z)
    return apex


def _col(world, eid):
    return world.entities.get_component(eid, CollisionData)


def _jump(world, eid):
    return world.entities.get_component(eid, JumpState)


def _run_until_landed(world, eid, limit=120):
    """Ticks from an airborne start to the first grounded tick."""
    for t in range(1, limit + 1):
        world.update()
        if _col(world, eid).grounded:
            return t
    raise AssertionError("the actor never landed")


# ---------------------------------------------------------------------------
# 1. Components and the wire
# ---------------------------------------------------------------------------

def test_components():
    g = Gravity()
    assert g.enabled is True
    assert g.strength == DEFAULT_GRAVITY_PX_PER_SEC2 == GRAVITY_PX_PER_SEC2
    col = CollisionData()
    assert col.grounded is True and col.ground_z == 0.0
    js = JumpState()
    assert js.can_jump is True and js.jump_cooldown_ticks == 0
    assert js.jump_request is False
    print("  components: gravity single-sourced, defaults grounded  OK")


def test_protocol():
    # The jump bit shares the existing flags byte with dash/use: no format
    # change, and no bit may alias another action.
    assert INPUT_FLAG_JUMP == 0x04
    assert INPUT_FLAG_JUMP & (INPUT_FLAG_DASH | INPUT_FLAG_USE) == 0
    raw = encode_player_input(1, -1, 0.5, True, 2, INPUT_FLAG_JUMP)
    mx, my, angle, shoot, wpn, flags = decode_player_input(raw)
    assert (mx, my, shoot, wpn) == (1, -1, True, 2)
    assert flags == INPUT_FLAG_JUMP and abs(angle - 0.5) < 1e-6

    # z already rides in the player record (int16 tail): the camera is fed by
    # the snapshot, so the jump needs no new packet.
    state = {
        "id": 1, "x": 10.0, "y": 20.0, "z": 48.0, "angle": 0.0,
        "health": 200, "state": 0, "name": "P",
    }
    tick, players, *_ = decode_world_state(encode_world_state(1, [state]))
    assert tick == 1 and len(players) == 1
    assert players[0]["z"] == 48, players[0]["z"]
    print("  protocol: jump bit in flags, z in the player record  OK")


# ---------------------------------------------------------------------------
# 2. Jump arc
# ---------------------------------------------------------------------------

def test_jump_in_place():
    world, eid = _world(_room())
    pos = world.entities.get_component(eid, Position)
    apex = _drive(world, eid, 0, 0, 60, jump_at=0)
    col = _col(world, eid)
    assert JUMP_SPEED_PX_PER_SEC**2 / (2 * GRAVITY_PX_PER_SEC2) * 0.7 < apex < 80, apex
    assert col.grounded and abs(pos.z) < 1e-6, (pos.z, col.grounded)
    # The hop is one jump, not a float: it comes back down in under a second.
    assert _jump(world, eid).can_jump is True
    print(f"  jump in place: apex {apex:.1f} px, lands on the floor  OK")


def test_hold_is_not_buffered():
    world, eid = _world(_room())
    pos = world.entities.get_component(eid, Position)
    col = _col(world, eid)
    world.apply_jump_input(eid, True)
    world.update()
    takeoffs = 1
    for _ in range(6):
        # A held key (or a duplicated packet) keeps asking; the request must be
        # consumed mid-air instead of waiting for the landing.
        world.apply_jump_input(eid, True)
        world.update()
        assert not _jump(world, eid).jump_request
    while not col.grounded:
        world.update()
    for _ in range(40):
        world.update()
        if col.grounded:
            continue
        takeoffs += 1
        break
    assert takeoffs == 1, f"{takeoffs} hops from one held press"
    assert abs(pos.z) < 1e-6
    print("  held request is discarded mid-air, no bunny-hop  OK")


def test_landing_recovery():
    world, eid = _world(_room())
    world.apply_jump_input(eid, True)
    world.update()
    _run_until_landed(world, eid)
    col = _col(world, eid)
    js = _jump(world, eid)
    cooldown = js.jump_cooldown_ticks
    assert col.grounded and cooldown > 0

    # A request on the landing tick is refused and consumed, not queued.
    world.apply_jump_input(eid, True)
    world.update()
    assert col.grounded, "the landing tick must not re-launch the actor"
    assert js.jump_cooldown_ticks == cooldown - 1

    # The countdown runs on grounded ticks only; it is a recovery, not a hop
    # timer that silently expires in mid-air.
    for _ in range(cooldown):
        world.apply_jump_input(eid, True)
        world.update()
        if not col.grounded:
            break
    assert not col.grounded, "the next hop must open after the recovery"
    print("  landing recovery: refused on touchdown, opens after 0.3 s  OK")


# ---------------------------------------------------------------------------
# 3. Ledge, pit, ceiling, slab
# ---------------------------------------------------------------------------

def test_tall_ledge():
    assert STEP_HEIGHT < 48
    world, eid = _world(_raised(48))
    pos = world.entities.get_component(eid, Position)
    _drive(world, eid, 0, 8, 60)
    assert pos.y < 192, f"walking climbed a 48 step (y={pos.y})"
    assert abs(pos.z) < 1e-6

    world, eid = _world(_raised(48))
    pos = world.entities.get_component(eid, Position)
    _drive(world, eid, 0, 8, 9)          # reach the ledge
    apex = _drive(world, eid, 0, 6, 40, jump_at=0)
    assert apex >= 48, apex
    assert pos.y > 192 and abs(pos.z - 48) < 1e-6, (pos.y, pos.z)
    assert _col(world, eid).grounded
    print(f"  48-unit ledge: walk is blocked, jump lands on top (apex {apex:.1f})  OK")


def test_jump_into_pit():
    world, eid = _world(_pit(-64), 256, 120)
    pos = world.entities.get_component(eid, Position)
    _drive(world, eid, 0, 8, 60)
    assert pos.y < 192, f"walking stepped down a 64 drop (y={pos.y})"

    world, eid = _world(_pit(-64), 256, 120)
    pos = world.entities.get_component(eid, Position)
    _drive(world, eid, 0, 8, 6)
    _drive(world, eid, 0, 7, 60, jump_at=0)
    assert abs(pos.z + 64) < 1e-6, pos.z
    assert _col(world, eid).grounded
    print("  -64 pit: walk is blocked, jump lands on the pit floor  OK")


def test_ceiling_bump():
    world, eid = _world(_room(ceil_h=96))
    apex = _drive(world, eid, 0, 0, 60, jump_at=0)
    assert apex <= 96 - ACTOR_HEIGHT + 1e-6, apex
    assert _col(world, eid).grounded
    print("  low ceiling: head stops at the underside, actor lands  OK")


def test_floating_slab():
    world, eid = _world(_slab(top=48, under=32), 470, 256)
    pos = world.entities.get_component(eid, Position)
    _drive(world, eid, 12.5, 0, 60)
    assert pos.x < 512, "walking entered the column with too little headroom"

    world, eid = _world(_slab(top=48, under=32), 470, 256)
    pos = world.entities.get_component(eid, Position)
    _drive(world, eid, 12.5, 0, 40, jump_at=0)
    assert abs(pos.z - 48) < 1e-6 and pos.x > 512, (pos.x, pos.z)
    assert _col(world, eid).grounded

    # And off again: walk to the border (grounded, so the 48-unit drop is a
    # blocked step), then hop over it.  The slab border is not a wall, so the
    # fall ends on the host floor below rather than being caught by the edge.
    _drive(world, eid, -12.5, 0, 60)
    assert abs(pos.z - 48) < 1e-6 and pos.x > 512, (pos.x, pos.z)
    _drive(world, eid, -12.5, 0, 40, jump_at=0)
    assert abs(pos.z) < 1e-6 and pos.x < 512, (pos.x, pos.z)
    print("  floating slab: jump onto the top, jump off to the host floor  OK")


# ---------------------------------------------------------------------------
# 4. Airborne passability and respawn
# ---------------------------------------------------------------------------

def test_airborne_doors():
    sm, door = _two_rooms()
    world, eid = _world(sm, 470, 256)
    # Height clears the room, so this is about doors alone.
    assert world.can_move_air_px(520, 256, 16, 60, ACTOR_HEIGHT) is True
    world._blocked_doors = frozenset({door})
    assert world.can_move_air_px(520, 256, 16, 60, ACTOR_HEIGHT) is False
    # The walking test obeys the same door set (one passability rule).
    assert world.can_move_px(520, 256, 16) is False
    world._blocked_doors = frozenset()
    assert world.can_move_air_px(520, 256, 16, 60, ACTOR_HEIGHT) is True
    print("  airborne passability honours shut doors  OK")


def test_respawn_resets_vertical():
    world, eid = _world(_room(), 300, 300)
    pos = world.entities.get_component(eid, Position)
    vel = world.entities.get_component(eid, Velocity)
    world.apply_jump_input(eid, True)
    world.update()
    world.update()
    assert not _col(world, eid).grounded and vel.dz != 0.0

    assert world.damage_player(eid, 10_000) is True
    world.respawn_player(1)
    assert abs(pos.x - 300) < 1e-6 and abs(pos.y - 300) < 1e-6
    assert abs(pos.z) < 1e-6
    col, js = _col(world, eid), _jump(world, eid)
    assert col.grounded and col.ground_z == 0.0
    assert vel.dz == 0.0 and vel.dx == 0.0 and vel.dy == 0.0
    assert js.jump_cooldown_ticks == 0 and js.jump_request is False
    # A death mid-hop must not respawn with the old vertical velocity.
    world.update()
    assert _col(world, eid).grounded and abs(pos.z) < 1e-6
    print("  respawn clears dz, grounded and the jump latch  OK")


def test_walking_unchanged():
    world, eid = _world(_room(), 256, 256)
    pos = world.entities.get_component(eid, Position)
    vel = world.entities.get_component(eid, Velocity)
    step = MOVE_SPEED_PX / world.tick_rate
    for _ in range(40):
        vel.dx, vel.dy = step, 0.0
        world.update()
        assert abs(pos.z) < 1e-6 and vel.dz == 0.0
        assert _col(world, eid).grounded
    assert pos.x > 256
    print("  grounded walking keeps z on its support, dz stays 0  OK")


def main():
    print("jump + gravity smoke tests")
    test_components()
    test_protocol()
    test_jump_in_place()
    test_hold_is_not_buffered()
    test_landing_recovery()
    test_tall_ledge()
    test_jump_into_pit()
    test_ceiling_bump()
    test_floating_slab()
    test_airborne_doors()
    test_respawn_resets_vertical()
    test_walking_unchanged()
    print("ALL JUMP/GRAVITY SMOKE TESTS PASSED")


if __name__ == "__main__":
    main()
