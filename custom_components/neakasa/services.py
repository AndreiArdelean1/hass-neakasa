"""Actions: calibrate the litter level, save a cat's weight."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import voluptuous as vol
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import ATTR_DEVICE_ID
from homeassistant.core import HomeAssistant, ServiceCall, callback
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import device_registry as dr

from .const import DOMAIN

if TYPE_CHECKING:
    from .coordinator import NeakasaCoordinator

SERVICE_CALIBRATE_LITTER = "calibrate_litter"
SERVICE_SET_CAT_WEIGHT = "set_cat_weight"
ATTR_PERCENT = "percent"
ATTR_WEIGHT = "weight"
ATTR_UNIT = "unit"
UNITS = ("kg", "lb")

CALIBRATE_LITTER_SCHEMA = vol.Schema(
    {
        vol.Required(ATTR_DEVICE_ID): cv.string,
        vol.Required(ATTR_PERCENT): vol.All(vol.Coerce(int), vol.Range(min=1, max=100)),
    }
)
SET_CAT_WEIGHT_SCHEMA = vol.Schema(
    {
        vol.Required(ATTR_DEVICE_ID): cv.string,
        vol.Required(ATTR_WEIGHT): vol.All(vol.Coerce(float), vol.Range(min=0.1, max=100)),
        vol.Optional(ATTR_UNIT): vol.In(UNITS),
    }
)


def _find(hass: HomeAssistant, device_id: str) -> tuple[NeakasaCoordinator, str | None]:
    """The coordinator of a litter box or cat device, and the cat id if a cat."""
    device = dr.async_get(hass).async_get(device_id)
    if device is not None:
        for domain, identifier in device.identifiers:
            if domain != DOMAIN:
                continue
            box, _, cat_id = identifier.partition("-cat-")
            for entry in hass.config_entries.async_entries(DOMAIN):
                if entry.state is not ConfigEntryState.LOADED:
                    continue
                coordinator = entry.runtime_data.coordinators.get(box)
                if coordinator is not None:
                    return coordinator, cat_id or None
    raise ServiceValidationError(
        translation_domain=DOMAIN, translation_key="unknown_device", translation_placeholders={"device_id": device_id}
    )


async def _calibrate_litter(call: ServiceCall) -> None:
    coordinator, cat_id = _find(call.hass, call.data[ATTR_DEVICE_ID])
    if cat_id is not None:
        raise ServiceValidationError(translation_domain=DOMAIN, translation_key="not_a_litter_box")
    await coordinator.async_calibrate_litter(call.data[ATTR_PERCENT])


async def _set_cat_weight(call: ServiceCall) -> None:
    coordinator, cat_id = _find(call.hass, call.data[ATTR_DEVICE_ID])
    cat: dict[str, Any] | None = coordinator.data.cat(cat_id) if cat_id and coordinator.data else None
    if cat is None:
        raise ServiceValidationError(translation_domain=DOMAIN, translation_key="not_a_cat")
    unit = call.data.get(ATTR_UNIT) or (cat.get("unit") if cat.get("unit") in UNITS else "kg")
    await coordinator.async_set_cat_weight(cat_id, call.data[ATTR_WEIGHT], unit)


@callback
def async_setup_services(hass: HomeAssistant) -> None:
    hass.services.async_register(DOMAIN, SERVICE_CALIBRATE_LITTER, _calibrate_litter, CALIBRATE_LITTER_SCHEMA)
    hass.services.async_register(DOMAIN, SERVICE_SET_CAT_WEIGHT, _set_cat_weight, SET_CAT_WEIGHT_SCHEMA)
