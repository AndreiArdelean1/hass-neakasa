"""The profile weight of each cat."""

from __future__ import annotations

from typing import Any

from homeassistant.components.number import NumberDeviceClass, NumberEntity, NumberMode
from homeassistant.const import EntityCategory, UnitOfMass
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import NeakasaConfigEntry
from .coordinator import NeakasaCoordinator
from .entity import NeakasaCatEntity, async_add_cat_entities

UNITS = {"kg": UnitOfMass.KILOGRAMS, "lb": UnitOfMass.POUNDS}


async def async_setup_entry(
    hass: HomeAssistant,
    entry: NeakasaConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the profile weight of every cat."""
    async_add_cat_entities(
        hass, entry, async_add_entities, lambda coordinator, cat_id: [NeakasaCatProfileWeight(coordinator, cat_id)]
    )


class NeakasaCatProfileWeight(NeakasaCatEntity, NumberEntity):
    """The weight saved in the cat's profile.

    The box tells the cats apart by comparing each visit with the profile
    weights, so a current weight keeps visits on the right cat. Saving it
    writes the cat's profile in the Neakasa cloud, as the app does.
    """

    _attr_translation_key = "cat_profile_weight"
    _attr_device_class = NumberDeviceClass.WEIGHT
    _attr_entity_category = EntityCategory.CONFIG
    _attr_mode = NumberMode.BOX
    _attr_native_min_value = 0.1
    _attr_native_max_value = 100
    _attr_native_step = 0.01

    def __init__(self, coordinator: NeakasaCoordinator, cat_id: Any) -> None:
        super().__init__(coordinator, cat_id, "profile_weight")

    @property
    def _unit(self) -> str:
        unit = (self.cat or {}).get("unit")
        return unit if unit in UNITS else "kg"

    @property
    def available(self) -> bool:
        # Only cat profiles carry the weight; the history's cat list doesn't.
        return super().available and self.coordinator.data.cat_profiles is not None

    @property
    def native_unit_of_measurement(self) -> str:
        return UNITS[self._unit]

    @property
    def native_value(self) -> float | None:
        weight = (self.cat or {}).get("weight")
        if isinstance(weight, bool) or not isinstance(weight, int | float) or weight <= 0:
            return None
        return float(weight)

    async def async_set_native_value(self, value: float) -> None:
        await self.coordinator.async_set_cat_weight(self.cat_id, value, self._unit)
