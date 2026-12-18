import simplejson
from psycopg2.extras import Json


def save_event(cursor, record) -> None:
    cursor.execute(
        """
        INSERT INTO event_log (
            event_id, schema_version, event_type, zone_id,
            occurred_at, payload
        ) VALUES (%s, %s, %s, %s, %s, %s)
        ON CONFLICT (event_id) DO NOTHING
        """,
        (
            str(record["event_id"]),
            record["schema_version"],
            record["event_type"],
            record["zone_id"],
            record["occurred_at"],
            Json(
                record["payload"],
                dumps=lambda value: simplejson.dumps(value, use_decimal=True),
            ),
        ),
    )
