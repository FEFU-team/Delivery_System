from delivery._catalog import GenericCatalogRepository

from ..models import Client


class ClientRepository(GenericCatalogRepository[Client]):
    def __init__(self) -> None:
        super().__init__(
            table="clients",
            model=Client,
            columns=("id", "name", "phone", "email", "created_at"),
            insert_fields=("name", "phone", "email"),
            update_fields=frozenset({"name", "phone", "email"}),
            search_fields=("name", "phone"),
        )


client_repository = ClientRepository()
