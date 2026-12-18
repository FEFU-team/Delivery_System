from delivery._catalog import CatalogService

from ..models import Zone, ZoneInput
from ..repositories import ZoneRepository, zone_repository


class ZoneService(CatalogService[ZoneInput, Zone]):
    def __init__(self, repository: ZoneRepository = zone_repository) -> None:
        super().__init__(repository=repository, entity_name="Zone")


zone_service = ZoneService()
create_zone = zone_service.create
list_zones = zone_service.list_all
get_zone = zone_service.get
rename_zone = zone_service.rename
delete_zone = zone_service.delete
