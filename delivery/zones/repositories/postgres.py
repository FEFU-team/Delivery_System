from delivery._catalog import GenericCatalogRepository

from ..models import Zone


class ZoneRepository(GenericCatalogRepository[Zone]):
    def __init__(self) -> None:
        super().__init__(table="zones", model=Zone)


zone_repository = ZoneRepository()
