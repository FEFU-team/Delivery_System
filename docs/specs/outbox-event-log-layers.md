# Разделение outbox, журнала событий и Kafka по слоям

- Ответственный — программист 2 (Лёша, `fluoixcore`).
- Задача — [Issue #16](https://github.com/FEFU-team/Delivery_System/issues/16).
- Ветка — `feature/agent-2/outbox-event-log-layers` от `develop` (`d396458`). Целевая ветка PR — `develop`.
- Редакция 1. Ответы на вопросы 1–5 зафиксированы; перенос выполняется без изменения внешних контрактов.
- Согласование программиста 2 — ответы 1–5 зафиксированы по поручению Лёши (`fluoixcore`); финальную проверку PR и diff перед слиянием выполняет программист 2.
- Согласование стыков — требуется подтверждение от Родиона (`#17`) и Гордея (`#18`) по сохранению публичных функций и полей `event_log`.
- Согласование PM — не требуется: перенос выполняется строго по утверждённым в [задаче №15](entity-layers.md) правилам слоёв без изменения формата событий, схемы БД, API и поведения при сбоях.

## Цель

Привести код зоны 2 (`delivery/outbox.py` и `delivery/kafka_worker.py`) к целевой архитектуре «сущность → `models/`, `repositories/`, `services/`» из [руководства по архитектуре](../architecture.md), сохранив без изменений схему таблиц, формат событий версии 1, публичные импорты, команду запуска и поведение при сбоях.

## Границы и контракты

### Проверенное состояние ветки

- База: `develop` на `d396458` (содержит PR #13 с `kafka_worker.py`, PR #8 с `delivery/matching.py`, PR #14 с симулятором и PR #21 с правилами слоёв и `tools/check_layers.py`).
- Исходные модули зоны 2: `delivery/outbox.py` (`insert_outbox_event`) и `delivery/kafka_worker.py` (`publish_once`, `validate_event`, `handle_message`, `consume_forever`, `produce_forever`, `main`).
- Зависимые вызовы: `delivery/matching.py` импортирует `from delivery.outbox import insert_outbox_event`; `delivery/kafka_worker.py` лениво импортирует `from delivery.matching import match_one`.
- Миграции `0001_foundation` → `0002_outbox` → `0003_courier_matching` и таблицы PostgreSQL (`outbox`, `event_log`) в этой задаче не меняются.

### Целевая структура пакетов

Старый файл `delivery/outbox.py` удаляется (не допускается одновременное существование файла и пакета). Вместо него и логики внутри `kafka_worker.py` выделяются два пакета сущностей:

```text
delivery/
  kafka_worker.py                 # точка входа CLI, цикл poll/produce, клиент Kafka
  outbox/
    __init__.py                   # реэкспорт insert_outbox_event
    models/
      __init__.py
      event.py                    # структура исходящего события и конверта
    repositories/
      __init__.py
      postgres.py                 # SQL: INSERT в outbox, выборка по id, UPDATE published_at
    services/
      __init__.py
      outbox.py                   # insert_outbox_event (на cursor вызывающего кода)
      publisher.py                # publish_once (чтение -> отправка через переданный transport -> отметка ACK)
  event_log/
    __init__.py                   # публичный экспорт сервиса обработки сообщения
    models/
      __init__.py
      event.py                    # InvalidEvent, EVENT_FIELDS, TRIGGER_EVENTS, ENVELOPE_FIELDS, validate_event
    repositories/
      __init__.py
      postgres.py                 # SQL: INSERT INTO event_log ... ON CONFLICT (event_id) DO NOTHING
    services/
      __init__.py
      consumer.py                 # handle_message, вызов delivery.matching.match_one(zone_id)
```

В `tools/check_layers.py` в множество `REQUIRED` в этом же PR добавляются `"delivery.outbox"` и `"delivery.event_log"`.

### Распределение слоёв и границы зависимостей

1. **`models/` (`delivery.outbox.models`, `delivery.event_log.models`):**
   - Описывают структуры данных, допустимые типы/статусы событий и валидацию входящего JSON-сообщения (`validate_event`, `InvalidEvent`).
   - Не импортируют `repositories/`, `services/`, `psycopg2` и `confluent_kafka`.
2. **`repositories/` (`delivery.outbox.repositories`, `delivery.event_log.repositories`):**
   - Выполняют только SQL-операции через `psycopg2`: запись в `outbox`, выборку самой ранней неопубликованной строки `ORDER BY id LIMIT 1`, установку `published_at = clock_timestamp()` и идемпотентную вставку в `event_log` (`ON CONFLICT (event_id) DO NOTHING`).
   - Не принимают решений о бизнес-триггерах/повторах, не импортируют `services/` и не вызывают `commit()` внутри `insert_outbox_event`.
3. **`services/` (`delivery.outbox.services`, `delivery.event_log.services`):**
   - `insert_outbox_event(cursor, *, event_type, zone_id, payload, occurred_at, event_id=None)` делегирует вставку репозиторию `outbox` на переданном открытом `cursor` и возвращает `uuid.UUID`.
   - `publish_once` координирует чтение неотправленной записи, сборку конверта, доставку через переданный или созданный Kafka-транспорт, проверку ACK и фиксацию `published_at`.
   - `handle_message` валидирует сообщение через `delivery.event_log.models`, при `InvalidEvent` логирует причину (topic, partition, offset, `event_id` без полного payload) и подтверждает offset; для валидного события сначала завершает транзакцию записи в `event_log`, затем для триггеров (`order.created`, `order.delivered`, `shift.opened`, `order.cancelled` при `previous_status == "assigned"`) вызывает `delivery.matching.match_one(zone_id)` в цикле до `no_order`/`no_courier` и только после успеха подтверждает offset.
   - Не импортируют FastAPI и не содержат сырого SQL.
4. **Точка входа `delivery/kafka_worker.py`:**
   - Сохраняет запуск `python -m delivery.kafka_worker producer|consumer`, настройку `Producer`/`Consumer`, цикл опроса и `pause`/`seek`/`resume` при ошибках обработки.
   - Импортирует функции только из `services/` и `models/` (`delivery.outbox`, `delivery.event_log`), без прямых обращений к `repositories/`.
   - Сохраняет публичные имена в `delivery.kafka_worker` (`publish_once`, `handle_message`, `validate_event`, `InvalidEvent`, `produce_forever`, `consume_forever`, `main`) через реэкспорт из `services/` и `models/` для совместимости с существующими тестами.

### Сохраняемые публичные контракты и стыки

- `from delivery.outbox import insert_outbox_event` — прежняя сигнатура, работа поверх переданного `cursor` без внутреннего `commit()`, сериализация через `simplejson` (`use_decimal=True`), возврат `uuid.UUID` (стык с Родионом в `delivery/matching.py`).
- `from delivery.matching import match_one` — синхронный вызов `match_one(zone_id)` после закрытия транзакции `event_log`; `ZoneNotFound`, `MatchingRetryExhausted` и ошибки БД не превращаются в `no_courier`, не подтверждают offset и вызывают `seek` (стык с Родионом).
- Колонки `event_log` (`event_id`, `schema_version`, `event_type`, `zone_id`, `occurred_at`, `payload`, `received_at`) и формат событий версии 1 остаются без изменений (стык с Гордеем).

## Сценарии и проверки

1. **Архитектура и стиль:** `python tools/check_layers.py`, `ruff check .`, `ruff format --check .` и `pytest -q tests/test_layers.py` проходят без ошибок; `REQUIRED` включает `delivery.outbox` и `delivery.event_log`.
2. **Pre-commit хук:** проверка остановки коммита на неформатированном/staged файле и повторного коммита после ручного `git add`.
3. **Модульные проверки и отказы (`tests/test_kafka_worker.py`):**
   - успешная публикация и отметка `published_at` только после ACK Kafka;
   - недоступность/ошибка брокера оставляет `published_at = NULL`;
   - невалидная дата UTC или битое сообщение перед корректным сообщением: ошибка логируется с `event_id` (если извлечён) без payload, offset битого сообщения подтверждается, следующее сообщение обрабатывается;
   - ошибка `match_one` / БД не подтверждает offset, делает `seek` на текущий offset.
4. **Интеграция с PostgreSQL, Kafka и `match_one` (`tests/test_outbox.py`, `tests/test_kafka_integration.py`):**
   - `insert_outbox_event` пишет в транзакции вызывающего кода и откатывается при rollback или ошибке;
   - повтор одного `event_id` после сбоя между `event_log` и подбором, а также после назначения до подтверждения offset: в `event_log` одна запись и нет дублей назначений в `orders`/`outbox`;
   - совместный сценарий `outbox → Kafka → event_log → delivery.matching.match_one` на реальных PostgreSQL и Kafka из Compose (`EVT-01`–`EVT-07`).

## Решения для PM

Отдельное согласование PM не требуется: задача является внутренним переносом уже реализованного кода зоны 2 в утверждённую в [задаче №15](entity-layers.md) структуру пакетов `models/`, `repositories/`, `services/` с регистрацией в `tools/check_layers.py`. Схема БД, формат событий, триггеры подбора, правила повторов и публичные контракты не изменяются.

## Обязательные вопросы до реализации

1. **Основной сценарий:** Подтверждено — внешнее поведение не меняется: `insert_outbox_event` пишет в `outbox` в транзакции вызывающего кода, Producer публикует по `id` и ставит `published_at` после ACK Kafka, Consumer валидирует конверт v1, пишет `event_log`, вызывает `delivery.matching.match_one(zone_id)` в цикле; запуск остаётся `python -m delivery.kafka_worker producer|consumer`.
2. **Структура пакетов и совместимость:** Подтверждено — выделяются `delivery/outbox/` и `delivery/event_log/` (внутри каждой `models/`, `repositories/`, `services/` с `__init__.py`), старый `delivery/outbox.py` удаляется, оба пакета добавляются в `REQUIRED` в `tools/check_layers.py`, сохраняются реэкспорты `delivery.outbox.insert_outbox_event` и публичных функций в `delivery/kafka_worker.py`.
3. **Стыки с Родионом и Гордеем:** Подтверждено — формат событий, схема таблиц, `insert_outbox_event`, вызов `match_one(zone_id)` и поля `event_log` остаются без изменений; ссылки на подтверждения от Родиона и Гордея прикладываются до финального ревью PR.
4. **Границы транзакций и обработка ошибок:** Подтверждено — `repositories/` не делают самостоятельных бизнес-`commit()`, при недоступности Kafka `published_at` остаётся `NULL`, битое сообщение/дата в Consumer логируется без payload и пропускается с `commit` offset, а при ошибке БД или `match_one` (`MatchingRetryExhausted`, `ZoneNotFound`) offset не подтверждается и выполняется `seek` к текущему сообщению.
5. **Проверки:** Подтверждено — выполняются `python tools/check_layers.py`, `ruff check .`, `ruff format --check .`, весь `pytest` (включая интеграцию с PostgreSQL, Kafka и `delivery.matching.match_one`), а в PR фиксируются базовый SHA `d396458`, новый SHA и фактические выводы команд.

## Решения и согласования

- Программист 2 (Лёша): ответы 1–5 зафиксированы в спецификации; финальная проверка кода и подтверждение в открытом PR выполняются программистом 2.
- Программист 1 (Родион): ожидается подтверждение сохранения `delivery.outbox.insert_outbox_event` и вызова `delivery.matching.match_one(zone_id)`.
- Программист 3 (Гордей): ожидается подтверждение неизменности полей `event_log` и формата событий.
