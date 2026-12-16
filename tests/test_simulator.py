"""Simulator contract tests against a stateful HTTP test double."""

import asyncio
import json

import httpx
import pytest

from simulator import config
from simulator.api_client import APIClient
from simulator.main import Simulator


class DeliveryAPI:
    def __init__(self, count=1, status="assigned"):
        self.orders = {
            i: {"id": i, "courier_id": i, "status": status}
            for i in range(1, count + 1)
        }
        self.history = []
        self.requests = []
        self.lose_response = None
        self.conflict = False
        self.offline = False
        self.release_second = False
        self.delivered = asyncio.Event()

    def __call__(self, request):
        self.requests.append(request)
        if self.offline:
            raise httpx.ConnectError("offline", request=request)
        if request.url.path == "/orders":
            params = request.url.params
            offset, limit = int(params["offset"]), int(params["limit"])
            items = [
                dict(order)
                for order in self.orders.values()
                if order["status"] == params["status"]
            ]
            return httpx.Response(
                200,
                json={
                    "items": items[offset : offset + limit],
                    "total": len(items),
                    "offset": offset,
                    "limit": limit,
                },
            )
        order_id = int(request.url.path.split("/")[2])
        if order_id not in self.orders:
            return httpx.Response(404, json={"error": {"code": "NOT_FOUND"}})
        order = self.orders[order_id]
        if request.method == "GET":
            return httpx.Response(200, json=order)
        action = request.url.path.split("/")[-1]
        expected = "assigned" if action == "pickup" else "in_transit"
        if (
            self.conflict
            or order["status"] != expected
            or json.loads(request.content)["courier_id"] != order["courier_id"]
        ):
            return httpx.Response(
                409,
                json={
                    "error": {
                        "code": "INVALID_STATUS_TRANSITION",
                        "message": "Conflict",
                    }
                },
            )
        order["status"] = "in_transit" if action == "pickup" else "delivered"
        self.history.append((order_id, action))
        if action == "deliver":
            self.delivered.set()
        if self.release_second and order_id == 1 and action == "deliver":
            self.orders[2].update(status="assigned", courier_id=1)
        if action == self.lose_response:
            self.lose_response = None
            raise httpx.ReadTimeout("response lost", request=request)
        return httpx.Response(200, json=order)


@pytest.fixture(autouse=True)
def fast_delays(monkeypatch):
    monkeypatch.setattr(config, "PICKUP_DELAY", 0)
    monkeypatch.setattr(config, "DELIVERY_DELAY", 0)
    monkeypatch.setattr(config, "POLL_INTERVAL", 0.001)


async def tick(sim):
    sim.tasks = {
        key: task for key, task in sim.tasks.items() if not task.done()
    }
    await sim.poll_once()
    await asyncio.gather(*sim.tasks.values())


async def with_api(server, scenario):
    async with httpx.AsyncClient(
        base_url="http://test",
        transport=httpx.MockTransport(server),
    ) as client:
        await scenario(Simulator(APIClient(client)))


@pytest.mark.parametrize("lost", [None, "pickup", "deliver"])
def test_complete_delivery_and_lost_response(lost):
    server = DeliveryAPI()
    server.lose_response = lost

    async def scenario(sim):
        await tick(sim)
        assert server.orders[1]["status"] == "in_transit"
        # A fresh Simulator has no local state: restart resumes with deliver.
        await tick(Simulator(sim.api))
        await tick(sim)
        assert server.orders[1]["status"] == "delivered"
        assert server.history == [(1, "pickup"), (1, "deliver")]

    asyncio.run(with_api(server, scenario))


def test_two_orders_one_courier():
    server = DeliveryAPI(2)
    server.orders[2].update(status="created", courier_id=None)
    server.release_second = True

    async def scenario(sim):
        await tick(sim)
        assert server.orders[2]["status"] == "created"
        for _ in range(3):
            await tick(sim)
        assert server.history == [
            (1, "pickup"),
            (1, "deliver"),
            (2, "pickup"),
            (2, "deliver"),
        ]

    asyncio.run(with_api(server, scenario))


def test_pagination_and_duplicate_prevention():
    server = DeliveryAPI(205)

    async def scenario(sim):
        await sim.poll_once()
        await sim.poll_once()  # Active IDs must not be scheduled again.
        assert len(sim.tasks) == 205
        await asyncio.gather(*sim.tasks.values())
        assert len(server.history) == 205
        pages = [r for r in server.requests if r.url.path == "/orders"]
        assert [int(r.url.params["offset"]) for r in pages[:3]] == [
            0,
            100,
            200,
        ]
        assert all(r.url.params["sort_by"] == "id" for r in pages)

    asyncio.run(with_api(server, scenario))


@pytest.mark.parametrize("change", ["cancel", "courier", "delete"])
def test_change_during_delay(change, monkeypatch):
    server = DeliveryAPI()
    monkeypatch.setattr(config, "PICKUP_DELAY", 0.02)

    async def scenario(sim):
        await sim.poll_once()
        await asyncio.sleep(0)  # Worker reaches its delay.
        if change == "delete":
            del server.orders[1]
        elif change == "cancel":
            server.orders[1]["status"] = "cancelled"
        else:
            server.orders[1]["courier_id"] = 9
        await asyncio.gather(*sim.tasks.values())
        assert server.history == []

    asyncio.run(with_api(server, scenario))


def test_conflict_rereads_state_and_logs_code(caplog):
    server = DeliveryAPI()
    server.conflict = True

    async def scenario(sim):
        await tick(sim)
        assert server.requests[-1].method == "GET"
        assert server.requests[-1].url.path == "/orders/1"
        assert server.history == []
        server.conflict = False
        await tick(sim)
        assert server.history == [(1, "pickup")]

    asyncio.run(with_api(server, scenario))
    assert "INVALID_STATUS_TRANSITION" in caplog.text


def test_parallel_orders_and_shutdown(monkeypatch):
    server = DeliveryAPI(2)
    server.orders[2]["status"] = "in_transit"
    monkeypatch.setattr(config, "PICKUP_DELAY", 60)

    async def scenario(sim):
        runner = asyncio.create_task(sim.run())
        try:
            async with asyncio.timeout(2):
                await server.delivered.wait()
            assert server.orders[2]["status"] == "delivered"
            assert server.orders[1]["status"] == "assigned"
        finally:
            runner.cancel()
            with pytest.raises(asyncio.CancelledError):
                await runner
        assert all(task.done() for task in sim.tasks.values())

    asyncio.run(with_api(server, scenario))


def test_outage_and_recovery():
    server = DeliveryAPI()

    async def scenario(sim):
        server.offline = True
        await tick(sim)
        assert not sim.tasks
        server.offline = False
        await tick(sim)
        server.offline = True
        await tick(sim)
        server.offline = False
        await tick(sim)
        assert server.orders[1]["status"] == "delivered"

    asyncio.run(with_api(server, scenario))


@pytest.mark.parametrize("value", [-1, float("nan"), float("inf")])
def test_invalid_delay(value, monkeypatch):
    monkeypatch.setattr(config, "PICKUP_DELAY", value)
    with pytest.raises(ValueError):
        config.validate_config()


@pytest.mark.parametrize("name", ["POLL_INTERVAL", "REQUEST_TIMEOUT"])
def test_zero_interval_or_timeout(name, monkeypatch):
    monkeypatch.setattr(config, name, 0)
    with pytest.raises(ValueError):
        config.validate_config()


@pytest.mark.parametrize("url", ["http://", "ftp://host", "http://host:bad"])
def test_invalid_url(url, monkeypatch):
    monkeypatch.setattr(config, "API_BASE_URL", url)
    with pytest.raises(ValueError):
        config.validate_config()


def test_changing_pages_are_rescanned():
    server = DeliveryAPI(101)
    shifted = False

    def handler(request):
        nonlocal shifted
        if (
            request.url.path == "/orders"
            and request.url.params["status"] == "assigned"
            and request.url.params["offset"] == "100"
            and not shifted
        ):
            shifted = True
            # Another client cancels the first page before the second GET.
            for i in range(1, 101):
                server.orders[i]["status"] = "cancelled"
        return server(request)

    async def scenario(sim):
        await tick(sim)
        assert server.orders[101]["status"] == "assigned"
        await tick(sim)
        assert server.history == [(101, "pickup")]

    asyncio.run(with_api(handler, scenario))


@pytest.mark.parametrize("failure", ["500", "invalid_json", "timeout"])
def test_one_failed_order_does_not_stop_others(failure):
    server = DeliveryAPI(2)

    def handler(request):
        if request.url.path == "/orders/1":
            if failure == "500":
                return httpx.Response(500, text="Server error")
            if failure == "invalid_json":
                return httpx.Response(200, text="not json")
            raise httpx.ReadTimeout("timeout", request=request)
        return server(request)

    async def scenario(sim):
        await tick(sim)
        assert server.history == [(2, "pickup")]

    asyncio.run(with_api(handler, scenario))


def test_environment_settings():
    import os
    import subprocess
    import sys

    env = dict(
        os.environ,
        API_BASE_URL="http://localhost:9000/",
        POLL_INTERVAL="2",
        PICKUP_DELAY="0",
        DELIVERY_DELAY="3.5",
        REQUEST_TIMEOUT="7",
    )
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "from simulator import config as c; c.validate_config(); "
                "print(c.API_BASE_URL, c.POLL_INTERVAL, c.PICKUP_DELAY, "
                "c.DELIVERY_DELAY, c.REQUEST_TIMEOUT)"
            ),
        ],
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    assert result.stdout.strip() == "http://localhost:9000 2.0 0.0 3.5 7.0"
