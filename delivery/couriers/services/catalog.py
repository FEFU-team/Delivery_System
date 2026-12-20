from delivery._catalog import CatalogService

from ..models import Courier, CourierInput
from ..repositories import CourierRepository, courier_repository


class CourierService(CatalogService[CourierInput, Courier]):
    def __init__(
        self, repository: CourierRepository = courier_repository
    ) -> None:
        super().__init__(repository=repository, entity_name="Courier")


courier_service = CourierService()
create_courier = courier_service.create
list_couriers = courier_service.list_all


def get_courier(courier_id: int) -> Courier:
    return courier_service.get(courier_id)


def rename_courier(courier_id: int, data: CourierInput) -> Courier:
    return courier_service.rename(courier_id, data)


def delete_courier(courier_id: int) -> None:
    courier_service.delete(courier_id)
