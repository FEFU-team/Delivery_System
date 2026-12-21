"""Shared pagination response model and reusable Pydantic string aliases."""

from typing import Annotated, Generic, TypeVar

from pydantic import BaseModel, StringConstraints

DEFAULT_LIMIT = 20
MAX_LIMIT = 100

TItem = TypeVar("TItem")

NonBlankStr = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1)
]


class Page(BaseModel, Generic[TItem]):
    items: list[TItem]
    total: int
    limit: int
    offset: int
