# Схема PostgreSQL для шага 1

Диаграмма соответствует [миграции `0001_foundation`](../migrations/versions/0001_foundation.py) и показывает пять предметных таблиц.

```mermaid
erDiagram
    clients ||..o{ orders : "клиент заказа"
    zones ||..o{ orders : "зона заказа"
    couriers |o..o{ orders : "курьер заказа"
    couriers ||..o{ shifts : "курьер смены"
    zones ||..o{ shifts : "зона смены"

    clients {
        integer id PK
        text name
    }
    couriers {
        integer id PK
        text name
    }
    zones {
        integer id PK
        text name
    }
    shifts {
        integer id PK
        integer courier_id FK
        integer zone_id FK
        timestamptz opened_at
        timestamptz closed_at "NULL у открытой смены"
    }
    orders {
        integer id PK
        integer client_id FK
        integer zone_id FK
        integer courier_id FK "Допускает NULL по правилам статуса"
        text address
        text status
        timestamptz created_at
    }
```

У каждого заказа ровно один клиент и одна зона, а курьеров — ноль или один. У каждой смены ровно один курьер и одна зона. Со стороны справочников каждая связь допускает от нуля до многих записей. У курьера может быть много смен за всё время. Частичный уникальный индекс `one_open_shift` ограничивает открытые смены одной на `courier_id` независимо от зоны.

У заказа в статусе `created` значение `courier_id` равно `NULL`. Для `assigned`, `in_transit` и `delivered` нужна ссылка на существующего курьера. Статус `cancelled` допускает оба варианта.

## Третья нормальная форма

В каждом справочнике имя зависит от первичного ключа `id` своей записи. У смены её курьер, зона и времена открытия и закрытия зависят от `shifts.id`. У заказа его клиент, зона, курьер, адрес доставки, статус и время создания зависят от `orders.id`. Одноколоночные ключи исключают частичные зависимости.

Имя клиента, имя курьера и название зоны определяются ключами соответствующих справочников. Если хранить их в заказе, например, название зоны зависело бы от `orders.id` через `zone_id`. Хранение этих имён в справочниках устраняет транзитивную зависимость и позволяет переименовать зону одним изменением.
