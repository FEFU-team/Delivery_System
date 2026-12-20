from datetime import datetime
from decimal import Decimal

from pydantic import BaseModel, Field, PositiveInt, field_validator

from delivery._pagination import DEFAULT_LIMIT, MAX_LIMIT, NonBlankStr

from .order import (
    ActorType,
    OrderPriority,
    OrderSortBy,
    OrderStatus,
    SortOrder,
)

MAX_WEIGHT_KG = Decimal("200")
MAX_DELIVERY_FEE = Decimal("99999999.99")


def _validate_decimal_scale(value: Decimal | None) -> Decimal | None:
    if value is None:
        return None
    if not value.is_finite():
        raise ValueError("value must be finite")
    exponent = value.as_tuple().exponent
    if isinstance(exponent, int) and exponent < -2:
        raise ValueError("value must have at most 2 decimal places")
    return value


class OrderCreateRequest(BaseModel):
    client_id: PositiveInt
    zone_id: PositiveInt
    address: NonBlankStr
    weight_kg: Decimal | None = Field(default=None, gt=0, le=MAX_WEIGHT_KG)
    priority: OrderPriority = "normal"
    delivery_fee: Decimal | None = Field(
        default=None, ge=0, le=MAX_DELIVERY_FEE
    )
    recipient_name: NonBlankStr | None = None
    recipient_phone: NonBlankStr | None = None
    comment: NonBlankStr | None = None

    @field_validator("weight_kg", "delivery_fee")
    @classmethod
    def _check_scale(cls, value: Decimal | None) -> Decimal | None:
        return _validate_decimal_scale(value)


class OrderUpdateRequest(BaseModel):
    zone_id: int | None = None
    address: NonBlankStr | None = None
    weight_kg: Decimal | None = Field(default=None, gt=0, le=MAX_WEIGHT_KG)
    priority: OrderPriority | None = None
    delivery_fee: Decimal | None = Field(
        default=None, ge=0, le=MAX_DELIVERY_FEE
    )
    recipient_name: NonBlankStr | None = None
    recipient_phone: NonBlankStr | None = None
    comment: NonBlankStr | None = None

    @field_validator("address", "priority")
    @classmethod
    def _required_not_null(cls, value):
        if value is None:
            raise ValueError("field cannot be null")
        return value

    @field_validator("weight_kg", "delivery_fee")
    @classmethod
    def _check_scale(cls, value: Decimal | None) -> Decimal | None:
        return _validate_decimal_scale(value)


class CourierActionRequest(BaseModel):
    courier_id: PositiveInt


class CancelOrderRequest(BaseModel):
    reason: NonBlankStr | None = None
    actor_type: ActorType = "client"


class OrderListFilters(BaseModel):
    status: list[OrderStatus] | None = None
    zone_id: PositiveInt | None = None
    client_id: PositiveInt | None = None
    courier_id: PositiveInt | None = None
    priority: OrderPriority | None = None
    created_from: datetime | None = None
    created_to: datetime | None = None
    sort_by: OrderSortBy = "created_at"
    sort_order: SortOrder = "desc"
    limit: int = Field(default=DEFAULT_LIMIT, ge=1, le=MAX_LIMIT)
    offset: int = Field(default=0, ge=0)
