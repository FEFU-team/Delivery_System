"""Integration checks run in a temporary schema in TEST_DATABASE_URL."""

import os
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from time import monotonic, sleep
from uuid import uuid4

import psycopg2
import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from psycopg2 import errors, sql

from delivery.api import app
from delivery.db import connect


@pytest.fixture
def database(monkeypatch):
    url = os.environ["TEST_DATABASE_URL"]
    schema = "foundation_" + uuid4().hex
    with closing(psycopg2.connect(url)) as admin:
        admin.autocommit = True
        with admin.cursor() as cur:
            cur.execute(
                sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema))
            )
            try:
                monkeypatch.setenv("DATABASE_URL", url)
                monkeypatch.setenv(
                    "PGOPTIONS",
                    f"-c search_path={schema} -c statement_timeout=8000",
                )
                command.upgrade(Config("alembic.ini"), "head")
                yield
            finally:
                cur.execute(
                    sql.SQL("DROP SCHEMA {} CASCADE").format(
                        sql.Identifier(schema)
                    )
                )


def execute(query, params=()):
    with closing(connect()) as conn, conn, conn.cursor() as cur:
        cur.execute(query, params)
        return cur.fetchone() if cur.description else None


@pytest.mark.parametrize("path", ["/clients", "/couriers", "/zones"])
def test_catalog(database, path):
    with TestClient(app) as api:
        assert api.get("/docs").status_code == 200
        result = api.post(path, json={"name": "First"})
        assert result.status_code == 201
        item = result.json()
        detail = f"{path}/{item['id']}"
        assert api.get(path).json() == {
            "items": [item],
            "total": 1,
            "limit": 20,
            "offset": 0,
        }
        for blank in ("", " \t "):
            bad_post = api.post(path, json={"name": blank})
            assert bad_post.status_code == 422
            assert bad_post.json()["error"]["code"] == "VALIDATION_ERROR"
            bad_patch = api.patch(detail, json={"name": blank})
            assert bad_patch.status_code == 422
            assert bad_patch.json()["error"]["code"] == "VALIDATION_ERROR"
        assert api.get(detail).json() == item
        assert api.patch(detail, json={"name": "Updated"}).status_code == 200
    command.upgrade(Config("alembic.ini"), "head")
    with TestClient(app) as api:
        assert api.get(detail).json() == dict(item, name="Updated")
        assert api.delete(detail).status_code == 204
        missing_get = api.get(detail)
        assert missing_get.status_code == 404
        assert missing_get.json()["error"]["code"] == "NOT_FOUND"
        assert api.patch(detail, json={"name": "New"}).status_code == 404
        assert api.delete(detail).status_code == 404


@pytest.fixture
def references(database):
    for table in ("clients", "couriers", "zones"):
        with pytest.raises(errors.CheckViolation):
            execute(f"INSERT INTO {table}(name) VALUES (%s)", (" \t ",))
        execute(
            f"INSERT INTO {table}(id,name) OVERRIDING SYSTEM VALUE "
            "VALUES (1,'One')"
        )


def test_order_constraints(references):
    base = (
        "INSERT INTO orders(client_id,zone_id,address,status,courier_id) "
        "VALUES (1,1,'Street',%s,%s)"
    )
    order = execute(
        "INSERT INTO orders(client_id,zone_id,address) VALUES (1,1,'Street') "
        "RETURNING id,status,courier_id"
    )
    assert order[1:] == ("created", None)
    execute(
        "INSERT INTO couriers(id,name) OVERRIDING SYSTEM VALUE "
        "VALUES (2,'Two')"
    )
    for status, courier in (
        ("assigned", 1),
        ("in_transit", 2),
        ("delivered", 1),
    ):
        execute(base, (status, courier))
        with pytest.raises(errors.CheckViolation):
            execute(base, (status, None))
        with pytest.raises(errors.CheckViolation):
            execute(
                "UPDATE orders SET status=%s WHERE id=%s", (status, order[0])
            )
    for courier in (None, 1):
        execute(base, ("cancelled", courier))
    for status, courier in (("created", 1), ("invalid", None)):
        with pytest.raises(errors.CheckViolation):
            execute(base, (status, courier))
    with pytest.raises(errors.CheckViolation):
        execute("UPDATE orders SET courier_id=1 WHERE id=%s", (order[0],))
    for address in ("", " \t "):
        with pytest.raises(errors.CheckViolation):
            execute("UPDATE orders SET address=%s", (address,))
    with pytest.raises(errors.ForeignKeyViolation):
        execute("UPDATE orders SET zone_id=999")
    execute("INSERT INTO shifts(courier_id,zone_id) VALUES (1,1)")
    with pytest.raises(errors.CheckViolation):
        execute("UPDATE shifts SET closed_at=opened_at-interval '1 second'")
    with TestClient(app) as api:
        for path in ("/clients/1", "/couriers/1", "/zones/1"):
            resp = api.delete(path)
            assert resp.status_code == 409
            assert resp.json()["error"]["code"] == "ENTITY_IN_USE"
            assert api.get(path).status_code == 200
    for table in ("clients", "couriers", "orders", "shifts", "zones"):
        assert execute(f"SELECT count(*) FROM {table}")[0] > 0


def test_failed_assignment_keeps_order_available(references):
    (order_id,) = execute(
        "INSERT INTO orders(client_id,zone_id,address) "
        "VALUES (1,1,'Street') RETURNING id"
    )
    assign = (
        "UPDATE orders SET status='assigned', courier_id=%s "
        "WHERE id=%s AND status='created'"
    )
    state = "SELECT status, courier_id FROM orders WHERE id=%s"
    with pytest.raises(errors.ForeignKeyViolation):
        execute(assign, (999, order_id))
    assert execute(state, (order_id,)) == ("created", None)

    execute("INSERT INTO shifts(courier_id,zone_id) VALUES (1,1)")
    execute(assign, (1, order_id))
    assert execute(state, (order_id,)) == ("assigned", 1)


def test_concurrent_shifts(references, monkeypatch):
    monkeypatch.setenv("PGCONNECT_TIMEOUT", "3")
    execute(
        "INSERT INTO zones(id,name) OVERRIDING SYSTEM VALUE VALUES (2,'Two')"
    )
    insert = "INSERT INTO shifts(courier_id,zone_id) VALUES (1,%s)"

    def second_shift(conn):
        with conn, conn.cursor() as cur:
            cur.execute(insert, (2,))

    with (
        closing(connect()) as first,
        closing(connect()) as second,
        closing(connect()) as observer,
        ThreadPoolExecutor(max_workers=1) as pool,
    ):
        first_pid = first.get_backend_pid()
        second_pid = second.get_backend_pid()
        observer.autocommit = True
        with first, first.cursor() as cur:
            cur.execute(insert, (1,))
            pending = pool.submit(second_shift, second)
            with observer.cursor() as monitor:
                monitor.execute("SET statement_timeout = '1s'")
                deadline = monotonic() + 5
                while monotonic() < deadline:
                    monitor.execute(
                        "SELECT pg_blocking_pids(%s)", (second_pid,)
                    )
                    if first_pid in monitor.fetchone()[0]:
                        break
                    sleep(0.02)
                else:
                    pytest.fail(
                        "PostgreSQL did not report the first transaction "
                        "blocking the second INSERT"
                    )
        with pytest.raises(errors.UniqueViolation) as conflict:
            pending.result(timeout=10)
        assert conflict.value.diag.constraint_name == "one_open_shift"
    open_shifts = (
        "SELECT count(*), min(zone_id) FROM shifts "
        "WHERE courier_id=1 AND closed_at IS NULL"
    )
    assert execute(open_shifts) == (1, 1)
    execute(
        "UPDATE shifts SET closed_at=CURRENT_TIMESTAMP "
        "WHERE courier_id=1 AND closed_at IS NULL"
    )
    execute(insert, (2,))
    assert execute(open_shifts) == (1, 2)
