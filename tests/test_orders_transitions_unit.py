"""Unit tests for order transitions (API-03), active couriers, and events."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import uuid4

import pytest
import simplejson
from fastapi.testclient import TestClient
from psycopg2.errors import LockNotAvailable, QueryCanceled
from pydantic import ValidationError

from delivery import api as api_module
from delivery._errors import ConflictError
from delivery.api import app
from delivery.clients import ClientUpdate
from delivery.couriers import CourierUpdate
from delivery.event_log.models.event import validate_event
from delivery.matching import CourierCandidate, select_best_courier
from delivery.orders import (
    OrderCreateRequest,
    OrderUpdateRequest,
    can_transition,
    validate_transition,
)
from delivery.orders.services.creation import _order_created_payload
from delivery.zones import ZoneUpdate


def _ts(minutes: int = 0) -> datetime:
    return datetime(2026, 12, 20, 10, 0, tzinfo=UTC) + timedelta(
        minutes=minutes
    )


@pytest.mark.parametrize(
    ("previous", "target", "allowed"),
    [
        (None, "created", True),
        (None, "assigned", False),
        ("created", "assigned", True),
        ("created", "cancelled", True),
        ("created", "in_transit", False),
        ("created", "delivered", False),
        ("assigned", "in_transit", True),
        ("assigned", "cancelled", True),
        ("assigned", "delivered", False),
        ("assigned", "created", False),
        ("in_transit", "delivered", True),
        ("in_transit", "cancelled", False),
        ("in_transit", "assigned", False),
        ("in_transit", "created", False),
        ("delivered", "created", False),
        ("delivered", "assigned", False),
        ("delivered", "in_transit", False),
        ("delivered", "cancelled", False),
        ("delivered", "delivered", False),
        ("cancelled", "created", False),
        ("cancelled", "assigned", False),
        ("cancelled", "in_transit", False),
        ("cancelled", "delivered", False),
        ("cancelled", "cancelled", False),
    ],
)
def test_api03_status_transition_matrix(previous, target, allowed):
    assert can_transition(previous, target) is allowed
    if allowed:
        validate_transition(1, previous, target)
    else:
        with pytest.raises(ConflictError) as exc:
            validate_transition(1, previous, target)
        assert exc.value.code == "INVALID_STATUS_TRANSITION"
        assert exc.value.status_code == 409


def test_select_best_courier_skips_inactive_courier():
    candidates = [
        CourierCandidate(
            shift_id=1,
            courier_id=1,
            zone_id=1,
            opened_at=_ts(-60),
            is_active=False,
        ),
        CourierCandidate(
            shift_id=2,
            courier_id=2,
            zone_id=1,
            opened_at=_ts(-10),
            is_active=True,
        ),
    ]
    selected = select_best_courier(candidates, zone_id=1)
    assert selected is not None
    assert selected.courier_id == 2


def test_update_models_reject_explicit_null_for_required_fields():
    with pytest.raises(ValidationError):
        ClientUpdate(name=None)
    with pytest.raises(ValidationError):
        CourierUpdate(name=None)
    with pytest.raises(ValidationError):
        CourierUpdate(transport_type=None)
    with pytest.raises(ValidationError):
        CourierUpdate(is_active=None)
    with pytest.raises(ValidationError):
        ZoneUpdate(name=None)
    with pytest.raises(ValidationError):
        ZoneUpdate(is_active=None)
    with pytest.raises(ValidationError):
        OrderUpdateRequest(address=None)
    with pytest.raises(ValidationError):
        OrderUpdateRequest(priority=None)


def test_order_request_validates_weight_and_fee_scale():
    valid = OrderCreateRequest(
        client_id=1,
        zone_id=1,
        address="Street 1",
        weight_kg=Decimal("2.50"),
        delivery_fee=Decimal("350.00"),
    )
    assert valid.weight_kg == Decimal("2.50")

    for bad_weight in (Decimal("0"), Decimal("-1"), Decimal("200.01")):
        with pytest.raises(ValidationError):
            OrderCreateRequest(
                client_id=1,
                zone_id=1,
                address="Street 1",
                weight_kg=bad_weight,
            )
    with pytest.raises(ValidationError):
        OrderCreateRequest(
            client_id=1,
            zone_id=1,
            address="Street 1",
            weight_kg=Decimal("1.234"),
        )
    with pytest.raises(ValidationError):
        OrderCreateRequest(
            client_id=1,
            zone_id=1,
            address="Street 1",
            delivery_fee=Decimal("-0.01"),
        )


def _envelope(event_type: str, payload: dict) -> str:
    message = {
        "schema_version": 1,
        "event_id": str(uuid4()),
        "event_type": event_type,
        "occurred_at": _ts().isoformat().replace("+00:00", "Z"),
        "zone_id": 1,
        **payload,
    }
    return simplejson.dumps(message, use_decimal=True)


def test_all_zone1_event_payloads_match_zone2_validator():
    class _FakeOrder:
        id = 10
        client_id = 1
        priority = "normal"
        weight_kg = None
        delivery_fee = None

    cases = [
        ("shift.opened", {"shift_id": 1, "courier_id": 2}, True),
        ("shift.closed", {"shift_id": 1, "courier_id": 2}, False),
        (
            "order.created",
            _order_created_payload(_FakeOrder()),
            True,
        ),
        (
            "order.created",
            {
                "order_id": 11,
                "client_id": 1,
                "priority": "urgent",
                "weight_kg": Decimal("2.50"),
                "delivery_fee": Decimal("350.00"),
                "previous_status": None,
                "new_status": "created",
            },
            True,
        ),
        (
            "order.in_transit",
            {
                "order_id": 10,
                "courier_id": 2,
                "previous_status": "assigned",
                "new_status": "in_transit",
            },
            False,
        ),
        (
            "order.delivered",
            {
                "order_id": 10,
                "courier_id": 2,
                "shift_id": 1,
                "previous_status": "in_transit",
                "new_status": "delivered",
            },
            True,
        ),
        (
            "order.cancelled",
            {
                "order_id": 10,
                "courier_id": None,
                "shift_id": None,
                "previous_status": "created",
                "new_status": "cancelled",
                "reason": "",
            },
            False,
        ),
        (
            "order.cancelled",
            {
                "order_id": 10,
                "courier_id": 2,
                "shift_id": 1,
                "previous_status": "assigned",
                "new_status": "cancelled",
                "reason": "Клиент передумал",
            },
            True,
        ),
    ]
    for event_type, payload, expected_trigger in cases:
        record, trigger = validate_event(_envelope(event_type, payload))
        assert record["event_type"] == event_type
        assert trigger is expected_trigger


@pytest.mark.parametrize(
    ("exc_cls", "expected_status", "expected_code"),
    [
        (LockNotAvailable, 409, "LOCK_TIMEOUT"),
        (QueryCanceled, 503, "STATEMENT_TIMEOUT"),
    ],
)
def test_api_maps_postgres_timeouts_to_unified_errors(
    monkeypatch, exc_cls, expected_status, expected_code
):
    def failing_get_order(_order_id: int):
        raise exc_cls("simulated db timeout")

    monkeypatch.setattr(api_module, "get_order", failing_get_order)
    with TestClient(app) as client:
        response = client.get("/orders/1")
    assert response.status_code == expected_status
    body = response.json()
    assert body["error"]["code"] == expected_code
    assert body["error"]["message"]
    assert body["error"]["details"] == {}
    assert response.headers.get("X-Request-ID")


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", "/clients/0"),
        ("GET", "/couriers/-1"),
        ("DELETE", "/zones/0"),
        ("GET", "/shifts/0"),
        ("POST", "/shifts/-5/close"),
        ("GET", "/orders/-1"),
        ("GET", "/orders/0/history"),
        ("POST", "/orders/0/pickup"),
        ("POST", "/orders/-2/deliver"),
        ("POST", "/orders/0/cancel"),
    ],
)
def test_path_id_must_be_positive_integer(method, path):
    with TestClient(app) as client:
        response = client.request(method, path)
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "VALIDATION_ERROR"


def test_importing_api_does_not_configure_logging_before_lifespan():
    import logging
    import subprocess
    import sys

    from delivery._logging import _DeliveryJsonHandler

    probe = (
        "import logging, delivery.api; "
        "from delivery._logging import _DeliveryJsonHandler; "
        "h = logging.getLogger('delivery').handlers; "
        "assert not any(isinstance(x, _DeliveryJsonHandler) for x in h)"
    )
    proc = subprocess.run(
        [sys.executable, "-c", probe],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr

    delivery_logger = logging.getLogger("delivery")
    with TestClient(app):
        assert any(
            isinstance(h, _DeliveryJsonHandler)
            for h in delivery_logger.handlers
        )
