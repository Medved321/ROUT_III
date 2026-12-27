"""Smoke: map-script wall spawning (spawn_wall action end-to-end).

Covers the user's «пересёк линию — заспавнились стены»: text parse of
«ДЕЙСТВИЕ ЗАСПАВНИТЬ СТЕНУ x1 y1 x2 y2», the .mt1/.mts round trip (the
second wall endpoint survives the wire), validation of degenerate walls,
the SectorMap executor insert/remove, and the server-side executor:
crossing a line target inserts a one-sided blocking linedef into the party
map (origin_script marks its author) exactly once, without touching the
thing lists, and removal deactivates the wall without a corpse or timer.
"""
from __future__ import annotations

import os
import sys

sys.stdout.reconfigure(encoding="utf-8")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from shared.components import Position
from shared.sector_map import (
    SCRIPT_DELETE_LINE, SCRIPT_SPAWN_WALL, SectorMap, Vertex, LineDef,
    SideDef, Sector,
)
from shared.text_map import parse, render
from shared.mt1 import encode_scripts, decode_scripts
from server.game_world import GameWorld


def _room(scripts=None, things=None):
    verts = [Vertex(0, 0), Vertex(1600, 0), Vertex(1600, 1600), Vertex(0, 1600)]
    sides = [SideDef("", "wall", "", 0, 0, 0)]
    lines = [LineDef(0, 1, front=0), LineDef(1, 2, front=0),
             LineDef(2, 3, front=0), LineDef(3, 0, front=0)]
    return SectorMap(
        verts, lines, sides, [Sector(0, 256, "floor", "ceil", 160, 0, 0, False)],
        things or [], scripts or [],
    )


def _txt_wall(x1, y1, x2, y2, target=0):
    return f"""\
КОМНАТА 1
угол 0 0
угол 1600 0
угол 1600 1600
угол 0 1600
ИГРОК 800 800
СТЕНА 400 800 1200 800
СЦЕНАРИЙ
УСЛОВИЕ ПЕРЕСЁК ЛИНИЯ {target}
ДЕЙСТВИЕ ЗАСПАВНИТЬ СТЕНУ {x1} {y1} {x2} {y2}
"""


def main() -> int:
    fails = []

    # 1. text parse: «ЗАСПАВНИТЬ СТЕНУ x1 y1 x2 y2» → spawn_wall + endpoints
    m = parse(_txt_wall(500, 700, 1100, 900))
    sc = m.scripts[0]
    if sc.action != SCRIPT_SPAWN_WALL:
        fails.append(f"1 action: {sc.action!r}")
    if (round(sc.x), round(sc.y), round(sc.x2), round(sc.y2)) != (500, 700, 1100, 900):
        fails.append(f"1 endpoints: {sc.x},{sc.y},{sc.x2},{sc.y2}")

    # 2. render must round-trip the wall action verbatim
    txt = render(m)
    if "ЗАСПАВНИТЬ СТЕНУ 500 700 1100 900" not in txt:
        fails.append("2 render lost the wall action")
    back = parse(txt)
    if [(s.action, round(s.x), round(s.y), round(s.x2), round(s.y2))
            for s in back.scripts] != [(SCRIPT_SPAWN_WALL, 500, 700, 1100, 900)]:
        fails.append("2 text roundtrip lost the wall endpoint")

    # 3. binary round trip carries the second endpoint in the tail
    wire = encode_scripts([(s.cond, s.target_kind, s.target, s.action,
                            s.obj_type, s.x, s.y, s.thing, s.x2, s.y2)
                           for s in m.scripts])
    dec = decode_scripts(wire)
    if dec != [('cross', 'line', 0, 'spawn_wall', '', 500.0, 700.0, -1,
                1100.0, 900.0)]:
        fails.append(f"3 wire: {dec}")
    full = m.to_bytes()
    restored = SectorMap.from_bytes(full)
    if [(s.action, round(s.x), round(s.y), round(s.x2), round(s.y2))
            for s in restored.scripts] != [(SCRIPT_SPAWN_WALL, 500, 700,
                                            1100, 900)]:
        fails.append("3 .mt1 roundtrip lost the wall endpoint")

    # 4. validation: parse refuses a zero-length wall and a void endpoint;
    #    a clean wall parses and validates clean.
    from shared.text_map import TextMapError
    for bad in (_txt_wall(500, 700, 500, 700), _txt_wall(-300, -300, 200, 200)):
        try:
            parse(bad)
            fails.append("4 degenerate wall must be refused at parse")
        except TextMapError:
            pass
    if m.validate() != []:
        fails.append(f"4 valid wall must validate clean: {m.validate()[:2]}")

    # 5. SectorMap.spawn_script_wall: one-sided, blocking, tagged, removable
    sm = _room()
    idx = sm.spawn_script_wall({'x': 300, 'y': 400, 'x2': 900, 'y2': 800,
                                'script_index': 0})
    if idx is None:
        fails.append("5 spawn_script_wall returned None")
    else:
        ld = sm.linedefs[idx]
        if ld.origin_script != 0:
            fails.append(f"5 origin_script {ld.origin_script}")
        if ld.back != -1:
            fails.append("5 wall must be one-sided")
        if not sm.line_blocks(idx):
            fails.append("5 spawned wall must block")
        if len(sm.verts) < 2 or (round(sm.verts[-2].x), round(sm.verts[-2].y),
                                 round(sm.verts[-1].x), round(sm.verts[-1].y)) != (300, 400, 900, 800):
            fails.append("5 wall vertices were not appended")
        sm.remove_script_walls(0)
        if sm.line_blocks(idx):
            fails.append("5 removed wall must not block")
        if ld.front != -1 or ld.back != -1:
            fails.append("5 removed wall must have both sides cleared")

    # 6. degenerate wall spawn is a no-op (no linedef, no sidedef, no verts)
    sm2 = _room()
    sm2.spawn_script_wall({'x': 100, 'y': 100, 'x2': 100, 'y2': 100,
                           'script_index': 1})
    if len(sm2.linedefs) != 4 or len(sm2.sidedefs) != 1 or len(sm2.verts) != 4:
        fails.append("6 degenerate wall must not mutate the map")

    # 7. void host sector: spawn returns None, map untouched
    sm3 = _room()
    sm3.spawn_script_wall({'x': -50, 'y': -50, 'x2': -10, 'y2': -10,
                           'script_index': 2})
    if len(sm3.linedefs) != 4:
        fails.append("7 void wall must not insert a linedef")

    # 8. server executor: crossing the target line spawns the wall into the
    #    party map exactly once; the wall blocks; thing lists are untouched.
    doc = parse(_txt_wall(300, 400, 900, 800))
    w = GameWorld('pve', doc)
    pid = w.add_player(1, "P")
    eid = w.players[pid]
    # start on the +1 side of linedef 0 (x=0), sweep across it to the -1 side
    w.entities.add_component(eid, Position(100.0, 800.0, 0.0))
    wall_before = len(w.game_map.linedefs)
    w._script_seed_state(eid)
    w._script_moves[eid] = [(100.0, 800.0, 100.0, -10.0)]
    w._update_scripts()
    wall_after = len(w.game_map.linedefs)
    if wall_after == wall_before:
        fails.append("8 crossing did not spawn a wall")
    spawned = [i for i, ld in enumerate(w.game_map.linedefs)
               if getattr(ld, 'origin_script', -1) == 0]
    if not spawned:
        fails.append("8 spawned wall is not tagged with origin_script 0")
    elif not w.game_map.line_blocks(spawned[0]):
        fails.append("8 spawned server wall must block")
    # real movement loop clears the sub-step buffer each tick, so a second
    # tick with no new movement must not spawn the wall again
    w._script_moves[eid] = []
    w._update_scripts()
    if len(w.game_map.linedefs) != wall_after:
        fails.append("8 wall must be spawned exactly once, not every tick")
    if len(w.enemies) != 0 or len(w.items) != 0:
        fails.append("8 wall spawn must not touch thing lists")

    # 9. remove_script_walls on the server map deactivates without corpses
    w.game_map.remove_script_walls(0)
    if spawned and w.game_map.line_blocks(spawned[0]):
        fails.append("9 server wall removal must unblock")
    if any(getattr(ld, 'origin_script', -1) == 0 and ld.front >= 0
           for ld in w.game_map.linedefs):
        fails.append("9 removed wall must have its front cleared")
    if w.corpses:
        fails.append("9 wall removal must not leave a corpse")

    # 10. client prediction path: the shared crossing rule accepts a dict
    #     (script index -> side) bookkeeping, and the server's side
    #     bookkeeping (not a fired-set) keeps a crossed script from firing
    #     again on the next tick when there is no new sign change.
    doc10 = parse(_txt_wall(300, 400, 900, 800))
    w10 = GameWorld('pve', doc10)
    pid10 = w10.add_player(1, "P")
    eid10 = w10.players[pid10]
    w10.entities.add_component(eid10, Position(100.0, 800.0, 0.0))
    frame10 = w10._scripts[0]['frame']
    # (a) dict bookkeeping: start on the +1 side, sweep across to the -1 side
    sides10: dict[int, int] = {0: 1}
    crossed10 = SectorMap.script_crossed(frame10,
                                         [(100.0, 800.0, 100.0, -10.0)],
                                         sides10, 0)
    if not crossed10:
        fails.append("10 dict prev_side crossing must fire")
    if sides10.get(0) != 1:
        fails.append("10 dict side bookkeeping must be left to the caller")
    # (b) the server gates re-firing on the side bookkeeping, not a fired-set:
    #     after a real crossing the stored side is updated to the new side
    #     (-1), so a second tick with the entity already on the far side and
    #     no movement sign change spawns nothing.
    w10._script_line_side[eid10] = [-1]  # already on the far side
    w10._script_moves[eid10] = []  # no movement sub-steps this tick
    before10 = len(w10.game_map.linedefs)
    w10._update_scripts()
    if len(w10.game_map.linedefs) != before10:
        fails.append("10 second tick with no sign change must not spawn again")

    # 11. JSON history (editor undo/redo) carries the wall endpoints.  Losing
    #     them silently turns a spawn_wall into a zero-length line on redo.
    sm11 = _room()
    wall11 = {'cond': 'cross', 'target_kind': 'line', 'target': 0,
              'action': SCRIPT_SPAWN_WALL, 'obj_type': '', 'x': 300.0,
              'y': 400.0, 'thing': -1, 'x2': 900.0, 'y2': 800.0}
    from shared.sector_map import MapScript
    sm11.scripts.append(MapScript(**wall11))
    back11 = SectorMap.from_json(sm11.to_json())
    if [(round(s.x2), round(s.y2)) for s in back11.scripts] != [(900, 800)]:
        fails.append(f"11 JSON history lost the wall endpoint: {back11.scripts}")

    # 12. text + wire round trip of the delete_line action (the line index
    #     rides in the shared payload slot, so no .mt1 format change)
    doc12 = parse("""\
КОМНАТА 1
угол 0 0
угол 1600 0
угол 1600 1600
угол 0 1600
ИГРОК 800 800
СТЕНА 400 800 1200 800
СЦЕНАРИЙ
УСЛОВИЕ ПЕРЕСЁК ЛИНИЯ 0
ДЕЙСТВИЕ УДАЛИТЬ ЛИНИЮ 4
""")
    sc12 = doc12.scripts[0]
    if sc12.action != SCRIPT_DELETE_LINE or sc12.thing != 4:
        fails.append(f"12 parse: {sc12}")
    if doc12.validate():
        fails.append(f"12 clean delete_line must validate: {doc12.validate()[:2]}")
    if "ДЕЙСТВИЕ УДАЛИТЬ ЛИНИЮ 4" not in render(doc12):
        fails.append("12 render lost the delete_line action")
    dec12 = decode_scripts(encode_scripts([
        (s.cond, s.target_kind, s.target, s.action, s.obj_type,
         s.x, s.y, s.thing, s.x2, s.y2) for s in doc12.scripts]))
    if not dec12 or dec12[0][7] != 4:
        fails.append(f"12 wire lost the line index: {dec12}")
    bad12 = SectorMap.from_bytes(doc12.to_bytes())
    bad12.scripts[0].thing = 999
    if not any("line 999 out of range" in e for e in bad12.validate()):
        fails.append("12 out-of-range delete_line must fail validation")

    # 13. delete_script_line deactivates a real linedef without reindexing
    sm13 = _room()
    target13 = 2
    if not sm13.delete_script_line(target13):
        fails.append("13 delete_script_line returned False on a live line")
    if sm13.line_blocks(target13):
        fails.append("13 deleted line must not block")
    if sm13.linedefs[target13].front >= 0 or sm13.linedefs[target13].back >= 0:
        fails.append("13 deleted line must have both sides cleared")
    if sm13.delete_script_line(target13):
        fails.append("13 second removal must be a no-op")
    if len(sm13.linedefs) != 4 or len(sm13.sidedefs) != 1:
        fails.append("13 deletion must not reindex other lines")

    # 14. server executor: crossing the target line deactivates the authored
    #     line exactly once, with no things, corpses or new geometry.
    w14 = GameWorld('pve', doc12)
    pid14 = w14.add_player(1, "P")
    eid14 = w14.players[pid14]
    w14.entities.add_component(eid14, Position(100.0, 800.0, 0.0))
    before14 = w14.game_map.line_blocks(4)
    w14._script_seed_state(eid14)
    w14._script_moves[eid14] = [(100.0, 800.0, 100.0, -10.0)]
    w14._update_scripts()
    if not before14 or w14.game_map.line_blocks(4):
        fails.append("14 crossing did not delete the authored line")
    if len(w14.game_map.linedefs) != 5 or w14.corpses:
        fails.append("14 deletion must not add geometry or corpses")
    w14._script_moves[eid14] = []
    w14.game_map.linedefs[4].front = 0  # pretend a fresh live line
    w14.game_map.invalidate()
    w14._update_scripts()
    # No new crossing this tick: the script must NOT fire, so the line we
    # just re-armed is still live and still blocks.
    if not w14.game_map.line_blocks(4):
        fails.append("14 script must not fire again on a later tick")

    # 15. client prediction reads the loaded MapScript dataclasses (not the
    #     server's compiled dicts) and derives the same line frame.  The old
    #     ``sc.get('action')`` raised AttributeError in the game loop as soon
    #     as a party used a map with a spawn_wall/delete_line script.
    from types import SimpleNamespace
    from client.client import GameClient
    from client.sector_editor import new_room
    from shared.sector_map import MapScript
    for action, payload, expect_lines, expect_front in (
            (SCRIPT_SPAWN_WALL, {'x': 400.0, 'y': 400.0,
                                 'x2': 600.0, 'y2': 600.0}, 5, 0),
            (SCRIPT_DELETE_LINE, {'thing': 0}, 4, -1)):
        sm15 = new_room()
        sm15.scripts.append(MapScript(cond='cross', target_kind='line',
                                      target=0, action=action, **payload))
        fake = SimpleNamespace(
            sector_map=sm15, player_id=1,
            network=SimpleNamespace(latest_state=(
                1, [{'id': 1, 'x': 800.0, 'y': -20.0}], [], [], [], 0, [], [])),
            _script_wall_prev=(800.0, 20.0),
            _script_wall_sides={}, _script_wall_inside={}, bridge=None)
        GameClient._script_wall_tick(fake)
        if len(sm15.linedefs) != expect_lines:
            fails.append(f"15 {action}: client prediction did not run "
                         f"({len(sm15.linedefs)} lines)")
        if sm15.linedefs[0].front != expect_front:
            fails.append(f"15 {action}: authored line untouched by prediction")

    # 16. client prediction must refresh the ACTUAL renderer scene
    #     (engine.game_state.sec_scene, which RenderBridge publishes -- there is
    #     no bridge.sector_scene).  Without this, a spawned wall blocks but is
    #     invisible and a deleted line stays drawn as a phantom.
    from types import SimpleNamespace
    os.environ.setdefault("SDL_VIDEODRIVER", "dummy")
    import pygame
    from engine import game_state as gs
    from engine.sector_render import SectorScene
    pygame.init()
    pygame.display.set_mode((1, 1))
    from engine import sector_minimap
    for kind, target_kw, action, payload, expect_lines, expect_front in (
            ('line', {'target': 0}, SCRIPT_SPAWN_WALL,
             {'x': 1200.0, 'y': 600.0, 'x2': 1200.0, 'y2': 1000.0}, 5, 0),
            ('line', {'target': 0}, SCRIPT_DELETE_LINE,
             {'thing': 1}, 4, -1),
            ('sector', {'target': 0}, SCRIPT_SPAWN_WALL,
             {'x': 1200.0, 'y': 600.0, 'x2': 1200.0, 'y2': 1000.0}, 5, 0),
            ('sector', {'target': 0}, SCRIPT_DELETE_LINE,
             {'thing': 1}, 4, -1)):
        sm16 = _room()
        sm16.scripts.append(MapScript(cond='cross', target_kind=kind,
                                      action=action, **target_kw, **payload))
        scene16 = SectorScene(sm16)
        scene16.door_progress[0] = 0.75
        sector_minimap.draw(pygame.Surface((20, 20)), scene16, 0, 0, 20)
        prev_scene = gs.sec_scene
        gs.sec_scene = scene16
        try:
            def _fake16(prev, x, y):
                return SimpleNamespace(
                    sector_map=sm16, player_id=1,
                    network=SimpleNamespace(latest_state=(
                        1, [{'id': 1, 'x': x, 'y': y}], [], [], [], 0, [], [])),
                    _script_wall_prev=prev, _script_wall_sides={},
                    _script_wall_inside={}, bridge=SimpleNamespace())
            seed = _fake16(None, 800.0, 20.0)
            GameClient._script_wall_tick(seed)
            if (seed._script_wall_sides.get(0) != 1 if kind == 'line'
                    else seed._script_wall_inside.get(0) != 1):
                fails.append(f"16 {kind}/{action}: landing state was not seeded")
            seed._script_wall_prev = (800.0, 20.0)
            # For a sector target, seed outside then step inside; for a line
            # target, step across the line.
            seed.network.latest_state = (
                2, [{'id': 1, 'x': 800.0,
                     'y': 1800.0 if kind == 'sector' else -20.0}],
                [], [], [], 0, [], [])
            GameClient._script_wall_tick(seed)
            seed.network.latest_state = (
                3, [{'id': 1, 'x': 800.0,
                     'y': 800.0 if kind == 'sector' else -20.0}],
                [], [], [], 0, [], [])
            GameClient._script_wall_tick(seed)
            if scene16.n_lines != expect_lines:
                fails.append(f"16 {kind}/{action}: scene kept {scene16.n_lines} "
                             f"lines, wanted {expect_lines}")
            target16 = 4 if action == SCRIPT_SPAWN_WALL else 1
            if scene16.front_sec[target16] != expect_front:
                fails.append(f"16 {kind}/{action}: scene front_sec[{target16}] = "
                             f"{scene16.front_sec[target16]}, wanted {expect_front}")
            if scene16.bsp is not None:
                fails.append(f"16 {kind}/{action}: stale BSP was not dropped")
            if scene16.door_progress.get(0) != 0.75:
                fails.append(f"16 {kind}/{action}: live door progress was lost")
            if (id(scene16), 20) in sector_minimap._CACHE:
                fails.append(f"16 {kind}/{action}: stale minimap cache kept")
        finally:
            gs.sec_scene = prev_scene

    # 17. A crossing fires on EVERY pass, not once per party: a once-per-party
    #     cap in client prediction left the client map behind the server's after
    #     a return trip (phantom / invisible walls and items behind them).
    sm17 = _room()
    sm17.scripts.append(MapScript(
        cond='cross', target_kind='line', target=0,
        action=SCRIPT_SPAWN_WALL, x=1200.0, y=600.0, x2=1200.0, y2=1000.0))
    fake17 = SimpleNamespace(
        sector_map=sm17, player_id=1,
        network=SimpleNamespace(latest_state=(
            1, [{'id': 1, 'x': 800.0, 'y': 20.0}], [], [], [], 0, [], [])),
        _script_wall_prev=None, _script_wall_sides={},
        _script_wall_inside={}, bridge=None)
    GameClient._script_wall_tick(fake17)  # seed
    for tick, y in enumerate((-20.0, 20.0), 2):
        fake17.network.latest_state = (
            tick, [{'id': 1, 'x': 800.0, 'y': y}], [], [], [], 0, [], [])
        GameClient._script_wall_tick(fake17)
    if len(sm17.linedefs) != 6:
        fails.append(f"17 return crossing did not re-fire "
                     f"({len(sm17.linedefs)} lines, wanted 6)")
    if any(ld.origin_script != 0 for ld in sm17.linedefs[4:]):
        fails.append("17 spawned walls lost their origin_script index")

    if fails:
        print("FAILS:")
        for f in fails:
            print(" -", f)
        return 1
    print("ALL OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
