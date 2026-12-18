from typing import Annotated

from pydantic import BaseModel, StringConstraints


class ClientInput(BaseModel):
    name: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1)
    ]


class Client(ClientInput):
    id: int
