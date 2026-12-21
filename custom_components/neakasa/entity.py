"""Base entities and the helpers that add them, for boxes added later too."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from typing import TYPE_CHECKING, Any

from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity import Entity
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN, SIGNAL_NEW_LITTER_BOX
from .coordinator import NeakasaCoordinator

if TYPE_CHECKING:
    from . import NeakasaConfigEntry


# From HA 2026.10 a device names its parent by registry id (via_device_id);
# before, by identifier (via_device), which 2027.8 stops accepting.
_VIA_DEVICE_ID = "via_device_id" in DeviceInfo.__annotations__


def box_device_info(coordinator: NeakasaCoordinator) -> DeviceInfo:
    return DeviceInfo(
        identifiers={(DOMAIN, coordinator.deviceid)},
        name=coordinator.device_name,
        manufacturer="Neakasa",
        model=coordinator.device.get("productName"),
    )


class NeakasaEntity(CoordinatorEntity[NeakasaCoordinator]):
    """An entity of one litter box.

    Unique ids are ``<iotId>-<key>``, unchanged from earlier versions so that
    existing entities and their history are kept.
    """

    _attr_has_entity_name = True

    def __init__(self, coordinator: NeakasaCoordinator, key: str) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{coordinator.deviceid}-{key}"
        self._attr_device_info = box_device_info(coordinator)


def cat_device_id(coordinator: NeakasaCoordinator, cat_id: Any) -> str:
    return f"{coordinator.deviceid}-cat-{cat_id}"


class NeakasaCatEntity(CoordinatorEntity[NeakasaCoordinator]):
    """An entity of one cat, on its own device under its litter box.

    The cat's weight keeps the unique id ``<iotId>-cat-<catId>`` it had
    before cats had devices; the other cat entities add their key to it.
    """

    _attr_has_entity_name = True

    def __init__(self, coordinator: NeakasaCoordinator, cat_id: Any, key: str | None) -> None:
        super().__init__(coordinator)
        self.cat_id = cat_id
        base = cat_device_id(coordinator, cat_id)
        self._attr_unique_id = base if key is None else f"{base}-{key}"
        cat = coordinator.data.cat(cat_id) if coordinator.data else None
        self._cat_name = (cat or {}).get("name") or f"Cat {cat_id}"

    @property
    def device_info(self) -> DeviceInfo:
        """The cat's device, under its litter box's device."""
        info = DeviceInfo(
            identifiers={(DOMAIN, cat_device_id(self.coordinator, self.cat_id))},
            name=self._cat_name,
            manufacturer="Neakasa",
            model="Cat",
        )
        if not _VIA_DEVICE_ID:
            info["via_device"] = (DOMAIN, self.coordinator.deviceid)
            return info
        # The box's device may not be registered yet: platforms load in any order.
        box = dr.async_get(self.coordinator.hass).async_get_or_create(
            config_entry_id=self.coordinator.config_entry.entry_id, **box_device_info(self.coordinator)
        )
        info["via_device_id"] = box.id
        return info

    @property
    def cat(self) -> dict[str, Any] | None:
        return self.coordinator.data.cat(self.cat_id) if self.coordinator.data else None

    @property
    def available(self) -> bool:
        return super().available and self.cat is not None


def account_device_info(entry: NeakasaConfigEntry) -> DeviceInfo:
    """The device of the account itself: its cloud session."""
    return DeviceInfo(
        identifiers={(DOMAIN, f"account-{entry.entry_id}")},
        name="Neakasa account",
        manufacturer="Neakasa",
        model="Cloud account",
        entry_type=DeviceEntryType.SERVICE,
    )


@callback
def async_add_box_entities(
    hass: HomeAssistant,
    entry: NeakasaConfigEntry,
    async_add_entities: AddEntitiesCallback,
    factory: Callable[[NeakasaCoordinator], Iterable[Entity]],
) -> None:
    """Add a platform's entities for each litter box, including later ones."""

    @callback
    def add(coordinator: NeakasaCoordinator) -> None:
        async_add_entities(list(factory(coordinator)))

    for coordinator in entry.runtime_data.coordinators.values():
        add(coordinator)
    entry.async_on_unload(async_dispatcher_connect(hass, SIGNAL_NEW_LITTER_BOX.format(entry.entry_id), add))


@callback
def async_add_cat_entities(
    hass: HomeAssistant,
    entry: NeakasaConfigEntry,
    async_add_entities: AddEntitiesCallback,
    factory: Callable[[NeakasaCoordinator, Any], Iterable[Entity]],
) -> None:
    """Add a platform's entities for each cat, including cats added later."""

    @callback
    def track(coordinator: NeakasaCoordinator) -> None:
        known: set[str] = set()

        @callback
        def add_new_cats() -> None:
            if coordinator.data is None:
                return
            new = [cat for cat in coordinator.data.cats if str(cat["id"]) not in known]
            if not new:
                return
            known.update(str(cat["id"]) for cat in new)
            async_add_entities([entity for cat in new for entity in factory(coordinator, cat["id"])])

        add_new_cats()
        entry.async_on_unload(coordinator.async_add_listener(add_new_cats))

    for coordinator in entry.runtime_data.coordinators.values():
        track(coordinator)
    entry.async_on_unload(async_dispatcher_connect(hass, SIGNAL_NEW_LITTER_BOX.format(entry.entry_id), track))
