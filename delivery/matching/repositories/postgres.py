from datetime import datetime

from delivery.db import (
    LOCK_TIMEOUT,
    STATEMENT_TIMEOUT,
    get_clock_timestamp,
    set_local_timeouts,
)

ACTIVE_ORDER_INDEX = "one_active_order_per_courier"

__all__ = [
    "ACTIVE_ORDER_INDEX",
    "LOCK_TIMEOUT",
    "STATEMENT_TIMEOUT",
    "assign_order",
    "find_best_courier",
    "find_oldest_waiting_order",
    "get_clock_timestamp",
    "lock_and_verify_order",
    "lock_and_verify_shift",
    "lock_zone",
    "set_local_timeouts",
]


def lock_zone(cursor, zone_id: int) -> bool:
    cursor.execute(
        "SELECT id FROM zones WHERE id = %s FOR NO KEY UPDATE",
        (zone_id,),
    )
    return cursor.fetchone() is not None


def find_oldest_waiting_order(cursor, zone_id: int) -> int | None:
    cursor.execute(
        """
        SELECT id
        FROM orders
        WHERE zone_id = %s
          AND status = 'created'
        ORDER BY created_at ASC, id ASC
        LIMIT 1
        """,
        (zone_id,),
    )
    row = cursor.fetchone()
    return row[0] if row is not None else None


def find_best_courier(cursor, zone_id: int) -> tuple[int, int] | None:
    cursor.execute(
        """
        SELECT s.id, s.courier_id
        FROM shifts AS s
        JOIN couriers AS c ON c.id = s.courier_id
        WHERE s.zone_id = %s
          AND s.closed_at IS NULL
          AND c.is_active = TRUE
          AND NOT EXISTS (
              SELECT 1
              FROM orders AS o
              WHERE o.courier_id = s.courier_id
                AND o.status IN ('assigned', 'in_transit')
          )
        ORDER BY COALESCE(s.last_released_at, s.opened_at) ASC,
                 s.courier_id ASC
        LIMIT 1
        """,
        (zone_id,),
    )
    row = cursor.fetchone()
    return (row[0], row[1]) if row is not None else None


def lock_and_verify_shift(
    cursor, zone_id: int, shift_id: int, courier_id: int
) -> bool:
    cursor.execute(
        """
        SELECT zone_id, courier_id, closed_at
        FROM shifts
        WHERE id = %s
        FOR UPDATE
        """,
        (shift_id,),
    )
    row = cursor.fetchone()
    if (
        row is None
        or row[0] != zone_id
        or row[1] != courier_id
        or row[2] is not None
    ):
        return False
    cursor.execute(
        """
        SELECT is_active
        FROM couriers
        WHERE id = %s
        FOR SHARE
        """,
        (courier_id,),
    )
    courier_row = cursor.fetchone()
    if courier_row is None or not courier_row[0]:
        return False
    return find_best_courier(cursor, zone_id) == (shift_id, courier_id)


def lock_and_verify_order(cursor, zone_id: int, order_id: int) -> bool:
    cursor.execute(
        """
        SELECT zone_id, status, courier_id
        FROM orders
        WHERE id = %s
        FOR UPDATE
        """,
        (order_id,),
    )
    row = cursor.fetchone()
    if (
        row is None
        or row[0] != zone_id
        or row[1] != "created"
        or row[2] is not None
    ):
        return False
    return find_oldest_waiting_order(cursor, zone_id) == order_id


def assign_order(
    cursor, order_id: int, courier_id: int, updated_at: datetime | None = None
) -> None:
    if updated_at is not None:
        cursor.execute(
            """
            UPDATE orders
            SET courier_id = %s, status = 'assigned', updated_at = %s
            WHERE id = %s
            """,
            (courier_id, updated_at, order_id),
        )
        return
    cursor.execute(
        """
        UPDATE orders
        SET courier_id = %s, status = 'assigned'
        WHERE id = %s
        """,
        (courier_id, order_id),
    )
