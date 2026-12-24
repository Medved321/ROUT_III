# Tasks

- [x] 1. Добавить `render_device` в `client/settings.py`: default, SPEC, форматирование, `apply_runtime`.
- [x] 2. Реализовать CPU/GPU режим окна в `client/renderer.py`, убрать мёртвый вызов `_init_gpu_present()`, централизовать вывод через `present_display()`.
- [x] 3. Подключить режим к `GameClient` при старте и при сохранении настроек; добавить `render_device` в `engine/game_state.py`.
- [x] 4. Проверить запуск при `CPU` и `GPU`, переключение, откат при отказе драйвера и существующие smoke-тесты (`smoke_config`, `smoke_settings_refresh`, `smoke_resolution_controls`, `tools/check_engine_imports.py`).
- [x] 5. Добавить `smoke_render_device.py` на выбор/переключение/откат режима.
