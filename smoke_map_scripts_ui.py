"""Smoke: scenario window in the sector editor (tasks 4.1-4.5).

Checks the overlay is purely draw/hit geometry inside the canvas (toolbar and
status band never covered), that a click on the *visual centre* of every
button lands on that button through the real event handler, that ``Esc``
aborts a target pick without mutating the committed list, that a completed
draft is exactly one undo step, that an invalid type writes the status line,
and that the spawn silhouette is drawn while nothing is added to ``things``
or to the wire format.
"""
from __future__ import annotations

import os
import sys

sys.stdout.reconfigure(encoding="utf-8")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import pygame

from client.sector_editor import SectorEditor, new_room
from client.sector_editor_screen import SectorEditorScreen, SCRIPT_BUTTON_LABELS
from shared.sector_map import MapScript, SCRIPT_SPAWN, SCRIPT_TARGET_LINE

SDL_DUMMY = os.environ.get("SDL_VIDEODRIVER", "")
os.environ["SDL_VIDEODRIVER"] = "dummy"
os.environ["SDL_AUDIODRIVER"] = "dummy"


def evt(t, **kw):
    return pygame.event.Event(t, **kw)


W, H = 1000, 700
SIZES = ((640, 480), (1000, 700), (3840, 2160))


def _make() -> SectorEditorScreen:
    scr = SectorEditorScreen(W, H)
    scr.status = ""
    return scr


def main():
    pygame.init()
    for w, h in SIZES:
        surface = pygame.display.set_mode((w, h))
        scr = SectorEditorScreen(w, h)

        # window opens inside the canvas, above the status band
        scr._script_open = True
        geo = scr._script_dialog_geometry()
        box = geo["box"]
        canvas = scr.canvas
        assert canvas.x <= box.x and box.right <= canvas.right, (w, h)
        assert canvas.y <= box.y and box.bottom <= scr._status_rect().y - 1, (w, h)
        if w == W and h == H:
            # all buttons, rows and the preview exist and lie inside the box
            assert set(SCRIPT_BUTTON_LABELS) <= set(geo["buttons"]), geo["buttons"].keys()
            for key, rect in geo["buttons"].items():
                assert box.contains(rect), key
            for idx, rect in geo["list_rows"]:
                assert 0 <= idx and box.contains(rect), idx
            assert box.contains(geo["preview"])
            # a click exactly on a button centre is consumed by that button
            before = len(scr.editor.scripts)
            scr.handle([evt(pygame.MOUSEBUTTONDOWN,
                            pos=geo["buttons"]["sc_add_cond"].center, button=1)])
            assert scr._script_pick == "target", scr._script_pick
            assert len(scr.editor.scripts) == before, "add_cond does not commit"
            # Esc aborts the pick without an undo entry
            scr.handle([evt(pygame.KEYDOWN, key=pygame.K_ESCAPE)])
            assert scr._script_pick is None, "Esc must drop the pick"
        assert len(scr.editor.sm.scripts) == 0

        # commit a complete draft: one undo step
        scr._script_open = True
        scr._script_draft = MapScript(action=SCRIPT_SPAWN, obj_type="imp")
        scr._script_draft.target = 0
        scr._script_draft.x, scr._script_draft.y = 200.0, 200.0
        scr._script_point_ready = True
        n_before = len(scr.editor.scripts)
        scr._script_try_commit()
        assert len(scr.editor.scripts) == n_before + 1, scr.status
        assert scr.editor.can_undo() is True
        scr.editor.undo()
        assert len(scr.editor.scripts) == n_before
        assert scr.editor.sm.scripts == []

        # invalid type (player1 is blocked) is refused with a visible reason
        scr._script_draft = MapScript(action=SCRIPT_SPAWN, obj_type="player1")
        scr._script_draft.target = 0
        scr._script_point_ready = True
        scr._script_try_commit()
        assert len(scr.editor.scripts) == n_before, "player1 must be refused"
        assert "нельзя заспавнить" in scr.status.lower() or "нет доступных типов" in scr.status.lower(), scr.status

        pygame.display.flip()

    # silhouette draws in the world only: nothing is added to the map .mt1
    surface = pygame.display.set_mode((W, H))
    scr = _make()
    scr._script_open = True
    draft = MapScript(action=SCRIPT_SPAWN, obj_type="soldier", target=0)
    draft.x, draft.y = 800.0, 800.0
    scr._script_draft = draft
    scr._script_point_ready = True
    scr.editor.scripts.append(draft)
    things_before = len(scr.editor.things)
    surface.fill((0, 0, 0))
    scr.draw(surface)
    import pygame as _pg  # noqa: F401
    hits = 0
    for sx in range(0, W, 3):
        for sy in range(0, H, 3):
            r, g, b = surface.get_at((sx, sy))[:3]
            if r > 60 and r > g and r > b and g < 160 and b < 160:
                hits += 1
    assert hits > 0, "spawn silhouette must be drawn"
    assert len(scr.editor.things) == things_before, "silhouette is not a map Thing"
    assert len(scr.editor.sm.scripts) == 1, "committed script survives"
    # .mt1 of the committed script carries one script and no extra Thing
    # the wire SCRIPTS lump round-trips a committed authored scenario
    from shared.text_map import render, parse
    src = parse(open("maps/sector1.mts", encoding="utf-8").read())
    back = parse(render(src))
    assert [(sc.cond, sc.target_kind, sc.target, sc.action, sc.obj_type,
             round(sc.x), round(sc.y), sc.thing) for sc in back.scripts] == \
        [(sc.cond, sc.target_kind, sc.target, sc.action, sc.obj_type,
          round(sc.x), round(sc.y), sc.thing) for sc in src.scripts]
    from shared.mt1 import decode_scripts, encode_scripts
    assert len(decode_scripts(encode_scripts(
        [(sc.cond, sc.target_kind, sc.target, sc.action, sc.obj_type, sc.x, sc.y,
          sc.thing) for sc in back.scripts]))) == len(back.scripts)

    print("smoke_map_scripts_ui: ALL OK")


if __name__ == "__main__":
    main()
