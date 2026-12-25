"""Server authoritative game world (px coordinates, ported from ROUT_II_III).

All positions are in pixel space (1 tile = 64 px, center of an empty cell
at ``tile * 64 + 32``).  Movement uses the ROUT_II_III smooth per-axis
``can_move`` sliding model instead of snapping to cell edges, which fixes
the weird player pushback in corners.
"""

from __future__ import annotations

import math
import random

from shared.components import (
    EntityManager, Position, Velocity, Rotation,
    Health, Player, Collider, WeaponComponent, Dash, Armor, Powerup, Keys,
    Stats, Gravity, CollisionData, JumpState,
)
from shared.map_data import GameMap, TILE
from shared.sector_map import (
    SectorMap, KEY_BITS, EYE_HEIGHT, ACTOR_HEIGHT,
    SCRIPT_DELETE, SCRIPT_DELETE_LINE, SCRIPT_SPAWN, SCRIPT_SPAWN_WALL,
    SCRIPT_TARGET_LINE,
    SCRIPT_TARGET_SECTOR, LineDef, SideDef, Vertex,
)
from shared.combat import (
    DEFAULT_TICK_RATE, USE_REASON_OK, USE_REASON_CODES,
    fps60_per_tick, ms_to_ticks, normalize_angle, tick_interval,
    validate_tick_rate,
)
from server.game_data import (
    PLAYER_RADIUS, PLAYER_MAX_HP, MOVE_SPEED_PX, DASH_SPEED_MULT,
    HASTE_SPEED_MULT, ENEMY_DB, ENEMY_RADIUS,
    ENEMY_DETECT_RANGE, ENEMY_ALERT_AOE, ENEMY_MELEE_COOLDOWN,
    MELEE_RANGE, SPAWN_POOL, EXIT_RADIUS,
    MAX_PLAYER_PROJ, MAX_ENEMY_PROJ, MAX_IMPACTS,
    BALL_SUB_STEP, ITEM_DB, ITEM_PICKUP_DIST,
    ARMOR_MAX, AMMO_KEYS, AMMO_MAX, WPN, DOOR_USE_DIST,
    corpse_lifetime, dash_cooldown_ticks, dash_ticks, door_close_ticks,
    door_hold_ticks, door_open_ticks, impact_ttl, infight_ticks,
    item_spec, max_move_step_px, pvp_match_ticks, ranged_db,
    JUMP_SPEED_PX_PER_SEC, GRAVITY_PX_PER_SEC2, jump_cooldown_ticks,
)
from server.weapons import _damage_enemy

# Enemy feel: how fast a body swings toward its target, in radians per second.
# Snapping ``pa`` to the exact bearing every tick read as a turret pivoting
# instantly, not a creature turning; this bounds the swing.  It lives here, not
# in ``game_data``, because ``game_data`` is edited live for balance tuning.
# Movement keeps its own unlimited heading, so only the visible facing is capped.
ENEMY_TURN_RATE = 1.0

# Reason codes for a refused "use" attempt (mirrors shared.combat).
USE_REASON_LOCKED = USE_REASON_CODES['locked']
# Radius (px) at which a point counts as being on a door segment: half a bullet
# sub-step, so a projectile stepping at BALL_SUB_STEP px cannot tunnel through a
# door's zero-thickness linedef.
DOOR_POINT_RADIUS = BALL_SUB_STEP * 0.5

# Sector special that marks a secret room (mirrors
# ``shared.text_map.SPECIAL_NAMES["секрет"]``).  The number only travels through
# the .mt1 geometry; the client already draws the map, so the server reads it
# to count and award a secret the first time a player steps inside one.
SECRET_SPECIAL = 9

# A portal exit is offset a fraction of a pixel into the destination room:
# ``portal_transform`` lands exactly one actor radius from the threshold, and
# a floating-point hair under that distance would make ``can_move_px`` reject
# the spawn as "inside the wall".
PORTAL_EXIT_MARGIN = 0.5

# Entity ids travel as uint16 in ``WORLD_STATE``.  A scenario spawn that would
# exceed the field is skipped instead of wrapping: a wrapped id would collide
# with a live entity, and an unguarded ``struct.pack`` would take the whole
# broadcast down with it.
MAX_WIRE_ID = 0xFFFF


def _spawn_px(spawns: list[tuple[float, float]]) -> tuple[float, float]:
    """Pick a pixel-space spawn (common for tile and sector maps)."""
    if not spawns:
        return 96.0, 96.0
    return random.choice(spawns)


def _turn_toward(current: float, target: float, max_step: float) -> float:
    """Rotate ``current`` toward ``target`` by at most ``max_step`` radians.

    Takes the shortest way around, so crossing the ``-pi``/``pi`` seam does not
    send the enemy the long way.  ``max_step`` is the per-tick budget from
    ``ENEMY_TURN_RATE``; the body pivots at that speed instead of snapping to
    the bearing the instant a target appears.
    """
    diff = (target - current + math.pi) % (2 * math.pi) - math.pi
    if diff > max_step:
        diff = max_step
    elif diff < -max_step:
        diff = -max_step
    return current + diff


def _angle_diff_signed(target: float, current: float) -> float:
    """Shortest signed turn from ``current`` to ``target``."""
    return (target - current + math.pi) % math.tau - math.pi


class GameWorld:
    def __init__(self, mode: str = 'pve',
                 game_map: GameMap | SectorMap | None = None,
                 tick_rate: int = DEFAULT_TICK_RATE,
                 ai_settings: dict | None = None):
        # One authoritative rate per world. Every tick-denominated duration and
        # px-per-tick speed is derived from it so changing --fps preserves real
        # time instead of silently shortening or stretching the game.
        self.tick_rate = validate_tick_rate(tick_rate)
        self.tick_interval = tick_interval(self.tick_rate)
        self.max_move_step_px = max_move_step_px(self.tick_rate)
        self.dash_ticks = dash_ticks(self.tick_rate)
        self.dash_cooldown_ticks = dash_cooldown_ticks(self.tick_rate)
        self.door_open_ticks = door_open_ticks(self.tick_rate)
        self.door_hold_ticks = door_hold_ticks(self.tick_rate)
        self.door_close_ticks = door_close_ticks(self.tick_rate)
        self.melee_cooldown_ticks = ms_to_ticks(
            ENEMY_MELEE_COOLDOWN, self.tick_rate)
        self.enemy_turn_step = ENEMY_TURN_RATE * self.tick_interval
        self.infight_ticks = infight_ticks(self.tick_rate)
        self.impact_ttl = impact_ttl(self.tick_rate)
        self.corpse_lifetime = corpse_lifetime(self.tick_rate)
        self.ranged_db = ranged_db(self.tick_rate)
        # Server-wide AI difficulty (speed, accuracy, reaction delay). Defaults
        # reproduce the original hardcoded AI exactly.
        self.ai_speed = 1.0
        self.ai_accuracy = 1.0
        self.ai_reaction_ticks = 0
        self.set_ai_settings(**(ai_settings or {}))

        self.entities = EntityManager()
        self.game_map = game_map if game_map is not None else GameMap()
        self.tick: int = 0
        self.mode: str = mode  # 'pve' or 'pvp'

        self.players: dict[int, int] = {}   # player_id -> entity_id
        self.spawn_points: list[tuple[float, float]] = self.game_map.spawn_px()
        self.open_spawns: list[tuple[float, float]] = self.game_map.open_points()

        # state objects for the protocol
        self.enemies: list[dict] = []
        self.bullets: list[dict] = []
        self.corpses: list[dict] = []
        self.impacts: list[dict] = []   # wall/enemy hit markers: {x, y, type, ttl}

        # Match lifecycle.  `playing` -> `over` happens once and is never
        # reversed within a world; while `over` the world is frozen (update()
        # returns early) but snapshots keep flowing so every client shows the
        # same final frame (match-end design D9).
        self.match_phase: str = 'playing'
        self.winner_id: int = 0
        # PvP clock in ticks; 0 (and unused) in PvE.
        self.pvp_match_ticks: int = (
            pvp_match_ticks(self.tick_rate) if mode == 'pvp' else 0)
        # Exit thing position (px) or None for a map without one -- such a map
        # stays endless (spec: map without exit never finishes by exit).
        self.exit_pos: tuple[float, float] | None = self._read_exit_pos()
        # Secret bookkeeping: total secret sectors on the map, and per-player
        # set of sector ids already counted so re-entry never double-counts.
        self.secrets_total: int = self._count_secrets()
        self._secrets_found: dict[int, set[int]] = {}
        # Where a player joined the map.  This is the point they come back to:
        # respawning on a random `spawn_points` entry would put a respawned
        # player somewhere the camera never looked, which reads as a teleport into
        # an empty corner rather than as a return to the fight.
        self._player_start: dict[int, tuple[float, float]] = {}
        self._enemy_id_seq = 0
        self._impact_seq = 0
        # Pickups placed on the map. A taken item keeps its record and waits out
        # ``respawn`` -- dropping it would lose the position it has to come back
        # to, which is the only reason it was there.
        self.items: list[dict] = []
        self._item_id_seq = 0
        # Items are map geometry, not a wave: unlike enemies they must be there
        # before the first player joins, and they do not depend on there being
        # anyone in the party at all (a PvP party picks them up too).
        self.spawn_items_from_map()

        # Door runtime state, keyed by linedef index.  The map itself stays
        # immutable and shareable between parties: phase/progress/hold all live
        # here, never on LineDef.flags (design D2).
        self.doors: dict[int, dict] = {}
        self._blocked_doors: frozenset[int] = frozenset()
        # Rising-edge tracking for the "use" bit (input is 25 Hz, tick 20 Hz).
        self._use_held: dict[int, bool] = {}
        # Last "use" decision per player_id, for the advisory snapshot byte.
        self._use_reason: dict[int, int] = {}
        # Bot player IDs (server-controlled).  No network session owns them.
        self.bot_ids: set[int] = set()
        self._bot_respawn: dict[int, int] = {}
        self._bot_fire_seq: dict[int, int] = {}
        self._bot_ai: dict[int, dict] = {}
        self._init_doors()

        # Linear portals: a symmetric pair of linedefs of any sidedness.  The map is
        # immutable and shared between parties, so both the partner table and
        # each line frame are built once per world, not per tick/sub-step.
        portal_lister = getattr(self.game_map, 'portal_pairs', None)
        self._portal_pairs: dict[int, int] = (
            portal_lister() if portal_lister is not None else {})
        self._portal_frames: dict[int, tuple] = {}
        self._portal_front_signs: dict[int, int] = {}
        line_frame = getattr(self.game_map, '_line_frame', None)
        front_sign = getattr(self.game_map, '_line_front_sign', None)
        for li in self._portal_pairs:
            frame = line_frame(li, self.game_map.linedefs,
                               self.game_map.verts) if line_frame else None
            if frame is not None:
                self._portal_frames[li] = frame
                if front_sign is not None:
                    self._portal_front_signs[li] = front_sign(li, frame)
        self._portal_used: set[int] = set()

        # Map scripts (condition -> action).  Compiled once per world: the map
        # is immutable and shared between parties, and a map without scripts
        # pays a single empty-list test on the hot path.  State is per player
        # entity and re-seeded on join/respawn so neither the starting spot nor
        # a teleport counts as a crossing.
        self._scripts: list[dict] = self._compile_scripts()
        self._script_line_side: dict[int, list[int]] = {}
        self._script_sector_inside: dict[int, list[int]] = {}
        self._script_moves: dict[int, list[tuple[float, float, float, float]]] = {}
        self._script_portals: dict[int, set[int]] = {}

    def set_ai_settings(self, speed: float = 1.0, accuracy: float = 1.0,
                        reaction_ms: int = 0) -> None:
        """Apply server-wide AI difficulty live, without changing spawn data."""
        self.ai_speed = max(0.5, min(2.0, float(speed)))
        self.ai_accuracy = max(0.5, min(2.0, float(accuracy)))
        reaction_ms = max(0, min(1000, int(reaction_ms)))
        # ms_to_ticks has a "at least one tick" floor for cooldowns; reaction
        # 0 ms must mean *no* delay, so bypass the floor at zero.
        self.ai_reaction_ticks = (
            ms_to_ticks(reaction_ms, self.tick_rate) if reaction_ms else 0)

    # ------------------------------------------------------------------
    #  Map scripts: compile + per-player state
    # ------------------------------------------------------------------
    def _compile_scripts(self) -> list[dict]:
        """Validate authored scenarios once and freeze them in a fast form.

        A map is validated before a party starts, but the world still drops a
        script it cannot execute instead of trusting the data: one malformed
        record must not take the tick down.  The enriched form carries the
        precomputed line frame so the crossing test does not rebuild it every
        tick, and the target sector index for the inside/outside test.
        """
        authored = getattr(self.game_map, 'scripts', None) or []
        if not authored:
            return []
        linedefs = getattr(self.game_map, 'linedefs', None)
        verts = getattr(self.game_map, 'verts', None)
        sectors = getattr(self.game_map, 'sectors', None)
        line_frame = getattr(self.game_map, '_line_frame', None)
        sectors_at = getattr(self.game_map, 'sectors_at', None)
        floor_under = getattr(self.game_map, 'floor_under', None)
        support_at = getattr(self.game_map, 'support_at', None)
        things = getattr(self.game_map, 'things', None) or []

        out: list[dict] = []
        for i, sc in enumerate(authored):
            if getattr(sc, 'cond', None) != 'cross':
                continue
            action = getattr(sc, 'action', None)
            entry = {
                'kind': None,
                'target': getattr(sc, 'target', -1),
                'frame': None,
                'action': action,
                'obj_type': getattr(sc, 'obj_type', ''),
                'x': 0.0,
                'y': 0.0,
                'thing': getattr(sc, 'thing', -1),
            }
            kind = getattr(sc, 'target_kind', None)
            if kind == SCRIPT_TARGET_LINE:
                if (linedefs is None or verts is None or line_frame is None
                        or not 0 <= entry['target'] < len(linedefs)):
                    continue
                frame = line_frame(entry['target'], linedefs, verts)
                if frame is None:
                    continue
                entry['kind'] = 'line'
                entry['frame'] = frame
            elif kind == SCRIPT_TARGET_SECTOR:
                if (sectors is None
                        or not 0 <= entry['target'] < len(sectors)):
                    continue
                entry['kind'] = 'sector'
            else:
                continue

            if action == SCRIPT_SPAWN:
                if (entry['obj_type'] not in ENEMY_DB
                        and entry['obj_type'] not in ITEM_DB):
                    continue
                x = float(getattr(sc, 'x', 0.0))
                y = float(getattr(sc, 'y', 0.0))
                if not (math.isfinite(x) and math.isfinite(y)):
                    continue
                # Spawn point: an ordinary floor with ACTOR_HEIGHT clearance,
                # the same rule a thing placement must satisfy.  The point may
                # sit in ANY ordinary sector (a script spawning inside a nested
                # room is valid, e.g. sector1.mts line-4 soldier in room 2);
                # only pure void / a floating slab without a host are refused.
                if sectors_at is not None and sectors is not None:
                    ids = sectors_at(x, y)
                    if not ids or all(sectors[i].floating for i in ids):
                        continue
                    host = next(i for i in ids if not sectors[i].floating)
                    if (floor_under is not None and support_at is not None
                            and support_at(x, y, floor_under(x, y),
                                           allow_platforms=False) is None):
                        continue
                    # the floor must belong to the host sector's plane
                    if floor_under is not None:
                        fz = floor_under(x, y)
                        if fz is None or not math.isfinite(fz):
                            continue
                entry['x'], entry['y'] = x, y
            elif action == SCRIPT_DELETE:
                if not 0 <= entry['thing'] < len(things):
                    continue
            elif action == SCRIPT_DELETE_LINE:
                if linedefs is None or not 0 <= entry['thing'] < len(linedefs):
                    continue
            elif action == SCRIPT_SPAWN_WALL:
                x = float(getattr(sc, 'x', 0.0))
                y = float(getattr(sc, 'y', 0.0))
                x2 = float(getattr(sc, 'x2', 0.0))
                y2 = float(getattr(sc, 'y2', 0.0))
                if not (math.isfinite(x) and math.isfinite(y)
                        and math.isfinite(x2) and math.isfinite(y2)):
                    continue
                if (x, y) == (x2, y2):
                    continue
                mid_x, mid_y = (x + x2) * 0.5, (y + y2) * 0.5
                if sectors_at is not None and sectors is not None:
                    ids = sectors_at(mid_x, mid_y)
                    if not ids or all(sectors[i].floating for i in ids):
                        continue
                entry['x'], entry['y'], entry['x2'], entry['y2'] = x, y, x2, y2
                entry['script_index'] = i
            else:
                continue
            out.append(entry)
        return out

    @staticmethod
    def _script_side(frame: tuple, x: float, y: float) -> int:
        """Signed side of a line frame: +1 normal side, -1 other, 0 on it."""
        ax, ay, _tx, _ty, nx, ny, _length = frame
        d = (x - ax) * nx + (y - ay) * ny
        if d > 1e-9:
            return 1
        if d < -1e-9:
            return -1
        return 0

    def _script_seed_state(self, eid: int) -> None:
        """Seed side/inside state from the current position without firing.

        Join and respawn land a player somewhere; a script must not read that
        landing as "crossed" or "entered".  Teleports use the same rule for the
        sector target (see ``_update_scripts``): the destination is state, not
        an event.
        """
        if not self._scripts:
            return
        pos = self.entities.get_component(eid, Position)
        if pos is None:
            return
        sides = [0] * len(self._scripts)
        inside = [0] * len(self._scripts)
        find_sector = getattr(self.game_map, 'find_sector_at', None)
        for i, sc in enumerate(self._scripts):
            if sc['kind'] == 'line':
                sides[i] = self._script_side(sc['frame'], pos.x, pos.y)
            elif find_sector is not None:
                inside[i] = 1 if find_sector(pos.x, pos.y) == sc['target'] else 0
        self._script_line_side[eid] = sides
        self._script_sector_inside[eid] = inside

    def _record_script_step(self, eid: int, x0: float, y0: float,
                            x1: float, y1: float) -> None:
        moves = self._script_moves.get(eid)
        if moves is None:
            self._script_moves[eid] = [(x0, y0, x1, y1)]
        else:
            moves.append((x0, y0, x1, y1))

    def _update_scripts(self) -> None:
        """Fire scenarios once per actual crossing, after this tick's movement.

        Line targets use the swept sub-steps, so a dash that covers 75 px in a
        tick still produces a crossing instead of jumping over the line.  A
        sector target fires on outside -> inside only: standing still or
        walking around inside changes nothing.  Dead players trigger nothing,
        and enemies are not even considered.
        """
        if not self._scripts:
            return
        find_sector = getattr(self.game_map, 'find_sector_at', None)
        for pid, eid in self.players.items():
            pos = self.entities.get_component(eid, Position)
            hp = self.entities.get_component(eid, Health)
            if pos is None or hp is None or hp.value <= 0:
                continue
            sides = self._script_line_side.get(eid)
            inside = self._script_sector_inside.get(eid)
            if sides is None or inside is None:
                self._script_seed_state(eid)
                continue
            moves = self._script_moves.get(eid, ())
            ports = self._script_portals.get(eid, set())
            fired: list[dict] = []
            for i, sc in enumerate(self._scripts):
                if sc['kind'] == 'line':
                    crossed = sc['target'] in ports
                    frame = sc['frame']
                    if not crossed:
                        crossed = SectorMap.script_crossed(
                            frame, moves, self._script_line_side.get(eid, []),
                            i)
                    if crossed:
                        fired.append(sc)
                    side_now = self._script_side(frame, pos.x, pos.y)
                    if side_now != 0:
                        sides[i] = side_now
                elif find_sector is not None:
                    now = 1 if find_sector(pos.x, pos.y) == sc['target'] else 0
                    # A portal lands the player somewhere else; that landing is
                    # not an entrance, so the inside flag is updated silently.
                    if now and not inside[i] and not ports:
                        fired.append(sc)
                    inside[i] = now
            for sc in fired:
                self._apply_script(sc)

    @staticmethod
    def _script_cross_within(frame: tuple, x0: float, y0: float,
                             x1: float, y1: float,
                             s0: int, s1: int) -> bool:
        """Is the movement segment's intersection inside the linedef?

        A sign change alone would also fire for a player walking past the
        extension of a short line; ``u`` in ``[0, 1]`` pins the crossing to the
        authored segment.
        """
        ax, ay, tx, ty, _nx, _ny, length = frame
        den = s0 - s1
        if abs(den) <= 1e-12:
            return False
        f = s0 / den
        if f < 0.0 or f > 1.0:
            return False
        hx = x0 + (x1 - x0) * f
        hy = y0 + (y1 - y0) * f
        u = ((hx - ax) * tx + (hy - ay) * ty) / length
        return 0.0 <= u <= 1.0

    def _apply_script(self, sc: dict) -> None:
        if sc['action'] == SCRIPT_SPAWN:
            if sc['obj_type'] in ENEMY_DB:
                self._add_enemy(sc['obj_type'], sc['x'], sc['y'],
                                random.uniform(0, 2 * math.pi))
            elif self._item_id_seq < MAX_WIRE_ID:
                self._add_item(sc['obj_type'], sc['x'], sc['y'])
        elif sc['action'] == SCRIPT_DELETE:
            self._delete_thing(sc['thing'])
        elif sc['action'] == SCRIPT_DELETE_LINE:
            if self.game_map is not None:
                delete_line = getattr(self.game_map, 'delete_script_line', None)
                if delete_line is not None:
                    delete_line(sc['thing'])
        elif sc['action'] == SCRIPT_SPAWN_WALL:
            if self.game_map is not None:
                self.game_map.spawn_script_wall(sc)

    def _add_script_wall(self, sc: dict) -> None:
        """Insert a one-sided wall segment authored by a spawn_wall script.

        The wall is real map geometry (a one-sided linedef with its front
        sidedef facing the sector under the wall's midpoint), so movement,
        sight, hitscan and projectiles treat it as a wall immediately; the
        client receives it in the next map snapshot. ``origin_script`` marks
        the linedef so a later script edit can retarget it; the record is not
        a thing and never enters the thing lists.
        """
        if not self.game_map or not hasattr(self.game_map, 'linedefs'):
            return
        x1, y1, x2, y2 = sc['x'], sc['y'], sc.get('x2', 0.0), sc.get('y2', 0.0)
        if (x1, y1) == (x2, y2):
            return
        mid_x, mid_y = (x1 + x2) * 0.5, (y1 + y2) * 0.5
        host = self.game_map.find_sector_at(mid_x, mid_y)
        if host is None or host < 0:
            return
        if getattr(self.game_map.sectors[host], 'floating', False):
            return
        sides = self.game_map.sidedefs
        front = len(sides)
        sides.append(SideDef(upper='', mid='wall', lower='', x_off=0, y_off=0,
                             sector=host))
        ld = LineDef(v1=-1, v2=-1, front=front, back=-1,
                     origin_script=sc.get('script_index', -1))
        # endpoints: store world coords on the linedef as runtime-only tags
        # (the renderer reads linedef geometry from vertices; for a script
        # wall we add two throwaway vertices at the end of the vertex list).
        verts = self.game_map.verts
        ld.v1, ld.v2 = len(verts), len(verts) + 1
        verts.append(Vertex(x1, y1))
        verts.append(Vertex(x2, y2))
        self.game_map.linedefs.append(ld)
        self.game_map.invalidate()
        self._script_wall_lines = getattr(self, '_script_wall_lines', []) + [len(self.game_map.linedefs) - 1]

    def _delete_thing(self, thing: int) -> None:
        """Remove a map-placed entity without a death animation or a corpse.

        Only records that came from the map are eligible (``origin_thing``);
        a script cannot delete an entity another script spawned.  The record
        stays in its list, hidden by ``a = False``, so the existing wave reset
        can bring it back exactly like a taken pickup.
        """
        for en in self.enemies:
            if en.get('origin_thing') == thing and en['a']:
                en['a'] = False
                en['dying'] = 0
                en['d_flash'] = 0
                en['alert'] = False
                en['attack_from'] = None
                en['attack_ticks'] = 0
                return
        for it in self.items:
            if it.get('origin_thing') == thing and it['a']:
                it['a'] = False
                return

    # ------------------------------------------------------------------
    #  Player management
    # ------------------------------------------------------------------
    def add_player(self, player_id: int, name: str) -> int:
        eid = self.entities.create()
        sx, sy = _spawn_px(self.spawn_points)

        self.entities.add_component(
            eid, Position(sx, sy, self._ground_z(sx, sy)))
        self.entities.add_component(eid, Velocity(0.0, 0.0))
        self.entities.add_component(eid, Rotation(random.uniform(0, 2 * math.pi)))
        self.entities.add_component(eid, Health(PLAYER_MAX_HP, PLAYER_MAX_HP))
        self.entities.add_component(eid, Player(player_id, name, state=0))
        self.entities.add_component(eid, Collider(PLAYER_RADIUS))
        self.entities.add_component(eid, WeaponComponent())
        self.entities.add_component(eid, Dash())
        # Vertical physics: grounded by default (standing on the spawn support).
        # Jump is player-only for now; enemies keep their step-only movement.
        self.entities.add_component(eid, Gravity())
        self.entities.add_component(eid, CollisionData(grounded=True,
                                                       ground_z=self._ground_z(sx, sy)))
        self.entities.add_component(eid, JumpState())
        # Zeroed, not defaulted to a full kit: a player who has never seen an
        # armor pickup must not start the map wearing one.
        self.entities.add_component(eid, Armor())
        self.entities.add_component(eid, Powerup())
        # No keys at spawn: a locked door has to be found, not started behind.
        self.entities.add_component(eid, Keys())
        # Zeroed match stats: they accumulate on the server for the whole match
        # and are reset only by starting a party, never by a respawn.
        self.entities.add_component(eid, Stats())

        self.players[player_id] = eid
        self._player_start[player_id] = (sx, sy)
        self._secrets_found[player_id] = set()
        self._script_seed_state(eid)
        return eid

    def remove_player(self, player_id: int) -> None:
        eid = self.players.pop(player_id, None)
        self._player_start.pop(player_id, None)
        self._use_reason.pop(player_id, None)
        self._secrets_found.pop(player_id, None)
        if eid is not None:
            self._script_line_side.pop(eid, None)
            self._script_sector_inside.pop(eid, None)
            self._script_moves.pop(eid, None)
            self._script_portals.pop(eid, None)
            self.entities.destroy(eid)
            self._use_held.pop(eid, None)

    def get_player_entity(self, player_id: int) -> int | None:
        return self.players.get(player_id)

    # ------------------------------------------------------------------
    #  Match lifecycle (exit / PvP clock / freeze) and stats bookkeeping
    # ------------------------------------------------------------------
    def _read_exit_pos(self) -> tuple[float, float] | None:
        """Position of the map's `exit` thing, or None when there is none."""
        things = getattr(self.game_map, 'things', None)
        if not things:
            return None
        for t in things:
            if getattr(t, 'type', None) in ('exit', 'E'):
                return (float(t.x), float(t.y))
        return None

    def _count_secrets(self) -> int:
        """Number of sectors flagged as a secret on the map."""
        sectors = getattr(self.game_map, 'sectors', None)
        if not sectors:
            return 0
        return sum(1 for s in sectors if getattr(s, 'special', 0) == SECRET_SPECIAL)

    def _sector_special_at(self, x: float, y: float) -> int:
        finder = getattr(self.game_map, 'find_sector_at', None)
        sectors = getattr(self.game_map, 'sectors', None)
        if finder is None or not sectors:
            return 0
        sid = finder(x, y)
        if sid is None or sid < 0 or sid >= len(sectors):
            return 0
        return getattr(sectors[sid], 'special', 0)

    def _sector_id_at(self, x: float, y: float) -> int:
        finder = getattr(self.game_map, 'find_sector_at', None)
        if finder is None:
            return -1
        sid = finder(x, y)
        return -1 if sid is None else sid

    def get_match_state(self) -> dict:
        """Trailing match block for WORLD_STATE (phase/winner/clock/secrets)."""
        if self.mode == 'pvp':
            time_left = max(0, self.pvp_match_ticks) // self.tick_rate
        else:
            time_left = 0
        return {
            'phase': self.match_phase,
            'winner_id': self.winner_id & 0xFFFF,
            'time_left': min(0xFFFF, time_left),
            'secrets_total': self.secrets_total & 0xFFFF,
        }

    def _update_match(self) -> None:
        """Advance the match clock / exit check while the match is playing."""
        if self.match_phase != 'playing':
            return
        if self.mode == 'pvp':
            if self.pvp_match_ticks > 0:
                self.pvp_match_ticks -= 1
            if self.pvp_match_ticks <= 0:
                self._end_match()
            return
        # PvE: a LIVING player inside the exit radius finishes the level.  A
        # dead body on the exit does not (spec scenario "мёртвый на выходе").
        if self.exit_pos is None:
            return
        ex, ey = self.exit_pos
        for _pid, eid in self.players.items():
            pos = self.entities.get_component(eid, Position)
            hp = self.entities.get_component(eid, Health)
            if pos is None or hp is None or hp.value <= 0:
                continue
            if math.hypot(pos.x - ex, pos.y - ey) <= EXIT_RADIUS:
                self._end_match()
                return

    def _end_match(self) -> None:
        self.match_phase = 'over'
        if self.mode != 'pvp':
            self.winner_id = 0
            return
        # Most frags wins; an equal top count is a draw (winner_id 0).  In PvP
        # worlds no enemies are spawned, so every kill here is player-vs-player.
        best = -1
        winner = 0
        tie = False
        for pid, eid in self.players.items():
            st = self.entities.get_component(eid, Stats)
            kills = st.kills if st is not None else 0
            if kills > best:
                best = kills
                winner = pid
                tie = False
            elif kills == best:
                tie = True
        self.winner_id = 0 if tie else winner

    def _update_secrets(self) -> None:
        """Award a secret the first time a live player stands in a secret sector."""
        if self.mode != 'pve' or self.secrets_total <= 0:
            return
        for pid, eid in self.players.items():
            pos = self.entities.get_component(eid, Position)
            hp = self.entities.get_component(eid, Health)
            if pos is None or hp is None or hp.value <= 0:
                continue
            sid = self._sector_id_at(pos.x, pos.y)
            if sid < 0 or self._sector_special_at(pos.x, pos.y) != SECRET_SPECIAL:
                continue
            found = self._secrets_found.setdefault(pid, set())
            if sid in found:
                continue
            found.add(sid)
            self.note_secret(eid)

    # --- stat bookkeeping (entity-id based except where noted) ----------
    def _stats(self, eid: int) -> Stats | None:
        return self.entities.get_component(eid, Stats)

    def note_shot_fired(self, eid: int) -> None:
        st = self._stats(eid)
        if st is not None:
            st.shots_fired += 1

    def note_shot_hit(self, eid: int) -> None:
        st = self._stats(eid)
        if st is not None:
            st.shots_hit += 1

    def note_kill(self, eid: int) -> None:
        st = self._stats(eid)
        if st is not None:
            st.kills += 1

    def note_death(self, eid: int) -> None:
        st = self._stats(eid)
        if st is not None:
            st.deaths += 1

    def note_damage_dealt(self, eid: int, dmg: int) -> None:
        st = self._stats(eid)
        if st is not None and dmg > 0:
            st.damage_dealt += int(dmg)

    def note_damage_taken(self, eid: int, dmg: int) -> None:
        st = self._stats(eid)
        if st is not None and dmg > 0:
            st.damage_taken += int(dmg)

    def note_item(self, eid: int) -> None:
        st = self._stats(eid)
        if st is not None:
            st.items += 1

    def note_secret(self, eid: int) -> None:
        st = self._stats(eid)
        if st is not None:
            st.secrets += 1

    # ------------------------------------------------------------------
    #  PvE enemy spawning (called once per wave or on game start)
    # ------------------------------------------------------------------
    def spawn_enemies(self, count: int) -> None:
        occupied = {(int(e['x']) // int(TILE), int(e['y']) // int(TILE))
                    for e in self.enemies}
        free = [p for p in self.open_spawns
                if (int(p[0]) // TILE, int(p[1]) // TILE) not in occupied]
        if not free:
            free = list(self.open_spawns)
        for _ in range(count):
            if not free:
                break
            sx, sy = random.choice(free)
            free.remove((sx, sy))
            etype = random.choice(SPAWN_POOL)
            self._add_enemy(etype, sx, sy, random.uniform(0, 2 * math.pi))

    def _add_enemy(self, etype: str, x: float, y: float, angle: float,
                   tick_rate: int | None = None,
                   origin_thing: int | None = None) -> bool:
        # The id is a uint16 on the wire; at the ceiling the spawn is skipped
        # rather than wrapped, because a wrapped id aliases a live enemy in
        # every client and ``struct.pack`` would fail the whole snapshot.
        if self._enemy_id_seq >= MAX_WIRE_ID:
            return False
        rate = self.tick_rate if tick_rate is None else validate_tick_rate(tick_rate)
        db = ENEMY_DB[etype]
        self._enemy_id_seq += 1
        self.enemies.append({
            'id': self._enemy_id_seq,
            'x': x,
            'y': y,
            't': etype,
            'hp': db['hp'],
            'max_hp': db['hp'],
            'spd': fps60_per_tick(db['spd'], rate),
            'col': db['col'],
            'a': True,
            'dying': 0,
            'anim_frame': 0,
            'anim_state': 0,
            'stun': 0,
            'alert': False,
            'pa': angle,
            'ls': 0,
            'd_flash': 0,
            'spawn_x': x,
            'spawn_y': y,
            'spawn_pa': angle,
            # Support height (host floor at spawn; enemies may step onto a
            # reachable slab). Sent in the enemy wire record so the renderer
            # projects the model from its own floor, not from the camera's.
            'z': self._ground_z(x, y),
            'spawn_z': self._ground_z(x, y),
            'attack_from': None,
            'attack_ticks': 0,
            'react_key': None,
            'react_left': 0,
            # Index into the map's ``things`` for map-placed enemies; a
            # scenario "delete" may only remove those, never a spawned one.
            'origin_thing': origin_thing,
        })
        return True

    def spawn_enemies_from_map(self) -> int:
        """Spawn every enemy placed on the map (``SectorMap.things``).

        The editor's thing palette writes the engine's enemy type name
        (``soldier``, ``imp``, …), which matches the ``ENEMY_DB`` keys, so a
        placement in the .mts file becomes exactly one server enemy at that
        point with its set facing angle.  Returns the number spawned.
        """
        things = getattr(self.game_map, 'things', None)
        if not things:
            return 0
        count = 0
        for ti, t in enumerate(things):
            itype = getattr(t, 'type', None)
            if itype not in ENEMY_DB:
                continue
            if self._add_enemy(itype, float(t.x), float(t.y),
                               float(getattr(t, 'angle', 0.0)),
                               origin_thing=ti):
                count += 1
        return count

    # ------------------------------------------------------------------
    #  Item spawning (called once per wave or on game start)
    # ------------------------------------------------------------------
    def spawn_items_from_map(self) -> int:
        """Spawn every pickup placed on the map (``SectorMap.things``).

        The editor's thing palette offers items (``med``, ``amm``, ``wpn_*``,
        armor, powerups) from the same list it offers enemies from, so a .mts
        can carry both.  They are two different dictionaries: this one reads
        ``ITEM_DB``, ``spawn_enemies_from_map`` reads ``ENEMY_DB``, and each
        ignores the other's names.  Anything the editor can place and neither
        table knows is dropped -- that includes ``player1`` and ``exit``, which
        are markers and are handled by the map loader.

        Returns the number spawned.
        """
        things = getattr(self.game_map, 'things', None)
        if not things:
            return 0
        count = 0
        for ti, t in enumerate(things):
            itype = getattr(t, 'type', None)
            if itype not in ITEM_DB:
                continue
            if self._add_item(itype, float(t.x), float(t.y),
                              origin_thing=ti):
                count += 1
        return count

    def _add_item(self, itype: str, x: float, y: float,
                  origin_thing: int | None = None) -> bool:
        """Add one pickup record; ``origin_thing`` marks a map placement.

        The id is a uint16 on the wire, so an exhausted counter skips the
        spawn instead of aliasing another item or breaking the snapshot.
        """
        if itype not in ITEM_DB or self._item_id_seq >= MAX_WIRE_ID:
            return False
        self._item_id_seq += 1
        self.items.append({
            'id': self._item_id_seq,
            'x': float(x),
            'y': float(y),
            't': itype,
            'a': True,
            # Index into ``things`` for map-placed items; ``None`` for an item
            # created by a scenario, which no scenario may delete.
            'origin_thing': origin_thing,
        })
        return True

    # ------------------------------------------------------------------
    #  Doors (runtime state machine) + dynamic blocking
    # ------------------------------------------------------------------
    def _init_doors(self) -> None:
        """Build the door table from the map. No-op for maps without doors."""
        self.doors = {}
        lister = getattr(self.game_map, 'door_linedefs', None)
        if lister is None:
            return
        for li in lister():
            self.doors[li] = {
                'li': li,
                'phase': 'closed',   # closed | opening | open | closing
                'progress': 0.0,     # 0.0 shut ... 1.0 fully open
                'hold': 0,           # ticks left fully open before reclosing
                'lock': self.game_map.door_lock(li),  # None | 'red'|'yellow'|'blue'
            }
        self._refresh_blocked_doors()

    def _refresh_blocked_doors(self) -> None:
        """Recompute the dynamic block set: every door not fully open.

        A door blocks while it is shut OR moving (opening/closing): only at
        ``progress == 1.0`` is it a passable portal, so a player cannot slip
        through a half-open door and nothing gets caught as it shuts.
        """
        self._blocked_doors = frozenset(
            li for li, d in self.doors.items() if d['progress'] < 1.0)

    def _update_doors(self) -> None:
        if not self.doors:
            return
        for d in self.doors.values():
            phase = d['phase']
            if phase == 'opening':
                d['progress'] += 1.0 / self.door_open_ticks
                if d['progress'] >= 1.0:
                    d['progress'] = 1.0
                    d['phase'] = 'open'
                    d['hold'] = self.door_hold_ticks
            elif phase == 'open':
                d['hold'] -= 1
                if d['hold'] <= 0:
                    # Never shut on an actor standing in the gap: wait another
                    # full hold window instead (Doom door behaviour).
                    if self._door_obstructed(d['li']):
                        d['hold'] = self.door_hold_ticks
                    else:
                        d['phase'] = 'closing'
            elif phase == 'closing':
                if self._door_obstructed(d['li']):
                    d['phase'] = 'opening'
                else:
                    d['progress'] -= 1.0 / self.door_close_ticks
                    if d['progress'] <= 0.0:
                        d['progress'] = 0.0
                        d['phase'] = 'closed'
            # 'closed': nothing to do.
        self._refresh_blocked_doors()

    def _door_obstructed(self, li: int) -> bool:
        """True when a live actor sits in the door's gap (blocks closing)."""
        blocked = {li}
        door_hit = getattr(self.game_map, 'door_hit_px', None)
        if door_hit is None:
            return False
        for _pid, eid in self.players.items():
            pos = self.entities.get_component(eid, Position)
            hp = self.entities.get_component(eid, Health)
            if pos is not None and hp is not None and hp.value > 0:
                if door_hit(pos.x, pos.y, PLAYER_RADIUS + 2, blocked):
                    return True
        for en in self.enemies:
            if en['a'] and en['hp'] > 0:
                if door_hit(en['x'], en['y'], ENEMY_RADIUS + 2, blocked):
                    return True
        return False

    def _door_closest(self, li: int, x: float, y: float) -> tuple[float, float, float]:
        """Closest point on door linedef ``li`` to (x, y), and its distance."""
        ld = self.game_map.linedefs[li]
        verts = self.game_map.verts
        v1 = verts[ld.v1]
        v2 = verts[ld.v2]
        dx = v2.x - v1.x
        dy = v2.y - v1.y
        l2 = dx * dx + dy * dy
        if l2 <= 0.0:
            return v1.x, v1.y, math.hypot(x - v1.x, y - v1.y)
        t = ((x - v1.x) * dx + (y - v1.y) * dy) / l2
        if t < 0.0:
            t = 0.0
        elif t > 1.0:
            t = 1.0
        cx = v1.x + t * dx
        cy = v1.y + t * dy
        return cx, cy, math.hypot(x - cx, y - cy)

    def _player_keys(self, eid: int) -> int:
        keys = self.entities.get_component(eid, Keys)
        return keys.mask if keys is not None else 0

    def apply_use_input(self, eid: int, pressed: bool) -> None:
        """React to the rising edge of the "use" bit (input is 25 Hz)."""
        prev = self._use_held.get(eid, False)
        self._use_held[eid] = pressed
        if pressed and not prev:
            self.try_use(eid)

    def apply_jump_input(self, eid: int, jump: bool) -> None:
        """Latch a jump request.  Consumed by ``_update_vertical`` on the tick."""
        if not jump:
            return
        js = self.entities.get_component(eid, JumpState)
        if js is not None:
            js.jump_request = True

    def try_use(self, eid: int) -> int:
        """Open (or re-hold) the nearest door ahead; return the reason code.

        Picks the closest door whose nearest point is within ``DOOR_USE_DIST``
        of the player AND lies in front of them (positive dot with facing),
        then checks its lock against the player's key mask.  A refused attempt
        returns a reason (advisory, shown to the client) and changes nothing.
        """
        pl = self.entities.get_component(eid, Player)
        pos = self.entities.get_component(eid, Position)
        rot = self.entities.get_component(eid, Rotation)
        if pl is None or pos is None or rot is None:
            return USE_REASON_OK
        hp = self.entities.get_component(eid, Health)
        if hp is not None and hp.value <= 0:
            return USE_REASON_OK
        if not self.doors:
            return USE_REASON_OK

        fx = math.cos(rot.angle)
        fy = math.sin(rot.angle)
        best = None
        best_d = DOOR_USE_DIST
        for li in self.doors:
            cx, cy, d = self._door_closest(li, pos.x, pos.y)
            if d >= best_d:
                continue
            # In front: the door's nearest point is ahead of the player.
            if (cx - pos.x) * fx + (cy - pos.y) * fy <= 0.0:
                continue
            best = li
            best_d = d
        if best is None:
            return USE_REASON_OK

        d = self.doors[best]
        lock = d['lock']
        if lock is not None:
            bit = KEY_BITS.get(lock, 0)
            if not (self._player_keys(eid) & bit):
                self._use_reason[pl.player_id] = USE_REASON_LOCKED
                return USE_REASON_LOCKED
        # Open it, or restart the hold if it is already open/opening.
        if d['phase'] == 'open':
            d['hold'] = self.door_hold_ticks
        elif d['phase'] != 'opening':
            d['phase'] = 'opening'
        self._use_reason[pl.player_id] = USE_REASON_OK
        self._refresh_blocked_doors()
        return USE_REASON_OK

    def get_use_reason(self, player_id: int) -> int:
        return self._use_reason.get(player_id, USE_REASON_OK)

    def get_door_states(self) -> list[dict]:
        """Sparse snapshot: only NON-closed doors (a silent door = closed)."""
        return [
            {'li': li, 'progress': int(round(d['progress'] * 255))}
            for li, d in self.doors.items() if d['phase'] != 'closed'
        ]

    # --- dynamic-blocking wrappers (design D3: one passability rule) --------
    def can_move_px(self, x: float, y: float, r: float) -> bool:
        if self._blocked_doors:
            return self.game_map.can_move_px(x, y, r, self._blocked_doors)
        return self.game_map.can_move_px(x, y, r)

    def can_move_air_px(self, x: float, y: float, r: float,
                        feet_z: float, height: float) -> bool:
        """Airborne passability, including the dynamic door set.

        Airborne actors use the volume test of ``can_move_air_px`` instead of
        the floor-step rule of ``can_move_px`` (a jump must be able to reach a
        ledge taller than ``STEP_HEIGHT``), but the door set must still block
        them: it is the same "one passability rule" as walking.  Flat maps have
        no heights, so their plan-view answer is the whole answer.
        """
        air = getattr(self.game_map, "can_move_air_px", None)
        if air is None:
            return self.can_move_px(x, y, r)
        if self._blocked_doors:
            return air(x, y, r, feet_z, height, self._blocked_doors)
        return air(x, y, r, feet_z, height)

    def has_los_px(self, x1: float, y1: float, x2: float, y2: float,
                   z1: float | None = None, z2: float | None = None) -> bool:
        if self._blocked_doors:
            return self.game_map.has_los_px(x1, y1, x2, y2, self._blocked_doors, z1=z1, z2=z2)
        return self.game_map.has_los_px(x1, y1, x2, y2, z1=z1, z2=z2)

    def is_wall_px(self, x: float, y: float, z: float | None = None) -> bool:
        """Solid for projectiles/hitscans: void/slab OR a shut/moving door plane."""
        if self.game_map.is_wall_px(x, y, z):
            return True
        if self._blocked_doors:
            door_hit = getattr(self.game_map, 'door_hit_px', None)
            if door_hit is not None:
                return door_hit(x, y, DOOR_POINT_RADIUS, self._blocked_doors)
        return False

    # ------------------------------------------------------------------
    #  Main tick
    # ------------------------------------------------------------------
    def update(self) -> None:
        self.tick += 1
        # Frozen match: the world stops changing the tick after it ends (no AI,
        # no bullets, no doors, no movement), but the tick still advances so the
        # server keeps broadcasting the same final frame to everyone.  A dead
        # player has no respawn timer, so nothing here revives anyone.
        if self.match_phase == 'over':
            return
        # Doors first: their open/shut state decides what movement, sight,
        # hitscans and projectiles may pass this tick.
        self._update_doors()
        self._update_bots()
        self._apply_movement()
        # After the movement whose sub-steps decide crossings, so a line is
        # fired from the swept path, not from the position at the end of the
        # tick.  Sector scripts use the same movement state.
        self._update_scripts()
        # After the movement that consumed this tick's dash speed, so a dash
        # grants exactly DASH_TICKS ticks of boosted movement.
        self._update_dash()
        self._update_fire_cooldowns()
        self._update_shooting_flags()
        self._update_vertical()
        self._update_enemies()
        self._update_bullets()
        self._update_impacts()
        self._update_corpses()
        self._update_powerups()
        self._update_items()
        self._update_secrets()
        self._update_match()
        # A killed enemy is NOT dropped from the list: its record carries
        # spawn_x/spawn_y -- the home the wave reset needs -- and it is part of
        # the wave until a player's death brings the whole level back.  The
        # snapshot hides it meanwhile (get_enemy_states reports live entries
        # and death animations only).

    # ------------------------------------------------------------------
    #  Bot AI (server-controlled PvP players)
    # ------------------------------------------------------------------
    def _update_bots(self) -> None:
        if self.mode != 'pvp' or not self.bot_ids:
            return
        # Import locally to avoid a module-level cycle.
        from server.weapons import handle_shoot, apply_weapon_switch

        dead: list[int] = []
        for bot_id in list(self.bot_ids):
            eid = self.players.get(bot_id)
            if eid is None:
                dead.append(bot_id)
                continue
            pos = self.entities.get_component(eid, Position)
            rot = self.entities.get_component(eid, Rotation)
            vel = self.entities.get_component(eid, Velocity)
            hp = self.entities.get_component(eid, Health)
            pl = self.entities.get_component(eid, Player)
            wp = self.entities.get_component(eid, WeaponComponent)
            dash = self.entities.get_component(eid, Dash)
            if not (pos and rot and vel and hp and pl and wp):
                continue

            # Dead bot: auto-respawn after a short delay.
            if pl.state == 1 or hp.value <= 0:
                t = self._bot_respawn.get(bot_id, 0) - 1
                self._bot_respawn[bot_id] = t
                if t <= 0:
                    self._respawn_player(eid)
                    self._bot_respawn.pop(bot_id, None)
                vel.dx = vel.dy = 0.0
                continue

            ai = self._bot_ai.setdefault(bot_id, {
                'strafe': random.choice((-1, 1)),
                'strafe_t': 0,
                'think_t': 0,
                'jump_t': 0,
                'target_key': None,
                'react_left': 0,
            })
            ai['think_t'] -= 1
            ai['strafe_t'] -= 1
            ai['jump_t'] = max(0, ai['jump_t'] - 1)
            if ai['strafe_t'] <= 0:
                ai['strafe'] = random.choice((-1, 1))
                ai['strafe_t'] = random.randint(20, 60)

            # Pick a target: nearest living player that is not this bot.
            target = None
            best_d2 = 1e18
            for other_id, other_eid in self.players.items():
                if other_id == bot_id:
                    continue
                ohp = self.entities.get_component(other_eid, Health)
                opos = self.entities.get_component(other_eid, Position)
                opl = self.entities.get_component(other_eid, Player)
                if not (ohp and opos and opl) or ohp.value <= 0 or opl.state == 1:
                    continue
                d2 = (opos.x - pos.x) * (opos.x - pos.x) + (opos.y - pos.y) * (opos.y - pos.y)
                if d2 < best_d2:
                    best_d2 = d2
                    target = (other_id, other_eid, opos, ohp)

            move_x = 0
            move_y = 0
            want_shoot = False
            target_key = ('e', target[0]) if target is not None else None
            if target_key != ai.get('target_key'):
                ai['target_key'] = target_key
                ai['react_left'] = self.ai_reaction_ticks if target_key else 0
            if target is None:
                # Wander a bit.
                if ai['think_t'] <= 0:
                    ai['wander'] = random.uniform(0.0, math.tau)
                    ai['think_t'] = random.randint(20, 50)
                wander = ai.get('wander', rot.angle)
                rot.angle = normalize_angle(rot.angle + _angle_diff_signed(wander, rot.angle) * 0.08)
                move_x = 1
            elif ai.get('react_left', 0) > 0:
                # Reaction delay: the target is seen, but the bot has not acted
                # on it yet.  No turn, movement or shot until it expires.
                ai['react_left'] -= 1
            else:
                _, _, tpos, _ = target
                dx = tpos.x - pos.x
                dy = tpos.y - pos.y
                dist = math.hypot(dx, dy)
                aim = math.atan2(dy, dx)
                # Smooth aim toward target (smart but not perfect).
                diff = _angle_diff_signed(aim, rot.angle)
                aim_step = min(0.9, 0.18 * self.ai_accuracy)
                rot.angle = normalize_angle(
                    rot.angle + max(-aim_step, min(aim_step, diff)))

                has_los = self.has_los_px(pos.x, pos.y, tpos.x, tpos.y,
                                          pos.z + EYE_HEIGHT, tpos.z + EYE_HEIGHT)

                # Choose a reasonable weapon the bot owns.  Rifle at range,
                # shotgun/SSG up close; never arm the BFG just because a target
                # is far away -- one bot would erase a whole party in a shot.
                desired = 2
                if dist > 520:
                    desired = 3  # RIFLE
                elif dist < 150 and 5 in wp.owned:
                    desired = 5  # SSG
                if desired in wp.owned:
                    apply_weapon_switch(self, eid, desired)

                if dist > 320:
                    move_x = 1
                    move_y = ai['strafe'] * 0.5
                elif dist < 180:
                    move_x = -1
                    move_y = ai['strafe']
                else:
                    move_x = 0
                    move_y = ai['strafe']

                # If blocked by wall while trying to move forward, strafe harder / turn.
                nx = pos.x + math.cos(rot.angle) * 28.0 * (1 if move_x >= 0 else -1)
                ny = pos.y + math.sin(rot.angle) * 28.0 * (1 if move_x >= 0 else -1)
                if move_x != 0 and not self.can_move_px(nx, ny, PLAYER_RADIUS):
                    move_y = ai['strafe'] if ai['strafe'] else 1
                    move_x = 0
                    if ai['strafe_t'] <= 5:
                        ai['strafe'] *= -1
                        ai['strafe_t'] = 20

                # Shoot when roughly aimed and visible.
                aim_err = abs(_angle_diff_signed(aim, rot.angle))
                aim_gate = 0.18 / self.ai_accuracy
                if has_los and aim_err < aim_gate and dist < 1100:
                    want_shoot = True

                # Occasional dash to close distance.
                dash_gate = 0.35 / self.ai_accuracy
                if dash is not None and dash.cooldown <= 0 and has_los and 260 < dist < 650 and aim_err < dash_gate:
                    dash.ticks = self.dash_ticks
                    dash.cooldown = self.dash_cooldown_ticks

            # Apply movement through velocity (same path as human players).
            cos_a = math.cos(rot.angle)
            sin_a = math.sin(rot.angle)
            spd = MOVE_SPEED_PX * self.tick_interval * self.ai_speed
            dashing = dash is not None and dash.ticks > 0
            if dashing:
                spd *= DASH_SPEED_MULT
            else:
                pu = self.entities.get_component(eid, Powerup)
                if pu is not None and pu.kind == 'HASTE':
                    spd *= HASTE_SPEED_MULT
            # Clamp/normalize bot move vector.
            mx = -1.0 if move_x < 0 else 1.0 if move_x > 0 else 0.0
            my = -1.0 if move_y < 0 else 1.0 if move_y > 0 else 0.0
            if mx and my:
                inv = 0.70710678
                mx *= inv
                my *= inv
            vel.dx = (mx * cos_a - my * sin_a) * spd
            vel.dy = (mx * sin_a + my * cos_a) * spd

            # Fire intent (server-authoritative).
            if want_shoot and wp.fire_cooldown <= 0:
                # ensure ammo; give a small refill if empty so bot stays active
                ammo_key = WPN[wp.current]['a']
                if ammo_key and wp.ammo.get(ammo_key, 0) <= 0:
                    wp.ammo[ammo_key] = 20
                seq = self._bot_fire_seq.get(bot_id, 0) + 1
                self._bot_fire_seq[bot_id] = seq
                result = handle_shoot(self, eid, tick_rate=self.tick_rate)
                if result.fired:
                    # mark shooting state briefly for visuals
                    pl.state = 2

        for bot_id in dead:
            self.bot_ids.discard(bot_id)
            self._bot_respawn.pop(bot_id, None)
            self._bot_fire_seq.pop(bot_id, None)
            self._bot_ai.pop(bot_id, None)


    # ------------------------------------------------------------------
    #  Movement (smooth per-axis sliding, ROUT_II_III model)
    # ------------------------------------------------------------------
    def _apply_movement(self) -> None:
        # One teleport per entity per tick: without this a diagonal dash could
        # cross a portal on X and immediately cross its partner on Y.
        self._portal_used.clear()
        if self._scripts:
            self._script_moves.clear()
            self._script_portals.clear()
        for eid, comps in self.entities.query(Position, Velocity, Collider):
            pos: Position = comps[Position]
            vel: Velocity = comps[Velocity]
            r = comps[Collider].radius
            col = self.entities.get_component(eid, CollisionData)
            grounded = True if col is None else col.grounded
            scripted = bool(self._scripts) and self.entities.get_component(eid, Player) is not None
            # can_move_px() only tests the destination, so a dash step could
            # land past a solid sector linedef (zero thickness).  Steps within
            # MAX_MOVE_STEP_PX -- i.e. every ordinary walking step -- take the
            # single-check fast path and pay no extra cost; longer steps are
            # split into equal sub-steps and stop at the first blocked one.
            moved = False
            if vel.dx != 0.0:
                moved = self._advance_axis(pos, vel.dx, r, 0, eid, grounded,
                                          scripted=scripted)
            if vel.dy != 0.0 and not moved:
                moved = self._advance_axis(pos, vel.dy, r, 1, eid, grounded,
                                          scripted=scripted)
            vel.dx = 0.0
            vel.dy = 0.0
            # Grounded walking keeps the old rule: support_at() limits both
            # up-steps and down-steps to STEP_HEIGHT, so walking off a ledge is
            # blocked, not a fall.  Gravity applies only after an explicit jump
            # (or any other source that sets grounded=False).

    def _step_free(self, pos: Position, nxt: float, r: float,
                   axis: int, grounded: bool = True) -> float | None:
        """Destination's support height, or ``None`` when the step is blocked.

        ``can_move_px`` answers the plan-view question (walls, doors); the
        support query answers the vertical one -- a slab border is not a wall,
        so an actor may pass under it or step onto it only when ``support_at``
        finds a surface within ``STEP_HEIGHT`` with ``ACTOR_HEIGHT`` of
        clearance.  Tile maps have no heights, so they keep their old answer
        and a constant ground of 0.

        When ``grounded`` is False the actor is airborne: walls, ``solid``
        linedefs and shut doors still block, but a floor step does not (the
        body volume test in ``can_move_air_px`` decides instead), and ``z`` is
        NOT snapped to a support -- gravity owns vertical motion until landing.
        """
        x = nxt if axis == 0 else pos.x
        y = pos.y if axis == 0 else nxt
        if not grounded:
            if not self.can_move_air_px(x, y, r, pos.z, ACTOR_HEIGHT):
                return None
            return pos.z
        if not self.can_move_px(x, y, r):
            return None
        support_at = getattr(self.game_map, "support_at", None)
        if support_at is None:
            return 0.0
        return support_at(x, y, pos.z)

    def _portal_hit(self, li: int, x0: float, y0: float,
                    x1: float, y1: float, r: float
                    ) -> tuple[float, float, int] | None:
        """First point where ``(x0,y0) -> (x1,y1)`` reaches portal line ``li``.

        The actor centre stops one radius short of a solid line plane, so the
        trigger is the offset line ``d = ±r``, not ``d = 0``. The sign selects
        the approached face: a one-sided wall has only ``+r``, a two-sided
        portal has both and preserves the face on the way out. This is a swept
        test over every movement sub-step: a dash covers 75 px/tick and would
        otherwise skip the threshold entirely. The tangent interval check keeps
        a step that merely passes the line's extension from firing.
        """
        frame = self._portal_frames.get(li)
        if frame is None:
            return None
        ax, ay, tx, ty, nx, ny, length = frame
        d0 = (x0 - ax) * nx + (y0 - ay) * ny
        d1 = (x1 - ax) * nx + (y1 - ay) * ny
        if d0 >= 0.0:
            side, target = 1, r
            if d0 < target - 1e-6 or d1 > target or d1 >= d0:
                return None
        else:
            side, target = -1, -r
            if d0 > target + 1e-6 or d1 < target or d1 <= d0:
                return None
        den = d0 - d1
        if abs(den) <= 1e-12:
            return None
        t = (d0 - target) / den
        if t < 0.0 or t > 1.0:
            return None
        hx = x0 + (x1 - x0) * t
        hy = y0 + (y1 - y0) * t
        u = ((hx - ax) * tx + (hy - ay) * ty) / length
        if u < 0.0 or u > 1.0:
            return None
        return hx, hy, side

    def _try_portal(self, eid: int, pos: Position, x0: float, y0: float,
                    x1: float, y1: float, r: float) -> tuple[float, float] | bool | None:
        """Teleport across a crossed portal; return the landing point on success.

        ``False`` means "crossed a portal but the destination is unusable" —
        the caller must still stop, otherwise the actor would walk through the
        wall it just failed to leave.  ``None`` means no crossing at all.
        """
        if eid in self._portal_used or not self._portal_pairs:
            return None
        hit = None
        src = -1
        for li in self._portal_pairs:
            found = self._portal_hit(li, x0, y0, x1, y1, r)
            if found is None:
                continue
            # A one-way portal is active only from the source's FRONT face.
            # From the other face the line stays an ordinary doorway: walking
            # through it into the neighbouring room is not a reverse teleport.
            if (self.game_map.linedefs[li].portal_one_way
                    and found[2] * self._portal_front_signs.get(li, 1) < 0):
                continue
            hit, src = found, li
            break
        if hit is None:
            return None
        if self._scripts and eid is not None:
            # The source line was really crossed by the teleport, so a script
            # targeting it must fire even though the sub-step is not carried
            # through to the destination.
            self._script_portals.setdefault(eid, set()).add(src)
        hx, hy, side = hit
        self._portal_used.add(eid)
        rot = self.entities.get_component(eid, Rotation)
        if rot is None:
            return False
        moved = self.game_map.portal_transform(
            src, hx, hy, rot.angle, False, self._portal_pairs)
        if moved is None:
            return False
        x2, y2, a2 = moved
        dst = self._portal_pairs[src]
        dst_frame = self._portal_frames.get(dst)
        if dst_frame is not None:
            # Step off the threshold. The transform is a similarity: the
            # source crossing distance (one radius) is scaled by
            # len(dst)/len(src). For a ONE-SIDED destination that ratio can
            # put the landing INSIDE the actor-radius exclusion around the
            # blocking line, so a fixed margin is not enough and the crossing
            # is refused by can_move_px(). Push along the destination normal
            # until the actor actually clears that line. A two-sided opening
            # is passable and keeps the exact transformed landing.
            # The side is read from the landing itself: portal_transform()
            # may have dropped a forced exit that pointed into the void, so
            # asking the raw flag again would push the actor further into it.
            bx, by, _tx, _ty, dnx, dny, _dl = dst_frame
            dist = (x2 - bx) * dnx + (y2 - by) * dny
            landing_side = 1.0 if dist >= 0.0 else -1.0
            if self.game_map.line_blocks(dst):
                clearance = landing_side * dist
                need = r + PORTAL_EXIT_MARGIN
                if clearance < need:
                    push = (need - clearance) * landing_side
                    x2 += push * dnx
                    y2 += push * dny
            else:
                x2 += landing_side * dnx * PORTAL_EXIT_MARGIN
                y2 += landing_side * dny * PORTAL_EXIT_MARGIN
        if not self.can_move_px(x2, y2, r):
            return False
        # Never carry the source z across a height gap: a portal may join two
        # floors far apart, and support_at() from the old z would refuse.
        base = self._ground_z(x2, y2)
        support_at = getattr(self.game_map, 'support_at', None)
        z2 = support_at(x2, y2, base) if support_at is not None else 0.0
        if z2 is None:
            return False
        pos.x, pos.y, pos.z = x2, y2, z2
        rot.angle = normalize_angle(a2)
        dash = self.entities.get_component(eid, Dash)
        if dash is not None:
            dash.ticks = 0
        player = self.entities.get_component(eid, Player)
        if player is not None and player.state == 3:
            player.state = 0
        return x2, y2

    def _advance_axis(self, pos: Position, step: float, r: float,
                      axis: int, eid: int | None = None,
                      grounded: bool = True, scripted: bool = False) -> bool:
        """Advance ``pos`` along one axis by ``step``, stopping at the first
        blocked sub-step.  Axes stay independent, so wall sliding is preserved.

        Returns ``True`` when the actor was teleported so ``_apply_movement``
        can stop the other axis and clear velocity for this tick.

        Movement sub-steps accepted by ``_step_free`` are remembered for a
        scenario line target: a dash covers 75 px/tick and a crossing must be
        detected from the actual swept path, not from the position at the end
        of the tick (a script therefore never misses a fast crossing).
        """
        _record = self._record_script_step if scripted else None
        cur = pos.x if axis == 0 else pos.y

        a = abs(step)
        if a <= self.max_move_step_px:
            nxt = cur + step
            if axis == 0:
                p0, p1 = (cur, pos.y), (nxt, pos.y)
            else:
                p0, p1 = (pos.x, cur), (pos.x, nxt)
            if eid is not None:
                hit = self._try_portal(
                    eid, pos, p0[0], p0[1], p1[0], p1[1], r)
                if hit is not False and hit is not None:
                    return True
                if hit is False:
                    # Crossed a portal whose landing is unusable: keep the
                    # actor on this side instead of walking through the wall.
                    return False
            z = self._step_free(pos, nxt, r, axis, grounded)
            if z is not None:
                if _record is not None:
                    _record(eid, p0[0], p0[1], p1[0], p1[1])
                self._set_axis(pos, nxt, axis)
                pos.z = z
            return False
        n = int(math.ceil(a / self.max_move_step_px))
        sub = step / n
        start = cur
        for i in range(1, n + 1):
            nxt = start + sub * i
            other = pos.y if axis == 0 else pos.x
            prev = cur if axis == 0 else pos.y
            if eid is not None:
                if axis == 0:
                    hit = self._try_portal(eid, pos, prev, other, nxt, other, r)
                else:
                    hit = self._try_portal(eid, pos, other, prev, other, nxt, r)
                if hit is not False and hit is not None:
                    return True
                if hit is False:
                    return False
            z = self._step_free(pos, nxt, r, axis, grounded)
            if z is None:
                break
            if _record is not None:
                _record(eid, prev, other, nxt, other)
            self._set_axis(pos, nxt, axis)
            pos.z = z
            cur = nxt
        return False

    def _ground_z(self, x: float, y: float) -> float:
        """Host floor under a point: camera, spawn and item heights."""
        floor_under = getattr(self.game_map, "floor_under", None)
        return float(floor_under(x, y)) if floor_under is not None else 0.0

    def _support_below(self, x: float, y: float, z: float,
                       allow_platforms: bool = True) -> float | None:
        """Surface at or below ``z`` for landing / ledge detection."""
        support_below = getattr(self.game_map, "support_below", None)
        if support_below is None:
            return 0.0
        return support_below(x, y, z, allow_platforms=allow_platforms)

    def _ceiling_above(self, x: float, y: float, z: float) -> float | None:
        ceiling_above = getattr(self.game_map, "ceiling_above", None)
        if ceiling_above is None:
            return 256.0
        return ceiling_above(x, y, z)

    def _enemy_step_ok(self, en: dict, nx: float, ny: float) -> float | None:
        """Enemy move: plan-view test plus height/support check.

        Enemies can step onto floating platforms the same way players can
        (step-height limited), while still being able to pass under slabs when
        there is clearance.
        """
        if not self.can_move_px(nx, ny, ENEMY_RADIUS):
            return None
        support_at = getattr(self.game_map, "support_at", None)
        if support_at is None:
            return 0.0
        return support_at(nx, ny, en.get('z', 0.0), allow_platforms=True)

    @staticmethod
    def _set_axis(pos: Position, value: float, axis: int) -> None:
        if axis == 0:
            pos.x = value
        else:
            pos.y = value

    # ------------------------------------------------------------------
    #  Vertical physics (jump + gravity)
    # ------------------------------------------------------------------
    def _update_vertical(self) -> None:
        """Integrate vertical motion for actors that carry physics components.

        Only players own ``CollisionData``/``JumpState``/``Gravity`` today, so
        the loop is the player roster rather than every moving entity.  The
        three states are:

        * **grounded** -- ``z`` stays glued to ``support_at`` (walking keeps
          its ``STEP_HEIGHT`` rule), ``dz`` is zero and a jump request starts
          the hop;
        * **rising** -- gravity slows ``dz``; the head stops at the nearest
          ceiling (a slab underside included) and the actor is pushed back
          down;
        * **falling** -- the landing surface is the highest one at or below
          the feet *before* the step (``support_below``), so a fast fall cannot
          tunnel through a platform it passed this tick.

        Runs after the horizontal pass, so a jump requested by this tick's
        input is applied before the same tick's integration.
        """
        dt = self.tick_interval
        for eid, comps in self.entities.query(Position, Velocity, CollisionData):
            pos: Position = comps[Position]
            vel: Velocity = comps[Velocity]
            col: CollisionData = comps[CollisionData]
            js = self.entities.get_component(eid, JumpState)

            # Consume a jump request (one-shot).  A request that arrives while
            # airborne or on the landing recovery is discarded, never buffered:
            # holding the key must not bunny-hop.
            if js is not None:
                # The countdown only runs while grounded: it is a landing
                # recovery, not a hop timer.  Running it mid-air would let the
                # 0.3 s expire during the 0.9 s flight and make it dead state.
                if col.grounded and js.jump_cooldown_ticks > 0:
                    js.jump_cooldown_ticks -= 1
                want_jump = js.jump_request
                js.jump_request = False
                if want_jump and col.grounded and js.jump_cooldown_ticks <= 0:
                    vel.dz = JUMP_SPEED_PX_PER_SEC
                    col.grounded = False
                    js.jump_cooldown_ticks = jump_cooldown_ticks(self.tick_rate)
                js.can_jump = col.grounded and js.jump_cooldown_ticks <= 0

            if col.grounded:
                # Walking owns z: support_at() limits both up- and down-steps
                # to STEP_HEIGHT.  Jumps are the only way past that limit.
                support_at = getattr(self.game_map, "support_at", None)
                sup = 0.0 if support_at is None else support_at(
                    pos.x, pos.y, pos.z)
                if sup is not None:
                    pos.z = sup
                    col.ground_z = sup
                vel.dz = 0.0
                continue

            grav = self.entities.get_component(eid, Gravity)
            g = (grav.strength if grav is not None and grav.enabled
                 else GRAVITY_PX_PER_SEC2)
            vel.dz -= g * dt
            new_z = pos.z + vel.dz * dt

            if vel.dz > 0.0:
                # Rising: the body must not cross the ceiling.  Clamping the
                # feet against ACTOR_HEIGHT is what turns a jump under a low
                # slab into a bump instead of a pass-through.
                ceil = self._ceiling_above(pos.x, pos.y, pos.z)
                if ceil is not None and new_z + ACTOR_HEIGHT > ceil:
                    new_z = ceil - ACTOR_HEIGHT
                    vel.dz = 0.0
                pos.z = new_z
                continue

            # Falling: the highest surface between the previous feet height and
            # the new one is where the fall ends.  Asking support_below() at the
            # NEW height would skip a platform the feet crossed this tick.
            land = self._support_below(pos.x, pos.y, pos.z)
            if land is None:
                # No surface under the column at all: keep the actor in the
                # world on the host floor instead of letting it fall forever.
                land = self._ground_z(pos.x, pos.y)
            if new_z <= land:
                pos.z = land
                col.grounded = True
                col.ground_z = land
                vel.dz = 0.0
            else:
                pos.z = new_z

    # ------------------------------------------------------------------
    #  Dash timers
    # ------------------------------------------------------------------
    def _update_dash(self) -> None:
        for _eid, comps in self.entities.query(Dash):
            d: Dash = comps[Dash]
            if d.ticks > 0:
                d.ticks -= 1
            if d.cooldown > 0:
                d.cooldown -= 1

    # ------------------------------------------------------------------
    #  Fire cooldowns
    # ------------------------------------------------------------------
    def _update_fire_cooldowns(self) -> None:
        for _eid, comps in self.entities.query(WeaponComponent):
            wp: WeaponComponent = comps[WeaponComponent]
            if wp.fire_cooldown > 0:
                wp.fire_cooldown -= 1

    def _update_shooting_flags(self) -> None:
        """Clear the one-tick `state = 2` shooting pulse.

        handle_shoot() raises it when a shot really happened; the input channel
        no longer publishes it (PLAYER_INPUT carries only the held button), so
        without this the flag would stick and every client would show a
        permanent muzzle flash. Only `2` is touched — dash (`3`) is derived
        from the dash component on every input packet and must survive.
        """
        for _eid, comps in self.entities.query(Player):
            pl: Player = comps[Player]
            if pl.state == 2:
                pl.state = 0

    # ------------------------------------------------------------------
    #  Enemy AI (simplified ROUT_II_III port, px space)
    # ------------------------------------------------------------------
    @staticmethod
    def _enemy_grid(enemies, cell: float) -> dict:
        """Bucket live enemies into ``cell``-sized cells for neighbor queries.

        A 3x3 block around a query point is guaranteed to hold every enemy
        within ``cell`` of it, so this replaces the per-enemy scans over the
        whole roster (alert AOE, separation) with a scan of a few buckets.
        """
        grid: dict = {}
        for en in enemies:
            if not en['a']:
                continue
            key = (int(en['x'] // cell), int(en['y'] // cell))
            grid.setdefault(key, []).append(en)
        return grid

    @staticmethod
    def _grid_block(grid: dict, cell: float, x: float, y: float) -> list:
        """Every enemy in the 3x3 cell block around ``(x, y)``."""
        cx, cy = int(x // cell), int(y // cell)
        out: list = []
        for gx in (cx - 1, cx, cx + 1):
            for gy in (cy - 1, cy, cy + 1):
                bucket = grid.get((gx, gy))
                if bucket:
                    out.extend(bucket)
        return out

    def _update_enemies(self) -> None:
        player_positions = []
        for _pid, eid in self.players.items():
            pos = self.entities.get_component(eid, Position)
            hp = self.entities.get_component(eid, Health)
            if pos and hp and hp.value > 0:
                player_positions.append((eid, pos.x, pos.y, pos.z))

        # O(1) attacker lookup and O(neighbors) alert/separation for the whole
        # tick.  Rebuilt once here; per-tick movement is far smaller than a
        # cell, so a neighbor can never leave its 3x3 block mid-tick.
        by_id = {en['id']: en for en in self.enemies}
        alert_cell = float(ENEMY_ALERT_AOE)
        sep_cell = float(ENEMY_RADIUS * 2)
        alert_grid = self._enemy_grid(self.enemies, alert_cell)
        sep_grid = self._enemy_grid(self.enemies, sep_cell)

        for en in self.enemies:
            if not en['a'] or en['hp'] <= 0:
                continue
            if en['dying'] > 0:
                en['dying'] -= 1
                continue
            if en['stun'] > 0:
                en['stun'] -= 1
                continue

            if en['d_flash'] > 0:
                en['d_flash'] -= 1

            ex, ey = en['x'], en['y']
            etype = en['t']
            espd = en['spd'] * self.ai_speed

            # --- infighting target (retaliate against the attacker) --------
            target_enemy = None
            attacker_id = en.get('attack_from')
            if attacker_id is not None and en.get('attack_ticks', 0) > 0:
                other = by_id.get(attacker_id)
                if (other is not None and other['a'] and other['hp'] > 0
                        and math.hypot(other['x'] - ex, other['y'] - ey) < ENEMY_DETECT_RANGE
                        and self.has_los_px(ex, ey, other['x'], other['y'],
                                            en.get('z', 0.0) + EYE_HEIGHT,
                                            other.get('z', 0.0) + EYE_HEIGHT)):
                    target_enemy = other
                if target_enemy is not None:
                    en['attack_ticks'] -= 1
            if attacker_id is not None and target_enemy is None:
                en['attack_from'] = None
                en['attack_ticks'] = 0

            # --- target selection (nearest player with LOS) ----------------
            target_eid, tx, ty, tz = None, None, None, 0.0
            if target_enemy is None:
                best = ENEMY_DETECT_RANGE
                for peid, px, py, pz in player_positions:
                    dst = math.hypot(px - ex, py - ey)
                    if dst < best and self.has_los_px(ex, ey, px, py,
                                                      en.get('z', 0.0) + EYE_HEIGHT,
                                                      pz + EYE_HEIGHT):
                        best = dst
                        target_eid, tx, ty, tz = peid, px, py, pz
            else:
                tx, ty, tz = target_enemy['x'], target_enemy['y'], target_enemy.get('z', 0.0)

            # --- alert nearby sleeping enemies ----------------------------
            if target_eid is not None or target_enemy is not None:
                en['alert'] = True
                for other in self._grid_block(alert_grid, alert_cell, ex, ey):
                    if other is en or other.get('alert'):
                        continue
                    if math.hypot(other['x'] - ex, other['y'] - ey) < ENEMY_ALERT_AOE:
                        other['alert'] = True

            if not en.get('alert'):
                continue

            # --- separation from other enemies ----------------------------
            sx, sy = 0.0, 0.0
            for other in self._grid_block(sep_grid, sep_cell, ex, ey):
                if other is en:
                    continue
                dx = ex - other['x']
                dy = ey - other['y']
                d = math.hypot(dx, dy)
                if 0 < d < ENEMY_RADIUS * 2:
                    sx += dx / d
                    sy += dy / d
            if sx or sy:
                nx = ex + sx * 0.8
                ny = ey + sy * 0.8
                z = self._enemy_step_ok(en, nx, ny)
                if z is not None:
                    en['x'] = nx
                    en['y'] = ny
                    en['z'] = z

            # --- reaction delay on a newly acquired target ---------------
            if target_eid is not None:
                target_key = ('e', target_eid)
            elif target_enemy is not None:
                target_key = ('n', target_enemy['id'])
            else:
                target_key = None
            if target_key != en.get('react_key'):
                en['react_key'] = target_key
                en['react_left'] = self.ai_reaction_ticks if target_key else 0
            if en.get('react_left', 0) > 0:
                en['react_left'] -= 1
                continue

            # --- movement toward target / wander --------------------------
            # Pathing keeps its own (unlimited) heading, so slowing the turn
            # below does not cripple the chase.
            if tx is not None:
                bearing = math.atan2(ty - ey, tx - ex)
            else:
                bearing = en['pa']

            move_x = math.cos(bearing) * espd
            move_y = math.sin(bearing) * espd

            new_x = en['x'] + move_x
            new_y = en['y'] + move_y
            z = self._enemy_step_ok(en, new_x, en['y'])
            if z is not None:
                en['x'] = new_x
                en['z'] = z
            z = self._enemy_step_ok(en, en['x'], new_y)
            if z is not None:
                en['y'] = new_y
                en['z'] = z

            # --- visible facing turns at a bounded rate -------------------
            # ``pa`` drives the rendered model, and snapping it to the exact
            # bearing every tick read as a turret pivoting instantly instead of
            # a creature turning.  Movement has its own heading above, so
            # limiting the turn slows what the player sees without crippling
            # the chase.
            if tx is not None:
                en['pa'] = _turn_toward(en['pa'], math.atan2(ty - ey, tx - ex),
                                        self.enemy_turn_step)

            # --- melee attack (if close) -----------------------------------
            db = ENEMY_DB[etype]
            if db.get('melee') and tx is not None:
                dst = math.hypot(tx - ex, ty - ey)
                z_ok = abs(en.get('z', 0.0) - tz) <= ACTOR_HEIGHT
                if dst < MELEE_RANGE and z_ok and self.tick - en['ls'] > self.melee_cooldown_ticks:
                    if target_enemy is not None:
                        _damage_enemy(self, target_enemy, db['dmg'])
                        self._register_enemy_attack(target_enemy, en['id'])
                    else:
                        self.damage_player(target_eid, db['dmg'])
                    en['ls'] = self.tick

            # --- ranged attack (projectile) --------------------------------
            rdb = self.ranged_db.get(etype)
            if rdb and tx is not None:
                dst = math.hypot(tx - ex, ty - ey)
                if dst < ENEMY_DETECT_RANGE and self.tick - en['ls'] > rdb['cd_ticks']:
                    if self.has_los_px(ex, ey, tx, ty,
                                       en.get('z', 0.0) + EYE_HEIGHT,
                                       tz + EYE_HEIGHT):
                        self._fire_enemy_proj(en, rdb, tx, ty)
                        en['ls'] = self.tick

    def _fire_enemy_proj(self, en: dict, rdb: dict, tx: float, ty: float) -> None:
        dx = tx - en['x']
        dy = ty - en['y']
        d = math.hypot(dx, dy)
        if d < 1:
            return
        # Same budget as player balls: enemy volleys must not grow the world
        # without bound on an enemy-dense map.
        if sum(1 for b in self.bullets if not b.get('from_player')) >= MAX_ENEMY_PROJ:
            return
        base_angle = math.atan2(dy, dx)
        cone = rdb.get('cone', 0.06) / self.ai_accuracy
        for _ in range(rdb.get('n', 1)):
            angle = base_angle + random.uniform(-cone, cone)
            spd = rdb['spd']
            self.bullets.append({
                'x': en['x'] + math.cos(angle) * 20,
                'y': en['y'] + math.sin(angle) * 20,
                'z': en.get('z', 0.0) + EYE_HEIGHT,
                'vx': math.cos(angle) * spd,
                'vy': math.sin(angle) * spd,
                'dmg': rdb['dmg'],
                'dist': 0.0,
                'max_dist': 1200,
                'col': en['col'],
                'src': en['id'],
            })

    # ------------------------------------------------------------------
    #  Bullets
    # ------------------------------------------------------------------
    def _update_bullets(self) -> None:
        alive = []
        for b in self.bullets:
            bz = b.get('z')
            if not b.get('spawn_checked'):
                b['spawn_checked'] = True
                if b['dist'] > b.get('max_dist', 1200):
                    continue
                if self.is_wall_px(b['x'], b['y'], bz):
                    continue
                hit = (self._resolve_player_ball(b) if b.get('from_player')
                       else self._resolve_enemy_ball(b))
                if hit:
                    continue
            length = math.hypot(b['vx'], b['vy'])
            if length <= 0:
                continue
            steps = max(1, math.ceil(length / BALL_SUB_STEP))
            sx = b['vx'] / steps
            sy = b['vy'] / steps
            step_dist = length / steps
            stopped = False
            for _ in range(steps):
                b['x'] += sx
                b['y'] += sy
                b['dist'] += step_dist
                if b['dist'] > b.get('max_dist', 1200):
                    stopped = True
                    break
                if self.is_wall_px(b['x'], b['y'], bz):
                    stopped = True
                    break
                hit = (self._resolve_player_ball(b) if b.get('from_player')
                       else self._resolve_enemy_ball(b))
                if hit:
                    stopped = True
                    break
            if not stopped:
                alive.append(b)
        # budget guard: keep player projectiles under the cap (drop oldest)
        over = sum(1 for b in alive if b.get('from_player')) - MAX_PLAYER_PROJ
        if over > 0:
            trimmed = []
            dropped = 0
            for b in alive:
                if b.get('from_player') and dropped < over:
                    dropped += 1
                    continue
                trimmed.append(b)
            alive = trimmed
        self.bullets = alive

    def _resolve_enemy_ball(self, b: dict) -> bool:
        """Enemy projectile -> player or (infighting) another enemy hit."""
        bz = b.get('z')
        for _pid, eid in self.players.items():
            pos = self.entities.get_component(eid, Position)
            hp = self.entities.get_component(eid, Health)
            if pos and hp and hp.value > 0:
                if bz is not None and not (pos.z <= bz <= pos.z + ACTOR_HEIGHT):
                    continue
                if math.hypot(pos.x - b['x'], pos.y - b['y']) < PLAYER_RADIUS:
                    self.damage_player(eid, b['dmg'])
                    return True
        src = b.get('src')
        for e in self.enemies:
            if not e['a'] or e['hp'] <= 0 or e['id'] == src:
                continue
            if bz is not None:
                ez = e.get('z', 0.0)
                if not (ez <= bz <= ez + ACTOR_HEIGHT):
                    continue
            if math.hypot(e['x'] - b['x'], e['y'] - b['y']) < ENEMY_RADIUS + 4:
                _damage_enemy(self, e, b['dmg'])
                self._register_enemy_attack(e, src)
                return True
        return False

    def _register_enemy_attack(self, target: dict, attacker_id: int) -> None:
        """Infighting bookkeeping: retaliate against the attacker, alert the AOE."""
        target['attack_from'] = attacker_id
        target['attack_ticks'] = self.infight_ticks
        target['alert'] = True
        cell = float(ENEMY_ALERT_AOE)
        grid = self._enemy_grid(self.enemies, cell)
        for other in self._grid_block(grid, cell, target['x'], target['y']):
            if other is target or other.get('alert'):
                continue
            if math.hypot(other['x'] - target['x'], other['y'] - target['y']) < ENEMY_ALERT_AOE:
                other['alert'] = True

    def _resolve_player_ball(self, b: dict) -> bool:
        """Player projectile -> enemy or (PvP) other player hit."""
        src = b.get('src')
        bz = b.get('z')
        for e in self.enemies:
            if not e['a'] or e['hp'] <= 0:
                continue
            if bz is not None:
                ez = e.get('z', 0.0)
                if not (ez <= bz <= ez + ACTOR_HEIGHT):
                    continue
            if math.hypot(e['x'] - b['x'], e['y'] - b['y']) < ENEMY_RADIUS + 4:
                _damage_enemy(self, e, b['dmg'], src)
                self.note_shot_hit(src)
                return True
        for _pid, eid in self.players.items():
            if eid == src:
                continue
            pos = self.entities.get_component(eid, Position)
            hp = self.entities.get_component(eid, Health)
            if pos and hp and hp.value > 0:
                if bz is not None and not (pos.z <= bz <= pos.z + ACTOR_HEIGHT):
                    continue
                if math.hypot(pos.x - b['x'], pos.y - b['y']) < PLAYER_RADIUS:
                    self.damage_player(eid, b['dmg'], source_eid=src)
                    self.note_shot_hit(src)
                    return True
        return False

    # ------------------------------------------------------------------
    #  Corpses
    # ------------------------------------------------------------------
    def _update_corpses(self) -> None:
        alive = []
        for c in self.corpses:
            c['time'] -= 1
            if c['time'] > 0:
                alive.append(c)
        self.corpses = alive

    def impact(self, x: float, y: float, itype: str) -> None:
        """Record a short-lived impact marker (wall/enemy hit tracer)."""
        if len(self.impacts) >= MAX_IMPACTS:
            self.impacts.pop(0)
        self._impact_seq = (self._impact_seq + 1) & 0xFFFFFFFF
        self.impacts.append({
            'x': x, 'y': y, 'type': itype,
            'id': self._impact_seq, 'ttl': self.impact_ttl,
        })

    def _update_impacts(self) -> None:
        alive = []
        for im in self.impacts:
            im['ttl'] -= 1
            if im['ttl'] > 0:
                alive.append(im)
        self.impacts = alive[-MAX_IMPACTS:]

    def kill_enemy(self, en: dict, killer: str = '') -> None:
        en['a'] = False
        en['hp'] = 0
        # No timer here on purpose: a dead enemy waits for a player's death,
        # which restarts the whole wave (_reset_enemies).  The record stays in
        # self.enemies -- it carries the spawn point the reset teleports back
        # to -- and the snapshot hides it meanwhile (get_enemy_states only
        # reports active entries).
        self.corpses.append({
            'eid': en['id'],
            'x': en['x'], 'y': en['y'],
            't': en['t'],
            'col': en['col'],
            'time': self.corpse_lifetime,
        })

    # ------------------------------------------------------------------
    #  Items
    # ------------------------------------------------------------------
    def _update_powerups(self) -> None:
        """Expire timed buffs.  Runs before pickups, so a buff that runs out
        this tick cannot be re-applied by an item in the same tick and then
        silently last another full duration."""
        for _eid, comps in self.entities.query(Powerup):
            pu: Powerup = comps[Powerup]
            if not pu.kind:
                continue
            pu.ticks -= 1
            if pu.ticks <= 0:
                pu.kind = ""
                pu.ticks = 0

    def _update_items(self) -> None:
        """Hand items to whoever walked over one.

        There is no respawn timer: a taken item stays gone until the wave
        restarts with the player's next life (`_reset_items`).
        """
        for it in self.items:
            if not it['a']:
                continue
            for _pid, eid in self.players.items():
                pos = self.entities.get_component(eid, Position)
                hp = self.entities.get_component(eid, Health)
                # A dead player does not loot: it would be picked up by a body
                # lying on the item and then vanish on respawn.
                if pos is None or hp is None or hp.value <= 0:
                    continue
                if math.hypot(pos.x - it['x'], pos.y - it['y']) > ITEM_PICKUP_DIST:
                    continue
                # True = the item left the floor.  False = refused, and the
                # scan goes on: a player whose pockets are full must not become
                # a wall standing on loot that the next person in range can
                # actually use.
                if self._apply_item(it, eid):
                    break

    def _item_state(self, eid: int) -> tuple:
        """Snapshot of every player field an item effect is allowed to write.

        The refusal rule ("take it only if something would change") is decided
        by comparing this before/after, so the snapshot and ``_apply_item``
        have to grow together: a field written by an effect but missing here is
        a change nobody can see, and the item would be refused while still
        having done its job.
        """
        hp = self.entities.get_component(eid, Health)
        wp = self.entities.get_component(eid, WeaponComponent)
        arm = self.entities.get_component(eid, Armor)
        pu = self.entities.get_component(eid, Powerup)
        keys = self.entities.get_component(eid, Keys)
        return (
            (hp.value, hp.max_value) if hp is not None else None,
            (dict(wp.ammo), frozenset(wp.owned)) if wp is not None else None,
            (arm.value, arm.max_value, arm.kind) if arm is not None else None,
            (pu.kind, pu.ticks) if pu is not None else None,
            keys.mask if keys is not None else None,
        )

    @staticmethod
    def _state_changed(before: tuple, after: tuple) -> bool:
        """Did anything the player would notice change between the two?

        ``armor.kind`` is deliberately not counted: it is the HUD colour, and a
        full-plate player stepping on a blue pickup gets nothing but a
        repaint.  The refusal rule is about the numbers a fight is won with
        (HP, reserve, protection, owned guns, buff clock) -- so ``_apply_item``
        has to put the colour back when it refuses.
        """
        (b_hp, b_wp, b_arm, b_pu, b_keys) = before
        (a_hp, a_wp, a_arm, a_pu, a_keys) = after
        if b_hp != a_hp or b_wp != a_wp or b_pu != a_pu or b_keys != a_keys:
            return True
        if b_arm is None or a_arm is None:
            return b_arm != a_arm
        return (b_arm[0], b_arm[1]) != (a_arm[0], a_arm[1])

    def _restore_item_state(self, eid: int, snap: tuple) -> None:
        """Put back a snapshot taken by ``_item_state`` verbatim."""
        (hp_snap, wp_snap, arm_snap, pu_snap, keys_snap) = snap
        if hp_snap is not None:
            hp = self.entities.get_component(eid, Health)
            if hp is not None:
                hp.value, hp.max_value = hp_snap
        if wp_snap is not None:
            wp = self.entities.get_component(eid, WeaponComponent)
            if wp is not None:
                # Mutated in place: the component may be referenced elsewhere
                # (the HUD reads the same dict), and a copy would silently
                # detach those readers.
                wp.ammo.clear()
                wp.ammo.update(wp_snap[0])
                wp.owned.clear()
                wp.owned.update(wp_snap[1])
        if arm_snap is not None:
            arm = self.entities.get_component(eid, Armor)
            if arm is not None:
                arm.value, arm.max_value, arm.kind = arm_snap
        if pu_snap is not None:
            pu = self.entities.get_component(eid, Powerup)
            if pu is not None:
                pu.kind, pu.ticks = pu_snap
        if keys_snap is not None:
            keys = self.entities.get_component(eid, Keys)
            if keys is not None:
                keys.mask = keys_snap

    def _apply_item(self, it: dict, eid: int) -> bool:
        """Apply one item to a player; return True only if it left the floor.

        The item is taken exactly when it changes something.  A medkit at full
        HP, an ammo box over a full reserve, green armor over full plate or a
        gun the player already owns with a full stack all change nothing, so
        they are refused: the player gains nothing by swallowing them and
        everyone else loses the loot.  "Nothing would change" is measured, not
        listed per category -- a new entry in ITEM_DB cannot silently bring
        the old always-take behaviour back.
        """
        spec = item_spec(it['t'], self.tick_rate)
        if spec is None:
            # A type the server does not know (an editor-only entry): data
            # error, not full pockets, so it keeps leaving the floor as it
            # always did.
            it['a'] = False
            self.note_item(eid)
            return True
        before = self._item_state(eid)
        kind = spec['kind']
        if kind == 'health':
            hp = self.entities.get_component(eid, Health)
            if hp is not None:
                hp.value = min(hp.max_value, hp.value + spec['hp'])
        elif kind == 'ammo':
            wp = self.entities.get_component(eid, WeaponComponent)
            if wp is not None:
                for key in AMMO_KEYS:
                    wp.ammo[key] = min(AMMO_MAX,
                                       wp.ammo.get(key, 0) + spec['amount'])
        elif kind == 'armor':
            arm = self.entities.get_component(eid, Armor)
            if arm is not None:
                arm.kind = spec['armor_type']
                arm.max_value = max(arm.max_value, spec['points'])
                arm.value = min(arm.max_value,
                                arm.value + spec['points'])
        elif kind == 'powerup':
            pu = self.entities.get_component(eid, Powerup)
            if pu is not None:
                # Refresh, never stack: a second berserk has to replace the
                # first one, or the buff would live twice as long by accident.
                pu.kind = spec['pu']
                pu.ticks = spec['ticks']
        elif kind == 'weapon':
            wp = self.entities.get_component(eid, WeaponComponent)
            if wp is not None:
                wpn = spec['wpn']
                wp.owned.add(wpn)
                ammo_key = WPN[wpn]['a']
                if ammo_key and spec['ammo']:
                    wp.ammo[ammo_key] = min(
                        AMMO_MAX, wp.ammo.get(ammo_key, 0) + spec['ammo'])
        elif kind == 'key':
            keys = self.entities.get_component(eid, Keys)
            if keys is not None:
                keys.mask |= KEY_BITS.get(spec['lock'], 0)
        if not self._state_changed(before, self._item_state(eid)):
            # Nothing to hand over: put back even the cosmetic repaint (the
            # only field the comparison ignores) and leave the item where it is
            # -- no effect and still in the snapshot.
            self._restore_item_state(eid, before)
            return False
        # A taken item stays gone until the wave restarts on the player's next
        # life (design D5): there is no per-item respawn timer, so a key and a
        # medkit are returned by exactly the same rule in `_reset_items`.
        it['a'] = False
        self.note_item(eid)
        return True

    def get_item_states(self) -> list[dict]:
        return [
            {'id': it['id'], 'x': it['x'], 'y': it['y'], 't': it['t']}
            for it in self.items if it['a']
        ]

    # ------------------------------------------------------------------
    #  Respawn
    # ------------------------------------------------------------------
    def damage_player(self, eid: int, dmg: int, source_eid: int | None = None) -> bool:
        """Damage a player and handle death.  Returns True if this killed.

        Single entry point for player damage: melee, enemy fireballs, friendly
        fire and hitscan all funnel through here, so "dead" means exactly one
        thing.  Four call sites used to spell it out by hand, and each copy had
        to remember both the death state and the respawn timer -- a site that
        forgot the timer left a 0 HP player wedged in the world forever.

        Armor soaks the hit first and INVULN refuses it outright, so both belong
        here rather than in each of the four callers.  ``source_eid`` is the
        shooter's entity when a player fired it (None for enemies) and drives
        the damage-dealt / kill attribution.

        Death no longer starts a respawn timer: the player stays dead until the
        client asks to respawn (match-end design D4).  ``note_death`` records it.
        """
        pu = self.entities.get_component(eid, Powerup)
        if pu is not None and pu.kind == 'INVULN':
            return False
        hp = self.entities.get_component(eid, Health)
        # A hit on an already-dead body changes nothing and must not inflate the
        # stats, so the guard sits before the bookkeeping (and before armor).
        if hp is None or hp.value <= 0:
            return False
        # "Received" is the incoming hit, before armor eats it: a hit stopped by
        # a full plate was still a hit the player took.
        self.note_damage_taken(eid, dmg)
        if source_eid is not None and source_eid != eid:
            self.note_damage_dealt(source_eid, dmg)
        arm = self.entities.get_component(eid, Armor)
        if arm is not None and arm.value > 0 and dmg > 0:
            absorbed = min(arm.value, dmg)
            arm.value -= absorbed
            dmg -= absorbed
        hp.value = max(0, hp.value - dmg)
        if hp.value > 0:
            return False
        pl = self.entities.get_component(eid, Player)
        if pl is not None:
            pl.state = 1
        self.note_death(eid)
        # A kill by another player counts toward the shooter's kills (which are
        # the frags in PvP): a self-inflicted or environmental death does not.
        if source_eid is not None and source_eid != eid:
            src_pl = self.entities.get_component(source_eid, Player)
            if src_pl is not None:
                self.note_kill(source_eid)
        return True

    def respawn_player(self, player_id: int) -> None:
        """Public respawn entry: a client's reliable PLAYER_RESPAWN lands here.

        A living player is left untouched (spec: respawn of a living player does
        nothing), so the request is idempotent and cannot be used to teleport.
        """
        eid = self.players.get(player_id)
        if eid is None:
            return
        hp = self.entities.get_component(eid, Health)
        pl = self.entities.get_component(eid, Player)
        if hp is not None and pl is not None and pl.state != 1 and hp.value > 0:
            return
        self._respawn_player(eid)

    def _respawn_player(self, eid: int) -> None:
        pos = self.entities.get_component(eid, Position)
        hp = self.entities.get_component(eid, Health)
        pl = self.entities.get_component(eid, Player)
        if not (pos and hp and pl):
            return
        # Back to the point they joined from, not a random spawn_points entry:
        # a respawn is meant to read as "regroup", and a random point can drop
        # the player into an empty corner the camera never looked at.
        start = self._player_start.get(pl.player_id)
        if start is None:
            start = (pos.x, pos.y)
        pos.x, pos.y = start
        # The entry point's support, not the height the player died at: a
        # death on a slab must not respawn the player in mid-air.
        pos.z = self._ground_z(start[0], start[1])
        # Re-seed scripts after the teleport: coming back to the entry point
        # is not a crossing/entrance event, so the first post-respawn tick must
        # start from the new position, not from where the player died.
        self._script_seed_state(eid)
        hp.value = PLAYER_MAX_HP
        pl.state = 0
        # A player killed mid-dash would keep dashing out of the respawn point,
        # and a half-finished step would carry them off it.  Velocity, dash
        # timers and the weapon cooldown are all "state of the old life".
        vel = self.entities.get_component(eid, Velocity)
        if vel is not None:
            vel.dx = vel.dy = 0.0
            vel.dz = 0.0
        dash = self.entities.get_component(eid, Dash)
        if dash is not None:
            dash.ticks = 0
            dash.cooldown = 0
        col = self.entities.get_component(eid, CollisionData)
        if col is not None:
            col.grounded = True
            col.ground_z = pos.z
        js = self.entities.get_component(eid, JumpState)
        if js is not None:
            js.can_jump = True
            js.jump_cooldown_ticks = 0
            js.jump_request = False
        wp = self.entities.get_component(eid, WeaponComponent)
        if wp is not None:
            wp.fire_cooldown = 0
            # The reserve is drained by fighting and refilled only by pickups,
            # so it is "state of the old life" just like the dash and the
            # cooldown: dying with an empty belt must not walk back into a
            # restarted wave with the same empty belt.  Ownership and the
            # selected weapon stay: the loadout is not what death erases, and
            # the level's own loot returns through ``_reset_items``.
            wp.ammo.clear()
            wp.ammo.update(WeaponComponent().ammo)
        # Carried-over protection would be free: a player who died wearing armor
        # would come back still wearing it, and an unexpired invulnerability
        # would make the first tick after a respawn a guaranteed no-damage tick.
        arm = self.entities.get_component(eid, Armor)
        if arm is not None:
            arm.value = 0
        pu = self.entities.get_component(eid, Powerup)
        if pu is not None:
            pu.kind = ""
            pu.ticks = 0
        # PvE only: the level starts over with the life that just came back.
        # Enemies do not respawn on their own timer, so this respawn is the only
        # thing that brings the wave back (killed ones revive, living ones are
        # teleported home); the level also includes its doors and all its
        # pickups, so every door shuts, every key mask clears and every taken
        # item returns.  In PvP none of this runs: the loot is shared and the
        # arena does not reset per death -- a respawn only returns the player
        # (match-end design D4).
        if self.mode == 'pve':
            self._reset_enemies()
            self._reset_doors()
            self._reset_items()

    def _reset_doors(self) -> None:
        for d in self.doors.values():
            d['phase'] = 'closed'
            d['progress'] = 0.0
            d['hold'] = 0
        self._refresh_blocked_doors()

    def _reset_items(self) -> None:
        """Clear all key masks and return every taken item to the map.

        One rule for the whole level: keys and consumables come back the same
        way, on the same trigger (a player's death), because there is no
        per-item respawn timer any more (design D5/D6).  Position and id are
        preserved -- an item never moves, so putting ``a`` back is enough.
        """
        for _pid, eid in self.players.items():
            keys = self.entities.get_component(eid, Keys)
            if keys is not None:
                keys.mask = 0
        for it in self.items:
            it['a'] = True
        # Stale "locked" feedback belongs to the old life too: a door a player
        # found locked is not locked now that the keys are back.
        self._use_reason.clear()

    def _reset_enemies(self) -> None:
        """Restart the wave: every enemy goes back to its own spawn point.

        Full reset, not "the dead ones come back": a survivor that has chased
        the player across the map is teleported home too, with full HP and
        cleared AI -- the point of the reset is that the level starts over, and
        a half-worn wave would not read as that.

        Corpses belong to an enemy that is alive again, so they go with it;
        leaving them would drop a body either at the revived enemy's feet (a
        kill on the spawn point) or in the middle of a level that just
        restarted.  Items are returned by the same wave restart, in
        ``_reset_items``; in-flight projectiles are left alone because a bullet
        expires within a second on its own.
        """
        for en in self.enemies:
            self._reset_enemy(en)
        self.corpses = []

    @staticmethod
    def _reset_enemy(en: dict) -> None:
        en['x'] = en['spawn_x']
        en['y'] = en['spawn_y']
        en['z'] = en.get('spawn_z', en.get('z', 0.0))
        en['pa'] = en.get('spawn_pa', en['pa'])
        en['hp'] = en['max_hp']
        en['a'] = True
        en['dying'] = 0
        en['stun'] = 0
        en['alert'] = False
        en['ls'] = 0
        en['d_flash'] = 0
        en['anim_frame'] = 0
        en['anim_state'] = 0
        en['attack_from'] = None
        en['attack_ticks'] = 0
        en['react_key'] = None
        en['react_left'] = 0

    # ------------------------------------------------------------------
    #  State snapshots for protocol encoding
    # ------------------------------------------------------------------
    def get_all_player_states(self) -> list[dict]:
        states = []
        for player_id, eid in self.players.items():
            pos = self.entities.get_component(eid, Position)
            rot = self.entities.get_component(eid, Rotation)
            hp = self.entities.get_component(eid, Health)
            pl = self.entities.get_component(eid, Player)
            wp = self.entities.get_component(eid, WeaponComponent)
            if not (pos and rot and hp and pl and wp):
                continue
            states.append({
                "id": player_id,
                "x": pos.x,
                "y": pos.y,
                # Support height (slab top or host floor).  The client only
                # displays it; movement authority stays on the server.
                "z": pos.z,
                "angle": rot.angle,
                "health": hp.value,
                "state": pl.state,
                "wpn": wp.current,
                "ammo": dict(wp.ammo),
                # Ticks left before this weapon can fire again. Read live from
                # the component (not from the last decision) so the client sees
                # the cooldown counting down; fire_seq is filled in by the
                # server from the session, which is where intents are numbered.
                "fire_ready": wp.fire_cooldown,
                "name": pl.name,
                # Armor and the active buff travel with the player record
                # because both are per-player state the HUD already has a
                # place for; neither is derived from anything else in the
                # snapshot, so sending them separately would mean a second
                # source of truth about the same player.
                "armor": self._armor_state(eid),
                "powerup": self._powerup_state(eid),
                # Key bitmask (R/Y/B) and the advisory reason for the last
                # "use" attempt (0 = none/ok).  Both are per-player state with
                # no other source in the snapshot.
                "keys": self._player_keys(eid),
                "use_reason": self.get_use_reason(player_id),
                # Match stats ride in the player record so the end screen reads
                # them from the same frame as the player (see protocol encode).
                "stats": self._stats_dict(eid),
            })
        return states

    def _stats_dict(self, eid: int) -> dict:
        st = self.entities.get_component(eid, Stats)
        if st is None:
            return {"kills": 0, "deaths": 0, "damage_dealt": 0,
                    "damage_taken": 0, "shots_fired": 0, "shots_hit": 0,
                    "items": 0, "secrets": 0}
        return {
            "kills": st.kills, "deaths": st.deaths,
            "damage_dealt": st.damage_dealt, "damage_taken": st.damage_taken,
            "shots_fired": st.shots_fired, "shots_hit": st.shots_hit,
            "items": st.items, "secrets": st.secrets,
        }

    def _armor_state(self, eid: int) -> dict | None:
        """``{'type', 'value'}`` for the HUD, or None when there is none.

        The HUD keys off ``arm['type']`` and ``arm['value']``, so those are the
        exact names here -- not the server-side component's ``kind``/``value``.
        """
        arm = self.entities.get_component(eid, Armor)
        if arm is None or arm.value <= 0:
            return None
        return {"type": arm.kind, "value": int(arm.value)}

    def _powerup_state(self, eid: int) -> str:
        """The active buff's name, or '' -- the HUD string verbatim.

        The countdown is deliberately *not* sent: the HUD draws the name only,
        and adding a timer field would mean the client animating something the
        server owns, which is how the two sides drift apart.
        """
        pu = self.entities.get_component(eid, Powerup)
        return pu.kind if pu is not None and pu.ticks > 0 else ""

    def get_enemy_states(self) -> list[dict]:
        return [
            {
                'id': e['id'], 'x': e['x'], 'y': e['y'], 'z': e.get('z', 0.0),
                'angle': e['pa'], 't': e['t'],
                'hp': e['hp'], 'state': 0 if e['a'] else 1,
                'd_flash': e.get('d_flash', 0),
            }
            for e in self.enemies if e['a'] or e.get('dying', 0) > 0
        ]

    def get_bullet_states(self) -> list[dict]:
        return [
            {'x': b['x'], 'y': b['y'], 'z': b.get('z', 0.0),
             'col': b['col'], 'dmg': b['dmg'],
             'from_player': b.get('from_player', False)}
            for b in self.bullets
        ]

    def get_corpse_states(self) -> list[dict]:
        return [
            {'x': c['x'], 'y': c['y'], 't': c['t'], 'col': c['col']}
            for c in self.corpses
        ]

    def get_impact_states(self) -> list[dict]:
        return [
            {'x': im['x'], 'y': im['y'], 'type': im['type'], 'id': im['id']}
            for im in self.impacts
        ]