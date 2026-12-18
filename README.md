# Система доставки

Система автоматически назначает свободного курьера на смене в зоне заказа. Если свободных курьеров нет, заказ ждёт. После освобождения курьера система подбирает следующий заказ в его зоне.

В демонстрационном сценарии симулятор вызывает API, чтобы подтвердить получение и вручение заказа. События доставки проходят через Kafka и обрабатываются в Airflow для аналитики в ClickHouse.

- [Исходное ТЗ](ТЗ%20%282%29.md)
- [План разработки бэкенда](docs/backend-plan.md)
- [Архитектура по сущностям и примеры для трёх зон](docs/architecture.md)
- [Критерии проверки переноса](docs/backend-acceptance.md#проверка-переноса-по-слоям)
- [Спецификации задач и порядок согласования](docs/specs/README.md)
- [Шаблон описания PR и отметок приёмки](.github/pull_request_template.md)

Стек приложения — Python 3.12, FastAPI и Alembic. PostgreSQL хранит заказы, Kafka передаёт события, Airflow запускает ETL, ClickHouse хранит аналитические данные.

## Как работать с новой структурой

Начни с [плана переноса](docs/backend-plan.md#порядок-переноса-по-слоям)
и проверь [статус согласования](docs/specs/entity-layers.md#решения-и-согласования).
Внутри пакета каждой сущности данные размещаются в `models/`, запросы
к хранилищу в `repositories/`, правила и транзакции в `services/`.
Например, для заказов это `delivery/orders/models/`,
`delivery/orders/repositories/` и `delivery/orders/services/`.

## Настройка проверок в каждом клоне

После создания окружения Python 3.12 установи инструменты разработки
и хук [№19](docs/specs/ci-layer-checks.md) из корня проекта.

```powershell
.\.venv\Scripts\python -m pip install -r requirements-dev.txt
.\.venv\Scripts\python -m pre_commit install --install-hooks
```

При коммите pre-commit временно скрывает неподготовленные правки.
Ruff применяет безопасные исправления и форматирует подготовленные
Python-файлы. Если хук остановил коммит, посмотри `git diff` и
`git diff --cached`. Добавь только нужные исправления через `git add -p`
и повтори коммит. Для ручного запуска на всех файлах используй
`.\.venv\Scripts\python -m pre_commit run --all-files --show-diff-on-failure`.

В PR проверка `lint` сравнивает версии Ruff и проверяет структуру пакетов
и импорты без перезаписи кода. При добавлении пакета следуй
[правилам регистрации](docs/architecture.md#регистрация-пакета).

## Зоны ответственности

Программисты сами проектируют и пишут код в своих зонах, запускают проверки и объясняют решения на ревью. ИИ помогает разобраться в коде и документации, обсудить варианты, найти ошибки и проверить результат. PM согласует общие решения и принимает сквозной сценарий. [Правила для агентов](AGENTS.md).

| Участник | За что отвечает |
|---|---|
| Программист 1 | REST API, PostgreSQL, переходы статусов и правила автоматического назначения курьера. |
| Программист 2 | Kafka, запуск подбора по событиям, повторная обработка, Docker Compose и CI. |
| Программист 3 | Симулятор доставки через API, ETL в Airflow и отчёты в ClickHouse. |
| PM | Согласует правила подбора и принимает сквозной сценарий. |

Приёмочный сценарий — один свободный курьер и два заказа. Первый назначается автоматически, второй ждёт. После вручения первого система назначает второй, а в ClickHouse видно, что он ждал дольше.

Подробности и стыки описаны в [плане бэкенда](docs/backend-plan.md). Обязательные проверки для каждой зоны собраны в [критериях готовности](docs/backend-acceptance.md).

## Стартовое окружение

Нужны Docker с Linux-контейнерами и Docker Compose. Сейчас в Compose описаны PostgreSQL, Kafka, ClickHouse и Airflow. API справочников запускается отдельно по инструкции ниже.

```powershell
docker compose config --quiet
docker compose up -d --wait --wait-timeout 300
docker compose ps
```

При конфликте портов скопируйте `.env.example` в `.env` и измените нужные значения. Значения из примера предназначены для локальной разработки.

| Сервис | С компьютера | Из контейнеров |
|---|---|---|
| PostgreSQL | `localhost:5432` | `postgres:5432` |
| Kafka | `127.0.0.1:9092` | `kafka:29092` |
| ClickHouse HTTP | `http://localhost:8123` | `http://clickhouse:8123` |
| Airflow UI | `http://localhost:8080` | `http://airflow:8080` |

База PostgreSQL — `delivery`, база ClickHouse — `delivery_analytics`, пользователь обеих баз — `delivery`. Airflow запускается в режиме standalone, использует собственную локальную SQLite для метаданных и выводит данные входа в `docker compose logs airflow`. DAG размещаются в `airflow/dags/`.

Остановка с сохранением данных: `docker compose down`.

## API справочников

Из корня проекта в PowerShell запустите PostgreSQL и установите зависимости в окружение Python 3.12. Строка подключения ниже соответствует значениям Compose по умолчанию.

```powershell
docker compose up -d --wait postgres
py -3.12 -m venv .venv
.\.venv\Scripts\python -m pip install -r requirements-test.txt
$env:DATABASE_URL = 'postgresql://delivery:delivery_dev@localhost:5432/delivery'
.\.venv\Scripts\python -m alembic upgrade head
.\.venv\Scripts\python -m uvicorn delivery.api:app --port 8000
```

Откройте [Swagger UI](http://localhost:8000/docs). Создайте зону запросом POST /zones с телом `{"name":"Центр"}`. Скопируйте id из ответа 201 и прочитайте запись через GET /zones/{id}. PATCH меняет название, DELETE удаляет свободную от ссылок запись.

## Проверки перед push

После установки зависимостей и запуска PostgreSQL выполните команды из корня проекта в PowerShell. Для тестов нужна локальная тестовая БД. Тесты создают и удаляют собственные временные схемы.

```powershell
$env:TEST_DATABASE_URL = 'postgresql://delivery:delivery_dev@localhost:5432/delivery'
.\.venv\Scripts\python -m pip install -r requirements-dev.txt
.\.venv\Scripts\python tools/check_layers.py
.\.venv\Scripts\python -m ruff check .
.\.venv\Scripts\python -m ruff format --check .
.\.venv\Scripts\python -m pytest -q -ra tests
```

Ruff проверяет стиль PEP 8 (79 символов), ошибки Python, порядок импортов и типичные дефекты (flake8-bugbear). Для автоматических исправлений используй `ruff check --fix .` и `ruff format .` из виртуального окружения. Проверь diff, исправь оставшиеся ошибки вручную и повтори все проверки. Пропуски тестов разбери по отчёту `-ra`.

В [настройках Ruff](ruff.toml) также задан предел цикломатической сложности функции — 10. Если превышен лимит, выдели самостоятельные шаги и проверь их тестами. Линтер ищет ошибки в маршрутах FastAPI, блокирующие операции в асинхронном коде, даты без часового пояса, слишком широкий перехват исключений, ошибки логирования, HTTP-запросы без таймаута, отключённую проверку TLS и лишние `noqa`.

При открытии и обновлении PR в `develop` и `main` параллельно стартуют обязательные проверки `lint` и `test-and-build`. Вторая применяет миграции к PostgreSQL 17, запускает весь каталог `tests/`, собирает Docker-образ и проверяет ответы API. Ошибки линтера не мешают увидеть результаты тестов в том же запуске.

## Автоматический подбор курьера

Модуль `delivery/matching.py` предоставляет синхронную функцию `match_one(zone_id: int) -> MatchResult`, которую вызывает Consumer после событий создания заказа, открытия смены, вручения или отмены назначенного заказа.

За одну транзакцию PostgreSQL (`READ COMMITTED`, `lock_timeout = 2s`, `statement_timeout = 5s`, порядок блокировок `зона → смена → заказ`) функция выбирает старейший ожидающий заказ зоны по `(created_at, id)` и свободного курьера с наибольшим простоем по `(COALESCE(shifts.last_released_at, shifts.opened_at), courier_id)`, обновляет заказ на `assigned` и записывает событие `order.assigned` в `outbox`.

Возвращаемые статусы `MatchResult.status`:
- `assigned` — назначена одна пара (`zone_id`, `order_id`, `courier_id`, `shift_id`, `event_id`);
- `no_order` — ожидающих заказов в зоне нет;
- `no_courier` — свободного курьера нет, заказ остаётся `created`.

Ошибки (`ValueError` при невалидном `zone_id`, `ZoneNotFound`, `MatchingRetryExhausted` после 3 неудачных попыток, таймауты и ошибки БД) выбрасываются как исключения, а не возвращаются в `MatchResult.status`.

Проверка модуля подбора (unit и интеграционные тесты на PostgreSQL 17):

```powershell
.\.venv\Scripts\python -m ruff check .
.\.venv\Scripts\python -m ruff format --check .
.\.venv\Scripts\python -m pytest -q tests/test_matching_unit.py
$env:TEST_DATABASE_URL = 'postgresql://delivery:delivery_dev@localhost:5432/delivery'
.\.venv\Scripts\python -m pytest -q tests/test_matching_postgres.py
.\.venv\Scripts\python -m pytest -q tests
```

Проверки базы включают CRUD трёх справочников, ограничения заказов и конкуренцию двух открытых смен одного курьера. Дополнительно запускаются тесты симулятора.

## Симулятор доставки

Симулятор опрашивает API, параллельно обрабатывает заказы курьеров и выполняет
переходы `assigned → in_transit → delivered`. Перед каждым действием проверяются
актуальный статус и назначенный курьер. После перезапуска заказ в `in_transit`
продолжает путь с вручения. PostgreSQL и Kafka симулятор напрямую не использует.

Из корня проекта (Python 3.12):

```powershell
python -m venv .venv
.\.venv\Scripts\python -m pip install -r requirements-test.txt
$env:API_BASE_URL = 'http://localhost:8000'
.\.venv\Scripts\python -m simulator.main
```

Остановка — Ctrl+C. Настройки в секундах: `POLL_INTERVAL=5`, `PICKUP_DELAY=10`,
`DELIVERY_DELAY=30`, `REQUEST_TIMEOUT=10`. Задержки получения и вручения могут
быть нулевыми; интервал опроса и тайм-аут должны быть положительными.
Полный цикл включает задержки и ожидание следующего опроса. После перезапуска
задержка текущего шага отсчитывается заново.

При недоступности API процесс продолжает попытки через `POLL_INTERVAL`.
Ошибки отдельных заказов не останавливают другие задачи. После `409` состояние
перечитывается; потерянный ответ не вызывает слепого повторения POST.

Проверки симулятора без PostgreSQL и Kafka:

```powershell
.\.venv\Scripts\python -m pytest -q tests/test_simulator.py
```

Эти тесты используют HTTP-имитацию сервера. Проверки с настоящим API и общий
сценарий описаны в [инструкции проверки](tests/delivery-simulator.md).
В текущей ветке API заказов ещё не реализовано: запуск CRUD справочников сам
по себе не позволяет выполнить доставку. Совместный запуск с API и Kafka
проверяется при интеграции с программистами 1 и 2.

Общий Docker-образ включает пакет `simulator` и его зависимости. Сервис
`simulator` в Compose подключает программист 2 по согласованной спецификации:
команда `python -m simulator.main`, адрес `http://api:8000`.
