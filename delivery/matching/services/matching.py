import logging
from contextlib import closing

from psycopg2 import errors

from delivery.db import connect
from delivery.orders import record_status_change
from delivery.outbox import insert_outbox_event

from ..models import MatchingRetryExhausted, MatchResult, ZoneNotFound
from ..repositories import postgres as repo

logger = logging.getLogger(__name__)
MAX_ATTEMPTS = 3


def _validate_zone_id(zone_id: int) -> None:
    if isinstance(zone_id, bool) or not isinstance(zone_id, int):
        raise ValueError("zone_id must be a positive integer")
    if zone_id <= 0:
        raise ValueError("zone_id must be a positive integer")


def _try_match_once(conn, zone_id: int) -> MatchResult | None:
    with conn.cursor() as cur:
        repo.set_local_timeouts(cur)

        if not repo.lock_zone(cur, zone_id):
            conn.rollback()
            raise ZoneNotFound(zone_id)

        order_id = repo.find_oldest_waiting_order(cur, zone_id)
        if order_id is None:
            conn.rollback()
            return MatchResult(status="no_order", zone_id=zone_id)

        candidate = repo.find_best_courier(cur, zone_id)
        if candidate is None:
            conn.rollback()
            return MatchResult(
                status="no_courier",
                zone_id=zone_id,
                order_id=order_id,
            )
        shift_id, courier_id = candidate

        if not repo.lock_and_verify_shift(cur, zone_id, shift_id, courier_id):
            conn.rollback()
            return None

        if not repo.lock_and_verify_order(cur, zone_id, order_id):
            conn.rollback()
            return None

        occurred_at = repo.get_clock_timestamp(cur)
        repo.assign_order(cur, order_id, courier_id, occurred_at)
        record_status_change(
            cur,
            order_id=order_id,
            previous_status="created",
            new_status="assigned",
            courier_id=courier_id,
            actor_type="system",
            reason=None,
            changed_at=occurred_at,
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
    logger.info(
        "Order matched to courier",
        extra={
            "zone_id": zone_id,
            "order_id": order_id,
            "courier_id": courier_id,
            "shift_id": shift_id,
            "event_id": str(event_id),
        },
    )
    return MatchResult(
        status="assigned",
        zone_id=zone_id,
        order_id=order_id,
        courier_id=courier_id,
        shift_id=shift_id,
        event_id=event_id,
    )


def match_one(zone_id: int) -> MatchResult:
    """Assign the oldest waiting order in a zone to the longest-idle courier.

    Locking protocol: zone (FOR NO KEY UPDATE) -> shift (FOR UPDATE) ->
    courier (FOR SHARE) -> order (FOR UPDATE). Order update, status history,
    and outbox event are committed atomically.
    """
    _validate_zone_id(zone_id)

    with closing(connect()) as conn:
        for attempt in range(1, MAX_ATTEMPTS + 1):
            try:
                result = _try_match_once(conn, zone_id)
            except errors.UniqueViolation as exc:
                conn.rollback()
                if exc.diag.constraint_name == repo.ACTIVE_ORDER_INDEX:
                    logger.warning(
                        "Retrying match_one after unique conflict",
                        extra={
                            "zone_id": zone_id,
                            "code": "ACTIVE_ORDER_CONFLICT",
                        },
                    )
                    continue
                logger.exception(
                    "Unexpected unique violation in match_one",
                    extra={"zone_id": zone_id},
                )
                raise
            except ZoneNotFound:
                conn.rollback()
                raise
            except Exception:
                conn.rollback()
                logger.exception(
                    "Matching failed",
                    extra={"zone_id": zone_id},
                )
                raise
            if result is not None:
                return result
            logger.warning(
                "Retrying match_one after stale candidate",
                extra={"zone_id": zone_id, "code": f"RETRY_{attempt}"},
            )

    logger.error(
        "Matching retries exhausted",
        extra={"zone_id": zone_id, "code": "MATCHING_RETRY_EXHAUSTED"},
    )
    raise MatchingRetryExhausted(zone_id, MAX_ATTEMPTS)
