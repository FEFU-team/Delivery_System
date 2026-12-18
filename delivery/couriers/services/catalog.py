from contextlib import closing

from psycopg2.errors import ForeignKeyViolation

from delivery._catalog import CatalogEntryInUse, CatalogEntryNotFound
from delivery.db import connect

from ..models import Courier, CourierInput
from ..repositories import (
    delete_courier_row,
    get_courier_row,
    insert_courier_row,
    list_courier_rows,
    update_courier_row,
)


def create_courier(data: CourierInput) -> Courier:
    with closing(connect()) as conn, conn, conn.cursor() as cursor:
        return insert_courier_row(cursor, data.name)


def list_couriers() -> list[Courier]:
    with closing(connect()) as conn, conn, conn.cursor() as cursor:
        return list_courier_rows(cursor)


def get_courier(courier_id: int) -> Courier:
    with closing(connect()) as conn, conn, conn.cursor() as cursor:
        entry = get_courier_row(cursor, courier_id)
        if entry is None:
            raise CatalogEntryNotFound(f"Courier {courier_id} not found")
        return entry


def rename_courier(courier_id: int, data: CourierInput) -> Courier:
    with closing(connect()) as conn, conn, conn.cursor() as cursor:
        entry = update_courier_row(cursor, courier_id, data.name)
        if entry is None:
            raise CatalogEntryNotFound(f"Courier {courier_id} not found")
        return entry


def delete_courier(courier_id: int) -> None:
    try:
        with closing(connect()) as conn, conn, conn.cursor() as cursor:
            entry = delete_courier_row(cursor, courier_id)
            if entry is None:
                raise CatalogEntryNotFound(f"Courier {courier_id} not found")
    except ForeignKeyViolation as error:
        raise CatalogEntryInUse(f"Courier {courier_id} is in use") from error
