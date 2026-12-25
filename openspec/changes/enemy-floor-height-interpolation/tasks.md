# Tasks

- [x] 1. Перенести `z` в `_blend_state` / `_blend_bullets` через `_blend_z`; отсутствующий `z` оставлять `None`.
- [x] 2. Убрать дефолт `0.0` для `z` в `client/bridge.py` и `engine/rendering.py`, чтобы отсутствие опоры означало пол сектора.
- [x] 3. Обновить устаревший комментарий в `server/game_world.py` про «нет вертикали в записи врага».
- [x] 4. Добавить `smoke_enemy_floor_height.py`: wire → интерполяция → bridge → проекция → `draw_enemy_sprite`.
- [x] 5. Прогнать `smoke_enemy_floor_height.py`, `smoke_perf.py`, `smoke_platform_render.py`, `smoke_sector_render.py`, `smoke_config.py`, `tools/check_engine_imports.py`.
