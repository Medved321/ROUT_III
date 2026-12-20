# Tasks — graphics-fog-and-crosshair

## 1. Настройки тумана

- [x] 1.1 Добавить `fog_enabled=True` и `fog_density=90` в `DEFAULTS` и `SPEC`
      (`client/settings.py`).
- [x] 1.2 Применять оба значения в `Settings.apply_runtime()`.
- [x] 1.3 Удалить принудительное `gs.fog_enabled = False` из `RenderBridge`.

## 2. Глубина и прицел

- [x] 2.1 Добавить множитель `5/7` для `side == 1` в обычном и аварийном
      пути отрисовки стен тайлового DDA (`engine/rendering.py`).
- [x] 2.2 Рисовать прицел контуром по тому же набору отрезков, с толщинами,
      вычисленными через `ui_px`.

## 3. Проверка

- [x] 3.1 `smoke_dda_wall_texture.py` — привязка текселя не сломана затенением.
- [x] 3.2 `smoke_framebuffer_tile.py`, `smoke_viewport.py`,
      `smoke_effect_surfaces.py`.
- [x] 3.3 Визуальная проверка тумана и прицела в 640×480 и 4K.
