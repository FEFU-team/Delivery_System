from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Literal

OrderStatus = Literal[
    "created",
    "assigned",
    "in_transit",
    "delivered",
    "cancelled",
]
OrderPriority = Literal["normal", "urgent"]
ActorType = Literal["client", "courier", "system", "operator"]
OrderSortBy = Literal["created_at", "updated_at", "id"]
SortOrder = Literal["asc", "desc"]


@dataclass(frozen=True)
class Order:
    id: int
    client_id: int
    zone_id: int
    courier_id: int | None
    address: str
    weight_kg: Decimal | None
    priority: OrderPriority
    delivery_fee: Decimal | None
    recipient_name: str | None
    recipient_phone: str | None
    comment: str | None
    status: OrderStatus
    created_at: datetime
    updated_at: datetime
