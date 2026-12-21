from delivery._catalog import CatalogService
from delivery._pagination import DEFAULT_LIMIT, Page

from ..models import Client, ClientInput, ClientUpdate
from ..repositories import ClientRepository, client_repository


class ClientService(
    CatalogService[ClientInput, ClientUpdate, Client, ClientRepository]
):
    def __init__(
        self, repository: ClientRepository = client_repository
    ) -> None:
        super().__init__(
            repository=repository,
            entity_name="Client",
            id_field="client_id",
            unique_constraints={
                "clients_phone_unique": (
                    "phone",
                    "Клиент с таким телефоном уже существует",
                )
            },
        )


client_service = ClientService()
create_client = client_service.create
list_clients = client_service.list_all


def list_clients_page(
    *,
    q: str | None = None,
    limit: int = DEFAULT_LIMIT,
    offset: int = 0,
) -> Page[Client]:
    return client_service.list_page(q=q, limit=limit, offset=offset)


def get_client(client_id: int) -> Client:
    return client_service.get(client_id)


def update_client(client_id: int, data: ClientUpdate) -> Client:
    return client_service.update(client_id, data)


def rename_client(client_id: int, data: ClientInput) -> Client:
    return client_service.rename(client_id, data)


def delete_client(client_id: int) -> None:
    client_service.delete(client_id)
