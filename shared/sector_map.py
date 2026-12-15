from __future__ import annotations

import json
import math
import random
from dataclasses import dataclass
from pathlib import Path

from shared import mt1
from shared.map_data import TILE, GameMap

SECTOR_FORMAT = "sector"
SECTOR_FORMAT_VERSION = 2

MAP_FORMAT_TILE = 0
MAP_FORMAT_SECTOR = 1

# Element limits guard against maliciously huge maps (spec: sector-format).
MAX_VERTICES = 16384
MAX_LINEDEFS = 16384
MAX_SIDEDEFS = 32768
MAX_SECTORS = 2048
MAX_THINGS = 1024
MAX_SCRIPTS = 256
MAX_SECTOR_BYTES = 1_048_576

# Map script vocabulary. One script = one condition + one action; the strings
# are the on-disk values (see ``shared/text_map.py`` and ``shared/mt1.py``).
SCRIPT_CROSS = "cross"
SCRIPT_TARGET_LINE = "line"
SCRIPT_TARGET_SECTOR = "sector"
SCRIPT_SPAWN = "spawn"
SCRIPT_DELETE = "delete"
SCRIPT_SPAWN_WALL = "spawn_wall"
# Symmetric to spawn_wall: deactivate an authored linedef at runtime.  The
# target line index lives in ``MapScript.thing`` (the payload slot shared by
# every non-spawn action, so the .mt1/.mts record does not grow).
SCRIPT_DELETE_LINE = "delete_line"

# Types a scenario may spawn. Mirror of the keys of ``server.game_data``
# ``ENEMY_DB`` / ``ITEM_DB``; duplicated here because the shared model must
# not import the server. ``smoke_map_scripts.py`` keeps the three in sync.
SCRIPT_SPAWN_TYPES = frozenset((
    # enemies (ENEMY_DB)
    "soldier", "shotgunguy", "chaingunner", "imp", "spectre", "lost_soul",
    "pain_elemental", "hell_knight", "revenant", "arachnotron", "archvile",
    "cacodemon", "mancubus", "dog", "pinkie", "boss_baron", "boss_cyber",
    "boss_spider", "healer", "artillery",
    # items (ITEM_DB)
    "med", "med_small", "heart", "amm", "amm_small",
    "armor_green", "armor_blue", "berserk", "haste", "invuln",
    "key_red", "key_yellow", "key_blue",
    "wpn_0", "wpn_2", "wpn_3", "wpn_4", "wpn_5",
))

# Linedef flag: classic Doom "blocks players" bit (informational; one-sided
# linedefs always block regardless of flags).
LINEDEF_BLOCKING = 0x01

# Linedef flag: "solid wall" — a two-sided linedef that renders as an opaque
# wall and blocks movement, sight, hitscans and projectiles even when the
# neighbouring sectors have equal heights. Bit 0 stays reserved for
# LINEDEF_BLOCKING, so this one is bit 1.
LINE_FLAG_SOLID = 0x02

# Portal linedef flags. They reuse the spare bits of ``flags`` (which travels
# through .mts/.mt1 unchanged), so neither the map format nor the wire protocol
# grows a field. Bit 0 is the classic blocking bit and bit 1 is ``solid``.
# With all three bits clear a portal keeps its original symmetric behaviour.
PORTAL_FLAG_ONE_WAY = 0x04
PORTAL_EXIT_FRONT_FLAG = 0x08
PORTAL_EXIT_BACK_FLAG = 0x10
PORTAL_EXIT_MASK = PORTAL_EXIT_FRONT_FLAG | PORTAL_EXIT_BACK_FLAG

# Values of ``LineDef.portal_exit_side`` (a signed choice, not flags): 0 = the
# legacy "keep the approached face", +1 = the destination's front sidedef,
# -1 = its back sidedef.
PORTAL_EXIT_AUTO = 0
PORTAL_EXIT_FRONT = 1
PORTAL_EXIT_BACK = -1

# Maximum floor-height difference (world units, both directions) that a
# two-sided linedef lets an actor cross. Beyond it the linedef blocks like a
# wall. Symmetric: passability is one boolean per linedef.
STEP_HEIGHT = 24

# A floating sector is a solid slab, not a room: ``floor_h`` is its walkable
# top surface and ``ceil_h`` its underside, so the two heights are reversed
# relative to an ordinary sector and their difference is the slab thickness.
MIN_PLATFORM_THICKNESS = 8

# Vertical clearance (world units) an actor needs between its support and the
# nearest ceiling. Lives here, next to ``STEP_HEIGHT``, because it is a
# property of the geometry that the editor must show and the server enforce —
# not a balance number.
ACTOR_HEIGHT = 56
# Eye/shoot origin height above the actor's support surface. Matches
# engine.constants.CAM_Z so server traces and rendering agree on height.
EYE_HEIGHT = 41.0

# Linedef special: a door. The number matches ``SPECIAL_NAMES["дверь"]`` in
# ``shared/text_map.py``. A door is an ordinary two-sided linedef that blocks
# movement, sight, hitscans and shots only while it is shut; the runtime state
# lives on the server (see ``server/game_world.py``), never on the map data.
SPECIAL_DOORS = 2

# Linedef special: a linear portal. Any two linedefs (one- or two-sided) point
# at each other with ``tag`` = the partner's index. Crossing one moves the actor
# to the other; looking at one shows the space behind the other (see
# ``portal_transform``). The number is the reserved ``SPECIAL_NAMES["телепорт"]``
# code from ``shared/text_map.py``; no new field and no protocol change is involved.
SPECIAL_PORTAL = 8

# Middle textures that mark a door and its lock. ``door_D`` is unkeyed; the
# colour letters coincide with the key colours (Doom convention).
DOOR_TEXTURE_NONE = "door_D"
DOOR_TEXTURES = ("door_D", "door_R", "door_Y", "door_B")

# Lock colour carried by each door texture (``None`` = no key needed).
DOOR_LOCK_BY_TEXTURE = {
    "door_D": None,
    "door_R": "red",
    "door_Y": "yellow",
    "door_B": "blue",
}
DOOR_TEXTURE_BY_LOCK = {
    None: "door_D", "red": "door_R", "yellow": "door_Y", "blue": "door_B",
}

# Key item type per colour, and the per-player bitmask bit of each colour.
KEY_TYPES = {"red": "key_red", "yellow": "key_yellow", "blue": "key_blue"}
KEY_BITS = {"red": 0x01, "yellow": 0x02, "blue": 0x04}
KEY_LOCK_BY_ITEM = {v: k for k, v in KEY_TYPES.items()}

# Bounds used when an editor clamps a sector's floor/ceiling pair.
MIN_SECTOR_HEIGHT = -512
MAX_SECTOR_HEIGHT = 1024


@dataclass(slots=True)
class Vertex:
    x: float
    y: float


@dataclass(slots=True)
class LineDef:
    v1: int
    v2: int
    flags: int = 0
    special: int = 0
    tag: int = 0
    front: int = -1
    back: int = -1
    # runtime-only: index of the script that spawned this linedef (spawn_wall),
    # -1 for authored geometry. Not serialized to .mt1/.mts.
    origin_script: int = -1

    @property
    def two_sided(self) -> bool:
        return self.back >= 0

    @property
    def solid(self) -> bool:
        """True when this two-sided linedef is an opaque wall."""
        return bool(self.flags & LINE_FLAG_SOLID)

    @solid.setter
    def solid(self, value: bool) -> None:
        if value:
            self.flags |= LINE_FLAG_SOLID
        else:
            self.flags &= ~LINE_FLAG_SOLID

    @property
    def portal_one_way(self) -> bool:
        """True when this endpoint sends actors through but not back."""
        return bool(self.flags & PORTAL_FLAG_ONE_WAY)

    @portal_one_way.setter
    def portal_one_way(self, value: bool) -> None:
        if value:
            self.flags |= PORTAL_FLAG_ONE_WAY
        else:
            self.flags &= ~PORTAL_FLAG_ONE_WAY

    @property
    def portal_exit_side(self) -> int:
        """Forced destination side: ``PORTAL_EXIT_AUTO/FRONT/BACK``.

        Raw flags may carry both side bits (imported maps are not rewritten);
        FRONT wins deterministically in that case.
        """
        if self.flags & PORTAL_EXIT_FRONT_FLAG:
            return PORTAL_EXIT_FRONT
        if self.flags & PORTAL_EXIT_BACK_FLAG:
            return PORTAL_EXIT_BACK
        return PORTAL_EXIT_AUTO

    @portal_exit_side.setter
    def portal_exit_side(self, value: int) -> None:
        if value not in (PORTAL_EXIT_AUTO, PORTAL_EXIT_FRONT,
                         PORTAL_EXIT_BACK):
            raise ValueError(f"unknown portal exit side: {value!r}")
        self.flags &= ~PORTAL_EXIT_MASK
        if value == PORTAL_EXIT_FRONT:
            self.flags |= PORTAL_EXIT_FRONT_FLAG
        elif value == PORTAL_EXIT_BACK:
            self.flags |= PORTAL_EXIT_BACK_FLAG


@dataclass(slots=True)
class SideDef:
    upper: str = "-"
    mid: str = "wall"
    lower: str = "-"
    x_off: int = 0
    y_off: int = 0
    sector: int = 0


@dataclass(slots=True)
class Sector:
    floor_h: int = 0
    ceil_h: int = 128
    floor_tex: str = "floor"
    ceil_tex: str = "ceiling"
    light: int = 160
    special: int = 0
    tag: int = 0
    floating: bool = False


@dataclass(slots=True)
class Thing:
    x: float
    y: float
    type: str = "player1"
    angle: int = 0
    z: float = 0.0


@dataclass(slots=True)
class MapScript:
    """One authored condition/action pair attached to a sector map.

    ``target`` is an index into ``linedefs`` or ``sectors`` (per
    ``target_kind``); ``thing`` is an index into ``things`` for ``delete``
    or into ``linedefs`` for ``delete_line``.
    ``obj_type``/``x``/``y`` describe a ``spawn``. Unused fields keep
    harmless defaults so a partially authored draft is still serializable.
    """

    cond: str = SCRIPT_CROSS
    target_kind: str = SCRIPT_TARGET_LINE
    target: int = 0
    action: str = SCRIPT_SPAWN
    obj_type: str = ""
    x: float = 0.0
    y: float = 0.0
    thing: int = -1
    # spawn_wall: world endpoints of the one-sided wall segment (x2/y2 are
    # only meaningful when action == SCRIPT_SPAWN_WALL).  They ride along in
    # the JSON history too, or undo would silently turn a wall into a point.
    x2: float = 0.0
    y2: float = 0.0


def _dist2_point_seg(px: float, py: float, x1: float, y1: float,
                     x2: float, y2: float) -> float:
    dx = x2 - x1
    dy = y2 - y1
    if dx == 0.0 and dy == 0.0:
        return (px - x1) ** 2 + (py - y1) ** 2
    t = ((px - x1) * dx + (py - y1) * dy) / (dx * dx + dy * dy)
    if t < 0.0:
        t = 0.0
    elif t > 1.0:
        t = 1.0
    qx = x1 + t * dx
    qy = y1 + t * dy
    return (px - qx) ** 2 + (py - qy) ** 2


def _orient(ax: float, ay: float, bx: float, by: float,
            cx: float, cy: float) -> int:
    v = (bx - ax) * (cy - ay) - (by - ay) * (cx - ax)
    if abs(v) < 1e-9:
        return 0
    return 1 if v > 0 else -1


def _segments_cross(ax: float, ay: float, bx: float, by: float,
                    cx: float, cy: float, dx: float, dy: float) -> bool:
    return _segment_cross_t(ax, ay, bx, by, cx, cy, dx, dy) is not None


def _segment_cross_t(ax: float, ay: float, bx: float, by: float,
                     cx: float, cy: float, dx: float, dy: float) -> float | None:
    """Param t on AB where AB crosses CD, or None."""
    o1 = _orient(ax, ay, bx, by, cx, cy)
    o2 = _orient(ax, ay, bx, by, dx, dy)
    o3 = _orient(cx, cy, dx, dy, ax, ay)
    o4 = _orient(cx, cy, dx, dy, bx, by)
    if o1 == o2 or o3 == o4:
        return None
    rpx, rpy = bx - ax, by - ay
    spx, spy = dx - cx, dy - cy
    rxs = rpx * spy - rpy * spx
    if abs(rxs) < 1e-12:
        return None
    q_p_x, q_p_y = cx - ax, cy - ay
    t = (q_p_x * spy - q_p_y * spx) / rxs
    return t


class SectorMap:
    """DOOM-style sector map: vertices, linedefs, sidedefs, sectors, things.

    Provides the same interface the server already uses on ``GameMap``
    (``is_wall_px`` / ``can_move_px`` / ``has_los_px`` / ``spawn_px``)
    plus sector-specific geometry helpers.
    """

    def __init__(
        self,
        verts: list[Vertex] | None = None,
        linedefs: list[LineDef] | None = None,
        sidedefs: list[SideDef] | None = None,
        sectors: list[Sector] | None = None,
        things: list[Thing] | None = None,
        scripts: list[MapScript] | None = None,
    ):
        self.verts: list[Vertex] = verts if verts is not None else []
        self.linedefs: list[LineDef] = linedefs if linedefs is not None else []
        self.sidedefs: list[SideDef] = sidedefs if sidedefs is not None else []
        self.sectors: list[Sector] = sectors if sectors is not None else []
        self.things: list[Thing] = things if things is not None else []
        self.scripts: list[MapScript] = scripts if scripts is not None else []
        self._polys = None       # per-sector loops cache
        self._index = None       # spatial grid of blocking lines cache
        self._bsp = None         # BSP slices carried in an .mt1 file (if any)
        self._reject = None      # (bytes, n) REJECT table (built lazily)
        self._blocking = None    # per-linedef passability cache (built lazily)

    # --- serialization -----------------------------------------------------
    def to_json(self) -> dict:
        return {
            "format": SECTOR_FORMAT,
            "version": SECTOR_FORMAT_VERSION,
            "vertices": [[v.x, v.y] for v in self.verts],
            "linedefs": [
                [ld.v1, ld.v2, ld.flags, ld.special, ld.tag, ld.front, ld.back]
                for ld in self.linedefs
            ],
            "sidedefs": [
                [sd.upper, sd.mid, sd.lower, sd.x_off, sd.y_off, sd.sector]
                for sd in self.sidedefs
            ],
            "sectors": [
                [s.floor_h, s.ceil_h, s.floor_tex, s.ceil_tex, s.light,
                 s.special, s.tag, s.floating]
                for s in self.sectors
            ],
            "things": [
                [t.x, t.y, t.type, t.angle, t.z] for t in self.things
            ],
            "scripts": [
                [s.cond, s.target_kind, s.target, s.action, s.obj_type,
                 s.x, s.y, s.thing, s.x2, s.y2] for s in self.scripts
            ],
        }

    @staticmethod
    def from_json(data: dict) -> SectorMap:
        if not isinstance(data, dict):
            raise ValueError("sector map: not a JSON object")
        fmt = data.get("format")
        if fmt != SECTOR_FORMAT:
            raise ValueError(f"unknown map format: {fmt!r}")
        ver = data.get("version")
        if ver not in (1, SECTOR_FORMAT_VERSION):
            raise ValueError(f"unsupported sector format version: {ver!r}")
        try:
            verts = [Vertex(float(v[0]), float(v[1])) for v in data["vertices"]]
            linedefs = [
                LineDef(int(ld[0]), int(ld[1]), int(ld[2]), int(ld[3]),
                        int(ld[4]), int(ld[5]), int(ld[6]))
                for ld in data["linedefs"]
            ]
            sidedefs = [
                SideDef(str(sd[0]), str(sd[1]), str(sd[2]), int(sd[3]),
                        int(sd[4]), int(sd[5]))
                for sd in data["sidedefs"]
            ]
            sectors = [
                Sector(int(s[0]), int(s[1]), str(s[2]), str(s[3]), int(s[4]),
                       int(s[5]), int(s[6]),
                       bool(s[7]) if len(s) > 7 else False)
                for s in data["sectors"]
            ]
            things = [
                Thing(float(t[0]), float(t[1]), str(t[2]), int(t[3]),
                      float(t[4]))
                for t in data["things"]
            ]
            scripts = [
                MapScript(str(s[0]), str(s[1]), int(s[2]), str(s[3]),
                          str(s[4]), float(s[5]), float(s[6]), int(s[7]),
                          float(s[8]) if len(s) > 8 else 0.0,
                          float(s[9]) if len(s) > 9 else 0.0)
                for s in data.get("scripts", [])
            ]
        except (KeyError, IndexError, TypeError, ValueError) as exc:
            raise ValueError(f"sector map: malformed payload: {exc}") from exc
        return SectorMap(verts, linedefs, sidedefs, sectors, things, scripts)

    def to_mt1(self, extra_lumps: dict[str, bytes] | None = None) -> bytes:
        """Serialize to an ``.mt1`` container (geometry + optional BSP lumps)."""
        lumps = mt1.encode_geometry(
            [(v.x, v.y) for v in self.verts],
            [(ld.v1, ld.v2, ld.flags, ld.special, ld.tag, ld.front, ld.back)
             for ld in self.linedefs],
            [(sd.upper, sd.mid, sd.lower, sd.x_off, sd.y_off, sd.sector)
             for sd in self.sidedefs],
            [(s.floor_h, s.ceil_h, s.floor_tex, s.ceil_tex, s.light,
              s.special, s.tag) for s in self.sectors],
            [(t.x, t.y, t.type, t.angle, t.z) for t in self.things],
            [s.floating for s in self.sectors],
        )
        if self.scripts:
            lumps[mt1.L_SCRIPTS] = mt1.encode_scripts([
                (s.cond, s.target_kind, s.target, s.action, s.obj_type,
                 s.x, s.y, s.thing, s.x2, s.y2) for s in self.scripts
            ])
        if extra_lumps:
            lumps.update(extra_lumps)
        return mt1.pack(lumps)

    @staticmethod
    def _model_from_lumps(lumps: dict[str, bytes]) -> SectorMap:
        """Build a model from decoded geometry + the optional ``SFLAGS``."""
        verts, linedefs, sidedefs, sectors, things = mt1.decode_geometry(lumps)
        flags = mt1.decode_sflags(lumps.get(mt1.L_SFLAGS), len(sectors))
        scripts = [MapScript(*sc) for sc in
                   mt1.decode_scripts(lumps.get(mt1.L_SCRIPTS))]
        return SectorMap(
            [Vertex(v[0], v[1]) for v in verts],
            [LineDef(*ld) for ld in linedefs],
            [SideDef(upper=sd[0], mid=sd[1], lower=sd[2], x_off=sd[3],
                     y_off=sd[4], sector=sd[5]) for sd in sidedefs],
            [Sector(floor_h=s[0], ceil_h=s[1], floor_tex=s[2], ceil_tex=s[3],
                    light=s[4], special=s[5], tag=s[6], floating=flags[i])
             for i, s in enumerate(sectors)],
            [Thing(t[0], t[1], t[2], t[3], t[4]) for t in things],
            scripts,
        )

    @staticmethod
    def from_mt1(data: bytes,
                  extra_lumps: dict[str, bytes] | None = None) -> SectorMap:
        """Build a model from ``.mt1`` bytes (geometry; BSP lumps ignored here)."""
        if len(data) > MAX_SECTOR_BYTES:
            raise ValueError("sector map: payload too large")
        lumps = mt1.unpack(data)
        if extra_lumps:
            lumps.update(extra_lumps)
        sm = SectorMap._model_from_lumps(lumps)
        # BSP slices (if the file was saved with them) ride along so the
        # scene can reuse them instead of rebuilding (task 2.3).
        if (mt1.L_SEGS in lumps and mt1.L_SUBSECTORS in lumps
                and mt1.L_NODES in lumps):
            sm._bsp = {
                "lumps": lumps,
                "verts": mt1.decode_vertices(lumps.get(mt1.L_VERTEXES, b"")),
            }
        return sm

    def to_bytes(self) -> bytes:
        return self.to_mt1()

    @staticmethod
    def from_bytes(data: bytes) -> SectorMap:
        return SectorMap.from_mt1(data)

    @staticmethod
    def validate_bytes(data: bytes) -> list[str]:
        """Container-level validation of ``.mt1`` bytes.

        Returns a detailed list of errors (catalog bounds, checksum, version,
        NAMES references, model limits/references, spawn presence,
        ``floor_h <= ceil_h``). Empty list = fully valid map.
        """
        if len(data) > MAX_SECTOR_BYTES:
            return [f"sector map: payload too large "
                    f"({len(data)} > {MAX_SECTOR_BYTES})"]
        try:
            lumps = mt1.unpack(data)
        except mt1.Mt1Error as exc:
            return [f"container: {exc}"]
        try:
            sm = SectorMap._model_from_lumps(lumps)
        except mt1.Mt1Error as exc:
            return [f"geometry: {exc}"]
        return sm.validate()

    @staticmethod
    def validate_network(data: bytes) -> SectorMap | None:
        """Build a SectorMap from untrusted client bytes, or None."""
        if SectorMap.validate_bytes(data):
            return None
        return SectorMap.from_mt1(data)

    @staticmethod
    def load(path: str | Path) -> SectorMap:
        """Load a sector map. Reads ``.mt1`` containers and, as backwards
        compatible import, old ``"format": "sector"`` JSON maps."""
        with open(path, "rb") as f:
            data = f.read()
        if data.startswith(b"{") or data.startswith(b"["):
            try:
                return SectorMap.from_json(json.loads(data.decode("utf-8")))
            except (json.JSONDecodeError, UnicodeDecodeError) as exc:
                raise ValueError(f"sector map: invalid JSON: {exc}") from exc
        return SectorMap.from_mt1(data)

    def save(self, path: str | Path) -> None:
        with open(path, "wb") as f:
            f.write(self.to_mt1())

    # --- validation --------------------------------------------------------
    def validate(self) -> list[str]:
        errs: list[str] = []
        if len(self.verts) > MAX_VERTICES:
            errs.append(f"too many vertices: {len(self.verts)}")
        if len(self.linedefs) > MAX_LINEDEFS:
            errs.append(f"too many linedefs: {len(self.linedefs)}")
        if len(self.sidedefs) > MAX_SIDEDEFS:
            errs.append(f"too many sidedefs: {len(self.sidedefs)}")
        if len(self.sectors) > MAX_SECTORS:
            errs.append(f"too many sectors: {len(self.sectors)}")
        if len(self.things) > MAX_THINGS:
            errs.append(f"too many things: {len(self.things)}")
        if len(self.scripts) > MAX_SCRIPTS:
            errs.append(f"too many scripts: {len(self.scripts)}")

        n_verts = len(self.verts)
        n_sides = len(self.sidedefs)
        n_secs = len(self.sectors)

        if n_secs < 1:
            errs.append("map has no sectors")

        pair_count: dict[tuple[int, int], int] = {}
        for i, ld in enumerate(self.linedefs):
            if not (0 <= ld.v1 < n_verts) or not (0 <= ld.v2 < n_verts):
                errs.append(f"linedef {i}: vertex index out of range")
                continue
            if ld.v1 == ld.v2:
                errs.append(f"linedef {i}: vertices are identical")
            if ld.front < 0 or ld.front >= n_sides:
                errs.append(f"linedef {i}: missing front sidedef")
            if ld.back < -1 or ld.back >= n_sides:
                errs.append(f"linedef {i}: back sidedef index out of range")
            if (ld.flags & LINE_FLAG_SOLID) and ld.back < 0:
                errs.append(
                    f"linedef {i}: solid flag on a one-sided linedef"
                )
            key = (ld.v1, ld.v2) if ld.v1 <= ld.v2 else (ld.v2, ld.v1)
            pair_count[key] = pair_count.get(key, 0) + 1

        for i, sd in enumerate(self.sidedefs):
            if not (0 <= sd.sector < n_secs):
                errs.append(f"sidedef {i}: sector {sd.sector} out of range")

        for i, s in enumerate(self.sectors):
            if s.floating:
                if s.floor_h - s.ceil_h < MIN_PLATFORM_THICKNESS:
                    errs.append(
                        f"sector {i}: floating slab {s.ceil_h}..{s.floor_h}"
                        f" is thinner than {MIN_PLATFORM_THICKNESS}"
                    )
            elif s.floor_h > s.ceil_h:
                errs.append(
                    f"sector {i}: floor {s.floor_h} above ceiling {s.ceil_h}"
                )

        # Duplicate vertex pairs are allowed only for two-sided borders.
        dup: dict[tuple[int, int], list[int]] = {}
        for i, ld in enumerate(self.linedefs):
            if ld.v1 == ld.v2 or not (0 <= ld.v1 < n_verts and 0 <= ld.v2 < n_verts):
                continue
            key = (ld.v1, ld.v2) if ld.v1 <= ld.v2 else (ld.v2, ld.v1)
            dup.setdefault(key, []).append(i)
        for key, ids in dup.items():
            if len(ids) < 2:
                continue
            if not all(self.linedefs[i].two_sided for i in ids):
                errs.append(
                    f"duplicate one-sided linedefs at vertices {key}"
                )

        # Front sidedefs must reference an existing sector (already covered by
        # sidedef sector bounds, but front side itself must exist).
        for i, ld in enumerate(self.linedefs):
            if 0 <= ld.front < n_sides and not (
                0 <= self.sidedefs[ld.front].sector < n_secs
            ):
                errs.append(f"linedef {i}: front side has no valid sector")

        # Doors: a door is a two-sided linedef whose lock is carried by the
        # middle texture. Both faces must name a door texture and agree on the
        # lock, so the visible twin never disagrees about whether a key opens.
        for i, ld in enumerate(self.linedefs):
            if ld.special != SPECIAL_DOORS:
                continue
            if ld.back < 0:
                errs.append(f"linedef {i}: door must connect two sectors")
                continue
            if not (0 <= ld.front < n_sides and 0 <= ld.back < n_sides):
                continue  # bad sidedef index already reported above
            ft = self.sidedefs[ld.front].mid
            bt = self.sidedefs[ld.back].mid
            if ft not in DOOR_LOCK_BY_TEXTURE:
                errs.append(
                    f"linedef {i}: door front texture «{ft}» is not a door "
                    f"texture ({', '.join(DOOR_TEXTURES)})")
            if bt not in DOOR_LOCK_BY_TEXTURE:
                errs.append(
                    f"linedef {i}: door back texture «{bt}» is not a door "
                    f"texture ({', '.join(DOOR_TEXTURES)})")
            if (ft in DOOR_LOCK_BY_TEXTURE and bt in DOOR_LOCK_BY_TEXTURE
                    and DOOR_LOCK_BY_TEXTURE[ft] != DOOR_LOCK_BY_TEXTURE[bt]):
                errs.append(
                    f"linedef {i}: door lock differs between sides "
                    f"(«{ft}» / «{bt}»)")

        # Linear portals: a symmetric pair of linedefs of ANY sidedness. A
        # half-link (or a link aimed at a door/wall) would leave the client
        # rendering a window into nothing and the server teleporting into a
        # dead end, so the map is rejected instead of degrading silently. The
        # tag is an array index, hence in-range is checked before dereferencing
        # it. The special/tag link stays symmetric even for a one-way portal:
        # ``portal_one_way`` marks the endpoint that remains a SOURCE, so an
        # asymmetric flag makes A -> B without B -> A. Two-sided portals keep
        # both sectors connected: the crossing side is preserved (front ->
        # front, back -> back) unless the author forces a different exit side.
        # One-way/exit flags are per-line settings, not link state: they may be
        # configured on ANY line (even unlinked or without a partner sidedef)
        # and are simply ignored until that line becomes a portal endpoint.
        for i, ld in enumerate(self.linedefs):
            if ld.special != SPECIAL_PORTAL:
                continue
            j = ld.tag
            if j == i or not 0 <= j < len(self.linedefs):
                errs.append(f"linedef {i}: portal tag {j} is not another line")
                continue
            other = self.linedefs[j]
            if other.special != SPECIAL_PORTAL:
                errs.append(f"linedef {i}: partner {j} is not a portal")
            if other.tag != i:
                errs.append(f"linedef {i}: partner {j} points back to "
                            f"{other.tag}, not to {i}")

        # Floating slabs: the topology is free (a plate may share a border,
        # abut a wall from the side, span several sectors or another plate).
        # The one data invariant that matters is that the ``solid`` flag is
        # meaningless on a plate border: ``line_blocks`` ignores it, so it is
        # reported instead of silently doing nothing.
        for i, ld in enumerate(self.linedefs):
            if not (0 <= ld.front < n_sides):
                continue
            fs = self.sidedefs[ld.front].sector
            bs = (self.sidedefs[ld.back].sector
                  if 0 <= ld.back < n_sides else -1)
            f_float = 0 <= fs < n_secs and self.sectors[fs].floating
            b_float = 0 <= bs < n_secs and self.sectors[bs].floating
            if (f_float != b_float) and ld.solid:
                errs.append(
                    f"linedef {i}: solid flag on a floating sector border")

        if not any(t.type == "player1" for t in self.things):
            errs.append("map has no player1 spawn")
        key_types = set(KEY_TYPES.values())
        for i, t in enumerate(self.things):
            if not (math.isfinite(t.x) and math.isfinite(t.y)):
                errs.append(f"thing {i}: non-finite coordinates")
                continue
            if n_secs < 1:
                continue
            containing = self.sectors_at(t.x, t.y)
            if not containing:
                if t.type in key_types:
                    errs.append(
                        f"thing {i}: key «{t.type}» is outside every sector")
                continue
            inner = containing[0]
            ordinary = [si for si in containing
                        if not self.sectors[si].floating]
            if not ordinary:
                errs.append(
                    f"thing {i}: stands on floating sector {inner}")
                continue
            feet = self.floor_under(t.x, t.y)
            if self.support_at(t.x, t.y, feet, allow_platforms=False) is None:
                errs.append(f"thing {i}: no floor with enough headroom")

        # Map scripts: the condition and action vocabularies are closed, every
        # index is an array index, and a spawn point must be a walkable spot on
        # an ordinary floor (the same rule as a placed thing). A floating slab
        # is a valid *target*, but never a spawn surface for a scenario.
        for i, sc in enumerate(self.scripts):
            if sc.cond != SCRIPT_CROSS:
                errs.append(f"script {i}: unknown condition «{sc.cond}»")
            if sc.target_kind == SCRIPT_TARGET_LINE:
                if not 0 <= sc.target < len(self.linedefs):
                    errs.append(
                        f"script {i}: line target {sc.target} out of range")
            elif sc.target_kind == SCRIPT_TARGET_SECTOR:
                if not 0 <= sc.target < n_secs:
                    errs.append(
                        f"script {i}: sector target {sc.target} out of range")
            else:
                errs.append(
                    f"script {i}: unknown target kind «{sc.target_kind}»")
            if sc.action == SCRIPT_SPAWN:
                if sc.obj_type not in SCRIPT_SPAWN_TYPES:
                    errs.append(
                        f"script {i}: unknown spawn type «{sc.obj_type}»")
                if not (math.isfinite(sc.x) and math.isfinite(sc.y)):
                    errs.append(f"script {i}: non-finite spawn point")
                elif n_secs:
                    containing = self.sectors_at(sc.x, sc.y)
                    ordinary = [si for si in containing
                                if not self.sectors[si].floating]
                    if not ordinary:
                        errs.append(
                            f"script {i}: spawn point outside ordinary sector")
                    elif self.support_at(sc.x, sc.y, self.floor_under(sc.x, sc.y),
                                         allow_platforms=False) is None:
                        errs.append(
                            f"script {i}: spawn point has no floor with "
                            f"enough headroom")
            elif sc.action == SCRIPT_DELETE:
                if not 0 <= sc.thing < len(self.things):
                    errs.append(
                        f"script {i}: thing {sc.thing} out of range")
            elif sc.action == SCRIPT_DELETE_LINE:
                if not 0 <= sc.thing < len(self.linedefs):
                    errs.append(
                        f"script {i}: line {sc.thing} out of range")
            elif sc.action == SCRIPT_SPAWN_WALL:
                if not (math.isfinite(sc.x) and math.isfinite(sc.y)
                        and math.isfinite(sc.x2) and math.isfinite(sc.y2)):
                    errs.append(f"script {i}: wall has non-finite endpoints")
                elif (sc.x, sc.y) == (sc.x2, sc.y2):
                    errs.append(f"script {i}: wall has zero length")
                elif n_secs:
                    # both ends must sit on an ordinary sector floor
                    for ex, ey in ((sc.x, sc.y), (sc.x2, sc.y2)):
                        containing = self.sectors_at(ex, ey)
                        ordinary = [si for si in containing
                                    if not self.sectors[si].floating]
                        if not ordinary:
                            errs.append(
                                f"script {i}: wall end ({ex:g},{ey:g}) "
                                f"outside ordinary sector")
                            break
                        if self.floor_under(ex, ey) is None:
                            errs.append(
                                f"script {i}: wall end ({ex:g},{ey:g}) "
                                f"has no floor")
                            break
            else:
                errs.append(f"script {i}: unknown action «{sc.action}»")

        return errs

    # --- geometry services -------------------------------------------------
    def invalidate(self) -> None:
        """Drop polygon/index caches after geometry edits."""
        self._polys = None
        self._index = None
        self._bsp = None   # stored BSP slices are stale once geometry changed
        self._blocking = None  # passability depends on flags and floor heights
        self._reject = None    # REJECT is built from geometry + blocking set

    def spawn_script_wall(self, sc) -> int | None:
        """Insert a one-sided wall segment authored by a ``spawn_wall`` script.

        Accepts both the server's enriched dict and the client's ``MapScript``
        (the map data itself): prediction reads authored records straight from
        the loaded map, while the server passes a compiled record carrying
        ``script_index``.  One normalizer keeps the two paths from diverging.

        Returns the new linedef index, or ``None`` when the wall is degenerate
        or has no host sector (a wall must sit on an ordinary sector floor).
        The linedef carries ``origin_script`` so a later script edit can find
        the walls a script owns; it is runtime-only and never serialized.
        """
        if isinstance(sc, dict):
            get = sc.get
        else:
            def get(key, default=None):
                return getattr(sc, key, default)
        x1, y1 = get('x', 0.0), get('y', 0.0)
        x2, y2 = get('x2', 0.0), get('y2', 0.0)
        if (x1, y1) == (x2, y2):
            return None
        mid_x, mid_y = (x1 + x2) * 0.5, (y1 + y2) * 0.5
        host = self.find_sector_at(mid_x, mid_y)
        if host is None or host < 0:
            return None
        if 0 <= host < len(self.sectors) and self.sectors[host].floating:
            return None
        front = len(self.sidedefs)
        self.sidedefs.append(SideDef(upper='', mid='wall', lower='',
                                     x_off=0, y_off=0, sector=host))
        v1, v2 = len(self.verts), len(self.verts) + 1
        self.verts.append(Vertex(x1, y1))
        self.verts.append(Vertex(x2, y2))
        ld = LineDef(v1=v1, v2=v2, front=front, back=-1,
                     origin_script=get('script_index', -1))
        self.linedefs.append(ld)
        self.invalidate()
        return len(self.linedefs) - 1

    def remove_script_walls(self, script_index: int) -> int:
        """Deactivate every wall spawned by ``script_index`` (both sides
        cleared). Returns how many walls were removed."""
        count = 0
        for ld in self.linedefs:
            if getattr(ld, 'origin_script', -1) == script_index:
                ld.front = ld.back = -1
                count += 1
        if count:
            self.invalidate()
        return count

    def delete_script_line(self, li: int) -> bool:
        """Deactivate an authored linedef at runtime (a ``delete_line`` action).

        Both sidedefs are cleared, which is the same representation a removed
        script-spawned wall uses: ``line_blocks`` sees no geometry, the BSP and
        the flat polygon builder drop the edge, and no additional sidedef or
        vertex is allocated.  The indexed record stays in place so every other
        linedef/sector/thing reference keeps its index for the rest of the
        party.  Returns ``True`` when a live line was actually deactivated.
        """
        if not 0 <= li < len(self.linedefs):
            return False
        ld = self.linedefs[li]
        if ld.front < 0 and ld.back < 0:
            return False
        ld.front = ld.back = -1
        self.invalidate()
        return True

    @staticmethod
    def script_frame(frame: tuple, x: float, y: float) -> int:
        """Signed side of a line frame: +1 normal side, -1 other, 0 on it."""
        ax, ay, _tx, _ty, nx, ny, _length = frame
        d = (x - ax) * nx + (y - ay) * ny
        if d > 1e-9:
            return 1
        if d < -1e-9:
            return -1
        return 0

    @staticmethod
    def script_crossed(frame: tuple, moves: list[tuple],
                       prev_side: list[int] | dict[int, int],
                       idx: int) -> bool:
        """One shared crossing rule for line-target scripts (swept test).

        The swept sub-steps in ``moves`` catch a dash that would otherwise
        jump over the line; a sign change only counts when the movement
        segment actually meets the authored segment (``u`` in [0, length]).
        ``prev_side`` pins a step that starts exactly on the line to the
        side the actor was on last tick.  Portal crossings are a server
        concern (they live in the party state, not the map) and stay in
        ``server/game_world.py``.  Returns True once; the caller owns the
        fired-set and the side bookkeeping.
        """
        ax, ay, tx, ty, _nx, _ny, length = frame
        if isinstance(prev_side, dict):
            side0 = prev_side.get(idx, 0)
        else:
            side0 = prev_side[idx] if 0 <= idx < len(prev_side) else 0
        for x0, y0, x1, y1 in moves:
            s0 = SectorMap.script_frame(frame, x0, y0)
            s1 = SectorMap.script_frame(frame, x1, y1)
            if s0 == 0:
                s0 = side0
            if s1 == 0 or s0 == 0 or s0 == s1:
                continue
            den = s0 - s1
            if abs(den) <= 1e-12:
                continue
            f = s0 / den
            if f < 0.0 or f > 1.0:
                continue
            hx = x0 + (x1 - x0) * f
            hy = y0 + (y1 - y0) * f
            u = ((hx - ax) * tx + (hy - ay) * ty) / length
            if 0.0 <= u <= 1.0:
                return True
        return False

    def _ensure_blocking(self) -> list[bool]:
        """Precomputed per-linedef passability for the hot collision paths.

        A linedef blocks when it is one-sided, when it carries the ``solid``
        flag, or when the neighbouring sectors' floors differ by more than
        ``STEP_HEIGHT`` (see ``line_blocks``). The hot loops in ``can_move_px``
        and ``has_los_px`` then only need a list index instead of re-deriving
        the rule per candidate per query.
        """
        if self._blocking is not None:
            return self._blocking
        self._blocking = [self.line_blocks(i)
                          for i in range(len(self.linedefs))]
        return self._blocking

    def line_blocks(self, li: int, extra_blocked: set[int] | None = None) -> bool:
        """True when linedef ``li`` blocks movement, sight, hitscan, shots.

        One-sided linedefs always block. A two-sided linedef with the ``solid``
        flag always blocks. Otherwise it is a portal that an actor may cross
        only when the neighbouring floor heights differ by no more than
        ``STEP_HEIGHT`` — symmetric, so the answer never depends on direction.

        ``extra_blocked`` is the set of linedefs that block for a *dynamic*
        reason only (shut doors): the map data is immutable, so the caller
        passes the current set instead of mutating flags.
        """
        if extra_blocked and li in extra_blocked:
            return True
        ld = self.linedefs[li]
        # A script-spawned wall whose author later removed it (both sides
        # cleared) is not geometry: it blocks nothing and renders nothing.
        if ld.front < 0 and ld.back < 0:
            return False
        n_sides = len(self.sidedefs)
        n_secs = len(self.sectors)
        # An ordinary<->floating border is not a wall: whether an actor fits
        # under/onto a slab is answered by ``support_at``. Floating-floating
        # borders are normal connections between slabs.
        f_float = False
        b_float = False
        if 0 <= ld.front < n_sides:
            fs0 = self.sidedefs[ld.front].sector
            f_float = 0 <= fs0 < n_secs and self.sectors[fs0].floating
        if 0 <= ld.back < n_sides:
            bs0 = self.sidedefs[ld.back].sector
            b_float = 0 <= bs0 < n_secs and self.sectors[bs0].floating
        if f_float != b_float:
            return False
        if ld.back < 0:
            return True
        if not (0 <= ld.front < n_sides and 0 <= ld.back < n_sides):
            return True
        fs = self.sidedefs[ld.front].sector
        bs = self.sidedefs[ld.back].sector
        if not (0 <= fs < n_secs and 0 <= bs < n_secs):
            return True
        if ld.flags & LINE_FLAG_SOLID:
            return True
        return abs(self.sectors[fs].floor_h
                   - self.sectors[bs].floor_h) > STEP_HEIGHT

    # --- linear portals (data side) ---------------------------------------
    def portal_pairs(self) -> dict[int, int]:
        """Valid ``{source linedef: destination linedef}`` crossings.

        A half-link (or a link to a line that points somewhere else) is not a
        portal: ``validate()`` reports it, and the runtime degrades to a plain
        wall instead of teleporting into an arbitrary place. The stored link is
        still symmetric, but ``portal_one_way`` marks the endpoint that STAYS
        a source: when only A carries the flag, B becomes a wall instead of a
        second crossing. Both endpoints flagged (or neither) keeps the pair
        bidirectional. Building the table once per scene/crossing keeps the
        hot render loop a dict lookup.
        """
        n = len(self.linedefs)
        pairs: dict[int, int] = {}
        for i, ld in enumerate(self.linedefs):
            if ld.special != SPECIAL_PORTAL:
                continue
            j = ld.tag
            if j == i or not 0 <= j < n:
                continue
            other = self.linedefs[j]
            if other.special != SPECIAL_PORTAL or other.tag != i:
                continue
            if not ld.portal_one_way and other.portal_one_way:
                continue
            pairs[i] = j
        return pairs

    @staticmethod
    def _line_frame(li: int, lds: list, verts: list) -> tuple | None:
        """``(x, y, tx, ty, nx, ny, length)`` of a portal linedef.

        A TWO-SIDED line's stored ``v1 -> v2`` direction is an authoring
        detail: two rooms sharing an edge may wind it either way, and a portal
        must not send a walker into the opposite room just because its partner
        was drawn from the other end.  Its frame is therefore canonicalised:
        the tangent is flipped when necessary so it points right, or down for
        a vertical line, and the origin moves to the other endpoint with it.

        A ONE-SIDED line is different: its single front side IS the room, and
        its raw winding is what makes the left normal point into that room.
        Canonicalising it would put the landing outside the room, so the raw
        frame is kept.  In both cases ``portal_transform`` preserves the SIGN
        of the normal distance: front stays front for a one-sided wall, and
        the canonical side stays the same for a two-sided doorway.
        """
        if not 0 <= li < len(lds):
            return None
        ld = lds[li]
        if not (0 <= ld.v1 < len(verts) and 0 <= ld.v2 < len(verts)):
            return None
        x, y = verts[ld.v1].x, verts[ld.v1].y
        dx, dy = verts[ld.v2].x - x, verts[ld.v2].y - y
        length = math.hypot(dx, dy)
        if length < 1e-9:
            return None
        tx, ty = dx / length, dy / length
        if ld.back < 0:
            # One-sided: the raw left normal is the front room's direction.
            return x, y, tx, ty, -ty, tx, length
        # Two-sided: canonical +x (or +y for vertical) makes the chosen side
        # independent of the map author's winding.  Flipping the tangent also
        # moves the origin to the old v2, so ``(dl - u * dl / sl)`` below still
        # lands inside the line segment.
        if tx < 0.0 or (abs(tx) <= 1e-12 and ty < 0.0):
            x, y = verts[ld.v2].x, verts[ld.v2].y
            tx, ty = -tx, -ty
        return x, y, tx, ty, -ty, tx, length

    def _line_front_sign(self, li: int,
                         frame: tuple | None = None) -> int:
        """Sign of the front sidedef along a frame's normal (+1 / -1).

        A sidedef's front is the LEFT of the stored ``v1 -> v2``; a two-sided
        line's frame may be flipped to a canonical direction, so the two
        tangents decide which side of that frame owns ``sidedefs[front]``.
        One-sided lines keep their raw frame, hence +1.
        """
        if frame is None:
            frame = self._line_frame(li, self.linedefs, self.verts)
        if frame is None:
            return 1
        ld = self.linedefs[li]
        if not (0 <= ld.v1 < len(self.verts) and 0 <= ld.v2 < len(self.verts)):
            return 1
        v1, v2 = self.verts[ld.v1], self.verts[ld.v2]
        raw_dx, raw_dy = v2.x - v1.x, v2.y - v1.y
        return -1 if raw_dx * frame[2] + raw_dy * frame[3] < 0.0 else 1

    def _portal_exit_sign(self, src: int, dst: int | None = None,
                          frame: tuple | None = None) -> int | None:
        """Exit side chosen on ``src``, expressed in ``dst``'s frame normal.

        ``None`` means "legacy": use the approached face. The CHOICE lives on
        the source line (the one being crossed); FRONT/BACK refer to the
        destination line's sidedefs. A sidedef's front is the LEFT of the
        stored ``v1 -> v2``, while ``_line_frame`` flips a two-sided line's
        tangent to a canonical direction. Comparing the two tangents tells us
        whether the destination's front is on the +normal or the -normal side
        of its frame without probing sectors (a room may be thin or wound
        either way). A one-sided line keeps its raw frame, so its front is
        always +normal.
        """
        choice = self.linedefs[src].portal_exit_side
        if choice == PORTAL_EXIT_AUTO:
            return None
        if dst is None:
            dst = src
        if frame is None:
            frame = self._line_frame(dst, self.linedefs, self.verts)
        if frame is None:
            return None
        front_sign = self._line_front_sign(dst, frame)
        return front_sign if choice == PORTAL_EXIT_FRONT else -front_sign

    def portal_transform(self, li: int, x: float, y: float, angle: float,
                         view: bool = False,
                         pairs: dict[int, int] | None = None
                         ) -> tuple[float, float, float] | None:
        """Map a point/facing through portal ``li`` onto its partner.

        Frames come from ``_line_frame()``: one-sided lines keep their raw
        frame (their front IS the room), two-sided lines use a canonical frame
        so the result does not depend on author winding.

        ``view=False`` is the physical crossing: by default the SIGN of the
        actor's normal distance to the source line is preserved on the
        destination line. For two-sided portals that means "same side of the
        doorway", not "same front/back field", which is exactly what an
        editor-drawn map needs: a walker approaching from the west of one
        vertical line comes out on the west side of the other even if its
        ``v1 -> v2`` was reversed. ``view=True`` mirrors that sign: the virtual
        camera stands on the opposite side of the destination line and looks
        through it into the room the actor would enter — the image seen in the
        window.

        The destination line may instead force ``portal_exit_side``: the actor
        lands on its front/back sidedef regardless of the approached face.
        When that side differs from the legacy face, the outgoing facing turns
        by pi as well, so the actor still walks AWAY from the threshold into
        the room it just entered. A forced side with no sector behind it is a
        preference the map cannot satisfy, not a wall: the editor lets the
        author set the chip on any line, and a one-sided portal's back is void.
        Such a crossing silently keeps the legacy face so the portal stays
        passable; both the walker and the virtual camera use this same choice.

        The transform is a similarity: the source tangent and normal both
        reverse onto the destination (``t -> -t', n -> -n'``) and distances
        scale by ``len(dest) / len(src)``, so doorways of different widths keep
        the same perspective. Endpoints map A2 -> B1 and A1 -> B2, so a ray
        through the left half of the source window exits through the right half
        of the destination line and screen columns keep their handedness — no
        horizontal mirror.
        """
        if pairs is None:
            pairs = self.portal_pairs()
        lj = pairs.get(li)
        if lj is None:
            return None
        src = self._line_frame(li, self.linedefs, self.verts)
        dst = self._line_frame(lj, self.linedefs, self.verts)
        if src is None or dst is None:
            return None
        ax, ay, stx, sty, snx, sny, sl = src
        bx, by, dtx, dty, dnx, dny, dl = dst
        rel_x, rel_y = x - ax, y - ay
        u = rel_x * stx + rel_y * sty
        d = rel_x * snx + rel_y * sny
        # The two doorways may have different lengths.  Matching their endpoints
        # is a SIMILARITY transform: the same scale must apply across the line
        # as along it, otherwise a ray through the window keeps its angle but
        # the virtual camera sits at the wrong distance and the picture zooms.
        scale = dl / sl
        # Destination origin is its SECOND vertex because the tangent reverses.
        ex = bx + (dl - u * scale) * dtx
        ey = by + (dl - u * scale) * dty
        # Legacy portals preserve the canonical side; a forced exit side is
        # expressed in the destination frame via its sidedef winding. The
        # distance magnitude still comes from the source crossing, so a thin
        # entry stays thin on the other side.
        exit_sign = self._portal_exit_sign(li, lj, dst)
        legacy_sign = 1.0 if d >= 0.0 else -1.0
        if exit_sign is not None:
            # Probe the PHYSICAL landing, not the mirrored camera. A forced
            # exit into the void would leave an impassable brick wall in the
            # editor's favourite layout (both portals one-sided, in one room).
            forced_x = ex + float(exit_sign) * abs(d) * scale * dnx
            forced_y = ey + float(exit_sign) * abs(d) * scale * dny
            if self.find_sector_at(forced_x, forced_y) < 0:
                exit_sign = None
        out_sign = float(exit_sign) if exit_sign is not None else legacy_sign
        pos_sign = -out_sign if view else out_sign
        out_x = ex + pos_sign * abs(d) * scale * dnx
        out_y = ey + pos_sign * abs(d) * scale * dny
        fx, fy = math.cos(angle), math.sin(angle)
        vt = fx * stx + fy * sty
        vn = fx * snx + fy * sny
        ox = -vt * dtx - vn * dnx
        oy = -vt * dty - vn * dny
        if exit_sign is not None and exit_sign != legacy_sign:
            # The author moved the exit to the other face of the doorway:
            # turning around keeps the walker facing into the destination room.
            ox, oy = -ox, -oy
        return out_x, out_y, math.atan2(oy, ox)

    # --- doors (data side) -------------------------------------------------
    def door_linedefs(self) -> list[int]:
        """Indices of two-sided door linedefs (``special == SPECIAL_DOORS``)."""
        return [i for i, ld in enumerate(self.linedefs)
                if ld.special == SPECIAL_DOORS and ld.back >= 0]

    def door_lock(self, li: int) -> str | None:
        """Lock colour of door ``li`` from its front mid texture, or None.

        ``None`` means either an unkeyed door (``door_D``) or a texture the
        door vocabulary does not know; validation rejects the latter for a
        door linedef, so callers only see a real colour or no lock.
        """
        ld = self.linedefs[li]
        n_sides = len(self.sidedefs)
        if 0 <= ld.front < n_sides:
            return DOOR_LOCK_BY_TEXTURE.get(self.sidedefs[ld.front].mid)
        return None

    def door_hit_px(self, x: float, y: float, radius: float,
                    blocked: set[int] | None = None) -> bool:
        """True when ``(x, y)`` lies within ``radius`` of a listed linedef.

        Used for projectiles, which test a point (not a circle pass) against
        closed doors that ``is_wall_px`` cannot see (the point is inside a
        neighbouring sector, not in void).
        """
        if not blocked:
            return False
        verts = self.verts
        r2 = radius * radius
        for li in blocked:
            if not (0 <= li < len(self.linedefs)):
                continue
            ld = self.linedefs[li]
            if not (0 <= ld.v1 < len(verts) and 0 <= ld.v2 < len(verts)):
                continue
            x1, y1 = verts[ld.v1].x, verts[ld.v1].y
            x2, y2 = verts[ld.v2].x, verts[ld.v2].y
            if _dist2_point_seg(x, y, x1, y1, x2, y2) < r2:
                return True
        return False

    def _ensure_polys(self):
        if self._polys is not None:
            return self._polys
        n_secs = len(self.sectors)
        n_sides = len(self.sidedefs)
        floating = [bool(getattr(s, "floating", False))
                    for s in self.sectors]

        def _edges(skip_floating_borders: bool):
            # Directed boundary segments per sector:
            # start vertex -> [(end vertex, sector on the other side)].
            outs: list[dict[int, list[tuple[int, int]]]] = [
                {} for _ in range(n_secs)]
            n_verts = len(self.verts)
            for ld in self.linedefs:
                if ld.v1 == ld.v2:
                    continue
                if not (0 <= ld.v1 < n_verts and 0 <= ld.v2 < n_verts):
                    # Malformed input: validate() reports it, geometry just
                    # has to stay crash-free.
                    continue
                fsec = (self.sidedefs[ld.front].sector
                        if 0 <= ld.front < n_sides else -1)
                bsec = (self.sidedefs[ld.back].sector
                        if 0 <= ld.back < n_sides else -1)
                if 0 <= fsec < n_secs:
                    if not (skip_floating_borders and not floating[fsec]
                            and 0 <= bsec < n_secs and floating[bsec]):
                        outs[fsec].setdefault(ld.v1, []).append((ld.v2, bsec))
                if 0 <= bsec < n_secs:
                    if not (skip_floating_borders and not floating[bsec]
                            and 0 <= fsec < n_secs and floating[fsec]):
                        outs[bsec].setdefault(ld.v2, []).append((ld.v1, fsec))
            return outs

        def _build(outs):
            loops: list[tuple[int, list[int], list[int]]] = []
            had_open = False
            verts = self.verts
            for s in range(n_secs):
                m = outs[s]
                used = {k: [False] * len(v) for k, v in m.items()}
                for start in list(m.keys()):
                    for first, _o in enumerate(m[start]):
                        if used[start][first]:
                            continue
                        path = [start]
                        others: list[int] = []
                        cur = start
                        ei = first
                        closed = False
                        while True:
                            nxt, other = m[cur][ei]
                            used[cur][ei] = True
                            others.append(other)
                            if nxt == start:
                                closed = True
                                break
                            path.append(nxt)
                            cand = m.get(nxt)
                            if not cand:
                                break
                            dx_in = verts[nxt].x - verts[cur].x
                            dy_in = verts[nxt].y - verts[cur].y
                            # Trace faces, not a random walk: at a vertex where
                            # a plate border touches the host outline the inner
                            # path and the outer path share the vertex, and
                            # popping an arbitrary edge glued the two together.
                            # The leftmost turn keeps each loop on its own side.
                            best = -1
                            best_turn = 0.0
                            for j, (w, _ow) in enumerate(cand):
                                if used[nxt][j]:
                                    continue
                                dx_out = verts[w].x - verts[nxt].x
                                dy_out = verts[w].y - verts[nxt].y
                                turn = math.atan2(
                                    dx_in * dy_out - dy_in * dx_out,
                                    dx_in * dx_out + dy_in * dy_out)
                                if best < 0 or turn > best_turn:
                                    best_turn = turn
                                    best = j
                            if best < 0:
                                break
                            cur = nxt
                            ei = best
                        if not closed or len(path) < 3:
                            had_open = True
                            continue
                        loops.append((s, path, others))
            return loops, had_open

        # Prefer the ordinary borders: for a plate nested in a host they are
        # already the host's complete outer contour, and the plate border does
        # not carve a hole.  When a plate abuts a wall from the side the
        # ordinary borders are an open path, so the full set is used and only
        # the genuine plate-covered holes are dropped afterwards.
        loops, had_open = _build(_edges(True))
        if had_open and any(floating):
            loops, _ = _build(_edges(False))
        loops = self._drop_plate_holes(loops, floating)

        verts = self.verts
        polys: list[list[tuple[list[tuple[float, float]], tuple[float, float, float, float], float]]] = [
            [] for _ in range(n_secs)
        ]
        for s, path, _others in loops:
            points = [(verts[i].x, verts[i].y) for i in path]
            xs = [p[0] for p in points]
            ys = [p[1] for p in points]
            bbox = (min(xs), min(ys), max(xs), max(ys))
            area2 = 0.0
            np_ = len(points)
            for i in range(np_):
                x1, y1 = points[i]
                x2, y2 = points[(i + 1) % np_]
                area2 += x1 * y2 - x2 * y1
            polys[s].append((points, bbox, abs(area2) * 0.5))
        self._polys = polys
        return polys

    @staticmethod
    def _point_on_loop(px: float, py: float,
                       loop: list[tuple[float, float]],
                       eps: float = 1e-6) -> bool:
        """True when ``(px, py)`` lies on the boundary of ``loop``."""
        e2 = eps * eps
        n = len(loop)
        for i in range(n):
            x1, y1 = loop[i]
            x2, y2 = loop[(i + 1) % n]
            if _dist2_point_seg(px, py, x1, y1, x2, y2) <= e2:
                return True
        return False

    def _point_in_loops(self, px: float, py: float,
                        loops: list[list[tuple[float, float]]]) -> bool:
        """True when the point is inside-or-on a sector's footprint."""
        inside = 0
        for loop in loops:
            if self._point_on_loop(px, py, loop):
                return True
            if self._point_in_loop(px, py, loop):
                inside += 1
        return bool(inside & 1)

    def _drop_plate_holes(self, loops, floating):
        """Remove host holes that are only the outline of a covering plate.

        A plate nested in a host adds a closed inner loop to the host's
        outline.  That loop is not a real hole: the host's floor has to keep
        spanning the footprint underneath, so it is dropped.  Several plates
        that share edges can trace one common inner loop (a slab with smaller
        slabs let into its border): the union of their footprints covers that
        loop even though no single plate does.  A hole that is not covered by
        the plates, or that shares an edge with an ordinary sector (a real
        room inside a room), is kept.
        """
        if not any(floating):
            return loops
        points = [[(self.verts[i].x, self.verts[i].y) for i in path]
                  for _s, path, _others in loops]
        float_loops: dict[int, list[list[tuple[float, float]]]] = {}
        by_sector: dict[int, list[int]] = {}
        for idx, (s, _path, _others) in enumerate(loops):
            by_sector.setdefault(s, []).append(idx)
            if floating[s]:
                float_loops.setdefault(s, []).append(points[idx])
        if not float_loops:
            return loops
        plates = [(plate, (
            min(p[0] for p in plate), min(p[1] for p in plate),
            max(p[0] for p in plate), max(p[1] for p in plate)))
            for group in float_loops.values() for plate in group]

        keep = [True] * len(loops)
        for s, idxs in by_sector.items():
            if floating[s] or len(idxs) < 2:
                continue
            for li in idxs:
                pts = points[li]
                # Inner (hole) loop: a vertex lies inside another loop of the
                # same sector.  Outer loops have no vertex inside a sibling.
                inner = False
                for lj in idxs:
                    if lj == li:
                        continue
                    for vx, vy in pts:
                        if self._point_in_loop(vx, vy, points[lj]):
                            inner = True
                            break
                    if inner:
                        break
                if not inner:
                    continue
                # A real hole borders an ordinary neighbour; a plate outline
                # only ever borders the plate (or the void outside it).
                if any(0 <= o < len(floating) and not floating[o]
                       for o in loops[li][2]):
                    continue
                samples = list(pts)
                n = len(pts)
                for k in range(n):
                    x1, y1 = pts[k]
                    x2, y2 = pts[(k + 1) % n]
                    samples.append(((x1 + x2) * 0.5, (y1 + y2) * 0.5))
                # A ring of plates can cover the boundary while leaving a
                # gap in the middle; probe the interior as well.
                bx0, by0 = min(p[0] for p in pts), min(p[1] for p in pts)
                bx1, by1 = max(p[0] for p in pts), max(p[1] for p in pts)
                for iy in range(1, 6):
                    py = by0 + (by1 - by0) * iy / 6.0
                    for ix in range(1, 6):
                        px = bx0 + (bx1 - bx0) * ix / 6.0
                        if self._point_in_loops(px, py, [pts]):
                            samples.append((px, py))
                covered = True
                for px, py in samples:
                    if not any(
                        box[0] <= px <= box[2] and box[1] <= py <= box[3]
                        and self._point_in_loops(px, py, [plate])
                        for plate, box in plates
                    ):
                        covered = False
                        break
                if covered:
                    keep[li] = False
        return [loop for loop, k in zip(loops, keep) if k]

    def has_polygon(self, sid: int) -> bool:
        """True when sector ``sid`` has at least one closed contour loop.

        A sector that lost a wall keeps an open directed path, which
        ``_ensure_polys`` discards — so it has no polygon and
        ``find_sector_at`` reports void inside it.  The editor asks this
        before dropping a shared wall: if the neighbour would stop being a
        polygon without it, the wall stays.
        """
        return bool(self._ensure_polys()[sid]) if 0 <= sid < len(self.sectors) \
            else False

    @staticmethod
    def _point_in_loop(px: float, py: float,
                       loop: list[tuple[float, float]]) -> bool:
        inside = False
        n = len(loop)
        j = n - 1
        for i in range(n):
            xi, yi = loop[i]
            xj, yj = loop[j]
            if (yi > py) != (yj > py):
                xint = (xj - xi) * (py - yi) / (yj - yi) + xi
                if px < xint:
                    inside = not inside
            j = i
        return inside

    def find_sector_at(self, x: float, y: float) -> int:
        """Innermost sector containing the point, or -1 (void = solid)."""
        polys = self._ensure_polys()
        best = -1
        best_area = math.inf
        for si, loops in enumerate(polys):
            inside_count = 0
            inner_area = math.inf
            for points, bbox, area in loops:
                if x < bbox[0] or x > bbox[2] or y < bbox[1] or y > bbox[3]:
                    continue
                if self._point_in_loop(x, y, points):
                    inside_count += 1
                    if area < inner_area:
                        inner_area = area
            if inside_count & 1 and inner_area < best_area:
                best = si
                best_area = inner_area
        return best

    def sectors_at(self, x: float, y: float) -> list[int]:
        """Every sector whose loop contains the point, innermost first.

        Ordered by the smallest containing loop area, so a floating slab
        nested in its host comes before the host. A flat world has exactly one
        entry; a slab point has two.
        """
        polys = self._ensure_polys()
        found: list[tuple[float, int]] = []
        for si, loops in enumerate(polys):
            inside_count = 0
            inner_area = math.inf
            for points, bbox, area in loops:
                if x < bbox[0] or x > bbox[2] or y < bbox[1] or y > bbox[3]:
                    continue
                if self._point_in_loop(x, y, points):
                    inside_count += 1
                    if area < inner_area:
                        inner_area = area
            if inside_count & 1:
                found.append((inner_area, si))
        found.sort()
        return [si for _, si in found]

    def support_at(self, x: float, y: float, feet_z: float,
                   allow_platforms: bool = True) -> float | None:
        """Support height for an actor whose feet are at ``feet_z``.

        Considers every sector containing the point (not just the innermost).
        The support is the highest surface no more than ``STEP_HEIGHT`` away
        from the feet; the nearest ceiling above it — a slab's underside
        included — must leave ``ACTOR_HEIGHT`` of clearance. ``None`` means the
        point is not passable for that actor.
        """
        sids = self.sectors_at(x, y)
        if not sids:
            return None
        supports: list[int] = []
        ceilings: list[int] = []
        for si in sids:
            s = self.sectors[si]
            ceilings.append(s.ceil_h)
            if s.floating:
                if allow_platforms:
                    supports.append(s.floor_h)
            else:
                supports.append(s.floor_h)
        best: int | None = None
        for top in supports:
            if abs(feet_z - top) > STEP_HEIGHT:
                continue
            if best is None or top > best:
                best = top
        if best is None:
            return None
        above = [c for c in ceilings if c >= best]
        if above and min(above) - best < ACTOR_HEIGHT:
            return None
        return float(best)

    def support_below(self, x: float, y: float, feet_z: float,
                      allow_platforms: bool = True) -> float | None:
        """Highest surface at or below ``feet_z`` (landing query).

        ``support_at`` answers "can an actor at this height stand here", so it
        refuses a surface more than ``STEP_HEIGHT`` away.  A falling actor needs
        the opposite question: which surface is under it right now, however far
        down.  This is that query, and it is only used by the vertical physics
        pass -- walking still goes through ``support_at`` and therefore still
        refuses tall drops.

        ``None`` means there is no surface under the point (void).
        """
        sids = self.sectors_at(x, y)
        if not sids:
            return None
        supports: list[int] = []
        ceilings: list[int] = []
        for si in sids:
            s = self.sectors[si]
            ceilings.append(s.ceil_h)
            if s.floating:
                if allow_platforms:
                    supports.append(s.floor_h)
            else:
                supports.append(s.floor_h)
        best: int | None = None
        for top in supports:
            if top > feet_z + 1e-6:
                continue
            if best is None or top > best:
                best = top
        if best is None:
            return None
        above = [c for c in ceilings if c >= best]
        if above and min(above) - best < ACTOR_HEIGHT:
            return None
        return float(best)

    def ceiling_above(self, x: float, y: float, feet_z: float) -> float | None:
        """Lowest ceiling at or above ``feet_z`` (jump clearance query).

        A slab's ``ceil_h`` is its underside, so it is naturally the ceiling for
        an actor jumping beneath it.  ``None`` means open sky (no sector above).
        """
        best: int | None = None
        for si in self.sectors_at(x, y):
            c = self.sectors[si].ceil_h
            if c < feet_z - 1e-6:
                continue
            if best is None or c < best:
                best = c
        return None if best is None else float(best)

    def floor_under(self, x: float, y: float) -> int:
        """Floor of the nearest ordinary sector under the point.

        Under a floating slab this is the host floor, never the slab top —
        the camera, the editor and spawn heights all stand on the ground.
        """
        for si in self.sectors_at(x, y):
            s = self.sectors[si]
            if not s.floating:
                return s.floor_h
        return 0

    def get_spawn_points(self) -> list[tuple[float, float]]:
        return [(t.x, t.y) for t in self.things if t.type == "player1"]

    def get_floor_at(self, x: float, y: float) -> int:
        si = self.find_sector_at(x, y)
        return self.sectors[si].floor_h if si >= 0 else 0

    def get_ceil_at(self, x: float, y: float) -> int:
        si = self.find_sector_at(x, y)
        return self.sectors[si].ceil_h if si >= 0 else 128

    # --- physics (shared GameMap interface) --------------------------------
    def _ensure_index(self):
        if self._index is not None:
            return self._index
        grid: dict[tuple[int, int], list[int]] = {}
        verts = self.verts
        blocking = self._ensure_blocking()
        for i, ld in enumerate(self.linedefs):
            if not blocking[i]:
                continue
            if not (0 <= ld.v1 < len(verts) and 0 <= ld.v2 < len(verts)):
                continue
            x1, y1 = verts[ld.v1].x, verts[ld.v1].y
            x2, y2 = verts[ld.v2].x, verts[ld.v2].y
            cx0 = int(min(x1, x2)) // TILE
            cx1 = int(max(x1, x2)) // TILE
            cy0 = int(min(y1, y2)) // TILE
            cy1 = int(max(y1, y2)) // TILE
            for cy in range(cy0, cy1 + 1):
                for cx in range(cx0, cx1 + 1):
                    grid.setdefault((cx, cy), []).append(i)
        self._index = grid
        return grid

    def _blocking_candidates(self, x: float, y: float, r: float) -> list[int]:
        grid = self._ensure_index()
        cx0 = int(x - r) // TILE
        cx1 = int(x + r) // TILE
        cy0 = int(y - r) // TILE
        cy1 = int(y + r) // TILE
        checked: list[int] = []  # per-query stamp (D3): dedupe across cells
        seen = set()
        for cy in range(cy0, cy1 + 1):
            for cx in range(cx0, cx1 + 1):
                cell = grid.get((cx, cy))
                if cell:
                    for li in cell:
                        if li not in seen:
                            seen.add(li)
                            checked.append(li)
        return checked

    def is_wall_px(self, x: float, y: float, z: float | None = None) -> bool:
        """True if the point is solid (void, outside sectors, or inside slab)."""
        if self.find_sector_at(x, y) < 0:
            return True
        if z is not None and self._point_in_slab(x, y, z):
            return True
        return False

    def can_move_px(self, x: float, y: float, r: float,
                    extra_blocked: set[int] | None = None) -> bool:
        """True if a circle of radius ``r`` at (x, y) stays in walkable area.

        ``extra_blocked`` lists linedefs that block dynamically (shut doors);
        they are not in the static index, so they are tested directly.
        """
        if self.find_sector_at(x, y) < 0:
            return False
        verts = self.verts
        r2 = r * r
        for li in self._blocking_candidates(x, y, r):
            ld = self.linedefs[li]
            x1, y1 = verts[ld.v1].x, verts[ld.v1].y
            x2, y2 = verts[ld.v2].x, verts[ld.v2].y
            if _dist2_point_seg(x, y, x1, y1, x2, y2) < r2:
                return False
        if extra_blocked:
            for li in extra_blocked:
                if not (0 <= li < len(self.linedefs)):
                    continue
                ld = self.linedefs[li]
                if not (0 <= ld.v1 < len(verts) and 0 <= ld.v2 < len(verts)):
                    continue
                x1, y1 = verts[ld.v1].x, verts[ld.v1].y
                x2, y2 = verts[ld.v2].x, verts[ld.v2].y
                if _dist2_point_seg(x, y, x1, y1, x2, y2) < r2:
                    return False
        return True

    def body_fits_at(self, x: float, y: float, feet_z: float,
                     height: float) -> bool:
        """True when an actor's vertical body fits the column at (x, y).

        A walking actor only asks ``support_at`` -- "is there a surface within
        a step" -- because it slides along floors.  A jumping actor occupies a
        volume instead: its feet may be above a raised floor it is about to
        land on, or its head below a slab it is passing under.  This is that
        volume test.  A slab counts as solid between its underside (``ceil_h``)
        and its top (``floor_h``); an ordinary sector is solid below its floor
        and above its ceiling.  ``sectors_at`` returns every sector containing
        the point, so a host room and the slab over it are both checked.
        """
        sids = self.sectors_at(x, y)
        if not sids:
            return False
        head = feet_z + height
        for si in sids:
            s = self.sectors[si]
            if s.floating:
                if feet_z < s.floor_h - 1e-6 and head > s.ceil_h + 1e-6:
                    return False
            elif feet_z < s.floor_h - 1e-6 or head > s.ceil_h + 1e-6:
                return False
        return True

    def can_move_air_px(self, x: float, y: float, r: float, feet_z: float,
                        height: float,
                        extra_blocked: set[int] | None = None) -> bool:
        """Horizontal passability for an airborne actor with body ``height``.

        Same circle test as ``can_move_px`` for walls, ``solid`` linedefs and
        shut doors, but the floor-step half of ``line_blocks`` is replaced by
        ``body_fits_at``: an actor in the air may cross a two-sided step it
        could not walk up, as long as its whole body clears the destination
        column.  Without this a jump could never reach a ledge taller than
        ``STEP_HEIGHT``, which is the point of jumping.  Wall sliding, sight
        and hitscans are untouched: only the airborne movement path calls it.
        """
        if not self.body_fits_at(x, y, feet_z, height):
            return False
        verts = self.verts
        n_sides = len(self.sidedefs)
        r2 = r * r
        for li in self._blocking_candidates(x, y, r):
            ld = self.linedefs[li]
            # A well-formed two-sided, non-solid line is a candidate only
            # because of the floor step; the body test above already answered
            # that question for an airborne actor.
            if (ld.back >= 0 and not (ld.flags & LINE_FLAG_SOLID)
                    and 0 <= ld.front < n_sides and 0 <= ld.back < n_sides):
                continue
            x1, y1 = verts[ld.v1].x, verts[ld.v1].y
            x2, y2 = verts[ld.v2].x, verts[ld.v2].y
            if _dist2_point_seg(x, y, x1, y1, x2, y2) < r2:
                return False
        if extra_blocked:
            for li in extra_blocked:
                if not (0 <= li < len(self.linedefs)):
                    continue
                ld = self.linedefs[li]
                if not (0 <= ld.v1 < len(verts) and 0 <= ld.v2 < len(verts)):
                    continue
                x1, y1 = verts[ld.v1].x, verts[ld.v1].y
                x2, y2 = verts[ld.v2].x, verts[ld.v2].y
                if _dist2_point_seg(x, y, x1, y1, x2, y2) < r2:
                    return False
        return True

    def build_reject(self) -> bytes:
        """Build a conservative REJECT table (task 2.4).

        Bit ``a*n+b`` is set only when every straight segment from sector a
        to sector b must cross a one-sided wall:

        * the sectors' bboxes are disjoint (overlapping boxes can always
          see each other through the shared area), and
        * a one-sided linedef whose segment fully separates the two bboxes
          exists: both bboxes lie strictly on opposite sides of the line,
          and both bboxes' projections onto the perpendicular axis fall
          inside the wall's own projection span.

        This errs toward "transparent" (never wrongly claims occlusion), so
        it is safe to use as a ``has_los_px`` early-out.
        """
        self._reject = self._build_reject_table()
        return self._reject[0]

    def _build_reject_table(self) -> tuple[bytes, int]:
        import math as _math

        from shared import mt1 as _mt1

        n = len(self.sectors)
        if n == 0 or n > 256:
            return (b"", n)  # perf guard: build is O(n^2 * walls)
        if not self.linedefs:
            return (b"", n)
        bboxes = [self._sector_bbox(i) for i in range(n)]
        blocking = self._ensure_blocking()
        walls = [li for li in range(len(self.linedefs)) if blocking[li]]
        flags: list[tuple[int, int]] = []
        verts = self.verts
        for a in range(n):
            ba = bboxes[a]
            if ba is None:
                continue
            for b in range(a + 1, n):
                bb = bboxes[b]
                if bb is None:
                    continue
                if (ba[0] <= bb[2] and bb[0] <= ba[2]
                        and ba[1] <= bb[3] and bb[1] <= ba[3]):
                    continue  # bboxes overlap/cross-> possible sight
                if self._shadowed_by_wall(a, b, ba, bb, walls, verts):
                    flags.append((a, b))
                    flags.append((b, a))
        data = _mt1.encode_reject(flags)
        return (data, n)

    def _sector_bbox(self, si: int):
        verts = self.verts
        xs: list[float] = []
        ys: list[float] = []
        for ld in self.linedefs:
            for sd in (ld.front, ld.back):
                if sd >= 0 and self.sidedefs[sd].sector == si:
                    v1 = verts[ld.v1]
                    v2 = verts[ld.v2]
                    xs.extend((v1.x, v2.x))
                    ys.extend((v1.y, v2.y))
        if not xs:
            return None
        return (min(xs), min(ys), max(xs), max(ys))

    @staticmethod
    def _corners_sides(box, v1x, v1y, dx, dy):
        """Sign of every bbox corner vs the directed line, or None if mixed."""
        signs = []
        for px, py in ((box[0], box[1]), (box[2], box[1]),
                       (box[2], box[3]), (box[0], box[3])):
            tags = dx * (py - v1y) - dy * (px - v1x)
            signs.append(1 if tags > 0.5 else (-1 if tags < -0.5 else 0))
        if 0 in signs:
            return None
        s = signs[0]
        return s if all(x == s for x in signs) else None

    def _shadowed_by_wall(self, a: int, b: int, ba, bb, walls, verts) -> bool:
        for li in walls:
            ld = self.linedefs[li]
            v1 = verts[ld.v1]
            v2 = verts[ld.v2]
            dx = v2.x - v1.x
            dy = v2.y - v1.y
            if dx == 0 and dy == 0:
                continue
            sa = self._corners_sides(ba, v1.x, v1.y, dx, dy)
            sb = self._corners_sides(bb, v1.x, v1.y, dx, dy)
            if sa is None or sb is None or sa == sb:
                continue
            # Every ray between the boxes crosses the wall's infinite line
            # (handled above).  The crossing happens inside the wall segment
            # iff both boxes' projections onto the wall direction fall inside
            # the segment's own projection span.
            f1 = v1.x * dx + v1.y * dy
            f2 = v2.x * dx + v2.y * dy
            lo = min(f1, f2) - 1e-3
            hi = max(f1, f2) + 1e-3
            ok = True
            for box in (ba, bb):
                for px, py in ((box[0], box[1]), (box[2], box[1]),
                               (box[2], box[3]), (box[0], box[3])):
                    if not (lo <= px * dx + py * dy <= hi):
                        ok = False
                        break
                if not ok:
                    break
            if ok:
                return True
        return False

    def _has_floating(self) -> bool:
        return any(getattr(s, "floating", False) for s in self.sectors)

    @staticmethod
    def _seg_z(z1: float, z2: float, t: float) -> float:
        return z1 + (z2 - z1) * t

    def _slab_interval_at(self, x: float, y: float) -> list[tuple[float, float]]:
        """Solid vertical intervals of floating slabs containing (x, y)."""
        out: list[tuple[float, float]] = []
        for si in self.sectors_at(x, y):
            s = self.sectors[si]
            if getattr(s, "floating", False):
                lo, hi = float(s.ceil_h), float(s.floor_h)
                if hi > lo:
                    out.append((lo, hi))
        return out

    def _point_in_slab(self, x: float, y: float, z: float) -> bool:
        for lo, hi in self._slab_interval_at(x, y):
            if lo < z < hi:
                return True
        return False

    def _segment_hits_slab(self, x1: float, y1: float, z1: float,
                           x2: float, y2: float, z2: float) -> bool:
        """True when 3D segment intersects any floating slab volume."""
        if not self._has_floating():
            return False
        if self._point_in_slab(x1, y1, z1) or self._point_in_slab(x2, y2, z2):
            return True
        verts = self.verts
        n_sides = len(self.sidedefs)
        n_secs = len(self.sectors)
        for ld in self.linedefs:
            if not (0 <= ld.front < n_sides):
                continue
            fs = self.sidedefs[ld.front].sector
            bs = (self.sidedefs[ld.back].sector
                  if 0 <= ld.back < n_sides else -1)
            f_float = 0 <= fs < n_secs and getattr(self.sectors[fs], "floating", False)
            b_float = 0 <= bs < n_secs and getattr(self.sectors[bs], "floating", False)
            if not f_float and not b_float:
                continue
            if not (0 <= ld.v1 < len(verts) and 0 <= ld.v2 < len(verts)):
                continue
            ax, ay = verts[ld.v1].x, verts[ld.v1].y
            bx, by = verts[ld.v2].x, verts[ld.v2].y
            hit = _segment_cross_t(x1, y1, x2, y2, ax, ay, bx, by)
            if hit is None:
                continue
            t = hit
            z = self._seg_z(z1, z2, t)
            for sec_idx, is_float in ((fs, f_float), (bs, b_float)):
                if not is_float:
                    continue
                s = self.sectors[sec_idx]
                if float(s.ceil_h) < z < float(s.floor_h):
                    return True
        # Sample along the segment to catch top/bottom face pierce cases.
        for i in range(1, 8):
            t = i / 8.0
            if self._point_in_slab(x1 + (x2 - x1) * t, y1 + (y2 - y1) * t,
                                   z1 + (z2 - z1) * t):
                return True
        return False

    def has_los_px(self, x1: float, y1: float, x2: float, y2: float,
                   extra_blocked: set[int] | None = None,
                   z1: float | None = None, z2: float | None = None) -> bool:
        """True if no blocking wall/slab volume crosses the segment.

        ``extra_blocked`` adds shut doors to the blocking set. When ``z1`` and
        ``z2`` are provided, floating slab volumes are treated as 3D blockers.
        """
        if math.hypot(x2 - x1, y2 - y1) < 1.0:
            if z1 is not None and z2 is not None and self._point_in_slab(x1, y1, (z1 + z2) * 0.5):
                return False
            return True
        if self._reject is not None:
            reject, n = self._reject
            if reject and z1 is None and z2 is None:
                sa = self.find_sector_at(x1, y1)
                sb = self.find_sector_at(x2, y2)
                if sa >= 0 and sb >= 0 and mt1.reject_test(reject, n, sa, sb):
                    return False
        grid = self._ensure_index()
        verts = self.verts
        cx0 = int(min(x1, x2)) // TILE
        cx1 = int(max(x1, x2)) // TILE
        cy0 = int(min(y1, y2)) // TILE
        cy1 = int(max(y1, y2)) // TILE
        checked: list[int] = []
        seen = set()
        for cy in range(cy0, cy1 + 1):
            for cx in range(cx0, cx1 + 1):
                cell = grid.get((cx, cy))
                if cell:
                    for li in cell:
                        if li not in seen:
                            seen.add(li)
                            checked.append(li)
        for li in checked:
            ld = self.linedefs[li]
            ax, ay = verts[ld.v1].x, verts[ld.v1].y
            bx, by = verts[ld.v2].x, verts[ld.v2].y
            if z1 is not None and z2 is not None:
                hit = _segment_cross_t(x1, y1, x2, y2, ax, ay, bx, by)
                if hit is None:
                    continue
                if self.line_blocks(li):
                    return False
                # floating border: blocks only inside slab z interval
                z = self._seg_z(z1, z2, hit)
                n_sides = len(self.sidedefs)
                n_secs = len(self.sectors)
                if 0 <= ld.front < n_sides:
                    fs = self.sidedefs[ld.front].sector
                    if 0 <= fs < n_secs and getattr(self.sectors[fs], "floating", False):
                        s = self.sectors[fs]
                        if float(s.ceil_h) < z < float(s.floor_h):
                            return False
                if 0 <= ld.back < n_sides:
                    bs = self.sidedefs[ld.back].sector
                    if 0 <= bs < n_secs and getattr(self.sectors[bs], "floating", False):
                        s = self.sectors[bs]
                        if float(s.ceil_h) < z < float(s.floor_h):
                            return False
            else:
                if _segments_cross(x1, y1, x2, y2, ax, ay, bx, by):
                    return False
        if extra_blocked:
            for li in extra_blocked:
                if not (0 <= li < len(self.linedefs)):
                    continue
                ld = self.linedefs[li]
                ax, ay = verts[ld.v1].x, verts[ld.v1].y
                bx, by = verts[ld.v2].x, verts[ld.v2].y
                if z1 is not None and z2 is not None:
                    hit = _segment_cross_t(x1, y1, x2, y2, ax, ay, bx, by)
                    if hit is not None:
                        return False
                else:
                    if _segments_cross(x1, y1, x2, y2, ax, ay, bx, by):
                        return False
        if z1 is not None and z2 is not None and self._segment_hits_slab(x1, y1, z1, x2, y2, z2):
            return False
        return True

    def spawn_px(self) -> list[tuple[float, float]]:
        """Pixel spawn positions from ``player1`` things."""
        return self.get_spawn_points()

    def open_points(self, count: int = 64) -> list[tuple[float, float]]:
        """Walkable sample points (common interface with GameMap)."""
        if not self.verts:
            return []
        xs = [v.x for v in self.verts]
        ys = [v.y for v in self.verts]
        x0, x1 = min(xs), max(xs)
        y0, y1 = min(ys), max(ys)
        pts: list[tuple[float, float]] = []
        if x1 > x0 and y1 > y0:
            for _ in range(count * 8):
                if len(pts) >= count:
                    break
                x = random.uniform(x0, x1)
                y = random.uniform(y0, y1)
                if self.find_sector_at(x, y) >= 0:
                    pts.append((x, y))
        if not pts:
            pts = list(self.get_spawn_points())
        return pts

    # --- tile map converter (D11) -----------------------------------------
    @staticmethod
    def from_tiles(game_map: GameMap) -> SectorMap:
        """Convert a tile map into a sector map (D11 / task 1.4).

        Connected empty regions become sectors, walls become one-sided
        merged linedefs, one ``player1`` spawns per region.
        """
        w = game_map.width
        h = game_map.height
        tiles = game_map.tiles
        seen = [[False] * w for _ in range(h)]
        regions: list[list[tuple[int, int]]] = []
        for y in range(h):
            for x in range(w):
                if tiles[y][x] != 0 or seen[y][x]:
                    continue
                seen[y][x] = True
                stack = [(x, y)]
                cells: list[tuple[int, int]] = []
                while stack:
                    cx, cy = stack.pop()
                    cells.append((cx, cy))
                    for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                        nx, ny = cx + dx, cy + dy
                        if (0 <= nx < w and 0 <= ny < h
                                and not seen[ny][nx]
                                and tiles[ny][nx] == 0):
                            seen[ny][nx] = True
                            stack.append((nx, ny))
                regions.append(cells)

        sm = SectorMap()
        vert_lookup: dict[tuple[int, int], int] = {}

        def vert_id(cx: int, cy: int) -> int:
            key = (cx, cy)
            idx = vert_lookup.get(key)
            if idx is None:
                idx = len(sm.verts)
                sm.verts.append(Vertex(float(cx * TILE), float(cy * TILE)))
                vert_lookup[key] = idx
            return idx

        for cells in regions:
            rid = len(sm.sectors)
            sm.sectors.append(Sector())
            side_id = len(sm.sidedefs)
            sm.sidedefs.append(SideDef(sector=rid))

            # Boundary edges against walls / border, directionless.
            horiz: dict[int, list[tuple[int, int]]] = {}
            vert_: dict[int, list[tuple[int, int]]] = {}
            for cx, cy in cells:
                if cy == 0 or tiles[cy - 1][cx] != 0:
                    horiz.setdefault(cy, []).append((cx, cx + 1))
                if cy + 1 >= h or tiles[cy + 1][cx] != 0:
                    horiz.setdefault(cy + 1, []).append((cx, cx + 1))
                if cx == 0 or tiles[cy][cx - 1] != 0:
                    vert_.setdefault(cx, []).append((cy, cy + 1))
                if cx + 1 >= w or tiles[cy][cx + 1] != 0:
                    vert_.setdefault(cx + 1, []).append((cy, cy + 1))

            # Merge collinear runs into single linedefs.
            segments: list[tuple[int, int, int, int, int, int]] = []
            for y, runs in horiz.items():
                runs.sort()
                lo, hi = runs[0]
                for rlo, rhi in runs[1:]:
                    if rlo <= hi:
                        hi = max(hi, rhi)
                    else:
                        segments.append((lo, y, hi, y, 0, 0))
                        lo, hi = rlo, rhi
                segments.append((lo, y, hi, y, 0, 0))
            for x, runs in vert_.items():
                runs.sort()
                lo, hi = runs[0]
                for rlo, rhi in runs[1:]:
                    if rlo <= hi:
                        hi = max(hi, rhi)
                    else:
                        segments.append((x, lo, x, hi, 0, 0))
                        lo, hi = rlo, rhi
                segments.append((x, lo, x, hi, 0, 0))

            # Orient each segment so the region lies on the front side
            # (cross((v2-v1), (p-v1)) < 0 in y-down world coords).
            for (x1, y1, x2, y2, _, _) in segments:
                ref_cell = None
                for cx, cy in cells:
                    if (y1 == y2 and y1 in (cy, cy + 1)
                            and min(x1, x2) <= cx < max(x1, x2)):
                        ref_cell = (cx, cy)
                        break
                    if (x1 == x2 and x1 in (cx, cx + 1)
                            and min(y1, y2) <= cy < max(y1, y2)):
                        ref_cell = (cx, cy)
                        break
                if ref_cell is None:
                    ref_cell = cells[0]
                px = (ref_cell[0] + 0.5) * TILE
                py = (ref_cell[1] + 0.5) * TILE
                ax, ay = float(x1 * TILE), float(y1 * TILE)
                bx, by = float(x2 * TILE), float(y2 * TILE)
                cross = (bx - ax) * (py - ay) - (by - ay) * (px - ax)
                v1, v2 = (x1, y1), (x2, y2)
                if cross >= 0:
                    v1, v2 = v2, v1
                sm.linedefs.append(LineDef(vert_id(*v1), vert_id(*v2), front=side_id))

            # One spawn per region: cell centre closest to the centroid.
            n = len(cells)
            mx = sum(c[0] for c in cells) / n
            my = sum(c[1] for c in cells) / n
            best_cell = min(
                cells, key=lambda c: (c[0] - mx) ** 2 + (c[1] - my) ** 2
            )
            sm.things.append(
                Thing((best_cell[0] + 0.5) * TILE, (best_cell[1] + 0.5) * TILE)
            )

        sm.invalidate()
        return sm
