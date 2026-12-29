import logging
from contextlib import closing
from decimal import Decimal

from delivery._errors import ConflictError, NotFoundError
from delivery._pagination import Page
from delivery.db import connect, get_clock_timestamp, set_local_timeouts
from delivery.outbox import insert_outbox_event

from ..models import (
    OrderCreateRequest,
    OrderListFilters,
    OrderResponse,
    OrderUpdateRequest,
)
from ..repositories import postgres as repo
from .history import record_status_change

logger = logging.getLogger(__name__)
ZERO_DECIMAL = Decimal("0")


def _order_created_payload(order) -> dict:
    # Zone 2 event validator requires numeric weight_kg/delivery_fee.
    return {
        "order_id": order.id,
        "client_id": order.client_id,
        "priority": order.priority,
        "weight_kg": (
            order.weight_kg if order.weight_kg is not None else ZERO_DECIMAL
        ),
        "delivery_fee": (
            order.delivery_fee
            if order.delivery_fee is not None
            else ZERO_DECIMAL
        ),
        "previous_status": None,
        "new_status": "created",
    }


def create_order(data: OrderCreateRequest) -> OrderResponse:
    """Create a new order, initial history entry, and order.created event."""
    with closing(connect()) as conn, conn, conn.cursor() as cur:
        set_local_timeouts(cur)
        if not repo.client_exists(cur, data.client_id):
            raise NotFoundError(
                f"Клиент {data.client_id} не найден",
                details={"client_id": data.client_id},
            )
        zone_row = repo.lock_zone(cur, data.zone_id)
        if zone_row is None:
            raise NotFoundError(
                f"Зона {data.zone_id} не найдена",
                details={"zone_id": data.zone_id},
            )
        if not zone_row[1]:
            logger.warning(
                "Cannot create order in inactive zone",
                extra={"zone_id": data.zone_id, "code": "INACTIVE_ENTITY"},
            )
            raise ConflictError(
                "INACTIVE_ENTITY",
                "Нельзя создать заказ в неактивной зоне",
                {"entity": "zone", "zone_id": data.zone_id},
            )
        ts = get_clock_timestamp(cur)
        order = repo.insert_order(cur, data, ts)
        record_status_change(
            cur,
            order_id=order.id,
            previous_status=None,
            new_status="created",
            courier_id=None,
            actor_type="client",
            reason=None,
            changed_at=ts,
        )
        event_id = insert_outbox_event(
            cur,
            event_type="order.created",
            zone_id=order.zone_id,
            payload=_order_created_payload(order),
            occurred_at=ts,
        )
    logger.info(
        "Order created",
        extra={
            "order_id": order.id,
            "zone_id": order.zone_id,
            "event_id": str(event_id),
        },
    )
    return OrderResponse.from_order(order)


def list_orders(filters: OrderListFilters) -> Page[OrderResponse]:
    with closing(connect()) as conn, conn, conn.cursor() as cur:
        orders, total = repo.list_orders_page(cur, filters)
        return Page(
            items=[OrderResponse.from_order(order) for order in orders],
            total=total,
            limit=filters.limit,
            offset=filters.offset,
        )


def get_order(order_id: int) -> OrderResponse:
    with closing(connect()) as conn, conn, conn.cursor() as cur:
        order = repo.get_order(cur, order_id)
        if order is None:
            raise NotFoundError(
                f"Заказ {order_id} не найден",
                details={"order_id": order_id},
            )
        return OrderResponse.from_order(order)


def update_order(order_id: int, data: OrderUpdateRequest) -> OrderResponse:
    """Update shipment attributes while order is in created status.

    Zone changes are always rejected with 409 ZONE_CHANGE_FORBIDDEN (API-11).
    Locking order: zone (FOR NO KEY UPDATE) -> order (FOR UPDATE).
    """
    with closing(connect()) as conn, conn, conn.cursor() as cur:
        set_local_timeouts(cur)
        hints = repo.get_order_lock_hints(cur, order_id)
        if hints is None:
            raise NotFoundError(
                f"Заказ {order_id} не найден",
                details={"order_id": order_id},
            )
        zone_id, _ = hints
        repo.lock_zone(cur, zone_id)
        order = repo.lock_order(cur, order_id)
        if order is None:
            raise NotFoundError(
                f"Заказ {order_id} не найден",
                details={"order_id": order_id},
            )
        if "zone_id" in data.model_fields_set:
            logger.warning(
                "Rejected attempt to change order zone",
                extra={
                    "order_id": order_id,
                    "zone_id": order.zone_id,
                    "code": "ZONE_CHANGE_FORBIDDEN",
                },
            )
            raise ConflictError(
                "ZONE_CHANGE_FORBIDDEN",
                "Зону существующего заказа нельзя изменить",
                {"order_id": order_id, "current_zone_id": order.zone_id},
            )
        if order.status != "created":
            logger.warning(
                "Rejected order update in non-created status",
                extra={
                    "order_id": order_id,
                    "zone_id": order.zone_id,
                    "code": "INVALID_STATUS_TRANSITION",
                },
            )
            raise ConflictError(
                "INVALID_STATUS_TRANSITION",
                "Редактировать заказ можно только в статусе 'created'",
                {
                    "order_id": order_id,
                    "current_status": order.status,
                },
            )
        fields = {
            field: getattr(data, field) for field in data.model_fields_set
        }
        if not fields:
            return OrderResponse.from_order(order)
        updated_at = get_clock_timestamp(cur)
        updated = repo.update_order_fields(cur, order_id, fields, updated_at)
    return OrderResponse.from_order(updated)
