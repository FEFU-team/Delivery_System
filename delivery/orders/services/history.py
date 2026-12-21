from contextlib import closing
from datetime import datetime

from delivery._errors import NotFoundError
from delivery.db import connect

from ..models import OrderHistoryResponse
from ..repositories import (
    insert_history_entry,
    list_history_entries,
    order_exists,
)


def record_status_change(
    cursor,
    *,
    order_id: int,
    previous_status: str | None,
    new_status: str,
    courier_id: int | None,
    actor_type: str,
    reason: str | None,
    changed_at: datetime,
) -> int:
    """Append an order status transition within the caller's transaction."""
    return insert_history_entry(
        cursor,
        order_id=order_id,
        previous_status=previous_status,
        new_status=new_status,
        courier_id=courier_id,
        actor_type=actor_type,
        reason=reason,
        changed_at=changed_at,
    )


def get_order_history(order_id: int) -> OrderHistoryResponse:
    """Return chronological status history for an existing order."""
    with closing(connect()) as conn, conn, conn.cursor() as cur:
        if not order_exists(cur, order_id):
            raise NotFoundError(
                f"Заказ {order_id} не найден",
                details={"order_id": order_id},
            )
        items = list_history_entries(cur, order_id)
        return OrderHistoryResponse(order_id=order_id, items=items)
