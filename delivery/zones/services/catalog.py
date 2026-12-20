from delivery._catalog import CatalogService

from ..models import Zone, ZoneInput
from ..repositories import ZoneRepository, zone_repository


class ZoneService(CatalogService[ZoneInput, Zone]):
    def __init__(self, repository: ZoneRepository = zone_repository) -> None:
        super().__init__(repository=repository, entity_name="Zone")


zone_service = ZoneService()
create_zone = zone_service.create
list_zones = zone_service.list_all


def get_zone(zone_id: int) -> Zone:
    return zone_service.get(zone_id)


def rename_zone(zone_id: int, data: ZoneInput) -> Zone:
    return zone_service.rename(zone_id, data)


def delete_zone(zone_id: int) -> None:
    zone_service.delete(zone_id)
