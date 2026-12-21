"""Integration tests for orders/shifts API (API-01..API-11) on Postgres 17."""

import os
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import UTC, datetime, timedelta
from time import monotonic, sleep
from uuid import uuid4

import psycopg2
import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from psycopg2 import errors, sql

from delivery import db as db_module
from delivery._errors import ConflictError
from delivery.api import app
from delivery.db import connect
from delivery.matching import match_one
from delivery.matching.services import matching as matching_service
from delivery.orders.services import creation as orders_creation
from delivery.orders.services import transitions as orders_transitions
from delivery.shifts.services import shifts as shifts_service


@pytest.fixture
def database(monkeypatch):
    url = os.environ["TEST_DATABASE_URL"]
    schema = "orders_api_" + uuid4().hex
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
                yield
            finally:
                cur.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(ident))


def execute(query, params=()):
    with closing(connect()) as conn, conn, conn.cursor() as cur:
        cur.execute(query, params)
        return cur.fetchall() if cur.description else None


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


def _seed_entities(api: TestClient):
    client = api.post(
        "/clients",
        json={"name": "Иван", "phone": "+79990001122", "email": "i@ex.com"},
    ).json()
    courier = api.post(
        "/couriers",
        json={
            "name": "Алексей",
            "phone": "+79990002233",
            "transport_type": "bike",
        },
    ).json()
    zone = api.post(
        "/zones",
        json={
            "name": "Центр",
            "code": "CENTER",
            "description": "Центральный район",
        },
    ).json()
    return client, courier, zone


def test_api01_crud_persistence_and_constraints(database):
    with TestClient(app) as api:
        client, courier, zone = _seed_entities(api)
        unused = api.post("/zones", json={"name": "Временная"}).json()

        dup_phone = api.post(
            "/clients", json={"name": "Другой", "phone": "+79990001122"}
        )
        assert dup_phone.status_code == 409
        assert dup_phone.json()["error"]["code"] == "DUPLICATE_VALUE"

        shift = api.post(
            "/shifts",
            json={"courier_id": courier["id"], "zone_id": zone["id"]},
        )
        assert shift.status_code == 201
        shift_body = shift.json()

        second_shift = api.post(
            "/shifts",
            json={"courier_id": courier["id"], "zone_id": zone["id"]},
        )
        assert second_shift.status_code == 409
        assert second_shift.json()["error"]["code"] == "ACTIVE_SHIFT_EXISTS"

        order = api.post(
            "/orders",
            json={
                "client_id": client["id"],
                "zone_id": zone["id"],
                "address": "ул. Светланская, 45",
                "weight_kg": 2.5,
                "priority": "urgent",
                "delivery_fee": 350.0,
                "recipient_name": "Мария",
                "recipient_phone": "+79995554433",
                "comment": "Домофон 12",
            },
        )
        assert order.status_code == 201
        order_body = order.json()
        assert order_body["status"] == "created"
        assert order_body["courier_id"] is None
        assert order_body["weight_kg"] == 2.5
        assert order_body["delivery_fee"] == 350.0
        assert order.headers.get("X-Request-ID")

        patched = api.patch(
            f"/orders/{order_body['id']}",
            json={"comment": "Позвонить заранее"},
        )
        assert patched.status_code == 200
        assert patched.json()["comment"] == "Позвонить заранее"
        assert patched.json()["address"] == "ул. Светланская, 45"

        assert api.delete(f"/zones/{unused['id']}").status_code == 204
        assert api.get("/docs").status_code == 200

    with TestClient(app) as api:
        fetched = api.get(f"/orders/{order_body['id']}")
        assert fetched.status_code == 200
        assert fetched.json()["comment"] == "Позвонить заранее"
        assert api.get(f"/shifts/{shift_body['id']}").status_code == 200
        with pytest.raises(errors.ForeignKeyViolation):
            execute(
                "INSERT INTO orders (client_id, zone_id, address) "
                "VALUES (999, %s, 'Bad')",
                (zone["id"],),
            )


def test_api02_validation_errors_and_no_side_effects(database):
    with TestClient(app) as api:
        client, courier, zone = _seed_entities(api)
        other_courier = api.post("/couriers", json={"name": "Пётр"}).json()
        api.post(
            "/shifts",
            json={"courier_id": courier["id"], "zone_id": zone["id"]},
        )

        # Invalid payloads -> 422
        for payload in (
            {
                "client_id": client["id"],
                "zone_id": zone["id"],
                "address": "   ",
            },
            {
                "client_id": client["id"],
                "zone_id": zone["id"],
                "address": "Main 1",
                "weight_kg": 0,
            },
        ):
            resp = api.post("/orders", json=payload)
            assert resp.status_code == 422
            assert resp.json()["error"]["code"] == "VALIDATION_ERROR"

        # Unknown zone -> 404
        missing_zone = api.post(
            "/orders",
            json={
                "client_id": client["id"],
                "zone_id": 999,
                "address": "Main 1",
            },
        )
        assert missing_zone.status_code == 404
        assert missing_zone.json()["error"]["code"] == "NOT_FOUND"

        assert api.get("/orders/999").status_code == 404

        order = api.post(
            "/orders",
            json={
                "client_id": client["id"],
                "zone_id": zone["id"],
                "address": "Main 1",
            },
        ).json()
        outbox_before = execute("SELECT count(*) FROM outbox")[0][0]
        hist_before = execute("SELECT count(*) FROM order_status_history")[0][
            0
        ]

        bad_deliver = api.post(
            f"/orders/{order['id']}/deliver",
            json={"courier_id": courier["id"]},
        )
        assert bad_deliver.status_code == 409
        assert (
            bad_deliver.json()["error"]["code"] == "INVALID_STATUS_TRANSITION"
        )

        match_one(zone["id"])
        outbox_after_match = execute("SELECT count(*) FROM outbox")[0][0]
        hist_after_match = execute(
            "SELECT count(*) FROM order_status_history"
        )[0][0]
        assert outbox_after_match == outbox_before + 1
        assert hist_after_match == hist_before + 1

        wrong_courier = api.post(
            f"/orders/{order['id']}/pickup",
            json={"courier_id": other_courier["id"]},
        )
        assert wrong_courier.status_code == 409
        assert wrong_courier.json()["error"]["code"] == "COURIER_MISMATCH"
        assert (
            execute("SELECT count(*) FROM outbox")[0][0] == outbox_after_match
        )
        assert (
            execute("SELECT count(*) FROM order_status_history")[0][0]
            == hist_after_match
        )


def test_pagination_filters_and_order_history(database):
    with TestClient(app) as api:
        client, courier, zone = _seed_entities(api)
        api.post(
            "/shifts",
            json={"courier_id": courier["id"], "zone_id": zone["id"]},
        )
        o1 = api.post(
            "/orders",
            json={
                "client_id": client["id"],
                "zone_id": zone["id"],
                "address": "A",
                "priority": "urgent",
            },
        ).json()
        o2 = api.post(
            "/orders",
            json={
                "client_id": client["id"],
                "zone_id": zone["id"],
                "address": "B",
                "priority": "normal",
            },
        ).json()
        assert match_one(zone["id"]).order_id == o1["id"]

        for path in ("/clients", "/couriers", "/zones", "/shifts", "/orders"):
            page = api.get(path, params={"limit": 1, "offset": 0}).json()
            assert set(page.keys()) == {"items", "total", "limit", "offset"}
            assert page["limit"] == 1
            assert page["offset"] == 0
            assert len(page["items"]) == 1

        filtered = api.get(
            "/orders",
            params={
                "zone_id": zone["id"],
                "status": ["created", "assigned"],
                "priority": "urgent",
                "sort_by": "id",
                "sort_order": "asc",
                "created_from": (datetime.now(UTC) - timedelta(hours=1))
                .isoformat()
                .replace("+00:00", "Z"),
            },
        ).json()
        assert filtered["total"] == 1
        assert filtered["items"][0]["id"] == o1["id"]
        assert filtered["items"][0]["status"] == "assigned"

        only_created = api.get("/orders", params={"status": "created"}).json()
        assert [item["id"] for item in only_created["items"]] == [o2["id"]]

        assert (
            api.post(
                f"/orders/{o1['id']}/pickup",
                json={"courier_id": courier["id"]},
            ).status_code
            == 200
        )
        assert (
            api.post(
                f"/orders/{o1['id']}/deliver",
                json={"courier_id": courier["id"]},
            ).status_code
            == 200
        )
        history = api.get(f"/orders/{o1['id']}/history").json()
        assert history["order_id"] == o1["id"]
        assert [
            (item["previous_status"], item["new_status"], item["actor_type"])
            for item in history["items"]
        ] == [
            (None, "created", "client"),
            ("created", "assigned", "system"),
            ("assigned", "in_transit", "courier"),
            ("in_transit", "delivered", "courier"),
        ]


def test_courier_soft_deactivation_and_zone_drain_mode(database):
    with TestClient(app) as api:
        client, courier, zone = _seed_entities(api)
        shift = api.post(
            "/shifts",
            json={"courier_id": courier["id"], "zone_id": zone["id"]},
        ).json()
        o1 = api.post(
            "/orders",
            json={
                "client_id": client["id"],
                "zone_id": zone["id"],
                "address": "First",
            },
        ).json()
        assert match_one(zone["id"]).courier_id == courier["id"]

        deactivated = api.patch(
            f"/couriers/{courier['id']}", json={"is_active": False}
        )
        assert deactivated.status_code == 200
        assert deactivated.json()["is_active"] is False

        o2 = api.post(
            "/orders",
            json={
                "client_id": client["id"],
                "zone_id": zone["id"],
                "address": "Second",
            },
        ).json()
        # Courier can finish the already-assigned order.
        assert (
            api.post(
                f"/orders/{o1['id']}/pickup",
                json={"courier_id": courier["id"]},
            ).status_code
            == 200
        )
        assert (
            api.post(
                f"/orders/{o1['id']}/deliver",
                json={"courier_id": courier["id"]},
            ).status_code
            == 200
        )
        # Deactivated courier must not receive a new order on an open shift.
        assert match_one(zone["id"]).status == "no_courier"
        assert api.post(f"/shifts/{shift['id']}/close").status_code == 200

        reopen = api.post(
            "/shifts",
            json={"courier_id": courier["id"], "zone_id": zone["id"]},
        )
        assert reopen.status_code == 409
        assert reopen.json()["error"]["code"] == "INACTIVE_ENTITY"

        # Active courier opens shift in the zone before zone deactivation.
        c2 = api.post("/couriers", json={"name": "Борис"}).json()
        api.post(
            "/shifts",
            json={"courier_id": c2["id"], "zone_id": zone["id"]},
        )
        assert (
            api.patch(
                f"/zones/{zone['id']}", json={"is_active": False}
            ).status_code
            == 200
        )
        assert (
            api.post(
                "/orders",
                json={
                    "client_id": client["id"],
                    "zone_id": zone["id"],
                    "address": "Blocked",
                },
            ).status_code
            == 409
        )
        c3 = api.post("/couriers", json={"name": "Виктор"}).json()
        assert (
            api.post(
                "/shifts",
                json={"courier_id": c3["id"], "zone_id": zone["id"]},
            ).status_code
            == 409
        )
        # Existing queue in deactivated zone still drains.
        assert (
            api.patch(
                f"/orders/{o2['id']}", json={"comment": "Drain ok"}
            ).status_code
            == 200
        )
        res = match_one(zone["id"])
        assert res.status == "assigned"
        assert res.order_id == o2["id"]
        assert res.courier_id == c2["id"]


def test_api05_close_shift_validation_and_race_with_match_one(
    database, monkeypatch
):
    with TestClient(app) as api:
        client, courier, zone = _seed_entities(api)
        shift = api.post(
            "/shifts",
            json={"courier_id": courier["id"], "zone_id": zone["id"]},
        ).json()
        order = api.post(
            "/orders",
            json={
                "client_id": client["id"],
                "zone_id": zone["id"],
                "address": "Active St",
            },
        ).json()
        match_one(zone["id"])
        resp = api.post(f"/shifts/{shift['id']}/close")
        assert resp.status_code == 409
        assert resp.json()["error"]["code"] == "SHIFT_HAS_ACTIVE_ORDER"

        api.post(
            f"/orders/{order['id']}/pickup",
            json={"courier_id": courier["id"]},
        )
        assert api.post(f"/shifts/{shift['id']}/close").status_code == 409

        api.post(
            f"/orders/{order['id']}/deliver",
            json={"courier_id": courier["id"]},
        )
        # Create a waiting order and race close_shift first vs match_one.
        api.post(
            "/orders",
            json={
                "client_id": client["id"],
                "zone_id": zone["id"],
                "address": "Race St",
            },
        )
        real_connect = connect
        pids: list[int] = []
        pids_lock = threading.Lock()
        first_ready = threading.Event()
        second_ready = threading.Event()
        release_first = threading.Event()
        held = {"done": False}
        real_close = shifts_service.repo.close_shift_row

        def track_connect():
            conn = real_connect()
            with pids_lock:
                pids.append(conn.get_backend_pid())
                if len(pids) == 1:
                    first_ready.set()
                elif len(pids) == 2:
                    second_ready.set()
            return conn

        def hold_close(cur, shift_id, closed_at):
            row = real_close(cur, shift_id, closed_at)
            if not held["done"]:
                held["done"] = True
                assert release_first.wait(timeout=5)
            return row

        monkeypatch.setattr(shifts_service, "connect", track_connect)
        monkeypatch.setattr(matching_service, "connect", track_connect)
        monkeypatch.setattr(shifts_service.repo, "close_shift_row", hold_close)

        with (
            closing(real_connect()) as observer,
            ThreadPoolExecutor(max_workers=2) as pool,
        ):
            observer.autocommit = True
            f_close = pool.submit(shifts_service.close_shift, shift["id"])
            try:
                assert first_ready.wait(timeout=5)
                sleep(0.05)
                f_match = pool.submit(match_one, zone["id"])
                assert second_ready.wait(timeout=5)
                _wait_for_block(observer, pids[0], pids[1])
            finally:
                release_first.set()

            assert f_close.result(timeout=10).closed_at is not None
            assert f_match.result(timeout=10).status == "no_courier"


def test_api06_outbox_error_rolls_back_all_changes(database, monkeypatch):
    def boom(*_args, **_kwargs):
        raise RuntimeError("Simulated outbox error")

    with TestClient(app) as api:
        client, courier, zone = _seed_entities(api)
        api.post(
            "/shifts",
            json={"courier_id": courier["id"], "zone_id": zone["id"]},
        )

        # 1. POST /orders rollback
        with monkeypatch.context() as mp:
            mp.setattr(orders_creation, "insert_outbox_event", boom)
            with pytest.raises(RuntimeError, match="Simulated outbox error"):
                api.post(
                    "/orders",
                    json={
                        "client_id": client["id"],
                        "zone_id": zone["id"],
                        "address": "Rollback 1",
                    },
                )
        assert execute("SELECT count(*) FROM orders")[0][0] == 0
        assert execute("SELECT count(*) FROM order_status_history")[0][0] == 0

        order = api.post(
            "/orders",
            json={
                "client_id": client["id"],
                "zone_id": zone["id"],
                "address": "Normal",
            },
        ).json()
        outbox_count = execute("SELECT count(*) FROM outbox")[0][0]
        hist_count = execute("SELECT count(*) FROM order_status_history")[0][0]

        # 2. match_one rollback
        with monkeypatch.context() as mp:
            mp.setattr(matching_service, "insert_outbox_event", boom)
            with pytest.raises(RuntimeError, match="Simulated outbox error"):
                match_one(zone["id"])
        assert execute(
            "SELECT status, courier_id FROM orders WHERE id = %s",
            (order["id"],),
        ) == [("created", None)]
        assert execute("SELECT count(*) FROM outbox")[0][0] == outbox_count
        assert (
            execute("SELECT count(*) FROM order_status_history")[0][0]
            == hist_count
        )

        match_one(zone["id"])
        outbox_count = execute("SELECT count(*) FROM outbox")[0][0]
        hist_count = execute("SELECT count(*) FROM order_status_history")[0][0]

        # 3. cancel rollback (order, history, shifts.last_released_at, outbox)
        with monkeypatch.context() as mp:
            mp.setattr(orders_transitions, "insert_outbox_event", boom)
            with pytest.raises(RuntimeError, match="Simulated outbox error"):
                api.post(
                    f"/orders/{order['id']}/cancel",
                    json={"reason": "Rollback cancel"},
                )
        assert execute(
            "SELECT status, courier_id FROM orders WHERE id = %s",
            (order["id"],),
        ) == [("assigned", courier["id"])]
        assert execute(
            "SELECT last_released_at FROM shifts WHERE courier_id = %s",
            (courier["id"],),
        ) == [(None,)]
        assert execute("SELECT count(*) FROM outbox")[0][0] == outbox_count
        assert (
            execute("SELECT count(*) FROM order_status_history")[0][0]
            == hist_count
        )

        api.post(
            f"/orders/{order['id']}/pickup",
            json={"courier_id": courier["id"]},
        )
        outbox_count = execute("SELECT count(*) FROM outbox")[0][0]
        hist_count = execute("SELECT count(*) FROM order_status_history")[0][0]

        # 4. deliver rollback (order, history, shifts.last_released_at, outbox)
        with monkeypatch.context() as mp:
            mp.setattr(orders_transitions, "insert_outbox_event", boom)
            with pytest.raises(RuntimeError, match="Simulated outbox error"):
                api.post(
                    f"/orders/{order['id']}/deliver",
                    json={"courier_id": courier["id"]},
                )
        assert execute(
            "SELECT status FROM orders WHERE id = %s", (order["id"],)
        ) == [("in_transit",)]
        assert execute(
            "SELECT last_released_at FROM shifts WHERE courier_id = %s",
            (courier["id"],),
        ) == [(None,)]
        assert execute("SELECT count(*) FROM outbox")[0][0] == outbox_count
        assert (
            execute("SELECT count(*) FROM order_status_history")[0][0]
            == hist_count
        )


def test_api07_cancel_vs_match_one_and_api10_release(database, monkeypatch):
    with TestClient(app) as api:
        client, courier, zone = _seed_entities(api)
        shift = api.post(
            "/shifts",
            json={"courier_id": courier["id"], "zone_id": zone["id"]},
        ).json()
        o_cancel_first = api.post(
            "/orders",
            json={
                "client_id": client["id"],
                "zone_id": zone["id"],
                "address": "Cancel First",
            },
        ).json()
        assert (
            api.post(
                f"/orders/{o_cancel_first['id']}/cancel",
                json={"reason": "Передумал"},
            ).status_code
            == 200
        )
        assert match_one(zone["id"]).status == "no_order"
        assert execute(
            "SELECT status, courier_id FROM orders WHERE id = %s",
            (o_cancel_first["id"],),
        ) == [("cancelled", None)]
        # API-10: cancelling created order must NOT set last_released_at.
        assert execute(
            "SELECT last_released_at FROM shifts WHERE id = %s", (shift["id"],)
        ) == [(None,)]

        o_assign_first = api.post(
            "/orders",
            json={
                "client_id": client["id"],
                "zone_id": zone["id"],
                "address": "Assign First",
            },
        ).json()
        match_one(zone["id"])
        cancelled = api.post(
            f"/orders/{o_assign_first['id']}/cancel",
            json={"reason": "Отмена после назначения"},
        )
        assert cancelled.status_code == 200
        assert cancelled.json()["courier_id"] == courier["id"]
        released_at = execute(
            "SELECT last_released_at FROM shifts WHERE id = %s", (shift["id"],)
        )[0][0]
        assert released_at is not None

        # Race: match_one holds zone lock, cancel waits then sees assigned.
        o_race = api.post(
            "/orders",
            json={
                "client_id": client["id"],
                "zone_id": zone["id"],
                "address": "Race Cancel",
            },
        ).json()
        real_connect = connect
        real_insert = matching_service.insert_outbox_event
        pids: list[int] = []
        pids_lock = threading.Lock()
        first_ready = threading.Event()
        second_ready = threading.Event()
        release_first = threading.Event()
        held = {"done": False}

        def track_connect():
            conn = real_connect()
            with pids_lock:
                pids.append(conn.get_backend_pid())
                if len(pids) == 1:
                    first_ready.set()
                elif len(pids) == 2:
                    second_ready.set()
            return conn

        def hold_match(cur, **kwargs):
            eid = real_insert(cur, **kwargs)
            if not held["done"]:
                held["done"] = True
                assert release_first.wait(timeout=5)
            return eid

        monkeypatch.setattr(matching_service, "connect", track_connect)
        monkeypatch.setattr(orders_transitions, "connect", track_connect)
        monkeypatch.setattr(
            matching_service, "insert_outbox_event", hold_match
        )
        from delivery.orders import CancelOrderRequest, cancel_order

        with (
            closing(real_connect()) as observer,
            ThreadPoolExecutor(max_workers=2) as pool,
        ):
            observer.autocommit = True
            f_match = pool.submit(match_one, zone["id"])
            try:
                assert first_ready.wait(timeout=5)
                sleep(0.05)
                f_cancel = pool.submit(
                    cancel_order,
                    o_race["id"],
                    CancelOrderRequest(reason="Гонка"),
                )
                assert second_ready.wait(timeout=5)
                _wait_for_block(observer, pids[0], pids[1])
            finally:
                release_first.set()

            assert f_match.result(timeout=10).status == "assigned"
            assert f_cancel.result(timeout=10).courier_id == courier["id"]


def test_api07_cancel_first_blocks_match_one_no_assignment(
    database, monkeypatch
):
    with TestClient(app) as api:
        client, courier, zone = _seed_entities(api)
        shift = api.post(
            "/shifts",
            json={"courier_id": courier["id"], "zone_id": zone["id"]},
        ).json()
        order = api.post(
            "/orders",
            json={
                "client_id": client["id"],
                "zone_id": zone["id"],
                "address": "Cancel Blocks Match",
            },
        ).json()

        real_connect = connect
        real_insert = orders_transitions.insert_outbox_event
        cancel_pid: dict[str, int] = {}
        match_pid: dict[str, int] = {}
        lock_held = threading.Event()
        match_ready = threading.Event()
        release_cancel = threading.Event()
        held = {"done": False}

        def cancel_connect():
            conn = real_connect()
            cancel_pid["value"] = conn.get_backend_pid()
            return conn

        def match_connect():
            conn = real_connect()
            match_pid["value"] = conn.get_backend_pid()
            match_ready.set()
            return conn

        def hold_cancel(cur, **kwargs):
            eid = real_insert(cur, **kwargs)
            if not held["done"]:
                held["done"] = True
                lock_held.set()
                assert release_cancel.wait(timeout=5)
            return eid

        monkeypatch.setattr(orders_transitions, "connect", cancel_connect)
        monkeypatch.setattr(matching_service, "connect", match_connect)
        monkeypatch.setattr(
            orders_transitions, "insert_outbox_event", hold_cancel
        )
        from delivery.orders import CancelOrderRequest, cancel_order

        with (
            closing(real_connect()) as observer,
            ThreadPoolExecutor(max_workers=2) as pool,
        ):
            observer.autocommit = True
            f_cancel = pool.submit(
                cancel_order,
                order["id"],
                CancelOrderRequest(reason="Гонка: отмена первой"),
            )
            try:
                assert lock_held.wait(timeout=5)
                f_match = pool.submit(match_one, zone["id"])
                assert match_ready.wait(timeout=5)
                _wait_for_block(
                    observer, cancel_pid["value"], match_pid["value"]
                )
            finally:
                release_cancel.set()

            cancel_result = f_cancel.result(timeout=10)
            match_result = f_match.result(timeout=10)

        assert cancel_result.status == "cancelled"
        assert cancel_result.courier_id is None
        assert match_result.status == "no_order"
        assert match_result.order_id is None
        assert match_result.courier_id is None

        assert execute(
            "SELECT status, courier_id FROM orders WHERE id = %s",
            (order["id"],),
        ) == [("cancelled", None)]
        assert execute(
            "SELECT last_released_at FROM shifts WHERE id = %s",
            (shift["id"],),
        ) == [(None,)]
        assert execute(
            """
            SELECT previous_status, new_status, courier_id, actor_type
            FROM order_status_history
            WHERE order_id = %s
            ORDER BY id
            """,
            (order["id"],),
        ) == [
            (None, "created", None, "client"),
            ("created", "cancelled", None, "client"),
        ]
        assert execute(
            """
            SELECT event_type,
                   payload->>'previous_status',
                   payload->>'courier_id',
                   payload->>'shift_id'
            FROM outbox
            WHERE (payload->>'order_id')::bigint = %s
            ORDER BY id
            """,
            (order["id"],),
        ) == [
            ("order.created", None, None, None),
            ("order.cancelled", "created", None, None),
        ]


def test_api09_cancel_vs_pickup_race_and_api11_zone_change(database):
    with TestClient(app) as api:
        client, courier, zone = _seed_entities(api)
        other_zone = api.post("/zones", json={"name": "Другая"}).json()
        api.post(
            "/shifts",
            json={"courier_id": courier["id"], "zone_id": zone["id"]},
        )
        order = api.post(
            "/orders",
            json={
                "client_id": client["id"],
                "zone_id": zone["id"],
                "address": "Zone Lock St",
            },
        ).json()

        # API-11 in created
        bad_zone_created = api.patch(
            f"/orders/{order['id']}", json={"zone_id": other_zone["id"]}
        )
        assert bad_zone_created.status_code == 409
        assert (
            bad_zone_created.json()["error"]["code"] == "ZONE_CHANGE_FORBIDDEN"
        )

        match_one(zone["id"])
        # API-11 in assigned
        bad_zone_assigned = api.patch(
            f"/orders/{order['id']}", json={"zone_id": other_zone["id"]}
        )
        assert bad_zone_assigned.status_code == 409
        assert (
            bad_zone_assigned.json()["error"]["code"]
            == "ZONE_CHANGE_FORBIDDEN"
        )

        # API-09: concurrent cancel vs pickup on assigned order
        from delivery.orders import (
            CancelOrderRequest,
            CourierActionRequest,
            cancel_order,
            pickup_order,
        )

        barrier = threading.Barrier(2)

        def do_pickup():
            barrier.wait(timeout=5)
            return pickup_order(
                order["id"], CourierActionRequest(courier_id=courier["id"])
            )

        def do_cancel():
            barrier.wait(timeout=5)
            return cancel_order(
                order["id"], CancelOrderRequest(reason="Simultaneous")
            )

        outcomes = []
        with ThreadPoolExecutor(max_workers=2) as pool:
            for fut in (pool.submit(do_pickup), pool.submit(do_cancel)):
                try:
                    res = fut.result(timeout=10)
                    outcomes.append(("ok", res.status))
                except ConflictError as exc:
                    outcomes.append(("err", exc.code))

        ok_outcomes = [o for o in outcomes if o[0] == "ok"]
        err_outcomes = [o for o in outcomes if o[0] == "err"]
        assert len(ok_outcomes) == 1
        assert len(err_outcomes) == 1
        assert err_outcomes[0][1] == "INVALID_STATUS_TRANSITION"
        history = api.get(f"/orders/{order['id']}/history").json()["items"]
        # created -> assigned -> (in_transit | cancelled)
        assert len(history) == 3


def test_lock_timeout_returns_409_without_side_effects(database, monkeypatch):
    with TestClient(app) as api:
        client, _courier, zone = _seed_entities(api)
        monkeypatch.setattr(db_module, "LOCK_TIMEOUT", "100ms")

        with closing(connect()) as locker, locker.cursor() as cur:
            cur.execute(
                "SELECT id FROM zones WHERE id = %s FOR UPDATE",
                (zone["id"],),
            )
            response = api.post(
                "/orders",
                json={
                    "client_id": client["id"],
                    "zone_id": zone["id"],
                    "address": "Locked Zone St",
                },
            )
            locker.rollback()

        assert response.status_code == 409
        body = response.json()
        assert body["error"]["code"] == "LOCK_TIMEOUT"
        assert response.headers.get("X-Request-ID")
        assert execute("SELECT count(*) FROM orders")[0][0] == 0
        assert execute("SELECT count(*) FROM order_status_history")[0][0] == 0
        assert execute("SELECT count(*) FROM outbox")[0][0] == 0
