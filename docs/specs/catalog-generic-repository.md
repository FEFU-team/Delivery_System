# Зона 1 · Generic Repository и общий сервис для справочников

- Ответственный программист: Родион (зона 1, [issue #26](https://github.com/FEFU-team/Delivery_System/issues/26))
- Ветка: `feature/agent-1/catalog-generic-repository` (от `develop` `196c2b3`); целевая ветка PR — `develop`
- Согласование программиста — подтверждено 18 декабря 2026 года (Родион утвердил текущую редакцию в рабочем чате задачи)
- Согласование PM — не требуется: внутренний рефакторинг справочников зоны 1 по прямому замечанию Владислава Колмогорцева в [PR #24](https://github.com/FEFU-team/Delivery_System/pull/24#issuecomment-7841979264) и [issue #26](https://github.com/FEFU-team/Delivery_System/issues/26), без изменения маршрутов API, ответов, событий, схемы БД и проверки слоёв ([AGENTS.md](../../AGENTS.md#что-согласовать-с-владиславом))

## Цель

Убрать дублирование CRUD-кода в репозиториях и сервисах трёх справочников (`delivery/clients/`, `delivery/couriers/`, `delivery/zones/`) после [PR #24](https://github.com/FEFU-team/Delivery_System/pull/24):

1. Вынести общие типизированные CRUD-операции и преобразование строки БД в модель в `GenericCatalogRepository[T]` на базе allowlisted SQL из `delivery/_catalog.py`.
2. Вынести повторяющееся управление транзакцией и обработку доменных ошибок (`CatalogEntryNotFound`, `CatalogEntryInUse`) в базовый `CatalogService[TInput, TModel]`.
3. Сохранить отдельные модели (`Client`, `Courier`, `Zone`) и точки расширения для специфичных правил каждой сущности в её собственных `repositories/` и `services/`.
4. Сохранить публичные импорты, маршруты `/clients`, `/couriers`, `/zones`, ответы API, коды `201/200/204/404/409/422`, закрытый список разрешённых таблиц и все проверки `tools/check_layers.py`.

## Ответы на обязательные вопросы

Родион указал [issue #26](https://github.com/FEFU-team/Delivery_System/issues/26) как источник всех требований к задаче:

1. **Основной сценарий:** типизированный `GenericCatalogRepository[T]` переиспользует SQL из `delivery/_catalog.py` и собирает модель `T`; `CatalogService[TInput, TModel]` управляет транзакцией и ошибками; пакеты `clients`, `couriers`, `zones` задают свою таблицу, модель и при необходимости добавляют собственные правила.
2. **Границы и сохраняемое поведение:** меняются только `delivery/_catalog.py`, репозитории и сервисы `clients`, `couriers`, `zones` и тесты. Подбор курьера (`delivery/matching/`), заказы, outbox, схема БД, маршруты и коды `delivery/api.py` не меняются.
3. **Контракты и согласования:** внешние API, события и схема таблиц не затрагиваются, соседние зоны не меняются; задача поставлена Владиславом в #26.
4. **Ошибки и откаты:** неподдерживаемая таблица отклоняется `ValueError` (закрытый allowlist `{"clients", "couriers", "zones"}`); отсутствие записи → `CatalogEntryNotFound` → `404`; `ForeignKeyViolation` при удалении → откат транзакции в сервисе → `CatalogEntryInUse` → `409`; пустое имя → `422`.
5. **Проверки и тесты:** CRUD на всех трёх справочниках, `404`/`422`/`409` с проверкой сохранности данных после отказа (включая `clients`, `couriers`, `zones`), unit-тесты `GenericCatalogRepository` и `CatalogService`, `python tools/check_layers.py`, `ruff check .`, `ruff format --check .`, `pytest -q -ra tests`.

## Границы и контракты

### Архитектура решения

1. **`delivery/_catalog.py`** (внутренний модуль справочников, имя начинается с `_`, не является пакетом сущности в `tools/check_layers.py`):
   - `ALLOWED_TABLES = frozenset({"clients", "couriers", "zones"})` и параметризованные SQL-функции `insert_row`, `list_rows`, `get_row`, `update_row`, `delete_row`.
   - Доменные исключения `CatalogEntryNotFound(LookupError)` и `CatalogEntryInUse(RuntimeError)`.
   - `GenericCatalogRepository(Generic[TModel])`:
     - проверяет `table in ALLOWED_TABLES` при инициализации;
     - методы `insert(cursor, name) -> TModel`, `list_all(cursor) -> list[TModel]`, `get(cursor, entry_id) -> TModel | None`, `update(cursor, entry_id, name) -> TModel | None`, `delete(cursor, entry_id) -> TModel | None`;
     - единый метод `_to_model(row) -> TModel` для сборки модели `self._model(id=row[0], name=row[1])`;
     - не открывает соединения и не вызывает `commit()` / `rollback()`.
   - `CatalogService(Generic[TInput, TModel])`:
     - принимает `repository: GenericCatalogRepository[TModel]`, `entity_name: str`, `db_connect = connect`;
     - методы `create(data) -> TModel`, `list_all() -> list[TModel]`, `get(entry_id) -> TModel`, `rename(entry_id, data) -> TModel`, `delete(entry_id) -> None`;
     - открывает соединение и управляет транзакцией (`with closing(self._connect()) as conn, conn, conn.cursor() as cursor:`), переводит `None` в `CatalogEntryNotFound`, а `ForeignKeyViolation` (после автоматического отката контекстным менеджером соединения) — в `CatalogEntryInUse`.
2. **Пакеты сущностей (`delivery/clients/`, `delivery/couriers/`, `delivery/zones/`):**
   - `models/` — собственные Pydantic-модели без изменений.
   - `repositories/postgres.py` — тонкий подкласс `ClientRepository(GenericCatalogRepository[Client])` / `CourierRepository(GenericCatalogRepository[Courier])` / `ZoneRepository(GenericCatalogRepository[Zone])` с привязкой к таблице и модели (точка расширения для специфичных SQL-запросов сущности).
   - `services/catalog.py` — тонкий подкласс `ClientService` / `CourierService` / `ZoneService` от `CatalogService` (точка расширения для специфичных правил сущности) и прежние публичные функции (`create_*`, `list_*`, `get_*`, `rename_*`, `delete_*`).
   - `__init__.py` каждого пакета — сохраняет все прежние публичные реэкспорты (из `.models` и `.services`, без реэкспорта `.repositories`).
3. **Пример сквозного пути (переименование курьера `PATCH /couriers/{id}`):**
   - `delivery/api.py` валидирует тело через `CourierInput` (`delivery/couriers/models/courier.py`) и вызывает `rename_courier(id, data)`.
   - `delivery/couriers/services/catalog.py` (`CourierService`, наследует `CatalogService`) открывает транзакцию через `connect()` и вызывает `self._repository.update(cursor, entry_id, data.name)`.
   - `delivery/couriers/repositories/postgres.py` (`CourierRepository`, наследует `GenericCatalogRepository[Courier]`) вызывает `update_row(cursor, "couriers", entry_id, name)` из `delivery/_catalog.py` и собирает `Courier(id=row[0], name=row[1])`.
   - Если запись не найдена (`None`), `CatalogService` бросает `CatalogEntryNotFound`, контекстный менеджер соединения откатывает транзакцию, а `delivery/api.py` возвращает `404 "Запись не найдена"`.

### Не входит в задачу

- Перенос `delivery/matching/`, будущих `delivery/orders/`, `delivery/shifts/` или `delivery/outbox/` в общий репозиторий.
- Изменение маршрутов, ответов, HTTP-кодов, миграций и схемы БД.
- Ослабление правил `tools/check_layers.py`.

## Сценарии и проверки

1. **Архитектура и стиль:**
   - `python tools/check_layers.py` (6 зарегистрированных пакетов, 0 нарушений)
   - `ruff check .`
   - `ruff format --check .`
2. **Unit-тесты (`tests/test_catalog_generic.py` + `tests/test_layers.py` + `tests/test_matching_unit.py`):**
   - `GenericCatalogRepository` отклоняет таблицу вне `ALLOWED_TABLES` (`ValueError`);
   - `GenericCatalogRepository` преобразует строки БД в конкретную модель (`Client`, `Courier`, `Zone`);
   - `CatalogService` управляет транзакцией (коммит при успехе, откат при ошибке), бросает `CatalogEntryNotFound` при `None` и `CatalogEntryInUse` при `ForeignKeyViolation`.
3. **Интеграционные тесты на PostgreSQL (`tests/test_foundation.py` и общий прогон `pytest -q -ra tests`):**
   - создание, список, чтение по ID, переименование, удаление, `422` для пустого имени, `404` для отсутствующей записи на всех трёх справочниках (`/clients`, `/couriers`, `/zones`);
   - `409 "Запись используется"` при удалении используемых `clients`, `couriers` и `zones` с проверкой, что записи в БД сохранились.

## Решения для PM

Дополнительное согласование PM не требуется: задача поставлена Владиславом Колмогорцевым в [issue #26](https://github.com/FEFU-team/Delivery_System/issues/26) как внутренний рефакторинг справочников без изменения внешних контрактов.

## Решения и согласования

| Участник | Что согласовано | Статус / ссылка |
|---|---|---|
| Родион (программист 1) | Текущая редакция спецификации рефакторинга справочников на Generic Repository | Подтверждено 18.12.2026 в рабочем чате задачи |
| Владислав Колмогорцев (PM) | Постановка задачи #26 по итогам ревью PR #24 | [PR #24 comment](https://github.com/FEFU-team/Delivery_System/pull/24#issuecomment-7841979264), [issue #26](https://github.com/FEFU-team/Delivery_System/issues/26) |
