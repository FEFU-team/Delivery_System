from uuid import UUID, uuid4

from psycopg2.extras import Json


def insert_outbox_event(
    cursor,
    *,
    event_type,
    zone_id,
    payload,
    occurred_at,
    event_id=None,
):
    event_id = UUID(str(event_id)) if event_id is not None else uuid4()
    cursor.execute(
        """
        INSERT INTO outbox (
            event_id, event_type, zone_id, occurred_at, payload
        )
        VALUES (%s, %s, %s, %s, %s)
        RETURNING event_id
        """,
        (str(event_id), event_type, zone_id, occurred_at, Json(payload)),
    )
    return UUID(str(cursor.fetchone()[0]))
