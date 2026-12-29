from datetime import datetime
from decimal import Decimal

from pydantic import BaseModel, field_serializer

from .order import ActorType, Order, OrderPriority, OrderStatus


class OrderResponse(BaseModel):
    id: int
    client_id: int
    zone_id: int
    courier_id: int | None = None
    address: str
    weight_kg: Decimal | None = None
    priority: OrderPriority
    delivery_fee: Decimal | None = None
    recipient_name: str | None = None
    recipient_phone: str | None = None
    comment: str | None = None
    status: OrderStatus
    created_at: datetime
    updated_at: datetime

    @field_serializer("weight_kg", "delivery_fee")
    def _serialize_decimal(self, value: Decimal | None) -> float | None:
        return float(value) if value is not None else None

    @classmethod
    def from_order(cls, order: Order) -> "OrderResponse":
        return cls(
            id=order.id,
            client_id=order.client_id,
            zone_id=order.zone_id,
            courier_id=order.courier_id,
            address=order.address,
            weight_kg=order.weight_kg,
            priority=order.priority,
            delivery_fee=order.delivery_fee,
            recipient_name=order.recipient_name,
            recipient_phone=order.recipient_phone,
            comment=order.comment,
            status=order.status,
            created_at=order.created_at,
            updated_at=order.updated_at,
        )


class OrderHistoryEntryResponse(BaseModel):
    id: int
    order_id: int
    previous_status: OrderStatus | None = None
    new_status: OrderStatus
    courier_id: int | None = None
    actor_type: ActorType
    reason: str | None = None
    changed_at: datetime


class OrderHistoryResponse(BaseModel):
    order_id: int
    items: list[OrderHistoryEntryResponse]
