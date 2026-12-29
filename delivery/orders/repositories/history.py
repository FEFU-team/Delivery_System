from datetime import datetime

from ..models import OrderHistoryEntryResponse


def insert_history_entry(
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
    cursor.execute(
        """
        INSERT INTO order_status_history (
            order_id,
            previous_status,
            new_status,
            courier_id,
            actor_type,
            reason,
            changed_at
        )
        VALUES (%s, %s, %s, %s, %s, %s, %s)
        RETURNING id
        """,
        (
            order_id,
            previous_status,
            new_status,
            courier_id,
            actor_type,
            reason,
            changed_at,
        ),
    )
    return cursor.fetchone()[0]


def list_history_entries(
    cursor, order_id: int
) -> list[OrderHistoryEntryResponse]:
    cursor.execute(
        """
        SELECT
            id,
            order_id,
            previous_status,
            new_status,
            courier_id,
            actor_type,
            reason,
            changed_at
        FROM order_status_history
        WHERE order_id = %s
        ORDER BY changed_at ASC, id ASC
        """,
        (order_id,),
    )
    return [
        OrderHistoryEntryResponse(
            id=row[0],
            order_id=row[1],
            previous_status=row[2],
            new_status=row[3],
            courier_id=row[4],
            actor_type=row[5],
            reason=row[6],
            changed_at=row[7],
        )
        for row in cursor.fetchall()
    ]
