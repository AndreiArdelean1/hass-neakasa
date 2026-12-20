"""The photo of each cat, as set in the Neakasa app."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from homeassistant.components.image import ImageEntity
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.util import dt as dt_util

from . import NeakasaConfigEntry
from .coordinator import NeakasaCoordinator
from .entity import NeakasaCatEntity, async_add_cat_entities


async def async_setup_entry(
    hass: HomeAssistant,
    entry: NeakasaConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up a photo for every cat."""
    async_add_cat_entities(
        hass, entry, async_add_entities, lambda coordinator, cat_id: [NeakasaCatPhoto(hass, coordinator, cat_id)]
    )


class NeakasaCatPhoto(NeakasaCatEntity, ImageEntity):
    """The cat's photo; the cat profile holds its address."""

    _attr_translation_key = "cat_photo"

    def __init__(self, hass: HomeAssistant, coordinator: NeakasaCoordinator, cat_id: Any) -> None:
        NeakasaCatEntity.__init__(self, coordinator, cat_id, "photo")
        ImageEntity.__init__(self, hass, verify_ssl=True)
        self._url: str | None = None
        self._update_url()

    @callback
    def _update_url(self) -> None:
        cat = self.cat or {}
        url = cat.get("avatar") if isinstance(cat.get("avatar"), str) and cat.get("avatar") else None
        if url != self._url:
            self._url = url
            self._cached_image = None
            self._attr_image_last_updated = dt_util.utcnow() if url else None

    @callback
    def _handle_coordinator_update(self) -> None:
        self._update_url()
        super()._handle_coordinator_update()

    @property
    def available(self) -> bool:
        return super().available and self._url is not None

    @property
    def image_url(self) -> str | None:
        return self._url

    @property
    def image_last_updated(self) -> datetime | None:
        return self._attr_image_last_updated
