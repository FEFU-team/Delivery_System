from typing import Any

from psycopg2 import sql

from delivery._catalog import GenericCatalogRepository
from delivery._pagination import DEFAULT_LIMIT

from ..models import Zone


class ZoneRepository(GenericCatalogRepository[Zone]):
    def __init__(self) -> None:
        super().__init__(
            table="zones",
            model=Zone,
            columns=(
                "id",
                "name",
                "code",
                "description",
                "is_active",
                "created_at",
            ),
            insert_fields=("name", "code", "description", "is_active"),
            update_fields=frozenset(
                {"name", "code", "description", "is_active"}
            ),
            search_fields=("name", "code", "description"),
        )

    def list_filtered_page(
        self,
        cursor,
        *,
        is_active: bool | None = None,
        code: str | None = None,
        q: str | None = None,
        limit: int = DEFAULT_LIMIT,
        offset: int = 0,
    ) -> tuple[list[Zone], int]:
        conditions: list[sql.Composable] = []
        params: list[Any] = []
        if is_active is not None:
            conditions.append(sql.SQL("is_active = %s"))
            params.append(is_active)
        if code is not None:
            conditions.append(sql.SQL("code = %s"))
            params.append(code)
        return self.list_page(
            cursor,
            q=q,
            extra_conditions=conditions,
            extra_params=params,
            limit=limit,
            offset=offset,
        )

    def lock_zone(self, cursor, zone_id: int) -> bool:
        cursor.execute(
            "SELECT id FROM zones WHERE id = %s FOR NO KEY UPDATE",
            (zone_id,),
        )
        return cursor.fetchone() is not None


zone_repository = ZoneRepository()
