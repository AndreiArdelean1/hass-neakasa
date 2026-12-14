"""Base entity for Neakasa litter boxes."""

from __future__ import annotations

from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import NeakasaCoordinator


class NeakasaEntity(CoordinatorEntity[NeakasaCoordinator]):
    """An entity of one litter box.

    Unique ids are ``<iotId>-<key>``, unchanged from earlier versions so that
    existing entities and their history are kept.
    """

    _attr_has_entity_name = True

    def __init__(self, coordinator: NeakasaCoordinator, key: str) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{coordinator.deviceid}-{key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, coordinator.deviceid)},
            name=coordinator.device_name,
            manufacturer="Neakasa",
            model=coordinator.device.get("productName"),
        )
