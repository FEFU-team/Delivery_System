from collections.abc import Sequence
from datetime import datetime

from ..models import CourierCandidate, OrderCandidate


def select_next_order(
    orders: Sequence[OrderCandidate], zone_id: int
) -> OrderCandidate | None:
    """Return the oldest waiting order in the zone by (created_at, id)."""
    waiting = [
        order
        for order in orders
        if order.zone_id == zone_id and order.status == "created"
    ]
    if not waiting:
        return None
    return min(waiting, key=lambda order: (order.created_at, order.id))


def courier_idle_since(candidate: CourierCandidate) -> datetime:
    """Return the timestamp from which the courier has been idle."""
    if candidate.last_released_at is not None:
        return candidate.last_released_at
    return candidate.opened_at


def select_best_courier(
    candidates: Sequence[CourierCandidate], zone_id: int
) -> CourierCandidate | None:
    """Return the longest-idle free courier on an open shift in the zone."""
    available = [
        candidate
        for candidate in candidates
        if candidate.zone_id == zone_id
        and candidate.closed_at is None
        and candidate.is_active
        and not candidate.has_active_order
    ]
    if not available:
        return None
    return min(
        available,
        key=lambda candidate: (
            courier_idle_since(candidate),
            candidate.courier_id,
        ),
    )
