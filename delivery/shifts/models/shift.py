from dataclasses import dataclass
from datetime import datetime


@dataclass(frozen=True)
class Shift:
    id: int
    courier_id: int
    zone_id: int
    opened_at: datetime
    closed_at: datetime | None = None
    last_released_at: datetime | None = None
