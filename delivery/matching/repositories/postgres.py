from datetime import datetime

LOCK_TIMEOUT = "2s"
STATEMENT_TIMEOUT = "5s"
ACTIVE_ORDER_INDEX = "one_active_order_per_courier"


def set_local_timeouts(cursor) -> None:
    cursor.execute("SET LOCAL lock_timeout = %s", (LOCK_TIMEOUT,))
    cursor.execute("SET LOCAL statement_timeout = %s", (STATEMENT_TIMEOUT,))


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
        WHERE s.zone_id = %s
          AND s.closed_at IS NULL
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


def get_clock_timestamp(cursor) -> datetime:
    cursor.execute("SELECT clock_timestamp()")
    return cursor.fetchone()[0]


def assign_order(cursor, order_id: int, courier_id: int) -> None:
    cursor.execute(
        """
        UPDATE orders
        SET courier_id = %s, status = 'assigned'
        WHERE id = %s
        """,
        (courier_id, order_id),
    )
