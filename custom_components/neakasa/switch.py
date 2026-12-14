"""Switches (device settings) of a Neakasa litter box."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from homeassistant.components.switch import SwitchEntity, SwitchEntityDescription
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import NeakasaConfigEntry
from .coordinator import NeakasaCoordinator
from .entity import NeakasaEntity


@dataclass(frozen=True, kw_only=True)
class NeakasaSwitchEntityDescription(SwitchEntityDescription):
    """A device property, or one field (``subkey``) of a dict property."""

    data_key: str
    subkey: str | None = None
    entity_category: EntityCategory | None = EntityCategory.CONFIG


SWITCHES: tuple[NeakasaSwitchEntityDescription, ...] = (
    NeakasaSwitchEntityDescription(
        key="auto_clean", translation_key="auto_clean", data_key="cleanCfg", subkey="active"
    ),
    NeakasaSwitchEntityDescription(
        key="young_cat_mode",
        translation_key="young_cat_mode",
        data_key="youngCatMode",
        entity_registry_enabled_default=False,
    ),
    NeakasaSwitchEntityDescription(key="child_lock", translation_key="child_lock", data_key="childLockOnOff"),
    NeakasaSwitchEntityDescription(key="auto_bury", translation_key="auto_bury", data_key="autoBury"),
    NeakasaSwitchEntityDescription(key="auto_level", translation_key="auto_level", data_key="autoLevel"),
    NeakasaSwitchEntityDescription(key="silent_mode", translation_key="silent_mode", data_key="silentMode"),
    NeakasaSwitchEntityDescription(
        key="auto_recovery",
        translation_key="auto_recovery",
        data_key="autoForceInit",
        entity_registry_enabled_default=False,
    ),
    NeakasaSwitchEntityDescription(
        key="unstoppable_cycle", translation_key="unstoppable_cycle", data_key="bIntrptRangeDet"
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: NeakasaConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the switches of every litter box of the account."""
    async_add_entities(
        NeakasaSwitch(coordinator, description)
        for coordinator in entry.runtime_data.coordinators.values()
        for description in SWITCHES
    )


class NeakasaSwitch(NeakasaEntity, SwitchEntity):
    """A device setting that can be turned on or off."""

    entity_description: NeakasaSwitchEntityDescription

    def __init__(self, coordinator: NeakasaCoordinator, description: NeakasaSwitchEntityDescription) -> None:
        super().__init__(coordinator, description.key)
        self.entity_description = description

    @property
    def _value(self) -> Any:
        value = getattr(self.coordinator.data, self.entity_description.data_key)
        if self.entity_description.subkey is not None and value is not None:
            value = value.get(self.entity_description.subkey)
        return value

    @property
    def available(self) -> bool:
        """Unavailable when the device doesn't report this setting."""
        return super().available and self._value is not None

    @property
    def is_on(self) -> bool:
        return bool(self._value)

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self._set(1)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self._set(0)

    async def _set(self, state: int) -> None:
        key = self.entity_description.data_key
        subkey = self.entity_description.subkey
        if subkey is None:
            await self.coordinator.async_set_property(key, state)
            return
        # Send a modified copy: the coordinator's data changes only once the
        # cloud accepted the new value.
        value = dict(getattr(self.coordinator.data, key) or {})
        value[subkey] = state
        await self.coordinator.async_set_property(key, value)
