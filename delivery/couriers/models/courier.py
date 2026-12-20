from datetime import datetime
from typing import Literal

from pydantic import BaseModel, field_validator

from delivery._pagination import NonBlankStr

TransportType = Literal["foot", "bike", "scooter", "car"]


class CourierInput(BaseModel):
    name: NonBlankStr
    phone: NonBlankStr | None = None
    transport_type: TransportType = "foot"
    is_active: bool = True


class CourierUpdate(BaseModel):
    name: NonBlankStr | None = None
    phone: NonBlankStr | None = None
    transport_type: TransportType | None = None
    is_active: bool | None = None

    @field_validator("name", "transport_type", "is_active")
    @classmethod
    def _required_fields_not_null(cls, value):
        if value is None:
            raise ValueError("field cannot be null")
        return value


class Courier(CourierInput):
    id: int
    created_at: datetime | None = None
