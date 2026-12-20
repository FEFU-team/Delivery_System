from collections.abc import Callable
from typing import Any

from fastapi import APIRouter, FastAPI, HTTPException

from delivery._catalog import CatalogEntryInUse, CatalogEntryNotFound
from delivery.clients import (
    Client,
    ClientInput,
    create_client,
    delete_client,
    get_client,
    list_clients,
    rename_client,
)
from delivery.couriers import (
    Courier,
    CourierInput,
    create_courier,
    delete_courier,
    get_courier,
    list_couriers,
    rename_courier,
)
from delivery.zones import (
    Zone,
    ZoneInput,
    create_zone,
    delete_zone,
    get_zone,
    list_zones,
    rename_zone,
)


def _catalog_router(
    *,
    name: str,
    input_model: type[Any],
    output_model: type[Any],
    create_fn: Callable[[Any], Any],
    list_fn: Callable[[], list[Any]],
    get_fn: Callable[[int], Any],
    rename_fn: Callable[[int, Any], Any],
    delete_fn: Callable[[int], None],
) -> APIRouter:
    router = APIRouter(prefix=f"/{name}", tags=[name])

    @router.post("", status_code=201, response_model=output_model)
    def create(data: input_model):  # type: ignore[valid-type]
        return create_fn(data)

    @router.get("", response_model=list[output_model])  # type: ignore[valid-type]
    def list_entries():
        return list_fn()

    @router.get("/{id}", response_model=output_model)
    def read(id: int):
        try:
            return get_fn(id)
        except CatalogEntryNotFound as error:
            raise HTTPException(404, "Запись не найдена") from error

    @router.patch("/{id}", response_model=output_model)
    def rename(id: int, data: input_model):  # type: ignore[valid-type]
        try:
            return rename_fn(id, data)
        except CatalogEntryNotFound as error:
            raise HTTPException(404, "Запись не найдена") from error

    @router.delete("/{id}", status_code=204)
    def delete(id: int):
        try:
            delete_fn(id)
        except CatalogEntryNotFound as error:
            raise HTTPException(404, "Запись не найдена") from error
        except CatalogEntryInUse as error:
            raise HTTPException(409, "Запись используется") from error

    return router


app = FastAPI(title="Система доставки")
app.include_router(
    _catalog_router(
        name="clients",
        input_model=ClientInput,
        output_model=Client,
        create_fn=create_client,
        list_fn=list_clients,
        get_fn=get_client,
        rename_fn=rename_client,
        delete_fn=delete_client,
    )
)
app.include_router(
    _catalog_router(
        name="couriers",
        input_model=CourierInput,
        output_model=Courier,
        create_fn=create_courier,
        list_fn=list_couriers,
        get_fn=get_courier,
        rename_fn=rename_courier,
        delete_fn=delete_courier,
    )
)
app.include_router(
    _catalog_router(
        name="zones",
        input_model=ZoneInput,
        output_model=Zone,
        create_fn=create_zone,
        list_fn=list_zones,
        get_fn=get_zone,
        rename_fn=rename_zone,
        delete_fn=delete_zone,
    )
)
