from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

import simplejson


@dataclass(frozen=True)
class OutboxRecord:
    """Outbox row pending publication to Kafka."""

    id: int
    event_id: Any
    schema_version: int
    event_type: str
    zone_id: int
    occurred_at: datetime
    raw_payload: str


def utc_isoformat(value: datetime) -> str:
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def deserialize_payload(raw_payload: str) -> dict[str, Any]:
    return simplejson.loads(raw_payload, use_decimal=True)


def serialize_event(value: dict[str, Any]) -> str:
    return simplejson.dumps(value, use_decimal=True, separators=(",", ":"))


def build_kafka_envelope(record: OutboxRecord) -> dict[str, Any]:
    payload = deserialize_payload(record.raw_payload)
    return {
        "schema_version": record.schema_version,
        "event_id": str(record.event_id),
        "event_type": record.event_type,
        "occurred_at": utc_isoformat(record.occurred_at),
        "zone_id": record.zone_id,
        **payload,
    }
