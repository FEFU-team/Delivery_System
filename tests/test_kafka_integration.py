"""Integration tests for PostgreSQL outbox, Kafka, event_log, and matching."""

import json
import os
import time
from contextlib import closing
from datetime import UTC, datetime
from decimal import Decimal
from uuid import uuid4

import psycopg2
import pytest
import simplejson
from alembic import command
from alembic.config import Config
from confluent_kafka import Consumer, Producer, TopicPartition
from confluent_kafka.admin import AdminClient, NewTopic
from psycopg2 import sql

from delivery.db import connect
from delivery.kafka_worker import handle_message, publish_once
from delivery.outbox import insert_outbox_event

pytestmark = pytest.mark.skipif(
    not os.getenv("KAFKA_BOOTSTRAP_SERVERS"),
    reason="KAFKA_BOOTSTRAP_SERVERS is not configured",
)


@pytest.fixture
def kafka_database(monkeypatch):
    database_url = os.environ["TEST_DATABASE_URL"]
    schema = "worker_" + uuid4().hex
    with closing(psycopg2.connect(database_url)) as admin:
        admin.autocommit = True
        with admin.cursor() as cursor:
            cursor.execute(
                sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema))
            )
            monkeypatch.setenv("DATABASE_URL", database_url)
            monkeypatch.setenv(
                "PGOPTIONS",
                f"-c search_path={schema} -c statement_timeout=10000",
            )
            try:
                command.upgrade(Config("alembic.ini"), "head")
                yield
            finally:
                cursor.execute(
                    sql.SQL("DROP SCHEMA {} CASCADE").format(
                        sql.Identifier(schema)
                    )
                )


@pytest.fixture
def kafka_topic(monkeypatch):
    bootstrap = os.environ["KAFKA_BOOTSTRAP_SERVERS"]
    topic = f"delivery-events-test-{uuid4().hex}"
    partitions = int(os.getenv("KAFKA_TOPIC_PARTITIONS", "1"))
    admin = AdminClient({"bootstrap.servers": bootstrap})
    futures = admin.create_topics(
        [NewTopic(topic, num_partitions=partitions, replication_factor=1)]
    )
    futures[topic].result(timeout=15)
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        metadata = admin.list_topics(topic=topic, timeout=3)
        topic_metadata = metadata.topics.get(topic)
        if (
            topic_metadata is not None
            and topic_metadata.error is None
            and len(topic_metadata.partitions) == partitions
            and all(
                part.leader >= 0 for part in topic_metadata.partitions.values()
            )
        ):
            break
        time.sleep(0.25)
    else:
        pytest.fail(f"Kafka topic {topic} did not become ready")
    monkeypatch.setenv("KAFKA_TOPIC", topic)
    try:
        yield topic
    finally:
        admin.delete_topics([topic])[topic].result(timeout=15)


def _make_producer():
    return Producer(
        {
            "bootstrap.servers": os.environ["KAFKA_BOOTSTRAP_SERVERS"],
            "message.timeout.ms": 30000,
        }
    )


def _make_consumer(topic):
    consumer = Consumer(
        {
            "bootstrap.servers": os.environ["KAFKA_BOOTSTRAP_SERVERS"],
            "group.id": f"worker-test-{uuid4().hex}",
            "enable.auto.commit": False,
            "enable.auto.offset.store": False,
            "auto.offset.reset": "earliest",
        }
    )
    consumer.subscribe([topic])
    return consumer


def _produce_raw(producer, topic, key, value):
    deliveries = []
    producer.produce(
        topic,
        key=key,
        value=value,
        on_delivery=lambda error, _: deliveries.append(error),
    )
    assert producer.flush(40) == 0, "Kafka delivery timed out"
    assert deliveries == [None], f"Kafka delivery failed: {deliveries}"


def _read_message(consumer, timeout=15):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        message = consumer.poll(0.5)
        if message is not None and message.error() is None:
            return message
    pytest.fail("Timed out waiting for a Kafka event")


def _seed_waiting_order():
    occurred_at = datetime(2026, 12, 16, 0, 38, tzinfo=UTC)
    event_id = uuid4()
    with closing(connect()) as conn, conn, conn.cursor() as cursor:
        cursor.execute("INSERT INTO clients (name) VALUES ('c1') RETURNING id")
        client_id = cursor.fetchone()[0]
        cursor.execute(
            "INSERT INTO couriers (name) VALUES ('k1') RETURNING id"
        )
        courier_id = cursor.fetchone()[0]
        cursor.execute("INSERT INTO zones (name) VALUES ('z1') RETURNING id")
        zone_id = cursor.fetchone()[0]
        cursor.execute(
            "INSERT INTO shifts (courier_id, zone_id) VALUES (%s, %s)",
            (courier_id, zone_id),
        )
        cursor.execute(
            "INSERT INTO orders (client_id, zone_id, address) "
            "VALUES (%s, %s, 'Street 1') RETURNING id",
            (client_id, zone_id),
        )
        order_id = cursor.fetchone()[0]
        insert_outbox_event(
            cursor,
            event_type="order.created",
            zone_id=zone_id,
            occurred_at=occurred_at,
            event_id=event_id,
            payload={
                "order_id": order_id,
                "client_id": client_id,
                "priority": "normal",
                "weight_kg": Decimal("1.500"),
                "delivery_fee": Decimal("250.00"),
                "previous_status": None,
                "new_status": "created",
            },
        )
    return zone_id, order_id, courier_id, event_id


def test_live_outbox_publish_consume_and_event_log_deduplication(
    kafka_database, kafka_topic, monkeypatch
):
    event_id = uuid4()
    occurred_at = datetime(2026, 12, 16, 0, 38, tzinfo=UTC)
    payload = {"shift_id": 9, "courier_id": 2}
    with closing(connect()) as conn, conn, conn.cursor() as cursor:
        insert_outbox_event(
            cursor,
            event_type="shift.closed",
            zone_id=3,
            occurred_at=occurred_at,
            payload=payload,
            event_id=event_id,
        )

    monkeypatch.setenv("KAFKA_DELIVERY_TIMEOUT_SECONDS", "40")
    producer = _make_producer()
    assert publish_once(producer, topic=kafka_topic)
    with closing(connect()) as conn, conn.cursor() as cursor:
        cursor.execute(
            "SELECT published_at IS NOT NULL FROM outbox WHERE event_id = %s",
            (str(event_id),),
        )
        assert cursor.fetchone() == (True,)

    consumer = _make_consumer(kafka_topic)
    try:
        message = _read_message(consumer)
        event = simplejson.loads(message.value(), use_decimal=True)
        assert event["event_id"] == str(event_id)
        assert event["event_type"] == "shift.closed"
        assert event["zone_id"] == 3
        handle_message(message, consumer, db_connect=connect)

        _produce_raw(producer, kafka_topic, "3", message.value())
        repeated = _read_message(consumer)
        handle_message(repeated, consumer, db_connect=connect)
    finally:
        consumer.close()

    with closing(connect()) as conn, conn.cursor() as cursor:
        cursor.execute(
            "SELECT count(*) FROM event_log WHERE event_id = %s",
            (str(event_id),),
        )
        assert cursor.fetchone() == (1,)


def test_live_evt04_kafka_unavailable_preserves_outbox_until_recovery(
    kafka_database, kafka_topic, monkeypatch
):
    _, _, _, event_id = _seed_waiting_order()
    monkeypatch.setenv("KAFKA_DELIVERY_TIMEOUT_SECONDS", "2")
    broken_producer = Producer(
        {"bootstrap.servers": "127.0.0.1:1", "message.timeout.ms": 500}
    )

    with pytest.raises((RuntimeError, TimeoutError)):
        publish_once(broken_producer, topic=kafka_topic)

    with closing(connect()) as conn, conn.cursor() as cursor:
        cursor.execute(
            "SELECT published_at FROM outbox WHERE event_id = %s",
            (str(event_id),),
        )
        assert cursor.fetchone() == (None,)

    monkeypatch.setenv("KAFKA_DELIVERY_TIMEOUT_SECONDS", "40")
    assert publish_once(_make_producer(), topic=kafka_topic)
    with closing(connect()) as conn, conn.cursor() as cursor:
        cursor.execute(
            "SELECT published_at IS NOT NULL FROM outbox WHERE event_id = %s",
            (str(event_id),),
        )
        assert cursor.fetchone() == (True,)


def test_live_evt07_crash_between_event_log_and_matching_recovers(
    kafka_database, kafka_topic, monkeypatch
):
    _, order_id, courier_id, event_id = _seed_waiting_order()
    monkeypatch.setenv("KAFKA_DELIVERY_TIMEOUT_SECONDS", "40")
    assert publish_once(_make_producer(), topic=kafka_topic)

    def crashing_matcher(_zone_id):
        raise RuntimeError("crash before matching")

    consumer = _make_consumer(kafka_topic)
    try:
        message = _read_message(consumer)
        with pytest.raises(RuntimeError, match="crash before matching"):
            handle_message(
                message,
                consumer,
                matcher=crashing_matcher,
                db_connect=connect,
            )

        with closing(connect()) as conn, conn.cursor() as cursor:
            cursor.execute(
                "SELECT count(*) FROM event_log WHERE event_id = %s",
                (str(event_id),),
            )
            assert cursor.fetchone() == (1,)
            cursor.execute(
                "SELECT status, courier_id FROM orders WHERE id = %s",
                (order_id,),
            )
            assert cursor.fetchone() == ("created", None)

        consumer.seek(
            TopicPartition(kafka_topic, message.partition(), message.offset())
        )
        repeated = _read_message(consumer)
        assert handle_message(repeated, consumer, db_connect=connect)
    finally:
        consumer.close()

    with closing(connect()) as conn, conn.cursor() as cursor:
        cursor.execute(
            "SELECT count(*) FROM event_log WHERE event_id = %s",
            (str(event_id),),
        )
        assert cursor.fetchone() == (1,)
        cursor.execute(
            "SELECT status, courier_id FROM orders WHERE id = %s",
            (order_id,),
        )
        assert cursor.fetchone() == ("assigned", courier_id)
        cursor.execute(
            "SELECT count(*) FROM outbox WHERE event_type = 'order.assigned'"
        )
        assert cursor.fetchone() == (1,)


def test_live_evt06_crash_after_matching_before_offset_commit(
    kafka_database, kafka_topic, monkeypatch
):
    _, order_id, courier_id, event_id = _seed_waiting_order()
    monkeypatch.setenv("KAFKA_DELIVERY_TIMEOUT_SECONDS", "40")
    assert publish_once(_make_producer(), topic=kafka_topic)

    class FailCommitConsumer:
        def commit(self, *, message, asynchronous):
            raise RuntimeError("crash before offset commit")

    consumer = _make_consumer(kafka_topic)
    try:
        message = _read_message(consumer)
        with pytest.raises(RuntimeError, match="crash before offset commit"):
            handle_message(message, FailCommitConsumer(), db_connect=connect)

        consumer.seek(
            TopicPartition(kafka_topic, message.partition(), message.offset())
        )
        repeated = _read_message(consumer)
        assert handle_message(repeated, consumer, db_connect=connect)
    finally:
        consumer.close()

    with closing(connect()) as conn, conn.cursor() as cursor:
        cursor.execute(
            "SELECT count(*) FROM event_log WHERE event_id = %s",
            (str(event_id),),
        )
        assert cursor.fetchone() == (1,)
        cursor.execute(
            "SELECT status, courier_id FROM orders WHERE id = %s",
            (order_id,),
        )
        assert cursor.fetchone() == ("assigned", courier_id)
        cursor.execute(
            "SELECT count(*) FROM outbox WHERE event_type = 'order.assigned'"
        )
        assert cursor.fetchone() == (1,)


def test_live_invalid_date_before_valid_event_with_real_matching(
    kafka_database, kafka_topic, monkeypatch, caplog
):
    zone_id, order_id, courier_id, valid_id = _seed_waiting_order()
    bad_event = {
        "schema_version": 1,
        "event_id": str(uuid4()),
        "event_type": "shift.opened",
        "occurred_at": "0001-01-01T00:00:00+03:00",
        "zone_id": zone_id,
        "shift_id": 1,
        "courier_id": courier_id,
    }
    _produce_raw(
        _make_producer(), kafka_topic, str(zone_id), json.dumps(bad_event)
    )

    monkeypatch.setenv("KAFKA_DELIVERY_TIMEOUT_SECONDS", "40")
    assert publish_once(_make_producer(), topic=kafka_topic)

    consumer = _make_consumer(kafka_topic)
    try:
        first = _read_message(consumer)
        assert handle_message(first, consumer, db_connect=connect) is False
        assert "outside the UTC range" in caplog.text

        second = _read_message(consumer)
        assert handle_message(second, consumer, db_connect=connect) is True
    finally:
        consumer.close()

    with closing(connect()) as conn, conn.cursor() as cursor:
        cursor.execute(
            "SELECT count(*) FROM event_log WHERE event_id = %s",
            (bad_event["event_id"],),
        )
        assert cursor.fetchone() == (0,)
        cursor.execute(
            "SELECT count(*) FROM event_log WHERE event_id = %s",
            (str(valid_id),),
        )
        assert cursor.fetchone() == (1,)
        cursor.execute(
            "SELECT status, courier_id FROM orders WHERE id = %s",
            (order_id,),
        )
        assert cursor.fetchone() == ("assigned", courier_id)
