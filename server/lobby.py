from __future__ import annotations

import logging

from shared.combat import DEFAULT_TICK_RATE, validate_tick_rate
from server.game_world import GameWorld
from server.player import PlayerSession

logger = logging.getLogger(__name__)


class Party:
    def __init__(self, party_id: int, name: str, mode: str = 'pve', game_map=None,
                 tick_rate: int = DEFAULT_TICK_RATE, ai_settings=None):
        self.id = party_id
        self.name = name
        self.mode = mode  # 'pve' or 'pvp'
        self.world = GameWorld(mode=mode, game_map=game_map, tick_rate=tick_rate,
                               ai_settings=ai_settings)
        self.members: dict[int, PlayerSession] = {}  # player_id -> session

    def add_member(self, session: PlayerSession) -> int:
        entity_id = self.world.add_player(session.player_id, session.name)
        self.members[session.player_id] = session
        session.party_id = self.id
        return entity_id

    def add_bot_member(self, bot: PlayerSession) -> int:
        """Add a server-controlled bot player to the party."""
        entity_id = self.world.add_player(bot.player_id, bot.name)
        self.members[bot.player_id] = bot
        bot.party_id = self.id
        bot.entity_id = entity_id
        return entity_id

    def remove_member(self, session: PlayerSession) -> None:
        self.world.remove_player(session.player_id)
        self.members.pop(session.player_id, None)
        session.party_id = None

    def has_member(self, session: PlayerSession) -> bool:
        return session.player_id in self.members

    def is_empty(self) -> bool:
        # A bot is not a network peer: it cannot keep a party alive after the
        # last human leaves, otherwise its world would tick forever in memory.
        return not any(not s.is_bot for s in self.members.values())

    def update(self) -> None:
        self.world.update()


class Lobby:
    def __init__(self, tick_rate: int = DEFAULT_TICK_RATE, ai_settings=None):
        self.tick_rate = validate_tick_rate(tick_rate)
        # Server-wide AI difficulty inherited by every new party.
        self.ai_settings: dict = dict(ai_settings) if ai_settings else {}
        self.parties: dict[int, Party] = {}
        self._next_party_id: int = 1

    def _allocate_party_id(self) -> int:
        # A party id rides the wire as uint16 (PARTY_CREATED / JOIN_PARTY /
        # LOBBY_STATE all pack it as "!H"), so the counter must stay in range
        # instead of raising struct.error after 65535 creations.  Wrap within
        # the u16 space and skip ids still in use, so an id never collides with
        # a live party.
        for _ in range(0x10000):
            pid = self._next_party_id
            self._next_party_id = (self._next_party_id % 0xFFFF) + 1
            if pid not in self.parties:
                return pid
        raise RuntimeError("party id space exhausted")

    def create_party(self, name: str, mode: str = 'pve', game_map=None) -> Party:
        party = Party(self._allocate_party_id(), name, mode, game_map=game_map,
                      tick_rate=self.tick_rate, ai_settings=self.ai_settings)
        self.parties[party.id] = party
        logger.info(f"Party created: {name} (id={party.id}, mode={mode})")
        return party

    def get_party(self, party_id: int) -> Party | None:
        return self.parties.get(party_id)

    def find_party_of(self, session: PlayerSession) -> Party | None:
        for party in self.parties.values():
            if party.has_member(session):
                return party
        return None

    def remove_player(self, session: PlayerSession) -> Party | None:
        party = self.find_party_of(session)
        if party:
            party.remove_member(session)
            if party.is_empty():
                del self.parties[party.id]
        return party

    def update_all(self) -> None:
        empty = []
        for party in self.parties.values():
            party.update()
            if party.is_empty():
                empty.append(party.id)
        for party_id in empty:
            del self.parties[party_id]

    def get_snapshot(self) -> list[dict]:
        snapshot = []
        for party in self.parties.values():
            players = [
                {"id": session.player_id, "name": session.name}
                for session in party.members.values()
                if not session.is_bot
            ]
            snapshot.append({
                "id": party.id, "name": party.name, "mode": party.mode,
                "players": players,
            })
        return snapshot