"""Binary sensors of a Neakasa litter box."""

from __future__ import annotations

from homeassistant.components.binary_sensor import BinarySensorDeviceClass, BinarySensorEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import NeakasaConfigEntry
from .coordinator import NeakasaCoordinator
from .entity import NeakasaEntity, async_add_box_entities


async def async_setup_entry(
    hass: HomeAssistant,
    entry: NeakasaConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the binary sensors of every litter box of the account."""
    async_add_box_entities(
        hass,
        entry,
        async_add_entities,
        lambda coordinator: [NeakasaBinFullSensor(coordinator), NeakasaNeedsCleaningSensor(coordinator)],
    )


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


class NeakasaNeedsCleaningSensor(NeakasaEntity, BinarySensorEntity):
    """On when the box asks for a cleaning, off again once one ran.

    The box sets the flag when a cat leaves and only updates it at the next
    visit, so a cleaning recorded after the last visit turns it off.
    """

    _attr_translation_key = "needs_cleaning"
    _attr_device_class = BinarySensorDeviceClass.PROBLEM

    def __init__(self, coordinator: NeakasaCoordinator) -> None:
        super().__init__(coordinator, "needs_cleaning")

    @property
    def available(self) -> bool:
        return super().available and self.coordinator.data.needClean is not None

    @property
    def is_on(self) -> bool | None:
        data = self.coordinator.data
        if not data.needClean:
            return data.needClean
        cleaned = data.last_cleaning_end
        return not (cleaned is not None and data.lastUse is not None and cleaned * 1000 >= data.lastUse)
