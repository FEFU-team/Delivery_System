from datetime import datetime
from typing import Any

from psycopg2 import sql

from ..models import Order, OrderCreateRequest, OrderListFilters

ORDER_COLUMNS = (
    "id, client_id, zone_id, courier_id, address, weight_kg, priority, "
    "delivery_fee, recipient_name, recipient_phone, comment, status, "
    "created_at, updated_at"
)
UPDATE_FIELDS = frozenset(
    {
        "address",
        "weight_kg",
        "priority",
        "delivery_fee",
        "recipient_name",
        "recipient_phone",
        "comment",
    }
)
SORT_COLUMNS = {
    "created_at": sql.Identifier("created_at"),
    "updated_at": sql.Identifier("updated_at"),
    "id": sql.Identifier("id"),
}
SORT_DIRECTIONS = {
    "asc": sql.SQL("ASC"),
    "desc": sql.SQL("DESC"),
}


def _to_order(row: tuple[Any, ...]) -> Order:
    return Order(
        id=row[0],
        client_id=row[1],
        zone_id=row[2],
        courier_id=row[3],
        address=row[4],
        weight_kg=row[5],
        priority=row[6],
        delivery_fee=row[7],
        recipient_name=row[8],
        recipient_phone=row[9],
        comment=row[10],
        status=row[11],
        created_at=row[12],
        updated_at=row[13],
    )


def client_exists(cursor, client_id: int) -> bool:
    cursor.execute("SELECT 1 FROM clients WHERE id = %s", (client_id,))
    return cursor.fetchone() is not None


def lock_zone(cursor, zone_id: int) -> tuple[int, bool] | None:
    cursor.execute(
        "SELECT id, is_active FROM zones WHERE id = %s FOR NO KEY UPDATE",
        (zone_id,),
    )
    return cursor.fetchone()


def insert_order(cursor, data: OrderCreateRequest, ts: datetime) -> Order:
    cursor.execute(
        f"""
        INSERT INTO orders (
            client_id,
            zone_id,
            courier_id,
            address,
            weight_kg,
            priority,
            delivery_fee,
            recipient_name,
            recipient_phone,
            comment,
            status,
            created_at,
            updated_at
        )
        VALUES (%s, %s, NULL, %s, %s, %s, %s, %s, %s, %s, 'created', %s, %s)
        RETURNING {ORDER_COLUMNS}
        """,
        (
            data.client_id,
            data.zone_id,
            data.address,
            data.weight_kg,
            data.priority,
            data.delivery_fee,
            data.recipient_name,
            data.recipient_phone,
            data.comment,
            ts,
            ts,
        ),
    )
    return _to_order(cursor.fetchone())


def get_order(cursor, order_id: int) -> Order | None:
    cursor.execute(
        f"SELECT {ORDER_COLUMNS} FROM orders WHERE id = %s",
        (order_id,),
    )
    row = cursor.fetchone()
    return _to_order(row) if row is not None else None


def order_exists(cursor, order_id: int) -> bool:
    cursor.execute("SELECT 1 FROM orders WHERE id = %s", (order_id,))
    return cursor.fetchone() is not None


def get_order_lock_hints(
    cursor, order_id: int
) -> tuple[int, int | None] | None:
    cursor.execute(
        "SELECT zone_id, courier_id FROM orders WHERE id = %s",
        (order_id,),
    )
    return cursor.fetchone()


def lock_open_shift_for_courier(cursor, courier_id: int) -> int | None:
    cursor.execute(
        """
        SELECT id
        FROM shifts
        WHERE courier_id = %s
          AND closed_at IS NULL
        FOR UPDATE
        """,
        (courier_id,),
    )
    row = cursor.fetchone()
    return row[0] if row is not None else None


def lock_order(cursor, order_id: int) -> Order | None:
    cursor.execute(
        f"SELECT {ORDER_COLUMNS} FROM orders WHERE id = %s FOR UPDATE",
        (order_id,),
    )
    row = cursor.fetchone()
    return _to_order(row) if row is not None else None


def update_order_fields(
    cursor, order_id: int, fields: dict[str, Any], updated_at: datetime
) -> Order:
    for col in fields:
        if col not in UPDATE_FIELDS:
            raise ValueError(f"Unsupported order field: {col!r}")
    assignments = [
        sql.SQL("{} = %s").format(sql.Identifier(col)) for col in fields
    ]
    assignments.append(sql.SQL("updated_at = %s"))
    query = sql.SQL(
        f"UPDATE orders SET {{}} WHERE id = %s RETURNING {ORDER_COLUMNS}"
    ).format(sql.SQL(", ").join(assignments))
    cursor.execute(query, (*fields.values(), updated_at, order_id))
    return _to_order(cursor.fetchone())


def update_order_status(
    cursor, order_id: int, new_status: str, updated_at: datetime
) -> Order:
    cursor.execute(
        f"""
        UPDATE orders
        SET status = %s, updated_at = %s
        WHERE id = %s
        RETURNING {ORDER_COLUMNS}
        """,
        (new_status, updated_at, order_id),
    )
    return _to_order(cursor.fetchone())


def update_shift_last_released_at(
    cursor, shift_id: int, released_at: datetime
) -> None:
    cursor.execute(
        "UPDATE shifts SET last_released_at = %s WHERE id = %s",
        (released_at, shift_id),
    )


def _build_order_filters(
    filters: OrderListFilters,
) -> tuple[list[sql.Composable], list[Any]]:
    conditions: list[sql.Composable] = []
    params: list[Any] = []
    if filters.status:
        conditions.append(sql.SQL("status = ANY(%s)"))
        params.append(list(filters.status))
    if filters.zone_id is not None:
        conditions.append(sql.SQL("zone_id = %s"))
        params.append(filters.zone_id)
    if filters.client_id is not None:
        conditions.append(sql.SQL("client_id = %s"))
        params.append(filters.client_id)
    if filters.courier_id is not None:
        conditions.append(sql.SQL("courier_id = %s"))
        params.append(filters.courier_id)
    if filters.priority is not None:
        conditions.append(sql.SQL("priority = %s"))
        params.append(filters.priority)
    if filters.created_from is not None:
        conditions.append(sql.SQL("created_at >= %s"))
        params.append(filters.created_from)
    if filters.created_to is not None:
        conditions.append(sql.SQL("created_at <= %s"))
        params.append(filters.created_to)
    return conditions, params


def list_orders_page(
    cursor, filters: OrderListFilters
) -> tuple[list[Order], int]:
    conditions, params = _build_order_filters(filters)
    where_sql = (
        sql.SQL(" WHERE ") + sql.SQL(" AND ").join(conditions)
        if conditions
        else sql.SQL("")
    )
    cursor.execute(
        sql.SQL("SELECT count(*) FROM orders{}").format(where_sql),
        tuple(params),
    )
    total = cursor.fetchone()[0]

    sort_col = SORT_COLUMNS[filters.sort_by]
    sort_dir = SORT_DIRECTIONS[filters.sort_order]
    order_clause = (
        sql.SQL("ORDER BY {} {}").format(sort_col, sort_dir)
        if filters.sort_by == "id"
        else sql.SQL("ORDER BY {} {}, id {}").format(
            sort_col, sort_dir, sort_dir
        )
    )
    query = sql.SQL(
        f"SELECT {ORDER_COLUMNS} FROM orders{{}} {{}} LIMIT %s OFFSET %s"
    ).format(where_sql, order_clause)
    cursor.execute(query, (*params, filters.limit, filters.offset))
    return [_to_order(row) for row in cursor.fetchall()], total
