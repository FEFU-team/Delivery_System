"""Integration checks for the outbox migration and insert function."""

import os
from contextlib import closing
from datetime import UTC, datetime
from decimal import Decimal
from uuid import UUID, uuid4

import psycopg2
import pytest
from alembic import command
from alembic.config import Config
from psycopg2 import errors, sql

from delivery.db import connect
from delivery.outbox import insert_outbox_event


@pytest.fixture
def database(monkeypatch):
    url = os.environ["TEST_DATABASE_URL"]
    schema = "outbox_" + uuid4().hex
    with closing(psycopg2.connect(url)) as admin:
        admin.autocommit = True
        with admin.cursor() as cur:
            schema_identifier = sql.Identifier(schema)
            create_schema = sql.SQL("CREATE SCHEMA {}")
            cur.execute(create_schema.format(schema_identifier))
            try:
                monkeypatch.setenv("DATABASE_URL", url)
                monkeypatch.setenv(
                    "PGOPTIONS",
                    f"-c search_path={schema} -c statement_timeout=8000",
                )
                config = Config("alembic.ini")
                command.upgrade(config, "head")
                command.upgrade(config, "head")
                yield
            finally:
                drop_schema = sql.SQL("DROP SCHEMA {} CASCADE")
                cur.execute(drop_schema.format(schema_identifier))


def execute(query, params=()):
    with closing(connect()) as conn, conn, conn.cursor() as cur:
        cur.execute(query, params)
        return cur.fetchall() if cur.description else None


def test_outbox_schema_and_order(database):
    first_id = uuid4()
    second_id = uuid4()
    occurred_at = datetime(2026, 12, 14, 8, 5, tzinfo=UTC)
    execute(
        "INSERT INTO outbox (event_id, event_type, zone_id, "
        "occurred_at, payload) VALUES (%s, %s, %s, %s, %s)",
        (str(first_id), "order.created", 1, occurred_at, "{}"),
    )
    execute(
        "INSERT INTO outbox (event_id, event_type, zone_id, "
        "occurred_at, payload) VALUES (%s, %s, %s, %s, %s)",
        (str(second_id), "order.created", 1, occurred_at, "{}"),
    )

    rows = execute("SELECT id, event_id FROM outbox ORDER BY id")
    assert rows[0][0] < rows[1][0]
    assert [UUID(str(row[1])) for row in rows] == [first_id, second_id]
    assert execute(
        "SELECT indexdef FROM pg_indexes WHERE schemaname = current_schema() "
        "AND indexname = 'outbox_unpublished'"
    )[0][0].endswith("WHERE (published_at IS NULL)")
    with pytest.raises(errors.UniqueViolation):
        execute(
            "INSERT INTO outbox (event_id, event_type, zone_id, "
            "occurred_at, payload) VALUES (%s, %s, %s, %s, %s)",
            (str(first_id), "order.created", 1, occurred_at, "{}"),
        )


def test_event_log_event_id_is_unique(database):
    event_id = uuid4()
    occurred_at = datetime(2026, 12, 14, 8, 5, tzinfo=UTC)
    insert = """
        INSERT INTO event_log (event_id, schema_version, event_type, zone_id,
        occurred_at, payload)
        VALUES (%s, 1, 'order.created', 1, %s, %s)
    """
    execute(insert, (str(event_id), occurred_at, "{}"))
    with pytest.raises(errors.UniqueViolation):
        execute(insert, (str(event_id), occurred_at, "{}"))
    assert (
        len(
            execute(
                "SELECT event_id FROM event_log WHERE event_id = %s",
                (str(event_id),),
            )
        )
        == 1
    )


def test_insert_outbox_event_uses_caller_transaction(database):
    event_id = uuid4()
    occurred_at = datetime(2026, 12, 14, 8, 5, tzinfo=UTC)
    with closing(connect()) as conn, conn, conn.cursor() as cur:
        returned = insert_outbox_event(
            cur,
            event_type="order.created",
            zone_id=7,
            payload={"order_id": 42, "client_id": 5},
            occurred_at=occurred_at,
            event_id=event_id,
        )
        assert returned == event_id
        cur.execute(
            "SELECT zone_id, occurred_at, payload, published_at "
            "FROM outbox WHERE event_id = %s",
            (str(event_id),),
        )
        assert cur.fetchone() == (
            7,
            occurred_at,
            {"order_id": 42, "client_id": 5},
            None,
        )

    generated = execute(
        "SELECT event_id FROM outbox WHERE event_type = %s", ("order.created",)
    )
    assert UUID(str(generated[0][0])) == event_id


def test_order_created_with_decimal_commits_order_and_outbox_together(
    database,
):
    occurred_at = datetime(2026, 12, 14, 8, 5, tzinfo=UTC)
    weight_kg = Decimal("2.500")
    delivery_fee = Decimal("350.00")

    with closing(connect()) as conn, conn, conn.cursor() as cur:
        cur.execute(
            "INSERT INTO clients (name) VALUES ('decimal client') RETURNING id"
        )
        client_id = cur.fetchone()[0]
        cur.execute(
            "INSERT INTO zones (name) VALUES ('decimal zone') RETURNING id"
        )
        zone_id = cur.fetchone()[0]
        cur.execute(
            "INSERT INTO orders (client_id, zone_id, address) "
            "VALUES (%s, %s, 'Decimal test address') RETURNING id",
            (client_id, zone_id),
        )
        order_id = cur.fetchone()[0]
        event_id = insert_outbox_event(
            cur,
            event_type="order.created",
            zone_id=zone_id,
            occurred_at=occurred_at,
            payload={
                "order_id": order_id,
                "client_id": client_id,
                "priority": "urgent",
                "weight_kg": weight_kg,
                "delivery_fee": delivery_fee,
                "previous_status": None,
                "new_status": "created",
            },
        )

    assert execute("SELECT status FROM orders WHERE id = %s", (order_id,)) == [
        ("created",)
    ]
    stored = execute(
        "SELECT jsonb_typeof(payload->'weight_kg'), payload->>'weight_kg', "
        "jsonb_typeof(payload->'delivery_fee'), payload->>'delivery_fee' "
        "FROM outbox WHERE event_id = %s",
        (str(event_id),),
    )
    assert stored == [("number", str(weight_kg), "number", str(delivery_fee))]


def test_insert_outbox_event_does_not_commit(database):
    event_id = uuid4()
    occurred_at = datetime(2026, 12, 14, 8, 5, tzinfo=UTC)
    with closing(connect()) as conn:
        with conn.cursor() as cur:
            insert_outbox_event(
                cur,
                event_type="order.created",
                zone_id=7,
                payload={"order_id": 42},
                occurred_at=occurred_at,
                event_id=event_id,
            )
        conn.rollback()
    query = "SELECT event_id FROM outbox WHERE event_id = %s"
    assert execute(query, (str(event_id),)) == []


def test_insert_outbox_event_failure_rolls_back_business_change(database):
    event_id = uuid4()
    occurred_at = datetime(2026, 12, 14, 8, 5, tzinfo=UTC)
    execute(
        "INSERT INTO outbox (event_id, event_type, zone_id, "
        "occurred_at, payload) VALUES (%s, %s, %s, %s, %s)",
        (str(event_id), "order.created", 1, occurred_at, "{}"),
    )

    with closing(connect()) as conn, pytest.raises(errors.UniqueViolation):
        with conn, conn.cursor() as cur:
            cur.execute("INSERT INTO clients (name) VALUES ('rolled back')")
            insert_outbox_event(
                cur,
                event_type="order.created",
                zone_id=1,
                payload={},
                occurred_at=occurred_at,
                event_id=event_id,
            )
    assert execute("SELECT id FROM clients WHERE name = 'rolled back'") == []


def test_insert_outbox_event_generates_uuid(database):
    occurred_at = datetime(2026, 12, 14, 8, 5, tzinfo=UTC)
    with closing(connect()) as conn, conn, conn.cursor() as cur:
        event_id = insert_outbox_event(
            cur,
            event_type="shift.opened",
            zone_id=3,
            payload={"shift_id": 9, "courier_id": 2},
            occurred_at=occurred_at,
        )
        assert isinstance(event_id, UUID)
        cur.execute(
            "SELECT event_id, payload FROM outbox WHERE event_id = %s",
            (str(event_id),),
        )
        stored_id, payload = cur.fetchone()
        assert UUID(str(stored_id)) == event_id
        assert payload == {"shift_id": 9, "courier_id": 2}
