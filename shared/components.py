from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


class Component:
    pass


@dataclass
class Position(Component):
    x: float = 0.0
    y: float = 0.0
    # Height of the support surface under the actor (the top of a floating
    # slab or the host floor).  The server is the only writer: the client
    # reads it back from the snapshot and never sends it.
    z: float = 0.0


@dataclass
class Velocity(Component):
    dx: float = 0.0
    dy: float = 0.0
    dz: float = 0.0  # Vertical velocity for jumping (3D physics)


@dataclass
class Rotation(Component):
    angle: float = 0.0


@dataclass
class Health(Component):
    value: int = 100
    max_value: int = 100


@dataclass
class Player(Component):
    player_id: int = 0
    name: str = ""
    state: int = 0  # 0=alive, 1=dead, 2=shooting


@dataclass
class WeaponComponent(Component):
    """Server-side weapon state for a player."""
    current: int = 1        # index into WPN (0=chainsaw, 1=pistol, ...)
    owned: set = field(default_factory=lambda: {0, 1, 2, 3, 4, 5})
    ammo: dict = field(default_factory=lambda: {
        'pstl': 200, 'shl': 40, 'slg': 100, 'rck': 10, 'BFG': 5,
    })
    fire_cooldown: int = 0  # ticks remaining before next shot


@dataclass
class Armor(Component):
    """Server-side armor: soaks damage before ``Health`` does.

    ``kind`` is ``'green'`` / ``'blue'`` and only picks the HUD colour -- both
    behave identically, so there is no second rule to keep in sync.  Absorb is
    total, not a fraction of the hit (see ``ARMOR_MAX``).
    """
    value: int = 0
    max_value: int = 200
    kind: str = "green"


@dataclass
class Powerup(Component):
    """Server-side timed buff.

    ``kind`` is ``'BERSERK'`` / ``'HASTE'`` / ``'INVULN'`` -- the same uppercase
    spellings the HUD matches on, so the snapshot carries it verbatim.  ``ticks``
    counts down in server ticks and the buff is gone at zero; a re-pickup
    refreshes it rather than stacking a second copy of the same effect.
    """
    kind: str = ""
    ticks: int = 0


@dataclass
class Keys(Component):
    """Per-player key bitmask (see ``shared.sector_map.KEY_BITS``).

    Bits: red = 0x01, yellow = 0x02, blue = 0x04.  A key is a normal pickup
    that never respawns on a timer -- the level restart puts it back on the map
    (design D9).
    """
    mask: int = 0


@dataclass
class Dash(Component):
    """Server-side dash state for a player.

    ``ticks`` counts down while the dash bonus speed is applied; ``cooldown``
    gates the next dash and is set by the dash start itself, which makes the
    start idempotent when the same input packet is processed twice.
    """
    ticks: int = 0        # ticks of dash speed remaining
    cooldown: int = 0     # ticks until the next dash is allowed


@dataclass
class Stats(Component):
    """Per-player match statistics, carried in every snapshot record.

    Counters are server-authoritative and survive a respawn (a death is not a
    reason to forget the match so far), so they are reset only when the party
    starts, never by ``_respawn_player``.  ``kills`` doubles as the frag count:
    PvP worlds spawn no enemies, so every kill there is player-vs-player.
    """
    kills: int = 0
    deaths: int = 0
    damage_dealt: int = 0
    damage_taken: int = 0
    shots_fired: int = 0
    shots_hit: int = 0
    items: int = 0
    secrets: int = 0


@dataclass
class Enemy(Component):
    """Server-side enemy (PvE)."""
    enemy_type: str = "soldier"
    ai_state: str = "idle"       # idle | chase | attack | dying | dead
    cooldown: int = 0            # attack cooldown ticks
    target_id: int = -1          # player_id being chased
    wander_tick: int = 0


@dataclass
class Corpse(Component):
    """Marker for a dead body that should fade / be recycled."""
    tick_left: int = 600


@dataclass
class Collider(Component):
    radius: float = 0.3


# Default downward acceleration for a ``Gravity`` component, in px/s^2.  It
# lives next to the component because the component's default must not be a
# second, silently different number from the world's fallback: a stale 640 here
# against 700 in ``server/game_data.py`` made a bare ``Gravity()`` override the
# constant, so the jump arc depended on which value happened to be read.
DEFAULT_GRAVITY_PX_PER_SEC2 = 700.0


@dataclass
class Gravity(Component):
    """Downward acceleration for an airborne actor.

    ``strength`` is in px per second squared, so the arc a jump traces is the
    same at any tick rate: the world integrates ``strength * dt * dt`` where
    ``dt`` is its own tick interval.  Gravity only acts while the actor is
    airborne -- a grounded actor is held on its support, and walking off a
    ledge is still a blocked step, not a fall (see ``GameWorld._update_vertical``).
    The server is the only writer.
    """
    enabled: bool = True
    strength: float = DEFAULT_GRAVITY_PX_PER_SEC2


@dataclass
class CollisionData(Component):
    """Vertical contact state for an actor.

    ``grounded`` is the flag the movement pass reads to decide whether the
    support constraint applies (walking) or only walls do (airborne).
    ``ground_z`` is the surface the actor last stood on; it is what the camera
    and the HUD height come from while the actor is back on the floor.
    """
    grounded: bool = True        # standing on a support surface
    ground_z: float = 0.0        # height of that surface
    collision_normal: tuple[float, float, float] = field(
        default_factory=lambda: (0.0, 1.0, 0.0)
    )  # last resolved contact normal (reserved; walls are handled in plan view)


@dataclass
class JumpState(Component):
    """Jump latch and cooldown for a player.

    ``jump_request`` is a one-shot: the network layer sets it when a PLAYER_INPUT
    packet carries ``INPUT_FLAG_JUMP`` (the client already sends a latched press
    edge), and the tick consumes it whether or not the jump was allowed.  A
    request that arrives mid-air is therefore discarded, not buffered until
    landing -- holding the key never bunny-hops.
    """
    can_jump: bool = True        # grounded and off cooldown
    jump_cooldown_ticks: int = 0  # ticks remaining before the next jump
    jump_request: bool = False    # one-shot press waiting for the next tick


@dataclass
class Sprite(Component):
    texture_id: int = 0


class EntityManager:
    def __init__(self):
        self._next_id: int = 1
        self._entities: dict[int, dict[type, Component]] = {}

    def create(self) -> int:
        eid = self._next_id
        self._next_id += 1
        self._entities[eid] = {}
        return eid

    def destroy(self, entity_id: int) -> None:
        self._entities.pop(entity_id, None)

    def add_component(self, entity_id: int, component: Component) -> None:
        self._entities[entity_id][type(component)] = component

    def get_component(self, entity_id: int, comp_type: type) -> Component | None:
        return self._entities.get(entity_id, {}).get(comp_type)

    def remove_component(self, entity_id: int, comp_type: type) -> None:
        entity = self._entities.get(entity_id)
        if entity:
            entity.pop(comp_type, None)

    def query(self, *comp_types: type) -> list[tuple[int, ...]]:
        result = []
        for eid, comps in self._entities.items():
            if all(ct in comps for ct in comp_types):
                result.append((eid, comps))
        return result

    def has(self, entity_id: int) -> bool:
        return entity_id in self._entities

    def all_entities(self) -> dict[int, dict[type, Component]]:
        return self._entities
