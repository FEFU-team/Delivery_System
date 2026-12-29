import logging
from contextlib import closing
from typing import Any

from psycopg2.errors import UniqueViolation

from delivery._catalog import CatalogService
from delivery._errors import ConflictError
from delivery._pagination import DEFAULT_LIMIT, Page
from delivery.db import set_local_timeouts

from ..models import Courier, CourierInput, CourierUpdate
from ..repositories import CourierRepository, courier_repository

logger = logging.getLogger(__name__)
MAX_LOCK_ATTEMPTS = 3


class CourierService(
    CatalogService[CourierInput, CourierUpdate, Courier, CourierRepository]
):
    def __init__(
        self, repository: CourierRepository = courier_repository
    ) -> None:
        super().__init__(
            repository=repository,
            entity_name="Courier",
            id_field="courier_id",
            unique_constraints={
                "couriers_phone_unique": (
                    "phone",
                    "Курьер с таким телефоном уже существует",
                )
            },
        )

    def list_filtered_page(
        self,
        *,
        is_active: bool | None = None,
        transport_type: str | None = None,
        q: str | None = None,
        limit: int = DEFAULT_LIMIT,
        offset: int = 0,
    ) -> Page[Courier]:
        with closing(self._connect()) as conn, conn, conn.cursor() as cursor:
            items, total = self._repository.list_filtered_page(
                cursor,
                is_active=is_active,
                transport_type=transport_type,
                q=q,
                limit=limit,
                offset=offset,
            )
            return Page(items=items, total=total, limit=limit, offset=offset)

    def _try_deactivate_once(
        self, conn, courier_id: int, fields: dict[str, Any]
    ) -> tuple[bool, Courier | None]:
        with conn.cursor() as cursor:
            set_local_timeouts(cursor)
            open_shift = self._repository.find_open_shift(cursor, courier_id)
            locked_shift_id: int | None = None
            if open_shift is not None:
                locked_shift_id, zone_id = open_shift
                self._repository.lock_zone(cursor, zone_id)
                shift_row = self._repository.lock_shift(
                    cursor, locked_shift_id
                )
                if (
                    shift_row is None
                    or shift_row[0] != zone_id
                    or shift_row[1] != courier_id
                    or shift_row[2] is not None
                ):
                    conn.rollback()
                    return False, None

            if not self._repository.lock_courier(cursor, courier_id):
                conn.rollback()
                raise self._not_found(courier_id)

            current_open = self._repository.find_open_shift(cursor, courier_id)
            current_shift_id = (
                current_open[0] if current_open is not None else None
            )
            if current_shift_id != locked_shift_id:
                conn.rollback()
                return False, None

            entry = self._repository.update_fields(cursor, courier_id, fields)
            if entry is None:
                conn.rollback()
                raise self._not_found(courier_id)
        conn.commit()
        logger.info("Courier deactivated", extra={"courier_id": courier_id})
        return True, entry

    def _deactivate(self, courier_id: int, fields: dict[str, Any]) -> Courier:
        with closing(self._connect()) as conn:
            for _ in range(MAX_LOCK_ATTEMPTS):
                try:
                    done, entry = self._try_deactivate_once(
                        conn, courier_id, fields
                    )
                except UniqueViolation as error:
                    conn.rollback()
                    self._raise_duplicate(error)
                    raise
                except Exception:
                    conn.rollback()
                    raise
                if done and entry is not None:
                    return entry
        raise ConflictError(
            "CONFLICT",
            "Не удалось деактивировать курьера из-за конкурентного изменения",
            {"courier_id": courier_id},
        )

    def update(self, entry_id: int, data: CourierUpdate) -> Courier:
        fields = {
            field: getattr(data, field) for field in data.model_fields_set
        }
        if fields.get("is_active") is False:
            return self._deactivate(entry_id, fields)
        return super().update(entry_id, data)


courier_service = CourierService()
create_courier = courier_service.create
list_couriers = courier_service.list_all


def list_couriers_page(
    *,
    is_active: bool | None = None,
    transport_type: str | None = None,
    q: str | None = None,
    limit: int = DEFAULT_LIMIT,
    offset: int = 0,
) -> Page[Courier]:
    return courier_service.list_filtered_page(
        is_active=is_active,
        transport_type=transport_type,
        q=q,
        limit=limit,
        offset=offset,
    )


def get_courier(courier_id: int) -> Courier:
    return courier_service.get(courier_id)


def update_courier(courier_id: int, data: CourierUpdate) -> Courier:
    return courier_service.update(courier_id, data)


def rename_courier(courier_id: int, data: CourierInput) -> Courier:
    return courier_service.rename(courier_id, data)


def delete_courier(courier_id: int) -> None:
    courier_service.delete(courier_id)
