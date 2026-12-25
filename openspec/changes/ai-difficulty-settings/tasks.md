# Tasks

- [x] 1. Добавить `ai_speed`, `ai_accuracy`, `ai_reaction` в `DEFAULTS`, `SPEC` и `format_value` (`client/settings.py`).
- [x] 2. Добавить `PacketType.AI_SETTINGS = 0x2A`, `encode_ai_settings`/`decode_ai_settings` в `shared/protocol.py` и строку в `SPEC.md`.
- [x] 3. Подключить `send_ai_settings()` в `client/network_client.py` и отправку из `client/client.py` при подключении, входе в партию и выходе из настроек.
- [x] 4. Добавить `AI_SETTINGS` в `RELIABLE_INNER`, callback и диспетчер `server/network.py`, обработчик `GameServer.apply_ai_settings` и передачу настроек в `Lobby`/`Party`/`GameWorld`.
- [x] 5. Применить `ai_speed`, `ai_accuracy`, `ai_reaction` в `_update_bots`, `_update_enemies` и `_fire_enemy_proj` (`server/game_world.py`), сохранив нейтральность значений по умолчанию.
- [x] 6. Добавить `smoke_ai_settings.py` и прогнать регрессии (`smoke_config`, `smoke_settings_refresh`, `smoke_menu_layout`, `smoke_ui`, `smoke_reliability`, `smoke_combat`, `smoke_enemy_attacks`, `tools/check_engine_imports.py`).
