"""Buttons of a Neakasa litter box."""

from __future__ import annotations

from homeassistant.components.button import ButtonEntity, ButtonEntityDescription
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import NeakasaConfigEntry
from .coordinator import NeakasaCoordinator
from .entity import NeakasaEntity

BUTTONS: tuple[ButtonEntityDescription, ...] = (
    ButtonEntityDescription(key="clean", translation_key="clean"),
    ButtonEntityDescription(key="level", translation_key="level"),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: NeakasaConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the buttons of every litter box of the account."""
    async_add_entities(
        NeakasaButton(coordinator, description)
        for coordinator in entry.runtime_data.coordinators.values()
        for description in BUTTONS
    )


class NeakasaButton(NeakasaEntity, ButtonEntity):
    """Starts a cleaning or leveling cycle."""

    def __init__(self, coordinator: NeakasaCoordinator, description: ButtonEntityDescription) -> None:
        super().__init__(coordinator, description.key)
        self.entity_description = description

    async def async_press(self) -> None:
        await self.coordinator.async_invoke_service(self.entity_description.key)
