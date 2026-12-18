import logging
from contextlib import closing

from delivery.db import connect

from ..models import InvalidEvent, event_id_for_log, validate_event
from ..repositories import save_event

logger = logging.getLogger(__name__)


def _store_event(record, db_connect) -> None:
    with closing(db_connect()) as conn, conn, conn.cursor() as cursor:
        save_event(cursor, record)


def _run_matching(zone_id: int, matcher) -> None:
    if matcher is None:
        from delivery.matching import match_one

        matcher = match_one
    while True:
        result = matcher(zone_id)
        status = getattr(result, "status", None)
        if status is None and isinstance(result, dict):
            status = result.get("status")
        if status in {"no_order", "no_courier"}:
            break
        if status != "assigned":
            raise ValueError(f"Unknown match_one status: {status!r}")


def handle_message(message, consumer, matcher=None, db_connect=connect):
    """Validate and process one Kafka message before committing its offset."""
    raw = message.value()
    try:
        record, should_match = validate_event(raw)
    except InvalidEvent as error:
        logger.warning(
            "Skipping invalid Kafka event topic=%s partition=%s offset=%s "
            "event_id=%s reason=%s",
            message.topic(),
            message.partition(),
            message.offset(),
            event_id_for_log(raw),
            error,
        )
        consumer.commit(message=message, asynchronous=False)
        return False

    _store_event(record, db_connect)
    if should_match:
        _run_matching(record["zone_id"], matcher)
    consumer.commit(message=message, asynchronous=False)
    return True
