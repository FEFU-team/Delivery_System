from pydantic import BaseModel, Field, PositiveInt

from delivery._pagination import DEFAULT_LIMIT, MAX_LIMIT


class ShiftCreateRequest(BaseModel):
    courier_id: PositiveInt
    zone_id: PositiveInt


class ShiftListFilters(BaseModel):
    courier_id: PositiveInt | None = None
    zone_id: PositiveInt | None = None
    is_open: bool | None = None
    limit: int = Field(default=DEFAULT_LIMIT, ge=1, le=MAX_LIMIT)
    offset: int = Field(default=0, ge=0)
