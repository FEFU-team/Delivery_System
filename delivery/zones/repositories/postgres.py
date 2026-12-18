from delivery._catalog import (
    delete_row,
    get_row,
    insert_row,
    list_rows,
    update_row,
)

from ..models import Zone

TABLE = "zones"


def insert_zone_row(cursor, name: str) -> Zone:
    row = insert_row(cursor, TABLE, name)
    return Zone(id=row[0], name=row[1])


def list_zone_rows(cursor) -> list[Zone]:
    return [Zone(id=row[0], name=row[1]) for row in list_rows(cursor, TABLE)]


def get_zone_row(cursor, zone_id: int) -> Zone | None:
    row = get_row(cursor, TABLE, zone_id)
    return Zone(id=row[0], name=row[1]) if row is not None else None


def update_zone_row(cursor, zone_id: int, name: str) -> Zone | None:
    row = update_row(cursor, TABLE, zone_id, name)
    return Zone(id=row[0], name=row[1]) if row is not None else None


def delete_zone_row(cursor, zone_id: int) -> Zone | None:
    row = delete_row(cursor, TABLE, zone_id)
    return Zone(id=row[0], name=row[1]) if row is not None else None
