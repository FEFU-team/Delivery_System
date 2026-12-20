from datetime import datetime
from typing import Annotated

from pydantic import BaseModel, StringConstraints, field_validator

from delivery._pagination import NonBlankStr

ZoneCode = Annotated[
    str,
    StringConstraints(strip_whitespace=True, pattern=r"^[A-Z0-9_-]{2,32}$"),
]


class ZoneInput(BaseModel):
    name: NonBlankStr
    code: ZoneCode | None = None
    description: NonBlankStr | None = None
    is_active: bool = True


class ZoneUpdate(BaseModel):
    name: NonBlankStr | None = None
    code: ZoneCode | None = None
    description: NonBlankStr | None = None
    is_active: bool | None = None

    @field_validator("name", "is_active")
    @classmethod
    def _required_fields_not_null(cls, value):
        if value is None:
            raise ValueError("field cannot be null")
        return value


class Zone(ZoneInput):
    id: int
    created_at: datetime | None = None
