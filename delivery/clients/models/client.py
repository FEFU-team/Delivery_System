from datetime import datetime

from pydantic import BaseModel, field_validator

from delivery._pagination import NonBlankStr


class ClientInput(BaseModel):
    name: NonBlankStr
    phone: NonBlankStr | None = None
    email: NonBlankStr | None = None


class ClientUpdate(BaseModel):
    name: NonBlankStr | None = None
    phone: NonBlankStr | None = None
    email: NonBlankStr | None = None

    @field_validator("name")
    @classmethod
    def _name_not_null(cls, value: str | None) -> str | None:
        if value is None:
            raise ValueError("name cannot be null")
        return value


class Client(ClientInput):
    id: int
    created_at: datetime | None = None
