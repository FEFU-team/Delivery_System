import os

from confluent_kafka import Producer


def default_topic() -> str:
    return os.getenv("KAFKA_TOPIC", "delivery.events")


def create_producer() -> Producer:
    timeout = float(os.getenv("KAFKA_DELIVERY_TIMEOUT_SECONDS", "10"))
    return Producer(
        {
            "bootstrap.servers": os.environ["KAFKA_BOOTSTRAP_SERVERS"],
            "message.timeout.ms": max(1000, int(timeout * 1000) - 1000),
        }
    )


def deliver_event(producer, topic: str, key: str, value: str) -> None:
    delivered = []

    def on_delivery(error, message):
        delivered.append((error, message))

    producer.produce(topic, key=key, value=value, on_delivery=on_delivery)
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
