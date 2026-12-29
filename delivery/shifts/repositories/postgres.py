from datetime import datetime
from typing import Any

from psycopg2 import sql

from ..models import ShiftListFilters, ShiftResponse

SHIFT_COLUMNS = (
    "id, courier_id, zone_id, opened_at, closed_at, last_released_at"
)


def _to_response(row: tuple[Any, ...]) -> ShiftResponse:
    return ShiftResponse(
        id=row[0],
        courier_id=row[1],
        zone_id=row[2],
        opened_at=row[3],
        closed_at=row[4],
        last_released_at=row[5],
    )


def lock_zone(cursor, zone_id: int) -> tuple[int, bool] | None:
    cursor.execute(
        "SELECT id, is_active FROM zones WHERE id = %s FOR NO KEY UPDATE",
        (zone_id,),
    )
    return cursor.fetchone()


def lock_courier_for_share(cursor, courier_id: int) -> tuple[int, bool] | None:
    cursor.execute(
        "SELECT id, is_active FROM couriers WHERE id = %s FOR SHARE",
        (courier_id,),
    )
    return cursor.fetchone()


def insert_shift(
    cursor, courier_id: int, zone_id: int, opened_at: datetime
) -> ShiftResponse:
    cursor.execute(
        f"""
        INSERT INTO shifts (courier_id, zone_id, opened_at)
        VALUES (%s, %s, %s)
        RETURNING {SHIFT_COLUMNS}
        """,
        (courier_id, zone_id, opened_at),
    )
    return _to_response(cursor.fetchone())


def get_shift(cursor, shift_id: int) -> ShiftResponse | None:
    cursor.execute(
        f"SELECT {SHIFT_COLUMNS} FROM shifts WHERE id = %s",
        (shift_id,),
    )
    row = cursor.fetchone()
    return _to_response(row) if row is not None else None


def get_shift_zone(cursor, shift_id: int) -> int | None:
    cursor.execute("SELECT zone_id FROM shifts WHERE id = %s", (shift_id,))
    row = cursor.fetchone()
    return row[0] if row is not None else None


def lock_shift(cursor, shift_id: int) -> ShiftResponse | None:
    cursor.execute(
        f"SELECT {SHIFT_COLUMNS} FROM shifts WHERE id = %s FOR UPDATE",
        (shift_id,),
    )
    row = cursor.fetchone()
    return _to_response(row) if row is not None else None


def has_active_order(cursor, courier_id: int) -> bool:
    cursor.execute(
        """
        SELECT 1
        FROM orders
        WHERE courier_id = %s
          AND status IN ('assigned', 'in_transit')
        LIMIT 1
        """,
        (courier_id,),
    )
    return cursor.fetchone() is not None


def close_shift_row(
    cursor, shift_id: int, closed_at: datetime
) -> ShiftResponse:
    cursor.execute(
        f"""
        UPDATE shifts
        SET closed_at = %s
        WHERE id = %s
        RETURNING {SHIFT_COLUMNS}
        """,
        (closed_at, shift_id),
    )
    return _to_response(cursor.fetchone())


def list_shifts_page(
    cursor, filters: ShiftListFilters
) -> tuple[list[ShiftResponse], int]:
    conditions: list[sql.Composable] = []
    params: list[Any] = []
    if filters.courier_id is not None:
        conditions.append(sql.SQL("courier_id = %s"))
        params.append(filters.courier_id)
    if filters.zone_id is not None:
        conditions.append(sql.SQL("zone_id = %s"))
        params.append(filters.zone_id)
    if filters.is_open is True:
        conditions.append(sql.SQL("closed_at IS NULL"))
    elif filters.is_open is False:
        conditions.append(sql.SQL("closed_at IS NOT NULL"))

    where_sql = (
        sql.SQL(" WHERE ") + sql.SQL(" AND ").join(conditions)
        if conditions
        else sql.SQL("")
    )
    cursor.execute(
        sql.SQL("SELECT count(*) FROM shifts{}").format(where_sql),
        tuple(params),
    )
    total = cursor.fetchone()[0]
    query = sql.SQL(
        f"SELECT {SHIFT_COLUMNS} FROM shifts{{}} "
        "ORDER BY opened_at DESC, id DESC LIMIT %s OFFSET %s"
    ).format(where_sql)
    cursor.execute(query, (*params, filters.limit, filters.offset))
    return [_to_response(row) for row in cursor.fetchall()], total
