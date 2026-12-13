"""Smoke: map scripts — model, formats, editor migration, synced vocab.

Covers tasks 1.x-2.x, 3.1-3.2, 4.1 selection-adjacent model facts and 6.1
without pygame: a real .mts/.mt1 round trip, old cards, hanging references,
an unusable spawn point, the 256 limit, reindex after geometry/thing removal,
undo for a committed script, and the spawn-vocabulary mirror.
"""
from __future__ import annotations

import os
import sys

sys.stdout.reconfigure(encoding="utf-8")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from shared.sector_map import (
    MAX_SCRIPTS, MapScript, SectorMap, SCRIPT_SPAWN_TYPES, Vertex, LineDef,
    SideDef, Sector,
)
from shared.text_map import parse, render
from shared.mt1 import decode_scripts, encode_scripts
from client.sector_editor import SectorEditor, new_room
from server.game_data import ENEMY_DB, ITEM_DB
from client.sector_editor_screen import SectorEditorScreen


def _make(things=None, scripts=None, lines=None):
    """Minimal map: one sector so a script's spawn point sits on a floor."""
    from shared.sector_map import Vertex, LineDef, SideDef, Sector
    verts = [Vertex(0, 0), Vertex(1024, 0), Vertex(1024, 1024), Vertex(0, 1024)]
    sides = [SideDef("-", "wall", "-", 0)]
    s = SectorMap(
        verts,
        [LineDef(0, 1, 0, 0, 0, 0, -1), LineDef(1, 2, 0, 0, 0, 0, -1),
         LineDef(2, 3, 0, 0, 0, 0, -1), LineDef(3, 0, 0, 0, 0, 0, -1)],
        sides, [Sector(0, 256, "floor", "ceil", 160, 0, 0, False)],
        things or [],
        scripts or [],
    )
    return s


def main():
    # task 1.1: a fresh map and an old .mt1 without the SCRIPTS lump yield []
    s = SectorMap()
    assert s.scripts == [], "fresh map must carry no scripts"
    old = SectorMap.from_bytes(SectorMap().to_bytes())
    assert old.scripts == [], "old-format map must carry no scripts"

    # real authored cards round-trip through both formats (task 2.x)
    src = parse(open("maps/sector1.mts", encoding="utf-8").read())
    assert len(src.scripts) >= 1, [sc.cond for sc in src.scripts]
    assert src.validate() == [], src.validate()[:4]

    txt = render(src)
    back = parse(txt)
    assert [(sc.cond, sc.target_kind, sc.target, sc.action, sc.obj_type,
             round(sc.x), round(sc.y), sc.thing, round(sc.x2), round(sc.y2))
            for sc in back.scripts] == \
        [(sc.cond, sc.target_kind, sc.target, sc.action, sc.obj_type,
          round(sc.x), round(sc.y), sc.thing, round(sc.x2), round(sc.y2))
         for sc in src.scripts]

    raw = src.to_bytes()
    again = SectorMap.from_bytes(raw)
    assert [(sc.cond, sc.target_kind, sc.target, sc.action, sc.obj_type,
             round(sc.x), round(sc.y), sc.thing, round(sc.x2), round(sc.y2))
            for sc in again.scripts] == \
        [(sc.cond, sc.target_kind, sc.target, sc.action, sc.obj_type,
          round(sc.x), round(sc.y), sc.thing, round(sc.x2), round(sc.y2))
         for sc in src.scripts]

    # wall spawn round-trips its second endpoint in both formats (task 3.x)
    wire = encode_scripts([(sc.cond, sc.target_kind, sc.target, sc.action,
                            sc.obj_type, sc.x, sc.y, sc.thing, sc.x2, sc.y2)
                           for sc in src.scripts])
    dec = decode_scripts(wire)
    assert all(len(d) == 10 for d in dec), [len(d) for d in dec]
    assert [(sc.cond, sc.target_kind, sc.target, sc.action, sc.obj_type,
             round(sc.x), round(sc.y), sc.thing, round(sc.x2), round(sc.y2))
            for sc in src.scripts] == \
        [(d[0], d[1], d[2], d[3], d[4], round(d[5]), round(d[6]),
          d[7], round(d[8]), round(d[9])) for d in dec]
    assert decode_scripts(encode_scripts(
        [(sc.cond, sc.target_kind, sc.target, sc.action, sc.obj_type, sc.x,
          sc.y, sc.thing, 0.0, 0.0) for sc in src.scripts])) == \
        [(sc.cond, sc.target_kind, sc.target, sc.action, sc.obj_type, sc.x,
          sc.y, -1 if sc.thing < 0 else sc.thing, 0.0, 0.0)
         for sc in src.scripts]

    # .mt1 bytes are unchanged for a map without scripts (back compat)
    plain = SectorMap()
    assert plain.to_bytes() == SectorMap.from_bytes(plain.to_bytes()).to_bytes()

    # task 6.1 negative cases carry concrete messages
    bad = _make(scripts=[MapScript("cross", "line", 999, "spawn", "imp", 64, 64, -1)])
    errs = bad.validate()
    assert any("line target 999 out of range" in e for e in errs), errs
    sec_errs = _make(scripts=[MapScript("cross", "sector", 999, "spawn", "imp", 64, 64, -1)]).validate()
    assert any("sector target 999 out of range" in e for e in sec_errs), sec_errs
    act_errs = _make(scripts=[MapScript("cross", "sector", 0, "pop", "", 64, 64, -1)]).validate()
    assert any("unknown action" in e for e in act_errs), act_errs
    cond_errs = _make(scripts=[MapScript("teleport", "sector", 0, "spawn", "imp", 64, 64, -1)]).validate()
    assert any("unknown condition" in e for e in cond_errs), cond_errs
    type_errs = _make(scripts=[MapScript("cross", "sector", 0, "spawn", "nothing", 64, 64, -1)]).validate()
    assert any("unknown spawn type «nothing»" in e for e in type_errs), type_errs
    thing_errs = _make(scripts=[MapScript("cross", "sector", 0, "delete", "", 64, 64, 7)]).validate()
    assert any("thing 7 out of range" in e for e in thing_errs), thing_errs

    # a spawn point outside every ordinary sector is rejected
    void = _make(scripts=[MapScript("cross", "sector", 0, "spawn", "imp", 3000, 3000, -1)])
    errs = void.validate()
    assert any("outside ordinary sector" in e for e in errs), errs

    # too many scripts (257) is rejected
    many = _make(scripts=[MapScript("cross", "sector", 0, "spawn", "imp", 64, 64, -1)] * (MAX_SCRIPTS + 1))
    assert any("too many scripts" in e for e in many.validate())

    # task 3.1: a committed script is exactly one undo step
    ed = SectorEditor(new_room(1024, 1024))
    assert ed.can_undo() is False
    err = ed.add_script(MapScript("cross", "line", 0, "spawn", "imp", 128, 128, -1))
    assert err is None, err
    assert len(ed.scripts) == 1 and ed.can_undo() is True
    ed.undo()
    assert ed.scripts == [], "script undo must restore the empty list"
    assert len(ed.sm.scripts) == 0

    # an incomplete draft never commits or records (model side: factory only)

    # task 3.2: delete the targeted line/thing reindexes or drops scripts
    ed2 = SectorEditor(new_room(1024, 1024))
    ed2.add_script(MapScript("cross", "line", 0, "spawn", "imp", 128, 128, -1))
    ed2.delete_line(0)
    assert not any(sc.target == 0 for sc in ed2.scripts) or len(ed2.scripts) == 0
    ed3 = SectorEditor(new_room(1024, 1024))
    ed3.add_thing(200, 200, "imp")
    ed3.add_script(MapScript("cross", "sector", 0, "delete", "", 0, 0, 0))
    ed3.delete_thing(0)
    assert not any(sc.thing == 0 for sc in ed3.scripts) or len(ed3.scripts) == 0

    # task 2.4 / 6.1: the spawn vocabulary mirrors server DBs and the palette
    from client.sector_editor_screen import SectorEditorScreen
    doc_lines = "КОМНАТА x\nугол 0 0\nугол 1 0\nугол 1 1\nугол 0 1\nИГРОК 0.5 0.5\n"
    parsed = parse(doc_lines)
    assert parsed.scripts == [], "text without СЦЕНАРИЙ must yield no scripts"
    pal = SectorEditorScreen._spawn_type_list(SectorEditorScreen)
    assert pal, "spawn palette must not be empty"
    assert set(ENEMY_DB) | set(ITEM_DB) <= SCRIPT_SPAWN_TYPES, "server DBs must be covered"
    assert "player1" not in SCRIPT_SPAWN_TYPES and "exit" not in SCRIPT_SPAWN_TYPES

    # nothing here should have touched the author's maps
    print("smoke_map_scripts: ALL OK")


if __name__ == "__main__":
    main()
