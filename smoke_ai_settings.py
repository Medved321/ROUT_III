"""Smoke: client AI difficulty settings reach the server and drive both AIs.

Covers the full path:
  config.json -> Settings -> NetworkClient.send_ai_settings -> reliable wire
  -> GameServer.apply_ai_settings -> GameWorld (PvP bots + PvE monsters),
plus protocol sanitisation and default neutrality.

Run: ``py -3.12 smoke_ai_settings.py``.
"""
from __future__ import annotations

import json
import math
import os
import random
import sys
import tempfile

sys.stdout.reconfigure(encoding="utf-8")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

os.environ.setdefault("SDL_VIDEODRIVER", "dummy")

from client import settings as cs
from client.client import GameClient
from client.network_client import NetworkClient
from server.game_world import GameWorld
from server.network import RELIABLE_INNER
from server.server import GameServer
from shared.components import (
    Dash, Health, Player, Position, Rotation, Velocity, WeaponComponent,
)
from shared.map_data import GameMap
from shared.protocol import PacketType, decode_ai_settings, encode_ai_settings
from shared.version import PROTOCOL_VERSION


def open_map():
    return GameMap(16, 16, [[1] * 16] +
                   [[1] + [0] * 14 + [1] for _ in range(14)] +
                   [[1] * 16])


def check(name):
    print(f"  {name:52s} OK")


def same_triplet(got, want):
    return (len(got) == 3 and all(math.isclose(a, b, rel_tol=1e-6, abs_tol=1e-6)
                                  for a, b in zip(got, want)))


def test_settings_schema():
    for key, default in (("ai_speed", 1.0), ("ai_accuracy", 1.0),
                         ("ai_reaction", 0)):
        assert cs.DEFAULTS[key] == default, key
        assert key in cs.SPEC_BY_KEY, key
    assert cs.format_value("ai_speed", 1.0) == "1.0×"
    assert cs.format_value("ai_accuracy", 2.0) == "2.0×"
    assert cs.format_value("ai_reaction", 500) == "500 мс"

    old_path = cs.CONFIG_PATH
    with tempfile.TemporaryDirectory() as tmp:
        cs.CONFIG_PATH = os.path.join(tmp, "config.json")
        try:
            s = cs.Settings()
            for _ in range(20):
                s.adjust("ai_speed", 1)
            assert s.get("ai_speed") == 2.0, s.get("ai_speed")
            for _ in range(20):
                s.adjust("ai_accuracy", -1)
            assert s.get("ai_accuracy") == 0.5, s.get("ai_accuracy")
            for _ in range(20):
                s.adjust("ai_reaction", 1)
            assert s.get("ai_reaction") == 1000, s.get("ai_reaction")
            s.save()
            loaded = cs.Settings()
            loaded.load()
            assert (loaded.get("ai_speed"), loaded.get("ai_accuracy"),
                    loaded.get("ai_reaction")) == (2.0, 0.5, 1000)
            with open(cs.CONFIG_PATH, encoding="utf-8") as f:
                data = json.load(f)
            assert set(cs.DEFAULTS) <= set(data)
        finally:
            cs.CONFIG_PATH = old_path
    check("client defaults, SPEC, formatting and persistence")


def test_wire():
    assert PROTOCOL_VERSION == 16, PROTOCOL_VERSION
    assert PacketType.AI_SETTINGS == 0x2A
    assert PacketType.AI_SETTINGS in RELIABLE_INNER
    payload = encode_ai_settings(1.5, 0.75, 350)
    assert len(payload) == 10
    assert same_triplet(decode_ai_settings(payload), (1.5, 0.75, 350))
    check("reliable inner type 0x2A and !ffH codec")


class _Endpoint:
    def __init__(self):
        self.sent = []

    def send_reliable(self, ptype, payload):
        self.sent.append((ptype, payload))


def test_client_send():
    nc = object.__new__(NetworkClient)
    nc.connected = True
    nc._endpoint = _Endpoint()
    nc.state = "lobby"
    nc.send_ai_settings(1.2, 1.8, 150)
    assert len(nc._endpoint.sent) == 1
    assert nc._endpoint.sent[0][0] == PacketType.AI_SETTINGS
    assert same_triplet(decode_ai_settings(nc._endpoint.sent[0][1]), (1.2, 1.8, 150))
    # Unconnected client stays silent.
    nc.connected = False
    nc.send_ai_settings(2.0, 2.0, 1000)
    assert len(nc._endpoint.sent) == 1

    client = object.__new__(GameClient)
    client.settings = cs.Settings()
    client.settings.set("ai_speed", 1.7)
    client.settings.set("ai_accuracy", 0.8)
    client.settings.set("ai_reaction", 250)
    nc.connected = True
    nc._endpoint.sent.clear()
    client.network = nc
    client._push_ai_settings()
    assert len(nc._endpoint.sent) == 1
    assert same_triplet(decode_ai_settings(nc._endpoint.sent[0][1]), (1.7, 0.8, 250))
    check("NetworkClient + GameClient push AI settings")


def test_server_apply():
    srv = GameServer(port=0)
    party = srv.lobby.create_party("P", mode="pve")
    assert party.world.ai_speed == 1.0
    assert party.world.ai_accuracy == 1.0
    assert party.world.ai_reaction_ticks == 0

    srv._on_ai_settings(None, encode_ai_settings(1.6, 0.7, 400))
    assert same_triplet((srv.ai_settings['speed'], srv.ai_settings['accuracy'],
                         srv.ai_settings['reaction_ms']), (1.6, 0.7, 400))
    assert math.isclose(party.world.ai_speed, 1.6, rel_tol=1e-6)
    assert math.isclose(party.world.ai_accuracy, 0.7, rel_tol=1e-6)
    assert party.world.ai_reaction_ticks == 8  # 400 ms at 20 tps
    # New party inherits the values.
    party2 = srv.lobby.create_party("Q", mode="pvp")
    assert same_triplet((party2.world.ai_speed, party2.world.ai_accuracy,
                         party2.world.ai_reaction_ticks), (1.6, 0.7, 8))

    # Malformed / out-of-range / non-finite payloads are refused.
    before = dict(srv.ai_settings)
    srv._on_ai_settings(None, b"\x00")
    srv._on_ai_settings(None, encode_ai_settings(float("nan"), 1.0, 0))
    srv._on_ai_settings(None, encode_ai_settings(float("inf"), 1.0, 0))
    assert srv.ai_settings == before
    # Clamping instead of crashing on extreme finite values.
    assert srv.apply_ai_settings(9.0, -2.0, 99999) is True
    assert srv.ai_settings == {'speed': 2.0, 'accuracy': 0.5, 'reaction_ms': 1000}
    # Dispatch through the reliable channel requires a joined session.
    from server.player import PlayerSession
    addr = ("127.0.0.1", 40000)
    srv.network.players[addr] = PlayerSession(77, "P", addr)
    srv.network.on_ai_settings(srv._on_ai_settings)
    srv.network._dispatch_inner(addr, PacketType.AI_SETTINGS,
                                encode_ai_settings(1.25, 1.75, 150))
    assert same_triplet((srv.ai_settings['speed'], srv.ai_settings['accuracy'],
                         srv.ai_settings['reaction_ms']), (1.25, 1.75, 150))
    srv.network.players.clear()
    check("server sanitisation, live and inherited application")


def _enemy_world(speed=1.0, accuracy=1.0, reaction_ms=0, etype="imp"):
    w = GameWorld(mode="pve", game_map=open_map(), ai_settings={
        "speed": speed, "accuracy": accuracy, "reaction_ms": reaction_ms,
    })
    eid = w.add_player(1, "P")
    w._add_enemy(etype, 200.0, 320.0, 0.0)
    en = w.enemies[-1]
    p = w.entities.get_component(eid, Position)
    p.x, p.y = 500.0, 320.0
    return w, en, eid


def test_monster_speed_and_accuracy():
    w1, en1, _ = _enemy_world(speed=1.0)
    w2, en2, _ = _enemy_world(speed=2.0)
    en1["alert"] = en2["alert"] = True
    en1["spd"] = en2["spd"] = 1.0
    # No target in LOS (player is far beyond detect range): pure movement.
    w1.update()
    w2.update()
    d1 = en1["x"] - 200.0
    d2 = en2["x"] - 200.0
    assert d1 > 0 and abs(d2 - 2 * d1) < 1e-6, (d1, d2)

    # Accuracy scales the projectile cone inversely.
    def spread(accuracy):
        w = GameWorld(ai_settings={"accuracy": accuracy})
        w._add_enemy("imp", 200.0, 320.0, 0.0)
        en = w.enemies[-1]
        random.seed(7)
        w._fire_enemy_proj(en, {"spd": 5.0, "dmg": 5, "n": 1,
                                "cone": 0.06}, 500.0, 320.0)
        assert w.bullets
        b = w.bullets[-1]
        return abs(math.atan2(b["vy"], b["vx"]))

    assert spread(2.0) < spread(0.5) / 3.0
    check("monster movement speed and projectile cone")


def test_monster_reaction():
    w, en, eid = _enemy_world(reaction_ms=500)
    en["alert"] = True
    en["spd"] = 2.0
    start_x, start_pa = en["x"], en["pa"]
    for _ in range(10):  # 500 ms at 20 tps
        w.update()
        assert en["x"] == start_x and en["pa"] == start_pa
        assert not w.bullets
    # After the delay the monster engages normally.
    for _ in range(10):
        w.update()
    assert en["x"] > start_x or en["pa"] != start_pa or w.bullets
    check("monster reaction delay before engaging")


def _bot_world(speed=1.0, accuracy=1.0, reaction_ms=0):
    w = GameWorld(mode="pvp", game_map=open_map(), ai_settings={
        "speed": speed, "accuracy": accuracy, "reaction_ms": reaction_ms,
    })
    bid = 10
    pid = 11
    beid = w.add_player(bid, "BOT")
    peid = w.add_player(pid, "P")
    w.bot_ids.add(bid)
    bp = w.entities.get_component(beid, Position)
    pp = w.entities.get_component(peid, Position)
    brot = w.entities.get_component(beid, Rotation)
    bp.x, bp.y = 200.0, 320.0
    pp.x, pp.y = 500.0, 320.0
    brot.angle = 0.0
    return w, bid, beid, brot


def test_bot_speed_accuracy_reaction():
    w1, bid1, beid1, brot1 = _bot_world(speed=1.0, accuracy=1.0)
    w2, bid2, beid2, brot2 = _bot_world(speed=2.0, accuracy=1.0)
    for w in (w1, w2):
        w._update_bots()
    v1 = w1.entities.get_component(beid1, Velocity)
    v2 = w2.entities.get_component(beid2, Velocity)
    m1 = math.hypot(v1.dx, v1.dy)
    m2 = math.hypot(v2.dx, v2.dy)
    assert m1 > 0 and abs(m2 - 2 * m1) < 1e-6, (m1, m2)

    # Higher accuracy turns the aim toward the target faster.
    wa, _, beida, brota = _bot_world(speed=1.0, accuracy=2.0)
    brota.angle = 0.5
    wa._update_bots()
    assert abs(brota.angle) < abs(0.5 - 0.18) + 1e-9

    # Reaction delay keeps the bot idle for the configured ticks.
    wr, _, beidr, brotr = _bot_world(reaction_ms=250)
    brotr.angle = 0.5
    for _ in range(5):
        wr._update_bots()
        assert brotr.angle == 0.5
        v = wr.entities.get_component(beidr, Velocity)
        assert v.dx == 0.0 and v.dy == 0.0
    wr._update_bots()
    assert brotr.angle < 0.5
    check("bot movement speed, aim accuracy and reaction delay")


def main():
    print("smoke_ai_settings:")
    test_settings_schema()
    test_wire()
    test_client_send()
    test_server_apply()
    test_monster_speed_and_accuracy()
    test_monster_reaction()
    test_bot_speed_accuracy_reaction()
    print("smoke_ai_settings: ALL OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
