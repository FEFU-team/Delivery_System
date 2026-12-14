# API заказов, смен, переходов статусов и расширение предметной модели

- Ответственный — программист 1; стыки — программист 2 (`outbox`, события, порядок миграций) и программист 3 (симулятор, аналитика).
- Редакция 1 от 14 декабря 2026 года. Статус: проект для согласования, реализация не начата.
- Ветка: `feature/agent-1/orders-shifts-api`; целевая ветка будущего PR — `develop`.
- Согласование программиста 1 — ожидается; ссылка на подтверждение отсутствует.
- Согласование программиста 2 по стыку событий и миграций — ожидается; ссылка отсутствует.
- Согласование программиста 3 по контракту симулятора — ожидается; ссылка отсутствует.
- Первичное согласование PM — требуется по всем пунктам раздела «Решения для PM» (изменение предметной модели, правил статусов и публичного API, на который опираются зоны 2 и 3).

## Цель

Завершить раздел 1 [плана бэкенда](../backend-plan.md) и расширить предметную модель PostgreSQL:

1. Обогатить сущности справочников (`clients`, `couriers`, `zones`) и заказов (`orders`) реальными предметными атрибутами с сохранением 3НФ и обратной совместимости с шагом 1.
2. Ввести хранение истории переходов статусов заказа (`order_status_history`).
3. Реализовать полноценный REST API для заказов, смен и переходов статусов (`created → assigned → in_transit → delivered`, отмена из `created`/`assigned` в `cancelled`) с фильтрацией, пагинацией, историей статусов, предсказуемой обработкой ошибок и атомарной записью бизнес-событий в `outbox`.
4. Обеспечить полную транзакционную совместимость с модулем автоматического подбора (`docs/specs/courier-matching.md`, редакция 2) и закрыть проверки `API-01`, `API-02`, `API-03`, `API-05` (закрытие смены), `API-06` (откат переходов), `API-07`, `API-09`, `API-10` (освобождение) и `API-11` из [критериев готовности](../backend-acceptance.md).

## Границы и контракты

### Границы задачи

В текущую задачу входят:
- Предметная миграция Alembic для расширения таблиц `clients`, `couriers`, `zones`, `orders` и создания таблицы `order_status_history` (включая индексы для фильтрации и истории).
- Обновление CRUD справочников (`/clients`, `/couriers`, `/zones`) с поддержкой новых полей, фильтрации и пагинации.
- Новые маршруты FastAPI: `/shifts` (открытие, список, карточка, закрытие), `/orders` (создание, список, карточка, редактирование, история статусов, получение, вручение, отмена).
- Общий модуль валидации переходов статусов и единый формат ошибок API.
- Атомарная запись событий переходов и смен в реальную таблицу `outbox` зоны 2 в той же транзакции PostgreSQL.
- Unit-тесты переходов статусов (`API-03`) и интеграционные тесты API/гонок на PostgreSQL 17.

В задачу **не входят**:
- Алгоритм автоматического подбора `delivery/matching.py` (отдельная задача `feature/agent-1/courier-matching`).
- Таблица `outbox`, Kafka Producer/Consumer и журнал событий (зона 2).
- Симулятор, DAG Airflow и ClickHouse (зона 3).

### Зависимости от соседних зон

| Зависимость | Предлагаемое решение | Что нужно согласовать |
|---|---|---|
| Программист 2 (`outbox` и события) | Использовать реальную таблицу `outbox` и интерфейс записи зоны 2 внутри открытого курсора транзакции API без внутреннего `COMMIT`. | Схему и `revision` миграции `outbox`, интерфейс записи, названия и payload событий (`order.created`, `order.in_transit`, `order.delivered`, `order.cancelled`, `shift.opened`, `shift.closed`). |
| Цепочка миграций Alembic | Линейная цепочка: `0001_foundation → миграция outbox (зона 2) → миграция courier-matching → миграция orders-shifts-api`. | Точные `revision` / `down_revision` с программистом 2 и с веткой `courier-matching`. |
| Задача `courier-matching` (зона 1) | Операции API соблюдают протокол блокировок `зона → смена → заказ`, обновляют `shifts.last_released_at` через `clock_timestamp()` при освобождении, запрещают смену `zone_id` с `409`. После появления `order_status_history` переход `created → assigned` в `match_one` также пишет строку в историю. | Порядок слияния двух веток программиста 1 и точку интеграции записи `created → assigned` в `order_status_history`. |
| Программист 3 (симулятор) | Симулятор получает список назначенных заказов через `GET /orders?status=assigned` (и `in_transit` после перезапуска) и вызывает `POST /orders/{id}/pickup` и `POST /orders/{id}/deliver` с `courier_id`. | Формат запросов/ответов и обработку `409 Conflict` при повторе или гонке с отменой. |

---

## Расширение предметной модели и 3НФ

### Изменения существующих таблиц и новая таблица

Все новые поля существующих справочников и заказов допускают `NULL` либо имеют `DEFAULT`, чтобы миграция безопасно применялась к непустой БД и сохраняла обратную совместимость с базовым созданием записей из шага 1.

| Таблица | Новые поля | Ограничения и индексы |
|---|---|---|
| `clients` | `phone text NULL`, `email text NULL`, `created_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP` | `CHECK (phone IS NULL OR phone ~ '[^[:space:]]')`; `CHECK (email IS NULL OR email ~ '[^[:space:]]')`; частичный уникальный индекс `UNIQUE (phone) WHERE phone IS NOT NULL`. |
| `couriers` | `phone text NULL`, `transport_type text NOT NULL DEFAULT 'foot'`, `is_active boolean NOT NULL DEFAULT true`, `created_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP` | `CHECK (phone IS NULL OR phone ~ '[^[:space:]]')`; `CHECK (transport_type IN ('foot', 'bike', 'scooter', 'car'))`; частичный уникальный индекс `UNIQUE (phone) WHERE phone IS NOT NULL`. |
| `zones` | `code text NULL`, `description text NULL`, `is_active boolean NOT NULL DEFAULT true`, `created_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP` | `CHECK (code IS NULL OR code ~ '^[A-Z0-9_-]{2,32}$')`; `CHECK (description IS NULL OR description ~ '[^[:space:]]')`; частичный уникальный индекс `UNIQUE (code) WHERE code IS NOT NULL`. |
| `orders` | `comment text NULL`, `updated_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP` | `CHECK (comment IS NULL OR comment ~ '[^[:space:]]')`; `CHECK (updated_at >= created_at)`; индексы для фильтрации `(status, zone_id, created_at DESC)` и `(courier_id, status)`. |
| `order_status_history` *(новая)* | `id integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY`, `order_id integer NOT NULL REFERENCES orders`, `previous_status text NULL`, `new_status text NOT NULL`, `courier_id integer NULL REFERENCES couriers`, `actor_type text NOT NULL`, `reason text NULL`, `changed_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP` | `CHECK (previous_status IS NULL OR previous_status IN ('created','assigned','in_transit','delivered','cancelled'))`; `CHECK (new_status IN ('created','assigned','in_transit','delivered','cancelled'))`; `CHECK (previous_status IS DISTINCT FROM new_status)`; `CHECK (actor_type IN ('client', 'courier', 'system', 'operator'))`; `CHECK (reason IS NULL OR reason ~ '[^[:space:]]')`; индекс `(order_id, changed_at, id)`. |

> **Замечание по `shifts`:** таблица `shifts` уже содержит `id`, `courier_id`, `zone_id`, `opened_at`, `closed_at` (из `0001_foundation`) и получает `last_released_at` в миграции `courier-matching`. Дополнительных полей в `shifts` не требуется; добавляется индекс `(zone_id, closed_at)` для фильтрации открытых смен по зоне.

### ER-диаграмма расширенной схемы

```mermaid
erDiagram
    CLIENTS ||--o{ ORDERS : client_id
    ZONES ||--o{ ORDERS : zone_id
    COURIERS o|--o{ ORDERS : courier_id
    COURIERS ||--o{ SHIFTS : courier_id
    ZONES ||--o{ SHIFTS : zone_id
    ORDERS ||--|{ ORDER_STATUS_HISTORY : order_id
    COURIERS o|--o{ ORDER_STATUS_HISTORY : courier_id

    CLIENTS {
        int id PK
        text name
        text phone "UNIQUE WHERE NOT NULL"
        text email
        timestamptz created_at
    }
    COURIERS {
        int id PK
        text name
        text phone "UNIQUE WHERE NOT NULL"
        text transport_type "foot|bike|scooter|car"
        boolean is_active
        timestamptz created_at
    }
    ZONES {
        int id PK
        text name
        text code "UNIQUE WHERE NOT NULL"
        text description
        boolean is_active
        timestamptz created_at
    }
    SHIFTS {
        int id PK
        int courier_id FK
        int zone_id FK
        timestamptz opened_at
        timestamptz closed_at
        timestamptz last_released_at "из courier-matching"
    }
    ORDERS {
        int id PK
        int client_id FK
        int zone_id FK
        int courier_id FK
        text address
        text comment
        text status
        timestamptz created_at
        timestamptz updated_at
    }
    ORDER_STATUS_HISTORY {
        int id PK
        int order_id FK
        text previous_status
        text new_status
        int courier_id FK
        text actor_type
        text reason
        timestamptz changed_at
    }
```

### Обоснование 3НФ и намеренных повторений

- **1НФ и 2НФ:** все поля атомарны, первичный ключ каждой таблицы — одноколоночный `id`, поэтому частичные зависимости исключены.
- **3НФ в справочниках (`clients`, `couriers`, `zones`):** `phone`, `email`, `transport_type`, `code`, `description`, `is_active`, `created_at` напрямую зависят от `id` своей сущности и не дублируются в `orders` или `shifts`.
- **3НФ в `orders` и `order_status_history`:** история переходов вынесена в отдельную таблицу `order_status_history`, а не хранится в массиве/JSON или наборе колонок `assigned_at`/`picked_up_at`/`delivered_at`/`cancelled_at` в `orders`. Каждая строка `order_status_history` фиксирует один конкретный факт перехода и полностью зависит от `order_status_history.id`.
- **Намеренные повторения (и способ согласованности):**
  1. `order_status_history.courier_id` — фиксирует, какой курьер участвовал в конкретном переходе (например, `assigned`, `in_transit`, `delivered`, `cancelled`), даже если в будущем появятся переназначения. Записывается атомарно в той же транзакции, что и `UPDATE orders`.
  2. Поля события в `outbox` — снимок факта для передачи в Kafka и аналитику; согласованность обеспечивается атомарным `INSERT` в той же транзакции PostgreSQL.

---

## Машина состояний заказов и правила транзакций

### Допустимые переходы статусов

| Исходный статус | Допустимые целевые статусы | Операция | Влияние на `courier_id` и `shifts.last_released_at` |
|---|---|---|---|
| *(нет)* | `created` | `POST /orders` | `courier_id = NULL`; `last_released_at` не меняется. |
| `created` | `assigned` | `match_one` (зона 1, задача подбора) | `courier_id = <выбранный>`; `last_released_at` не меняется. |
| `created` | `cancelled` | `POST /orders/{id}/cancel` | `courier_id` остаётся `NULL`; `last_released_at` не меняется. |
| `assigned` | `in_transit` | `POST /orders/{id}/pickup` | Только от имени назначенного `courier_id`; `courier_id` сохраняется; `last_released_at` не меняется. |
| `assigned` | `cancelled` | `POST /orders/{id}/cancel` | Прежний `courier_id` **сохраняется**; `shifts.last_released_at = clock_timestamp()` в открытой смене курьера. |
| `in_transit` | `delivered` | `POST /orders/{id}/deliver` | Только от имени назначенного `courier_id`; `courier_id` сохраняется; `shifts.last_released_at = clock_timestamp()` в открытой смене курьера. |
| `delivered` | *(нет — конечный)* | Любой переход → `409` | Изменений и событий нет. |
| `cancelled` | *(нет — конечный)* | Любой переход → `409` | Изменений и событий нет. |

### Протокол блокировок (совместимость с `courier-matching`)

Все мутирующие операции API используют уровень изоляции `READ COMMITTED`, таймауты `SET LOCAL lock_timeout = '2s'`, `SET LOCAL statement_timeout = '5s'`, единое время перехода `clock_timestamp()` **после** получения блокировок и строгий порядок блокировок **зона → смена → заказ**:

1. **Открытие смены (`POST /shifts`):** проверить активность курьера и зоны; заблокировать строку зоны `FOR NO KEY UPDATE`; выполнить `INSERT INTO shifts`; записать событие `shift.opened` в `outbox`; `COMMIT`. Конфликт `one_open_shift` (`23505`) → `409`.
2. **Закрытие смены (`POST /shifts/{id}/close`):** прочитать `zone_id` смены; заблокировать зону `FOR NO KEY UPDATE`, затем смену `FOR UPDATE`; перепроверить `closed_at IS NULL` (иначе `409`); проверить отсутствие активных заказов (`assigned`/`in_transit`) у `courier_id` во всех зонах (при наличии → `409`); установить `closed_at = clock_timestamp()`; записать `shift.closed` в `outbox`; `COMMIT`.
3. **Создание заказа (`POST /orders`):** проверить существование `client_id` и существование + активность `zone_id`; вставить заказ (`status = 'created'`, `courier_id = NULL`, `created_at = updated_at = clock_timestamp()`); вставить запись в `order_status_history` (`previous_status = NULL, new_status = 'created'`); вставить `order.created` в `outbox`; `COMMIT`.
4. **Редактирование заказа (`PATCH /orders/{id}`):** заблокировать зону `FOR NO KEY UPDATE`, затем заказ `FOR UPDATE`. Если в теле передан `zone_id` и он отличается от текущего (или передан для `created`/`assigned`) → `409 Conflict` (`API-11`), без изменений и событий. Редактирование `address`/`comment` разрешено только в статусе `created` (иначе `409`).
5. **Получение (`pickup`) и вручение (`deliver`):** прочитать `zone_id` и `courier_id` заказа; заблокировать зону `FOR NO KEY UPDATE`, при `deliver` (и при необходимости `pickup`) — открытую смену курьера `FOR UPDATE`, затем заказ `FOR UPDATE`; перепроверить допустимость исходного статуса (`assigned` для `pickup`, `in_transit` для `deliver`) и совпадение `order.courier_id == request.courier_id` (иначе `409`). При `deliver` в той же транзакции обновить `shifts.last_released_at = ts` (где `ts = clock_timestamp()`), `orders.status = 'delivered'`, `orders.updated_at = ts`, вставить `order_status_history` и `outbox` (`order.delivered`).
6. **Отмена (`cancel`):** прочитать `zone_id` и `courier_id` заказа. Если у заказа уже есть `courier_id`, блокируем `зона → открытая смена курьера → заказ`. Если первично `courier_id` был `NULL`, блокируем `зона → заказ`; если после блокировки заказа выяснилось, что за это время его успели назначить (`status = 'assigned'`), **нельзя** брать блокировку смены после заказа — откатываем попытку и повторяем с порядком `зона → смена → заказ` (до 3 попыток, как требует спецификация `courier-matching`). При `assigned → cancelled` сохраняем `courier_id`, обновляем `shifts.last_released_at = ts`, пишем `order_status_history` и `outbox` (`order.cancelled`).

---

## Контракт REST API

### Общие правила пагинации, фильтрации и ошибок

- **Пагинация** для всех списочных маршрутов (`GET /clients`, `GET /couriers`, `GET /zones`, `GET /shifts`, `GET /orders`):
  - Query-параметры: `limit` (целое `1..100`, по умолчанию `20`), `offset` (целое `>= 0`, по умолчанию `0`).
  - Единый формат ответа списков для новых ресурсов (`/shifts`, `/orders`):
    ```json
    {
      "items": [],
      "total": 0,
      "limit": 20,
      "offset": 0
    }
    ```
  - Для существующих справочников (`/clients`, `/couriers`, `/zones`): чтобы не сломать тесты шага 1 (`tests/test_foundation.py`, где `GET /clients` ожидает JSON-массив `[item]`), предлагается **вынести на решение PM** (см. п. 2 раздела «Решения для PM»): либо перевести справочники на `{items, total, limit, offset}` с обновлением `test_foundation.py`, либо оставить массив и отдавать общее количество в заголовке `X-Total-Count` при наличии `limit`/`offset`.
- **Единый формат ошибок API:**
  ```json
  {
    "error": {
      "code": "INVALID_STATUS_TRANSITION",
      "message": "Нельзя перевести заказ из статуса 'created' в 'delivered'",
      "details": {
        "order_id": 101,
        "current_status": "created",
        "target_status": "delivered"
      }
    }
  }
  ```
- **Коды HTTP-статусов:**
  - `200 OK` — чтение, обновление, переходы статусов, закрытие смены.
  - `201 Created` — создание справочника, смены, заказа.
  - `204 No Content` — удаление неиспользуемого справочника.
  - `404 Not Found` — сущность по ID не найдена (или передан несуществующий `client_id`/`courier_id`/`zone_id` при создании заказа/смены).
  - `409 Conflict` — нарушение бизнес-правил:
    - `ACTIVE_SHIFT_EXISTS` — у курьера уже есть открытая смена;
    - `SHIFT_HAS_ACTIVE_ORDER` — нельзя закрыть смену с активным заказом;
    - `SHIFT_ALREADY_CLOSED` — смена уже закрыта;
    - `INVALID_STATUS_TRANSITION` — недопустимый переход статуса или повтор завершённого перехода;
    - `COURIER_MISMATCH` — попытка забрать/вручить заказ от имени чужого курьера;
    - `ZONE_CHANGE_FORBIDDEN` — попытка изменить `zone_id` существующего заказа (`API-11`);
    - `INACTIVE_ENTITY` — попытка открыть смену/создать заказ для неактивной зоны или неактивного курьера;
    - `DUPLICATE_VALUE` — дубликат `phone` или `code`;
    - `ENTITY_IN_USE` — удаление справочника, на который ссылаются заказы/смены.
  - `422 Unprocessable Entity` — ошибки валидации входных данных (пустой/пробельный адрес, невалидный `transport_type`, `limit < 1` или `limit > 100`, неверный тип поля).

### 1. Справочники (`/clients`, `/couriers`, `/zones`)

- `POST /clients` — `{"name": "Иван Петров", "phone": "+79990001122", "email": "ivan@example.com"}` (`phone`, `email` опциональны).
- `GET /clients` — фильтры: `q` (подстрока по имени/телефону), `limit`, `offset`.
- `GET /clients/{id}`, `PATCH /clients/{id}`, `DELETE /clients/{id}`.
- `POST /couriers` — `{"name": "Алексей", "phone": "+79990002233", "transport_type": "bike", "is_active": true}` (`phone` опционален, `transport_type` по умолчанию `"foot"`, `is_active` по умолчанию `true`).
- `GET /couriers` — фильтры: `is_active`, `transport_type`, `q`, `limit`, `offset`.
- `GET /couriers/{id}`, `PATCH /couriers/{id}`, `DELETE /couriers/{id}`.
- `POST /zones` — `{"name": "Центр", "code": "CENTER", "description": "Центральный район", "is_active": true}` (`code`, `description` опциональны, `is_active` по умолчанию `true`).
- `GET /zones` — фильтры: `is_active`, `code`, `q`, `limit`, `offset`.
- `GET /zones/{id}`, `PATCH /zones/{id}`, `DELETE /zones/{id}`.

### 2. Смены (`/shifts`)

- `POST /shifts` — открыть смену.
- `GET /shifts` — список смен. Фильтры: `courier_id`, `zone_id`, `is_open` (`true`/`false`), `limit`, `offset`. Сортировка: `opened_at DESC, id DESC`.
- `GET /shifts/{shift_id}` — получить смену по ID.
- `POST /shifts/{shift_id}/close` — закрыть открытую смену.

### 3. Заказы и переходы (`/orders`)

- `POST /orders` — создать заказ.
- `GET /orders` — список заказов. Фильтры: `status` (допускает повтор параметра, напр. `?status=created&status=assigned`), `zone_id`, `client_id`, `courier_id`, `created_from` (ISO 8601), `created_to` (ISO 8601), `sort_by` (`created_at` | `updated_at` | `id`, по умолчанию `created_at`), `sort_order` (`asc` | `desc`, по умолчанию `desc`), `limit`, `offset`.
- `GET /orders/{order_id}` — получить заказ по ID.
- `PATCH /orders/{order_id}` — изменить `address` и/или `comment` (только в `created`). Если передан `zone_id` — отказ `409 ZONE_CHANGE_FORBIDDEN` (`API-11`).
- `GET /orders/{order_id}/history` — получить историю переходов статусов заказа (отсортирована по `changed_at ASC, id ASC`).
- `POST /orders/{order_id}/pickup` — подтвердить получение заказа курьером (`assigned → in_transit`).
- `POST /orders/{order_id}/deliver` — подтвердить вручение заказа курьером (`in_transit → delivered`).
- `POST /orders/{order_id}/cancel` — отменить заказ (`created → cancelled` или `assigned → cancelled`).

---

## Примеры запросов и ответов

### Открытие смены — `POST /shifts`

Запрос:
```json
{
  "courier_id": 1,
  "zone_id": 2
}
```

Ответ `201 Created`:
```json
{
  "id": 10,
  "courier_id": 1,
  "zone_id": 2,
  "opened_at": "2026-12-14T08:00:00.123456Z",
  "closed_at": null,
  "last_released_at": null
}
```

Ошибка при повторном открытии смены — `409 Conflict`:
```json
{
  "error": {
    "code": "ACTIVE_SHIFT_EXISTS",
    "message": "У курьера уже есть открытая смена",
    "details": {
      "courier_id": 1
    }
  }
}
```

### Создание заказа — `POST /orders`

Запрос:
```json
{
  "client_id": 5,
  "zone_id": 2,
  "address": "ул. Светланская, д. 45, кв. 12",
  "comment": "Домофон 12"
}
```

Ответ `201 Created`:
```json
{
  "id": 101,
  "client_id": 5,
  "zone_id": 2,
  "courier_id": null,
  "address": "ул. Светланская, д. 45, кв. 12",
  "comment": "Домофон 12",
  "status": "created",
  "created_at": "2026-12-14T08:05:00.000000Z",
  "updated_at": "2026-12-14T08:05:00.000000Z"
}
```

### Список заказов с фильтрацией и пагинацией — `GET /orders?zone_id=2&status=assigned&limit=10&offset=0`

Ответ `200 OK`:
```json
{
  "items": [
    {
      "id": 101,
      "client_id": 5,
      "zone_id": 2,
      "courier_id": 1,
      "address": "ул. Светланская, д. 45, кв. 12",
      "comment": "Домофон 12",
      "status": "assigned",
      "created_at": "2026-12-14T08:05:00.000000Z",
      "updated_at": "2026-12-14T08:05:01.200000Z"
    }
  ],
  "total": 1,
  "limit": 10,
  "offset": 0
}
```

### Подтверждение получения заказа — `POST /orders/101/pickup`

Запрос:
```json
{
  "courier_id": 1
}
```

Ответ `200 OK`:
```json
{
  "id": 101,
  "client_id": 5,
  "zone_id": 2,
  "courier_id": 1,
  "address": "ул. Светланская, д. 45, кв. 12",
  "comment": "Домофон 12",
  "status": "in_transit",
  "created_at": "2026-12-14T08:05:00.000000Z",
  "updated_at": "2026-12-14T08:10:00.500000Z"
}
```

Ошибка при вызове от имени чужого курьера — `409 Conflict`:
```json
{
  "error": {
    "code": "COURIER_MISMATCH",
    "message": "Заказ назначен другому курьеру",
    "details": {
      "order_id": 101,
      "requested_courier_id": 2
    }
  }
}
```

### Отмена заказа — `POST /orders/101/cancel`

Запрос:
```json
{
  "reason": "Клиент передумал",
  "actor_type": "client"
}
```

Ответ `200 OK`:
```json
{
  "id": 101,
  "client_id": 5,
  "zone_id": 2,
  "courier_id": 1,
  "address": "ул. Светланская, д. 45, кв. 12",
  "comment": "Домофон 12",
  "status": "cancelled",
  "created_at": "2026-12-14T08:05:00.000000Z",
  "updated_at": "2026-12-14T08:07:00.000000Z"
}
```

### История статусов заказа — `GET /orders/101/history`

Ответ `200 OK`:
```json
{
  "order_id": 101,
  "items": [
    {
      "id": 1,
      "order_id": 101,
      "previous_status": null,
      "new_status": "created",
      "courier_id": null,
      "actor_type": "client",
      "reason": null,
      "changed_at": "2026-12-14T08:05:00.000000Z"
    },
    {
      "id": 2,
      "order_id": 101,
      "previous_status": "created",
      "new_status": "assigned",
      "courier_id": 1,
      "actor_type": "system",
      "reason": null,
      "changed_at": "2026-12-14T08:05:01.200000Z"
    },
    {
      "id": 3,
      "order_id": 101,
      "previous_status": "assigned",
      "new_status": "cancelled",
      "courier_id": 1,
      "actor_type": "client",
      "reason": "Клиент передумал",
      "changed_at": "2026-12-14T08:07:00.000000Z"
    }
  ]
}
```

### Попытка изменить зону заказа (`API-11`) — `PATCH /orders/101`

Запрос:
```json
{
  "zone_id": 3
}
```

Ответ `409 Conflict`:
```json
{
  "error": {
    "code": "ZONE_CHANGE_FORBIDDEN",
    "message": "Зону существующего заказа нельзя изменить",
    "details": {
      "order_id": 101,
      "current_zone_id": 2
    }
  }
}
```

---

## Бизнес-события для `outbox` (предложение для зоны 2)

Единая структура событий (совместима с `order.assigned` из `courier-matching.md`, `schema_version = 1`):

| `event_type` | Триггер подбора в Consumer? | Ключевые поля payload |
|---|---|---|
| `shift.opened` | **Да** | `event_id`, `occurred_at`, `zone_id`, `shift_id`, `courier_id` |
| `shift.closed` | Нет | `event_id`, `occurred_at`, `zone_id`, `shift_id`, `courier_id` |
| `order.created` | **Да** | `event_id`, `occurred_at`, `zone_id`, `order_id`, `client_id`, `previous_status: null`, `new_status: "created"` |
| `order.in_transit` | Нет | `event_id`, `occurred_at`, `zone_id`, `order_id`, `courier_id`, `previous_status: "assigned"`, `new_status: "in_transit"` |
| `order.delivered` | **Да** | `event_id`, `occurred_at`, `zone_id`, `order_id`, `courier_id`, `shift_id`, `previous_status: "in_transit"`, `new_status: "delivered"` |
| `order.cancelled` | **Да** (если `previous_status == "assigned"`) | `event_id`, `occurred_at`, `zone_id`, `order_id`, `courier_id` (`null` или ID), `shift_id` (`null` или ID), `previous_status`, `new_status: "cancelled"`, `reason` |

Конкретные имена событий и формат хранения (`outbox`) подтверждаются программистом 2 до начала реализации.

---

## Сценарии и проверки

Проверки выполняются на чистой тестовой PostgreSQL 17 после применения полной цепочки миграций (включая `outbox` и `courier-matching`):

| Проверка | Сценарий и ожидаемый результат |
|---|---|
| **API-01** | Применить миграции на чистой БД; создать клиента, курьера (с `transport_type`), зону (с `code`), открыть смену, создать заказ, прочитать/отредактировать, удалить неиспользуемый справочник; перезапустить приложение и убедиться в сохранности данных. |
| **API-02** | Создать заказ с пустым/пробельным адресом (`422`) и неизвестной зоной (`404`); запросить несуществующий заказ (`404`); подтвердить `deliver` из `created` (`409`); вызвать `pickup` от имени другого курьера (`409`). Состояние, `order_status_history` и `outbox` не меняются. |
| **API-03 (unit)** | Проверить все разрешённые переходы (`created → assigned → in_transit → delivered`, `created/assigned → cancelled`) и запрещённые (включая переходы из `delivered` и `cancelled`). |
| **Фильтрация, пагинация, история** | Создать несколько заказов в разных зонах и статусах; проверить фильтры `zone_id`, `status`, `courier_id`, `created_from`/`created_to`, пагинацию `limit`/`offset` и `total`. Проверить, что `GET /orders/{id}/history` возвращает полную хронологию переходов. |
| **API-05 (закрытие смены)** | Попытаться закрыть смену курьера с активным заказом (`assigned` и `in_transit`) → `409 SHIFT_HAS_ACTIVE_ORDER`. Проверить конкурентную гонку `POST /shifts/{id}/close` против `match_one` в обоих порядках через `pg_blocking_pids`. |
| **API-06 (откат outbox)** | Принудительно вызвать ошибку `INSERT` в реальный `outbox` внутри `POST /orders`, `deliver` и `cancel` → откатываются заказ, `order_status_history`, `shifts.last_released_at` и `outbox`. |
| **API-07 (отмена vs назначение)** | Гонка `POST /orders/{id}/cancel` и `match_one` в обоих порядках: при первой отмене `courier_id = NULL` и нет назначения; при первом назначении отмена сохраняет `courier_id` и обновляет `shifts.last_released_at`. |
| **API-09 (отмена vs получение)** | Гонка `POST /orders/{id}/cancel` и `POST /orders/{id}/pickup` из `assigned` в обоих порядках: один переход успешен (`200`), второй получает `409`, в `order_status_history` и `outbox` ровно один переход. |
| **API-10 (освобождение)** | Проверить, что `deliver` и отмена из `assigned` обновляют `shifts.last_released_at` через `clock_timestamp()`, а отмена из `created` и `pickup` не меняют его. |
| **API-11 (запрет смены зоны)** | `PATCH /orders/{id}` с новым `zone_id` в `created` и `assigned` возвращает `409 ZONE_CHANGE_FORBIDDEN`; заказ, история и `outbox` не меняются. |

---

## Решения для PM

Все пункты ниже требуют первичного согласования Владислава Колмогорцева (по разделу «Что согласовать с Владиславом» в [AGENTS.md](../../AGENTS.md)):

1. **Расширение сущностей предметной модели:** добавить `phone`/`email`/`created_at` в `clients`; `phone`/`transport_type` (`foot`/`bike`/`scooter`/`car`)/`is_active`/`created_at` в `couriers`; `code`/`description`/`is_active`/`created_at` в `zones`; `comment`/`updated_at` в `orders`. *Влияние:* справочники и заказы становятся полноценными для реального сценария и Swagger UI при сохранении 3НФ и обратной совместимости с шагом 1; неактивные зоны и курьеры не участвуют в новых заказах и сменах.
2. **Формат списков и пагинации для справочников:** для `/orders` и `/shifts` используется `{items, total, limit, offset}`. Для уже существующих `/clients`, `/couriers`, `/zones` предлагается выбрать один из вариантов: **(А, рекомендуется)** перевести их на тот же формат `{items, total, limit, offset}` с обновлением `tests/test_foundation.py` для единообразия API, или **(Б)** оставить JSON-массив с заголовком `X-Total-Count`. *Влияние:* влияет на единообразие контракта для Swagger UI и симулятора (зона 3).
3. **Таблица истории статусов (`order_status_history`) и маршрут `GET /orders/{id}/history`:** хранить каждый переход статуса отдельной строкой с `previous_status`, `new_status`, `courier_id`, `actor_type`, `reason`, `changed_at`. *Влияние:* обеспечивает аудит переходов в 3НФ без дублирования колонок дат в `orders`; потребует записи строки при `created → assigned` на стыке с `courier-matching`.
4. **Контракт переходов и кодов ошибок для симулятора и клиентов:** маршруты `POST /orders/{id}/pickup`, `POST /orders/{id}/deliver`, `POST /orders/{id}/cancel`, `POST /shifts`, `POST /shifts/{id}/close`; единый JSON-формат ошибок `{error: {code, message, details}}`; возврат `409 Conflict` для недопустимых переходов, повторов, чужого курьера, закрытия занятой смены и смены зоны (`API-11`). *Влияние:* определяет интерфейс, по которому работает симулятор зоны 3 и приёмка `API-02`/`API-05`/`API-07`/`API-09`/`API-11`.
5. **Состав бизнес-событий API для `outbox`:** `shift.opened`, `shift.closed`, `order.created`, `order.in_transit`, `order.delivered`, `order.cancelled` в едином формате (`schema_version = 1`), записываемые в одной транзакции с изменением состояния. *Влияние:* зона 2 подтверждает имена/схему и триггеры Consumer, зона 3 получает полный поток событий для ClickHouse.

---

## Решения и согласования

Статус: редакция 1 на согласовании.

| Кто | Что подтвердить | Ссылка / коммит |
|---|---|---|
| Программист 1 | Редакцию 1, расширение модели, контракты API и план проверок. | Ожидается |
| Программист 2 | Схему и `revision` миграции `outbox`, имена и payload событий, интерфейс записи, цепочку миграций. | Ожидается |
| Программист 3 | Контракт фильтрации заказов и маршрутов `pickup`/`deliver` для симулятора и формат событий для аналитики. | Ожидается |
| Владислав Колмогорцев | Все пять решений для PM после согласований программистов (коммит с отметкой `Согласовано Владислав Колмогорцев`). | Ожидается |
