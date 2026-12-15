from collections.abc import Sequence
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime
from typing import Literal
from uuid import UUID

from psycopg2 import errors

from delivery.db import connect
from delivery.outbox import insert_outbox_event

MAX_ATTEMPTS = 3
LOCK_TIMEOUT = "2s"
STATEMENT_TIMEOUT = "5s"
ACTIVE_ORDER_INDEX = "one_active_order_per_courier"


class ZoneNotFound(LookupError):
    """Raised when the requested delivery zone does not exist."""

    def __init__(self, zone_id: int) -> None:
        self.zone_id = zone_id
        super().__init__(f"Zone {zone_id} does not exist")


class MatchingRetryExhausted(RuntimeError):
    """Raised when concurrent matching retries exceed MAX_ATTEMPTS."""

    def __init__(self, zone_id: int, attempts: int) -> None:
        self.zone_id = zone_id
        self.attempts = attempts
        super().__init__(
            f"Matching for zone {zone_id} failed after {attempts} attempts"
        )


@dataclass(frozen=True)
class MatchResult:
    status: Literal["assigned", "no_order", "no_courier"]
    zone_id: int
    order_id: int | None = None
    courier_id: int | None = None
    shift_id: int | None = None
    event_id: UUID | None = None


@dataclass(frozen=True)
class OrderCandidate:
    id: int
    zone_id: int
    status: str
    created_at: datetime


@dataclass(frozen=True)
class CourierCandidate:
    shift_id: int
    courier_id: int
    zone_id: int
    opened_at: datetime
    closed_at: datetime | None = None
    last_released_at: datetime | None = None
    has_active_order: bool = False


def select_next_order(
    orders: Sequence[OrderCandidate], zone_id: int
) -> OrderCandidate | None:
    """Return the oldest waiting order in the zone by (created_at, id)."""
    waiting = [
        order
        for order in orders
        if order.zone_id == zone_id and order.status == "created"
    ]
    if not waiting:
        return None
    return min(waiting, key=lambda order: (order.created_at, order.id))


def courier_idle_since(candidate: CourierCandidate) -> datetime:
    """Return the timestamp from which the courier has been idle."""
    if candidate.last_released_at is not None:
        return candidate.last_released_at
    return candidate.opened_at


def select_best_courier(
    candidates: Sequence[CourierCandidate], zone_id: int
) -> CourierCandidate | None:
    """Return the longest-idle free courier on an open shift in the zone."""
    available = [
        candidate
        for candidate in candidates
        if candidate.zone_id == zone_id
        and candidate.closed_at is None
        and not candidate.has_active_order
    ]
    if not available:
        return None
    return min(
        available,
        key=lambda candidate: (
            courier_idle_since(candidate),
            candidate.courier_id,
        ),
    )


def _validate_zone_id(zone_id: int) -> None:
    if isinstance(zone_id, bool) or not isinstance(zone_id, int):
        raise ValueError("zone_id must be a positive integer")
    if zone_id <= 0:
        raise ValueError("zone_id must be a positive integer")


def _find_oldest_waiting_order(cursor, zone_id: int) -> int | None:
    cursor.execute(
        """
        SELECT id
        FROM orders
        WHERE zone_id = %s
          AND status = 'created'
        ORDER BY created_at ASC, id ASC
        LIMIT 1
        """,
        (zone_id,),
    )
    row = cursor.fetchone()
    return row[0] if row is not None else None


def _find_best_courier(cursor, zone_id: int) -> tuple[int, int] | None:
    cursor.execute(
        """
        SELECT s.id, s.courier_id
        FROM shifts AS s
        WHERE s.zone_id = %s
          AND s.closed_at IS NULL
          AND NOT EXISTS (
              SELECT 1
              FROM orders AS o
              WHERE o.courier_id = s.courier_id
                AND o.status IN ('assigned', 'in_transit')
          )
        ORDER BY COALESCE(s.last_released_at, s.opened_at) ASC,
                 s.courier_id ASC
        LIMIT 1
        """,
        (zone_id,),
    )
    row = cursor.fetchone()
    return (row[0], row[1]) if row is not None else None


def match_one(zone_id: int) -> MatchResult:
    """Assign the oldest waiting order in a zone to the longest-idle courier.

    Locking protocol: zone (FOR NO KEY UPDATE) -> shift (FOR UPDATE) ->
    order (FOR UPDATE). Order update and outbox event are committed atomically.
    """
    _validate_zone_id(zone_id)

    with closing(connect()) as conn:
        for _attempt in range(MAX_ATTEMPTS):
            try:
                with conn.cursor() as cur:
                    cur.execute("SET LOCAL lock_timeout = %s", (LOCK_TIMEOUT,))
                    cur.execute(
                        "SET LOCAL statement_timeout = %s",
                        (STATEMENT_TIMEOUT,),
                    )

                    cur.execute(
                        "SELECT id FROM zones WHERE id = %s FOR NO KEY UPDATE",
                        (zone_id,),
                    )
                    if cur.fetchone() is None:
                        conn.rollback()
                        raise ZoneNotFound(zone_id)

                    order_id = _find_oldest_waiting_order(cur, zone_id)
                    if order_id is None:
                        conn.rollback()
                        return MatchResult(status="no_order", zone_id=zone_id)

                    candidate = _find_best_courier(cur, zone_id)
                    if candidate is None:
                        conn.rollback()
                        return MatchResult(
                            status="no_courier",
                            zone_id=zone_id,
                            order_id=order_id,
                        )
                    shift_id, courier_id = candidate

                    cur.execute(
                        """
                        SELECT zone_id, courier_id, closed_at
                        FROM shifts
                        WHERE id = %s
                        FOR UPDATE
                        """,
                        (shift_id,),
                    )
                    shift_row = cur.fetchone()
                    if (
                        shift_row is None
                        or shift_row[0] != zone_id
                        or shift_row[1] != courier_id
                        or shift_row[2] is not None
                    ):
                        conn.rollback()
                        continue

                    if _find_best_courier(cur, zone_id) != (
                        shift_id,
                        courier_id,
                    ):
                        conn.rollback()
                        continue

                    cur.execute(
                        """
                        SELECT zone_id, status, courier_id
                        FROM orders
                        WHERE id = %s
                        FOR UPDATE
                        """,
                        (order_id,),
                    )
                    order_row = cur.fetchone()
                    if (
                        order_row is None
                        or order_row[0] != zone_id
                        or order_row[1] != "created"
                        or order_row[2] is not None
                    ):
                        conn.rollback()
                        continue

                    if _find_oldest_waiting_order(cur, zone_id) != order_id:
                        conn.rollback()
                        continue

                    cur.execute("SELECT clock_timestamp()")
                    occurred_at = cur.fetchone()[0]

                    cur.execute(
                        """
                        UPDATE orders
                        SET courier_id = %s, status = 'assigned'
                        WHERE id = %s
                        """,
                        (courier_id, order_id),
                    )
                    event_id = insert_outbox_event(
                        cur,
                        event_type="order.assigned",
                        zone_id=zone_id,
                        payload={
                            "order_id": order_id,
                            "courier_id": courier_id,
                            "shift_id": shift_id,
                            "previous_status": "created",
                            "new_status": "assigned",
                        },
                        occurred_at=occurred_at,
                    )

                conn.commit()
                return MatchResult(
                    status="assigned",
                    zone_id=zone_id,
                    order_id=order_id,
                    courier_id=courier_id,
                    shift_id=shift_id,
                    event_id=event_id,
                )
            except errors.UniqueViolation as exc:
                conn.rollback()
                if exc.diag.constraint_name == ACTIVE_ORDER_INDEX:
                    continue
                raise
            except Exception:
                conn.rollback()
                raise

    raise MatchingRetryExhausted(zone_id, MAX_ATTEMPTS)
