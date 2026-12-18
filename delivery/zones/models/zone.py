from typing import Annotated

from pydantic import BaseModel, StringConstraints


class ZoneInput(BaseModel):
    name: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1)
    ]


class Zone(ZoneInput):
    id: int
