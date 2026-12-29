# Зона 1 · Неудачная доставка и возврат отправления (`delivery_failed` → `returned`)

- Ответственный программист: Родион (`@ForesterNo1`, зона 1, [issue #37](https://github.com/FEFU-team/Delivery_System/issues/37))
- Ветка: `feature/agent-1/delivery-failed-return` (создана от `develop` `c53e301`); целевая ветка PR — `develop` (реализация поверх API заказов [#33](https://github.com/FEFU-team/Delivery_System/issues/33) / [PR #43](https://github.com/FEFU-team/Delivery_System/pull/43))
- Согласование программиста — подтверждено 29 декабря 2026 года ([комментарий в #37](https://github.com/FEFU-team/Delivery_System/issues/37#issuecomment-8174004761))
- Согласование смежных зон:
  - Лёша (`@fluoixcore`, зона 2, [#38](https://github.com/FEFU-team/Delivery_System/issues/38)) — поля событий `order.delivery_failed`, `order.returned` и запуск подбора только по `order.returned`
  - Гордей (`@Gordeytt`, зона 3, [#18](https://github.com/FEFU-team/Delivery_System/issues/18), [#40](https://github.com/FEFU-team/Delivery_System/issues/40)) — маршруты `/fail-delivery`, `/return`, коды причин неудачи и поля событий для аналитики
- Согласование PM — требуется по условию [#37](https://github.com/FEFU-team/Delivery_System/issues/37) (переходы, причины и момент освобождения курьера) и [AGENTS.md](../../AGENTS.md#что-согласовать-с-владиславом)

## Цель

Расширить жизненный цикл заказа из [#33](https://github.com/FEFU-team/Delivery_System/issues/33) переходами `in_transit → delivery_failed → returned`:
- назначенный курьер фиксирует неудачное вручение с обязательной причиной;
- до возврата отправления курьер остаётся занят и не может закрыть смену или получить другой заказ;
- после подтверждения возврата курьер освобождается (`shifts.last_released_at`) и может получить следующий заказ или закрыть смену.

Принцип реализации — минимальный объём изменений (~350–450 строк вместе с миграцией и тестами), без новых пакетов сущностей и без изменения кода соседних зон.

## Ответы на обязательные вопросы

Ответы получены от Родиона (`@ForesterNo1`) 29 декабря 2026 года:

1. **Эндпоинты и тела запросов:** `POST /orders/{order_id}/fail-delivery` (`{"courier_id": int, "reason": DeliveryFailureReason}`) и `POST /orders/{order_id}/return` (`{"courier_id": int}`, переиспользуется `CourierActionRequest`, опциональный `reason` не нужен). Оба возвращают `200 OK` и `OrderResponse`.
2. **Конечный автомат, причины и освобождение:** разрешены только `in_transit → delivery_failed` и `delivery_failed → returned` (`returned` терминальный; повторная доставка и отмена из `delivery_failed` запрещены → `409`). Фиксированный набор кодов причины неудачи (`recipient_unavailable`, `wrong_address`, `recipient_refused`, `damaged`, `other`). В `delivery_failed` курьер занят; освобождение (`shifts.last_released_at`) происходит только в `returned`.
3. **События `outbox`:** `order.delivery_failed` (без триггера подбора) и `order.returned` (с `shift_id`, триггер подбора в `#38`). Валидатор Зоны 2 (`delivery/event_log/models/event.py`) в `#37` не меняется.
4. **Ошибки, повторы, сбой и деактивация:** чужой курьер → `409 COURIER_MISMATCH`; недопустимый переход или повтор `fail-delivery`/`return` → `409 INVALID_STATUS_TRANSITION` (без повторного обновления `last_released_at`); заказ не найден → `404`; невалидная причина → `422`; сбой `outbox` откатывает статус, историю и `last_released_at`; деактивированный курьер с открытой сменой может завершить `fail-delivery` и `return`.
5. **Ограничения БД и код Зоны 1:** миграция расширяет `CHECK` на `orders` и `order_status_history` и пересоздаёт частичный уникальный индекс `one_active_order_per_courier` с `'delivery_failed'`; в `delivery/matching/repositories/postgres.py` и `delivery/shifts/repositories/postgres.py` добавляется `'delivery_failed'` в активные статусы.
6. **Проверки и ветка:** 5 групп интеграционных/unit-тестов на PostgreSQL 17 (`FAIL-01`–`FAIL-05`); отдельная ветка `feature/agent-1/delivery-failed-return`.

## Границы и контракты

### HTTP API (`delivery/api.py`)

Добавляются два маршрута (все ошибки в общем формате `{"error": {"code", "message", "details"}}`):

| Маршрут | Тело запроса | Успешный ответ | Ошибки |
|---|---|---|---|
| `POST /orders/{order_id}/fail-delivery` | `{"courier_id": PositiveInt, "reason": DeliveryFailureReason}` | `200 OK` (`OrderResponse`) | `404 NOT_FOUND`, `409 INVALID_STATUS_TRANSITION`, `409 COURIER_MISMATCH`, `422 VALIDATION_ERROR` |
| `POST /orders/{order_id}/return` | `{"courier_id": PositiveInt}` | `200 OK` (`OrderResponse`) | `404 NOT_FOUND`, `409 INVALID_STATUS_TRANSITION`, `409 COURIER_MISMATCH`, `422 VALIDATION_ERROR` |

### Конечный автомат и причины неудачи

- Обновлённая таблица переходов (`ALLOWED_TRANSITIONS` в `delivery/orders/services/transitions.py`):
  - `in_transit` → `{"delivered", "delivery_failed"}`
  - `delivery_failed` → `{"returned"}`
  - `returned` → `set()` (терминальный статус)
- Допустимые коды `DeliveryFailureReason` (`Literal`):
  - `recipient_unavailable` — получатель не отвечает / отсутствует;
  - `wrong_address` — неверный или недоступный адрес;
  - `recipient_refused` — получатель отказался от заказа;
  - `damaged` — отправление повреждено;
  - `other` — иная причина.
- Обе операции записываются в `order_status_history` с `actor_type = "courier"`:
  - `in_transit → delivery_failed` — с `courier_id = data.courier_id`, `reason = data.reason`;
  - `delivery_failed → returned` — с `courier_id = data.courier_id`, `reason = None`.

### Блокировки, занятость курьера и транзакции

- **Активные статусы курьера:** `('assigned', 'in_transit', 'delivery_failed')`.
- **`fail_delivery(order_id, data)`** (`in_transit → delivery_failed`):
  - порядок блокировок: `зона (FOR NO KEY UPDATE) → заказ (FOR UPDATE)`;
  - проверяет статус `in_transit` и `order.courier_id == data.courier_id`;
  - обновляет `orders.status = 'delivery_failed'`, `orders.updated_at = ts`, пишет `order_status_history` и событие `order.delivery_failed` в `outbox` одной транзакцией;
  - **`shifts.last_released_at` НЕ обновляется**, курьер остаётся занят.
- **`return_order(order_id, data)`** (`delivery_failed → returned`):
  - порядок блокировок (как в `deliver_order`, до 3 попыток при изменении подсказок): `зона (FOR NO KEY UPDATE) → открытая смена курьера (FOR UPDATE) → заказ (FOR UPDATE)`;
  - проверяет статус `delivery_failed` и `order.courier_id == data.courier_id` (повторный вызов при уже `returned` отклоняется с `409 INVALID_STATUS_TRANSITION` до изменения смены);
  - в одной транзакции обновляет `orders.status = 'returned'`, `orders.updated_at = ts`, выставляет `shifts.last_released_at = ts`, пишет `order_status_history` и событие `order.returned` в `outbox`.
- При любой ошибке (включая сбой `insert_outbox_event`) транзакция откатывается целиком.

### События `outbox` (стык с Зонами 2 и 3)

| `event_type` | `payload` | Запуск подбора в `#38` |
|---|---|---|
| `order.delivery_failed` | `{"order_id": int, "courier_id": int, "previous_status": "in_transit", "new_status": "delivery_failed", "reason": str}` | Нет (курьер занят) |
| `order.returned` | `{"order_id": int, "courier_id": int, "shift_id": int, "previous_status": "delivery_failed", "new_status": "returned"}` | Да (курьер освободился) |

### Схема БД (миграция Alembic)

Миграция добавляется поверх актуального `head` (`0004_orders_shifts_api` или `0005_order_idempotency` в зависимости от порядка слияния в `develop`; `down_revision` фиксируется при реализации) и включает чистый `downgrade()`:

1. Расширить `CHECK` на `orders.status`: добавить `'delivery_failed'`, `'returned'`.
2. Расширить `CHECK` обязательности курьера в `orders`: `status NOT IN ('assigned', 'in_transit', 'delivered', 'delivery_failed', 'returned') OR courier_id IS NOT NULL`.
3. Расширить `CHECK` на `order_status_history.previous_status` и `new_status`: добавить `'delivery_failed'`, `'returned'`.
4. Пересоздать частичный уникальный индекс `one_active_order_per_courier` на `orders (courier_id) WHERE status IN ('assigned', 'in_transit', 'delivery_failed')`.

**Обоснование 3НФ:** новых таблиц и колонок не добавляется; все предметные таблицы остаются в 3НФ. Причина неудачи фиксируется в `order_status_history.reason` и в неизменяемом снимке события `outbox` внутри одной транзакции.

### Затронутые файлы Зоны 1

- `migrations/versions/<next>_delivery_failed_return.py` — обновление ограничений и индекса + `downgrade()`.
- `delivery/orders/models/order.py`, `requests.py` — `OrderStatus`, `DeliveryFailureReason`, `FailDeliveryRequest`.
- `delivery/orders/services/transitions.py`, `delivery/orders/__init__.py` — `ALLOWED_TRANSITIONS`, `fail_delivery`, `return_order`.
- `delivery/api.py` — маршруты `POST /orders/{order_id}/fail-delivery` и `POST /orders/{order_id}/return`.
- `delivery/matching/repositories/postgres.py` и `delivery/shifts/repositories/postgres.py` — добавление `'delivery_failed'` в список активных статусов курьера.

### Не входит в задачу

- Изменения `delivery/event_log/` и Kafka Consumer (задача Лёши `#38`).
- Моделирование неудачного вручения и возврата в симуляторе курьеров (задача Гордея `#18`).
- Аналитические запросы по отказам в ClickHouse (задача Гордея `#40`).

## Сценарии и проверки

Проверки оформляются в `tests/test_delivery_failed_return.py` (unit-тесты переходов/валидации + интеграционные тесты на реальной PostgreSQL 17):

1. **FAIL-01 (основной сценарий):** заказ проходит `in_transit → delivery_failed` (с причиной `recipient_unavailable`) → `returned`; проверены ответы `200`, записи в `order_status_history` (с `reason` и без) и оба события `order.delivery_failed` / `order.returned` в `outbox`.
2. **FAIL-02 (валидация, чужой курьер и повторы):** чужой `courier_id` → `409 COURIER_MISMATCH`; отсутствующая/неизвестная причина → `422 VALIDATION_ERROR`; недопустимые переходы (`created/assigned/delivered/cancelled → delivery_failed`, `delivery_failed → delivered/cancelled/in_transit`, `in_transit → returned`) и повторные `fail-delivery`/`return` → `409 INVALID_STATUS_TRANSITION`, при этом `shifts.last_released_at` не перезаписывается.
3. **FAIL-03 (занятость курьера в `delivery_failed`):** пока заказ в `delivery_failed`, `POST /shifts/{id}/close` возвращает `409 SHIFT_HAS_ACTIVE_ORDER`, `match_one` возвращает `no_courier`, `shifts.last_released_at` не изменяется, а ограничение `one_active_order_per_courier` запрещает второй активный заказ на уровне БД.
4. **FAIL-04 (освобождение после `returned`):** после `POST /orders/{id}/return` обновляется `shifts.last_released_at`, `match_one` назначает курьеру следующий ожидающий заказ (либо смену можно закрыть `200`); деактивированный курьер может завершить `fail-delivery` и `return`, но новый заказ не получает.
5. **FAIL-05 (атомарность при сбое `outbox`):** ошибка `insert_outbox_event` при `fail-delivery` и при `return` откатывает статус заказа, `updated_at`, `order_status_history` и `shifts.last_released_at`.

Обязательные команды: `python tools/check_layers.py`, `ruff check .`, `ruff format --check .`, `alembic upgrade head`, `pytest -q -ra tests`.

## Решения для PM

1. **Конечный автомат:** разрешить только `in_transit → delivery_failed → returned` (`returned` — терминальный статус; повторная попытка доставки `delivery_failed → in_transit` и отмена `delivery_failed → cancelled` запрещены, `409`).
2. **Коды причин неудачи:** зафиксировать закрытый список `recipient_unavailable`, `wrong_address`, `recipient_refused`, `damaged`, `other` (для единообразия симулятора `#18` и аналитики отказов `#40`).
3. **Освобождение курьера и маршруты API:** курьер остаётся занят в `delivery_failed` (нельзя закрыть смену и получить новый заказ) и освобождается (`shifts.last_released_at`) только в `returned`; маршруты — `POST /orders/{order_id}/fail-delivery` и `POST /orders/{order_id}/return`.

## Решения и согласования

| Участник | Что согласовано | Статус / ссылка |
|---|---|---|
| Родион (`@ForesterNo1`, зона 1) | Ответы на 6 вопросов по задаче #37 и подтверждение текущей редакции спецификации (29.12.2026) | [issue #37 comment](https://github.com/FEFU-team/Delivery_System/issues/37#issuecomment-8174004761) |
| Лёша (`@fluoixcore`, зона 2 / `#38`) | Формат событий `order.delivery_failed` и `order.returned`, триггер подбора только по `order.returned` | Ожидается |
| Гордей (`@Gordeytt`, зона 3 / `#18`, `#40`) | Маршруты `/fail-delivery` и `/return`, коды `DeliveryFailureReason` и поля событий | Ожидается |
| Владислав Колмогорцев (`@vladStar223`, PM) | Решения 1–3 из раздела «Решения для PM» | Согласовано (Владислав Колмогорцев, 29.12.2026) — [issue #37 comment](https://github.com/FEFU-team/Delivery_System/issues/37#issuecomment-8174587172) |
