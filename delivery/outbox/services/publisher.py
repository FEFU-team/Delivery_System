from contextlib import closing

from delivery.db import connect

from ..models import build_kafka_envelope, serialize_event
from ..repositories import (
    create_producer,
    default_topic,
    deliver_event,
    fetch_next_unpublished,
    mark_published,
)


def publish_once(producer=None, db_connect=connect, topic=None) -> bool:
    """Publish the earliest unpublished event, if one exists."""
    if producer is None:
        producer = create_producer()
    target_topic = topic or default_topic()
    with closing(db_connect()) as conn, conn, conn.cursor() as cursor:
        record = fetch_next_unpublished(cursor)
        if record is None:
            return False
        envelope = build_kafka_envelope(record)
        deliver_event(
            producer,
            target_topic,
            str(record.zone_id),
            serialize_event(envelope),
        )
        mark_published(cursor, record.event_id)
        return True
