"""Shared generic repository, service, and allowlisted SQL for catalogs."""

from collections.abc import Callable
from contextlib import closing
from typing import Any, Generic, TypeVar

from psycopg2 import sql
from psycopg2.errors import ForeignKeyViolation, UniqueViolation
from pydantic import BaseModel

from delivery._errors import ConflictError, NotFoundError
from delivery._pagination import DEFAULT_LIMIT, Page
from delivery.db import connect

ALLOWED_TABLES = frozenset({"clients", "couriers", "zones"})


class NamedModel(BaseModel):
    name: str


TInput = TypeVar("TInput", bound=NamedModel)
TUpdate = TypeVar("TUpdate", bound=BaseModel)
TModel = TypeVar("TModel", bound=BaseModel)
TRepo = TypeVar("TRepo", bound="GenericCatalogRepository[Any]")


class CatalogEntryNotFound(NotFoundError):
    """Raised when a catalog entry with the given ID does not exist."""


class CatalogEntryInUse(ConflictError):
    """Raised when deleting a catalog entry violates a foreign key."""

    def __init__(
        self,
        message: str,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(
            code="ENTITY_IN_USE",
            message=message,
            details=details,
        )


def _table_identifier(table: str) -> sql.Identifier:
    if table not in ALLOWED_TABLES:
        raise ValueError(f"Unsupported catalog table: {table!r}")
    return sql.Identifier(table)


def _columns_sql(columns: tuple[str, ...]) -> sql.Composable:
    return sql.SQL(", ").join(sql.Identifier(col) for col in columns)


class GenericCatalogRepository(Generic[TModel]):
    """Typed full-column CRUD repository over an allowlisted catalog table."""

    def __init__(
        self,
        table: str,
        model: type[TModel],
        *,
        columns: tuple[str, ...],
        insert_fields: tuple[str, ...],
        update_fields: frozenset[str],
        search_fields: tuple[str, ...] = (),
    ) -> None:
        self._table_id = _table_identifier(table)
        col_set = frozenset(columns)
        if not columns or "id" not in col_set:
            raise ValueError(f"Catalog columns for {table!r} must include id")
        for group_name, fields in (
            ("insert_fields", insert_fields),
            ("update_fields", update_fields),
            ("search_fields", search_fields),
        ):
            unknown = set(fields) - col_set
            if unknown:
                raise ValueError(
                    f"Unknown {group_name} {sorted(unknown)!r} "
                    f"for table {table!r}"
                )
        self.table = table
        self.model = model
        self.columns = columns
        self.insert_fields = insert_fields
        self.allowed_update_fields = update_fields
        self.search_fields = search_fields
        self._columns_sql = _columns_sql(columns)

    def _to_model(self, row: tuple[Any, ...]) -> TModel:
        return self.model.model_validate(
            dict(zip(self.columns, row, strict=True))
        )

    def insert(self, cursor, values: dict[str, Any]) -> TModel:
        unknown = set(values) - set(self.insert_fields)
        if unknown:
            raise ValueError(
                f"Unsupported insert fields {sorted(unknown)!r} "
                f"for table {self.table!r}"
            )
        cols = tuple(values)
        placeholders = sql.SQL(", ").join(sql.Placeholder() for _ in cols)
        query = sql.SQL("INSERT INTO {} ({}) VALUES ({}) RETURNING {}").format(
            self._table_id,
            _columns_sql(cols),
            placeholders,
            self._columns_sql,
        )
        cursor.execute(query, tuple(values[col] for col in cols))
        return self._to_model(cursor.fetchone())

    def get(self, cursor, entry_id: int) -> TModel | None:
        query = sql.SQL("SELECT {} FROM {} WHERE id = %s").format(
            self._columns_sql, self._table_id
        )
        cursor.execute(query, (entry_id,))
        row = cursor.fetchone()
        return self._to_model(row) if row is not None else None

    def list_all(self, cursor) -> list[TModel]:
        query = sql.SQL("SELECT {} FROM {} ORDER BY id ASC").format(
            self._columns_sql, self._table_id
        )
        cursor.execute(query)
        return [self._to_model(row) for row in cursor.fetchall()]

    def list_page(
        self,
        cursor,
        *,
        q: str | None = None,
        extra_conditions: list[sql.Composable] | None = None,
        extra_params: list[Any] | None = None,
        limit: int = DEFAULT_LIMIT,
        offset: int = 0,
    ) -> tuple[list[TModel], int]:
        conditions: list[sql.Composable] = (
            list(extra_conditions) if extra_conditions else []
        )
        params: list[Any] = list(extra_params) if extra_params else []
        if q and self.search_fields:
            pattern = f"%{q}%"
            clauses = [
                sql.SQL("{} ILIKE %s").format(sql.Identifier(col))
                for col in self.search_fields
            ]
            conditions.append(
                sql.SQL("(") + sql.SQL(" OR ").join(clauses) + sql.SQL(")")
            )
            params.extend([pattern] * len(self.search_fields))
        where_sql = (
            sql.SQL(" WHERE ") + sql.SQL(" AND ").join(conditions)
            if conditions
            else sql.SQL("")
        )
        cursor.execute(
            sql.SQL("SELECT count(*) FROM {}{}").format(
                self._table_id, where_sql
            ),
            tuple(params),
        )
        total = cursor.fetchone()[0]
        data_query = sql.SQL(
            "SELECT {} FROM {}{} ORDER BY id ASC LIMIT %s OFFSET %s"
        ).format(self._columns_sql, self._table_id, where_sql)
        cursor.execute(data_query, (*params, limit, offset))
        return [self._to_model(row) for row in cursor.fetchall()], total

    def update_fields(
        self, cursor, entry_id: int, fields: dict[str, Any]
    ) -> TModel | None:
        unknown = set(fields) - self.allowed_update_fields
        if unknown:
            raise ValueError(
                f"Unsupported update fields {sorted(unknown)!r} "
                f"for table {self.table!r}"
            )
        if not fields:
            return None
        assignments = sql.SQL(", ").join(
            sql.SQL("{} = %s").format(sql.Identifier(col)) for col in fields
        )
        query = sql.SQL("UPDATE {} SET {} WHERE id = %s RETURNING {}").format(
            self._table_id, assignments, self._columns_sql
        )
        cursor.execute(query, (*fields.values(), entry_id))
        row = cursor.fetchone()
        return self._to_model(row) if row is not None else None

    def update(self, cursor, entry_id: int, name: str) -> TModel | None:
        return self.update_fields(cursor, entry_id, {"name": name})

    def delete(self, cursor, entry_id: int) -> TModel | None:
        query = sql.SQL("DELETE FROM {} WHERE id = %s RETURNING {}").format(
            self._table_id, self._columns_sql
        )
        cursor.execute(query, (entry_id,))
        row = cursor.fetchone()
        return self._to_model(row) if row is not None else None


class CatalogService(Generic[TInput, TUpdate, TModel, TRepo]):
    """Shared transaction, pagination, and error handling for catalogs."""

    def __init__(
        self,
        *,
        repository: TRepo,
        entity_name: str,
        id_field: str = "id",
        unique_constraints: dict[str, tuple[str, str]] | None = None,
        db_connect: Callable[[], Any] = connect,
    ) -> None:
        self._repository: TRepo = repository
        self._entity_name = entity_name
        self._id_field = id_field
        self._unique_constraints = unique_constraints or {}
        self._connect = db_connect

    def _not_found(self, entry_id: int) -> CatalogEntryNotFound:
        return CatalogEntryNotFound(
            f"{self._entity_name} {entry_id} not found",
            details={self._id_field: entry_id},
        )

    def _raise_duplicate(self, error: UniqueViolation) -> None:
        constraint = error.diag.constraint_name
        if constraint in self._unique_constraints:
            field, message = self._unique_constraints[constraint]
            raise ConflictError(
                "DUPLICATE_VALUE",
                message,
                {"field": field},
            ) from error
        raise error

    def create(self, data: TInput) -> TModel:
        values = {
            field: getattr(data, field)
            for field in self._repository.insert_fields
        }
        try:
            with (
                closing(self._connect()) as conn,
                conn,
                conn.cursor() as cursor,
            ):
                return self._repository.insert(cursor, values)
        except UniqueViolation as error:
            self._raise_duplicate(error)
            raise

    def list_all(self) -> list[TModel]:
        with closing(self._connect()) as conn, conn, conn.cursor() as cursor:
            return self._repository.list_all(cursor)

    def list_page(
        self,
        *,
        q: str | None = None,
        extra_conditions: list[sql.Composable] | None = None,
        extra_params: list[Any] | None = None,
        limit: int = DEFAULT_LIMIT,
        offset: int = 0,
    ) -> Page[TModel]:
        with closing(self._connect()) as conn, conn, conn.cursor() as cursor:
            items, total = self._repository.list_page(
                cursor,
                q=q,
                extra_conditions=extra_conditions,
                extra_params=extra_params,
                limit=limit,
                offset=offset,
            )
            return Page(items=items, total=total, limit=limit, offset=offset)

    def get(self, entry_id: int) -> TModel:
        with closing(self._connect()) as conn, conn, conn.cursor() as cursor:
            entry = self._repository.get(cursor, entry_id)
            if entry is None:
                raise self._not_found(entry_id)
            return entry

    def update(self, entry_id: int, data: TUpdate) -> TModel:
        fields = {
            field: getattr(data, field) for field in data.model_fields_set
        }
        if not fields:
            return self.get(entry_id)
        try:
            with (
                closing(self._connect()) as conn,
                conn,
                conn.cursor() as cursor,
            ):
                entry = self._repository.update_fields(
                    cursor, entry_id, fields
                )
                if entry is None:
                    raise self._not_found(entry_id)
                return entry
        except UniqueViolation as error:
            self._raise_duplicate(error)
            raise

    def rename(self, entry_id: int, data: TInput) -> TModel:
        with closing(self._connect()) as conn, conn, conn.cursor() as cursor:
            entry = self._repository.update(cursor, entry_id, data.name)
            if entry is None:
                raise self._not_found(entry_id)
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
                    raise self._not_found(entry_id)
        except ForeignKeyViolation as error:
            raise CatalogEntryInUse(
                f"{self._entity_name} {entry_id} is in use",
                details={self._id_field: entry_id},
            ) from error
