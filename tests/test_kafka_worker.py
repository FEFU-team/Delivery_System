"""Checks for Kafka event serialization and processing order."""

from datetime import UTC, datetime
from decimal import Decimal
from uuid import uuid4
import json

import pytest

from delivery.kafka_worker import InvalidEvent
from delivery.kafka_worker import handle_message
from delivery.kafka_worker import publish_once
from delivery.kafka_worker import validate_event


class FakeCursor:
    def __init__(self, row=None, calls=None):
        self.row = row
        self.calls = calls if calls is not None else []

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def execute(self, query, params=()):
        self.calls.append((query, params))

    def fetchone(self):
        return self.row


class FakeConnection:
    def __init__(self, row=None, calls=None):
        self.row = row
        self.calls = calls if calls is not None else []

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def cursor(self):
        return FakeCursor(self.row, self.calls)

    def close(self):
        pass


class FakeMessage:
    def __init__(self, value):
        self._value = value

    def value(self):
        return self._value

    def topic(self):
        return "delivery.events"

    def partition(self):
        return 0

    def offset(self):
        return 4


class FakeConsumer:
    def __init__(self, calls):
        self.calls = calls

    def commit(self, *, message, asynchronous):
        self.calls.append(("commit", message.offset(), asynchronous))


class FakeProducer:
    def __init__(self, error=None):
        self.error = error
        self.message = None

    def produce(self, topic, *, key, value, on_delivery):
        self.message = (topic, key, value)
        on_delivery(self.error, None)

    def flush(self, timeout):
        assert timeout > 0
        return 0


def event_payload(event_type="order.created", **overrides):
    payload = {
        "schema_version": 1,
        "event_id": str(uuid4()),
        "event_type": event_type,
        "occurred_at": "2026-12-16T00:38:00Z",
        "zone_id": 3,
        "order_id": 42,
        "client_id": 5,
        "priority": "urgent",
        "weight_kg": 2.5,
        "delivery_fee": 350,
        "previous_status": None,
        "new_status": "created",
    }
    payload.update(overrides)
    return payload


def test_validate_event_keeps_decimal_payload_exact():
    raw = (
        '{"schema_version":1,"event_id":"%s",'
        '"event_type":"order.created","occurred_at":"2026-12-16T00:38:00Z",'
        '"zone_id":3,"order_id":42,"client_id":5,"priority":"urgent",'
        '"weight_kg":2.500,"delivery_fee":350.00,'
        '"previous_status":null,"new_status":"created"}'
    ) % uuid4()

    record, should_match = validate_event(raw)

    assert should_match
    assert record["payload"]["weight_kg"] == Decimal("2.500")
    assert record["payload"]["delivery_fee"] == Decimal("350.00")


def test_validate_event_rejects_missing_payload_field():
    event = event_payload()
    del event["client_id"]

    with pytest.raises(InvalidEvent, match="required payload"):
        validate_event(json.dumps(event))


def test_invalid_message_is_logged_skipped_and_committed(caplog):
    calls = []
    consumer = FakeConsumer(calls)

    result = handle_message(FakeMessage(b"not-json"), consumer)

    assert result is False
    assert "not valid JSON" in caplog.text
    assert calls == [("commit", 4, False)]


def test_consumer_commits_after_event_insert_and_matcher():
    calls = []
    consumer = FakeConsumer(calls)
    db_calls = []
    statuses = iter(["assigned", "no_order"])

    def matcher(zone_id):
        calls.append(("matcher", zone_id))
        return type("Result", (), {"status": next(statuses)})()

    result = handle_message(
        FakeMessage(json.dumps(event_payload())),
        consumer,
        matcher=matcher,
        db_connect=lambda: FakeConnection(calls=db_calls),
    )

    assert result is True
    assert "INSERT INTO event_log" in db_calls[0][0]
    assert calls == [
        ("matcher", 3),
        ("matcher", 3),
        ("commit", 4, False),
    ]


def test_matcher_error_does_not_commit_offset():
    calls = []

    def matcher(_zone_id):
        raise RuntimeError("matching failed")

    with pytest.raises(RuntimeError, match="matching failed"):
        handle_message(
            FakeMessage(json.dumps(event_payload())),
            FakeConsumer(calls),
            matcher=matcher,
            db_connect=lambda: FakeConnection(),
        )

    assert calls == []


def test_producer_marks_row_after_successful_ack():
    event_id = uuid4()
    occurred_at = datetime(2026, 12, 16, 0, 38, tzinfo=UTC)
    db_calls = []
    connection = FakeConnection(
        (
            1,
            event_id,
            1,
            "order.created",
            3,
            occurred_at,
            '{"order_id":42,"client_id":5,"priority":"urgent",'
            '"weight_kg":2.5,"delivery_fee":350,'
            '"previous_status":null,"new_status":"created"}',
        ),
        db_calls,
    )
    producer = FakeProducer()

    assert publish_once(producer, db_connect=lambda: connection)

    topic, key, value = producer.message
    assert topic == "delivery.events"
    assert key == "3"
    assert '"event_id":"%s"' % event_id in value
    assert '"weight_kg":2.5' in value
    assert "UPDATE outbox SET published_at" in db_calls[-1][0]


def test_producer_does_not_mark_row_after_delivery_error():
    db_calls = []
    row = (
        1,
        uuid4(),
        1,
        "order.created",
        3,
        datetime(2026, 12, 16, 0, 38, tzinfo=UTC),
        '{"order_id":42,"client_id":5,"priority":"urgent",'
        '"weight_kg":2.5,"delivery_fee":350,'
        '"previous_status":null,"new_status":"created"}',
    )

    with pytest.raises(RuntimeError, match="delivery failed"):
        publish_once(
            FakeProducer(error="broker error"),
            db_connect=lambda: FakeConnection(row, db_calls),
        )

    assert not any("UPDATE outbox" in query for query, _ in db_calls)
