import logging
from contextlib import asynccontextmanager
from datetime import datetime
from time import perf_counter
from typing import Annotated, Any
from uuid import uuid4

from fastapi import APIRouter, FastAPI, Path, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from psycopg2.errors import LockNotAvailable, QueryCanceled
from starlette.exceptions import HTTPException as StarletteHTTPException

from delivery._errors import DomainError
from delivery._logging import (
    configure_logging,
    reset_request_id,
    set_request_id,
)
from delivery._pagination import DEFAULT_LIMIT, MAX_LIMIT, Page
from delivery.clients import (
    Client,
    ClientInput,
    ClientUpdate,
    create_client,
    delete_client,
    get_client,
    list_clients_page,
    update_client,
)
from delivery.couriers import (
    Courier,
    CourierInput,
    CourierUpdate,
    TransportType,
    create_courier,
    delete_courier,
    get_courier,
    list_couriers_page,
    update_courier,
)
from delivery.orders import (
    CancelOrderRequest,
    CourierActionRequest,
    OrderCreateRequest,
    OrderHistoryResponse,
    OrderListFilters,
    OrderPriority,
    OrderResponse,
    OrderSortBy,
    OrderStatus,
    OrderUpdateRequest,
    SortOrder,
    cancel_order,
    create_order,
    deliver_order,
    get_order,
    get_order_history,
    list_orders,
    pickup_order,
    update_order,
)
from delivery.shifts import (
    ShiftCreateRequest,
    ShiftListFilters,
    ShiftResponse,
    close_shift,
    get_shift,
    list_shifts,
    open_shift,
)
from delivery.zones import (
    Zone,
    ZoneInput,
    ZoneUpdate,
    create_zone,
    delete_zone,
    get_zone,
    list_zones_page,
    update_zone,
)

logger = logging.getLogger(__name__)

EntityId = Annotated[int, Path(gt=0)]
LimitParam = Annotated[int, Query(ge=1, le=MAX_LIMIT)]
OffsetParam = Annotated[int, Query(ge=0)]

HTTP_ERROR_CODES = {
    400: "BAD_REQUEST",
    404: "NOT_FOUND",
    405: "METHOD_NOT_ALLOWED",
    409: "CONFLICT",
    422: "VALIDATION_ERROR",
}


def _error_response(
    status_code: int,
    code: str,
    message: str,
    details: dict[str, Any] | None = None,
) -> JSONResponse:
    return JSONResponse(
        status_code=status_code,
        content={
            "error": {
                "code": code,
                "message": message,
                "details": details if details is not None else {},
            }
        },
    )


def _serialize_validation_errors(errors: list[Any]) -> list[dict[str, Any]]:
    sanitized: list[dict[str, Any]] = []
    for err in errors:
        item = {
            "loc": list(err.get("loc", ())),
            "msg": str(err.get("msg", "")),
            "type": str(err.get("type", "")),
        }
        sanitized.append(item)
    return sanitized


def _clients_router() -> APIRouter:
    router = APIRouter(prefix="/clients", tags=["clients"])

    @router.post("", status_code=201)
    def create(data: ClientInput) -> Client:
        return create_client(data)

    @router.get("")
    def list_entries(
        q: Annotated[str | None, Query()] = None,
        limit: LimitParam = DEFAULT_LIMIT,
        offset: OffsetParam = 0,
    ) -> Page[Client]:
        return list_clients_page(q=q, limit=limit, offset=offset)

    @router.get("/{id}")
    def read(id: EntityId) -> Client:
        return get_client(id)

    @router.patch("/{id}")
    def update(id: EntityId, data: ClientUpdate) -> Client:
        return update_client(id, data)

    @router.delete("/{id}", status_code=204)
    def delete(id: EntityId) -> None:
        delete_client(id)

    return router


def _couriers_router() -> APIRouter:
    router = APIRouter(prefix="/couriers", tags=["couriers"])

    @router.post("", status_code=201)
    def create(data: CourierInput) -> Courier:
        return create_courier(data)

    @router.get("")
    def list_entries(
        is_active: Annotated[bool | None, Query()] = None,
        transport_type: Annotated[TransportType | None, Query()] = None,
        q: Annotated[str | None, Query()] = None,
        limit: LimitParam = DEFAULT_LIMIT,
        offset: OffsetParam = 0,
    ) -> Page[Courier]:
        return list_couriers_page(
            is_active=is_active,
            transport_type=transport_type,
            q=q,
            limit=limit,
            offset=offset,
        )

    @router.get("/{id}")
    def read(id: EntityId) -> Courier:
        return get_courier(id)

    @router.patch("/{id}")
    def update(id: EntityId, data: CourierUpdate) -> Courier:
        return update_courier(id, data)

    @router.delete("/{id}", status_code=204)
    def delete(id: EntityId) -> None:
        delete_courier(id)

    return router


def _zones_router() -> APIRouter:
    router = APIRouter(prefix="/zones", tags=["zones"])

    @router.post("", status_code=201)
    def create(data: ZoneInput) -> Zone:
        return create_zone(data)

    @router.get("")
    def list_entries(
        is_active: Annotated[bool | None, Query()] = None,
        code: Annotated[str | None, Query()] = None,
        q: Annotated[str | None, Query()] = None,
        limit: LimitParam = DEFAULT_LIMIT,
        offset: OffsetParam = 0,
    ) -> Page[Zone]:
        return list_zones_page(
            is_active=is_active,
            code=code,
            q=q,
            limit=limit,
            offset=offset,
        )

    @router.get("/{id}")
    def read(id: EntityId) -> Zone:
        return get_zone(id)

    @router.patch("/{id}")
    def update(id: EntityId, data: ZoneUpdate) -> Zone:
        return update_zone(id, data)

    @router.delete("/{id}", status_code=204)
    def delete(id: EntityId) -> None:
        delete_zone(id)

    return router


def _shifts_router() -> APIRouter:
    router = APIRouter(prefix="/shifts", tags=["shifts"])

    @router.post("", status_code=201)
    def create(data: ShiftCreateRequest) -> ShiftResponse:
        return open_shift(data)

    @router.get("")
    def list_entries(
        courier_id: Annotated[int | None, Query(gt=0)] = None,
        zone_id: Annotated[int | None, Query(gt=0)] = None,
        is_open: Annotated[bool | None, Query()] = None,
        limit: LimitParam = DEFAULT_LIMIT,
        offset: OffsetParam = 0,
    ) -> Page[ShiftResponse]:
        filters = ShiftListFilters(
            courier_id=courier_id,
            zone_id=zone_id,
            is_open=is_open,
            limit=limit,
            offset=offset,
        )
        return list_shifts(filters)

    @router.get("/{shift_id}")
    def read(shift_id: EntityId) -> ShiftResponse:
        return get_shift(shift_id)

    @router.post("/{shift_id}/close")
    def close(shift_id: EntityId) -> ShiftResponse:
        return close_shift(shift_id)

    return router


def _orders_router() -> APIRouter:
    router = APIRouter(prefix="/orders", tags=["orders"])

    @router.post("", status_code=201)
    def create(data: OrderCreateRequest) -> OrderResponse:
        return create_order(data)

    @router.get("")
    def list_entries(
        status: Annotated[list[OrderStatus] | None, Query()] = None,
        zone_id: Annotated[int | None, Query(gt=0)] = None,
        client_id: Annotated[int | None, Query(gt=0)] = None,
        courier_id: Annotated[int | None, Query(gt=0)] = None,
        priority: Annotated[OrderPriority | None, Query()] = None,
        created_from: Annotated[datetime | None, Query()] = None,
        created_to: Annotated[datetime | None, Query()] = None,
        sort_by: Annotated[OrderSortBy, Query()] = "created_at",
        sort_order: Annotated[SortOrder, Query()] = "desc",
        limit: LimitParam = DEFAULT_LIMIT,
        offset: OffsetParam = 0,
    ) -> Page[OrderResponse]:
        filters = OrderListFilters(
            status=status,
            zone_id=zone_id,
            client_id=client_id,
            courier_id=courier_id,
            priority=priority,
            created_from=created_from,
            created_to=created_to,
            sort_by=sort_by,
            sort_order=sort_order,
            limit=limit,
            offset=offset,
        )
        return list_orders(filters)

    @router.get("/{order_id}")
    def read(order_id: EntityId) -> OrderResponse:
        return get_order(order_id)

    @router.patch("/{order_id}")
    def update(order_id: EntityId, data: OrderUpdateRequest) -> OrderResponse:
        return update_order(order_id, data)

    @router.get("/{order_id}/history")
    def history(order_id: EntityId) -> OrderHistoryResponse:
        return get_order_history(order_id)

    @router.post("/{order_id}/pickup")
    def pickup(
        order_id: EntityId, data: CourierActionRequest
    ) -> OrderResponse:
        return pickup_order(order_id, data)

    @router.post("/{order_id}/deliver")
    def deliver(
        order_id: EntityId, data: CourierActionRequest
    ) -> OrderResponse:
        return deliver_order(order_id, data)

    @router.post("/{order_id}/cancel")
    def cancel(order_id: EntityId, data: CancelOrderRequest) -> OrderResponse:
        return cancel_order(order_id, data)

    return router


@asynccontextmanager
async def _lifespan(_app: FastAPI):
    configure_logging()
    yield


app = FastAPI(title="Система доставки", lifespan=_lifespan)


@app.middleware("http")
async def request_context_middleware(request: Request, call_next):
    request_id = request.headers.get("X-Request-ID") or str(uuid4())
    token = set_request_id(request_id)
    start = perf_counter()
    try:
        response = await call_next(request)
    except Exception:
        duration_ms = round((perf_counter() - start) * 1000, 2)
        logger.exception(
            "Unhandled request error",
            extra={
                "method": request.method,
                "path": request.url.path,
                "status_code": 500,
                "duration_ms": duration_ms,
            },
        )
        raise
    else:
        duration_ms = round((perf_counter() - start) * 1000, 2)
        response.headers["X-Request-ID"] = request_id
        logger.info(
            "HTTP request completed",
            extra={
                "method": request.method,
                "path": request.url.path,
                "status_code": response.status_code,
                "duration_ms": duration_ms,
            },
        )
        return response
    finally:
        reset_request_id(token)


@app.exception_handler(DomainError)
async def domain_error_handler(_request: Request, exc: DomainError):
    return _error_response(exc.status_code, exc.code, exc.message, exc.details)


@app.exception_handler(RequestValidationError)
async def validation_error_handler(
    _request: Request, exc: RequestValidationError
):
    return _error_response(
        422,
        "VALIDATION_ERROR",
        "Ошибка валидации входных данных",
        {"errors": _serialize_validation_errors(list(exc.errors()))},
    )


@app.exception_handler(LockNotAvailable)
async def lock_timeout_handler(request: Request, _exc: LockNotAvailable):
    logger.error(
        "Database lock timeout",
        extra={
            "code": "LOCK_TIMEOUT",
            "method": request.method,
            "path": request.url.path,
        },
    )
    return _error_response(
        409,
        "LOCK_TIMEOUT",
        "Не удалось получить блокировку данных за отведённое время, "
        "повторите запрос",
        {},
    )


@app.exception_handler(QueryCanceled)
async def statement_timeout_handler(request: Request, _exc: QueryCanceled):
    logger.error(
        "Database statement timeout",
        extra={
            "code": "STATEMENT_TIMEOUT",
            "method": request.method,
            "path": request.url.path,
        },
    )
    return _error_response(
        503,
        "STATEMENT_TIMEOUT",
        "Превышено время выполнения запроса к базе данных, повторите запрос",
        {},
    )


@app.exception_handler(StarletteHTTPException)
async def http_error_handler(_request: Request, exc: StarletteHTTPException):
    code = HTTP_ERROR_CODES.get(exc.status_code, f"HTTP_{exc.status_code}")
    return _error_response(exc.status_code, code, str(exc.detail), {})


app.include_router(_clients_router())
app.include_router(_couriers_router())
app.include_router(_zones_router())
app.include_router(_shifts_router())
app.include_router(_orders_router())
