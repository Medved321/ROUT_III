"""Smoke: every enemy type actually performs its attack function.

The model gallery gives the humanoids guns/cannons and the floaters fire
parts, but the authoritative server only fired projectiles for the types that
happened to be in ``RANGED_DB``.  A non-melee type missing from that table was
a living decoration: it chased the player, turned towards him, never dealt a
point of damage.  This pins both halves of the contract:

* structural — a type with a ranged model part or ``melee=False`` has a ranged
  entry, and every entry has positive damage, a cooldown and a speed;
* behavioural — a parked enemy of every ranged type fires a damaging ball at a
  player inside detect range, and a parked melee enemy damages an adjacent
  player; the resulting ball is attributed to its shooter (infighting).

Run: ``py -3.12 smoke_enemy_attacks.py``.
"""
from __future__ import annotations

import math
import os
import sys

sys.stdout.reconfigure(encoding="utf-8")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from client.enemy_models import ENEMY_MODELS
from server.game_data import ENEMY_DB, RANGED_DB, ranged_db
from server.game_world import GameWorld
from shared.components import Health, Position

WEAPON_PARTS = frozenset(("gun", "cannon"))


def check(name):
    print(f"  {name:44s} OK")


def _world_with(enemy_type, ex, ey, px, py):
    w = GameWorld(mode="pve")
    eid = w.add_player(1, "P")
    pos = w.entities.get_component(eid, Position)
    pos.x, pos.y = px, py
    assert w._add_enemy(enemy_type, ex, ey, 0.0), enemy_type
    en = w.enemies[-1]
    en["spd"] = 0.0
    en["alert"] = True
    return w, en, eid


def main():
    # 1. every type has at least one attack path; a ranged model implies a
    #    ranged entry, and every melee=False type must be ranged.
    for etype, db in ENEMY_DB.items():
        ranged = etype in RANGED_DB
        assert ranged or db.get("melee"), f"{etype}: no attack at all"
        if not db.get("melee"):
            assert ranged, f"{etype}: non-melee type has no ranged attack"
        parts = {p.kind for p in ENEMY_MODELS[etype].parts}
        if parts & WEAPON_PARTS:
            assert ranged, f"{etype}: holds {parts & WEAPON_PARTS} but never fires"
    check("every enemy type has a working attack path")

    # 2. the table is complete and the derived clock is per-tick (no ms leak).
    derived = ranged_db()
    assert set(derived) == set(RANGED_DB)
    for etype, spec in derived.items():
        assert spec["dmg"] > 0 and spec["spd"] > 0, (etype, spec)
        assert spec["cd_ticks"] > 0 and spec["n"] > 0, (etype, spec)
        assert spec["proj"] is True, (etype, spec)
    check("ranged table values and tick derivation")

    # 3. previously silent types are present (the regression list).
    for etype in ("soldier", "chaingunner", "pain_elemental", "arachnotron",
                  "archvile", "healer", "artillery", "boss_cyber"):
        assert etype in RANGED_DB, f"{etype} still silent"
    check("previously silent enemy types are armed")

    # 4. every ranged type fires a ball that reaches and damages the player.
    for etype in sorted(RANGED_DB):
        w, en, _eid = _world_with(etype, 300.0, 320.0, 500.0, 320.0)
        fired = 0
        for _ in range(120):  # six seconds at 20 tps
            w.update()
            fired += sum(1 for b in w.bullets
                         if not b.get("from_player") and b.get("src") == en["id"])
            if fired:
                break
        assert fired, f"{etype}: no projectile in six seconds"
        # Attribute and damage are the ball's whole purpose: a ball that
        # cannot hurt anything is another form of "doesn't perform".
        ball = {"x": 510.0, "y": 320.0, "dmg": RANGED_DB[etype]["dmg"],
                "src": en["id"]}
        assert w._resolve_enemy_ball(ball) is True, f"{etype}: ball hurts nobody"
    check("every ranged type fires a damaging, attributed ball")

    # 5. melee types still close in and hurt (unchanged behaviour, pinned).
    for etype in (e for e, db in ENEMY_DB.items() if db.get("melee")):
        w, en, eid = _world_with(etype, 320.0, 320.0, 345.0, 320.0)
        hp = w.entities.get_component(eid, Health)
        before = hp.value
        for _ in range(80):
            w.update()
            if hp.value < before:
                break
        assert hp.value < before, f"{etype}: melee never connected"
    check("every melee type damages an adjacent player")

    print("smoke_enemy_attacks: ALL OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
