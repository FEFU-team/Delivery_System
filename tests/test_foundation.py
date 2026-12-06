"""Integration checks run in a temporary schema in TEST_DATABASE_URL."""
import os
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from threading import Event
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
            cur.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
            try:
                monkeypatch.setenv("DATABASE_URL", url)
                monkeypatch.setenv("PGOPTIONS", f"-c search_path={schema} -c statement_timeout=8000")
                command.upgrade(Config("alembic.ini"), "head")
                yield
            finally:
                cur.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema)))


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
        assert api.get(path).json() == [item]
        for blank in ("", " \t "):
            assert api.post(path, json={"name": blank}).status_code == 422
            assert api.patch(detail, json={"name": blank}).status_code == 422
        assert api.get(detail).json() == item
        assert api.patch(detail, json={"name": "Updated"}).status_code == 200
    command.upgrade(Config("alembic.ini"), "head")
    with TestClient(app) as api:
        assert api.get(detail).json() == dict(item, name="Updated")
        assert api.delete(detail).status_code == 204
        assert api.get(detail).status_code == 404
        assert api.patch(detail, json={"name": "New"}).status_code == 404
        assert api.delete(detail).status_code == 404


@pytest.fixture
def references(database):
    for table in ("clients", "couriers", "zones"):
        with pytest.raises(errors.CheckViolation):
            execute(f"INSERT INTO {table}(name) VALUES (%s)", (" \t ",))
        execute(f"INSERT INTO {table}(id,name) OVERRIDING SYSTEM VALUE VALUES (1,'One')")


def test_order_constraints(references):
    base = "INSERT INTO orders(client_id,zone_id,address,status,courier_id) VALUES (1,1,'Street',%s,%s)"
    order = execute("INSERT INTO orders(client_id,zone_id,address) VALUES (1,1,'Street') RETURNING id,status,courier_id")
    assert order[1:] == ("created", None)
    for status in ("assigned", "in_transit", "delivered"):
        execute(base, (status, 1))
        with pytest.raises(errors.CheckViolation):
            execute(base, (status, None))
        with pytest.raises(errors.CheckViolation):
            execute("UPDATE orders SET status=%s WHERE id=%s", (status, order[0]))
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
        assert api.delete("/zones/1").status_code == 409
    for table in ("orders", "shifts", "zones"):
        assert execute(f"SELECT count(*) FROM {table}")[0] > 0


def test_concurrent_shifts(references):
    execute("INSERT INTO zones(id,name) OVERRIDING SYSTEM VALUE VALUES (2,'Two')")
    insert = "INSERT INTO shifts(courier_id,zone_id) VALUES (1,%s)"
    started = Event()

    def second_shift():
        with closing(connect()) as conn, conn, conn.cursor() as cur:
            started.set()
            cur.execute(insert, (2,))

    with ThreadPoolExecutor(max_workers=1) as pool, closing(connect()) as first:
        with first, first.cursor() as cur:
            cur.execute(insert, (1,))
            pending = pool.submit(second_shift)
            assert started.wait(timeout=5)
        with pytest.raises(errors.UniqueViolation):
            pending.result(timeout=10)
    assert execute("SELECT count(*) FROM shifts WHERE closed_at IS NULL") == (1,)
    execute("UPDATE shifts SET closed_at=CURRENT_TIMESTAMP")
    execute(insert, (2,))
