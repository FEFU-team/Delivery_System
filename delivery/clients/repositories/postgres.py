from delivery._catalog import (
    delete_row,
    get_row,
    insert_row,
    list_rows,
    update_row,
)

from ..models import Client

TABLE = "clients"


def insert_client_row(cursor, name: str) -> Client:
    row = insert_row(cursor, TABLE, name)
    return Client(id=row[0], name=row[1])


def list_client_rows(cursor) -> list[Client]:
    return [Client(id=row[0], name=row[1]) for row in list_rows(cursor, TABLE)]


def get_client_row(cursor, client_id: int) -> Client | None:
    row = get_row(cursor, TABLE, client_id)
    return Client(id=row[0], name=row[1]) if row is not None else None


def update_client_row(cursor, client_id: int, name: str) -> Client | None:
    row = update_row(cursor, TABLE, client_id, name)
    return Client(id=row[0], name=row[1]) if row is not None else None


def delete_client_row(cursor, client_id: int) -> Client | None:
    row = delete_row(cursor, TABLE, client_id)
    return Client(id=row[0], name=row[1]) if row is not None else None
