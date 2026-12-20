import json
import math
from datetime import datetime, timezone
from decimal import Decimal, DecimalException
from uuid import UUID

import simplejson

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
    id_fields = payload.keys() & {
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


def event_id_for_log(raw):
    try:
        event = json.loads(raw)
        if isinstance(event, dict) and isinstance(event.get("event_id"), str):
            return str(UUID(event["event_id"]))
    except (TypeError, ValueError, UnicodeDecodeError, RecursionError):
        pass
    return None
