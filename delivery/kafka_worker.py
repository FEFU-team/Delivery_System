"""Kafka Outbox producer and event-log consumer."""

import json
import logging
import math
import os
import sys
import time
from contextlib import closing
from datetime import datetime, timezone
from decimal import Decimal, DecimalException
from uuid import UUID

import simplejson
from confluent_kafka import Consumer, KafkaError, Producer, TopicPartition
from psycopg2.extras import Json

from delivery.db import connect

logger = logging.getLogger(__name__)

EVENT_FIELDS = {
    "order.created": {
        "order_id",
        "client_id",
        "priority",
        "weight_kg",
        "delivery_fee",
        "previous_status",
        "new_status",
    },
    "order.assigned": {
        "order_id",
        "courier_id",
        "shift_id",
        "previous_status",
        "new_status",
    },
    "order.in_transit": {
        "order_id",
        "courier_id",
        "previous_status",
        "new_status",
    },
    "order.delivered": {
        "order_id",
        "courier_id",
        "shift_id",
        "previous_status",
        "new_status",
    },
    "order.cancelled": {
        "order_id",
        "courier_id",
        "shift_id",
        "previous_status",
        "new_status",
        "reason",
    },
    "shift.opened": {"shift_id", "courier_id"},
    "shift.closed": {"shift_id", "courier_id"},
}

TRIGGER_EVENTS = {
    "order.created",
    "order.delivered",
    "shift.opened",
}
ENVELOPE_FIELDS = {
    "schema_version",
    "event_id",
    "event_type",
    "occurred_at",
    "zone_id",
}


class InvalidEvent(ValueError):
    """Raised when a Kafka message does not match the event contract."""


def _topic():
    return os.getenv("KAFKA_TOPIC", "delivery.events")


def _utc_isoformat(value):
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _serialize(value):
    return simplejson.dumps(value, use_decimal=True, separators=(",", ":"))


def _new_producer():
    timeout = float(os.getenv("KAFKA_DELIVERY_TIMEOUT_SECONDS", "10"))
    return Producer(
        {
            "bootstrap.servers": os.environ["KAFKA_BOOTSTRAP_SERVERS"],
            "message.timeout.ms": max(1000, int(timeout * 1000) - 1000),
        }
    )


def publish_once(producer=None, db_connect=connect, topic=None):
    """Publish the earliest unpublished event, if one exists."""
    if producer is None:
        producer = _new_producer()
    topic = topic or _topic()
    with closing(db_connect()) as conn, conn, conn.cursor() as cursor:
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
            return False
        (
            _,
            event_id,
            version,
            event_type,
            zone_id,
            occurred_at,
            raw_payload,
        ) = row
        payload = simplejson.loads(raw_payload, use_decimal=True)
        event = {
            "schema_version": version,
            "event_id": str(event_id),
            "event_type": event_type,
            "occurred_at": _utc_isoformat(occurred_at),
            "zone_id": zone_id,
            **payload,
        }
        delivered = []

        def on_delivery(error, message):
            delivered.append((error, message))

        producer.produce(
            topic,
            key=str(zone_id),
            value=_serialize(event),
            on_delivery=on_delivery,
        )
        timeout = float(os.getenv("KAFKA_DELIVERY_TIMEOUT_SECONDS", "10"))
        pending = producer.flush(timeout)
        if pending:
            errors = [str(error) for error, _ in delivered if error]
            detail = "; ".join(errors) or "delivery callback did not finish"
            raise TimeoutError(
                f"Kafka delivery timed out with {pending} pending: {detail}"
            )
        if not delivered:
            raise RuntimeError("Kafka delivery callback did not run")
        error, _ = delivered[0]
        if error is not None:
            raise RuntimeError(f"Kafka delivery failed: {error}")
        cursor.execute(
            "UPDATE outbox SET published_at = clock_timestamp() "
            "WHERE event_id = %s AND published_at IS NULL",
            (str(event_id),),
        )
        return True


def _parse_timestamp(value):
    if not isinstance(value, str):
        raise InvalidEvent("occurred_at must be an ISO 8601 string")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as error:
        raise InvalidEvent("occurred_at is invalid") from error
    if parsed.tzinfo is None:
        raise InvalidEvent("occurred_at must include a timezone")
    try:
        return parsed.astimezone(timezone.utc)
    except (OverflowError, ValueError) as error:
        raise InvalidEvent("occurred_at is outside the UTC range") from error


def _validate_envelope(event):
    if not isinstance(event, dict):
        raise InvalidEvent("message must be a JSON object")
    if not ENVELOPE_FIELDS.issubset(event):
        raise InvalidEvent("required envelope field is missing")
    if (
        type(event["schema_version"]) is not int
        or event["schema_version"] != 1
    ):
        raise InvalidEvent("unsupported schema_version")
    if not isinstance(event["event_id"], str):
        raise InvalidEvent("event_id must be a UUID string")
    try:
        event_id = UUID(event["event_id"])
    except (ValueError, TypeError, AttributeError) as error:
        raise InvalidEvent("event_id must be a UUID") from error
    event_type = event["event_type"]
    if not isinstance(event_type, str) or event_type not in EVENT_FIELDS:
        raise InvalidEvent("unsupported event_type")
    zone_id = event["zone_id"]
    if (
        isinstance(zone_id, bool)
        or not isinstance(zone_id, int)
        or not 1 <= zone_id <= 2_147_483_647
    ):
        raise InvalidEvent("zone_id must be a PostgreSQL integer > 0")
    occurred_at = _parse_timestamp(event["occurred_at"])
    return event_id, event_type, zone_id, occurred_at


def _validate_payload_ids(event_type, payload):
    payload_fields = payload.keys()
    id_fields = payload_fields & {
        "order_id",
        "client_id",
        "courier_id",
        "shift_id",
    }
    for field in id_fields:
        value = payload[field]
        if (
            value is None
            and event_type == "order.cancelled"
            and field in {"courier_id", "shift_id"}
        ):
            continue
        if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
            raise InvalidEvent(f"{field} must be a positive integer or null")


def _validate_payload_values(event_type, payload):
    if event_type == "order.created":
        for field in ("weight_kg", "delivery_fee"):
            value = payload[field]
            if isinstance(value, bool) or not isinstance(
                value, (int, float, Decimal)
            ):
                raise InvalidEvent(f"{field} must be a JSON number")
            if isinstance(value, Decimal) and not value.is_finite():
                raise InvalidEvent(f"{field} must be finite")
            if isinstance(value, float) and not math.isfinite(value):
                raise InvalidEvent(f"{field} must be finite")
        if not isinstance(payload["priority"], str):
            raise InvalidEvent("priority must be a string")
    if event_type == "order.cancelled" and not isinstance(
        payload["reason"], str
    ):
        raise InvalidEvent("reason must be a string")


def _validate_cancellation(payload):
    previous = payload["previous_status"]
    if previous not in ("created", "assigned"):
        raise InvalidEvent("invalid order.cancelled previous_status")
    courier_id = payload["courier_id"]
    shift_id = payload["shift_id"]
    if previous == "created" and (
        courier_id is not None or shift_id is not None
    ):
        raise InvalidEvent("unassigned cancellation must have null IDs")
    if previous == "assigned" and (courier_id is None or shift_id is None):
        raise InvalidEvent("assigned cancellation requires both IDs")


def _validate_statuses(event_type, payload):
    if event_type == "order.cancelled":
        _validate_cancellation(payload)
    if event_type == "order.created":
        if payload["previous_status"] is not None:
            raise InvalidEvent("order.created previous_status must be null")
        if payload["new_status"] != "created":
            raise InvalidEvent("order.created new_status must be created")
    expected_statuses = {
        "order.assigned": ("created", "assigned"),
        "order.in_transit": ("assigned", "in_transit"),
        "order.delivered": ("in_transit", "delivered"),
        "order.cancelled": (None, "cancelled"),
    }
    if event_type in expected_statuses:
        previous, new = expected_statuses[event_type]
        if previous is not None and payload["previous_status"] != previous:
            raise InvalidEvent("previous_status does not match event_type")
        if payload["new_status"] != new:
            raise InvalidEvent("new_status does not match event_type")


def validate_event(raw):
    try:
        event = simplejson.loads(raw, use_decimal=True, allow_nan=False)
    except (
        TypeError,
        UnicodeDecodeError,
        ValueError,
        DecimalException,
    ) as error:
        raise InvalidEvent("message is not valid JSON") from error
    event_id, event_type, zone_id, occurred_at = _validate_envelope(event)
    payload_fields = EVENT_FIELDS[event_type]
    if not payload_fields.issubset(event):
        raise InvalidEvent("required payload field is missing")
    payload = {field: event[field] for field in payload_fields}
    _validate_payload_ids(event_type, payload)
    _validate_payload_values(event_type, payload)
    _validate_statuses(event_type, payload)
    trigger = event_type in TRIGGER_EVENTS or (
        event_type == "order.cancelled"
        and payload["previous_status"] == "assigned"
    )
    record = {
        "event_id": event_id,
        "schema_version": 1,
        "event_type": event_type,
        "zone_id": zone_id,
        "occurred_at": occurred_at,
        "payload": payload,
    }
    return record, trigger


def _event_id_for_log(raw):
    try:
        event = json.loads(raw)
        if isinstance(event, dict) and isinstance(event.get("event_id"), str):
            return str(UUID(event["event_id"]))
    except (TypeError, ValueError, UnicodeDecodeError, RecursionError):
        pass
    return None


def _commit_offset(consumer, message):
    consumer.commit(message=message, asynchronous=False)


def _insert_event(record, db_connect):
    with closing(db_connect()) as conn, conn, conn.cursor() as cursor:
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
                    dumps=lambda value: simplejson.dumps(
                        value, use_decimal=True
                    ),
                ),
            ),
        )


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
            _event_id_for_log(raw),
            error,
        )
        _commit_offset(consumer, message)
        return False

    _insert_event(record, db_connect)
    if should_match:
        if matcher is None:
            from delivery.matching import match_one

            matcher = match_one
        while True:
            result = matcher(record["zone_id"])
            status = getattr(result, "status", None)
            if status is None and isinstance(result, dict):
                status = result.get("status")
            if status in {"no_order", "no_courier"}:
                break
            if status != "assigned":
                raise ValueError(f"Unknown match_one status: {status!r}")
    _commit_offset(consumer, message)
    return True


def consumer_config():
    return {
        "bootstrap.servers": os.environ["KAFKA_BOOTSTRAP_SERVERS"],
        "group.id": os.getenv("KAFKA_GROUP_ID", "delivery-workers"),
        "enable.auto.commit": False,
        "enable.auto.offset.store": False,
        "auto.offset.reset": "earliest",
    }


def consume_forever(consumer=None, matcher=None, db_connect=connect):
    """Consume sequentially and retry after processing errors."""
    if consumer is None:
        consumer = Consumer(consumer_config())
    consumer.subscribe([_topic()])
    retry_delay = float(os.getenv("KAFKA_RETRY_DELAY_SECONDS", "1"))
    try:
        while True:
            message = consumer.poll(1.0)
            if message is None:
                continue
            if message.error():
                if message.error().code() == KafkaError._PARTITION_EOF:
                    continue
                raise RuntimeError(f"Kafka consume failed: {message.error()}")
            try:
                handle_message(message, consumer, matcher, db_connect)
            except Exception:
                logger.exception(
                    "Event processing failed; retrying topic=%s partition=%s "
                    "offset=%s",
                    message.topic(),
                    message.partition(),
                    message.offset(),
                )
                partition = TopicPartition(
                    message.topic(), message.partition(), message.offset()
                )
                consumer.pause([partition])
                consumer.seek(partition)
                time.sleep(retry_delay)
                consumer.resume([partition])
    finally:
        consumer.close()


def produce_forever(producer=None, db_connect=connect):
    """Poll the outbox continuously and retry after transient errors."""
    if producer is None:
        producer = _new_producer()
    interval = float(os.getenv("OUTBOX_POLL_INTERVAL_SECONDS", "1"))
    while True:
        try:
            if not publish_once(producer, db_connect):
                time.sleep(interval)
        except Exception:
            logger.exception("Outbox publish failed; retrying")
            time.sleep(interval)


def main():
    if len(sys.argv) != 2 or sys.argv[1] not in {"producer", "consumer"}:
        raise SystemExit(
            "usage: python -m delivery.kafka_worker producer|consumer"
        )
    if sys.argv[1] == "producer":
        produce_forever()
    else:
        consume_forever()


if __name__ == "__main__":
    main()
