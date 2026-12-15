# Outbox и контракт событий

- Ответственный программист — 2.
- Стык с зоной 1 одобрен ForesterNo1 в [PR #7](https://github.com/FEFU-team/Delivery_System/pull/7); подтверждение зоны 3 ещё ожидается.
- PM согласовал пункты 1–4 раздела «Решения для PM».
- Редакция 1. Реализация и исправление сериализации `Decimal` подготовлены к повторной проверке в [PR #7](https://github.com/FEFU-team/Delivery_System/pull/7); добавлена интеграционная проверка атомарной записи.

## Цель

Добавить таблицу `outbox` для атомарной записи бизнес-событий вместе с изменениями PostgreSQL и журнал валидных событий, принятых Consumer. Зафиксировать общий контракт событий, чтобы API и подбор зоны 1 могли записывать их, Consumer — обрабатывать, а ETL зоны 3 — читать журнал.

Первый этап включает спецификацию, миграцию `0002_outbox` и функцию записи. Producer, Consumer, повторы, Compose и CI относятся к следующим задачам зоны 2.

## Границы и контракты

### Цепочка миграций

Добавляется `migrations/versions/0002_outbox.py` с `revision = "0002_outbox"` и `down_revision = "0001_foundation"`. Последующие миграции зоны 1 должны ссылаться на эту revision. Предлагаемая цепочка: `0001_foundation → 0002_outbox → courier-matching → orders-shifts-api`. Перед реализацией проверяется фактический граф миграций удалённых веток.

### Таблица `outbox`

Одна строка — исходящее событие, записанное в той же транзакции, что и бизнес-изменение.

| Поле | Тип | Ограничения и смысл |
|---|---|---|
| `id` | `bigint` | `GENERATED ALWAYS AS IDENTITY PRIMARY KEY`; монотонный порядок выдачи идентификаторов для выборки Producer. |
| `event_id` | `uuid` | `NOT NULL UNIQUE`; UUID события для идемпотентности и сквозной корреляции. |
| `schema_version` | `integer` | `NOT NULL DEFAULT 1`. |
| `event_type` | `text` | `NOT NULL`; тип из списка ниже. |
| `zone_id` | `integer` | `NOT NULL`; зона события. Внешний ключ требует решения PM. |
| `occurred_at` | `timestamptz` | `NOT NULL`; время бизнес-операции. |
| `payload` | `jsonb` | `NOT NULL`; специфичные поля события без полей конверта. |
| `created_at` | `timestamptz` | `NOT NULL DEFAULT clock_timestamp()`; время записи. |
| `published_at` | `timestamptz` | NULL до подтверждения Kafka; Producer заполнит после подтверждения брокера. |

Создаётся частичный индекс `ON outbox (id) WHERE published_at IS NULL`. Producer выбирает неотправленные строки по `ORDER BY id`; UUID `event_id` не задаёт порядок. Поля конверта не дублируются в `payload`: Producer собирает JSON из колонок и payload. Если зоны 1 или 3 требуют полный JSON-конверт внутри payload, формат согласуется до реализации.

Предлагается не создавать внешний ключ `zone_id` на `zones(id)`, чтобы сохранять исторические события независимо от справочника. Это решение вынесено на согласование PM.

### Журнал Consumer `event_log`

| Поле | Тип | Ограничения и смысл |
|---|---|---|
| `event_id` | `uuid` | Первичный ключ; ключ идемпотентности и дедупликации ETL. |
| `schema_version` | `integer` | `NOT NULL`; версия проверенного конверта. |
| `event_type` | `text` | `NOT NULL`. |
| `zone_id` | `integer` | `NOT NULL`; зона события. |
| `occurred_at` | `timestamptz` | `NOT NULL`; время события. |
| `payload` | `jsonb` | `NOT NULL`; специфичные поля события. |
| `received_at` | `timestamptz` | `NOT NULL DEFAULT clock_timestamp()`; время первой записи Consumer. |

`event_log` хранит один экземпляр каждого валидного события по `event_id`. Повторная доставка не создаёт вторую запись и не меняет исходную. Невалидное сообщение не попадает в журнал; Consumer пишет причину в лог. Повторяющиеся колонки конверта намеренны: они дают ETL стабильные поля Extract, а `payload` остаётся только данными события. Это журнал событий, а не предметная таблица 3НФ. Срок хранения и очистка не входят в задачу.

### JSON-событие версии 1

Kafka-сообщение — JSON-объект с полями конверта на верхнем уровне. Пример `order.created`:

```json
{
  "schema_version": 1,
  "event_id": "UUID",
  "event_type": "order.created",
  "occurred_at": "2026-12-14T08:05:00Z",
  "zone_id": 1,
  "order_id": 42,
  "client_id": 5,
  "priority": "urgent",
  "weight_kg": 2.5,
  "delivery_fee": 350.0,
  "previous_status": null,
  "new_status": "created"
}
```

`occurred_at` сериализуется как UTC ISO 8601. В `payload` таблиц хранятся перечисленные ниже поля события без `schema_version`, `event_id`, `event_type`, `occurred_at` и `zone_id`.

| `event_type` | Обязательные поля `payload` | Запускает подбор? |
|---|---|---|
| `order.created` | `order_id`, `client_id`, `priority`, `weight_kg`, `delivery_fee`, `previous_status: null`, `new_status: "created"` | Да |
| `order.assigned` | `order_id`, `courier_id`, `shift_id`, `previous_status: "created"`, `new_status: "assigned"` | Нет |
| `order.in_transit` | `order_id`, `courier_id`, `previous_status: "assigned"`, `new_status: "in_transit"` | Нет |
| `order.delivered` | `order_id`, `courier_id`, `shift_id`, `previous_status: "in_transit"`, `new_status: "delivered"` | Да |
| `order.cancelled` | `order_id`, `courier_id`, `shift_id`, `previous_status`, `new_status: "cancelled"`, `reason`; `courier_id` и `shift_id` равны `null`, если заказ отменён до назначения | Только если `previous_status == "assigned"` |
| `shift.opened` | `shift_id`, `courier_id` | Да |
| `shift.closed` | `shift_id`, `courier_id` | Нет |

Поля `order_id`, `courier_id` и `shift_id` позволяют зоне 3 связывать переходы заказа и смены при расчёте ожидания и доставки. `order.assigned` включает `event_id` в общий конверт и возвращаемый результат `match_one`; это один и тот же UUID.
### Интерфейс записи

Модуль `delivery/outbox.py` предоставляет:

```python
insert_outbox_event(
    cursor,
    *,
    event_type,
    zone_id,
    payload,
    occurred_at,
    event_id=None,
)
```

Функция использует переданный открытый `psycopg2` cursor, не открывает соединение и не выполняет `commit()`. Если `event_id` отсутствует, создаёт UUID; возвращает UUID записи. Значения `Decimal` сериализуются как точные JSON-числа (не строки и не значения с потерей точности через `float`). Ошибка вставки передаётся вызывающему коду, чтобы его транзакция отменила и бизнес-изменение, и событие.

### Границы зон

Зона 1 вызывает функцию записи в своей транзакции; состав полей события и последовательность миграций сверяются с её ветками. Зона 2 владеет outbox, event_log и Kafka. Зона 3 читает журнал по согласованному контракту и использует уникальный `event_id` для дедупликации. Эта задача не меняет API, подбор, симулятор, Airflow или ClickHouse.

## Сценарии и проверки

1. На чистой тестовой PostgreSQL применить миграции до head. `0002_outbox` создаёт обе таблицы и частичный индекс; повторный запуск Alembic проходит без изменений.
2. В одной тестовой транзакции создать заказ и вызвать функцию тем же cursor с полным `order.created` payload, включая `weight_kg` и `delivery_fee` типа `Decimal`. После commit сохраняются и заказ, и событие; денежные и весовые значения остаются JSON-числами с точным десятичным значением.
3. Передать UUID и проверить его возврат и сохранение. Вызвать функцию без UUID и проверить созданный идентификатор, тип, зону, время и JSON payload.
4. Принудительно вызвать ошибку вставки outbox: ошибка выходит вызывающему коду, rollback отменяет бизнес-изменение. Функция сама транзакцию не фиксирует.
5. Проверить, что новая строка имеет `published_at IS NULL` и соответствует частичному индексу. Обновление `published_at` остаётся обязанностью Producer.
6. Для `event_log` проверить уникальность `event_id`: второй экземпляр не создаёт новую строку. Точный SQL конфликта описывается в спецификации Consumer.
7. Сверить JSON-конверт, имена событий и поля с программистами 1 и 3. Полный поток Kafka и восстановление проверяются отдельно по EVT-01–EVT-04, EVT-06 и EVT-07.

## Решения для PM

1. **Триггеры подбора.** Утвердить `order.created`, `order.delivered`, `shift.opened` и `order.cancelled` при `previous_status == "assigned"` как триггеры; остальные перечисленные типы подбор не запускают. Это определяет поведение Consumer, стык с API зоны 1 и приёмку EVT-02.
2. **Общий формат событий и схема журнала.** Утвердить версию 1 с общим конвертом верхнего уровня Kafka JSON, отдельными колонками для полей конверта в `event_log` и `event_id` как уникальным ключом. Это задаёт запись для зоны 1 и стабильный Extract для зоны 3. Состав специфичных полей дополнительно подтверждают программисты 1 и 3.
3. **Поведение при сбоях.** Утвердить отсутствие ACK при ошибке журнала или подбора; повторная доставка идемпотентна по `event_id`, но подбор повторяется после уже сделанной записи журнала, если предыдущее выполнение оборвалось. Producer отмечает `published_at` только после подтверждения Kafka. Ошибка обработки временно задерживает дальнейшие сообщения partition; это покрывает EVT-04, EVT-06 и EVT-07.
4. **Внешний ключ на зону.** Утвердить хранение `zone_id` без FK в outbox и журнале, чтобы исторические события оставались после изменения справочника. Это влияет на удаление зон и проверку целостности; альтернативный вариант — FK с ограничением удаления.

## Решения и согласования

- Программист 1 / ForesterNo1: стык, миграция и контракт `insert_outbox_event` одобрены в [PR #7](https://github.com/FEFU-team/Delivery_System/pull/7).
- Программист 2: редакция 1 реализована в [PR #7](https://github.com/FEFU-team/Delivery_System/pull/7); исправление сериализации и интеграционный тест подготовлены к повторной проверке PM.
- Уточнение согласовано с программистом-исполнителем: сериализовать `Decimal` как точное JSON-число и проверять совместный commit заказа и события; замечание оставлено Владиславом в [PR #7](https://github.com/FEFU-team/Delivery_System/pull/7).
- Программист 3: ожидается подтверждение колонок `event_log`, полезной нагрузки и использования `event_id` в ETL.

Согласовано Владислав Колмогорцев

14 декабря 2026 года согласованы все четыре решения редакции 1 (`bd1cdf9`). Замечаний по спецификации нет. Реализацию и результаты проверок Владислав рассмотрит в открытом PR в `develop`.

## Связанные спецификации

[Подбор курьера](https://github.com/FEFU-team/Delivery_System/blob/842c945b200dae1633dff6ea8107eba6578e644f/docs/specs/courier-matching.md) · [API заказов и смен](https://github.com/FEFU-team/Delivery_System/blob/09afea09e83ebb9fe0177e46fc1149553bc9a15b/docs/specs/orders-shifts-api.md)
