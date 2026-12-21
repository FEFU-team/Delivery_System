import logging
from contextlib import closing

from psycopg2.errors import UniqueViolation

from delivery._catalog import CatalogService
from delivery._pagination import DEFAULT_LIMIT, Page
from delivery.db import set_local_timeouts

from ..models import Zone, ZoneInput, ZoneUpdate
from ..repositories import ZoneRepository, zone_repository

logger = logging.getLogger(__name__)


class ZoneService(CatalogService[ZoneInput, ZoneUpdate, Zone, ZoneRepository]):
    def __init__(self, repository: ZoneRepository = zone_repository) -> None:
        super().__init__(
            repository=repository,
            entity_name="Zone",
            id_field="zone_id",
            unique_constraints={
                "zones_code_unique": (
                    "code",
                    "Зона с таким кодом уже существует",
                )
            },
        )

    def list_filtered_page(
        self,
        *,
        is_active: bool | None = None,
        code: str | None = None,
        q: str | None = None,
        limit: int = DEFAULT_LIMIT,
        offset: int = 0,
    ) -> Page[Zone]:
        with closing(self._connect()) as conn, conn, conn.cursor() as cursor:
            items, total = self._repository.list_filtered_page(
                cursor,
                is_active=is_active,
                code=code,
                q=q,
                limit=limit,
                offset=offset,
            )
            return Page(items=items, total=total, limit=limit, offset=offset)

    def update(self, entry_id: int, data: ZoneUpdate) -> Zone:
        fields = {
            field: getattr(data, field) for field in data.model_fields_set
        }
        if fields.get("is_active") is not False:
            return super().update(entry_id, data)
        try:
            with (
                closing(self._connect()) as conn,
                conn,
                conn.cursor() as cursor,
            ):
                set_local_timeouts(cursor)
                if not self._repository.lock_zone(cursor, entry_id):
                    raise self._not_found(entry_id)
                entry = self._repository.update_fields(
                    cursor, entry_id, fields
                )
                if entry is None:
                    raise self._not_found(entry_id)
        except UniqueViolation as error:
            self._raise_duplicate(error)
            raise
        logger.info("Zone deactivated", extra={"zone_id": entry_id})
        return entry


zone_service = ZoneService()
create_zone = zone_service.create
list_zones = zone_service.list_all


def list_zones_page(
    *,
    is_active: bool | None = None,
    code: str | None = None,
    q: str | None = None,
    limit: int = DEFAULT_LIMIT,
    offset: int = 0,
) -> Page[Zone]:
    return zone_service.list_filtered_page(
        is_active=is_active,
        code=code,
        q=q,
        limit=limit,
        offset=offset,
    )


def get_zone(zone_id: int) -> Zone:
    return zone_service.get(zone_id)


def update_zone(zone_id: int, data: ZoneUpdate) -> Zone:
    return zone_service.update(zone_id, data)


def rename_zone(zone_id: int, data: ZoneInput) -> Zone:
    return zone_service.rename(zone_id, data)


def delete_zone(zone_id: int) -> None:
    zone_service.delete(zone_id)
