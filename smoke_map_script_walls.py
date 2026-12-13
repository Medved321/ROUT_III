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
    SCRIPT_SPAWN_WALL, SectorMap, Vertex, LineDef, SideDef, Sector,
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

    if fails:
        print("FAILS:")
        for f in fails:
            print(" -", f)
        return 1
    print("ALL OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
