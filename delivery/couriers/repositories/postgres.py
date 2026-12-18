from delivery._catalog import (
    delete_row,
    get_row,
    insert_row,
    list_rows,
    update_row,
)

from ..models import Courier

TABLE = "couriers"


def insert_courier_row(cursor, name: str) -> Courier:
    row = insert_row(cursor, TABLE, name)
    return Courier(id=row[0], name=row[1])


def list_courier_rows(cursor) -> list[Courier]:
    return [
        Courier(id=row[0], name=row[1]) for row in list_rows(cursor, TABLE)
    ]


def get_courier_row(cursor, courier_id: int) -> Courier | None:
    row = get_row(cursor, TABLE, courier_id)
    return Courier(id=row[0], name=row[1]) if row is not None else None


def update_courier_row(cursor, courier_id: int, name: str) -> Courier | None:
    row = update_row(cursor, TABLE, courier_id, name)
    return Courier(id=row[0], name=row[1]) if row is not None else None


def delete_courier_row(cursor, courier_id: int) -> Courier | None:
    row = delete_row(cursor, TABLE, courier_id)
    return Courier(id=row[0], name=row[1]) if row is not None else None
