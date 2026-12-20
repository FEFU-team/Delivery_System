from delivery._catalog import CatalogService

from ..models import Client, ClientInput
from ..repositories import ClientRepository, client_repository


class ClientService(CatalogService[ClientInput, Client]):
    def __init__(
        self, repository: ClientRepository = client_repository
    ) -> None:
        super().__init__(repository=repository, entity_name="Client")


client_service = ClientService()
create_client = client_service.create
list_clients = client_service.list_all


def get_client(client_id: int) -> Client:
    return client_service.get(client_id)


def rename_client(client_id: int, data: ClientInput) -> Client:
    return client_service.rename(client_id, data)


def delete_client(client_id: int) -> None:
    client_service.delete(client_id)
