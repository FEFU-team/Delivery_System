"""Integration test for the live PostgreSQL-to-Kafka-to-PostgreSQL path."""

import os
import time
from contextlib import closing
from datetime import UTC, datetime
from uuid import uuid4

import psycopg2
import pytest
import simplejson
from alembic import command
from alembic.config import Config
from confluent_kafka import Consumer, Producer
from confluent_kafka.admin import AdminClient, NewTopic
from psycopg2 import sql

from delivery.db import connect
from delivery.kafka_worker import handle_message
from delivery.kafka_worker import publish_once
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


def _read_message(consumer, timeout=15):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        message = consumer.poll(0.5)
        if message is not None and message.error() is None:
            return message
    pytest.fail("Timed out waiting for a Kafka event")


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
    producer = Producer(
        {
            "bootstrap.servers": os.environ["KAFKA_BOOTSTRAP_SERVERS"],
            "message.timeout.ms": 30000,
        }
    )
    assert publish_once(producer, topic=kafka_topic)
    with closing(connect()) as conn, conn.cursor() as cursor:
        cursor.execute(
            "SELECT published_at IS NOT NULL FROM outbox WHERE event_id = %s",
            (str(event_id),),
        )
        assert cursor.fetchone() == (True,)

    consumer = Consumer(
        {
            "bootstrap.servers": os.environ["KAFKA_BOOTSTRAP_SERVERS"],
            "group.id": f"worker-test-{uuid4().hex}",
            "enable.auto.commit": False,
            "enable.auto.offset.store": False,
            "auto.offset.reset": "earliest",
        }
    )
    consumer.subscribe([kafka_topic])
    try:
        message = _read_message(consumer)
        event = simplejson.loads(message.value(), use_decimal=True)
        assert event["event_id"] == str(event_id)
        assert event["event_type"] == "shift.closed"
        assert event["zone_id"] == 3
        handle_message(message, consumer, db_connect=connect)

        deliveries = []
        producer.produce(
            kafka_topic,
            key="3",
            value=message.value(),
            on_delivery=lambda error, _: deliveries.append(error),
        )
        assert producer.flush(40) == 0, "Duplicate delivery timed out"
        assert deliveries == [None], f"Duplicate delivery failed: {deliveries}"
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
