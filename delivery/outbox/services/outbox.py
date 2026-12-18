from uuid import UUID, uuid4

from ..repositories import insert_event_row


def insert_outbox_event(
    cursor,
    *,
    event_type,
    zone_id,
    payload,
    occurred_at,
    event_id=None,
):
    """Write an outbox event using the caller's open cursor."""
    normalized_id = UUID(str(event_id)) if event_id is not None else uuid4()
    return insert_event_row(
        cursor,
        event_id=normalized_id,
        event_type=event_type,
        zone_id=zone_id,
        payload=payload,
        occurred_at=occurred_at,
    )
