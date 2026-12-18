from delivery._catalog import GenericCatalogRepository

from ..models import Courier


class CourierRepository(GenericCatalogRepository[Courier]):
    def __init__(self) -> None:
        super().__init__(table="couriers", model=Courier)


courier_repository = CourierRepository()
