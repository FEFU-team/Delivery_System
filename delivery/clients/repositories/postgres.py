from delivery._catalog import GenericCatalogRepository

from ..models import Client


class ClientRepository(GenericCatalogRepository[Client]):
    def __init__(self) -> None:
        super().__init__(table="clients", model=Client)


client_repository = ClientRepository()
