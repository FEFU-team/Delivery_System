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
get_courier = courier_service.get
rename_courier = courier_service.rename
delete_courier = courier_service.delete
