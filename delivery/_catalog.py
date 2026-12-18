"""Shared allowlisted SQL helpers and domain errors for catalog entities."""

from psycopg2 import sql

ALLOWED_TABLES = frozenset({"clients", "couriers", "zones"})


class CatalogEntryNotFound(LookupError):
    """Raised when a catalog entry with the given ID does not exist."""


class CatalogEntryInUse(RuntimeError):
    """Raised when deleting a catalog entry violates a foreign key."""


def _table_identifier(table: str) -> sql.Identifier:
    if table not in ALLOWED_TABLES:
        raise ValueError(f"Unsupported catalog table: {table!r}")
    return sql.Identifier(table)


def insert_row(cursor, table: str, name: str) -> tuple[int, str]:
    identifier = _table_identifier(table)
    cursor.execute(
        sql.SQL("INSERT INTO {} (name) VALUES (%s) RETURNING id, name").format(
            identifier
        ),
        (name,),
    )
    return cursor.fetchone()


def list_rows(cursor, table: str) -> list[tuple[int, str]]:
    identifier = _table_identifier(table)
    cursor.execute(
        sql.SQL("SELECT id, name FROM {} ORDER BY id").format(identifier)
    )
    return cursor.fetchall()


def get_row(cursor, table: str, entry_id: int) -> tuple[int, str] | None:
    identifier = _table_identifier(table)
    cursor.execute(
        sql.SQL("SELECT id, name FROM {} WHERE id = %s").format(identifier),
        (entry_id,),
    )
    return cursor.fetchone()


def update_row(
    cursor, table: str, entry_id: int, name: str
) -> tuple[int, str] | None:
    identifier = _table_identifier(table)
    cursor.execute(
        sql.SQL(
            "UPDATE {} SET name = %s WHERE id = %s RETURNING id, name"
        ).format(identifier),
        (name, entry_id),
    )
    return cursor.fetchone()


def delete_row(cursor, table: str, entry_id: int) -> tuple[int, str] | None:
    identifier = _table_identifier(table)
    cursor.execute(
        sql.SQL("DELETE FROM {} WHERE id = %s RETURNING id, name").format(
            identifier
        ),
        (entry_id,),
    )
    return cursor.fetchone()
