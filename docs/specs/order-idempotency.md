# Зона 1 · Идемпотентность создания заказа (`POST /orders`)

- Ответственный программист: Родион (`@ForesterNo1`, зона 1, [issue #35](https://github.com/FEFU-team/Delivery_System/issues/35))
- Ветка: `feature/agent-1/order-idempotency` (создана от `develop` `c53e301`); целевая ветка PR — `develop` (реализация поверх API заказов из [#33](https://github.com/FEFU-team/Delivery_System/issues/33) / [PR #43](https://github.com/FEFU-team/Delivery_System/pull/43))
- Согласование программиста — подтверждено 29 декабря 2026 года ([комментарий в #35](https://github.com/FEFU-team/Delivery_System/issues/35#issuecomment-8157343961))
- Согласование смежной зоны — требуется от Лёши (`@fluoixcore`, [#39](https://github.com/FEFU-team/Delivery_System/issues/39), симулятор клиентов) по контракту заголовка `Idempotency-Key`, ответа `200 OK` при повторе и ошибки `409 IDEMPOTENCY_KEY_CONFLICT`
- Согласование PM — требуется по [AGENTS.md](../../AGENTS.md#что-согласовать-с-владиславом) в части расширения общего контракта `POST /orders` (новый заголовок и статус `200 OK` при повторе) и новой таблицы в БД

## Цель

Исключить повторное создание заказа и дублирование события `order.created` при повторной отправке `POST /orders` (например, после сетевого тайм-аута или потери ответа) за счёт опционального HTTP-заголовка `Idempotency-Key` в рамках одного клиента (`client_id`).

Принцип реализации — минимальный объём изменений (~300–400 строк вместе с миграцией и тестами), без новых пакетов сущностей и без изменения существующего поведения `POST /orders` без заголовка.

## Ответы на обязательные вопросы

Ответы получены от Родиона (`@ForesterNo1`) 29 декабря 2026 года:

1. **Обязательность и формат заголовка:** `Idempotency-Key` опционален (запросы без заголовка создают новый заказ, как в `#33`). Если заголовок передан, выполняется `strip()`; пустая/пробельная строка или длина `> 128` символов отклоняются с `422 VALIDATION_ERROR`.
2. **Ответ при повторе:** при совпадении `(client_id, Idempotency-Key)` и исходных данных возвращается **`200 OK`** и актуальный `OrderResponse` исходного заказа (с исходным `id`). Сравнение при повторе всегда идёт по исходному запросу создания, даже если заказ позже обновили через `PATCH` или назначили курьера.
3. **Сравнение данных и конфликт:** сравнивается `SHA-256` от канонического JSON всех валидированных полей `OrderCreateRequest` (с нормализацией `Decimal` до 2 знаков после запятой и сортировкой ключей). При том же ключе и других данных возвращается **`409 IDEMPOTENCY_KEY_CONFLICT`** в общем формате `{"error": {"code", "message", "details"}}`.
4. **Хранение, конкурентность и откат:** отдельная таблица `order_idempotency_keys` (`PRIMARY KEY (client_id, idempotency_key)`) в миграции `0005_order_idempotency.py`. Запись ключа выполняется в одной транзакции с `orders`, `order_status_history` и `outbox`. При конкурентных запросах конфликт первичного ключа сериализует их в PostgreSQL; при откате первой транзакции ключ также откатывается, и повтор успешно создаёт заказ.
5. **Контракты и согласования:** события `outbox`/Kafka и симулятор курьеров (`#18`) не меняются; новый заголовок и ответы `POST /orders` согласуются с Лёшей (`#39`) и PM (`@vladStar223`).
6. **Проверки и ветка:** набор автотестов на PostgreSQL 17 по 7 сценариям (ниже); спецификация ведётся в `feature/agent-1/order-idempotency` от `develop`, реализация выполняется компактным PR поверх `#33`.

## Границы и контракты

### HTTP API (`delivery/api.py`)

Изменяется только маршрут `POST /orders`:

| Условие | HTTP-статус | Ответ |
|---|---|---|
| Без заголовка `Idempotency-Key` | `201 Created` | Новый `OrderResponse` (поведение `#33` без изменений) |
| Новый `(client_id, Idempotency-Key)` | `201 Created` | Новый `OrderResponse` |
| Повтор `(client_id, Idempotency-Key)` с эквивалентным телом | `200 OK` | Актуальный `OrderResponse` исходного заказа |
| Повтор `(client_id, Idempotency-Key)` с изменённым телом | `409 Conflict` | `{"error": {"code": "IDEMPOTENCY_KEY_CONFLICT", "message": ..., "details": {"client_id": ..., "idempotency_key": ...}}}` |
| Пустой/пробельный или длиннее 128 символов `Idempotency-Key` | `422 Unprocessable Entity` | `{"error": {"code": "VALIDATION_ERROR", ...}}` |
| Ошибка бизнес-валидации (`404` клиент/зона, `409 INACTIVE_ENTITY`) или сбой `outbox` | `404` / `409` / `500` | Транзакция откатывается, ключ не сохраняется |

### Канонический хеш запроса (`request_hash`)

Вычисляется по валидированному `OrderCreateRequest` (все 9 полей: `client_id`, `zone_id`, `address`, `weight_kg`, `priority`, `delivery_fee`, `recipient_name`, `recipient_phone`, `comment`):
- `weight_kg` и `delivery_fee` при непустом значении приводятся к строке с фиксированной точностью 2 знака (`f"{value:.2f}"`), чтобы `1.5`, `"1.5"` и `"1.50"` давали один хеш;
- сериализация через `json.dumps(..., sort_keys=True, separators=(",", ":"), ensure_ascii=False)` и `hashlib.sha256(...).hexdigest()` (64 hex-символа).

### Схема БД (миграция `0005_order_idempotency.py`)

`down_revision = "0004_orders_shifts_api"`. Добавляется одна таблица `order_idempotency_keys` и чистый `downgrade()`:

```sql
CREATE TABLE order_idempotency_keys (
    client_id integer NOT NULL REFERENCES clients (id),
    idempotency_key text NOT NULL
        CONSTRAINT order_idempotency_key_valid
            CHECK (
                idempotency_key ~ '[^[:space:]]'
                AND length(idempotency_key) <= 128
            ),
    request_hash text NOT NULL
        CONSTRAINT order_idempotency_request_hash_len
            CHECK (length(request_hash) = 64),
    order_id integer NOT NULL REFERENCES orders (id),
    created_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (client_id, idempotency_key)
);
```

**Обоснование 3НФ:**
- Первичный ключ — `(client_id, idempotency_key)` (гарантирует независимость ключей разных клиентов и уникальность ключа внутри клиента).
- Неключевые атрибуты `request_hash`, `order_id`, `created_at` функционально и нетранзитивно зависят от всего составного ключа `(client_id, idempotency_key)`.
- Хранение `request_hash` намеренно фиксирует отпечаток исходного запроса создания: даже если поля в `orders` позже изменятся через `PATCH /orders/{id}`, проверка повтора остаётся консистентной.

### Слои и транзакционная логика

Новые пакеты сущностей не создаются — изменения локализованы внутри существующего пакета `delivery/orders/` и `delivery/api.py`:

- `delivery/orders/repositories/postgres.py` — 2 функции: `get_idempotency_record(cursor, client_id, idempotency_key)` и `insert_idempotency_record(cursor, client_id, idempotency_key, request_hash, order_id, created_at)`.
- `delivery/orders/services/creation.py`:
  - `compute_order_request_hash(data: OrderCreateRequest) -> str`;
  - `create_order_with_idempotency(data: OrderCreateRequest, idempotency_key: str | None = None) -> tuple[OrderResponse, bool]` (возвращает `(order, created)`);
  - существующая функция `create_order(data: OrderCreateRequest) -> OrderResponse` сохраняет прежнюю сигнатуру (делегирует в `create_order_with_idempotency(data)[0]`).
- **Порядок выполнения при переданном `idempotency_key`:**
  1. В транзакции проверяется `get_idempotency_record`. Если запись найдена — сравнивается `request_hash` (совпал → возврат `(get_order(order_id), False)` с `200 OK`; не совпал → `409 IDEMPOTENCY_KEY_CONFLICT`).
  2. Если записи нет — выполняются прежние проверки (`client_exists`, `lock_zone`, активность зоны), затем в той же транзакции `insert_order`, `record_status_change`, `insert_outbox_event` и `insert_idempotency_record`.
  3. **Конкурентные запросы:** при одновременном `POST /orders` с тем же `(client_id, idempotency_key)` PostgreSQL сериализует второй `INSERT` на `order_idempotency_keys_pkey`. Если первая транзакция коммитится — вторая получает `UniqueViolation` (автоматический `rollback` дублей `orders`, `order_status_history` и `outbox`), после чего в отдельной короткой транзакции читает сохранённую запись и возвращает `200 OK` (при равном хеше) либо `409 IDEMPOTENCY_KEY_CONFLICT` (при другом хеше). Если первая транзакция откатывается (например, сбой `outbox`) — ключ тоже откатывается, и второй или повторный запрос успешно создаёт заказ.

### Не входит в задачу

- TTL/фоновая очистка старых ключей идемпотентности.
- Идемпотентность других маршрутов (`POST /shifts`, `PATCH /orders/{id}` и т.д.).
- Изменение формата событий `outbox`/Kafka, симулятора курьеров и аналитики.

## Сценарии и проверки

Все проверки выполняются в `tests/test_order_idempotency.py` (unit-тесты хеширования/валидации + интеграционные тесты на реальной PostgreSQL 17):

1. **IDEM-01 (повтор с теми же данными):** два `POST /orders` с одним `(client_id, Idempotency-Key)` и эквивалентными данными (включая `weight_kg: 1.5` vs `"1.50"`) → первый `201`, второй `200` с тем же `id`; в БД 1 заказ, 1 запись `order_status_history`, 1 событие `order.created` в `outbox`.
2. **IDEM-02 (другой ключ):** повтор с тем же телом, но другим `Idempotency-Key` → `201` и новый `id`; в БД 2 заказа и 2 события.
3. **IDEM-03 (конфликт данных):** повтор с тем же `(client_id, Idempotency-Key)` и изменённым полем (например, `address` или `weight_kg`) → `409 IDEMPOTENCY_KEY_CONFLICT`; второй заказ и событие не создаются.
4. **IDEM-04 (независимость клиентов):** одинаковый `Idempotency-Key` у двух разных `client_id` → два `201` и два независимых заказа.
5. **IDEM-05 (конкурентность):** два одновременных `POST /orders` (через потоки и барьер) с одним `(client_id, Idempotency-Key)` → один `201`, один `200` с тем же `id` (и отдельно вариант с разными телами: один `201`, один `409`); в БД ровно 1 заказ, 1 запись истории и 1 событие `order.created`.
6. **IDEM-06 (откат и восстановление):** сбой записи в `outbox` (или `409 INACTIVE_ENTITY`) откатывает первую попытку; последующий `POST /orders` с тем же ключом возвращает `201` и создаёт заказ.
7. **IDEM-07 (обратная совместимость и валидация):** `POST /orders` без `Idempotency-Key` создаёт каждый раз новый заказ; пустой/пробельный или `> 128` символов `Idempotency-Key` → `422 VALIDATION_ERROR`.

Обязательные команды проверки: `python tools/check_layers.py`, `ruff check .`, `ruff format --check .`, `alembic upgrade head`, `pytest -q -ra tests`.

## Решения для PM

1. **HTTP-статус при идемпотентном повторе `POST /orders`:** предлагается возвращать **`200 OK`** с актуальным `OrderResponse` исходного заказа (при первом создании — `201 Created`), а при несовпадении тела — **`409 IDEMPOTENCY_KEY_CONFLICT`**. Влияет на клиентский контракт `POST /orders` (в т.ч. симулятор клиентов `#39`).
2. **Хранение ключей в отдельной таблице `order_idempotency_keys` (миграция `0005`):** предлагается отдельная таблица в 3НФ с `PRIMARY KEY (client_id, idempotency_key)` вместо добавления колонок в `orders`. Не меняет существующие таблицы и контракты аналитики/Kafka.

## Решения и согласования

| Участник | Что согласовано | Статус / ссылка |
|---|---|---|
| Родион (`@ForesterNo1`, зона 1) | Ответы на 6 вопросов по задаче #35 и подтверждение текущей редакции спецификации (29.12.2026) | [issue #35 comment](https://github.com/FEFU-team/Delivery_System/issues/35#issuecomment-8157343961) |
| Лёша (`@fluoixcore`, зона 2 / `#39`) | Контракт заголовка `Idempotency-Key`, ответ `200 OK` при повторе, `409 IDEMPOTENCY_KEY_CONFLICT` | Ожидается |
| Владислав Колмогорцев (`@vladStar223`, PM) | Решения 1–2 из раздела «Решения для PM» | Согласовано (Владислав Колмогорцев, 29.12.2026) — [issue #35 comment](https://github.com/FEFU-team/Delivery_System/issues/35#issuecomment-8174580152) |
