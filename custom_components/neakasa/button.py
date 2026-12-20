"""Buttons of a Neakasa litter box, and of the account."""

from __future__ import annotations

from homeassistant.components.button import ButtonEntity, ButtonEntityDescription
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import NeakasaConfigEntry, async_discover_litter_boxes
from .api import APIAuthError, APIConnectionError
from .coordinator import NeakasaCoordinator
from .entity import NeakasaEntity, account_device_info, async_add_box_entities

BUTTONS: tuple[ButtonEntityDescription, ...] = (
    ButtonEntityDescription(key="clean", translation_key="clean"),
    ButtonEntityDescription(key="level", translation_key="level"),
    ButtonEntityDescription(key="stop_cleaning", translation_key="stop_cleaning"),
    ButtonEntityDescription(key="stop_leveling", translation_key="stop_leveling"),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: NeakasaConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the buttons of the account and of every litter box."""
    async_add_entities([NeakasaRefreshButton(entry)])
    async_add_box_entities(
        hass,
        entry,
        async_add_entities,
        lambda coordinator: [NeakasaButton(coordinator, description) for description in BUTTONS],
    )


class NeakasaButton(NeakasaEntity, ButtonEntity):
    """Starts or stops a cleaning or leveling cycle."""

    def __init__(self, coordinator: NeakasaCoordinator, description: ButtonEntityDescription) -> None:
        super().__init__(coordinator, description.key)
        self.entity_description = description

    async def async_press(self) -> None:
        await self.coordinator.async_invoke_service(self.entity_description.key)


class NeakasaRefreshButton(ButtonEntity):
    """Signs in again, taking the session back from the app, and reads everything.

    The Neakasa app is signed out by this, as by any sign-in.
    """

    _attr_has_entity_name = True
    _attr_translation_key = "refresh"
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, entry: NeakasaConfigEntry) -> None:
        self._entry = entry
        self._attr_unique_id = f"{entry.entry_id}-refresh"
        self._attr_device_info = account_device_info(entry)

    async def async_press(self) -> None:
        runtime = self._entry.runtime_data
        try:
            await runtime.account.async_get_api(sign_in=True)
        except (APIAuthError, APIConnectionError) as err:
            raise HomeAssistantError(f"Could not sign in to the Neakasa cloud: {err}") from err
        if runtime.push is not None:
            runtime.push.async_restart()
        await async_discover_litter_boxes(self.hass, self._entry)
        for coordinator in list(runtime.coordinators.values()):
            coordinator.async_reload_history()
            await coordinator.async_refresh()
