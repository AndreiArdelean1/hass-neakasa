"""Binary sensors of a Neakasa litter box."""

from __future__ import annotations

from homeassistant.components.binary_sensor import BinarySensorEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import NeakasaConfigEntry
from .coordinator import NeakasaCoordinator
from .entity import NeakasaEntity


async def async_setup_entry(
    hass: HomeAssistant,
    entry: NeakasaConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the binary sensors of every litter box of the account."""
    async_add_entities(NeakasaBinFullSensor(coordinator) for coordinator in entry.runtime_data.coordinators.values())


class NeakasaBinFullSensor(NeakasaEntity, BinarySensorEntity):
    """On when the waste bin is full and waits to be emptied."""

    _attr_translation_key = "bin_full"

    def __init__(self, coordinator: NeakasaCoordinator) -> None:
        super().__init__(coordinator, "bin_full")

    @property
    def available(self) -> bool:
        return super().available and self.coordinator.data.binFullWaitReset is not None

    @property
    def is_on(self) -> bool | None:
        return self.coordinator.data.binFullWaitReset
