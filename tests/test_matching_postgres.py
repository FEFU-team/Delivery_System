"""Integration tests for courier matching against real PostgreSQL 17."""

import os
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import UTC, datetime, timedelta
from time import monotonic, sleep
from uuid import UUID, uuid4

import psycopg2
import pytest
from alembic import command
from alembic.config import Config
from psycopg2 import errors, sql
from sqlalchemy.exc import InternalError

from delivery.db import connect
from delivery.matching import (
    CourierCandidate,
    MatchingRetryExhausted,
    OrderCandidate,
    ZoneNotFound,
    match_one,
    select_best_courier,
    select_next_order,
)
from delivery.matching.repositories import postgres as matching_repo
from delivery.matching.services import matching as matching_service


@pytest.fixture
def database(monkeypatch):
    url = os.environ["TEST_DATABASE_URL"]
    schema = "matching_" + uuid4().hex
    with closing(psycopg2.connect(url)) as admin:
        admin.autocommit = True
        with admin.cursor() as cur:
            ident = sql.Identifier(schema)
            cur.execute(sql.SQL("CREATE SCHEMA {}").format(ident))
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
                cur.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(ident))


def execute(query, params=()):
    with closing(connect()) as conn, conn, conn.cursor() as cur:
        cur.execute(query, params)
        return cur.fetchall() if cur.description else None


def _seed_catalog(client_ids=(1,), zone_ids=(1,), courier_ids=(1,)):
    for cid in client_ids:
        execute(
            "INSERT INTO clients (id, name) OVERRIDING SYSTEM VALUE "
            "VALUES (%s, %s)",
            (cid, f"Client {cid}"),
        )
    for zid in zone_ids:
        execute(
            "INSERT INTO zones (id, name) OVERRIDING SYSTEM VALUE "
            "VALUES (%s, %s)",
            (zid, f"Zone {zid}"),
        )
    for crid in courier_ids:
        execute(
            "INSERT INTO couriers (id, name) OVERRIDING SYSTEM VALUE "
            "VALUES (%s, %s)",
            (crid, f"Courier {crid}"),
        )


def _ts(minutes: int) -> datetime:
    return datetime(2026, 12, 15, 12, 0, tzinfo=UTC) + timedelta(
        minutes=minutes
    )


def _wait_for_block(
    observer, blocker_pid: int, blocked_pid: int, timeout: float = 5.0
):
    with observer.cursor() as monitor:
        monitor.execute("SET statement_timeout = '1s'")
        deadline = monotonic() + timeout
        while monotonic() < deadline:
            monitor.execute("SELECT pg_blocking_pids(%s)", (blocked_pid,))
            if blocker_pid in monitor.fetchone()[0]:
                return
            sleep(0.02)
    pytest.fail(
        f"PostgreSQL did not report pid {blocker_pid} blocking {blocked_pid}"
    )


def test_migration_constraints_indexes_and_duplicate_guard(monkeypatch):
    url = os.environ["TEST_DATABASE_URL"]
    schema = "matching_mig_" + uuid4().hex
    with closing(psycopg2.connect(url)) as admin:
        admin.autocommit = True
        with admin.cursor() as cur:
            ident = sql.Identifier(schema)
            cur.execute(sql.SQL("CREATE SCHEMA {}").format(ident))
            try:
                monkeypatch.setenv("DATABASE_URL", url)
                monkeypatch.setenv(
                    "PGOPTIONS",
                    f"-c search_path={schema} -c statement_timeout=8000",
                )
                config = Config("alembic.ini")
                command.upgrade(config, "0002_outbox")
                _seed_catalog(client_ids=(1,), zone_ids=(1,), courier_ids=(1,))
                execute(
                    "INSERT INTO orders "
                    "(client_id, zone_id, courier_id, address, status) "
                    "VALUES (1, 1, 1, 'A', 'assigned'), "
                    "(1, 1, 1, 'B', 'in_transit')"
                )
                with pytest.raises(InternalError) as exc:
                    command.upgrade(config, "head")
                assert "courier_id=1" in str(exc.value)

                execute(
                    "UPDATE orders SET status = 'delivered' "
                    "WHERE address = 'B'"
                )
                command.upgrade(config, "head")

                indexes = {
                    row[0]
                    for row in execute(
                        "SELECT indexname FROM pg_indexes "
                        "WHERE schemaname = current_schema()"
                    )
                }
                assert "one_active_order_per_courier" in indexes
                assert "orders_waiting_queue" in indexes
                assert "one_open_shift" in indexes

                execute(
                    "INSERT INTO shifts (courier_id, zone_id, opened_at) "
                    "VALUES (1, 1, %s)",
                    (_ts(0),),
                )
                with pytest.raises(errors.CheckViolation):
                    execute(
                        "UPDATE shifts SET last_released_at = %s", (_ts(-1),)
                    )
                execute(
                    "UPDATE shifts SET last_released_at = %s, closed_at = %s",
                    (_ts(5), _ts(10)),
                )
                with pytest.raises(errors.CheckViolation):
                    execute(
                        "UPDATE shifts SET last_released_at = %s", (_ts(15),)
                    )

                command.downgrade(config, "0002_outbox")
                command.upgrade(config, "head")
            finally:
                cur.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(ident))


def test_migration_blocks_open_shift_with_unknown_release_history(
    monkeypatch,
):
    url = os.environ["TEST_DATABASE_URL"]
    schema = "matching_idle_" + uuid4().hex
    with closing(psycopg2.connect(url)) as admin:
        admin.autocommit = True
        with admin.cursor() as cur:
            ident = sql.Identifier(schema)
            cur.execute(sql.SQL("CREATE SCHEMA {}").format(ident))
            try:
                monkeypatch.setenv("DATABASE_URL", url)
                monkeypatch.setenv(
                    "PGOPTIONS",
                    f"-c search_path={schema} -c statement_timeout=8000",
                )
                config = Config("alembic.ini")
                command.upgrade(config, "0002_outbox")
                _seed_catalog(
                    client_ids=(1,), zone_ids=(1,), courier_ids=(1, 2)
                )
                # Courier 1 opened shift 3h ago and delivered an order 1h ago.
                # Courier 2 opened shift 2h ago and took no orders.
                execute(
                    "INSERT INTO shifts (id, courier_id, zone_id, opened_at) "
                    "OVERRIDING SYSTEM VALUE VALUES "
                    "(10, 1, 1, %s), (20, 2, 1, %s)",
                    (_ts(-180), _ts(-120)),
                )
                execute(
                    "INSERT INTO orders "
                    "(client_id, zone_id, courier_id, address, status, "
                    "created_at) VALUES "
                    "(1, 1, 1, 'Delivered St', 'delivered', %s), "
                    "(1, 1, NULL, 'Unassigned Cancel', 'cancelled', %s)",
                    (_ts(-60), _ts(-50)),
                )
                with pytest.raises(InternalError) as exc:
                    command.upgrade(config, "head")
                assert "shift_id=10" in str(exc.value)
                assert "courier_id=1" in str(exc.value)

                # Closing shift 10 resolves the unknown open-shift history.
                execute(
                    "UPDATE shifts SET closed_at = %s WHERE id = 10",
                    (_ts(-30),),
                )
                command.upgrade(config, "head")

                waiting_id = execute(
                    "INSERT INTO orders (client_id, zone_id, address) "
                    "VALUES (1, 1, 'Next Order') RETURNING id"
                )[0][0]
                res = match_one(1)
                assert res.status == "assigned"
                assert res.order_id == waiting_id
                assert res.courier_id == 2
                assert res.shift_id == 20
            finally:
                cur.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(ident))


def test_migration_allows_new_shift_in_other_zone_but_blocks_same_zone(
    monkeypatch,
):
    url = os.environ["TEST_DATABASE_URL"]
    schema = "matching_zone_" + uuid4().hex
    with closing(psycopg2.connect(url)) as admin:
        admin.autocommit = True
        with admin.cursor() as cur:
            ident = sql.Identifier(schema)
            cur.execute(sql.SQL("CREATE SCHEMA {}").format(ident))
            try:
                monkeypatch.setenv("DATABASE_URL", url)
                monkeypatch.setenv(
                    "PGOPTIONS",
                    f"-c search_path={schema} -c statement_timeout=8000",
                )
                config = Config("alembic.ini")
                command.upgrade(config, "0002_outbox")
                _seed_catalog(
                    client_ids=(1,), zone_ids=(1, 2), courier_ids=(1,)
                )
                # Delivered order in zone 1, closed shift in zone 1,
                # then reopened shift in the SAME zone 1 -> must block.
                execute(
                    "INSERT INTO shifts (id, courier_id, zone_id, opened_at, "
                    "closed_at) OVERRIDING SYSTEM VALUE VALUES "
                    "(10, 1, 1, %s, %s), (11, 1, 1, %s, NULL)",
                    (_ts(-180), _ts(-60), _ts(-30)),
                )
                execute(
                    "INSERT INTO orders (client_id, zone_id, courier_id, "
                    "address, status, created_at) VALUES "
                    "(1, 1, 1, 'Zone A St', 'delivered', %s)",
                    (_ts(-120),),
                )
                with pytest.raises(InternalError) as exc:
                    command.upgrade(config, "head")
                assert "shift_id=11" in str(exc.value)
                assert "courier_id=1" in str(exc.value)

                # Close shift 11 in zone 1 and open a new shift in zone 2:
                # zone 1 order cannot belong to zone 2 -> upgrade must pass.
                execute(
                    "UPDATE shifts SET closed_at = %s WHERE id = 11",
                    (_ts(-20),),
                )
                execute(
                    "INSERT INTO shifts (id, courier_id, zone_id, opened_at) "
                    "OVERRIDING SYSTEM VALUE VALUES (12, 1, 2, %s)",
                    (_ts(-10),),
                )
                command.upgrade(config, "head")
                assert execute(
                    "SELECT last_released_at FROM shifts WHERE id = 12"
                ) == [(None,)]

                order_b = execute(
                    "INSERT INTO orders (client_id, zone_id, address) "
                    "VALUES (1, 2, 'Zone B St') RETURNING id"
                )[0][0]
                res = match_one(2)
                assert res.status == "assigned"
                assert res.order_id == order_b
                assert res.courier_id == 1
                assert res.shift_id == 12
            finally:
                cur.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(ident))


def test_match_one_zone_not_found_no_order_no_courier(database):
    with pytest.raises(ZoneNotFound):
        match_one(999)

    _seed_catalog(client_ids=(1,), zone_ids=(1,), courier_ids=(1,))
    res_empty = match_one(1)
    assert res_empty.status == "no_order"
    assert res_empty.zone_id == 1
    assert execute("SELECT count(*) FROM outbox")[0][0] == 0

    order_id = execute(
        "INSERT INTO orders (client_id, zone_id, address) "
        "VALUES (1, 1, 'Main St') RETURNING id"
    )[0][0]
    res_no_courier = match_one(1)
    assert res_no_courier.status == "no_courier"
    assert res_no_courier.order_id == order_id
    assert execute(
        "SELECT status, courier_id FROM orders WHERE id = %s", (order_id,)
    ) == [("created", None)]
    assert execute("SELECT count(*) FROM outbox")[0][0] == 0


def test_match_one_queue_idle_priority_and_outbox_contract(database):
    _seed_catalog(
        client_ids=(1,), zone_ids=(1, 2), courier_ids=(1, 2, 3, 4, 5)
    )
    # Courier 1: busy in zone 2 (must be excluded even if open shift existed)
    # Courier 2: open shift in zone 1, released 1 minute ago
    # Courier 3: open shift in zone 1, idle for 30 minutes (wins!)
    # Courier 4: open shift in zone 1, idle for 30 minutes (loses tie by ID)
    # Courier 5: closed shift in zone 1
    execute(
        "INSERT INTO shifts (id, courier_id, zone_id, opened_at, "
        "last_released_at, closed_at) OVERRIDING SYSTEM VALUE VALUES "
        "(11, 2, 1, %s, %s, NULL), "
        "(12, 3, 1, %s, NULL, NULL), "
        "(13, 4, 1, %s, NULL, NULL), "
        "(14, 5, 1, %s, NULL, %s)",
        (_ts(-60), _ts(-1), _ts(-30), _ts(-30), _ts(-120), _ts(-10)),
    )
    execute(
        "INSERT INTO orders (id, client_id, zone_id, address, created_at) "
        "OVERRIDING SYSTEM VALUE VALUES "
        "(102, 1, 1, 'Second', %s), "
        "(101, 1, 1, 'First', %s), "
        "(100, 1, 2, 'Other zone', %s)",
        (_ts(0), _ts(0), _ts(-5)),
    )

    first = match_one(1)
    assert first.status == "assigned"
    assert first.zone_id == 1
    assert first.order_id == 101
    assert first.courier_id == 3
    assert first.shift_id == 12
    assert isinstance(first.event_id, UUID)

    outbox_rows = execute(
        "SELECT event_id, schema_version, event_type, zone_id, payload, "
        "published_at FROM outbox"
    )
    assert len(outbox_rows) == 1
    ev_id, schema_ver, ev_type, z_id, payload, published_at = outbox_rows[0]
    assert UUID(str(ev_id)) == first.event_id
    assert schema_ver == 1
    assert ev_type == "order.assigned"
    assert z_id == 1
    assert payload == {
        "order_id": 101,
        "courier_id": 3,
        "shift_id": 12,
        "previous_status": "created",
        "new_status": "assigned",
    }
    assert published_at is None

    # Repeat call assigns the next order (102) to courier 4, never duplicates
    second = match_one(1)
    assert second.status == "assigned"
    assert second.order_id == 102
    assert second.courier_id == 4
    assert second.shift_id == 13

    third = match_one(1)
    assert third.status == "no_order"
    assert execute("SELECT count(*) FROM outbox")[0][0] == 2


def test_match_one_excludes_courier_active_in_other_zone(database):
    _seed_catalog(client_ids=(1,), zone_ids=(1, 2), courier_ids=(1,))
    execute(
        "INSERT INTO shifts (courier_id, zone_id, opened_at) "
        "VALUES (1, 1, %s)",
        (_ts(-30),),
    )
    execute(
        "INSERT INTO orders (client_id, zone_id, courier_id, address, status) "
        "VALUES (1, 2, 1, 'Active in zone 2', 'in_transit')"
    )
    waiting_id = execute(
        "INSERT INTO orders (client_id, zone_id, address) "
        "VALUES (1, 1, 'Waiting in zone 1') RETURNING id"
    )[0][0]

    result = match_one(1)
    assert result.status == "no_courier"
    assert result.order_id == waiting_id
    assert execute("SELECT count(*) FROM outbox")[0][0] == 0


def test_match_one_rolls_back_on_outbox_error(database, monkeypatch):
    _seed_catalog(client_ids=(1,), zone_ids=(1,), courier_ids=(1,))
    execute("INSERT INTO shifts (courier_id, zone_id) VALUES (1, 1)")
    order_id = execute(
        "INSERT INTO orders (client_id, zone_id, address) "
        "VALUES (1, 1, 'Rollback St') RETURNING id"
    )[0][0]

    def failing_outbox(*args, **kwargs):
        raise RuntimeError("Simulated outbox write failure")

    monkeypatch.setattr(
        matching_service, "insert_outbox_event", failing_outbox
    )
    with pytest.raises(RuntimeError, match="Simulated outbox write failure"):
        match_one(1)

    assert execute(
        "SELECT status, courier_id FROM orders WHERE id = %s", (order_id,)
    ) == [("created", None)]
    assert execute("SELECT count(*) FROM outbox")[0][0] == 0


def test_concurrent_match_one_single_courier_two_orders(database):
    _seed_catalog(client_ids=(1,), zone_ids=(1,), courier_ids=(1,))
    execute("INSERT INTO shifts (courier_id, zone_id) VALUES (1, 1)")
    execute(
        "INSERT INTO orders (id, client_id, zone_id, address, created_at) "
        "OVERRIDING SYSTEM VALUE VALUES "
        "(10, 1, 1, 'Older', %s), (11, 1, 1, 'Newer', %s)",
        (_ts(0), _ts(1)),
    )

    barrier = threading.Barrier(2)

    def worker():
        barrier.wait(timeout=5)
        return match_one(1)

    with ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(worker)
        f2 = pool.submit(worker)
        results = [f1.result(timeout=10), f2.result(timeout=10)]

    statuses = sorted(r.status for r in results)
    assert statuses == ["assigned", "no_courier"]
    assert execute(
        "SELECT id, status, courier_id FROM orders ORDER BY id"
    ) == [(10, "assigned", 1), (11, "created", None)]
    assert execute("SELECT count(*) FROM outbox")[0][0] == 1


def test_direct_concurrent_write_blocked_by_unique_index(database):
    _seed_catalog(client_ids=(1,), zone_ids=(1,), courier_ids=(1,))
    execute(
        "INSERT INTO orders (id, client_id, zone_id, address) "
        "OVERRIDING SYSTEM VALUE VALUES "
        "(1, 1, 1, 'One'), (2, 1, 1, 'Two')"
    )

    def second_assign(conn):
        with conn, conn.cursor() as cur:
            cur.execute(
                "UPDATE orders SET courier_id = 1, status = 'assigned' "
                "WHERE id = 2"
            )

    with (
        closing(connect()) as first,
        closing(connect()) as second,
        closing(connect()) as observer,
        ThreadPoolExecutor(max_workers=1) as pool,
    ):
        observer.autocommit = True
        first_pid = first.get_backend_pid()
        second_pid = second.get_backend_pid()
        with first, first.cursor() as cur:
            cur.execute(
                "UPDATE orders SET courier_id = 1, status = 'assigned' "
                "WHERE id = 1"
            )
            pending = pool.submit(second_assign, second)
            _wait_for_block(observer, first_pid, second_pid)
        with pytest.raises(errors.UniqueViolation) as conflict:
            pending.result(timeout=10)
        assert (
            conflict.value.diag.constraint_name
            == "one_active_order_per_courier"
        )


def test_concurrent_fifo_two_match_one_commit(database, monkeypatch):
    _seed_catalog(client_ids=(1,), zone_ids=(1,), courier_ids=(1, 2))
    execute(
        "INSERT INTO shifts (courier_id, zone_id, opened_at) VALUES "
        "(1, 1, %s), (2, 1, %s)",
        (_ts(-20), _ts(-10)),
    )
    execute(
        "INSERT INTO orders (id, client_id, zone_id, address, created_at) "
        "OVERRIDING SYSTEM VALUE VALUES "
        "(10, 1, 1, 'Old', %s), (11, 1, 1, 'New', %s)",
        (_ts(0), _ts(0)),
    )

    real_connect = connect
    real_insert_outbox = matching_service.insert_outbox_event
    pids: list[int] = []
    pids_lock = threading.Lock()
    first_pid_ready = threading.Event()
    second_pid_ready = threading.Event()
    first_before_commit = threading.Event()
    release_first = threading.Event()

    def tracking_connect():
        conn = real_connect()
        with pids_lock:
            pids.append(conn.get_backend_pid())
            if len(pids) == 1:
                first_pid_ready.set()
            elif len(pids) == 2:
                second_pid_ready.set()
        return conn

    held = {"done": False}

    def holding_outbox(cursor, **kwargs):
        event_id = real_insert_outbox(cursor, **kwargs)
        if not held["done"]:
            held["done"] = True
            first_before_commit.set()
            assert release_first.wait(timeout=5)
        return event_id

    monkeypatch.setattr(matching_service, "connect", tracking_connect)
    monkeypatch.setattr(
        matching_service, "insert_outbox_event", holding_outbox
    )

    with (
        closing(real_connect()) as observer,
        ThreadPoolExecutor(max_workers=2) as pool,
    ):
        observer.autocommit = True
        first_future = pool.submit(match_one, 1)
        try:
            assert first_pid_ready.wait(timeout=5)
            assert first_before_commit.wait(timeout=5)
            second_future = pool.submit(match_one, 1)
            assert second_pid_ready.wait(timeout=5)
            _wait_for_block(observer, pids[0], pids[1])
        finally:
            release_first.set()

        first_res = first_future.result(timeout=10)
        second_res = second_future.result(timeout=10)

    assert first_res.status == "assigned"
    assert first_res.order_id == 10
    assert first_res.courier_id == 1
    assert second_res.status == "assigned"
    assert second_res.order_id == 11
    assert second_res.courier_id == 2
    assert execute(
        "SELECT id, status, courier_id FROM orders ORDER BY id"
    ) == [(10, "assigned", 1), (11, "assigned", 2)]
    outbox_rows = execute("SELECT event_type, payload FROM outbox ORDER BY id")
    assert len(outbox_rows) == 2
    assert outbox_rows[0][0] == "order.assigned"
    assert outbox_rows[0][1]["order_id"] == 10
    assert outbox_rows[0][1]["courier_id"] == 1
    assert outbox_rows[1][0] == "order.assigned"
    assert outbox_rows[1][1]["order_id"] == 11
    assert outbox_rows[1][1]["courier_id"] == 2


def test_concurrent_fifo_two_match_one_rollback(database, monkeypatch):
    _seed_catalog(client_ids=(1,), zone_ids=(1,), courier_ids=(1, 2))
    execute(
        "INSERT INTO shifts (courier_id, zone_id, opened_at) VALUES "
        "(1, 1, %s), (2, 1, %s)",
        (_ts(-20), _ts(-10)),
    )
    execute(
        "INSERT INTO orders (id, client_id, zone_id, address, created_at) "
        "OVERRIDING SYSTEM VALUE VALUES "
        "(10, 1, 1, 'Old', %s), (11, 1, 1, 'New', %s)",
        (_ts(0), _ts(0)),
    )

    real_connect = connect
    real_insert_outbox = matching_service.insert_outbox_event
    pids: list[int] = []
    pids_lock = threading.Lock()
    first_pid_ready = threading.Event()
    second_pid_ready = threading.Event()
    first_before_fail = threading.Event()
    release_first = threading.Event()

    def tracking_connect():
        conn = real_connect()
        with pids_lock:
            pids.append(conn.get_backend_pid())
            if len(pids) == 1:
                first_pid_ready.set()
            elif len(pids) == 2:
                second_pid_ready.set()
        return conn

    failed = {"done": False}

    def failing_outbox_once(cursor, **kwargs):
        if not failed["done"]:
            failed["done"] = True
            first_before_fail.set()
            assert release_first.wait(timeout=5)
            raise RuntimeError("Simulated rollback of first match_one")
        return real_insert_outbox(cursor, **kwargs)

    monkeypatch.setattr(matching_service, "connect", tracking_connect)
    monkeypatch.setattr(
        matching_service, "insert_outbox_event", failing_outbox_once
    )

    with (
        closing(real_connect()) as observer,
        ThreadPoolExecutor(max_workers=2) as pool,
    ):
        observer.autocommit = True
        first_future = pool.submit(match_one, 1)
        try:
            assert first_pid_ready.wait(timeout=5)
            assert first_before_fail.wait(timeout=5)
            second_future = pool.submit(match_one, 1)
            assert second_pid_ready.wait(timeout=5)
            _wait_for_block(observer, pids[0], pids[1])
        finally:
            release_first.set()

        with pytest.raises(RuntimeError, match="Simulated rollback"):
            first_future.result(timeout=10)
        second_res = second_future.result(timeout=10)

    assert second_res.status == "assigned"
    assert second_res.order_id == 10
    assert second_res.courier_id == 1
    assert execute(
        "SELECT id, status, courier_id FROM orders ORDER BY id"
    ) == [(10, "assigned", 1), (11, "created", None)]
    outbox_rows = execute("SELECT event_type, payload FROM outbox ORDER BY id")
    assert len(outbox_rows) == 1
    assert outbox_rows[0][0] == "order.assigned"
    assert outbox_rows[0][1]["order_id"] == 10
    assert outbox_rows[0][1]["courier_id"] == 1


def test_different_zones_are_independent(database):
    _seed_catalog(client_ids=(1,), zone_ids=(1, 2), courier_ids=(1, 2))
    execute("INSERT INTO shifts (courier_id, zone_id) VALUES (1, 1), (2, 2)")
    execute(
        "INSERT INTO orders (id, client_id, zone_id, address) "
        "OVERRIDING SYSTEM VALUE VALUES "
        "(1, 1, 1, 'Zone A'), (2, 1, 2, 'Zone B')"
    )

    with closing(connect()) as holder_a:
        with holder_a.cursor() as cur:
            cur.execute("SELECT id FROM zones WHERE id = 1 FOR NO KEY UPDATE")
            # Zone B must commit while Zone A lock is still held
            res_b = match_one(2)
            assert res_b.status == "assigned"
            assert res_b.order_id == 2
            assert res_b.courier_id == 2
            assert execute("SELECT status FROM orders WHERE id = 2") == [
                ("assigned",)
            ]
        holder_a.rollback()


def test_shift_close_race_waits_and_rechecks(database, monkeypatch):
    _seed_catalog(client_ids=(1,), zone_ids=(1,), courier_ids=(1, 2))
    execute(
        "INSERT INTO shifts (id, courier_id, zone_id, opened_at) "
        "OVERRIDING SYSTEM VALUE VALUES "
        "(10, 1, 1, %s), (20, 2, 1, %s)",
        (_ts(-30), _ts(-10)),
    )
    execute(
        "INSERT INTO orders (id, client_id, zone_id, address) "
        "OVERRIDING SYSTEM VALUE VALUES (100, 1, 1, 'Race St')"
    )

    real_connect = connect
    matcher_pid: list[int] = []
    pid_ready = threading.Event()

    def tracking_connect():
        conn = real_connect()
        matcher_pid.append(conn.get_backend_pid())
        pid_ready.set()
        return conn

    monkeypatch.setattr(matching_service, "connect", tracking_connect)

    with (
        closing(real_connect()) as closer,
        closing(real_connect()) as observer,
        ThreadPoolExecutor(max_workers=1) as pool,
    ):
        observer.autocommit = True
        closer_pid = closer.get_backend_pid()
        with closer, closer.cursor() as cur:
            # Hold shift 10 row lock, then close it before releasing
            cur.execute("SELECT id FROM shifts WHERE id = 10 FOR UPDATE")
            future = pool.submit(match_one, 1)
            assert pid_ready.wait(timeout=5)
            _wait_for_block(observer, closer_pid, matcher_pid[0])
            cur.execute(
                "UPDATE shifts SET closed_at = clock_timestamp() WHERE id = 10"
            )
        # After commit, match_one rechecks shift 10 (closed) and picks shift 20
        res = future.result(timeout=10)
        assert res.status == "assigned"
        assert res.courier_id == 2
        assert res.shift_id == 20


def test_retry_on_real_unique_index_conflict_and_exhaustion(
    database, monkeypatch
):
    _seed_catalog(client_ids=(1,), zone_ids=(1, 2), courier_ids=(1, 2))
    execute(
        "INSERT INTO shifts (id, courier_id, zone_id, opened_at) "
        "OVERRIDING SYSTEM VALUE VALUES "
        "(10, 1, 1, %s), (20, 2, 1, %s)",
        (_ts(-30), _ts(-10)),
    )
    execute(
        "INSERT INTO orders (id, client_id, zone_id, address) "
        "OVERRIDING SYSTEM VALUE VALUES "
        "(100, 1, 1, 'Target'), (200, 1, 2, 'Competing')"
    )

    real_find_order = matching_repo.find_oldest_waiting_order
    state = {"calls": 0}

    def inject_conflict_once(cursor, zone_id):
        res = real_find_order(cursor, zone_id)
        state["calls"] += 1
        if state["calls"] == 2:
            # Direct competing writer assigns courier 1 right before UPDATE
            execute(
                "UPDATE orders SET courier_id = 1, status = 'assigned' "
                "WHERE id = 200"
            )
        return res

    monkeypatch.setattr(
        matching_repo, "find_oldest_waiting_order", inject_conflict_once
    )
    result = match_one(1)
    assert result.status == "assigned"
    assert result.order_id == 100
    assert result.courier_id == 2
    assert result.shift_id == 20


def test_retry_exhausted_and_non_retryable_unique_error(database, monkeypatch):
    _seed_catalog(client_ids=(1,), zone_ids=(1,), courier_ids=(1,))
    execute("INSERT INTO shifts (courier_id, zone_id) VALUES (1, 1)")
    execute(
        "INSERT INTO orders (id, client_id, zone_id, address) "
        "OVERRIDING SYSTEM VALUE VALUES (100, 1, 1, 'Exhausted St')"
    )

    # 1. Non-retryable UniqueViolation (outbox event_id duplicate) fails fast
    fixed_id = uuid4()
    execute(
        "INSERT INTO outbox (event_id, event_type, zone_id, occurred_at, "
        "payload) VALUES (%s, 'order.assigned', 1, %s, '{}')",
        (str(fixed_id), _ts(0)),
    )
    calls = {"count": 0}
    real_insert = matching_service.insert_outbox_event

    def dup_outbox(cursor, **kwargs):
        calls["count"] += 1
        kwargs["event_id"] = fixed_id
        return real_insert(cursor, **kwargs)

    monkeypatch.setattr(matching_service, "insert_outbox_event", dup_outbox)
    with pytest.raises(errors.UniqueViolation):
        match_one(1)
    assert calls["count"] == 1
    assert execute("SELECT status FROM orders WHERE id = 100") == [
        ("created",)
    ]

    # 2. Persistent state change exhausts MAX_ATTEMPTS
    monkeypatch.setattr(matching_service, "insert_outbox_event", real_insert)
    rechecks = {"count": 0}
    real_find_best = matching_repo.find_best_courier

    def always_stale(cursor, zone_id):
        rechecks["count"] += 1
        real = real_find_best(cursor, zone_id)
        if rechecks["count"] % 2 == 0:
            return (-1, -1)
        return real

    monkeypatch.setattr(matching_repo, "find_best_courier", always_stale)
    with pytest.raises(MatchingRetryExhausted) as exc:
        match_one(1)
    assert exc.value.attempts == 3
    assert execute("SELECT status FROM orders WHERE id = 100") == [
        ("created",)
    ]


def test_python_selection_matches_sql_on_same_dataset(database):
    _seed_catalog(
        client_ids=(1,),
        zone_ids=(1, 2),
        courier_ids=(1, 2, 3, 4, 5, 6),
    )
    execute(
        "INSERT INTO shifts (id, courier_id, zone_id, opened_at, closed_at, "
        "last_released_at) OVERRIDING SYSTEM VALUE VALUES "
        "(1, 5, 1, %s, NULL, %s), "
        "(2, 4, 1, %s, NULL, NULL), "
        "(3, 2, 1, %s, NULL, NULL), "
        "(4, 1, 1, %s, NULL, NULL), "
        "(5, 3, 1, %s, %s, NULL), "
        "(6, 6, 2, %s, NULL, NULL)",
        (
            _ts(-60),
            _ts(-1),
            _ts(-30),
            _ts(-30),
            _ts(-90),
            _ts(-120),
            _ts(-5),
            _ts(-120),
        ),
    )
    execute(
        "INSERT INTO orders (id, client_id, zone_id, address, status, "
        "courier_id, created_at) OVERRIDING SYSTEM VALUE VALUES "
        "(20, 1, 1, 'Newer', 'created', NULL, %s), "
        "(12, 1, 1, 'Tie B', 'created', NULL, %s), "
        "(10, 1, 1, 'Tie A', 'created', NULL, %s), "
        "(1, 1, 1, 'Busy', 'assigned', 1, %s), "
        "(2, 1, 2, 'Other Zone', 'created', NULL, %s)",
        (_ts(5), _ts(0), _ts(0), _ts(-5), _ts(-10)),
    )

    order_rows = execute(
        "SELECT id, zone_id, status, created_at FROM orders ORDER BY id"
    )
    order_candidates = [
        OrderCandidate(id=r[0], zone_id=r[1], status=r[2], created_at=r[3])
        for r in order_rows
    ]
    shift_rows = execute(
        """
        SELECT s.id, s.courier_id, s.zone_id, s.opened_at, s.closed_at,
               s.last_released_at,
               EXISTS (
                   SELECT 1 FROM orders AS o
                   WHERE o.courier_id = s.courier_id
                     AND o.status IN ('assigned', 'in_transit')
               )
        FROM shifts AS s
        ORDER BY s.id
        """
    )
    courier_candidates = [
        CourierCandidate(
            shift_id=r[0],
            courier_id=r[1],
            zone_id=r[2],
            opened_at=r[3],
            closed_at=r[4],
            last_released_at=r[5],
            has_active_order=r[6],
        )
        for r in shift_rows
    ]

    py_order = select_next_order(order_candidates, zone_id=1)
    py_courier = select_best_courier(courier_candidates, zone_id=1)
    assert py_order is not None
    assert py_courier is not None

    with closing(connect()) as conn, conn.cursor() as cur:
        sql_order_id = matching_repo.find_oldest_waiting_order(cur, 1)
        sql_courier = matching_repo.find_best_courier(cur, 1)
        conn.rollback()

    assert sql_order_id == py_order.id == 10
    assert (
        sql_courier
        == (py_courier.shift_id, py_courier.courier_id)
        == (
            3,
            2,
        )
    )

    result = match_one(1)
    assert result.status == "assigned"
    assert result.order_id == py_order.id
    assert result.courier_id == py_courier.courier_id
    assert result.shift_id == py_courier.shift_id
