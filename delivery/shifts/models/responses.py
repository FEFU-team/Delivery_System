from datetime import datetime

from pydantic import BaseModel


class ShiftResponse(BaseModel):
    id: int
    courier_id: int
    zone_id: int
    opened_at: datetime
    closed_at: datetime | None = None
    last_released_at: datetime | None = None
