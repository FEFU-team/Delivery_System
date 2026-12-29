import logging
from contextlib import closing

from delivery._errors import ConflictError, NotFoundError
from delivery.db import connect, get_clock_timestamp, set_local_timeouts
from delivery.outbox import insert_outbox_event

from ..models import (
    CancelOrderRequest,
    CourierActionRequest,
    OrderResponse,
)
from ..repositories import postgres as repo
from .history import record_status_change

logger = logging.getLogger(__name__)
MAX_LOCK_ATTEMPTS = 3

ALLOWED_TRANSITIONS: dict[str | None, frozenset[str]] = {
    None: frozenset({"created"}),
    "created": frozenset({"assigned", "cancelled"}),
    "assigned": frozenset({"in_transit", "cancelled"}),
    "in_transit": frozenset({"delivered"}),
    "delivered": frozenset(),
    "cancelled": frozenset(),
}


def can_transition(previous_status: str | None, new_status: str) -> bool:
    """Return True if transitioning previous_status -> new_status is valid."""
    return new_status in ALLOWED_TRANSITIONS.get(previous_status, frozenset())


def validate_transition(
    order_id: int, previous_status: str | None, new_status: str
) -> None:
    if not can_transition(previous_status, new_status):
        raise ConflictError(
            "INVALID_STATUS_TRANSITION",
            f"Нельзя перевести заказ из статуса '{previous_status}' "
            f"в '{new_status}'",
            {
                "order_id": order_id,
                "current_status": previous_status,
                "target_status": new_status,
            },
        )


def _check_courier(
    order_id: int,
    assigned_courier_id: int | None,
    requested_courier_id: int,
) -> None:
    if assigned_courier_id != requested_courier_id:
        raise ConflictError(
            "COURIER_MISMATCH",
            "Заказ назначен другому курьеру",
            {
                "order_id": order_id,
                "requested_courier_id": requested_courier_id,
            },
        )


def _order_not_found(order_id: int) -> NotFoundError:
    return NotFoundError(
        f"Заказ {order_id} не найден",
        details={"order_id": order_id},
    )


def pickup_order(order_id: int, data: CourierActionRequest) -> OrderResponse:
    """Transition assigned -> in_transit for the assigned courier.

    Locking order: zone (FOR NO KEY UPDATE) -> order (FOR UPDATE).
    """
    with closing(connect()) as conn, conn, conn.cursor() as cur:
        set_local_timeouts(cur)
        hints = repo.get_order_lock_hints(cur, order_id)
        if hints is None:
            raise _order_not_found(order_id)
        zone_id, _ = hints
        repo.lock_zone(cur, zone_id)
        order = repo.lock_order(cur, order_id)
        if order is None:
            raise _order_not_found(order_id)
        validate_transition(order_id, order.status, "in_transit")
        _check_courier(order_id, order.courier_id, data.courier_id)
        ts = get_clock_timestamp(cur)
        updated = repo.update_order_status(cur, order_id, "in_transit", ts)
        record_status_change(
            cur,
            order_id=order_id,
            previous_status="assigned",
            new_status="in_transit",
            courier_id=data.courier_id,
            actor_type="courier",
            reason=None,
            changed_at=ts,
        )
        event_id = insert_outbox_event(
            cur,
            event_type="order.in_transit",
            zone_id=order.zone_id,
            payload={
                "order_id": order_id,
                "courier_id": data.courier_id,
                "previous_status": "assigned",
                "new_status": "in_transit",
            },
            occurred_at=ts,
        )
    logger.info(
        "Order picked up",
        extra={
            "order_id": order_id,
            "courier_id": data.courier_id,
            "zone_id": order.zone_id,
            "event_id": str(event_id),
        },
    )
    return OrderResponse.from_order(updated)


def _try_deliver_once(
    conn, order_id: int, data: CourierActionRequest
) -> OrderResponse | None:
    with conn.cursor() as cur:
        set_local_timeouts(cur)
        hints = repo.get_order_lock_hints(cur, order_id)
        if hints is None:
            conn.rollback()
            raise _order_not_found(order_id)
        zone_id, hint_courier_id = hints
        repo.lock_zone(cur, zone_id)
        shift_id = (
            repo.lock_open_shift_for_courier(cur, hint_courier_id)
            if hint_courier_id is not None
            else None
        )
        order = repo.lock_order(cur, order_id)
        if order is None:
            conn.rollback()
            raise _order_not_found(order_id)
        validate_transition(order_id, order.status, "delivered")
        _check_courier(order_id, order.courier_id, data.courier_id)
        if order.courier_id != hint_courier_id or shift_id is None:
            conn.rollback()
            return None
        ts = get_clock_timestamp(cur)
        repo.update_shift_last_released_at(cur, shift_id, ts)
        updated = repo.update_order_status(cur, order_id, "delivered", ts)
        record_status_change(
            cur,
            order_id=order_id,
            previous_status="in_transit",
            new_status="delivered",
            courier_id=data.courier_id,
            actor_type="courier",
            reason=None,
            changed_at=ts,
        )
        event_id = insert_outbox_event(
            cur,
            event_type="order.delivered",
            zone_id=order.zone_id,
            payload={
                "order_id": order_id,
                "courier_id": data.courier_id,
                "shift_id": shift_id,
                "previous_status": "in_transit",
                "new_status": "delivered",
            },
            occurred_at=ts,
        )
    conn.commit()
    logger.info(
        "Order delivered",
        extra={
            "order_id": order_id,
            "courier_id": data.courier_id,
            "shift_id": shift_id,
            "zone_id": order.zone_id,
            "event_id": str(event_id),
        },
    )
    return OrderResponse.from_order(updated)


def deliver_order(order_id: int, data: CourierActionRequest) -> OrderResponse:
    """Transition in_transit -> delivered and release courier shift.

    Locking order: zone (FOR NO KEY UPDATE) -> shift (FOR UPDATE) ->
    order (FOR UPDATE).
    """
    with closing(connect()) as conn:
        for _ in range(MAX_LOCK_ATTEMPTS):
            try:
                result = _try_deliver_once(conn, order_id, data)
            except Exception:
                conn.rollback()
                raise
            if result is not None:
                return result
    raise ConflictError(
        "CONFLICT",
        "Не удалось подтвердить вручение из-за конкурентного изменения",
        {"order_id": order_id},
    )


def _try_cancel_once(
    conn, order_id: int, data: CancelOrderRequest
) -> OrderResponse | None:
    with conn.cursor() as cur:
        set_local_timeouts(cur)
        hints = repo.get_order_lock_hints(cur, order_id)
        if hints is None:
            conn.rollback()
            raise _order_not_found(order_id)
        zone_id, hint_courier_id = hints
        repo.lock_zone(cur, zone_id)
        shift_id = (
            repo.lock_open_shift_for_courier(cur, hint_courier_id)
            if hint_courier_id is not None
            else None
        )
        order = repo.lock_order(cur, order_id)
        if order is None:
            conn.rollback()
            raise _order_not_found(order_id)
        validate_transition(order_id, order.status, "cancelled")

        previous_status = order.status
        event_courier_id: int | None = None
        event_shift_id: int | None = None
        if previous_status == "assigned":
            if order.courier_id != hint_courier_id or shift_id is None:
                conn.rollback()
                return None
            event_courier_id = order.courier_id
            event_shift_id = shift_id

        ts = get_clock_timestamp(cur)
        if event_shift_id is not None:
            repo.update_shift_last_released_at(cur, event_shift_id, ts)
        updated = repo.update_order_status(cur, order_id, "cancelled", ts)
        record_status_change(
            cur,
            order_id=order_id,
            previous_status=previous_status,
            new_status="cancelled",
            courier_id=event_courier_id,
            actor_type=data.actor_type,
            reason=data.reason,
            changed_at=ts,
        )
        # Zone 2 event validator requires string reason in order.cancelled.
        event_id = insert_outbox_event(
            cur,
            event_type="order.cancelled",
            zone_id=order.zone_id,
            payload={
                "order_id": order_id,
                "courier_id": event_courier_id,
                "shift_id": event_shift_id,
                "previous_status": previous_status,
                "new_status": "cancelled",
                "reason": data.reason if data.reason is not None else "",
            },
            occurred_at=ts,
        )
    conn.commit()
    logger.info(
        "Order cancelled",
        extra={
            "order_id": order_id,
            "courier_id": event_courier_id,
            "shift_id": event_shift_id,
            "zone_id": order.zone_id,
            "event_id": str(event_id),
        },
    )
    return OrderResponse.from_order(updated)


def cancel_order(order_id: int, data: CancelOrderRequest) -> OrderResponse:
    """Cancel an order from created or assigned status.

    Locking order: zone (FOR NO KEY UPDATE) -> shift (FOR UPDATE, if assigned)
    -> order (FOR UPDATE). Releases shift when cancelling from assigned.
    """
    with closing(connect()) as conn:
        for _ in range(MAX_LOCK_ATTEMPTS):
            try:
                result = _try_cancel_once(conn, order_id, data)
            except Exception:
                conn.rollback()
                raise
            if result is not None:
                return result
    raise ConflictError(
        "CONFLICT",
        "Не удалось отменить заказ из-за конкурентного изменения",
        {"order_id": order_id},
    )
