# API заказов, смен, переходов статусов и расширение предметной модели

- Ответственный — программист 1; стыки — программист 2 (`outbox`, события, порядок миграций) и программист 3 (симулятор, аналитика).
- Редакция 3 от 18 декабря 2026 года (уточнена по [issue #17](https://github.com/FEFU-team/Delivery_System/issues/17) и [issue #33](https://github.com/FEFU-team/Delivery_System/issues/33) под согласованную архитектуру [#15](entity-layers.md#решения-и-согласования) / [`docs/architecture.md`](../architecture.md): пакеты сущностей `delivery/orders/` и `delivery/shifts/` с `models/`, `repositories/`, `services/`, маршруты в `delivery/api.py`, без отдельных `schemas/` и `routers/`). Статус: согласовано к реализации 20 декабря 2026 года.
- Ветка: `feature/agent-1/orders-shifts-api`; целевая ветка будущего PR — `develop`.
- Согласование программиста 1 — подтверждено 20 декабря 2026 года (ответы на 5 обязательных вопросов зафиксированы в рабочем обсуждении задачи #33).
- Согласование программиста 2 по стыку событий и миграций — подтверждено 14 декабря 2026 года ([спецификация `outbox-events.md`](outbox-events.md), коммит `bd1cdf9`).
- Согласование программиста 3 — контракт симулятора (`GET /orders`, `{items, total, limit, offset}`, `sort_by=id`, `sort_order=asc`, `pickup`, `deliver`, `courier_id`, `409`) зафиксирован в [`delivery-simulator.md`](delivery-simulator.md) (редакция 3, 15.12.2026); контракт событий подтверждён в PR #7 и [`delivery-analytics.md`](https://github.com/FEFU-team/Delivery_System/blob/feature/agent-3/delivery-analytics/docs/specs/delivery-analytics.md).
- Согласование PM — шесть решений из раздела «Решения для PM» утверждены в редакции 2 коммитом [`09afea09e83ebb9fe0177e46fc1149553bc9a15b`](https://github.com/FEFU-team/Delivery_System/commit/09afea09e83ebb9fe0177e46fc1149553bc9a15b) (14 декабря 2026 года, Владислав Колмогорцев). Архитектурное разделение на пакеты сущностей утверждено в задаче [#15](entity-layers.md#решения-и-согласования).

## Цель

Завершить раздел 1 [плана бэкенда](../backend-plan.md) и расширить предметную модель PostgreSQL:

1. Обогатить сущности справочников (`clients`, `couriers`, `zones`) и заказов (`orders`) предметными атрибутами отправления с сохранением 3НФ и обратной совместимости по созданию записей из шага 1.
2. Ввести хранение истории переходов статусов заказа (`order_status_history`), включая автоматическое назначение курьера из `match_one`.
3. Реализовать полноценный REST API для заказов, смен и переходов статусов (`created → assigned → in_transit → delivered`, отмена из `created`/`assigned` в `cancelled`) с фильтрацией, единой пагинацией для всех списков, историей статусов, правилами деактивации курьеров/зон, предсказуемой обработкой ошибок и атомарной записью бизнес-событий в `outbox`.
4. Выстроить понятную слоистую архитектуру приложения и структурированное логирование.
5. Обеспечить полную транзакционную совместимость с модулем автоматического подбора (`docs/specs/courier-matching.md`, редакция 2) и закрыть проверки `API-01`, `API-02`, `API-03`, `API-05` (закрытие смены), `API-06` (откат переходов), `API-07`, `API-09`, `API-10` (освобождение) и `API-11` из [критериев готовности](../backend-acceptance.md).

## Границы и контракты

### Границы задачи

В текущую задачу входят:
- Предметная миграция Alembic для расширения таблиц `clients`, `couriers`, `zones`, `orders` и создания таблицы `order_status_history` (включая индексы для фильтрации и истории).
- Размещение заказов и смен в пакетах `delivery/orders/` и `delivery/shifts/` по единым правилам [`docs/architecture.md`](../architecture.md) (`models/`, `repositories/`, `services/`, маршруты в `delivery/api.py`, без отдельных `schemas/` и `routers/`), регистрация обоих пакетов в `REQUIRED` в `tools/check_layers.py` и обновление `tests/test_foundation.py` под единую пагинацию списков.
- Обновление CRUD справочников (`/clients`, `/couriers`, `/zones`) с поддержкой новых полей, фильтрации, единой пагинации и правил деактивации.
- Новые маршруты FastAPI: `/shifts` (открытие, список, карточка, закрытие), `/orders` (создание, список, карточка, редактирование, история статусов, получение, вручение, отмена).
- Единый модуль валидации переходов статусов, записи истории (`record_status_change`) и единый формат ошибок API.
- Интеграция записи истории `created → assigned` и фильтра `couriers.is_active = true` на стыке с пакетом `delivery/matching/`.
- Атомарная запись событий переходов и смен в реальную таблицу `outbox` зоны 2 в той же транзакции PostgreSQL.
- Unit-тесты переходов статусов (`API-03`) и интеграционные тесты API/гонок на PostgreSQL 17.

В задачу **не входят**:
- **Система пользователей, авторизация и разграничение ролей (RBAC)** — выносятся в отдельную будущую задачу и спецификацию (например, `feature/agent-1/auth-rbac`), чтобы не раздувать текущий PR и не ломать интеграцию симулятора зоны 3 до согласования схемы аутентификации. В текущей модели закладывается совместимость (отдельные сущности `clients`/`couriers` легко связываются с будущей таблицей `users` через опциональный `user_id`).
- Сам алгоритм автоматического подбора `delivery/matching/` (реализован и перенесён по слоям в задачах `courier-matching` и `#17`).
- Таблица `outbox`, Kafka Producer/Consumer и журнал событий (зона 2).
- Симулятор, DAG Airflow и ClickHouse (зона 3).

### Зависимости от соседних зон

| Зависимость | Предлагаемое решение | Что нужно согласовать |
|---|---|---|
| Программист 2 (`outbox` и события) | Использовать реальную таблицу `outbox` (`migrations/versions/0002_outbox.py`, `revision = "0002_outbox"`) и функцию `insert_outbox_event(cursor, *, event_type, zone_id, payload, occurred_at, event_id=None)` из `delivery/outbox.py` без внутреннего `COMMIT`. | Согласовано 14.12.2026 ([`outbox-events.md`](https://github.com/FEFU-team/Delivery_System/blob/feature/agent-2/outbox-events/docs/specs/outbox-events.md), коммит `bd1cdf9`). |
| Цепочка миграций Alembic | Линейная цепочка: `0001_foundation → 0002_outbox → миграция courier-matching → миграция orders-shifts-api`. | Согласовано с программистом 2 (`0002_outbox` имеет `down_revision = "0001_foundation"`). |
| Задача `courier-matching` (зона 1) | Операции API соблюдают протокол блокировок `зона → смена → заказ`, обновляют `shifts.last_released_at` через `clock_timestamp()` при освобождении, запрещают смену `zone_id` с `409`. После появления `couriers.is_active` и `order_status_history` подбор учитывает `couriers.is_active = true` и пишет переход `created → assigned` в историю. | Порядок слияния двух веток программиста 1 и синхронизация проверки `couriers.is_active` в `match_one`. |
| Программист 3 (симулятор) | Симулятор получает список назначенных заказов через `GET /orders?status=assigned` (и `in_transit` после перезапуска) в формате `{items, total, limit, offset}` и вызывает `POST /orders/{id}/pickup` и `POST /orders/{id}/deliver` с `courier_id`. | Формат запросов/ответов и обработку `409 Conflict` при повторе или гонке с отменой. |

---

## Расширение предметной модели и 3НФ

### Изменения существующих таблиц и новая таблица

Все новые поля существующих справочников и заказов допускают `NULL` либо имеют `DEFAULT`, чтобы миграция безопасно применялась к непустой БД и сохраняла обратную совместимость с базовым созданием записей из шага 1.

| Таблица | Новые поля | Ограничения и индексы |
|---|---|---|
| `clients` | `phone text NULL`, `email text NULL`, `created_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP` | `CHECK (phone IS NULL OR phone ~ '[^[:space:]]')`; `CHECK (email IS NULL OR email ~ '[^[:space:]]')`; частичный уникальный индекс `UNIQUE (phone) WHERE phone IS NOT NULL`. |
| `couriers` | `phone text NULL`, `transport_type text NOT NULL DEFAULT 'foot'`, `is_active boolean NOT NULL DEFAULT true`, `created_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP` | `CHECK (phone IS NULL OR phone ~ '[^[:space:]]')`; `CHECK (transport_type IN ('foot', 'bike', 'scooter', 'car'))`; частичный уникальный индекс `UNIQUE (phone) WHERE phone IS NOT NULL`. |
| `zones` | `code text NULL`, `description text NULL`, `is_active boolean NOT NULL DEFAULT true`, `created_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP` | `CHECK (code IS NULL OR code ~ '^[A-Z0-9_-]{2,32}$')`; `CHECK (description IS NULL OR description ~ '[^[:space:]]')`; частичный уникальный индекс `UNIQUE (code) WHERE code IS NOT NULL`. |
| `orders` | `weight_kg numeric(6, 2) NULL`, `priority text NOT NULL DEFAULT 'normal'`, `delivery_fee numeric(10, 2) NULL`, `recipient_name text NULL`, `recipient_phone text NULL`, `comment text NULL`, `updated_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP` | `CHECK (weight_kg IS NULL OR (weight_kg > 0 AND weight_kg <= 200))`; `CHECK (priority IN ('normal', 'urgent'))`; `CHECK (delivery_fee IS NULL OR delivery_fee >= 0)`; `CHECK (recipient_name IS NULL OR recipient_name ~ '[^[:space:]]')`; `CHECK (recipient_phone IS NULL OR recipient_phone ~ '[^[:space:]]')`; `CHECK (comment IS NULL OR comment ~ '[^[:space:]]')`; `CHECK (updated_at >= created_at)`; индексы `(status, zone_id, created_at DESC)`, `(courier_id, status)`, `(priority, status, zone_id)`. |
| `order_status_history` *(новая)* | `id integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY`, `order_id integer NOT NULL REFERENCES orders`, `previous_status text NULL`, `new_status text NOT NULL`, `courier_id integer NULL REFERENCES couriers`, `actor_type text NOT NULL`, `reason text NULL`, `changed_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP` | `CHECK (previous_status IS NULL OR previous_status IN ('created','assigned','in_transit','delivered','cancelled'))`; `CHECK (new_status IN ('created','assigned','in_transit','delivered','cancelled'))`; `CHECK (previous_status IS DISTINCT FROM new_status)`; `CHECK (actor_type IN ('client', 'courier', 'system', 'operator'))`; `CHECK (reason IS NULL OR reason ~ '[^[:space:]]')`; индекс `(order_id, changed_at, id)`. |

> **Замечание по новым полям `orders`:** добавлены именно те характеристики отправления, которые имеют практический смысл в службе доставки и готовят задел для будущих этапов без переусложнения: `weight_kg` (стыковка с `couriers.transport_type`), `priority` (упомянутое в плане бэкенда возможное усложнение приоритета срочных заказов; сейчас очередь остаётся FIFO), `delivery_fee` (аналитика выручки по зонам/дням), `recipient_name`/`recipient_phone` (если получатель отличается от клиента), `comment` (инструкции курьеру). Товарные позиции (`order_items`) намеренно не добавляются, так как система моделирует службу доставки отправлений, а не интернет-магазин.
>
> **Замечание по `shifts`:** таблица `shifts` уже содержит `id`, `courier_id`, `zone_id`, `opened_at`, `closed_at` (из `0001_foundation`) и получает `last_released_at` в миграции `courier-matching`. Дополнительно создаётся индекс `(zone_id, closed_at)` для фильтрации открытых смен по зоне.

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
        numeric weight_kg
        text priority "normal|urgent"
        numeric delivery_fee
        text recipient_name
        text recipient_phone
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
- **3НФ в `orders` и `order_status_history`:** характеристики отправления (`weight_kg`, `priority`, `delivery_fee`, `recipient_name`, `recipient_phone`, `comment`) зависят исключительно от `orders.id` (даже если получатель совпадает с клиентом, поля получателя остаются `NULL`, а не копируются принудительно из `clients`). История переходов вынесена в отдельную таблицу `order_status_history`, а не хранится в массиве/JSON или наборе колонок дат в `orders`.
- **Намеренные повторения (и способ согласованности):**
  1. `order_status_history.courier_id` — фиксирует, какой курьер участвовал в конкретном переходе, даже если в будущем появятся переназначения. Записывается атомарно в той же транзакции, что и `UPDATE orders`.
  2. Поля события в `outbox` — снимок факта для передачи в Kafka и аналитику; согласованность обеспечивается атомарным `INSERT` в той же транзакции PostgreSQL.

---

## Правила деактивации курьеров и зон (стык с `courier-matching`)

### Деактивация курьера (`PATCH /couriers/{id}` с `is_active = false`) — мягкий режим

Выбран **мягкий режим деактивации** (позволяет экстренно заблокировать курьера без ожидания закрытия смены, но не бросает текущий заказ):

1. **Можно** перевести `couriers.is_active = false` в любой момент, даже если у курьера сейчас открыта смена или есть активный заказ (`assigned`/`in_transit`).
2. **Новые смены:** `POST /shifts` для неактивного курьера отклоняется с `409 INACTIVE_ENTITY`.
3. **Текущий активный заказ:** если на момент деактивации у курьера уже есть заказ в `assigned` или `in_transit`, курьер сохраняет право довести этот заказ до `delivered` (или заказ может быть отменён из `assigned`) и затем закрыть свою смену `POST /shifts/{id}/close`.
4. **Автоматический подбор (`courier-matching`):** `match_one` **исключает неактивных курьеров** — запрос выбора кандидата и повторная проверка после `FOR UPDATE` смены проверяют `couriers.is_active = true` (через `JOIN couriers`). Таким образом, после деактивации курьер больше не получит ни одного нового заказа, даже если его смена ещё открыта.
5. **Гонка деактивации и подбора:** при `PATCH /couriers/{id}` на деактивацию, если у курьера есть открытая смена, операция блокирует `зону → открытую смену → курьера` (или `couriers` в рамках порядка `зона → смена → курьер`), чтобы сериализоваться с `match_one`. Если подбор успел первым и сделал `COMMIT` — заказ остаётся назначенным (курьер его завершает); если деактивация успела первой — `match_one` видит `is_active = false` и выбирает другого курьера.

### Деактивация зоны (`PATCH /zones/{id}` с `is_active = false`) — режим доработки очереди («drain mode»)

1. **Новые операции запрещены:** `POST /orders` и `POST /shifts` для неактивной зоны возвращают `409 INACTIVE_ENTITY`.
2. **Существующая очередь дорабатывается:** уже созданные (`created`) и активные (`assigned`/`in_transit`) заказы и открытые смены в деактивированной зоне **не зависают** — `match_one(zone_id)` не фильтрует по `zones.is_active` и продолжает назначать оставшиеся `created`-заказы курьерам на уже открытых сменах этой зоны, пока очередь не опустеет.
3. Редактирование `PATCH /orders/{id}` для уже созданного заказа в деактивированной зоне (адрес/комментарий) остаётся разрешённым, смена зоны по-прежнему запрещена (`409 ZONE_CHANGE_FORBIDDEN`).

---

## Архитектура модулей приложения и логирование

В соответствии с согласованными решениями 1–3 по [issue #15](https://github.com/FEFU-team/Delivery_System/issues/15) ([`docs/architecture.md`](../architecture.md), [`docs/specs/entity-layers.md`](entity-layers.md)) код раскладывается по принципу **«сущность → `models/`, `repositories/`, `services/`»** без отдельных папок `schemas/` и `routers/`. Маршруты HTTP остаются в `delivery/api.py`:

```text
delivery/
├── api.py                     # FastAPI app, маршруты справочников, смен и заказов, middleware, маппинг ошибок (без SQL)
├── db.py                      # Подключение к PostgreSQL (connect), хелперы транзакций и SET LOCAL таймаутов
├── _errors.py                 # Иерархия доменных исключений (NotFoundError, ConflictError) без зависимости от FastAPI
├── _logging.py                # Настройка структурированного логирования и request_id
├── clients/                   # models/, repositories/, services/ (перенесено в #17)
├── couriers/                  # models/, repositories/, services/ (перенесено в #17)
├── zones/                     # models/, repositories/, services/ (перенесено в #17)
├── matching/                  # models/, repositories/, services/ (перенесено в #17)
├── shifts/
│   ├── __init__.py
│   ├── models/
│   │   ├── __init__.py
│   │   ├── shift.py           # Доменная модель смены
│   │   ├── requests.py        # Pydantic-модели запросов и фильтров
│   │   └── responses.py       # Pydantic-модели ответов и Page[ShiftResponse]
│   ├── repositories/
│   │   ├── __init__.py
│   │   └── postgres.py        # SQL-запросы и блокировки смен (FOR UPDATE)
│   └── services/
│       ├── __init__.py
│       └── shifts.py          # Открытие, просмотр, закрытие смены, блокировки и запись в outbox
└── orders/
    ├── __init__.py
    ├── models/
    │   ├── __init__.py
    │   ├── order.py           # Доменные модели заказа, статусы, запись истории
    │   ├── requests.py        # Pydantic-модели создания, редактирования, переходов, фильтров
    │   └── responses.py       # Pydantic-модели ответов, истории и Page[OrderResponse]
    ├── repositories/
    │   ├── __init__.py
    │   ├── postgres.py        # SQL-запросы, блокировки заказа, обновление статуса
    │   └── history.py         # SQL-запись и чтение order_status_history
    └── services/
        ├── __init__.py
        ├── creation.py        # Создание, просмотр, фильтрация и редактирование заказов
        ├── transitions.py     # Чистая таблица переходов (API-03), pickup, deliver, cancel
        └── history.py         # Публичная функция record_status_change(cursor, ...) для сервисов и delivery.matching
```

В том же PR, который добавляет `delivery/orders/` и `delivery/shifts/`, оба пакета регистрируются в `REQUIRED` файла `tools/check_layers.py`.

### Разделение ответственности

- **`delivery/api.py`** — только HTTP-контракт (маршруты, статус-коды, OpenAPI/Swagger, преобразование доменных исключений в JSON `{error: {code, message, details}}`). Не содержит SQL и не импортирует `repositories/`.
- **`<entity>/models/`** — доменные сущности, статусы, входные и выходные модели Pydantic (`422`), пагинация. Не обращаются к БД/сети и не импортируют `repositories/` или `services/`.
- **`<entity>/repositories/`** — SQL-запросы, блокировки, преобразование строк БД в модели. Не импортируют `services/` и не фиксируют бизнес-транзакцию.
- **`<entity>/services/`** — бизнес-правила, порядок блокировок `зона → смена → заказ`, границы транзакций, обновление `shifts.last_released_at`, запись истории и вызов `delivery.outbox.insert_outbox_event`. Не импортируют FastAPI и бросают доменные исключения.

### Логирование

- Стандартный модуль `logging`, вывод в `stdout` в структурированном формате (JSON или `key=value`) для сбора в Docker Compose.
- HTTP middleware в `delivery/api.py` назначает каждому запросу `request_id` (из заголовка `X-Request-ID` или генерирует UUID4), возвращает его в заголовке ответа и логирует метод, путь, HTTP-статус и длительность в мс.
- Бизнес-логи в `<entity>/services/` (включая `delivery/matching/services/`) всегда включают контекстные поля (`request_id`, `order_id`, `courier_id`, `shift_id`, `zone_id`, `event_id`):
  - **`INFO`**: создание заказа, открытие/закрытие смены, успешный переход статуса, деактивация курьера/зоны, успешное назначение в `match_one`.
  - **`WARNING`**: бизнес-отказы `409` (с кодом причины), повторная попытка в `match_one` при `23505` или устаревшем состоянии.
  - **`ERROR`**: таймауты БД (`lock_timeout`/`statement_timeout`), ошибка записи в `outbox`, `MatchingRetryExhausted`, необработанные исключения.

---

## Машина состояний, история при автоназначении и транзакции

### Допустимые переходы статусов

| Исходный статус | Допустимые целевые статусы | Операция | Влияние на `courier_id` и `shifts.last_released_at` |
|---|---|---|---|
| *(нет)* | `created` | `POST /orders` | `courier_id = NULL`; `last_released_at` не меняется. |
| `created` | `assigned` | `match_one` (модуль подбора) | `courier_id = <выбранный>`; `last_released_at` не меняется. |
| `created` | `cancelled` | `POST /orders/{id}/cancel` | `courier_id` остаётся `NULL`; `last_released_at` не меняется. |
| `assigned` | `in_transit` | `POST /orders/{id}/pickup` | Только от имени назначенного `courier_id`; `courier_id` сохраняется; `last_released_at` не меняется. |
| `assigned` | `cancelled` | `POST /orders/{id}/cancel` | Прежний `courier_id` **сохраняется**; `shifts.last_released_at = clock_timestamp()` в открытой смене курьера. |
| `in_transit` | `delivered` | `POST /orders/{id}/deliver` | Только от имени назначенного `courier_id`; `courier_id` сохраняется; `shifts.last_released_at = clock_timestamp()` в открытой смене курьера. |
| `delivered` | *(нет — конечный)* | Любой переход → `409` | Изменений, истории и событий нет. |
| `cancelled` | *(нет — конечный)* | Любой переход → `409` | Изменений, истории и событий нет. |

### Механизм сохранения истории при автоматическом назначении курьера

1. В `delivery/orders/services/history.py` определяется единая публичная функция (обращающаяся к `delivery/orders/repositories/history.py`):
   ```python
   record_status_change(
       cursor,
       *,
       order_id: int,
       previous_status: str | None,
       new_status: str,
       courier_id: int | None,
       actor_type: str,
       reason: str | None,
       changed_at: datetime,
   ) -> int
   ```
   Она **не открывает** собственную транзакцию и **не вызывает `COMMIT`** — работает строго в переданном `cursor`.
2. В `delivery/matching/services/matching.py` (`match_one`) внутри той же транзакции PostgreSQL после `UPDATE orders SET courier_id = %s, status = 'assigned', updated_at = %s` и перед `COMMIT` выполняются:
   - `record_status_change(cursor, order_id=order_id, previous_status="created", new_status="assigned", courier_id=courier_id, actor_type="system", reason=None, changed_at=occurred_at)`;
   - `INSERT` события `order.assigned` в `outbox` с тем же `occurred_at` (полученным через `clock_timestamp()` после блокировок).
3. **Атомарность:** при отказе любой из трёх операций (`UPDATE orders`, `INSERT order_status_history`, `INSERT outbox`) откатывается вся транзакция — расхождение между статусом заказа, его историей и `outbox` невозможно.
4. **Порядок интеграции двух веток программиста 1:**
   - Поскольку `courier-matching` и перенос по слоям `#17` уже влиты в `develop` раньше `orders-shifts-api`, в PR `orders-shifts-api` создаётся миграция и в этом же PR в `delivery/matching/` подключаются вызов `record_status_change(...)` и фильтр `couriers.is_active = true`, что проверяется интеграционными тестами.

### Протокол блокировок (совместимость с `courier-matching`)

Все мутирующие операции API используют `READ COMMITTED`, `SET LOCAL lock_timeout = '2s'`, `SET LOCAL statement_timeout = '5s'`, единое время `clock_timestamp()` **после** получения блокировок и строгий порядок блокировок **зона → смена → заказ**:

1. **Открытие смены (`POST /shifts`):** проверить существование и `is_active = true` у курьера и зоны; заблокировать зону `FOR NO KEY UPDATE`; `INSERT INTO shifts`; `INSERT` `shift.opened` в `outbox`; `COMMIT`. Конфликт `one_open_shift` (`23505`) → `409`.
2. **Закрытие смены (`POST /shifts/{id}/close`):** прочитать `zone_id` смены; заблокировать зону `FOR NO KEY UPDATE`, затем смену `FOR UPDATE`; перепроверить `closed_at IS NULL` (иначе `409`); проверить отсутствие активных заказов (`assigned`/`in_transit`) у `courier_id` во всех зонах (при наличии → `409`); установить `closed_at = clock_timestamp()`; записать `shift.closed` в `outbox`; `COMMIT`.
3. **Создание заказа (`POST /orders`):** проверить существование `client_id` и существование + `is_active = true` у `zone_id`; получить `ts = clock_timestamp()`; вставить заказ (`status = 'created'`, `courier_id = NULL`, `created_at = updated_at = ts`); вызвать `record_status_change(..., previous_status=None, new_status='created', actor_type='client', changed_at=ts)`; вставить `order.created` в `outbox`; `COMMIT`.
4. **Редактирование заказа (`PATCH /orders/{id}`):** заблокировать зону `FOR NO KEY UPDATE`, затем заказ `FOR UPDATE`. Если в теле передан `zone_id` (в статусах `created` или `assigned`, или отличающийся от текущего) → `409 ZONE_CHANGE_FORBIDDEN` (`API-11`), без изменений и событий. Редактирование полей отправления (`address`, `weight_kg`, `priority`, `delivery_fee`, `recipient_name`, `recipient_phone`, `comment`) разрешено только в статусе `created` (иначе `409`).
5. **Получение (`pickup`) и вручение (`deliver`):** прочитать `zone_id` и `courier_id` заказа; заблокировать зону `FOR NO KEY UPDATE`, при `deliver` — открытую смену курьера `FOR UPDATE`, затем заказ `FOR UPDATE`; перепроверить статус (`assigned` для `pickup`, `in_transit` для `deliver`) и совпадение `order.courier_id == request.courier_id` (иначе `409`). Получить `ts = clock_timestamp()`. При `deliver` в той же транзакции обновить `shifts.last_released_at = ts`, `orders.status = 'delivered'`, `orders.updated_at = ts`, вызвать `record_status_change` и вставить `order.delivered` в `outbox`.
6. **Отмена (`cancel`):** прочитать `zone_id` и `courier_id` заказа. Если `courier_id` не `NULL`, блокируем `зона → открытая смена курьера → заказ`. Если первично `courier_id` был `NULL`, блокируем `зона → заказ`; если после блокировки заказ оказался уже `assigned`, откатываем попытку и повторяем в порядке `зона → смена → заказ` (до 3 попыток, как требует `courier-matching`). При `assigned → cancelled` сохраняем `courier_id`, обновляем `shifts.last_released_at = ts`, пишем `order_status_history` и `outbox` (`order.cancelled`).

---

## Контракт REST API

### Общие правила пагинации, фильтрации и ошибок

- **Единая пагинация (вариант А, предварительно поддержан PM)** для **всех** списочных маршрутов (`/clients`, `/couriers`, `/zones`, `/shifts`, `/orders`):
  - Query-параметры: `limit` (целое `1..100`, по умолчанию `20`), `offset` (целое `>= 0`, по умолчанию `0`).
  - Единый формат ответа:
    ```json
    {
      "items": [],
      "total": 0,
      "limit": 20,
      "offset": 0
    }
    ```
  - В рамках этой задачи обновляются существующие тесты `tests/test_foundation.py` под единый формат списков справочников.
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
    - `INACTIVE_ENTITY` — попытка открыть смену/создать заказ для неактивной зоны или открыть смену для неактивного курьера;
    - `DUPLICATE_VALUE` — дубликат `phone` или `code`;
    - `ENTITY_IN_USE` — удаление справочника, на который ссылаются заказы/смены;
    - `LOCK_TIMEOUT` — таймаут ожидания блокировки PostgreSQL (`LockNotAvailable`).
  - `422 Unprocessable Entity` — ошибки валидации входных данных (пустой/пробельный адрес, `weight_kg <= 0`, невалидный `priority`/`transport_type`, `limit < 1` или `limit > 100`, неверный тип поля).
  - `503 Service Unavailable` — `STATEMENT_TIMEOUT`: превышение времени выполнения SQL-запроса (`QueryCanceled`).

### 1. Справочники (`/clients`, `/couriers`, `/zones`)

- `POST /clients` — `{"name": "Иван Петров", "phone": "+79990001122", "email": "ivan@example.com"}` (`phone`, `email` опциональны).
- `GET /clients` — фильтры: `q` (подстрока по имени/телефону), `limit`, `offset`. Ответ: `{items, total, limit, offset}`.
- `GET /clients/{id}`, `PATCH /clients/{id}`, `DELETE /clients/{id}`.
- `POST /couriers` — `{"name": "Алексей", "phone": "+79990002233", "transport_type": "bike", "is_active": true}` (`phone` опционален, `transport_type` по умолчанию `"foot"`, `is_active` по умолчанию `true`).
- `GET /couriers` — фильтры: `is_active`, `transport_type`, `q`, `limit`, `offset`. Ответ: `{items, total, limit, offset}`.
- `GET /couriers/{id}`, `PATCH /couriers/{id}` (включая мягкую деактивацию `is_active: false`), `DELETE /couriers/{id}`.
- `POST /zones` — `{"name": "Центр", "code": "CENTER", "description": "Центральный район", "is_active": true}` (`code`, `description` опциональны, `is_active` по умолчанию `true`).
- `GET /zones` — фильтры: `is_active`, `code`, `q`, `limit`, `offset`. Ответ: `{items, total, limit, offset}`.
- `GET /zones/{id}`, `PATCH /zones/{id}` (включая деактивацию `is_active: false` в drain mode), `DELETE /zones/{id}`.

### 2. Смены (`/shifts`)

- `POST /shifts` — открыть смену.
- `GET /shifts` — список смен. Фильтры: `courier_id`, `zone_id`, `is_open` (`true`/`false`), `limit`, `offset`. Сортировка: `opened_at DESC, id DESC`.
- `GET /shifts/{shift_id}` — получить смену по ID.
- `POST /shifts/{shift_id}/close` — закрыть открытую смену.

### 3. Заказы и переходы (`/orders`)

- `POST /orders` — создать заказ.
- `GET /orders` — список заказов. Фильтры: `status` (допускает повтор параметра, напр. `?status=created&status=assigned`), `zone_id`, `client_id`, `courier_id`, `priority`, `created_from` (ISO 8601), `created_to` (ISO 8601), `sort_by` (`created_at` | `updated_at` | `id`, по умолчанию `created_at`), `sort_order` (`asc` | `desc`, по умолчанию `desc`), `limit`, `offset`.
- `GET /orders/{order_id}` — получить заказ по ID.
- `PATCH /orders/{order_id}` — изменить характеристики отправления (`address`, `weight_kg`, `priority`, `delivery_fee`, `recipient_name`, `recipient_phone`, `comment`) в статусе `created`. Передача `zone_id` → `409 ZONE_CHANGE_FORBIDDEN` (`API-11`).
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
  "weight_kg": 2.5,
  "priority": "urgent",
  "delivery_fee": 350.00,
  "recipient_name": "Мария Соколова",
  "recipient_phone": "+79995554433",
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
  "weight_kg": 2.5,
  "priority": "urgent",
  "delivery_fee": 350.0,
  "recipient_name": "Мария Соколова",
  "recipient_phone": "+79995554433",
  "comment": "Домофон 12",
  "status": "created",
  "created_at": "2026-12-14T08:05:00.000000Z",
  "updated_at": "2026-12-14T08:05:00.000000Z"
}
```

### Список заказов с фильтрацией и пагинацией — `GET /orders?zone_id=2&status=assigned&priority=urgent&limit=10&offset=0`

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
      "weight_kg": 2.5,
      "priority": "urgent",
      "delivery_fee": 350.0,
      "recipient_name": "Мария Соколова",
      "recipient_phone": "+79995554433",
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
  "weight_kg": 2.5,
  "priority": "urgent",
  "delivery_fee": 350.0,
  "recipient_name": "Мария Соколова",
  "recipient_phone": "+79995554433",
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
  "weight_kg": 2.5,
  "priority": "urgent",
  "delivery_fee": 350.0,
  "recipient_name": "Мария Соколова",
  "recipient_phone": "+79995554433",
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
| `order.created` | **Да** | `event_id`, `occurred_at`, `zone_id`, `order_id`, `client_id`, `priority`, `weight_kg`, `delivery_fee`, `previous_status: null`, `new_status: "created"` |
| `order.in_transit` | Нет | `event_id`, `occurred_at`, `zone_id`, `order_id`, `courier_id`, `previous_status: "assigned"`, `new_status: "in_transit"` |
| `order.delivered` | **Да** | `event_id`, `occurred_at`, `zone_id`, `order_id`, `courier_id`, `shift_id`, `previous_status: "in_transit"`, `new_status: "delivered"` |
| `order.cancelled` | **Да** (если `previous_status == "assigned"`) | `event_id`, `occurred_at`, `zone_id`, `order_id`, `courier_id` (`null` или ID), `shift_id` (`null` или ID), `previous_status`, `new_status: "cancelled"`, `reason` |

Конкретные имена событий и формат хранения (`outbox`) подтверждены программистом 2 ([`outbox-events.md`](outbox-events.md)).

> **Совместимость с валидатором зоны 2 (`delivery/event_log/models/event.py`):** без изменения контракта зоны 2 при `NULL` в БД для опциональных `orders.weight_kg` и `orders.delivery_fee` в `payload` события `order.created` передаётся `Decimal("0")`, а при `reason is None` в `order.cancelled` передаётся `""` (в `order_status_history.reason` сохраняется `NULL`).

---

## Сценарии и проверки

Проверки выполняются на чистой тестовой PostgreSQL 17 после применения полной цепочки миграций (включая `outbox` и `courier-matching`):

| Проверка | Сценарий и ожидаемый результат |
|---|---|
| **API-01** | Применить миграции на чистой БД; создать клиента, курьера (с `transport_type`), зону (с `code`), открыть смену, создать заказ (с `weight_kg`, `priority`, `delivery_fee`), прочитать/отредактировать, удалить неиспользуемый справочник; перезапустить приложение и убедиться в сохранности данных. |
| **API-02** | Создать заказ с пустым/пробельным адресом (`422`), `weight_kg <= 0` (`422`) и неизвестной зоной (`404`); запросить несуществующий заказ (`404`); подтвердить `deliver` из `created` (`409`); вызвать `pickup` от имени другого курьера (`409`). Состояние, `order_status_history` и `outbox` не меняются. |
| **API-03 (unit)** | Проверить все разрешённые переходы (`created → assigned → in_transit → delivered`, `created/assigned → cancelled`) и запрещённые (включая переходы из `delivered` и `cancelled`). |
| **Фильтрация, пагинация, история** | Проверить единый формат `{items, total, limit, offset}` для `/clients`, `/couriers`, `/zones`, `/shifts`, `/orders`; проверить фильтры `zone_id`, `status`, `courier_id`, `priority`, `created_from`/`created_to`. Проверить, что `GET /orders/{id}/history` возвращает полную хронологию, включая системный переход `created → assigned`. |
| **Деактивация курьера и зоны** | Деактивировать курьера с открытой сменой и активным заказом: активный заказ завершается, смена закрывается, но новая смена даёт `409 INACTIVE_ENTITY`, а `match_one` не назначает этому курьеру новый заказ. Деактивировать зону: новые заказы и смены дают `409 INACTIVE_ENTITY`, но уже созданный `created`-заказ назначается и доводится до `delivered`. |
| **API-05 (закрытие смены)** | Попытаться закрыть смену курьера с активным заказом (`assigned` и `in_transit`) → `409 SHIFT_HAS_ACTIVE_ORDER`. Проверить конкурентную гонку `POST /shifts/{id}/close` против `match_one` в обоих порядках через `pg_blocking_pids`. |
| **API-06 (откат outbox)** | Принудительно вызвать ошибку `INSERT` в реальный `outbox` внутри `POST /orders`, `deliver`, `cancel` и `match_one` → откатываются заказ, `order_status_history`, `shifts.last_released_at` и `outbox`. |
| **API-07 (отмена vs назначение)** | Гонка `POST /orders/{id}/cancel` и `match_one` в обоих порядках: при первой отмене `courier_id = NULL` и нет назначения; при первом назначении отмена сохраняет `courier_id` и обновляет `shifts.last_released_at`. |
| **API-09 (отмена vs получение)** | Гонка `POST /orders/{id}/cancel` и `POST /orders/{id}/pickup` из `assigned` в обоих порядках: один переход успешен (`200`), второй получает `409`, в `order_status_history` и `outbox` ровно один переход. |
| **API-10 (освобождение)** | Проверить, что `deliver` и отмена из `assigned` обновляют `shifts.last_released_at` через `clock_timestamp()`, а отмена из `created` и `pickup` не меняют его. |
| **API-11 (запрет смены зоны)** | `PATCH /orders/{id}` с новым `zone_id` в `created` и `assigned` возвращает `409 ZONE_CHANGE_FORBIDDEN`; заказ, история и `outbox` не меняются. |

---

## Решения для PM

Все пункты ниже требуют первичного согласования Владислава Колмогорцева (по разделу «Что согласовать с Владиславом» в [AGENTS.md](../../AGENTS.md)):

1. **Расширение сущностей предметной модели:** добавить `phone`/`email`/`created_at` в `clients`; `phone`/`transport_type` (`foot`/`bike`/`scooter`/`car`)/`is_active`/`created_at` в `couriers`; `code`/`description`/`is_active`/`created_at` в `zones`; `weight_kg`/`priority`/`delivery_fee`/`recipient_name`/`recipient_phone`/`comment`/`updated_at` в `orders`. *Влияние:* модель отражает реальную службу доставки с сохранением 3НФ и заделом под будущие усложнения (приоритет, ограничения по весу/транспорту, аналитика выручки).
2. **Единая пагинация (вариант А):** все списки (`/clients`, `/couriers`, `/zones`, `/shifts`, `/orders`) возвращают `{items, total, limit, offset}` с обновлением `tests/test_foundation.py`. *Влияние:* единый предсказуемый контракт для Swagger UI и симулятора зоны 3.
3. **Правила деактивации курьеров и зон:** для курьеров — мягкая деактивация (активный заказ завершается, новые смены запрещены с `409`, `match_one` исключает курьеров с `is_active = false`); для зон — режим доработки очереди (новые заказы/смены запрещены с `409`, существующая очередь дорабатывается `match_one`). *Влияние:* исключает зависшие заказы при закрытии зоны и позволяет экстренно отключать курьеров; требует учёта `couriers.is_active = true` в `match_one`.
4. **Таблица истории статусов (`order_status_history`) и интеграция с `match_one`:** единая функция `record_status_change(cursor, ...)` записывает каждый переход (включая `created → assigned` в `match_one` с `actor_type = 'system'`) в той же транзакции PostgreSQL и с тем же `clock_timestamp()`, что и `outbox`; просмотр через `GET /orders/{id}/history`. *Влияние:* полная и атомарная история переходов в 3НФ.
5. **Вынос пользователей, авторизации и RBAC в отдельную задачу:** не включать аутентификацию в текущий PR, оформить отдельной спецификацией `auth-rbac` после согласования базового API и симулятора. *Влияние:* сохраняет разумный размер PR и не блокирует работу зоны 3.
6. **Контракт переходов, ошибок и событий `outbox`:** маршруты `/shifts`, `/shifts/{id}/close`, `/orders/{id}/pickup`, `/deliver`, `/cancel`, единый формат ошибок `{error: {code, message, details}}`, коды `409`, и 6 бизнес-событий (`shift.opened`, `shift.closed`, `order.created`, `order.in_transit`, `order.delivered`, `order.cancelled`). *Влияние:* задаёт стабильный интерфейс для симулятора зоны 3 и шины событий зоны 2.

---

## Решения и согласования

Статус: редакция 3 подтверждена к реализации 20 декабря 2026 года.

| Кто | Что подтвердить | Ссылка / коммит |
|---|---|---|
| Программист 1 | Редакцию 3, расширение модели, правила деактивации, архитектуру слоёв, контракты API, ответы на 5 вопросов и план проверок. | Подтверждено 20.12.2026 (Issue #33) |
| Программист 2 | Схему и `revision` миграции `outbox`, имена и payload событий, интерфейс записи, цепочку миграций. | Подтверждено 14.12.2026 ([`outbox-events.md`](outbox-events.md), коммит `bd1cdf9`) |
| Программист 3 | Контракт фильтрации заказов (`{items, total, limit, offset}`, `sort_by=id`, `sort_order=asc`) и маршрутов `pickup`/`deliver`/`409` для симулятора, состав событий для аналитики. | Подтверждено ([`delivery-simulator.md`](delivery-simulator.md), ред. 3 от 15.12.2026; PR #7; [`delivery-analytics.md`](https://github.com/FEFU-team/Delivery_System/blob/feature/agent-3/delivery-analytics/docs/specs/delivery-analytics.md)) |
| Владислав Колмогорцев | Шесть решений для PM (редакция 2) и архитектуру слоёв #15. | Согласовано 14.12.2026 ([`09afea0`](https://github.com/FEFU-team/Delivery_System/commit/09afea09e83ebb9fe0177e46fc1149553bc9a15b)) и 18.12.2026 ([`entity-layers.md`](entity-layers.md#решения-и-согласования)) |

## Связанные спецификации

[Outbox и контракт событий](outbox-events.md) · [Подбор курьера](courier-matching.md) · [Симулятор доставки](delivery-simulator.md) · [Архитектура слоёв](entity-layers.md)

Порядок миграций Alembic: `0001_foundation` → `0002_outbox` → `0003_courier_matching` → `0004_orders_shifts_api`.
