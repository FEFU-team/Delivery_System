from dataclasses import dataclass
from datetime import datetime
from typing import Literal
from uuid import UUID


class ZoneNotFound(LookupError):
    """Raised when the requested delivery zone does not exist."""

    def __init__(self, zone_id: int) -> None:
        self.zone_id = zone_id
        super().__init__(f"Zone {zone_id} does not exist")


class MatchingRetryExhausted(RuntimeError):
    """Raised when concurrent matching retries exceed MAX_ATTEMPTS."""

    def __init__(self, zone_id: int, attempts: int) -> None:
        self.zone_id = zone_id
        self.attempts = attempts
        super().__init__(
            f"Matching for zone {zone_id} failed after {attempts} attempts"
        )


@dataclass(frozen=True)
class MatchResult:
    status: Literal["assigned", "no_order", "no_courier"]
    zone_id: int
    order_id: int | None = None
    courier_id: int | None = None
    shift_id: int | None = None
    event_id: UUID | None = None


@dataclass(frozen=True)
class OrderCandidate:
    id: int
    zone_id: int
    status: str
    created_at: datetime


@dataclass(frozen=True)
class CourierCandidate:
    shift_id: int
    courier_id: int
    zone_id: int
    opened_at: datetime
    closed_at: datetime | None = None
    last_released_at: datetime | None = None
    has_active_order: bool = False
    is_active: bool = True
