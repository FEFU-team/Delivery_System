# Зона 1 · Контроль ожидания курьера (SLA) и автоотмена просроченных заказов

- Ответственный программист: Родион (`@ForesterNo1`, зона 1, [issue #36](https://github.com/FEFU-team/Delivery_System/issues/36))
- Ветка: `feature/agent-1/order-sla-timeout` (создана от `develop` `c53e301`); целевая ветка PR — `develop` (реализация поверх API заказов [#33](https://github.com/FEFU-team/Delivery_System/issues/33) / [PR #43](https://github.com/FEFU-team/Delivery_System/pull/43) и контракта виртуальных часов [#42](https://github.com/FEFU-team/Delivery_System/issues/42))
- Согласование программиста — подтверждено 29 декабря 2026 года ([комментарий в #36](https://github.com/FEFU-team/Delivery_System/issues/36#issuecomment-8174247423))
- Согласование смежных зон:
  - Лёша (`@fluoixcore`, зона 2, [#38](https://github.com/FEFU-team/Delivery_System/issues/38)) — поля события `order.sla_breached`, совместимость `order.cancelled` (`reason = "waiting_timeout"`), отсутствие триггера подбора для обоих событий и добавление `sla_worker` в Compose при необходимости
  - Гордей (`@Gordeytt`, зона 3, [#40](https://github.com/FEFU-team/Delivery_System/issues/40)) — поля `order.sla_breached` и `waiting_timeout` для аналитики ожидания и отказов в ClickHouse
- Согласование PM — требуется по условию [#36](https://github.com/FEFU-team/Delivery_System/issues/36) (значения порогов, правило на границе и стык с виртуальными часами [#42](https://github.com/FEFU-team/Delivery_System/issues/42)) и [AGENTS.md](../../AGENTS.md#что-согласовать-с-владиславом)

## Цель

Добавить для заказов из [#33](https://github.com/FEFU-team/Delivery_System/issues/33) контроль времени ожидания назначения курьера по общим виртуальным часам [#42](https://github.com/FEFU-team/Delivery_System/issues/42):
- по первому порогу — однократно фиксировать нарушение SLA событием `order.sla_breached`;
- по второму порогу — автоматически отменять неназначенный заказ (`cancelled`, причина `waiting_timeout`) с записью истории статусов и `order.cancelled` в `outbox`;
- гарантировать отсутствие дублей при повторах/перезапуске, корректную конкурентность с `match_one` и сохранение FIFO.

Принцип реализации — минимальный объём изменений (~350–450 строк вместе с миграцией и тестами), без новых пакетов сущностей.

## Ответы на обязательные вопросы

Ответы получены от Родиона (`@ForesterNo1`) 29 декабря 2026 года:

1. **Пороги, граница и перескок:** настраиваемые env-переменные `ORDER_SLA_WARNING_SECONDS` (по умолчанию `900` сек = 15 мин) и `ORDER_WAITING_TIMEOUT_SECONDS` (по умолчанию `1800` сек = 30 мин), `0 < warn < timeout`. Граница включительная (`elapsed >= threshold`). При перескоке сразу за второй порог (Вариант A) в одной транзакции сначала фиксируется `sla_breached_at` + `order.sla_breached` (если ещё не фиксировалось), затем выполняется автоотмена `cancelled` + `order.cancelled`.
2. **Структура и точка запуска:** сервис `delivery/orders/services/sla.py` + SQL-функции в `delivery/orders/repositories/postgres.py` (без нового пакета в `tools/check_layers.py`); фоновый запуск — тонкий модуль `delivery/sla_worker.py` (`python -m delivery.sla_worker`) с интервалом `SLA_POLL_INTERVAL_SECONDS` (по умолчанию `5` сек реального времени).
3. **Хранение факта SLA в БД:** nullable-колонка `orders.sla_breached_at timestamptz` с `CHECK (sla_breached_at IS NULL OR sla_breached_at >= created_at)` и частичный индекс `orders_waiting_sla ON orders (created_at, id) WHERE status = 'created'`.
4. **События `outbox`:** `order.sla_breached` (`order_id`, `client_id`, `status`, `threshold_seconds`, `elapsed_seconds`) и `order.cancelled` в существующем формате `#33` (`courier_id = None`, `shift_id = None`, `reason = "waiting_timeout"`). Оба не запускают подбор. Валидатор Зоны 2 (`delivery/event_log/`) в `#36` не изменяется.
5. **Блокировки и виртуальные часы `#42`:** строгий порядок блокировок `зона (FOR NO KEY UPDATE) → заказ (FOR UPDATE)` с перечитыванием `status == 'created'`. Сервис принимает источник времени `clock: Callable[[], datetime]` (или явный `now`), подключаемый к общим часам `#42`.
6. **Проверки и ветка:** 6 групп автотестов (`SLA-01`–`SLA-06`) на PostgreSQL 17; ветка `feature/agent-1/order-sla-timeout`.

## Границы и контракты

### Настройки и правило расчёта ожидания

| Переменная | По умолчанию | Валидация | Назначение |
|---|---|---|---|
| `ORDER_SLA_WARNING_SECONDS` | `900` | `> 0`, `< ORDER_WAITING_TIMEOUT_SECONDS` | Порог 1: фиксация `order.sla_breached` |
| `ORDER_WAITING_TIMEOUT_SECONDS` | `1800` | `> ORDER_SLA_WARNING_SECONDS` | Порог 2: автоотмена с `waiting_timeout` |
| `SLA_POLL_INTERVAL_SECONDS` | `5` | `> 0` (реальное время) | Пауза между проходами `delivery/sla_worker.py` |

Для заказа в статусе `created` вычисляется `elapsed = now - order.created_at` (в секундах по UTC-отметке `now` из общих часов `#42`):
- `elapsed < warn` → никаких действий;
- `warn <= elapsed < timeout` и `sla_breached_at IS NULL` → в одной транзакции выставляется `orders.sla_breached_at = now`, `orders.updated_at = now` и вставляется `order.sla_breached` в `outbox` (статус остаётся `created`, запись в `order_status_history` не добавляется, т.к. статус не менялся);
- `elapsed >= timeout` → в одной транзакции:
  1. если `sla_breached_at IS NULL`, выставляется `sla_breached_at = now` и вставляется `order.sla_breached` в `outbox` (Вариант A);
  2. `orders.status` переводится в `'cancelled'`, `orders.updated_at = now`;
  3. пишется запись в `order_status_history` (`previous_status = 'created'`, `new_status = 'cancelled'`, `courier_id = None`, `actor_type = 'system'`, `reason = 'waiting_timeout'`, `changed_at = now`);
  4. вставляется событие `order.cancelled` в `outbox` с `occurred_at = now`.

### Конкурентность, блокировки и FIFO

- Кандидаты выбираются в порядке `(created_at ASC, id ASC)` среди `status = 'created'`, у которых `created_at <= now - warn` (и либо `sla_breached_at IS NULL`, либо `created_at <= now - timeout`).
- Каждый кандидат обрабатывается в отдельной короткой транзакции с таймаутами `set_local_timeouts(cur)` и единым порядком блокировок **`зона (FOR NO KEY UPDATE) → заказ (FOR UPDATE)`**:
  - после блокировки повторно проверяется `order.status == 'created'`;
  - если `match_one` успел назначить заказ (`assigned`) — обработчик пропускает его без изменений;
  - если автоотмена успела первой — `match_one` видит `cancelled` и назначает следующий заказ зоны по FIFO `(created_at, id)`.
- При ошибке записи в `outbox` (или любом исключении) транзакция откатывается целиком — `sla_breached_at`, `status`, `updated_at` и `order_status_history` остаются без изменений.

### Интеграция с виртуальными часами (#42)

- Функция `process_waiting_orders(*, now: datetime | None = None, clock: Callable[[], datetime] | None = None, ...)` получает текущее модельное время в UTC от провайдера часов `#42` (при передаче `now` в тестах использует его напрямую).
- Во время паузы моделирования (`POST /simulation/pause`) значение `now` не меняется, поэтому `elapsed` не увеличивается и новые срабатывания не происходят.
- При ускорении моделирования (`PATCH /simulation/speed`) `elapsed` растёт в модельном времени, и пороги срабатывают при достижении `warn` и `timeout` (а при большом шаге ускорения Вариант A сохраняет оба события).
- Сетевой цикл опроса (`time.sleep(SLA_POLL_INTERVAL_SECONDS)`) и таймауты БД используют реальное время (в соответствии с `#42`).

### События `outbox` (стык с Зонами 2 и 3)

| `event_type` | `payload` | Запуск подбора в `#38` |
|---|---|---|
| `order.sla_breached` | `{"order_id": int, "client_id": int, "status": "created", "threshold_seconds": int, "elapsed_seconds": int}` | Нет (курьера нет) |
| `order.cancelled` | `{"order_id": int, "courier_id": None, "shift_id": None, "previous_status": "created", "new_status": "cancelled", "reason": "waiting_timeout"}` | Нет (отмена из `created`) |

*(В `order.sla_breached` и `order.cancelled` в `occurred_at` записывается модельное время `now` из `#42`.)*

### Схема БД (миграция Alembic)

Миграция добавляется поверх актуального `head` (зависит от порядка слияния `#33`/`#35`/`#37`; `down_revision` фиксируется при реализации) и включает чистый `downgrade()`:

```sql
ALTER TABLE orders
ADD COLUMN sla_breached_at timestamptz
    CONSTRAINT orders_sla_breached_after_created
        CHECK (sla_breached_at IS NULL OR sla_breached_at >= created_at);

CREATE INDEX orders_waiting_sla
ON orders (created_at, id)
WHERE status = 'created';
```

**Обоснование 3НФ:** атрибут `sla_breached_at` функционально и нетранзитивно зависит исключительно от первичного ключа `orders.id`; новых таблиц не требуется.

### Затронутые файлы Зоны 1

- `migrations/versions/<next>_order_sla_timeout.py` — колонка `orders.sla_breached_at`, ограничение, частичный индекс и `downgrade()`.
- `delivery/orders/models/order.py`, `responses.py` — при необходимости отразить `sla_breached_at` (или оставить внутренним полем `Order` без поломки существующих ответов; по умолчанию добавляем опциональное поле `sla_breached_at: datetime | None = None` в `Order`).
- `delivery/orders/repositories/postgres.py` — выборка кандидатов и пометка `sla_breached_at`.
- `delivery/orders/services/sla.py`, `delivery/orders/__init__.py` — чтение конфигурации порогов и `process_waiting_orders`.
- `delivery/sla_worker.py` — тонкая точка входа фонового цикла `python -m delivery.sla_worker` (вызывает только публичный сервис `delivery.orders`).

### Не входит в задачу

- Реализация самого сервиса виртуального времени `/simulation/*` (задача Владислава `#42`).
- Поддержка `order.sla_breached` в валидаторе и Kafka Consumer Зоны 2 (задача Лёши `#38`).
- Аналитические витрины по SLA и просроченным заказам в ClickHouse (задача Гордея `#40`).

## Сценарии и проверки

Проверки оформляются в `tests/test_order_sla_timeout.py` (unit-тесты конфигурации/границ + интеграционные тесты на реальной PostgreSQL 17):

1. **SLA-01 (порог 1 и идемпотентность):** при `elapsed == warn` выставляется `sla_breached_at` и пишется ровно одно событие `order.sla_breached`; повторные прогоны и перезапуск обработчика дублей не создают; при `elapsed < warn` изменений нет.
2. **SLA-02 (порог 2 — автоотмена):** при `elapsed == timeout` заказ переходит в `cancelled`, в `order_status_history` пишется `created → cancelled` (`actor_type = "system"`, `reason = "waiting_timeout"`), в `outbox` пишется `order.cancelled` с `courier_id = None, shift_id = None, reason = "waiting_timeout"`.
3. **SLA-03 (оба порядка гонки с `match_one` и FIFO):** через `pg_blocking_pids`: (а) `match_one` первым захватывает блокировку → заказ становится `assigned`, обработчик SLA/тайм-аута его не отменяет; (б) автоотмена первой захватывает блокировку → заказ становится `cancelled`, `match_one` назначает следующий заказ по FIFO `(created_at, id)`.
4. **SLA-04 (виртуальное время `#42`):** имитация паузы (время стоит → `elapsed` не растёт, пороги не срабатывают) и ускорения (перескок сразу через оба порога → в одной транзакции фиксируются `sla_breached_at` + `order.sla_breached` и `cancelled` + `order.cancelled`).
5. **SLA-05 (откат при ошибке `outbox`):** сбой `insert_outbox_event` при срабатывании порога 1 или порога 2 полностью откатывает `sla_breached_at`, `status`, `updated_at` и `order_status_history`.
6. **SLA-06 (только `created`):** заказы в `assigned`, `in_transit`, `delivered`, `cancelled` обработчиком не изменяются.

Обязательные команды: `python tools/check_layers.py`, `ruff check .`, `ruff format --check .`, `alembic upgrade head`, `pytest -q -ra tests`.

## Решения для PM

1. **Значения порогов по умолчанию:** предлагается `ORDER_SLA_WARNING_SECONDS = 900` (15 мин) и `ORDER_WAITING_TIMEOUT_SECONDS = 1800` (30 мин), оба настраиваются через переменные окружения (`0 < warn < timeout`).
2. **Правило на границе:** срабатывание при `elapsed >= threshold` (включительно).
3. **Перескок сразу через оба порога (при ускорении или рестарте):** предлагается Вариант A — в одной транзакции зафиксировать `sla_breached_at` + `order.sla_breached` и сразу выполнить автоотмену `cancelled` (`waiting_timeout`) + `order.cancelled`, чтобы не терять метрику нарушения SLA в аналитике `#40`.
4. **Интерфейс подключения часов `#42`:** в сервисе `#36` закладывается провайдер текущего UTC-времени `clock: Callable[[], datetime]` (подключаемый к источнику времени `#42`), а цикл опроса воркера работает по реальному времени.

## Решения и согласования

| Участник | Что согласовано | Статус / ссылка |
|---|---|---|
| Родион (`@ForesterNo1`, зона 1) | Ответы на 6 вопросов по задаче #36 и подтверждение текущей редакции спецификации (29.12.2026) | [issue #36 comment](https://github.com/FEFU-team/Delivery_System/issues/36#issuecomment-8174247423) |
| Лёша (`@fluoixcore`, зона 2 / `#38`) | Поля `order.sla_breached`, совместимость `order.cancelled` (`waiting_timeout`), отсутствие триггера подбора | Ожидается |
| Гордей (`@Gordeytt`, зона 3 / `#40`) | Поля событий для аналитики ожидания и просроченных отмен | Ожидается |
| Владислав Колмогорцев (`@vladStar223`, PM) | Решения 1–4 из раздела «Решения для PM» (пороги, граница, перескок, интерфейс часов `#42`) | Согласовано (Владислав Колмогорцев, 29.12.2026) — [issue #36 comment](https://github.com/FEFU-team/Delivery_System/issues/36#issuecomment-8174593858) |
