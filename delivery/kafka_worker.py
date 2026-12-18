"""Kafka Outbox producer and event-log consumer entry point."""

import logging
import os
import sys
import time

from confluent_kafka import Consumer, KafkaError, Producer, TopicPartition

from delivery.db import connect
from delivery.event_log.models import (
    InvalidEvent,
    _validate_payload_values,
    validate_event,
)
from delivery.event_log.services import handle_message
from delivery.outbox.services import publish_once

__all__ = [
    "InvalidEvent",
    "_validate_payload_values",
    "consume_forever",
    "consumer_config",
    "handle_message",
    "main",
    "produce_forever",
    "publish_once",
    "validate_event",
]

logger = logging.getLogger(__name__)


def _topic():
    return os.getenv("KAFKA_TOPIC", "delivery.events")


def _new_producer():
    timeout = float(os.getenv("KAFKA_DELIVERY_TIMEOUT_SECONDS", "10"))
    return Producer(
        {
            "bootstrap.servers": os.environ["KAFKA_BOOTSTRAP_SERVERS"],
            "message.timeout.ms": max(1000, int(timeout * 1000) - 1000),
        }
    )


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
