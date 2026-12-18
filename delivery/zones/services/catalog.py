from contextlib import closing

from psycopg2.errors import ForeignKeyViolation

from delivery._catalog import CatalogEntryInUse, CatalogEntryNotFound
from delivery.db import connect

from ..models import Zone, ZoneInput
from ..repositories import (
    delete_zone_row,
    get_zone_row,
    insert_zone_row,
    list_zone_rows,
    update_zone_row,
)


def create_zone(data: ZoneInput) -> Zone:
    with closing(connect()) as conn, conn, conn.cursor() as cursor:
        return insert_zone_row(cursor, data.name)


def list_zones() -> list[Zone]:
    with closing(connect()) as conn, conn, conn.cursor() as cursor:
        return list_zone_rows(cursor)


def get_zone(zone_id: int) -> Zone:
    with closing(connect()) as conn, conn, conn.cursor() as cursor:
        entry = get_zone_row(cursor, zone_id)
        if entry is None:
            raise CatalogEntryNotFound(f"Zone {zone_id} not found")
        return entry


def rename_zone(zone_id: int, data: ZoneInput) -> Zone:
    with closing(connect()) as conn, conn, conn.cursor() as cursor:
        entry = update_zone_row(cursor, zone_id, data.name)
        if entry is None:
            raise CatalogEntryNotFound(f"Zone {zone_id} not found")
        return entry


def delete_zone(zone_id: int) -> None:
    try:
        with closing(connect()) as conn, conn, conn.cursor() as cursor:
            entry = delete_zone_row(cursor, zone_id)
            if entry is None:
                raise CatalogEntryNotFound(f"Zone {zone_id} not found")
    except ForeignKeyViolation as error:
        raise CatalogEntryInUse(f"Zone {zone_id} is in use") from error
