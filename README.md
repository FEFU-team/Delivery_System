# Система доставки

Система автоматически назначает свободного курьера на смене в зоне заказа. Если свободных курьеров нет, заказ ждёт. После освобождения курьера система подбирает следующий заказ в его зоне.

В демонстрационном сценарии симулятор вызывает API, чтобы подтвердить получение и вручение заказа. События доставки проходят через Kafka и обрабатываются в Airflow для аналитики в ClickHouse.

- [Исходное ТЗ](ТЗ%20%282%29.md)
- [План разработки бэкенда](docs/backend-plan.md)

Стек приложения — Python 3.12, FastAPI и Alembic. PostgreSQL хранит заказы, Kafka передаёт события, Airflow запускает ETL, ClickHouse хранит аналитические данные.

## Стартовое окружение

Нужны Docker с Linux-контейнерами и Docker Compose. Сейчас в Compose описаны PostgreSQL, Kafka, ClickHouse и Airflow. API, обработчики событий и симулятор добавляются на этапах разработки.

```powershell
docker compose config --quiet
docker compose up -d --wait --wait-timeout 300
docker compose ps
```

При конфликте портов скопируйте `.env.example` в `.env` и измените нужные значения. Значения из примера предназначены для локальной разработки.

| Сервис | С компьютера | Из контейнеров |
|---|---|---|
| PostgreSQL | `localhost:5432` | `postgres:5432` |
| Kafka | `localhost:9092` | `kafka:29092` |
| ClickHouse HTTP | `http://localhost:8123` | `http://clickhouse:8123` |
| Airflow UI | `http://localhost:8080` | `http://airflow:8080` |

База PostgreSQL — `delivery`, база ClickHouse — `delivery_analytics`, пользователь обеих баз — `delivery`. Airflow запускается в режиме standalone, использует собственную локальную SQLite для метаданных и выводит данные входа в `docker compose logs airflow`. DAG размещаются в `airflow/dags/`.

Остановка с сохранением данных: `docker compose down`.
