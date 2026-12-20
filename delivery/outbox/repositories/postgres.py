from uuid import UUID

import simplejson
from psycopg2.extras import Json

from ..models import OutboxRecord


def insert_event_row(
    cursor,
    *,
    event_id: UUID,
    event_type: str,
    zone_id: int,
    payload,
    occurred_at,
) -> UUID:
    cursor.execute(
        """
        INSERT INTO outbox (
            event_id, event_type, zone_id, occurred_at, payload
        )
        VALUES (%s, %s, %s, %s, %s)
        RETURNING event_id
        """,
        (
            str(event_id),
            event_type,
            zone_id,
            occurred_at,
            Json(
                payload,
                dumps=lambda value: simplejson.dumps(value, use_decimal=True),
            ),
        ),
    )
    return UUID(str(cursor.fetchone()[0]))


def fetch_next_unpublished(cursor) -> OutboxRecord | None:
    cursor.execute(
        """
        SELECT id, event_id, schema_version, event_type, zone_id,
               occurred_at, payload::text
        FROM outbox
        WHERE published_at IS NULL
        ORDER BY id
        LIMIT 1
        """
    )
    row = cursor.fetchone()
    if row is None:
        return None
    return OutboxRecord(*row)


def mark_published(cursor, event_id: UUID) -> None:
    cursor.execute(
        "UPDATE outbox SET published_at = clock_timestamp() "
        "WHERE event_id = %s AND published_at IS NULL",
        (str(event_id),),
    )
