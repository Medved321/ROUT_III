"""Sector map editor screen (tasks 4.3, 4.4).

Canvas with pan/zoom/snap coordinates, tool buttons, per-selection property
panel, floor/ceiling texture palette and a two-group thing palette
(enemies ``ENEMY_NAMES`` / items ``ITEM_NAMES`` plus ``player1``/``exit``),
a persistent base layer cache (grid + sector fills + linedefs, redrawn only
when geometry/viewport changes) and an on-screen FPS meter.
"""
from __future__ import annotations

import math
import os
import time

import pygame

from client.sector_editor import (
    STAIR_RISE_DEFAULT, SectorEditor, new_room, save_mt1_with_bsp,
)
from client import map_library
from client.map_editor import ENEMY_NAMES, ITEM_NAMES
from client.ui_layout import clip_tail, ellipsize, fit_width, layout_row
from shared import text_map
from shared.sector_map import (
    KEY_LOCK_BY_ITEM, PORTAL_EXIT_AUTO, PORTAL_EXIT_BACK, PORTAL_EXIT_FRONT,
    SCRIPT_DELETE, SCRIPT_DELETE_LINE, SCRIPT_SPAWN, SCRIPT_SPAWN_TYPES,
    SCRIPT_SPAWN_WALL, SCRIPT_TARGET_LINE, SCRIPT_TARGET_SECTOR, MapScript,
    SectorMap,
)
from shared.text_map import WALL_TEXTURE_ORDER

# Key things get their own colour on the 2D overlay so a red key does not read
# as a generic yellow pickup (the type→colour mirror of DOOM's key cards).
KEY_COLORS = {"red": (220, 60, 60), "yellow": (220, 210, 60),
              "blue": (80, 110, 240)}

BG = (14, 14, 20)
PANEL = (28, 32, 46)
TEXT = (235, 235, 235)
MUTED = (150, 150, 165)
ACCENT = (210, 70, 70)
GREEN = (90, 210, 120)
CYAN = (80, 200, 240)
GRID_LINE = (52, 55, 70)
SELECT = (70, 95, 150)

# Saving still writes here (tests redirect this attribute); the list and the
# loader live in map_library so the editor and the lobby share one catalogue.
MAPS_DIR = map_library.MAPS_DIR

FLAT_PALETTE = ["floor", "ceiling", "lava", "bridge", "platform"]
THING_SPECIAL = [("player1", (90, 220, 90)), ("exit", (240, 160, 40))]
TOOL_NAMES = {"select": "Выбор", "vertex": "Вершина", "line": "Линия",
              "sector": "Сектор", "thing": "Объект", "stair": "Лестница",
              "portal": "Портал"}
# Tool keys are assigned to the number keys in insertion order, so adding a
# tool must not silently renumber the others: the mapping is explicit.
TOOL_KEYS = {pygame.K_1: "select", pygame.K_2: "vertex", pygame.K_3: "line",
             pygame.K_4: "sector", pygame.K_5: "thing", pygame.K_6: "stair",
             pygame.K_7: "portal"}

# 2D overlay for each linedef kind: impassable wall, walkable step, ordinary
# two-sided opening, door, and a linked linear portal.
LINE_KINDS = {
    "wall": ((205, 208, 214), 3),
    "step": ((240, 190, 90), 2),
    "open": (CYAN, 1),
    "door": ((225, 120, 220), 4),
    "portal": ((90, 210, 255), 4),
}

# panel layout rows (the panel must fit any window height, so the thing
# palette is columnized against the space that is left)
THING_ROW_H = 20
# The thing palette is a paged list: a short window has room for one row, and
# cramming all 32 entries into it made every chip four pixels wide. A chip keeps
# a readable minimum width, and the wheel moves between pages.
THING_GAP = 4
THING_MIN_CHIP_W = 88
TEX_ROW_H = 15
TEX_COLS = 4
CHIP_ROW_H = 22
FIELD_H = 20
BASE_CHIPS_H = 48
HINT_BLOCK_H = 34
TEX_CHIP_NAMES = {"front": "ПЕРЕД", "back": "ЗАД",
                   "mid": "СТЕНА", "lower": "НИЗ", "upper": "ВЕРХ"}
# map picker: row pitch of the dropdown, and the padding kept below the last
# visible row so the box never reaches the window edge
MAP_ROW_H = 22
MAP_BOTTOM_PAD = 8

# bottom toolbar: height of one button, the gap inside a button around its
# label, the gap between buttons, and the margin kept off the canvas edge
TOOLBAR_H = 32
TOOLBAR_PAD = 8
TOOLBAR_GAP = 6
TOOLBAR_MARGIN = 8

# Scenario dialog. Its size is derived from the canvas and the status band, so
# a 640x480 window gets the same relative box as 4K; the toolbar (below the
# canvas) and the status line are never covered.
SCRIPT_DIALOG_MAX_W = 440
SCRIPT_DIALOG_MIN_W = 300
SCRIPT_DIALOG_MAX_H = 320
SCRIPT_DIALOG_MIN_H = 210
SCRIPT_DIALOG_PAD = 6
SCRIPT_DIALOG_ROW_GAP = 3
SCRIPT_DIALOG_TITLE_H = 20
SCRIPT_DIALOG_LIST_MIN = 2
SCRIPT_DIALOG_LIST_MAX = 6
SCRIPT_DIALOG_BUTTON_H = 22

SCRIPT_BUTTON_LABELS = {
    "sc_add_cond": "+ условие",
    "sc_line": "Линия",
    "sc_sector": "Сектор",
    "sc_add_spawn": "+ заспавнить",
    "sc_add_delete": "+ удалить",
    "sc_add_wall": "+ заспавнить стену",
    "sc_add_unwall": "- удалить линию",
    "sc_type_prev": "< тип",
    "sc_type_next": "тип >",
    "sc_pick": "Цель",
    "sc_point": "Точка",
    "sc_del": "Удалить",
    "sc_close": "Закрыть",
}
SCRIPT_BUTTON_ROWS = (
    ("sc_add_cond", "sc_line", "sc_sector"),
    ("sc_add_spawn", "sc_add_delete"),
    # spawn and removal of a line sit next to each other: one adds a wall at
    # runtime, the other deactivates an authored linedef.
    ("sc_add_wall", "sc_add_unwall"),
    ("sc_type_prev", "sc_type_next"),
    ("sc_pick", "sc_point", "sc_del", "sc_close"),
)
SCRIPT_PICK_MODES = {"sc_pick": "target", "sc_point": "point",
                     "sc_add_wall": "wall", "sc_add_unwall": "line_del"}


class SectorEditorScreen:
    def __init__(self, width: int, height: int):
        self.width = width
        self.height = height
        self.editor = SectorEditor(new_room(1600, 1600))
        self.map_name = "sector1"
        self._name_focused = False
        self._map_list_open = False
        self._map_files: list[str] = map_library.list_map_names()
        self._map_rows: list[tuple[str, pygame.Rect]] = []
        self.status = "ЛКМ — действие | колесо — зум | ПКМ/СКМ — панорама | Ctrl+Z/Y — отмена/повтор"

        self.title_font = pygame.font.SysFont("monospace", 24, bold=True)
        self.font = pygame.font.SysFont("monospace", 16)
        self.small_font = pygame.font.SysFont("monospace", 13)
        self.tiny_font = pygame.font.SysFont("monospace", 12)

        self.tool = "select"
        self.thing_type = "imp"
        self.sel_thing: int | None = None
        self.sel_line: int | None = None
        self.sel_vertex: int | None = None
        self.sel_sector: int | None = None
        self.contour: list[int] = []
        self.precious: tuple[int, float, float] | None = None
        self._drag_v: int | None = None
        # staircase input: four world points, two per wall, then build
        self.stair_pts: list[tuple[float, float]] = []
        self.stair_rise = STAIR_RISE_DEFAULT
        # First endpoint of a portal link, waiting for the second click.
        self.portal_a: int | None = None
        self._pan = False
        self._pre: tuple[float, float] = (0.0, 0.0)
        self._prop_text = ""
        self._prop_text_rects: dict[str, pygame.Rect] = {}
        self._hint_rects: dict[str, pygame.Rect] = {}
        self._prop_chips: dict[str, pygame.Rect] = {}
        self._height_fields: dict[str, pygame.Rect] = {}
        self._height_edit: str | None = None      # field being typed into
        self._height_buffer = ""
        self._palette_offset = 0
        self._palette_entries: list[tuple[str, str]] = []
        self._palette_page = 0
        self._palette_area = pygame.Rect(0, 0, 0, 0)
        self._base_chips: dict[str, tuple[pygame.Rect, tuple]] = {}
        # side-texture palette target: which sidedef and which slot it writes
        self._tex_side = "front"
        self._tex_target = "lower"
        self._tex_rects: dict[str, pygame.Rect] = {}
        self._tex_chips: dict[str, pygame.Rect] = {}
        # flat texture palette target
        self._flat_target = "floor"  # floor or ceil
        self._flat_rects: dict[str, pygame.Rect] = {}
        self._flat_chips: dict[str, pygame.Rect] = {}
        self._last_mouse_canvas: tuple[float, float] | None = (500.0, 350.0)

        # Scenario window: a pure drawing/picking overlay. The draft is a local
        # MapScript; only a complete one is handed to SectorEditor.add_script().
        self._script_open = False
        self._script_draft: MapScript | None = None
        self._script_pick: str | None = None     # "target" | "point" | None
        self._script_sel: int | None = None
        self._script_type_i = 0
        self._script_point_ready = False
        self._script_wall_step = 0  # 0 → first endpoint, 1 → second endpoint
        self._script_types = self._spawn_type_list()
        # drag state: while the title band is held the whole box follows the
        # mouse (canvas coordinates); the geometry is recomputed every frame.
        self._script_drag: tuple[float, float] | None = None   # (box_x, box_y) at MOUSEBUTTONDOWN
        self._script_drag_mouse: tuple[float, float] | None = None  # mouse at that moment
        self._script_ghost_cache: dict[tuple, pygame.Surface] = {}

        self.zoom = 0.35
        self.cam = (800.0, 800.0)

        self.panel = pygame.Rect(width - 292, 8, 284, height - 16)
        self._base = None
        self._cache_dirty = True

        self._fps_n = 0
        self._fps_t0 = time.time()
        self.fps = 0.0

        # The bottom toolbar is laid out from its label widths, not from hand
        # picked constants: ten labels do not fit on one 1000px row, and the old
        # fixed rects silently overlapped ("play" and "back" shared 114px of
        # canvas, so clicks landed on whichever was tested first). The toolbar
        # may now occupy more than one row, and the canvas is derived from the
        # height it actually took.
        self.buttons = self._build_toolbar()
        self.canvas = pygame.Rect(
            TOOLBAR_MARGIN, 56, width - 300 - TOOLBAR_MARGIN * 2,
            height - 56 - self._toolbar_h - 8,
        )
        self.name_box = pygame.Rect(330, 17, 170, 28)
        self.map_list_btn = pygame.Rect(506, 17, 84, 28)
        self._build_panel()

    def _button_labels(self) -> dict[str, str]:
        labels = {"snap": "Сетка вкл" if self.editor.snap_on else "Сетка вык",
                  "undo": "Отмена", "redo": "Повтор", "save": "Сохранить",
                  "load": "Загрузить", "play": "Играть", "back": "Назад",
                  "save_mts": "Сохранить .mts", "load_mts": "Открыть .mts",
                  "scripts": "Сценарии"}
        if self._script_open:
            labels["scripts"] = "Сценарии ×"
        return labels

    def _build_toolbar(self) -> dict[str, pygame.Rect]:
        """Bottom toolbar: one button per action, sized to its own label.

        ``snap`` toggles its label ("Сетка вкл" / "Сетка вык"), both exactly as
        wide, so the row is rebuilt without moving any neighbour and
        ``_build_toolbar`` stays cheap enough to call from the toggle.
        """
        labels = self._button_labels()
        items = [(key, fit_width(text, self.tiny_font, TOOLBAR_PAD))
                 for key, text in labels.items()]
        layout = layout_row(items, height=TOOLBAR_H, y=0,
                            margin=TOOLBAR_MARGIN, gap=TOOLBAR_GAP,
                            canvas_width=self.width, min_width=48)
        self._toolbar_h = layout["height"]
        # The layout is anchored at y=0, so the whole block is shifted down by a
        # single constant. Shifting each row by its own height would collapse
        # every row onto the same y and stack the buttons on top of each other.
        top = self.height - 8 - self._toolbar_h
        return {key: rect.move(0, top) for key, rect in layout["rects"].items()}

    def _spawn_type_list(self) -> list[str]:
        """Types the scenario palette may spawn, in editor palette order."""
        out: list[str] = []
        for name in list(ENEMY_NAMES.values()) + list(ITEM_NAMES.values()):
            if name in SCRIPT_SPAWN_TYPES and name not in out:
                out.append(name)
        # A server DB key missing from the palette is still legal in .mts/.mt1.
        for name in sorted(SCRIPT_SPAWN_TYPES):
            if name not in out:
                out.append(name)
        return out

    def _script_dialog_geometry(self) -> dict:
        """Every rect of the scenario window, for both drawing and hit-testing.

        Same contract as ``_map_dropdown_geometry()``: no rect may be cached
        from a previous frame or reconstructed from hard-coded offsets in the
        click handler. The box lives inside the canvas and stops above the
        status band, so neither the toolbar nor the status line is covered.

        The box is movable: ``self._script_box`` holds the top-left chosen by
        a drag (initial: centred in the canvas).  All child rects are derived
        from it here, so drawing and hit-testing can never disagree.
        """
        canvas = self.canvas
        pad = SCRIPT_DIALOG_PAD
        avail_h = self._status_rect().y - canvas.y - 2 * pad
        w = min(SCRIPT_DIALOG_MAX_W,
                max(SCRIPT_DIALOG_MIN_W, canvas.width - 2 * pad - 8))
        h = min(SCRIPT_DIALOG_MAX_H, max(SCRIPT_DIALOG_MIN_H, avail_h))
        box_x = getattr(self, '_script_box_x', None)
        box_y = getattr(self, '_script_box_y', None)
        if box_x is None or box_y is None:
            box_x = canvas.x + (canvas.width - w) // 2
            box_y = canvas.y + pad
        # never leave the canvas; keep it above the status band
        box_x = max(canvas.x, min(box_x, canvas.right - w))
        box_y = max(canvas.y, min(box_y, self._status_rect().y - h - 2))
        box = pygame.Rect(box_x, box_y, w, h)
        if box.bottom > self._status_rect().y - 2:
            box.height = max(SCRIPT_DIALOG_MIN_H,
                             self._status_rect().y - 2 - box.y)

        row_h = max(18, self.tiny_font.get_height() + 4)
        reserve = (SCRIPT_DIALOG_TITLE_H + 2 * pad
                   + len(SCRIPT_BUTTON_ROWS) * (SCRIPT_DIALOG_BUTTON_H
                                                + SCRIPT_DIALOG_ROW_GAP)
                   + 20)
        n_rows = max(SCRIPT_DIALOG_LIST_MIN,
                     min(SCRIPT_DIALOG_LIST_MAX, (box.h - reserve) // row_h))
        y = box.y + SCRIPT_DIALOG_TITLE_H
        list_box = pygame.Rect(box.x + pad, y, box.w - 2 * pad, n_rows * row_h)
        list_rects = [
            (i, pygame.Rect(list_box.x, list_box.y + i * row_h,
                            list_box.width, row_h - 2))
            for i in range(n_rows)
        ]
        y = list_box.bottom + pad
        buttons: dict[str, pygame.Rect] = {}
        for row in SCRIPT_BUTTON_ROWS:
            items = [(key, fit_width(SCRIPT_BUTTON_LABELS[key],
                                     self.tiny_font, pad=8))
                     for key in row]
            layout = layout_row(items, height=SCRIPT_DIALOG_BUTTON_H, y=y,
                                margin=pad, gap=SCRIPT_DIALOG_ROW_GAP,
                                canvas_width=box.w, min_width=0)
            buttons.update({key: rect.move(box.x, 0)
                            for key, rect in layout["rects"].items()})
            y += SCRIPT_DIALOG_BUTTON_H + SCRIPT_DIALOG_ROW_GAP
        preview = pygame.Rect(box.x + pad, y + 2,
                              box.w - 2 * pad, max(14, self.tiny_font.get_height() + 2))
        return {"box": box, "list_box": list_box, "list_rows": list_rects,
                "buttons": buttons, "preview": preview,
                "title": pygame.Rect(box.x, box.y, box.w, SCRIPT_DIALOG_TITLE_H)}

    def _status_rect(self) -> pygame.Rect:
        """Status band on the strip between the canvas and the toolbar."""
        h = self.tiny_font.get_height()
        toolbar_top = min(rect.y for rect in self.buttons.values())
        bottom = toolbar_top - 6
        return pygame.Rect(12, bottom - h,
                           max(120, self.canvas.right - 24), h)

    def _fps_rect(self) -> pygame.Rect:
        """FPS band just above the status, never over a button."""
        h = self.tiny_font.get_height()
        status = self._status_rect()
        text_w = self.tiny_font.size("FPS: 000.0")[0]
        return pygame.Rect(status.x, status.y - h - 4, text_w, h)

    def _prop_height(self) -> int:
        """Reserve room for the worst selection: 12 chips plus two text rows.

        Every two-sided line now shows the base chips, solid/door/lock chips and
        the two per-line portal chips (one-way, exit side); a linked line adds
        unlink. Without the extra rows the controls ran into the description.
        """
        h = self.tiny_font.get_height()
        chip_rows = -(-12 // 2)
        return (h + 4                      # header, now inside the panel
                + chip_rows * CHIP_ROW_H   # worst-case linedef chips
                + 6 + FIELD_H + 2 + h      # numeric fields and their hint
                + 3 + 2 * h + 3 + 4)       # description + contour hint + pad

    # ── layout ────────────────────────────────────────────────────────
    def _build_panel(self) -> None:
        x = self.panel.x + 6
        w = self.panel.width - 12
        y = self.panel.y + 34
        # Tool buttons wrap instead of being squeezed into a fixed 5-wide
        # grid: a label that no longer fits its own box is a label the player
        # cannot read, and `per = (w - 16) // 5` had no way to say so.  The row
        # height comes back from layout_row, so the block below is pushed down
        # by however many rows were actually used.
        tools = [(key, fit_width(TOOL_NAMES[key], self.tiny_font, 6))
                 for key in TOOL_NAMES]
        tlayout = layout_row(tools, height=30, y=y, margin=0, gap=4,
                             canvas_width=w, min_width=40)
        self._tool_buttons = {key: rect.move(x, 0)
                              for key, rect in tlayout["rects"].items()}
        y += tlayout["height"] + 8
        self._prop_rect = pygame.Rect(x, y, w, self._prop_height())
        self._palette_label_y = self._prop_rect.y + self._prop_rect.height + 8
        # contextual block: wall textures for a two-sided linedef, otherwise
        # the sector flats. Only one of them is ever useful, so they share the
        # same space and the hint row below keeps a fixed y.
        self._tex_block_h = (52
                             + (-(-len(WALL_TEXTURE_ORDER) // TEX_COLS)) * TEX_ROW_H)
        self._flat_block_h = 16 + (-(-len(FLAT_PALETTE) // 3)) * 20 + 4
        context_h = max(self._tex_block_h, self._flat_block_h)
        self._context_h = context_h
        y = self._build_palette(x, self._palette_label_y, w, context_h)
        self._build_base_chips(x, y + 6, w)
        self._context_y = y + 6 + BASE_CHIPS_H
        self._build_tex_palette(x, self._context_y, w)
        self._hint_y = min(self._context_y + context_h, self.panel.bottom - 8)

    def _palette_head_h(self) -> int:
        """Header strip above the first chip row, measured from the font."""
        return self.tiny_font.get_height() + 4

    def _max_palette_offset(self) -> int:
        return max(0, len(self._palette_entries) - self._palette_page)

    def _build_palette(self, x: int, y: int, w: int, context_h: int) -> int:
        """Paged thing palette: readable chips, wheel scrolls the leftovers.

        The old layout spent every spare pixel on more columns, so a short
        window squeezed all 32 entries into 4px chips. Now chip width has a
        floor, the header owns its own strip (it used to sit on the first row's
        text), and anything outside the visible page is reached with the wheel.
        """
        entries = [(name, ch) for ch, name in ENEMY_NAMES.items()]
        entries += [(name, ch) for ch, name in ITEM_NAMES.items()]
        self._palette_entries = entries
        head_h = self._palette_head_h()
        # everything below the palette has a reserved height
        bottom = (self.panel.bottom - 8 - HINT_BLOCK_H - BASE_CHIPS_H - 6
                  - context_h)
        rows = max(1, (bottom - y - head_h) // THING_ROW_H)
        cols = max(1, min(len(entries),
                          (w + THING_GAP) // (THING_MIN_CHIP_W + THING_GAP)))
        cw = max(THING_MIN_CHIP_W, (w - (cols - 1) * THING_GAP) // cols)
        self._palette_page = rows * cols
        self._palette_offset = min(self._palette_offset, self._max_palette_offset())
        shown = entries[self._palette_offset:
                        self._palette_offset + self._palette_page]
        self._palette_items = [[] for _ in range(cols)]
        for i, (name, ch) in enumerate(shown):
            col = i // rows
            ci = i % rows
            rect = pygame.Rect(x + col * (cw + THING_GAP),
                               y + head_h + ci * THING_ROW_H,
                               cw, THING_ROW_H - 2)
            self._palette_items[col].append((name, rect, ch))
        # The area covers the header too, so a wheel over the caption scrolls
        # the list instead of zooming the canvas behind the panel.
        self._palette_area = pygame.Rect(
            x, y, min(w, cols * cw + (cols - 1) * THING_GAP),
            head_h + rows * THING_ROW_H)
        return self._palette_area.bottom + 6

    def _rebuild_palette(self) -> None:
        """Re-lay the visible page after its offset changes."""
        self._build_palette(self.panel.x + 6, self._palette_label_y,
                            self.panel.width - 12, self._context_h)

    def _scroll_palette(self, steps: int) -> None:
        cols = max(1, len(self._palette_items))
        self._palette_offset = max(0, min(
            self._palette_offset - steps * cols, self._max_palette_offset()))
        self._rebuild_palette()

    def _palette_header_bands(self) -> tuple[pygame.Rect, pygame.Rect, str]:
        """Caption and page counter never share a pixel."""
        x = self.panel.x + 6
        w = self.panel.width - 12
        h = self.tiny_font.get_height()
        first = self._palette_offset + 1
        last = self._palette_offset + sum(len(c) for c in self._palette_items)
        counter = f"{first}-{last} / {len(self._palette_entries)}"
        counter_w = self.tiny_font.size(counter)[0]
        label = pygame.Rect(x, self._palette_label_y,
                            max(1, w - counter_w - 8), h)
        page = pygame.Rect(x + w - counter_w, self._palette_label_y,
                           counter_w, h)
        return label, page, counter

    def _build_base_chips(self, x: int, y: int, w: int) -> None:
        """player1 / exit chips, always visible above the contextual block."""
        cw = (w - 8) // 2
        self._base_chips = {}
        for i, (name, col) in enumerate(THING_SPECIAL):
            rect = pygame.Rect(x + (i % 2) * (cw + 8),
                               y + (i // 2) * 22, cw, 20)
            self._base_chips[name] = (rect, col)
        self._base_chips_y = y

    def _tex_visible_keys(self) -> tuple[str, ...]:
        """Chips the palette shows for the current selection.

        A one-sided wall is painted from its single front side, and that side
        is drawn from ``mid`` only, so the side chips and the lip slots would be
        dead controls. No line selected keeps the full layout so a later
        two-sided selection does not need a second layout pass.
        """
        if (self.sel_line is None
                or not (0 <= self.sel_line < len(self.editor.lines))):
            return tuple(TEX_CHIP_NAMES)
        if self.editor.line_two_sided(self.sel_line):
            return tuple(TEX_CHIP_NAMES)
        return ("mid",)

    def _layout_tex_chips(self) -> None:
        if not hasattr(self, "_context_y"):
            return
        self._build_tex_palette(self.panel.x + 6, self._context_y,
                                self.panel.width - 12)

    def _build_tex_palette(self, x: int, y: int, w: int) -> None:
        """Fixed layout of the wall texture palette (drawn only when used).

        Chip geometry depends on the *selected* line: a one-sided wall has one
        slot (``mid``) and no side choice, so it gets one wide chip instead of
        five. The rects are the click targets, so they are rebuilt whenever the
        selection changes kind (``_set_sel``) and never from a hard-coded
        five-chip pitch.
        """
        self._tex_rects = {}
        self._tex_chips = {}
        self._tex_label_y = y
        y += 16
        keys = self._tex_visible_keys()
        n = len(keys)
        cw = max(28, (w - (n - 1) * 4) // n)
        for i, key in enumerate(keys):
            rect = pygame.Rect(x + i * (cw + 4), y, cw, 18)
            self._tex_chips[key] = rect
        y += 22
        self._tex_value_y = y
        y += 14
        cw2 = max(28, (w - (TEX_COLS - 1) * 4) // TEX_COLS)
        for i, name in enumerate(WALL_TEXTURE_ORDER):
            rect = pygame.Rect(x + (i % TEX_COLS) * (cw2 + 4),
                               y + (i // TEX_COLS) * TEX_ROW_H,
                               cw2, TEX_ROW_H - 2)
            self._tex_rects[name] = rect
        tex_rows = -(-len(WALL_TEXTURE_ORDER) // TEX_COLS)
        self._tex_block_h = 52 + tex_rows * TEX_ROW_H

    def _fit(self, text: str, maxw: int) -> str:
        """Trim a label to the chip width so nothing spills over the panel."""
        return ellipsize(text, self.tiny_font, maxw)

    def _portal_label(self, li: int) -> str | None:
        """Short on-canvas label for a line with portal parameters.

        The arrow shows where a crossing goes. A one-way pair labels the source
        ``A>B`` and its destination ``B<-A``; a plain pair labels both ends
        ``A<->B``. The forced exit side is appended only on an active source,
        since that is the line whose sidedef it configures. An ordinary line
        with prepared settings gets a plain ``N вых:перед/зад`` label so the
        parameters stay visible even before a partner is linked.
        """
        if not (0 <= li < len(self.editor.lines)):
            return None
        ld = self.editor.lines[li]
        partner = self.editor.portal_partner(li)
        if partner is None:
            if not ld.portal_one_way and ld.portal_exit_side == PORTAL_EXIT_AUTO:
                return None
            head = str(li)
            if ld.portal_one_way:
                head += " одно"
            if ld.portal_exit_side == PORTAL_EXIT_FRONT:
                head += " вых:перед"
            elif ld.portal_exit_side == PORTAL_EXIT_BACK:
                head += " вых:зад"
            return head
        other = self.editor.lines[partner]
        if ld.portal_one_way and not other.portal_one_way:
            head = f"{li}>{partner}"
            active = True
        elif other.portal_one_way and not ld.portal_one_way:
            head = f"{li}<-{partner}"
            active = False
        else:
            head = f"{li}<->{partner}"
            active = True
        if active and ld.portal_exit_side == PORTAL_EXIT_FRONT:
            head += " вых:перед"
        elif active and ld.portal_exit_side == PORTAL_EXIT_BACK:
            head += " вых:зад"
        return head

    def _portal_side_dirs(self, li: int):
        """Unit screen directions of the front and back sidedefs of ``li``.

        ``front`` is the LEFT of the stored ``v1 -> v2`` in the map's own
        convention; the engine's frame normal plus its sign gives that side
        without guessing from vertex winding. A one-sided line has no back.
        """
        sm = self.editor.sm
        frame = sm._line_frame(li, self.editor.lines, self.editor.verts)
        if frame is None:
            return None
        sign = sm._line_front_sign(li, frame)
        front = (frame[4] * sign, frame[5] * sign)
        back = (-front[0], -front[1]) if self.editor.line_two_sided(li) else None
        return front, back

    # ── camera ───────────────────────────────────────────────────────
    def _to_screen(self, wx: float, wy: float) -> tuple[int, int]:
        return (int(self.canvas.x + self.canvas.w / 2
                    + (wx - self.cam[0]) * self.zoom),
                int(self.canvas.y + self.canvas.h / 2
                    + (wy - self.cam[1]) * self.zoom))

    def _to_world(self, sx: float, sy: float) -> tuple[float, float]:
        return ((sx - self.canvas.x - self.canvas.w / 2) / self.zoom + self.cam[0],
                (sy - self.canvas.y - self.canvas.h / 2) / self.zoom + self.cam[1])

    def _dirty(self) -> None:
        self._cache_dirty = True

    def frame_around(self) -> None:
        xs = [v.x for v in self.editor.verts] or [0.0]
        ys = [v.y for v in self.editor.verts] or [0.0]
        x0, y0, x1, y1 = min(xs), min(ys), max(xs), max(ys)
        zx = (self.canvas.w - 80) / max(1.0, x1 - x0)
        zy = (self.canvas.h - 80) / max(1.0, y1 - y0)
        self.zoom = max(0.05, min(2.0, min(zx, zy)))
        self.cam = ((x0 + x1) / 2, (y0 + y1) / 2)
        self._dirty()

    # ── picking ───────────────────────────────────────────────────────
    @staticmethod
    def _dist_seg(px: float, py: float, x1: float, y1: float,
                  x2: float, y2: float) -> float:
        dx, dy = x2 - x1, y2 - y1
        t = ((px - x1) * dx + (py - y1) * dy) / (dx * dx + dy * dy or 1.0)
        t = max(0.0, min(1.0, t))
        qx, qy = x1 + t * dx, y1 + t * dy
        return ((px - qx) ** 2 + (py - qy) ** 2) ** 0.5

    def _pick_line(self, wx: float, wy: float) -> int | None:
        """Nearest linedef under the cursor, independent of things/vertices."""
        best, best_d = None, 8.0 / self.zoom
        for i, ld in enumerate(self.editor.lines):
            v1, v2 = self.editor.verts[ld.v1], self.editor.verts[ld.v2]
            d = self._dist_seg(wx, wy, v1.x, v1.y, v2.x, v2.y)
            if d < best_d:
                best_d, best = d, i
        return best

    def _pick(self, wx: float, wy: float) -> None:
        r = 14.0 / self.zoom
        best_thing = None
        best_d = r
        for i, t in enumerate(self.editor.things):
            d = ((t.x - wx) ** 2 + (t.y - wy) ** 2) ** 0.5
            if d < best_d:
                best_d = d
                best_thing = i
        if best_thing is not None:
            self._set_sel(thing=best_thing)
            return
        best_line = self._pick_line(wx, wy)
        if best_line is not None:
            self._set_sel(line=best_line)
            return
        best_v, best_d = None, 10.0 / self.zoom
        for i, v in enumerate(self.editor.verts):
            d = ((v.x - wx) ** 2 + (v.y - wy) ** 2) ** 0.5
            if d < best_d:
                best_d = d
                best_v = i
        if best_v is not None:
            self._set_sel(vertex=best_v)
            return
        self._set_sel(sector=self.editor.sm.find_sector_at(wx, wy))

    def _set_sel(self, thing=None, line=None, vertex=None, sector=None) -> None:
        self.sel_thing, self.sel_line, self.sel_vertex, self.sel_sector = (
            thing, line, vertex, sector)
        # Point the wall-texture palette at the slot that is actually DRAWN for
        # this line, so a click on a swatch changes what is on screen. An opaque
        # (solid) wall is painted from its MAIN texture (mid); a portal's visible
        # faces are its step lips (lower/upper), and the renderer never draws a
        # mid band for a two-sided opening. A one-sided wall draws ONLY mid and
        # has only its front side, so the palette narrows to that one chip.
        if line is not None and 0 <= line < len(self.editor.lines):
            ld = self.editor.lines[line]
            if self.editor.line_two_sided(line):
                self._tex_target = "mid" if ld.solid else "lower"
            elif ld.front >= 0:
                self._tex_side = "front"
                self._tex_target = "mid"
        self._layout_tex_chips()

    def _sync_sel(self) -> None:
        """Drop a selection that no longer points at a live entity.

        A selection is an array index, and the arrays are replaced wholesale by
        a map load and renumbered by every delete, so an index kept across such
        an operation may address nothing. Reading it used to take the whole
        editor loop down with an IndexError, so every selection is validated
        before it is read; a stale field is cleared exactly like ``_set_sel()``
        with no arguments. Reloading a map SHALL clear the selection outright
        (see _load / _load_mts) — an index cannot carry over to another map.
        """
        ed = self.editor
        for attr, items in (("sel_thing", ed.things), ("sel_line", ed.lines),
                            ("sel_vertex", ed.verts), ("sel_sector", ed.sectors)):
            sel = getattr(self, attr)
            if sel is not None and not 0 <= sel < len(items):
                setattr(self, attr, None)

    def _nearest_vertex(self, wx, wy) -> int | None:
        r = 12.0 / self.zoom
        for i, v in enumerate(self.editor.verts):
            if (v.x - wx) ** 2 + (v.y - wy) ** 2 < r * r:
                return i
        return None

    def _pick_thing(self, wx, wy) -> int | None:
        r = 14.0 / self.zoom
        for i, t in enumerate(self.editor.things):
            if (t.x - wx) ** 2 + (t.y - wy) ** 2 < r * r:
                return i
        return None

    # ── input ─────────────────────────────────────────────────────────
    def _load_by_name(self, name: str) -> None:
        """Open a map by its catalogue name (regardless of file extension)."""
        self.map_name = name
        self._load_named(name)

    def _load_named(self, name: str) -> None:
        self._name_focused = False
        self._map_list_open = False
        shown, payload, errs = map_library.load(name, validate=False)
        if payload is None:
            self.status = "; ".join(errs) if errs else f"Не найдено: maps/{name}"
            return
        try:
            # Validation before repair is not the editor's verdict: SectorEditor
            # repairs a broken front side on load, and the status has to report
            # what is still wrong AFTER that repair.
            sm = SectorMap.from_bytes(payload)
        except Exception as exc:
            self.status = f"Ошибка загрузки: {exc}"
            return
        self.editor = SectorEditor(sm)
        self._reset_tool_state()
        self._set_sel()
        self.frame_around()
        path = map_library.source_path(shown)
        self.status = self._loaded_status(
            f"maps/{os.path.basename(path)}", sm.validate())

    def handle(self, events) -> str | None:
        for event in events:
            if event.type == pygame.MOUSEBUTTONDOWN:
                if self.name_box.collidepoint(event.pos):
                    self._name_focused = True
                    self._map_list_open = False
                    continue
                if self.map_list_btn.collidepoint(event.pos):
                    self._map_list_open = not self._map_list_open
                    if self._map_list_open:
                        self._map_files = map_library.list_map_names()
                    continue
                # The scenario window is a topmost overlay: its own rects are
                # the only click targets while it is open, and a click inside
                # its box is consumed so the canvas below cannot also react.
                if self._script_open:
                    geo = self._script_dialog_geometry()
                    hit_button = None
                    for key, rect in geo["buttons"].items():
                        if rect.collidepoint(event.pos):
                            hit_button = key
                            break
                    if hit_button is not None:
                        self._script_button(hit_button)
                        continue
                    hit_row = None
                    for idx, rect in geo["list_rows"]:
                        if rect.collidepoint(event.pos):
                            hit_row = idx
                            break
                    if hit_row is not None:
                        self._script_sel = hit_row
                        self.status = self._script_status()
                        continue
                    # title band drag: only the band moves the window, the
                    # body below it keeps working (buttons/rows still hit)
                    if geo["title"].collidepoint(event.pos):
                        self._script_drag = (geo["box"].x, geo["box"].y)
                        self._script_drag_mouse = (float(event.pos[0]),
                                                   float(event.pos[1]))
                        continue
                    if geo["box"].collidepoint(event.pos):
                        continue
                # the open dropdown overlays the canvas, so it is hit-tested
                # first: its rows must get the click, and a miss closes it
                if self._map_list_open:
                    hit = None
                    # Same geometry the rows are drawn from, not the cached list.
                    for name, rect in self._map_dropdown_geometry()[1]:
                        if rect.collidepoint(event.pos):
                            hit = name
                            break
                    if hit is not None:
                        self._load_by_name(hit)
                        continue
                    self._map_list_open = False
                if self.canvas.collidepoint(event.pos):
                    if event.button == 1:
                        self._canvas_left_down(event.pos)
                    elif event.button in (2, 3):
                        self._pan = True
                        self._pre = self._to_world(*event.pos)
                    continue
                self._name_focused = False
                act = self._panel_down(event.pos)
                if act:
                    return act
            elif event.type == pygame.MOUSEMOTION:
                if event.pos is not None:
                    self._last_mouse_canvas = (float(event.pos[0]), float(event.pos[1]))
                if self._script_drag is not None and self._script_drag_mouse is not None and event.pos is not None:
                    dx = event.pos[0] - self._script_drag_mouse[0]
                    dy = event.pos[1] - self._script_drag_mouse[1]
                    self._script_box_x = self._script_drag[0] + dx
                    self._script_box_y = self._script_drag[1] + dy
                    self._dirty()
                elif self._pan:
                    w = self._to_world(*event.pos)
                    self.cam = (self.cam[0] - (w[0] - self._pre[0]),
                                self.cam[1] - (w[1] - self._pre[1]))
                    self._pre = w
                    self._dirty()
                elif (self.tool == "vertex" and self._drag_v is not None
                        and event.buttons[0]):
                    w = self._to_world(*event.pos)
                    self.editor.move_vertex(self._drag_v, w[0], w[1])
                    self._dirty()
            elif event.type == pygame.MOUSEBUTTONDOWN:
                pos = getattr(event, 'pos', None)
                if pos is not None:
                    self._last_mouse_canvas = (float(pos[0]), float(pos[1]))
            elif event.type == pygame.MOUSEBUTTONUP:
                # a mouse event can arrive without a position (focus loss, and
                # the smoke sends one on purpose): pan still has to end
                pos = getattr(event, 'pos', None)
                if pos is not None:
                    self._last_mouse_canvas = (float(pos[0]), float(pos[1]))
                self._pan = False
                self._drag_v = None
                self._script_drag = None
                self._script_drag_mouse = None
            elif event.type == pygame.MOUSEWHEEL:
                pos = getattr(event, 'pos', None) or self._last_mouse_canvas
                if pos is not None and self._palette_area.collidepoint(pos):
                    self._scroll_palette(event.y)
                    continue
                if pos is not None and self.canvas.collidepoint(pos):
                    self.zoom = max(0.05, min(4.0,
                                    self.zoom * (1.2 if event.y > 0 else 1 / 1.2)))
                    self._dirty()
            elif event.type == pygame.KEYDOWN:
                act = self._key(event)
                if act:
                    return act
        return None

    def _key(self, event) -> str | None:
        k = event.key
        if self._height_edit is not None:
            if k == pygame.K_RETURN:
                self._commit_height()
                return None
            if k == pygame.K_ESCAPE:
                self._height_edit, self._height_buffer = None, ""
                return None
            if k == pygame.K_BACKSPACE:
                self._height_buffer = self._height_buffer[:-1]
                return None
            if event.unicode and event.unicode in "0123456789-":
                if len(self._height_buffer) < 6:
                    self._height_buffer += event.unicode
            return None
        if self._name_focused:
            if k == pygame.K_RETURN:
                self._name_focused = False
                return None
            if k == pygame.K_ESCAPE:
                self._name_focused = False
                return None
            if k == pygame.K_BACKSPACE:
                self.map_name = self.map_name[:-1]
                return None
            if event.unicode and event.unicode.isprintable() and len(self.map_name) < 24:
                self.map_name += event.unicode
            return None
        if k == pygame.K_ESCAPE and self._script_pick:
            self._script_pick = None
            self.status = ("Выбор отменён, сценарий не изменён — "
                           + self._script_status())
            return None
        if k == pygame.K_ESCAPE and self._script_open:
            self._script_open = False
            self._toolbar_changed()
            self.status = self._script_status()
            return None
        if k == pygame.K_ESCAPE:
            # Esc consumes half-finished tool input before it leaves the
            # screen: backing out of a staircase with three points already
            # placed should not silently throw them away, and the second Esc
            # still goes back.
            if (self.stair_pts or self.contour or self.precious is not None
                    or self.portal_a is not None):
                self._reset_tool_state()
                self.status = "Ввод инструмента сброшен"
                self._dirty()
                return None
            return "back"
        if k == pygame.K_F5:
            if self.editor.validate():
                self.status = "Ошибки: " + "; ".join(self.editor.validate()[:3])
                return None
            self._save()
            return "play"
        if k == pygame.K_z and event.mod & pygame.KMOD_CTRL:
            self.editor.undo()
            self._dirty()
            return None
        if k == pygame.K_y and event.mod & pygame.KMOD_CTRL:
            self.editor.redo()
            self._dirty()
            return None
        if k == pygame.K_g:
            self.editor.snap_on = not self.editor.snap_on
            self._dirty()
            self._toolbar_changed()
            return None
        if k == pygame.K_f:
            self.frame_around()
            return None
        tool = TOOL_KEYS.get(k)
        if tool:
            if self.tool != tool:
                self._reset_tool_state()
            self.tool = tool
            return None
        if k == pygame.K_RETURN and self.tool == "sector" and self.contour:
            return self._create_sector()
        return None

    # ── scenario dialog ────────────────────────────────────────────────
    def _script_status(self) -> str:
        """One-line summary of the draft; a half-authored draft stays visible."""
        sc = self._script_draft
        base = f"Сценарии: {len(self.editor.scripts)}"
        if sc is None:
            return base + " — «Сценарии» для добавления"
        if sc.target < 0:
            target = "цель не выбрана"
        elif sc.target_kind == SCRIPT_TARGET_LINE:
            target = f"линия {sc.target}"
        else:
            target = f"сектор {sc.target}"
        if sc.action == SCRIPT_SPAWN:
            point = f"@{self._fmt_num(sc.x)},{self._fmt_num(sc.y)}" \
                if self._script_point_ready else "точка не выбрана"
            action = f"спавн {sc.obj_type or '?'} {point}"
        elif sc.action == SCRIPT_SPAWN_WALL:
            if self._script_wall_step >= 1:
                p1 = f"@{self._fmt_num(sc.x)},{self._fmt_num(sc.y)}"
            else:
                p1 = "первая точка не выбрана"
            if self._script_point_ready:
                p2 = f"-> @{self._fmt_num(sc.x2)},{self._fmt_num(sc.y2)}"
            else:
                p2 = "-> вторая точка не выбрана"
            action = f"стена {p1} {p2}"
        elif sc.action == SCRIPT_DELETE_LINE:
            action = (f"удалить линию {sc.thing}"
                      if sc.thing >= 0 else "линия не выбрана")
        else:
            action = (f"удалить вещь {sc.thing}"
                      if sc.thing >= 0 else "вещь не выбрана")
        mode = f" (клик: {self._script_pick})" if self._script_pick else ""
        return f"{base} — пересёк {target} -> {action}{mode}"

    @staticmethod
    def _fmt_num(value: float) -> str:
        return f"{value:.0f}" if abs(value - round(value)) < 1e-9 else f"{value:.1f}"

    def _script_set_type(self, index: int) -> None:
        if not self._script_types:
            return
        self._script_type_i = index % len(self._script_types)
        name = self._script_types[self._script_type_i]
        if self._script_draft is None:
            self._script_draft = MapScript(target=-1)
        self._script_draft.action = SCRIPT_SPAWN
        self._script_draft.obj_type = name
        self._script_point_ready = False
        self._script_wall_step = 0  # 0 → first endpoint, 1 → second endpoint
        self.status = f"Сценарий: тип {name}; выберите точку на карте"

    def _script_button(self, key: str) -> None:
        if key == "sc_close":
            self._script_open = False
            self._script_pick = None
            self.status = self._script_status()
            self._toolbar_changed()
            return
        if key == "sc_del":
            idx = self._script_sel
            if idx is None or not 0 <= idx < len(self.editor.scripts):
                idx = len(self.editor.scripts) - 1
            if idx is None:
                self.status = "Сценарии: нечего удалять"
                return
            self.editor.delete_script(idx)
            self._script_sel = None
            self._dirty()
            self.status = f"Сценарий {idx} удалён"
            return
        if key in ("sc_line", "sc_sector"):
            if self._script_draft is None:
                self._script_draft = MapScript(target=-1)
            self._script_draft.target_kind = (
                SCRIPT_TARGET_LINE if key == "sc_line" else SCRIPT_TARGET_SECTOR)
            self._script_draft.target = -1
            self._script_pick = "target"
            self.status = self._script_status()
            return
        if key == "sc_add_cond":
            if self._script_draft is None:
                self._script_draft = MapScript(target=-1)
            else:
                self._script_draft.target = -1
            self._script_pick = "target"
            self.status = self._script_status()
            return
        if key == "sc_add_spawn":
            if self._script_draft is None:
                self._script_draft = MapScript(target=-1)
            self._script_draft.action = SCRIPT_SPAWN
            self._script_point_ready = False
            self._script_wall_step = 0
            if self._script_draft.obj_type not in SCRIPT_SPAWN_TYPES:
                self._script_set_type(self._script_type_i)
            if not self._script_draft.obj_type:
                self.status = "Сценарий: нет доступных типов для спавна"
                return
            self._script_pick = "point"
            self.status = self._script_status()
            return
        if key == "sc_add_wall":
            if self._script_draft is None:
                self._script_draft = MapScript(target=-1)
            self._script_draft.action = SCRIPT_SPAWN_WALL
            self._script_draft.x = self._script_draft.y = 0.0
            self._script_draft.x2 = self._script_draft.y2 = 0.0
            self._script_point_ready = False
            self._script_wall_step = 0
            self._script_pick = "wall"
            self.status = self._script_status()
            return
        if key == "sc_add_delete":
            if self._script_draft is None:
                self._script_draft = MapScript(target=-1)
            self._script_draft.action = SCRIPT_DELETE
            self._script_draft.thing = -1
            self._script_point_ready = False
            self._script_wall_step = 0
            self._script_pick = "point"
            self.status = self._script_status()
            return
        if key == "sc_add_unwall":
            if self._script_draft is None:
                self._script_draft = MapScript(target=-1)
            self._script_draft.action = SCRIPT_DELETE_LINE
            self._script_draft.thing = -1
            self._script_point_ready = False
            self._script_wall_step = 0
            self._script_pick = "line_del"
            self.status = self._script_status()
            return
        if key == "sc_type_prev":
            self._script_set_type(self._script_type_i - 1)
            return
        if key == "sc_type_next":
            self._script_set_type(self._script_type_i + 1)
            return
        if key in SCRIPT_PICK_MODES:
            if self._script_draft is None:
                self._script_draft = MapScript(target=-1)
            self._script_pick = SCRIPT_PICK_MODES[key]
            self.status = self._script_status()

    def _script_try_commit(self) -> None:
        """Commit only a complete draft; invalid drafts never enter undo."""
        sc = self._script_draft
        if sc is None or sc.target < 0:
            self.status = "Сценарий: сначала выберите цель"
            return
        if sc.action == SCRIPT_SPAWN:
            if not self._script_point_ready:
                self.status = "Сценарий: точка спавна не выбрана"
                return
            if sc.obj_type not in SCRIPT_SPAWN_TYPES:
                self.status = f"Сценарий: тип «{sc.obj_type}» нельзя заспавнить"
                return
        elif sc.action == SCRIPT_SPAWN_WALL:
            if not self._script_point_ready or self._script_wall_step < 2:
                self.status = "Сценарий: обе точки стены не выбраны"
                return
            if not (math.isfinite(sc.x) and math.isfinite(sc.y)
                    and math.isfinite(sc.x2) and math.isfinite(sc.y2)):
                self.status = "Сценарий: стена с нечисловыми концами"
                return
            if (sc.x, sc.y) == (sc.x2, sc.y2):
                self.status = "Сценарий: стена нулевой длины"
                return
        elif sc.action == SCRIPT_DELETE and sc.thing < 0:
            self.status = "Сценарий: вещь для удаления не выбрана"
            return
        elif sc.action == SCRIPT_DELETE_LINE and sc.thing < 0:
            self.status = "Сценарий: линия для удаления не выбрана"
            return
        err = self.editor.add_script(sc)
        if err:
            self.status = "Сценарий: " + err
            return
        self.status = f"Сценарий {len(self.editor.scripts) - 1} добавлен"
        self._script_draft = None
        self._script_pick = None
        self._script_point_ready = False
        self._script_wall_step = 0  # 0 → first endpoint, 1 → second endpoint
        self._script_sel = len(self.editor.scripts) - 1
        self._dirty()

    def _script_canvas_click(self, pos) -> bool:
        """Consume a canvas click while a scenario field is being picked."""
        if not self._script_pick or self._script_draft is None:
            return False
        wx, wy = self._to_world(*pos)
        sc = self._script_draft
        if self._script_pick == "target":
            if sc.target_kind == SCRIPT_TARGET_LINE:
                li = self._pick_line(wx, wy)
                if li is None:
                    self.status = "Сценарий: кликните по линии"
                    return True
                sc.target = li
            else:
                si = self.editor.sm.find_sector_at(wx, wy)
                if si is None:
                    self.status = "Сценарий: кликните внутри сектора"
                    return True
                sc.target = si
            self._script_pick = None
            self.status = self._script_status()
            if sc.action != SCRIPT_SPAWN or self._script_point_ready \
                    or (sc.action == SCRIPT_DELETE and sc.thing >= 0):
                self._script_try_commit()
            return True
        if self._script_pick == "line_del":
            li = self._pick_line(wx, wy)
            if li is None:
                self.status = "Сценарий: кликните по линии"
                return True
            sc.thing = li
        elif sc.action == SCRIPT_DELETE:
            ti = self._pick_thing(wx, wy)
            if ti is None:
                self.status = "Сценарий: кликните по вещи"
                return True
            sc.thing = ti
        elif self._script_pick == "wall":
            if self._script_wall_step == 0:
                sc.x, sc.y = self.editor.snap(wx, wy)
                self._script_wall_step = 1
                self._script_point_ready = False
                self.status = self._script_status()
                return True
            sc.x2, sc.y2 = self.editor.snap(wx, wy)
            self._script_point_ready = True
            self._script_wall_step = 2
        else:
            sc.x, sc.y = self.editor.snap(wx, wy)
        self._script_point_ready = True
        self._script_pick = None
        self._script_try_commit()
        return True

    def _canvas_left_down(self, pos) -> None:
        wx, wy = self._to_world(*pos)
        if self._script_canvas_click(pos):
            return
        if self.tool == "vertex":
            iv = self._nearest_vertex(wx, wy)
            if iv is not None:
                self._drag_v = iv
            else:
                self.editor.add_vertex(wx, wy)
                self._dirty()
            return
        if self.tool == "line":
            iv = self._nearest_vertex(wx, wy)
            if iv is None:
                iv = self.editor.add_vertex(wx, wy)
                self._dirty()
            if self.precious is None:
                self.precious = (iv, wx, wy)
            else:
                try:
                    self.editor.add_line(self.precious[0], iv)
                    self.status = f"Линия (фронт: сектор {self.editor.cur_sector})"
                except ValueError as exc:
                    self.status = str(exc)
                self.precious = None
                self._dirty()
            return
        if self.tool == "sector":
            for li, ld in enumerate(self.editor.lines):
                v1, v2 = self.editor.verts[ld.v1], self.editor.verts[ld.v2]
                if self._dist_seg(wx, wy, v1.x, v1.y, v2.x, v2.y) < 8.0 / self.zoom:
                    if li not in self.contour:
                        self.contour.append(li)
                        self.status = f"Контур: {len(self.contour)} рёбер"
                    return
            return
        if self.tool == "thing":
            self.editor.add_thing(wx, wy, self.thing_type)
            self._dirty()
            return
        if self.tool == "stair":
            self._stair_click(wx, wy)
            return
        if self.tool == "portal":
            li = self._pick_line(wx, wy)
            if li is None:
                self.status = "Портал: кликните по линии"
                return
            if self.portal_a is None:
                self.portal_a = li
                self._set_sel(line=li)
                self.status = f"Портал: первая линия {li} — выберите вторую"
            elif li == self.portal_a:
                self.status = "Портал: выберите другую линию"
            else:
                errs = self.editor.link_portal(self.portal_a, li)
                if errs:
                    self.status = errs[0]
                else:
                    self.status = f"Портал: {self.portal_a} - {li}"
                self.portal_a = None
                self._set_sel(line=li)
                self._dirty()
            return
        self._pick(wx, wy)

    # ── stairs ───────────────────────────────────────────────────────
    def _reset_tool_state(self) -> None:
        """Drop half-finished tool input when the tool changes.

        A pending contour or a half-collected staircase belongs to the tool
        that is being left: keeping it means the next tool's first click is
        interpreted as the second half of the previous one.
        """
        self.contour = []
        self.precious = None
        self._drag_v = None
        self.stair_pts = []
        self.portal_a = None

    def _stair_click(self, wx: float, wy: float) -> None:
        """Collect two points per wall, then build on the fourth."""
        if len(self.stair_pts) == 4:
            self.stair_pts = []
        self.stair_pts.append((wx, wy))
        self._dirty()
        if len(self.stair_pts) < 4:
            self.status = (f"Лестница: {len(self.stair_pts)}/4 точек — по две "
                           "на одной стене и две на другой")
            return
        info, errs = self.editor.build_stair(self.stair_pts, self.stair_rise)
        self.stair_pts = []
        if errs:
            self.status = errs[0]
            return
        self._dirty()
        rails = "проёмы" if info["rails_open"] else "сплошные стены"
        self.status = (f"Лестница: {info['steps']} ступ. по {info['rise']} "
                       f"({info['low']} до {info['high']}), бок {rails}")

    def _panel_down(self, pos) -> str | None:
        for key, rect in self.buttons.items():
            if rect.collidepoint(pos):
                return self._button(key)
        for key, rect in self._tool_buttons.items():
            if rect.collidepoint(pos):
                if self.tool != key:
                    self._reset_tool_state()
                self.tool = key
                return None
        for name, (rect, _col) in self._base_chips.items():
            if rect.collidepoint(pos):
                self.thing_type = name
                return None
        for gi, items in enumerate(self._palette_items):
            for name, rect, ch in items:
                if rect.collidepoint(pos):
                    self.thing_type = name
                    return None
        for key, rect in self._prop_chips.items():
            if rect.collidepoint(pos):
                return self._prop(key)
        for key, rect in self._height_fields.items():
            if rect.collidepoint(pos):
                self._height_edit = key
                if self.sel_sector is not None and 0 <= self.sel_sector < len(self.editor.sectors):
                    s = self.editor.sectors[self.sel_sector]
                    self._height_buffer = str(s.floor_h if key == "floor"
                                              else s.ceil_h)
                return None
        # The contextual block shows EITHER the wall texture palette (a
        # linedef is selected) or the sector flats.  The hidden palette's
        # rects stay in memory, so hit-testing both would let a stale flat
        # sample swallow a click meant for a wall slot: only the drawn block
        # is clickable.
        side_idx = self._tex_side_idx()
        if side_idx is None:
            # flat palette target chips
            if hasattr(self, '_flat_chips'):
                for key, rect in self._flat_chips.items():
                    if rect.collidepoint(pos):
                        self._flat_target = key
                        return None
            # flat palette samples
            if hasattr(self, '_flat_rects'):
                for name, rect in self._flat_rects.items():
                    if rect.collidepoint(pos):
                        if self.sel_sector is not None and 0 <= self.sel_sector < len(self.editor.sectors):
                            if self._flat_target == "floor":
                                self.editor.set_sector_props(self.sel_sector, floor_tex=name)
                            else:
                                self.editor.set_sector_props(self.sel_sector, ceil_tex=name)
                            self._dirty()
                        return None
        else:
            # hit-test wall palette only when drawn
            for key, rect in self._tex_chips.items():
                if rect.collidepoint(pos):
                    if key in ("front", "back"):
                        self._tex_side = key
                    else:
                        self._tex_target = key
                    return None
            for name, rect in self._tex_rects.items():
                if rect.collidepoint(pos):
                    self._assign_tex(name)
                    return None
        return None

    def _toolbar_changed(self) -> None:
        """Re-lay the toolbar when a ticked label grows.

        "Сетка" gains a tick glyph when toggled, and the label is the button's
        width, so the row shifts and may wrap to another row. Re-running the
        layout keeps the hitboxes equal to the drawn boxes instead of letting a
        label poke out of its own button or the canvas start under the toolbar.
        """
        self.buttons = self._build_toolbar()
        self.canvas.height = self.height - 56 - self._toolbar_h - 8
        self._build_panel()
        self._dirty()

    def _button(self, key: str) -> str | None:
        if key == "scripts":
            self._script_open = not self._script_open
            if not self._script_open:
                self._script_pick = None
            self.status = self._script_status()
            self._toolbar_changed()
            return None
        if key == "snap":
            self.editor.snap_on = not self.editor.snap_on
            self._dirty()
            self._toolbar_changed()
            return None
        if key == "undo":
            self.editor.undo()
            self._dirty()
            return None
        if key == "redo":
            self.editor.redo()
            self._dirty()
            return None
        if key == "save":
            self._save()
            return None
        if key == "load":
            self._load()
            return None
        if key == "save_mts":
            self._save_mts()
            return None
        if key == "load_mts":
            self._load_mts()
            return None
        if key == "play":
            errs = self.editor.validate()
            if errs:
                self.status = "Ошибки: " + "; ".join(errs[:3])
                return None
            self._save()
            return "play"
        if key == "back":
            return "back"
        return None

    def _create_sector(self) -> str | None:
        sec, errs = self.editor.sector_from_contour(self.contour)
        if errs:
            self.status = "; ".join(errs)
            return None
        self.contour = []
        self._set_sel(sector=sec)
        self.status = f"Сектор {sec} создан (границы — общие проёмы)"
        self._dirty()
        return None

    def _height_status(self, got) -> None:
        """Show the pair the clamp actually applied (a rejected value is visible)."""
        self.status = f"пол {got[0]}  потол {got[1]}"

    def _commit_height(self) -> None:
        """Apply the typed height through the shared clamp and show what stuck."""
        field, buf = self._height_edit, self._height_buffer
        self._height_edit, self._height_buffer = None, ""
        if field is None or self.sel_sector is None or not buf:
            return
        try:
            want = int(float(buf))
        except ValueError:
            self.status = f"Не число: {buf}"
            return
        got = self.editor.set_sector_heights(
            self.sel_sector,
            floor_h=want if field == "floor" else None,
            ceil_h=want if field == "ceil" else None,
        )
        if got is None:
            return
        applied = got[0] if field == "floor" else got[1]
        label = "пол" if field == "floor" else "потол"
        if applied != want:
            self.status = (f"{label} {want} скорректирован до {applied} "
                           f"(диапазон и пол<=потол)")
        else:
            self.status = f"{label} = {applied}"
        self._dirty()

    def _prop(self, key: str) -> str | None:
        if self.sel_line is not None:
            if key == "two":
                # may be refused: a portal needs a second, LIVE sector, and
                # cur_sector is whatever was picked last, so it can be this
                # wall's own sector (self-portal) or a void one
                notes = self.editor.set_two_sided(self.sel_line, True)
                if notes:
                    self.status = "; ".join(notes)
            elif key == "one":
                # may come back with a repair note: on a wall whose front side
                # was lost, "1-ст." is what brings the sector back.  It may also
                # be REFUSED: sealing a wall can void the sector behind it.
                notes = self.editor.set_two_sided(self.sel_line, False)
                if notes:
                    self.status = "; ".join(notes)
            elif key == "solid":
                ld = self.editor.lines[self.sel_line]
                want = not ld.solid
                if self.editor.set_line_solid(self.sel_line, want):
                    self.status = ("Сплошная стена" if want
                                   else "Проём (ступени)")
                else:
                    self.status = "Признак только для двусторонней линии"
            elif key == "door":
                is_door, _lock = self.editor.line_door_lock(self.sel_line)
                if is_door:
                    self.editor.clear_line_door(self.sel_line)
                    self.status = "Дверь снята"
                elif self.editor.set_line_door(self.sel_line, None):
                    self.status = "Дверь без ключа (door_D)"
                else:
                    self.status = "Дверь — только для двусторонней линии"
            elif key in ("lockR", "lockY", "lockB"):
                lock = {"lockR": "red", "lockY": "yellow",
                        "lockB": "blue"}[key]
                if self.editor.set_line_door(self.sel_line, lock):
                    self.status = f"Дверь с ключом: {lock}"
                else:
                    self.status = "Дверь — только для двусторонней линии"
            elif key == "flip":
                if not self.editor.flip_line(self.sel_line):
                    # refused, and the map is untouched — say so instead of
                    # leaving the panel as if it had worked
                    self.status = ("Разворот только для двусторонней линии "
                                   "(у этой стены одна сторона)")
            elif key == "split":
                ld = self.editor.lines[self.sel_line]
                v1, v2 = self.editor.verts[ld.v1], self.editor.verts[ld.v2]
                self.editor.split_line_at(self.sel_line,
                                          (v1.x + v2.x) / 2, (v1.y + v2.y) / 2)
            elif key == "oneway":
                ld = self.editor.lines[self.sel_line]
                want = not ld.portal_one_way
                if self.editor.set_portal_one_way(self.sel_line, want):
                    self.status = ("Линия: только A в B" if want
                                   else "Линия: двунаправленная")
                    self._dirty()
                else:
                    self.status = "Не удалось изменить линию"
            elif key == "exit":
                ld = self.editor.lines[self.sel_line]
                cur = ld.portal_exit_side
                want = {0: 1, 1: -1, -1: 0}[cur]
                if self.editor.set_portal_exit_side(self.sel_line, want):
                    label = {0: "как есть", 1: "перед", -1: "зад"}[want]
                    self.status = f"Выход линии: {label}"
                    self._dirty()
                else:
                    self.status = "Не удалось изменить выход линии"
            elif key == "unlink":
                if self.editor.unlink_portal(self.sel_line):
                    self.status = "Портал снят"
                    self.portal_a = None
                    self._dirty()
                else:
                    self.status = "На этой линии нет портала"
        elif self.sel_sector is not None and self.sel_sector >= 0:
            s = self.editor.sectors[self.sel_sector]
            floating = bool(getattr(s, 'floating', False))
            if key == "floor_up":
                got = self.editor.set_sector_heights(self.sel_sector,
                                                     floor_h=s.floor_h + 16)
            elif key == "floor_dn":
                got = self.editor.set_sector_heights(self.sel_sector,
                                                     floor_h=s.floor_h - 16)
            elif key == "ceil_up":
                got = self.editor.set_sector_heights(self.sel_sector,
                                                     ceil_h=s.ceil_h + 16)
            elif key == "ceil_dn":
                got = self.editor.set_sector_heights(self.sel_sector,
                                                     ceil_h=s.ceil_h - 16)
            elif key == "light":
                got = None
                self.editor.set_sector_props(self.sel_sector,
                                             light=(s.light + 48) % 256)
            elif key == "float":
                notes = self.editor.set_sector_floating(self.sel_sector, not floating)
                if notes:
                    self.status = "; ".join(notes)
                else:
                    self.status = "Сектор обновлён"
                got = None
                self._dirty()
            if got is not None:
                self._height_status(got)
        elif self.sel_thing is not None:
            t = self.editor.things[self.sel_thing]
            if key == "angle":
                self.editor.set_thing_angle(self.sel_thing, t.angle + 45)
            elif key == "del":
                self.editor.delete_thing(self.sel_thing)
                self._set_sel()
        self._dirty()
        return None

    # ── save / load ───────────────────────────────────────────────────
    def _save(self) -> None:
        os.makedirs(MAPS_DIR, exist_ok=True)
        path = os.path.join(MAPS_DIR, f"{self.map_name or 'sector1'}.mt1")
        try:
            save_mt1_with_bsp(self.editor.sm, path)
            self.status = f"Сохранено: maps/{os.path.basename(path)}"
        except Exception as exc:
            self.status = f"Ошибка сохранения: {exc}"

    def _mts_path(self, suffix: str) -> str:
        return os.path.join(MAPS_DIR, f"{self.map_name or 'sector1'}.{suffix}")

    def _save_mts(self) -> None:
        os.makedirs(MAPS_DIR, exist_ok=True)
        path = self._mts_path("mts")
        try:
            text_map.save(self.editor.sm, path)
            self._map_files = map_library.list_map_names()
            self.status = f"Сохранено: maps/{os.path.basename(path)}"
        except Exception as exc:
            self.status = f"Ошибка сохранения .mts: {exc}"

    def _loaded_status(self, shown: str, errs) -> str:
        """``Загружено: <file>`` plus whatever the load had to repair.

        A repaired map must not look like a clean one.  ``SectorEditor``
        restores the front-side invariant on load (``repair_front_sides``), so
        the file on disk is still broken and sectors may have been lost with an
        orphaned wall — the author has to hear it, and ``validate()`` speaks
        after the repair, not before it.
        """
        parts = [f"Загружено: {shown}"]
        if self.editor.repair_notes:
            parts.append("починено: " + "; ".join(self.editor.repair_notes[:2]))
        if errs:
            parts.append("ошибок: " + "; ".join(errs[:2]))
        return " — ".join(parts)

    def _load_mts(self) -> None:
        # Kept as the button/direct-test entry point. It no longer reads .mts
        # itself: a binary-only name in the list must open too.
        self._load_named(self.map_name or "sector1")

    def _load(self) -> None:
        name = self.map_name or "sector1"
        path = os.path.join(MAPS_DIR, f"{name}.mt1")
        legacy = os.path.join(MAPS_DIR, f"{name}.json")
        if os.path.exists(path):
            shown = os.path.basename(path)
        elif os.path.exists(legacy):
            path = legacy
            shown = os.path.basename(legacy)  # legacy .json import
        else:
            self.status = f"Не найдено: maps/{os.path.basename(path)}"
            return
        try:
            sm = self.editor.sm.__class__.load(path)
            self.editor = SectorEditor(sm)
            self._reset_tool_state()
            self._set_sel()
            self.status = self._loaded_status(shown, sm.validate())
            self.frame_around()
        except Exception as exc:
            self.status = f"Ошибка загрузки: {exc}"

    # ── drawing ───────────────────────────────────────────────────────
    def draw(self, surface) -> None:
        surface.fill(BG)
        self._sync_sel()
        title = self.title_font.render("РЕДАКТОР СЕКТОРОВ", True, ACCENT)
        surface.blit(title, (10, 14))
        self._draw_map_picker(surface)
        self._draw_canvas(surface)
        self._draw_panel(surface)
        self._draw_buttons(surface)
        self._draw_map_dropdown(surface)
        self._draw_script_dialog(surface)
        status_band = self._status_rect()
        status = self.tiny_font.render(
            ellipsize(self.status, self.tiny_font, status_band.width), True, GREEN)
        surface.blit(status, status_band)

        self._fps_n += 1
        now = time.time()
        if now - self._fps_t0 >= 1.0:
            self.fps = self._fps_n / (now - self._fps_t0)
            self._fps_n = 0
            self._fps_t0 = now
        fps_band = self._fps_rect()
        fps_txt = self.tiny_font.render(
            ellipsize(f"FPS: {self.fps:4.1f}", self.tiny_font, fps_band.width),
            True, MUTED)
        surface.blit(fps_txt, fps_band)

    def _draw_map_picker(self, surface) -> None:
        lbl = self.tiny_font.render("Карта:", True, MUTED)
        surface.blit(lbl, (self.name_box.x - 44, self.name_box.y + 7))
        pygame.draw.rect(surface, PANEL, self.name_box, border_radius=4)
        pygame.draw.rect(surface, SELECT if self._name_focused else MUTED,
                         self.name_box, 2, border_radius=4)
        # Tail-clipped: the map name is typed here, so the characters being
        # entered must stay visible even when the name is longer than the box.
        name_txt = self.tiny_font.render(
            clip_tail(
                self.map_name + ("|" if self._name_focused else ""),
                self.tiny_font, self.name_box.width - 12,
            ), True, TEXT)
        surface.blit(name_txt, (self.name_box.x + 6, self.name_box.y + 6))
        pygame.draw.rect(surface, PANEL, self.map_list_btn, border_radius=4)
        pygame.draw.rect(surface, MUTED, self.map_list_btn, 1, border_radius=4)
        btn_txt = self.tiny_font.render("" if self._map_list_open else "Карты",
                                        True, TEXT)
        surface.blit(btn_txt, (self.map_list_btn.centerx - btn_txt.get_width() // 2,
                               self.map_list_btn.centery - btn_txt.get_height() // 2))

    def _map_dropdown_geometry(self):
        """The dropdown's box, its rows and the hidden-file count.

        Single source for both drawing and hit-testing: ``handle`` used to read
        ``self._map_rows``, which only existed after a ``draw()``, so a click
        landing before the first frame (or after a resize) hit-tested a stale
        list. Both paths now ask here, so the clickable row is the drawn row.
        """
        y = self.map_list_btn.bottom + 6
        box_w = self.name_box.width + self.map_list_btn.width + 12
        budget = max(1, (self.height - MAP_BOTTOM_PAD - y) // MAP_ROW_H)
        shown = self._map_files[:budget]
        hidden = len(self._map_files) - len(shown)
        if hidden and budget > 1:
            shown = shown[:budget - 1]       # keep a slot for the "…ещё N" row
            hidden = len(self._map_files) - len(shown)
        rows = [
            (name, pygame.Rect(self.name_box.x + 3, y + i * MAP_ROW_H,
                               box_w - 6, MAP_ROW_H - 2))
            for i, name in enumerate(shown)
        ]
        n_rows = len(rows) + (1 if hidden else 0)
        box = pygame.Rect(self.name_box.x, y - 4, box_w, n_rows * MAP_ROW_H + 10)
        return box, rows, hidden, y + len(rows) * MAP_ROW_H

    def _draw_map_dropdown(self, surface) -> None:
        """The open map list, drawn last so the canvas cannot bury it.

        The picker chrome lives in _draw_map_picker, but the dropdown is an
        overlay: it is blitted after the canvas, the panel and the buttons, so
        the rows stay visible and clickable. Height is clamped to the window —
        the row budget is whatever fits below the button — and a "…ещё N" row
        accounts for the files that did not fit instead of hiding them.
        """
        if not self._map_list_open:
            self._map_rows = []
            return
        box, rows, hidden, y = self._map_dropdown_geometry()
        pygame.draw.rect(surface, (20, 22, 34), box, border_radius=5)
        pygame.draw.rect(surface, MUTED, box, 1, border_radius=5)
        self._map_rows = rows
        for name, rect in rows:
            bg = SELECT if name == self.map_name else (40, 44, 62)
            pygame.draw.rect(surface, bg, rect, border_radius=3)
            row = self.tiny_font.render(
                ellipsize(name, self.tiny_font, rect.width - 12), True, TEXT)
            surface.blit(row, (rect.x + 6, rect.y + 3))
            y += MAP_ROW_H
        if hidden:
            more = self.tiny_font.render(f"…ещё {hidden}", True, MUTED)
            surface.blit(more, (self.name_box.x + 8, y))
        elif not self._map_files:
            empty = self.tiny_font.render(
                "(в maps/ нет .mts / .mt1)", True, MUTED)
            surface.blit(empty, (self.name_box.x + 8, y))

    def _draw_script_dialog(self, surface) -> None:
        """Topmost scenario window; drawn from the same rects as the hit-test."""
        if not self._script_open:
            return
        geo = self._script_dialog_geometry()
        box = geo["box"]
        pygame.draw.rect(surface, (22, 25, 37), box, border_radius=6)
        pygame.draw.rect(surface, CYAN, box, 1, border_radius=6)
        # draggable title band: a filled strip the cursor can grab; the rest of
        # the box keeps working (buttons/rows are hit-tested before the band)
        title_band = geo["title"]
        pygame.draw.rect(surface, (28, 32, 46), title_band, border_radius=6)
        pygame.draw.line(surface, MUTED, (title_band.x + 8, title_band.centery),
                         (title_band.right - 8, title_band.centery), 1)
        title = self.tiny_font.render("СЦЕНАРИИ", True, CYAN)
        surface.blit(title, (box.x + SCRIPT_DIALOG_PAD, box.y + 3))
        pygame.draw.rect(surface, (34, 38, 54), geo["list_box"])
        for idx, rect in geo["list_rows"]:
            if idx >= len(self.editor.scripts):
                break
            if idx == self._script_sel:
                pygame.draw.rect(surface, SELECT, rect)
            sc = self.editor.scripts[idx]
            kind = "Л" if sc.target_kind == SCRIPT_TARGET_LINE else "С"
            if sc.action == SCRIPT_SPAWN:
                action = f"{sc.obj_type} @{self._fmt_num(sc.x)},{self._fmt_num(sc.y)}"
            elif sc.action == SCRIPT_SPAWN_WALL:
                action = "стена"
            elif sc.action == SCRIPT_DELETE_LINE:
                action = f"- линия {sc.thing}"
            else:
                action = f"- вещь {sc.thing}"
            row = f"{idx}: пересёк {kind}{sc.target} -> {action}"
            surface.blit(self.tiny_font.render(
                ellipsize(row, self.tiny_font, rect.width - 8), True, TEXT),
                (rect.x + 4, rect.y + 1))
        for key, rect in geo["buttons"].items():
            bg = SELECT if (self._script_pick
                            and SCRIPT_PICK_MODES.get(key) == self._script_pick) \
                else PANEL
            pygame.draw.rect(surface, bg, rect, border_radius=4)
            pygame.draw.rect(surface, MUTED, rect, 1, border_radius=4)
            label = SCRIPT_BUTTON_LABELS[key]
            if key in ("sc_type_prev", "sc_type_next") and self._script_types:
                label = self._script_types[self._script_type_i]
            txt = self.tiny_font.render(
                ellipsize(label, self.tiny_font, rect.width - 6), True, TEXT)
            surface.blit(txt, (rect.centerx - txt.get_width() // 2,
                               rect.centery - txt.get_height() // 2))
        hint = self._script_status()
        surface.blit(self.tiny_font.render(
            ellipsize(hint, self.tiny_font, geo["preview"].width),
            True, GREEN), geo["preview"])

    def _script_ghost_surface(self, color: tuple) -> pygame.Surface:
        """Cached translucent marker — no new Surface per frame."""
        key = tuple(color)
        surf = self._script_ghost_cache.get(key)
        if surf is None:
            surf = pygame.Surface((18, 18), pygame.SRCALPHA)
            pygame.draw.circle(surf, (*color, 120), (9, 9), 8)
            pygame.draw.circle(surf, (*color, 210), (9, 9), 8, 1)
            self._script_ghost_cache[key] = surf
        return surf

    def _draw_script_ghosts(self, surface) -> None:
        """Editor-only spawn previews: never a Thing and never sent to server."""
        scripts = list(self.editor.scripts)
        draft = self._script_draft
        if (draft is not None and draft.action == SCRIPT_SPAWN
                and self._script_point_ready):
            scripts.append(draft)
        for sc in scripts:
            if sc.action != SCRIPT_SPAWN:
                continue
            pos = self._to_screen(sc.x, sc.y)
            if not self.canvas.collidepoint(pos):
                continue
            color = ((220, 90, 90) if sc.obj_type in ENEMY_NAMES.values()
                     else (240, 220, 90))
            ghost = self._script_ghost_surface(color)
            surface.blit(ghost, (pos[0] - 9, pos[1] - 9))
            label = self.tiny_font.render(sc.obj_type, True, CYAN)
            surface.blit(label, (pos[0] + 10, pos[1] - label.get_height() // 2))

    def _draw_buttons(self, surface) -> None:
        labels = self._button_labels()
        for key, rect in self.buttons.items():
            pygame.draw.rect(surface, PANEL, rect, border_radius=5)
            pygame.draw.rect(surface, MUTED, rect, 1, border_radius=5)
            # The label is cut to the button it sits in, so it can never bleed
            # into the neighbour even if a font renders wider than measured.
            txt = self.tiny_font.render(
                ellipsize(labels.get(key, key), self.tiny_font,
                          rect.width - TOOLBAR_PAD), True, TEXT)
            surface.blit(txt, (rect.centerx - txt.get_width() // 2,
                               rect.centery - txt.get_height() // 2))

    def _draw_canvas(self, surface) -> None:
        rect = self.canvas
        if self._cache_dirty or self._base is None:
            self._base = pygame.Surface((rect.w, rect.h))
            self._render_base(self._base)
            self._cache_dirty = False
        surface.blit(self._base, (rect.x, rect.y))
        pygame.draw.rect(surface, ACCENT, rect, 1)
        self._draw_things(surface)
        self._draw_script_ghosts(surface)
        self._draw_selector(surface)
        if self.precious is not None and self.tool == "line":
            sx, sy = self._to_screen(self.precious[1], self.precious[2])
            pygame.draw.circle(surface, CYAN, (sx, sy), 4)
        if self.tool == "sector" and self.contour:
            txt = self.tiny_font.render(
                f"Контур: {len(self.contour)} рёбер (Enter — создать)", True, CYAN)
            surface.blit(txt, (rect.x + 8, rect.y + 8))
        if self.tool == "stair" and self.stair_pts:
            self._draw_stair_preview(surface)

    def _draw_stair_preview(self, surface) -> None:
        """Show the collected points and pair them up before the build.

        The two points already collected on one wall are joined, because that
        pairing is the only thing the build is going to try: without the
        rubber band the author cannot see WHICH wall a third click is being
        added to, and a mistyped click is only discovered when all four are in.
        """
        rect = self.canvas
        pts = list(self.stair_pts)
        hover = self._mouse_world()
        if hover is not None:
            pts.append(hover)
        scr_pts = [self._to_screen(x, y) for x, y in pts]
        for i in range(0, len(pts) - 1, 2):
            a, b = scr_pts[i], scr_pts[i + 1]
            pygame.draw.line(surface, CYAN, a, b, 1)
            for sx, sy in (a, b):
                pygame.draw.circle(surface, CYAN, (sx, sy), 3)
        if len(scr_pts) % 2 == 1:      # a lone point waiting for its partner
            pygame.draw.circle(surface, MUTED, scr_pts[-1], 3)
        txt = self.tiny_font.render(
            f"Лестница: {len(self.stair_pts)}/4 точек "
            f"(подъём {self.stair_rise}, Esc — сброс)", True, CYAN)
        surface.blit(txt, (rect.x + 8, rect.y + 8))

    def _mouse_world(self) -> tuple[float, float] | None:
        """Cursor in world coordinates, or ``None`` when it left the canvas."""
        pos = self._last_mouse_canvas
        if pos is None:
            return None
        p = (int(pos[0]), int(pos[1]))
        if not self.canvas.collidepoint(p):
            return None
        return self._to_world(*p)

    def _render_base(self, surf) -> None:
        z = self.zoom
        cx, cy = self.cam
        ox = surf.get_width() / 2 - cx * z
        oy = surf.get_height() / 2 - cy * z
        step = self.editor.snap_step
        if z * step >= 6:
            wx0 = (0 - ox) / z
            wx1 = (surf.get_width() - ox) / z
            wy0 = (0 - oy) / z
            wy1 = (surf.get_height() - oy) / z
            for gx in range(int(wx0 // step), int(wx1 // step) + 1):
                sx = int(ox + gx * step * z)
                pygame.draw.line(surf, GRID_LINE, (sx, 0), (sx, surf.get_height()))
            for gy in range(int(wy0 // step), int(wy1 // step) + 1):
                sy = int(oy + gy * step * z)
                pygame.draw.line(surf, GRID_LINE, (0, sy), (surf.get_width(), sy))
        def local(px: float, py: float) -> tuple[int, int]:
            return int(ox + px * z), int(oy + py * z)

        polys = self.editor.sm._ensure_polys()
        for si, loops in enumerate(polys):
            if si >= len(self.editor.sectors):
                continue
            s = self.editor.sectors[si]
            light = s.light if si < len(self.editor.sectors) else 128
            lv = 14 + int(light / 255 * 72)
            col = (lv, lv + 8, lv + 22)
            for points, _bbox, _area in loops:
                scr = [local(px, py) for px, py in points]
                pygame.draw.polygon(surf, col, scr)
            if getattr(s, 'floating', False):
                # draw diagonal hatching/marker in centroid
                if loops:
                    pts = loops[0][0]
                    if pts:
                        cxm = sum(p[0] for p in pts) / len(pts)
                        cym = sum(p[1] for p in pts) / len(pts)
                        sc = local(cxm, cym)
                        # draw a small diagonal mark
                        r = max(4, int(6 * z))
                        pygame.draw.line(surf, (220, 200, 80), (sc[0]-r, sc[1]-r), (sc[0]+r, sc[1]+r), 1)
                        pygame.draw.line(surf, (220, 200, 80), (sc[0]+r, sc[1]-r), (sc[0]-r, sc[1]+r), 1)
                        pygame.draw.rect(surf, (220, 200, 80), (sc[0]-r-1, sc[1]-r-1, 2*r+2, 2*r+2), 1)
        for li, ld in enumerate(self.editor.lines):
            v1, v2 = self.editor.verts[ld.v1], self.editor.verts[ld.v2]
            kind = self.editor.line_wall_kind(li)
            col, width = LINE_KINDS[kind]
            a = local(v1.x, v1.y)
            b = local(v2.x, v2.y)
            pygame.draw.line(surf, col, a, b, width)
            if kind == "step" and width > 1:
                # a walkable step gets a lip tick so it reads as a ledge and
                # not as a plain portal line
                pygame.draw.line(surf, col, (a[0], a[1] + 3), (b[0], b[1] + 3), 1)
        # A linked pair is drawn with one thin guide between its midpoints:
        # two distant blue walls alone do not say which one leads where.
        pairs = self.editor.sm.portal_pairs()
        for li, lj in pairs.items():
            if lj <= li:
                continue
            lda, ldb = self.editor.lines[li], self.editor.lines[lj]
            va = self.editor.verts[lda.v1]
            vb = self.editor.verts[lda.v2]
            wc = self.editor.verts[ldb.v1]
            wd = self.editor.verts[ldb.v2]
            a = local((va.x + vb.x) / 2, (va.y + vb.y) / 2)
            b = local((wc.x + wd.x) / 2, (wc.y + wd.y) / 2)
            pygame.draw.line(surf, (90, 210, 255), a, b, 1)
        # A thin guide alone is easy to miss; put the direction and the forced
        # exit side right on the line so the parameters are visible on the map.
        for li, ld in enumerate(self.editor.lines):
            label = self._portal_label(li)
            if label is None:
                continue
            v1, v2 = self.editor.verts[ld.v1], self.editor.verts[ld.v2]
            sx, sy = local((v1.x + v2.x) / 2, (v1.y + v2.y) / 2)
            tw, th = self.tiny_font.size(label)
            box = pygame.Rect(sx + 6, sy - th - 8, tw + 8, th + 4)
            box.clamp_ip(surf.get_rect())
            pygame.draw.rect(surf, PANEL, box, border_radius=3)
            pygame.draw.rect(surf, CYAN, box, 1, border_radius=3)
            surf.blit(self.tiny_font.render(label, True, CYAN),
                      (box.x + 4, box.y + 2))
            dirs = self._portal_side_dirs(li)
            if dirs is None:
                continue
            front, back = dirs
            for vec, mark, col in ((front, "П", GREEN),
                                   (back, "З", (240, 190, 90))):
                if vec is None:
                    continue
                tip = (int(sx + vec[0] * 18), int(sy + vec[1] * 18))
                pygame.draw.line(surf, col, (sx, sy), tip, 2)
                ang = math.atan2(vec[1], vec[0])
                wing = 5
                p1 = (int(tip[0] - wing * math.cos(ang - 0.5)),
                      int(tip[1] - wing * math.sin(ang - 0.5)))
                p2 = (int(tip[0] - wing * math.cos(ang + 0.5)),
                      int(tip[1] - wing * math.sin(ang + 0.5)))
                pygame.draw.polygon(surf, col, (tip, p1, p2))
                mark_surf = self.tiny_font.render(mark, True, col)
                surf.blit(mark_surf, (tip[0] + 3, tip[1] - mark_surf.get_height() // 2))
        for v in self.editor.verts:
            a = local(v.x, v.y)
            pygame.draw.rect(surf, (250, 250, 120), (a[0] - 2, a[1] - 2, 4, 4))

    def _draw_things(self, surface) -> None:
        for i, t in enumerate(self.editor.things):
            if t.type in ENEMY_NAMES.values():
                col = (220, 90, 90)
            elif t.type in KEY_LOCK_BY_ITEM:
                col = KEY_COLORS[KEY_LOCK_BY_ITEM[t.type]]
            elif t.type in ITEM_NAMES.values():
                col = (240, 220, 90)
            else:
                col = dict(THING_SPECIAL).get(t.type, (120, 120, 200))
            a = self._to_screen(t.x, t.y)
            pygame.draw.circle(surface, col, a, max(3, int(6 * min(1.0, self.zoom))))
            if self.sel_thing == i:
                pygame.draw.circle(surface, (255, 255, 255), a,
                                   max(5, int(7 * min(1.0, self.zoom))), 1)

    def _draw_selector(self, surface) -> None:
        if self.sel_vertex is not None and 0 <= self.sel_vertex < len(self.editor.verts):
            a = self._to_screen(*self._vertex_xy(self.sel_vertex))
            pygame.draw.circle(surface, ACCENT, a, 6, 1)
        if self.sel_line is not None and 0 <= self.sel_line < len(self.editor.lines):
            ld = self.editor.lines[self.sel_line]
            a = self._to_screen(*self._vertex_xy(ld.v1))
            b = self._to_screen(*self._vertex_xy(ld.v2))
            pygame.draw.line(surface, ACCENT, a, b, 3)
        if self.tool == "portal" and self.portal_a is not None \
                and 0 <= self.portal_a < len(self.editor.lines):
            ld = self.editor.lines[self.portal_a]
            va, vb = self.editor.verts[ld.v1], self.editor.verts[ld.v2]
            a = self._to_screen(va.x, va.y)
            b = self._to_screen(vb.x, vb.y)
            pygame.draw.line(surface, (90, 210, 255), a, b, 6)
        if self.tool == "sector":
            for li in self.contour:
                if 0 <= li < len(self.editor.lines):
                    ld = self.editor.lines[li]
                    a = self._to_screen(*self._vertex_xy(ld.v1))
                    b = self._to_screen(*self._vertex_xy(ld.v2))
                    pygame.draw.line(surface, (255, 200, 80), a, b, 3)

    def _vertex_xy(self, idx: int) -> tuple[float, float]:
        v = self.editor.verts[idx]
        return v.x, v.y

    def _draw_panel(self, surface) -> None:
        pygame.draw.rect(surface, PANEL, self.panel, border_radius=6)
        pygame.draw.rect(surface, MUTED, self.panel, 1, border_radius=6)
        for key, rect in self._tool_buttons.items():
            pygame.draw.rect(surface, SELECT if key == self.tool else (40, 44, 62),
                             rect, border_radius=4)
            pygame.draw.rect(surface, MUTED, rect, 1, border_radius=4)
            txt = self.tiny_font.render(TOOL_NAMES[key], True, TEXT)
            surface.blit(txt, (rect.x + 4, rect.y + 7))
        self._draw_props(surface)
        self._draw_palette(surface)

    def _tool_selection_label(self) -> str:
        if self.sel_thing is not None:
            return f"вещь {self.editor.things[self.sel_thing].type}"
        if self.sel_line is not None:
            two = self.editor.line_two_sided(self.sel_line)
            return f"лайндеф {self.sel_line} ({'2ст.' if two else '1ст.'})"
        if self.sel_vertex is not None:
            return f"вершина {self.sel_vertex}"
        if self.sel_sector is not None:
            return f"сектор {self.sel_sector}"
        return "ничего"

    def _draw_props(self, surface) -> None:
        x = self.panel.x + 6
        h = self.tiny_font.get_height()
        w = self._prop_rect.width
        rects: dict[str, pygame.Rect] = {}
        head_text = "СВОЙСТВА — " + self._tool_selection_label()
        head = self.tiny_font.render(ellipsize(head_text, self.tiny_font, w),
                                     True, ACCENT)
        head_rect = pygame.Rect(x, self._prop_rect.y, w, h)
        surface.blit(head, head_rect)
        rects["header"] = head_rect
        chips: dict[str, str] = {}
        self._prop_text = ""
        self._height_fields = {}
        if self.sel_line is not None:
            chips = {"two": "2-ст.", "one": "1-ст.", "flip": "Flip",
                     "split": "Split"}
            ld = self.editor.lines[self.sel_line]
            if self.editor.line_two_sided(self.sel_line):
                chips["solid"] = "сплошная" if ld.solid else "проём"
                is_door, lock = self.editor.line_door_lock(self.sel_line)
                chips["door"] = "снять дверь" if is_door else "дверь"
                chips["lockR"] = "К"
                chips["lockY"] = "Ж"
                chips["lockB"] = "С"
                if is_door:
                    self._prop_text = (f"дверь: ключ {lock}" if lock
                                       else "дверь: без ключа")
            # Portal parameters belong to the line, not to a link or a sector:
            # show them for every selected linedef, including an ordinary wall
            # outside any portal pair. The settings simply stay dormant until
            # a partner is linked.
            chips["oneway"] = ("однонаправленный"
                               if ld.portal_one_way
                               else "двунаправленный")
            exit_side = ld.portal_exit_side
            chips["exit"] = {
                0: "выход: как есть",
                1: "выход: перед",
                -1: "выход: зад",
            }[exit_side]
            partner = self.editor.portal_partner(self.sel_line)
            if partner is not None:
                chips["unlink"] = "снять портал"
                self._prop_text = f"портал: линия {partner}"
            elif ld.portal_one_way or exit_side != PORTAL_EXIT_AUTO:
                self._prop_text = "настройки на этой линии (связи нет)"
        elif self.sel_sector is not None and self.sel_sector >= 0:
            s = self.editor.sectors[self.sel_sector]
            floating = bool(getattr(s, 'floating', False))
            if floating:
                self._prop_text = (f"верх {s.floor_h}  подошва {s.ceil_h}  "
                                   f"свет {s.light}  пол:{s.floor_tex}  пот:{s.ceil_tex}")
            else:
                self._prop_text = (f"пол {s.floor_h}  потол {s.ceil_h}  "
                                   f"свет {s.light}  пол:{s.floor_tex}  пот:{s.ceil_tex}")
            chips = {"floor_up": "пол выше" if not floating else "верх выше",
                     "floor_dn": "пол ниже" if not floating else "верх ниже",
                     "ceil_up": "потол выше" if not floating else "подошва выше",
                     "ceil_dn": "потол ниже" if not floating else "подошва ниже",
                     "light": "свет +",
                     "float": "парит" if not floating else "привязан"}
        elif self.sel_thing is not None:
            t = self.editor.things[self.sel_thing]
            self._prop_text = f"{t.type} @ ({t.x:.0f},{t.y:.0f}) угол {t.angle}"
            chips = {"angle": "поворот +45", "del": "удалить"}
        cy = head_rect.bottom + 4
        cw = (w - 8) // 2
        self._prop_chips = {}
        for i, (key, label) in enumerate(chips.items()):
            rect = pygame.Rect(x + (i % 2) * (cw + 8),
                               cy + (i // 2) * CHIP_ROW_H, cw, FIELD_H)
            pygame.draw.rect(surface, (40, 44, 62), rect, border_radius=3)
            txt = self.tiny_font.render(self._fit(label, rect.width - 8),
                                        True, TEXT)
            surface.blit(txt, (rect.x + 4, rect.y + 3))
            self._prop_chips[key] = rect
        chips_bottom = (max(rect.bottom for rect in self._prop_chips.values())
                        if self._prop_chips else cy)
        # numeric floor/ceiling fields; they show the value actually applied
        if self.sel_sector is not None and self.sel_sector >= 0:
            s = self.editor.sectors[self.sel_sector]
            floating = bool(getattr(s, 'floating', False))
            fy = chips_bottom + 6
            floor_label = "верх" if floating else "пол"
            ceil_label = "подошва" if floating else "потол"
            for i, (key, label, value) in enumerate(
                    (("floor", floor_label, s.floor_h), ("ceil", ceil_label, s.ceil_h))):
                rect = pygame.Rect(x + i * (cw + 8), fy, cw, FIELD_H)
                focused = self._height_edit == key
                pygame.draw.rect(surface, SELECT if focused else (28, 31, 45),
                                 rect, border_radius=3)
                pygame.draw.rect(surface, MUTED, rect, 1, border_radius=3)
                shown = (self._height_buffer if focused
                         else f"{label} {value}")
                shown += "|" if focused else ""
                txt = self.tiny_font.render(
                    ellipsize(shown, self.tiny_font, rect.width - 8), True, TEXT)
                surface.blit(txt, (rect.x + 4, rect.y + 3))
                self._height_fields[key] = rect
            hint_y = fy + FIELD_H + 2
            hint = self.tiny_font.render(
                ellipsize("клик по полю — ввод, Enter — применить",
                          self.tiny_font, w), True, MUTED)
            surface.blit(hint, (x, hint_y))
            rects["field_hint"] = pygame.Rect(x, hint_y, w, h)
        fields_bottom = (rects["field_hint"].bottom
                         if "field_hint" in rects else chips_bottom)
        content_bottom = max(chips_bottom, fields_bottom)
        text_y = content_bottom + 3
        if self._prop_text:
            extra = self.tiny_font.render(
                ellipsize(self._prop_text, self.tiny_font, w), True, MUTED)
            extra_rect = pygame.Rect(x, text_y, w, h)
            surface.blit(extra, extra_rect)
            rects["extra"] = extra_rect
            text_y = extra_rect.bottom + 3
        if self.tool == "sector" and self.contour:
            txt = self.tiny_font.render(
                ellipsize("Enter — создать сектор", self.tiny_font, w),
                True, GREEN)
            contour_rect = pygame.Rect(x, text_y, w, h)
            surface.blit(txt, contour_rect)
            rects["contour"] = contour_rect
        self._prop_text_rects = rects

    def _build_flat_palette(self) -> list[tuple[str, pygame.Rect]]:
        x = self.panel.x + 6
        w = self.panel.width - 12
        self._flat_rects = {}
        self._flat_chips = {}
        y = self._context_y
        # chips for target ПОЛ/ПОТОЛОК
        keys = ("floor", "ceil")
        n = len(keys)
        cw = max(28, (w - (n - 1) * 4) // n)
        labels = {"floor": "ПОЛ", "ceil": "ПОТОЛОК"}
        for i, key in enumerate(keys):
            rect = pygame.Rect(x + i * (cw + 4), y, cw, 18)
            self._flat_chips[key] = rect
        y += 22
        items = []
        cw3 = (w - (len(FLAT_PALETTE) - 1) * 4) // len(FLAT_PALETTE) if FLAT_PALETTE else w
        for i, name in enumerate(FLAT_PALETTE):
            rect = pygame.Rect(x + i * (cw3 + 4), y, cw3, 18)
            self._flat_rects[name] = rect
            items.append((name, rect))
        self._flat_block_h = 22 + 18 + 4
        return items

    def _draw_palette(self, surface) -> None:
        x = self.panel.x + 6
        label_band, counter_band, counter = self._palette_header_bands()
        hdr = self.tiny_font.render(
            self._fit("ОБЪЕКТЫ — ВРАГИ / ПРЕДМЕТЫ/СПАВН ИГРОКА", label_band.width), True, ACCENT)
        surface.blit(hdr, label_band)
        page = self.tiny_font.render(counter, True, MUTED)
        surface.blit(page, (counter_band.x + counter_band.width - page.get_width(),
                            counter_band.y))
        for items in self._palette_items:
            for name, rect, ch in items:
                bg = SELECT if self.thing_type == name else (40, 44, 62)
                pygame.draw.rect(surface, bg, rect, border_radius=3)
                txt = self.tiny_font.render(
                    self._fit(f"{ch} {name}", rect.width - 4), True, TEXT)
                surface.blit(txt, (rect.x + 2, rect.y + 2))
        # base entities chips (player1 / exit)
        for name, (rect, col) in self._base_chips.items():
            bg = SELECT if self.thing_type == name else (40, 44, 62)
            pygame.draw.rect(surface, bg, rect, border_radius=3)
            txt = self.tiny_font.render(self._fit(name, rect.width - 8), True, col)
            surface.blit(txt, (rect.x + 4, rect.y + 2))
        # contextual block: wall textures for a two-sided line, else flats
        if not self._draw_tex_palette(surface, x):
            flat_items = self._build_flat_palette()
            flh = self.tiny_font.render("ФЛАТЫ (для сектора)", True, ACCENT)
            surface.blit(flh, (x, self._context_y - 16))
            # draw target chips
            labels = {"floor": "ПОЛ", "ceil": "ПОТОЛОК"}
            for key, rect in self._flat_chips.items():
                bg = SELECT if self._flat_target == key else (40, 44, 62)
                pygame.draw.rect(surface, bg, rect, border_radius=3)
                pygame.draw.rect(surface, MUTED, rect, 1, border_radius=3)
                txt = self.tiny_font.render(labels[key], True, TEXT)
                surface.blit(txt, (rect.x + 4, rect.y + 2))
            # draw flat samples
            for name, rect in flat_items:
                pygame.draw.rect(surface, (40, 44, 62), rect, border_radius=3)
                pygame.draw.rect(surface, MUTED, rect, 1, border_radius=3)
                txt = self.tiny_font.render(self._fit(name, rect.width - 4), True, TEXT)
                surface.blit(txt, (rect.x + 2, rect.y + 1))
        w = self.panel.width - 12
        h = self.tiny_font.get_height()
        hint_text = (f"1-{len(TOOL_NAMES)} — инструменты | G — сетка | F — кадр | "
                     "F5 — играть")
        hint = self.tiny_font.render(
            ellipsize(hint_text, self.tiny_font, w), True, MUTED)
        hint_rect = pygame.Rect(x, self._hint_y, w, h)
        surface.blit(hint, hint_rect)
        hint2 = self.tiny_font.render(
            ellipsize("CTRL+Z/Y отмена/повтор | ESC назад", self.tiny_font, w),
            True, MUTED)
        hint2_rect = pygame.Rect(x, hint_rect.bottom + 2, w, h)
        surface.blit(hint2, hint2_rect)
        self._hint_rects = {"tools": hint_rect, "undo": hint2_rect}

    def _tex_side_idx(self) -> int | None:
        """Sidedef index the texture palette currently writes to.

        One-sided walls are paintable too: they have exactly one side, and the
        renderer draws it from ``mid``. The old "not two-sided -> no palette"
        rule made solid walls (including the new thick ones) impossible to
        texture from the editor.
        """
        if (self.sel_line is None
                or not (0 <= self.sel_line < len(self.editor.lines))):
            return None
        ld = self.editor.lines[self.sel_line]
        if self.editor.line_two_sided(self.sel_line):
            return ld.back if self._tex_side == "back" else ld.front
        return ld.front if ld.front >= 0 else None

    def _draw_tex_palette(self, surface, x: int) -> bool:
        """Draw the wall texture palette for the selected linedef.

        A two-sided line exposes both sides and all three slots; a one-sided
        wall exposes only its front ``mid`` because that is all the renderer
        reads from it. The clickable rects are exactly the drawn ones.
        """
        side_idx = self._tex_side_idx()
        if side_idx is None:
            return False
        two = self.editor.line_two_sided(self.sel_line)
        sd = self.editor.sides[side_idx]
        label = ("ТЕКСТУРЫ СТЕН — сторона "
                 f"{'ЗАДНЯЯ' if self._tex_side == 'back' else 'ПЕРЕДНЯЯ'}"
                 if two else "ТЕКСТУРЫ СТЕН")
        lbl = self.tiny_font.render(label, True, ACCENT)
        surface.blit(lbl, (x, self._tex_label_y))
        for key, rect in self._tex_chips.items():
            on = ((self._tex_side == key if key in ("front", "back")
                   else self._tex_target == key) if two
                  else self._tex_target == key)
            pygame.draw.rect(surface, SELECT if on else (40, 44, 62),
                             rect, border_radius=3)
            txt = self.tiny_font.render(
                self._fit(TEX_CHIP_NAMES[key], rect.width - 6), True, TEXT)
            surface.blit(txt, (rect.x + 3, rect.y + 2))
        sel = getattr(sd, self._tex_target, "-") or "-"
        cur = self.tiny_font.render(self._fit(f"{self._tex_target}: {sel}",
                                              self.panel.width - 20), True, MUTED)
        surface.blit(cur, (x, self._tex_value_y))
        for name, rect in self._tex_rects.items():
            bg = SELECT if name == sel else (40, 44, 62)
            pygame.draw.rect(surface, bg, rect, border_radius=3)
            txt = self.tiny_font.render(
                self._fit(name, rect.width - 4), True, TEXT)
            surface.blit(txt, (rect.x + 2, rect.y + 1))
        return True

    def _assign_tex(self, name: str) -> None:
        side_idx = self._tex_side_idx()
        if side_idx is None:
            return
        if not self.editor.set_side_tex(side_idx, **{self._tex_target: name}):
            return
        if self.editor.line_two_sided(self.sel_line):
            where = ("задней" if self._tex_side == "back" else "передней")
            self.status = f"Текстура {self._tex_target} стороны {where}: {name}"
        else:
            self.status = f"Текстура {self._tex_target}: {name}"
        self._dirty()
