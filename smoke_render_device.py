"""Smoke tests for the CPU/GPU render-device setting."""
from __future__ import annotations

import os
import sys

os.environ.setdefault("SDL_VIDEODRIVER", "dummy")

import pygame

from client.renderer import Renderer
from client.settings import DEFAULTS, SPEC_BY_KEY, Settings, format_value
from engine import game_state as gs


def check(cond, msg):
    if not cond:
        raise AssertionError(msg)
    print(f"  {msg} OK")


def test_settings():
    print("settings render_device:")
    check(DEFAULTS["render_device"] == "CPU", "default is CPU")
    check(SPEC_BY_KEY["render_device"]["values"] == ["CPU", "GPU"], "two choices")
    s = Settings()
    check(format_value("render_device", s.get("render_device")).startswith("CPU"),
          "CPU label")
    s.adjust("render_device", 1)
    check(s.get("render_device") == "GPU", "arrow selects GPU")
    check(format_value("render_device", "GPU").startswith("GPU"), "GPU label")
    s.apply_runtime()
    check(gs.render_device == "gpu", "apply_runtime sets gs.render_device")
    s.adjust("render_device", -1)
    check(s.get("render_device") == "CPU", "arrow returns to CPU")
    s.apply_runtime()
    check(gs.render_device == "cpu", "apply_runtime restores cpu")


def test_renderer_modes():
    print("renderer CPU/GPU switching:")
    calls = []
    orig = Renderer._try_mode

    @staticmethod
    def recording(size, flags, vsync):
        calls.append((flags, vsync))
        return orig(size, flags, vsync)

    Renderer._try_mode = recording
    try:
        r = Renderer(size=(640, 480), device="cpu")
        check(r.device == "cpu" and not r.gpu_active, "CPU start is active cpu")
        check(calls and calls[-1][1] == 0 and not (calls[-1][0] & pygame.DOUBLEBUF),
              "CPU set_mode requests no vsync/doublebuf")

        resized = []
        r.on_resize = lambda size: resized.append(size)

        check(r.set_device("GPU") == "gpu" and r.gpu_active, "switch to GPU activates gpu")
        check(calls[-1][1] == 1, "GPU set_mode requests vsync=1")
        check(resized[-1] == r.screen.get_size(), "set_device publishes size")

        check(r.set_device("CPU") == "cpu" and not r.gpu_active, "switch back to CPU")
        check(calls[-1][1] == 0, "CPU set_mode requests vsync=0")

        # Repeating the same preference must not recreate the window.
        before = len(calls)
        check(r.set_device("CPU") == "cpu" and len(calls) == before,
              "same preference does not recreate window")

        # Resize preserves the chosen device.
        r.set_device("GPU")
        r.set_window_size((800, 600))
        check(r.gpu_active and r.screen.get_size() == (800, 600),
              "resize keeps active mode")
    finally:
        Renderer._try_mode = orig


def test_gpu_fallback():
    print("GPU driver fallback:")
    orig = Renderer._try_mode

    @staticmethod
    def no_gpu(size, flags, vsync):
        if vsync:
            raise pygame.error("no accelerated renderer")
        return orig(size, flags, vsync)

    Renderer._try_mode = no_gpu
    try:
        r = Renderer(size=(640, 480), device="gpu")
        check(r.device == "cpu" and not r.gpu_active, "GPU failure falls back to cpu")
        check(r.want_device == "gpu", "player's GPU choice is preserved")
        check(r.set_device("GPU") == "cpu", "re-applying same choice does not crash")
        r.present()
        r.present_display()
        check(True, "present works after fallback")
    finally:
        Renderer._try_mode = orig


def test_single_present_owner():
    print("single display owner:")
    src = open("client/client.py", encoding="utf-8").read()
    check("pygame.display.flip()" not in src,
          "no direct display.flip() in client/client.py")
    check(src.count("self.renderer.present_display()") >= 8,
          "client uses present_display()")


if __name__ == "__main__":
    test_settings()
    test_renderer_modes()
    test_gpu_fallback()
    test_single_present_owner()
    print("SMOKE RENDER DEVICE: OK")
