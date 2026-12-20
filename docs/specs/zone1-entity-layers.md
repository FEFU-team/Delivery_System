# Зона 1 · Перенос справочников и подбора курьера в пакеты по слоям

- Ответственный программист: Родион (зона 1, [issue #17](https://github.com/FEFU-team/Delivery_System/issues/17))
- Ветка: `feature/agent-1/entity-layers` (от `develop` `d396458`); целевая ветка PR — `develop`
- Согласование программиста — подтверждено 18 декабря 2026 года (Родион утвердил текущую редакцию спецификации в рабочем чате задачи)
- Согласование программиста 2 (Лёша, зона 2, [issue #16](https://github.com/FEFU-team/Delivery_System/issues/16)) — подтверждено 18 декабря 2026 года ([PR #22](https://github.com/FEFU-team/Delivery_System/pull/22))
- Согласование программиста 3 (Гордей, зона 3) — ожидается (сверка HTTP-контракта будущей задачи `orders-shifts-api`; не блокирует перенос существующих справочников и подбора)
- Согласование PM — не требуется: перенос выполняется строго в рамках уже согласованных решений 1–3 по [issue #15](https://github.com/FEFU-team/Delivery_System/issues/15) ([`docs/specs/entity-layers.md`](entity-layers.md#решения-и-согласования), коммит `8839bd1`), без изменения внешнего API, схемы БД, формата событий и бизнес-логики ([AGENTS.md](../../AGENTS.md#что-согласовать-с-владиславом))

## Цель

Разложить существующий код зоны 1 (`delivery/api.py` и `delivery/matching.py`) по единой архитектуре «сущность → `models/`, `repositories/`, `services/`» из [`docs/architecture.md`](../architecture.md):

1. Выделить пакеты `delivery/clients/`, `delivery/couriers/`, `delivery/zones/` с тремя слоями и убрать SQL и управление транзакциями из `delivery/api.py`.
2. Заменить модуль `delivery/matching.py` пакетом `delivery/matching/` с тремя слоями, сохранив публичные импорты (`delivery.matching.match_one` и модели/исключения) и транзакционную семантику.
3. Зарегистрировать все четыре новых пакета в `REQUIRED` файла `tools/check_layers.py`.
4. Уточнить спецификацию [`docs/specs/orders-shifts-api.md`](orders-shifts-api.md) для будущих пакетов `delivery/orders/` и `delivery/shifts/` без отдельных папок `schemas/` и `routers/`.
5. Подтвердить сохранение поведения на unit- и интеграционных тестах PostgreSQL (включая сопоставление Python-правил выбора с SQL на одинаковых данных) и проверкой запуска `delivery.api:app`.

## Ответы ответственного программиста на обязательные вопросы

Родион подтвердил ответы 18 декабря 2026 года в обсуждении задачи:

1. **Основной сценарий и структура пакетов:** создаются пакеты `delivery/clients/`, `delivery/couriers/`, `delivery/zones/`, `delivery/matching/` (в каждом `models/`, `repositories/`, `services/` с `__init__.py`), все четыре регистрируются в `REQUIRED` в `tools/check_layers.py`; общий CRUD-SQL справочников выносится в закрытый вспомогательный модуль `delivery/_catalog.py` со списком разрешённых таблиц `{"clients", "couriers", "zones"}` без дублирования запросов в трёх репозиториях.
2. **Границы задачи и `orders-shifts-api.md`:** маршруты, ответы и коды ошибок `/clients`, `/couriers`, `/zones` и правила `match_one` сохраняются без изменений; новые маршруты заказов/смен и миграции БД не добавляются; уточнение `docs/specs/orders-shifts-api.md` выполняется в этой же ветке.
3. **Публичные импорты и стыки:** сохраняются публичные реэкспорты `delivery.matching` (с реэкспортом `match_one` из `.services`, а не `.repositories`, для прохождения `check_layers.py`); стык с зоной 2 согласован с Лёшей (PR #22); запрос на сверку HTTP-контракта `orders-shifts-api` направлен Гордею.
4. **Ошибки, повторы и гонки:** сервисы справочников не импортируют FastAPI и бросают доменные исключения (`CatalogEntryNotFound`, `CatalogEntryInUse`), которые `delivery/api.py` переводит в `404 "Запись не найдена"` и `409 "Запись используется"`; ошибка `insert_outbox_event` откатывает транзакцию `match_one` целиком; при `UniqueViolation` на `one_active_order_per_courier` или устаревании кандидата выполняются повторы до `MAX_ATTEMPTS = 3`, затем `MatchingRetryExhausted`.
5. **Проверки и тесты:** `ruff check`, `ruff format --check`, `python tools/check_layers.py`, `pytest` (`test_layers.py`, `test_matching_unit.py`, `test_foundation.py`, `test_matching_postgres.py`), дополнительный тест сопоставления Python-правил `select_next_order` / `select_best_courier` с результатом SQL на одинаковых данных в PostgreSQL, проверка запуска `uvicorn delivery.api:app`.

## Границы и контракты

### Входит в задачу

- Перенос справочников из `delivery/api.py` в пакеты `delivery/clients/`, `delivery/couriers/`, `delivery/zones/`.
- Общий внутренний модуль `delivery/_catalog.py` для безопасного переиспользования CRUD-SQL справочников по закрытому списку таблиц `ALLOWED_TABLES = frozenset({"clients", "couriers", "zones"})` и общих доменных исключений справочников (имя начинается с `_`, поэтому `tools/check_layers.py` не считает его пакетом сущности).
- Очистка `delivery/api.py`: только объявление `app = FastAPI(title="Система доставки")`, маршруты `/clients`, `/couriers`, `/zones`, вызов сервисов и преобразование доменных ошибок в `HTTPException`.
- Замена файла `delivery/matching.py` пакетом `delivery/matching/` (исходный `delivery/matching.py` удаляется, рядом не остаётся одноимённого файла).
- Регистрация `{"delivery.clients", "delivery.couriers", "delivery.zones", "delivery.matching"}` в `REQUIRED` в `tools/check_layers.py`.
- Обновление `docs/specs/orders-shifts-api.md` под структуру `delivery/orders/` и `delivery/shifts/` без `schemas/` и `routers/`.
- Актуализация точек `monkeypatch` в `tests/test_matching_postgres.py` (на модули `delivery.matching.services.matching` и `delivery.matching.repositories.postgres`) и добавление интеграционного теста сопоставления Python-правил выбора с SQL.

### Не входит в задачу

- Реализация новых маршрутов `/orders` и `/shifts` и миграций БД из `orders-shifts-api.md` (отдельная задача).
- Изменения в зоне 2 (`delivery/outbox*`, `delivery/event_log*`, `delivery/kafka_worker.py`) и зоне 3 (`simulator/`, `analytics/`).
- Изменения схемы БД, миграций Alembic, формата событий `outbox` и внешних HTTP-контрактов.

### Целевая структура файлов зоны 1

```text
delivery/
  __init__.py
  _catalog.py                  # Общие модели/исключения и параметризованный SQL справочников (закрытый allowlist таблиц)
  api.py                       # FastAPI app, маршруты /clients, /couriers, /zones, маппинг ошибок (без SQL и транзакций)
  db.py                        # connect()
  clients/
    __init__.py
    models/
      __init__.py
      client.py                # ClientInput (NameInput), Client (Entry)
    repositories/
      __init__.py
      postgres.py              # CRUD SQL через allowlist table="clients"
    services/
      __init__.py
      catalog.py               # Управление транзакцией и доменные ошибки NotFound / InUse
  couriers/
    __init__.py
    models/
      __init__.py
      courier.py               # CourierInput, Courier
    repositories/
      __init__.py
      postgres.py              # CRUD SQL через allowlist table="couriers"
    services/
      __init__.py
      catalog.py
  zones/
    __init__.py
    models/
      __init__.py
      zone.py                  # ZoneInput, Zone
    repositories/
      __init__.py
      postgres.py              # CRUD SQL через allowlist table="zones"
    services/
      __init__.py
      catalog.py
  matching/
    __init__.py                # Публичный API: match_one (из .services), модели, исключения, правила выбора, константы
    models/
      __init__.py
      matching.py              # MatchResult, OrderCandidate, CourierCandidate, ZoneNotFound, MatchingRetryExhausted
    repositories/
      __init__.py
      postgres.py              # SQL-запросы и блокировки: зона -> смена -> заказ, обновление заказа, clock_timestamp()
    services/
      __init__.py
      selection.py             # Чистые правила: select_next_order, courier_idle_since, select_best_courier
      matching.py              # match_one, _try_match_once, _validate_zone_id, транзакции, повторы, вызов insert_outbox_event
```

### Контракты и стыки с соседними зонами

1. **Точка входа HTTP (`delivery.api:app`):**
   - `POST /{catalog}` → `201` (`{"id": int, "name": str}`), пустое/пробельное имя → `422`.
   - `GET /{catalog}` → `200` (`list[{"id": int, "name": str}]`, сортировка по `id`).
   - `GET /{catalog}/{id}` → `200` или `404 "Запись не найдена"`.
   - `PATCH /{catalog}/{id}` → `200` или `404` / `422`.
   - `DELETE /{catalog}/{id}` → `204`, при отсутствии → `404`, при `ForeignKeyViolation` → `409 "Запись используется"`.
   - Затрагивает: `tests/test_foundation.py`, `Dockerfile`, `README.md`, CI smoke-check (`GET /openapi.json`, `GET /clients`).
2. **Стык с зоной 2 (`delivery.matching` ↔ `delivery.outbox`, `delivery.kafka_worker`):**
   - `delivery.matching.match_one(zone_id: int) -> MatchResult` реэкспортируется в `delivery/matching/__init__.py` напрямую из `delivery.matching.services.matching` (без реэкспорта репозиториев).
   - Статусы `MatchResult.status`: `"assigned"`, `"no_order"`, `"no_courier"`. Исключения: `ValueError` (невалидный `zone_id`), `ZoneNotFound`, `MatchingRetryExhausted`.
   - Запись события `order.assigned` выполняется внутри транзакции `match_one` через `delivery.outbox.insert_outbox_event(cursor, event_type="order.assigned", zone_id=zone_id, payload=..., occurred_at=occurred_at)` без внутреннего `commit()`.
   - Протокол блокировок сохраняется: `SET LOCAL lock_timeout = '2s'`, `SET LOCAL statement_timeout = '5s'`, `zones (FOR NO KEY UPDATE) → shifts (FOR UPDATE) → orders (FOR UPDATE)`.
3. **Схема БД:**
   - Не изменяется. Используются существующие таблицы `clients`, `couriers`, `zones`, `shifts`, `orders`, `outbox` (миграции `0001_foundation` → `0002_outbox` → `0003_courier_matching`).
   - Затронутое чтение/запись: CRUD в `clients`/`couriers`/`zones`; блокировки и `UPDATE orders` + `INSERT outbox` в `delivery/matching/repositories/postgres.py` и `delivery/matching/services/matching.py`.

## Сценарии и проверки

Перед началом переноса зафиксировать базовый прогон на ревизии `d396458` (`develop`), после переноса повторить те же команды и сравнить результаты:

1. **Архитектура и стиль:**
   - `ruff check .`
   - `ruff format --check .`
   - `python tools/check_layers.py` (4 зарегистрированных пакета сущностей зоны 1, 0 нарушений)
   - `pytest -q tests/test_layers.py`
2. **Unit-тесты подбора:**
   - `pytest -q tests/test_matching_unit.py` (FIFO, tie-breaker по ID, `courier_idle_since`, сброс простоя новой сменой, валидация `zone_id`).
3. **Интеграционные тесты на PostgreSQL (`TEST_DATABASE_URL`):**
   - `pytest -q tests/test_foundation.py` (миграции, CRUD `/clients`, `/couriers`, `/zones`, `422`/`404`, `409` при удалении используемой записи справочника, перезапуск `TestClient`).
   - `pytest -q tests/test_matching_postgres.py`:
     - одинаковое время создания заказов (побеждает меньший ID);
     - отсутствие подходящего курьера (`no_courier`, заказ остаётся `created`);
     - гонка двух конкурентных назначений при одном курьере (ровно одно назначение и одно событие в `outbox`);
     - откат при отказе записи в `outbox` (заказ остаётся `created`, в `outbox` 0 записей);
     - **новый тест паритета Python vs SQL**: на одном и том же наборе заказов и смен (разные зоны, статусы, равный `created_at`, занятый курьер, закрытая смена, освобождённый курьер с `last_released_at` и равный простой) результат `select_next_order` / `select_best_courier` совпадает с выбором SQL-запросов репозитория.
4. **Проверка запуска приложения:**
   - Запуск `uvicorn delivery.api:app` и проверка `GET /docs`, `GET /clients`, `GET /couriers`, `GET /zones`.

## Решения для PM

Отдельное согласование PM не требуется: задача является внутренним рефакторингом зоны 1 в рамках уже утверждённых решений 1–3 по [issue #15](https://github.com/FEFU-team/Delivery_System/issues/15) (`docs/specs/entity-layers.md`, коммит `8839bd1`). Внешний API, формат событий Kafka, схема таблиц и бизнес-логика не меняются.

## Решения и согласования

| Участник | Что согласовано | Статус / ссылка |
|---|---|---|
| Родион (программист 1) | Ответы на 5 вопросов и текущая редакция спецификации переноса зоны 1 | Подтверждено 18.12.2026 в рабочем чате задачи |
| Лёша (программист 2) | Сохранение `delivery.matching.match_one`, `MatchResult`, `ZoneNotFound`, `MatchingRetryExhausted` (реэкспорт из `.services`), вызов `delivery.outbox.insert_outbox_event` на переданном `cursor`, неизменность формата `order.assigned` | Подтверждено 18.12.2026 ([PR #22](https://github.com/FEFU-team/Delivery_System/pull/22)) |
| Гордей (программист 3) | Сверка HTTP-контракта будущей задачи `orders-shifts-api` (`GET /orders`, `GET /orders/{id}`, `pickup`/`deliver`, `409`) | Запрос направлен 18.12.2026; ответ ожидается |
| Владислав Колмогорцев (PM) | Архитектурные решения 1–3 по `#15` | Согласовано в [`entity-layers.md`](entity-layers.md#решения-и-согласования) (коммит `8839bd1`); дополнительное согласование для `#17` не требуется |
