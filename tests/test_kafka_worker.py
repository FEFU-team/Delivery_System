"""Checks for Kafka event serialization and processing order."""

import json
from datetime import UTC, datetime
from decimal import Decimal
from uuid import uuid4

import pytest

from delivery.kafka_worker import (
    InvalidEvent,
    _validate_payload_values,
    consume_forever,
    handle_message,
    publish_once,
    validate_event,
)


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


class LoopMessage(FakeMessage):
    def __init__(self, value, offset):
        super().__init__(value)
        self._offset = offset

    def offset(self):
        return self._offset

    def error(self):
        return None


class LoopConsumer(FakeConsumer):
    def __init__(self, messages):
        super().__init__([])
        self.messages = messages
        self.position = 0
        self.closed = False

    def subscribe(self, topics):
        self.calls.append(("subscribe", topics))

    def poll(self, timeout):
        if self.position == len(self.messages):
            raise StopIteration
        message = self.messages[self.position]
        self.position += 1
        self.calls.append(("poll", message.offset()))
        return message

    def pause(self, partitions):
        self.calls.append(("pause", partitions[0].offset))

    def seek(self, partition):
        self.calls.append(("seek", partition.offset))
        self.position = next(
            index
            for index, msg in enumerate(self.messages)
            if msg.offset() == partition.offset
        )

    def resume(self, partitions):
        self.calls.append(("resume", partitions[0].offset))

    def close(self):
        self.closed = True


def cancellation(previous, courier_id, shift_id):
    return event_payload(
        "order.cancelled",
        previous_status=previous,
        new_status="cancelled",
        courier_id=courier_id,
        shift_id=shift_id,
        reason="client request",
    )


@pytest.mark.parametrize(
    "previous,courier_id,shift_id",
    [
        ("delivered", 1, 2),
        ("in_transit", 1, 2),
        ("assigned", None, None),
        ("assigned", 1, None),
        ("assigned", None, 2),
        ("assigned", 0, 2),
        ("created", 1, 2),
        ("created", None, 2),
    ],
)
def test_cancelled_rejects_inconsistent_status_and_ids(
    previous, courier_id, shift_id
):
    event = cancellation(previous, courier_id, shift_id)
    with pytest.raises(InvalidEvent):
        validate_event(json.dumps(event))


@pytest.mark.parametrize(
    "previous,courier_id,shift_id,trigger",
    [("created", None, None, False), ("assigned", 1, 2, True)],
)
def test_cancelled_accepts_valid_transitions(
    previous, courier_id, shift_id, trigger
):
    event = cancellation(previous, courier_id, shift_id)
    record, should_match = validate_event(json.dumps(event))
    assert record["payload"]["previous_status"] == previous
    assert should_match is trigger


@pytest.mark.parametrize("zone_id", [0, -1, 2_147_483_648, True])
def test_zone_id_rejects_values_outside_postgres_integer(zone_id):
    with pytest.raises(InvalidEvent, match="zone_id"):
        validate_event(json.dumps(event_payload(zone_id=zone_id)))


def test_zone_id_accepts_postgres_integer_maximum():
    record, _ = validate_event(
        json.dumps(event_payload(zone_id=2_147_483_647))
    )
    assert record["zone_id"] == 2_147_483_647


def test_invalid_zone_does_not_block_next_message(caplog):
    invalid = {
        "schema_version": 1,
        "event_id": str(uuid4()),
        "event_type": "shift.opened",
        "occurred_at": "2026-12-16T00:38:00Z",
        "zone_id": 2_147_483_648,
        "shift_id": 1,
        "courier_id": 2,
    }
    valid = dict(invalid, event_id=str(uuid4()), zone_id=3)
    consumer = LoopConsumer(
        [
            LoopMessage(json.dumps(invalid), 10),
            LoopMessage(json.dumps(valid), 11),
        ]
    )
    db_calls = []
    matched = []

    def matcher(zone_id):
        matched.append(zone_id)
        return {"status": "no_order"}

    with pytest.raises(StopIteration):
        consume_forever(
            consumer, matcher, lambda: FakeConnection(calls=db_calls)
        )
    assert "zone_id" in caplog.text
    assert consumer.calls == [
        ("subscribe", ["delivery.events"]),
        ("poll", 10),
        ("commit", 10, False),
        ("poll", 11),
        ("commit", 11, False),
    ]
    assert len(db_calls) == 1
    assert matched == [3]
    assert consumer.closed


def test_consumer_retries_same_offset_before_next(monkeypatch, caplog):
    monkeypatch.setattr("delivery.kafka_worker.time.sleep", lambda _: None)
    first = event_payload()
    second = event_payload("shift.closed", shift_id=1, courier_id=2)
    consumer = LoopConsumer(
        [
            LoopMessage(json.dumps(first), 10),
            LoopMessage(json.dumps(second), 11),
        ]
    )
    db_calls = []
    attempts = []

    def matcher(zone_id):
        attempts.append(zone_id)
        if len(attempts) == 1:
            raise RuntimeError("temporary failure")
        return {"status": "no_order"}

    with pytest.raises(StopIteration):
        consume_forever(
            consumer, matcher, lambda: FakeConnection(calls=db_calls)
        )
    assert "temporary failure" in caplog.text
    assert consumer.calls == [
        ("subscribe", ["delivery.events"]),
        ("poll", 10),
        ("pause", 10),
        ("seek", 10),
        ("resume", 10),
        ("poll", 10),
        ("commit", 10, False),
        ("poll", 11),
        ("commit", 11, False),
    ]
    assert attempts == [3, 3]
    assert len(db_calls) == 3
    assert consumer.closed


@pytest.mark.parametrize("field", ["weight_kg", "delivery_fee"])
@pytest.mark.parametrize("value", [float("nan"), float("inf"), -float("inf")])
def test_nonfinite_json_numbers_are_skipped(field, value, caplog):
    event = event_payload(**{field: value})
    calls = []
    result = handle_message(
        FakeMessage(json.dumps(event)), FakeConsumer(calls)
    )
    assert result is False
    assert calls == [("commit", 4, False)]
    assert event["event_id"] in caplog.text
    assert "topic=delivery.events partition=0 offset=4" in caplog.text
    assert "reason=" in caplog.text


@pytest.mark.parametrize(
    "value",
    [
        Decimal("NaN"),
        Decimal("Infinity"),
        Decimal("-Infinity"),
        Decimal("sNaN"),
    ],
)
def test_payload_rejects_nonfinite_decimals(value):
    payload = event_payload(weight_kg=value)
    with pytest.raises(InvalidEvent, match="finite"):
        _validate_payload_values("order.created", payload)


def test_invalid_event_logs_available_id_without_payload(caplog):
    event = event_payload(zone_id=0, secret="do not log this")
    calls = []
    assert not handle_message(
        FakeMessage(json.dumps(event)), FakeConsumer(calls)
    )
    assert event["event_id"] in caplog.text
    assert "zone_id" in caplog.text
    assert "do not log this" not in caplog.text
    assert calls == [("commit", 4, False)]


def test_timestamp_overflow_does_not_block_next_message(caplog):
    invalid = event_payload(occurred_at="0001-01-01T00:00:00+03:00")
    valid = event_payload("shift.closed", shift_id=1, courier_id=2)
    consumer = LoopConsumer(
        [
            LoopMessage(json.dumps(invalid), 10),
            LoopMessage(json.dumps(valid), 11),
        ]
    )
    db_calls = []
    matched = []

    def matcher(zone_id):
        matched.append(zone_id)
        return {"status": "no_order"}

    with pytest.raises(StopIteration):
        consume_forever(
            consumer, matcher, lambda: FakeConnection(calls=db_calls)
        )
    assert "outside the UTC range" in caplog.text
    assert consumer.calls == [
        ("subscribe", ["delivery.events"]),
        ("poll", 10),
        ("commit", 10, False),
        ("poll", 11),
        ("commit", 11, False),
    ]
    assert len(db_calls) == 1
    assert matched == []
    assert consumer.closed
