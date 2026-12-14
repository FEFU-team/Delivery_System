from contextlib import closing
from typing import Annotated

from fastapi import APIRouter, FastAPI, HTTPException
from psycopg2 import sql
from psycopg2.errors import ForeignKeyViolation
from pydantic import BaseModel, StringConstraints

from delivery.db import connect


class NameInput(BaseModel):
    name: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1)
    ]


class Entry(NameInput):
    id: int


def catalog_router(table: str) -> APIRouter:
    router = APIRouter(prefix=f"/{table}", tags=[table])
    identifier = sql.Identifier(table)

    def query(statement, params=(), *, many=False):
        with closing(connect()) as conn, conn, conn.cursor() as cursor:
            cursor.execute(sql.SQL(statement).format(identifier), params)
            if many:
                return [Entry(id=row[0], name=row[1]) for row in cursor]
            row = cursor.fetchone()
            if row is None:
                raise HTTPException(404, "Запись не найдена")
            return Entry(id=row[0], name=row[1])

    @router.post("", status_code=201)
    def create(data: NameInput) -> Entry:
        return query(
            "INSERT INTO {} (name) VALUES (%s) RETURNING id, name",
            (data.name,),
        )

    @router.get("")
    def list_entries() -> list[Entry]:
        return query("SELECT id, name FROM {} ORDER BY id", many=True)

    @router.get("/{id}")
    def read(id: int) -> Entry:
        return query("SELECT id, name FROM {} WHERE id = %s", (id,))

    @router.patch("/{id}")
    def rename(id: int, data: NameInput) -> Entry:
        return query(
            "UPDATE {} SET name = %s WHERE id = %s RETURNING id, name",
            (data.name, id),
        )

    @router.delete("/{id}", status_code=204)
    def delete(id: int):
        try:
            query("DELETE FROM {} WHERE id = %s RETURNING id, name", (id,))
        except ForeignKeyViolation as error:
            raise HTTPException(409, "Запись используется") from error

    return router


app = FastAPI(title="Система доставки")
for catalog in ("clients", "couriers", "zones"):
    app.include_router(catalog_router(catalog))
