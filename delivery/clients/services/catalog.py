from contextlib import closing

from psycopg2.errors import ForeignKeyViolation

from delivery._catalog import CatalogEntryInUse, CatalogEntryNotFound
from delivery.db import connect

from ..models import Client, ClientInput
from ..repositories import (
    delete_client_row,
    get_client_row,
    insert_client_row,
    list_client_rows,
    update_client_row,
)


def create_client(data: ClientInput) -> Client:
    with closing(connect()) as conn, conn, conn.cursor() as cursor:
        return insert_client_row(cursor, data.name)


def list_clients() -> list[Client]:
    with closing(connect()) as conn, conn, conn.cursor() as cursor:
        return list_client_rows(cursor)


def get_client(client_id: int) -> Client:
    with closing(connect()) as conn, conn, conn.cursor() as cursor:
        entry = get_client_row(cursor, client_id)
        if entry is None:
            raise CatalogEntryNotFound(f"Client {client_id} not found")
        return entry


def rename_client(client_id: int, data: ClientInput) -> Client:
    with closing(connect()) as conn, conn, conn.cursor() as cursor:
        entry = update_client_row(cursor, client_id, data.name)
        if entry is None:
            raise CatalogEntryNotFound(f"Client {client_id} not found")
        return entry


def delete_client(client_id: int) -> None:
    try:
        with closing(connect()) as conn, conn, conn.cursor() as cursor:
            entry = delete_client_row(cursor, client_id)
            if entry is None:
                raise CatalogEntryNotFound(f"Client {client_id} not found")
    except ForeignKeyViolation as error:
        raise CatalogEntryInUse(f"Client {client_id} is in use") from error
