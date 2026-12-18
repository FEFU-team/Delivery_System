"""Shared generic repository, service, and allowlisted SQL for catalogs."""

from collections.abc import Callable
from contextlib import closing
from typing import Any, Generic, Protocol, TypeVar

from psycopg2 import sql
from psycopg2.errors import ForeignKeyViolation

from delivery.db import connect

ALLOWED_TABLES = frozenset({"clients", "couriers", "zones"})


class NamedInput(Protocol):
    name: str


TInput = TypeVar("TInput", bound=NamedInput)
TModel = TypeVar("TModel")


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


class GenericCatalogRepository(Generic[TModel]):
    """Typed CRUD repository over an allowlisted catalog table."""

    def __init__(self, table: str, model: type[TModel]) -> None:
        _table_identifier(table)
        self.table = table
        self.model = model

    def _to_model(self, row: tuple[int, str]) -> TModel:
        return self.model(id=row[0], name=row[1])  # type: ignore[call-arg]

    def insert(self, cursor, name: str) -> TModel:
        return self._to_model(insert_row(cursor, self.table, name))

    def list_all(self, cursor) -> list[TModel]:
        return [self._to_model(row) for row in list_rows(cursor, self.table)]

    def get(self, cursor, entry_id: int) -> TModel | None:
        row = get_row(cursor, self.table, entry_id)
        return self._to_model(row) if row is not None else None

    def update(self, cursor, entry_id: int, name: str) -> TModel | None:
        row = update_row(cursor, self.table, entry_id, name)
        return self._to_model(row) if row is not None else None

    def delete(self, cursor, entry_id: int) -> TModel | None:
        row = delete_row(cursor, self.table, entry_id)
        return self._to_model(row) if row is not None else None


class CatalogService(Generic[TInput, TModel]):
    """Shared transaction and error handling for catalog entities."""

    def __init__(
        self,
        repository: GenericCatalogRepository[TModel],
        entity_name: str,
        db_connect: Callable[[], Any] = connect,
    ) -> None:
        self._repository = repository
        self._entity_name = entity_name
        self._connect = db_connect

    def create(self, data: TInput) -> TModel:
        with closing(self._connect()) as conn, conn, conn.cursor() as cursor:
            return self._repository.insert(cursor, data.name)

    def list_all(self) -> list[TModel]:
        with closing(self._connect()) as conn, conn, conn.cursor() as cursor:
            return self._repository.list_all(cursor)

    def get(self, entry_id: int) -> TModel:
        with closing(self._connect()) as conn, conn, conn.cursor() as cursor:
            entry = self._repository.get(cursor, entry_id)
            if entry is None:
                raise CatalogEntryNotFound(
                    f"{self._entity_name} {entry_id} not found"
                )
            return entry

    def rename(self, entry_id: int, data: TInput) -> TModel:
        with closing(self._connect()) as conn, conn, conn.cursor() as cursor:
            entry = self._repository.update(cursor, entry_id, data.name)
            if entry is None:
                raise CatalogEntryNotFound(
                    f"{self._entity_name} {entry_id} not found"
                )
            return entry

    def delete(self, entry_id: int) -> None:
        try:
            with (
                closing(self._connect()) as conn,
                conn,
                conn.cursor() as cursor,
            ):
                entry = self._repository.delete(cursor, entry_id)
                if entry is None:
                    raise CatalogEntryNotFound(
                        f"{self._entity_name} {entry_id} not found"
                    )
        except ForeignKeyViolation as error:
            raise CatalogEntryInUse(
                f"{self._entity_name} {entry_id} is in use"
            ) from error
