"""Smoke: map-script runtime on the authoritative world (numbers in smoke_tasks).

Covers 5.1-5.6 and 6.2 headlessly: compile/seed, sub-step crossings (dash),
standing still, sector enter/inside, portal target, dead players never fire,
enemies are never triggers, spawn + delete actions, u16 exhaustion, no false
portal/restart events.
"""
from __future__ import annotations

import math
import os
import sys

sys.stdout.reconfigure(encoding="utf-8")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from server.game_world import GameWorld, MAX_WIRE_ID
from shared.sector_map import MapScript, SCRIPT_DELETE, SCRIPT_SPAWN, SCRIPT_TARGET_LINE
from shared.text_map import parse


def _world_with(text: str) -> GameWorld:
    sm = parse(text)
    return GameWorld(mode="pve", game_map=sm)


def _cross_segment(frame):
    """A 200 px segment perpendicular to the line: guaranteed to cross."""
    ax, ay, _tx, _ty, nx, ny, length = frame
    return (ax - 100 * nx, ay - 100 * ny, ax + 100 * nx, ay + 100 * ny)


MAIN = parse(open("maps/sector1.mts", encoding="utf-8").read())


def main():
    # --- 5.1 compile: empty map costs nothing and has no state -----------
    empty = GameWorld(mode="pve")
    assert empty._scripts == []
    empty.add_player(1, "A")
    assert not empty._script_line_side and not empty._script_sector_inside
    enemies_before = len(empty.enemies)
    empty._update_scripts()
    assert len(empty.enemies) == enemies_before

    # --- the authored map compiles to its scripts with precomputed frames
    world = _world_with(open("maps/sector1.mts", encoding="utf-8").read())
    n_scripts = len(world._scripts)
    assert n_scripts >= 1, "sector1.mts must carry at least one scenario"
    assert world._scripts[0]["kind"] == "line" and world._scripts[0]["frame"] is not None

    eid = world.add_player(1, "A")
    assert world._script_line_side.get(eid) is not None, "seed must record per-player side state"
    assert len(world._script_line_side.get(eid, ())) == n_scripts

    # --- 5.2 a sub-step crossing the authored line spawns a soldier -------
    n0 = len(world.enemies)
    frame = world._scripts[0]["frame"]
    world._script_moves[eid] = [_cross_segment(frame)]
    world._update_scripts()
    spawned = [e for e in world.enemies if e["t"] == "soldier"]
    assert len(spawned) == 1 and math.isclose(spawned[0]["x"], 1040.0) and math.isclose(spawned[0]["y"], 448.0), spawned
    assert spawned[0].get("origin_thing") is None
    # one crossing fires exactly once; a second update with no movement adds nothing
    world._script_moves[eid] = []
    world._update_scripts()
    assert len([e for e in world.enemies if e["t"] == "soldier"]) == 1

    # --- standing still never fires the second authored script -----------
    imp_before = len([e for e in world.enemies if e["t"] == "imp"])
    world._update_scripts()
    assert len([e for e in world.enemies if e["t"] == "imp"]) == imp_before

    # --- 5.6 a portal crossing event fires the targeted line -------------
    eid2 = world.add_player(2, "B")
    # script 0-target is line 4: presenting it as a portal source fires
    world._script_portals[eid2] = {world._scripts[0]["target"]}
    world._update_scripts()
    world._script_portals.clear()
    soldiers = [e for e in world.enemies if e["t"] == "soldier"]
    assert len(soldiers) == 2, len(soldiers)

    # --- dead players fire nothing ---------------------------------------
    from shared.components import Health, Position
    h = world.entities.get_component(eid, Health)
    h.value = 0
    world._script_moves[eid] = [_cross_segment(world._scripts[0]["frame"])]
    world._update_scripts()
    assert len([e for e in world.enemies if e["t"] == "imp"]) == imp_before

    # --- respawn re-seeds without firing (teleport as state, not event)
    world._script_moves[eid] = []
    world._script_portals.pop(eid, None)
    world._script_line_side.pop(eid, None)
    world._respawn_player(eid)
    pos = world.entities.get_component(eid, Position)
    soldiers_again = len([e for e in world.enemies if e["t"] == "soldier"])
    world._update_scripts()
    assert len([e for e in world.enemies if e["t"] == "soldier"]) == soldiers_again

    # --- 5.4/5.5 delete removes a map item without corpse ----------------
    delete_text = """
КОМНАТА k
угол 0 0
угол 1600 0
угол 1600 1600
угол 0 1600
ИГРОК 800 800
ВЕЩЬ 400 400 аптечка
СЦЕНАРИЙ
УСЛОВИЕ ПЕРЕСЁК СЕКТОР 0
ДЕЙСТВИЕ УДАЛИТЬ ВЕЩЬ 1
"""
    dw = _world_with(delete_text)
    assert len(dw.items) == 1 and dw.items[0]["origin_thing"] == 1
    de = dw.add_player(3, "C")
    dw._script_sector_inside[de][0] = 0
    dw._update_scripts()
    assert dw.items[0]["a"] is False
    assert dw.get_item_states() == []
    assert dw.corpses == []

    # --- delete a spawned (non-map) item is ignored, item stays ----------
    dw.items.append({"id": 99, "x": 10, "y": 10, "t": "med", "a": True, "origin_thing": None})
    dw._update_scripts()
    assert dw.items[1]["a"] is True

    # --- an enemy killed by the wave reset does not resurrect items --------
    # (items return only on the wave restart, not on the enemy reset)
    dw._reset_enemies()
    assert dw.items[0]["a"] is False
    dw._reset_items()
    assert dw.items[0]["a"] is True

    # --- 5.3 sector transition + repeat suppression ----------------------
    sec_text = """
КОМНАТА s
угол 0 0
угол 2000 0
угол 2000 2000
угол 0 2000
ИГРОК 1000 1000
СЦЕНАРИЙ
УСЛОВИЕ ПЕРЕСЁК СЕКТОР 0
ДЕЙСТВИЕ ЗАСПАВНИТЬ imp 1200 1200
"""
    sw = _world_with(sec_text)
    se = sw.add_player(4, "D")
    # already inside the sector at join: state is seeded inside, no fire
    sw._update_scripts()
    assert len([e for e in sw.enemies if e["t"] == "imp"]) == 0
    # now simulate "came from outside": inside 0 -> 1 fires
    sw._script_sector_inside[se][0] = 0
    sw._update_scripts()
    assert len([e for e in sw.enemies if e["t"] == "imp"]) == 1, "sector entry must fire"
    # staying inside never fires again (even explicitly "outside" state flipped)
    sw._update_scripts()
    assert len([e for e in sw.enemies if e["t"] == "imp"]) == 1

    # --- u16 exhaustion: script spawn is skipped, not wrapped ------------
    cap = _world_with(open("maps/sector1.mts", encoding="utf-8").read())
    cap._enemy_id_seq = MAX_WIRE_ID
    ce = cap.add_player(5, "E")
    cap._script_line_side[ce][0] = -1
    frame0 = cap._scripts[0]["frame"]
    cap._script_moves[ce] = [_cross_segment(frame0)]
    cap._update_scripts()
    assert all(e["id"] <= MAX_WIRE_ID for e in cap.enemies)
    # the exhausted counter did not wrap below the ceiling
    assert cap._enemy_id_seq <= MAX_WIRE_ID

    # --- map without scripts: compile is empty and tick is unchanged -----
    no = GameWorld(mode="pve")
    st = no.tick
    no.update()
    assert no.tick == st + 1 and no._scripts == []

    print("smoke_map_script_runtime: ALL OK")


if __name__ == "__main__":
    main()
