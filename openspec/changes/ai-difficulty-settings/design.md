# Design

## 1. Настройки клиента

Три строки добавляются в `DEFAULTS` и `SPEC` (`client/settings.py`), экран
настроек (`client/settings_screen.py`) подхватывает их автоматически через
прокручиваемый список. Форматы: `1.0×` для множителей и `0 мс` для задержки —
короткие, укладываются в полосу значения при любом размере окна.

`Settings.apply_runtime()` остаётся локальным (как и для всех остальных
настроек): он не знает о сети. Отправку на сервер выполняет `GameClient`
через новый метод `NetworkClient.send_ai_settings(speed, accuracy, reaction_ms)`.

## 2. Протокол

Новый inner-тип `PacketType.AI_SETTINGS = 0x2A` в `shared/protocol.py`:

```
encode_ai_settings(speed, accuracy, reaction_ms) -> struct.pack("!ffH", ...)
decode_ai_settings(payload) -> (speed, accuracy, reaction_ms)
```

Тело 10 байт, отправляется в уже существующем конверте `RELIABLE_DATA`
(повторная доставка идемпотентна — это установка значений, не инкремент).
Форматы существующих пакетов не меняются, поэтому `PROTOCOL_VERSION = 16`
сохраняется (как при добавлении `SPAWN_BOT = 0x29`). `SPEC.md` дополняется
строкой `0x2A` в таблице inner-типов.

`AI_SETTINGS` вносится в `server/network.py:RELIABLE_INNER`, получает слот
`on_ai_settings` и ветку `_dispatch_inner` (без `_with_session`: настройка
применяется к серверу, а не к конкретному сеансу; `_with_session` всё равно
проверяет, что пакет пришёл от зарегистрированного сеанса, и не принимает
пакеты от посторонних адресов).

## 3. Сервер

`GameServer` хранит `self.ai_settings = {'speed': 1.0, 'accuracy': 1.0,
'reaction_ms': 0}` и метод `apply_ai_settings(speed, accuracy, reaction_ms)`:

- проверяет `math.isfinite` и зажимает скорость/меткость в `[0.5, 2.0]`,
  задержку — в `[0, 1000]` мс; при некорректных данных пакет игнорируется;
- обновляет `self.lobby.ai_settings` (наследуют новые партии);
- вызывает `party.world.set_ai_settings(...)` для всех активных партий.

`Lobby.create_party` передаёт `ai_settings` в `Party`, та — в `GameWorld`.
`GameWorld.__init__` принимает `ai_settings=None` и через `set_ai_settings`
вычисляет `self.ai_speed`, `self.ai_accuracy`,
`self.ai_reaction_ticks = ms_to_ticks(reaction_ms, self.tick_rate)`.

## 4. Применение в ИИ

Нулевые/единичные значения по умолчанию не меняют ни одной существующей
формулы:

- **Скорость**: боты — `MOVE_SPEED_PX * self.tick_interval * self.ai_speed`
  (`_update_bots`), монстры — `en['spd'] * self.ai_speed` (`_update_enemies`).
  `ENEMY_DB` и снимок не переписываются.
- **Меткость**: боты — шаг доворота `0.18 * self.ai_accuracy` (с потолком
  `0.9` рад/тик), порог выстрела `0.18 / self.ai_accuracy`, порог дэша
  `0.35 / self.ai_accuracy`; монстры — конус
  `rdb.get('cone', 0.06) / self.ai_accuracy` в `_fire_enemy_proj`.
- **Задержка реакции**: у каждого бота в `ai` и у каждого монстра в `en`
  хранятся `target_key` и `react_left`. При смене ключа цели (включая
  появление/исчезновение цели) `react_left` взводится на
  `self.ai_reaction_ticks`. Пока `react_left > 0`, сущность не движется к
  цели, не доворачивается и не атакует (сепарация и тревога соседей
  продолжают работать). При `ai_reaction_ticks == 0` состояние не влияет на
  поведение.

## 5. Проверки

`smoke_ai_settings.py`: Round-trip `encode/decode`, клиентская отправка на
подключении/входе/выходе из настроек, серверное применение к текущей и новой
партии, отказ от некорректных значений, влияние скорости/меткости/задержки
на `_update_bots` и `_update_enemies`, нейтральность значений по умолчанию.
Существующие `smoke_combat.py`, `smoke_enemy_attacks.py`,
`smoke_config.py`, `smoke_settings_refresh.py`, `smoke_menu_layout.py`,
`smoke_ui.py`, `smoke_reliability.py` обязаны оставаться зелёными.
