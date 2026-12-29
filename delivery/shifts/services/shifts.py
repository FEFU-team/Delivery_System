import logging
from contextlib import closing

from psycopg2 import errors

from delivery._errors import ConflictError, NotFoundError
from delivery._pagination import Page
from delivery.db import connect, get_clock_timestamp, set_local_timeouts
from delivery.outbox import insert_outbox_event

from ..models import ShiftCreateRequest, ShiftListFilters, ShiftResponse
from ..repositories import postgres as repo

logger = logging.getLogger(__name__)
OPEN_SHIFT_INDEX = "one_open_shift"


def open_shift(data: ShiftCreateRequest) -> ShiftResponse:
    """Open a courier shift in an active zone and emit shift.opened."""
    try:
        with closing(connect()) as conn, conn, conn.cursor() as cur:
            set_local_timeouts(cur)
            zone_row = repo.lock_zone(cur, data.zone_id)
            if zone_row is None:
                raise NotFoundError(
                    f"Зона {data.zone_id} не найдена",
                    details={"zone_id": data.zone_id},
                )
            courier_row = repo.lock_courier_for_share(cur, data.courier_id)
            if courier_row is None:
                raise NotFoundError(
                    f"Курьер {data.courier_id} не найден",
                    details={"courier_id": data.courier_id},
                )
            if not zone_row[1]:
                raise ConflictError(
                    "INACTIVE_ENTITY",
                    "Нельзя открыть смену в неактивной зоне",
                    {"entity": "zone", "zone_id": data.zone_id},
                )
            if not courier_row[1]:
                raise ConflictError(
                    "INACTIVE_ENTITY",
                    "Нельзя открыть смену для неактивного курьера",
                    {"entity": "courier", "courier_id": data.courier_id},
                )
            opened_at = get_clock_timestamp(cur)
            shift = repo.insert_shift(
                cur, data.courier_id, data.zone_id, opened_at
            )
            event_id = insert_outbox_event(
                cur,
                event_type="shift.opened",
                zone_id=data.zone_id,
                payload={
                    "shift_id": shift.id,
                    "courier_id": data.courier_id,
                },
                occurred_at=opened_at,
            )
    except errors.UniqueViolation as exc:
        if exc.diag.constraint_name == OPEN_SHIFT_INDEX:
            logger.warning(
                "Active shift already exists",
                extra={
                    "courier_id": data.courier_id,
                    "zone_id": data.zone_id,
                    "code": "ACTIVE_SHIFT_EXISTS",
                },
            )
            raise ConflictError(
                "ACTIVE_SHIFT_EXISTS",
                "У курьера уже есть открытая смена",
                {"courier_id": data.courier_id},
            ) from exc
        raise
    logger.info(
        "Shift opened",
        extra={
            "shift_id": shift.id,
            "courier_id": shift.courier_id,
            "zone_id": shift.zone_id,
            "event_id": str(event_id),
        },
    )
    return shift


def list_shifts(filters: ShiftListFilters) -> Page[ShiftResponse]:
    with closing(connect()) as conn, conn, conn.cursor() as cur:
        items, total = repo.list_shifts_page(cur, filters)
        return Page(
            items=items,
            total=total,
            limit=filters.limit,
            offset=filters.offset,
        )


def get_shift(shift_id: int) -> ShiftResponse:
    with closing(connect()) as conn, conn, conn.cursor() as cur:
        shift = repo.get_shift(cur, shift_id)
        if shift is None:
            raise NotFoundError(
                f"Смена {shift_id} не найдена",
                details={"shift_id": shift_id},
            )
        return shift


def close_shift(shift_id: int) -> ShiftResponse:
    """Close an open shift when courier has no active orders.

    Locking order: zone (FOR NO KEY UPDATE) -> shift (FOR UPDATE).
    """
    with closing(connect()) as conn, conn, conn.cursor() as cur:
        set_local_timeouts(cur)
        zone_id = repo.get_shift_zone(cur, shift_id)
        if zone_id is None:
            raise NotFoundError(
                f"Смена {shift_id} не найдена",
                details={"shift_id": shift_id},
            )
        repo.lock_zone(cur, zone_id)
        shift = repo.lock_shift(cur, shift_id)
        if shift is None:
            raise NotFoundError(
                f"Смена {shift_id} не найдена",
                details={"shift_id": shift_id},
            )
        if shift.closed_at is not None:
            logger.warning(
                "Shift already closed",
                extra={
                    "shift_id": shift_id,
                    "zone_id": shift.zone_id,
                    "courier_id": shift.courier_id,
                    "code": "SHIFT_ALREADY_CLOSED",
                },
            )
            raise ConflictError(
                "SHIFT_ALREADY_CLOSED",
                "Смена уже закрыта",
                {"shift_id": shift_id},
            )
        if repo.has_active_order(cur, shift.courier_id):
            logger.warning(
                "Cannot close shift with active order",
                extra={
                    "shift_id": shift_id,
                    "zone_id": shift.zone_id,
                    "courier_id": shift.courier_id,
                    "code": "SHIFT_HAS_ACTIVE_ORDER",
                },
            )
            raise ConflictError(
                "SHIFT_HAS_ACTIVE_ORDER",
                "Нельзя закрыть смену с активным заказом",
                {"shift_id": shift_id, "courier_id": shift.courier_id},
            )
        closed_at = get_clock_timestamp(cur)
        closed = repo.close_shift_row(cur, shift_id, closed_at)
        event_id = insert_outbox_event(
            cur,
            event_type="shift.closed",
            zone_id=shift.zone_id,
            payload={"shift_id": shift.id, "courier_id": shift.courier_id},
            occurred_at=closed_at,
        )
    logger.info(
        "Shift closed",
        extra={
            "shift_id": closed.id,
            "courier_id": closed.courier_id,
            "zone_id": closed.zone_id,
            "event_id": str(event_id),
        },
    )
    return closed
