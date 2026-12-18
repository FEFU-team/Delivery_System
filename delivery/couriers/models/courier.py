from typing import Annotated

from pydantic import BaseModel, StringConstraints


class CourierInput(BaseModel):
    name: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1)
    ]


class Courier(CourierInput):
    id: int
