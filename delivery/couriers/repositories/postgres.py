from typing import Any

from psycopg2 import sql

from delivery._catalog import GenericCatalogRepository
from delivery._pagination import DEFAULT_LIMIT

from ..models import Courier


class CourierRepository(GenericCatalogRepository[Courier]):
    def __init__(self) -> None:
        super().__init__(
            table="couriers",
            model=Courier,
            columns=(
                "id",
                "name",
                "phone",
                "transport_type",
                "is_active",
                "created_at",
            ),
            insert_fields=("name", "phone", "transport_type", "is_active"),
            update_fields=frozenset(
                {"name", "phone", "transport_type", "is_active"}
            ),
            search_fields=("name", "phone"),
        )

    def list_filtered_page(
        self,
        cursor,
        *,
        is_active: bool | None = None,
        transport_type: str | None = None,
        q: str | None = None,
        limit: int = DEFAULT_LIMIT,
        offset: int = 0,
    ) -> tuple[list[Courier], int]:
        conditions: list[sql.Composable] = []
        params: list[Any] = []
        if is_active is not None:
            conditions.append(sql.SQL("is_active = %s"))
            params.append(is_active)
        if transport_type is not None:
            conditions.append(sql.SQL("transport_type = %s"))
            params.append(transport_type)
        return self.list_page(
            cursor,
            q=q,
            extra_conditions=conditions,
            extra_params=params,
            limit=limit,
            offset=offset,
        )

    def find_open_shift(
        self, cursor, courier_id: int
    ) -> tuple[int, int] | None:
        cursor.execute(
            """
            SELECT id, zone_id
            FROM shifts
            WHERE courier_id = %s
              AND closed_at IS NULL
            LIMIT 1
            """,
            (courier_id,),
        )
        row = cursor.fetchone()
        return (row[0], row[1]) if row is not None else None

    def lock_zone(self, cursor, zone_id: int) -> None:
        cursor.execute(
            "SELECT id FROM zones WHERE id = %s FOR NO KEY UPDATE",
            (zone_id,),
        )

    def lock_shift(self, cursor, shift_id: int) -> tuple[int, int, Any] | None:
        cursor.execute(
            """
            SELECT zone_id, courier_id, closed_at
            FROM shifts
            WHERE id = %s
            FOR UPDATE
            """,
            (shift_id,),
        )
        return cursor.fetchone()

    def lock_courier(self, cursor, courier_id: int) -> bool:
        cursor.execute(
            "SELECT id FROM couriers WHERE id = %s FOR UPDATE",
            (courier_id,),
        )
        return cursor.fetchone() is not None


courier_repository = CourierRepository()
