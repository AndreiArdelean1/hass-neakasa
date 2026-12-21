"""The Neakasa integration: one config entry per account, one device per litter box."""

from __future__ import annotations

import asyncio
import inspect
from dataclasses import dataclass, field
from datetime import datetime

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME, Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.helpers.typing import ConfigType

from .account import NeakasaAccount, account_unique_id
from .api import APIAuthError, APIConnectionError, APIInvalidCredentials
from .const import (
    _LOGGER,
    CONF_LIVE_UPDATES,
    DEFAULT_LIVE_UPDATES,
    DISCOVERY_INTERVAL,
    DOMAIN,
    SIGNAL_NEW_LITTER_BOX,
)
from .coordinator import NeakasaCoordinator
from .push import NeakasaPush
from .services import async_setup_services
from .storage import NeakasaStore

PLATFORMS: list[Platform] = [
    Platform.BINARY_SENSOR,
    Platform.BUTTON,
    Platform.EVENT,
    Platform.IMAGE,
    Platform.NUMBER,
    Platform.SENSOR,
    Platform.SWITCH,
]

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)


@dataclass
class NeakasaRuntimeData:
    """Runtime data of a config entry."""

    account: NeakasaAccount
    coordinators: dict[str, NeakasaCoordinator]
    store: NeakasaStore | None = None
    push: NeakasaPush | None = None
    # iotIds the account listed at the last look; others can be deleted.
    listed: set[str] = field(default_factory=set)


type NeakasaConfigEntry = ConfigEntry[NeakasaRuntimeData]


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Register the integration's actions."""
    async_setup_services(hass)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: NeakasaConfigEntry) -> bool:
    """Set up all litter boxes of a Neakasa account."""
    store = NeakasaStore(hass, entry.entry_id)
    await store.async_load()
    account = NeakasaAccount(hass, entry.data[CONF_USERNAME], entry.data[CONF_PASSWORD], store)
    try:
        devices = await account.async_get_litter_boxes()
    except APIInvalidCredentials as err:
        raise ConfigEntryAuthFailed("The Neakasa cloud rejected the username or password") from err
    except (APIAuthError, APIConnectionError) as err:
        raise ConfigEntryNotReady(f"Could not reach the Neakasa cloud: {type(err).__name__}") from err

    coordinators = {device["iotId"]: NeakasaCoordinator(hass, entry, account, device, store) for device in devices}
    # Refresh each litter box on its own: one that is offline must not keep
    # the others from loading. Its entities start unavailable and recover on
    # a later poll. Setup only fails if none could be refreshed.
    results = await asyncio.gather(
        *(coordinator.async_config_entry_first_refresh() for coordinator in coordinators.values()),
        return_exceptions=True,
    )
    for result in results:
        if isinstance(result, ConfigEntryAuthFailed):
            raise result
        if isinstance(result, BaseException) and not isinstance(result, ConfigEntryNotReady):
            raise result
    if results and all(isinstance(result, ConfigEntryNotReady) for result in results):
        raise results[0]

    runtime = NeakasaRuntimeData(account, coordinators, store, listed=set(coordinators))
    entry.runtime_data = runtime
    entry.async_on_unload(entry.add_update_listener(_async_update_listener))
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    async def discover(_now: datetime | None = None) -> None:
        await async_discover_litter_boxes(hass, entry)

    entry.async_on_unload(async_track_time_interval(hass, discover, DISCOVERY_INTERVAL))

    if entry.options.get(CONF_LIVE_UPDATES, DEFAULT_LIVE_UPDATES):
        runtime.push = NeakasaPush(hass, entry, account, lambda: list(runtime.coordinators.values()))
        runtime.push.async_start()
        entry.async_on_unload(runtime.push.async_stop)
    return True


async def async_discover_litter_boxes(hass: HomeAssistant, entry: NeakasaConfigEntry) -> None:
    """Add the litter boxes added to the account since the last look."""
    runtime = entry.runtime_data
    try:
        devices = await runtime.account.async_get_litter_boxes()
    except (APIAuthError, APIConnectionError) as err:
        _LOGGER.debug("Could not look for new litter boxes: %s", type(err).__name__)
        return
    runtime.listed = {device["iotId"] for device in devices}
    for device in devices:
        if device["iotId"] in runtime.coordinators:
            continue
        coordinator = NeakasaCoordinator(hass, entry, runtime.account, device, runtime.store)
        await coordinator.async_refresh()
        if not coordinator.last_update_success:
            # Tried again at the next look.
            continue
        if device["iotId"] in runtime.coordinators or entry.runtime_data is not runtime:
            continue
        runtime.coordinators[device["iotId"]] = coordinator
        _LOGGER.info("Found a new litter box, %s", coordinator.device_name)
        async_dispatcher_send(hass, SIGNAL_NEW_LITTER_BOX.format(entry.entry_id), coordinator)


async def _async_update_listener(hass: HomeAssistant, entry: NeakasaConfigEntry) -> None:
    """Reload when the options change."""
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: NeakasaConfigEntry) -> bool:
    """Unload a config entry."""
    unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unloaded and entry.runtime_data.store is not None:
        await entry.runtime_data.store.async_flush()
    return unloaded


async def async_remove_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Delete the saved session and activity of a removed entry."""
    await NeakasaStore(hass, entry.entry_id).async_remove()


async def async_remove_config_entry_device(
    hass: HomeAssistant, entry: NeakasaConfigEntry, device_entry: dr.DeviceEntry
) -> bool:
    """Allow removing a litter box or cat that is no longer on the account."""
    runtime = entry.runtime_data
    for domain, identifier in device_entry.identifiers:
        if domain != DOMAIN:
            continue
        if identifier.startswith("account-"):
            return False
        if identifier in runtime.listed:
            return False
        box, _, cat_id = identifier.partition("-cat-")
        coordinator = runtime.coordinators.get(box)
        if cat_id and coordinator is not None and coordinator.data is not None and coordinator.data.cat(cat_id):
            return False
    return True


# ----------------------------------------------------------------------
# Migration from version 1 (one entry per device) to 2 (one per account)
# ----------------------------------------------------------------------


def _is_v1_entry_of(entry: ConfigEntry, account_id: str) -> bool:
    return (
        entry.version == 1
        and CONF_USERNAME in entry.data
        and account_unique_id(entry.data[CONF_USERNAME]) == account_id
    )


@callback
def _move_registry_entries(hass: HomeAssistant, source: ConfigEntry, target: ConfigEntry) -> None:
    """Re-home the devices and entities of ``source`` under ``target``.

    Entity ids, unique ids and history are kept; only the owning entry changes.
    If ``source`` was disabled, its devices and entities stay disabled, now
    by the user, so they can be enabled one by one in the new entry.
    """
    source_disabled = source.disabled_by is not None

    entity_registry = er.async_get(hass)
    for entity in er.async_entries_for_config_entry(entity_registry, source.entry_id):
        changes: dict = {"config_entry_id": target.entry_id}
        if entity.disabled_by is er.RegistryEntryDisabler.CONFIG_ENTRY:
            changes["disabled_by"] = er.RegistryEntryDisabler.USER
        entity_registry.async_update_entity(entity.entity_id, **changes)

    device_registry = dr.async_get(hass)
    can_move = "new_config_entry_id" in inspect.signature(device_registry.async_update_device).parameters
    for device in dr.async_entries_for_config_entry(device_registry, source.entry_id):
        keep_disabled = source_disabled and device.disabled_by is not None
        if can_move:
            # HA 2026.10+: a device has one config entry and is moved in one call.
            changes = {"new_config_entry_id": target.entry_id}
            if keep_disabled:
                changes["disabled_by"] = dr.DeviceEntryDisabler.USER
            device_registry.async_update_device(device.id, **changes)
            continue
        # Older HA. Two calls: some versions lose the added entry when both
        # are given at once, and removing first would delete the device.
        device_registry.async_update_device(device.id, add_config_entry_id=target.entry_id)
        device_registry.async_update_device(device.id, remove_config_entry_id=source.entry_id)
        if keep_disabled:
            device_registry.async_update_device(device.id, disabled_by=dr.DeviceEntryDisabler.USER)


_MERGED_ENTRIES = f"{DOMAIN}_merged_entries"


@callback
def _schedule_removal(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Remove a merged entry once, even if both it and the account entry ask."""
    pending: set[str] = hass.data.setdefault(_MERGED_ENTRIES, set())
    if entry.entry_id in pending:
        return
    pending.add(entry.entry_id)
    hass.async_create_task(hass.config_entries.async_remove(entry.entry_id))


async def async_migrate_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Merge the per-device entries of an account into one entry per account.

    The first enabled entry of an account to migrate becomes the account entry
    and takes over the devices and entities of the account's other entries,
    which are then removed. Everything in this function before the first await runs
    without interruption, so two entries of one account never both become the
    account entry.
    """
    if entry.version > 2:
        return False
    if entry.version == 2:
        return True

    username = entry.data[CONF_USERNAME]
    account_id = account_unique_id(username)
    entries = hass.config_entries.async_entries(DOMAIN)

    primary = next(
        (other for other in entries if other.version == 2 and other.unique_id == account_id),
        None,
    )
    if primary is not None:
        # Another entry of this account already migrated: hand over and go.
        if entry.entry_id in hass.data.get(_MERGED_ENTRIES, set()):
            return False
        _LOGGER.info("Merging Neakasa entry %s into the account entry %s", entry.title, primary.title)
        _move_registry_entries(hass, entry, primary)
        _schedule_removal(hass, entry)
        # Not a failure: HA marks the entry as not migrated (it logs nothing)
        # and doesn't set it up; the scheduled removal then deletes it.
        return False

    # Disabled entries merge too, since the account entry sets up every
    # litter box; _move_registry_entries keeps their devices disabled.
    siblings = [other for other in entries if other is not entry and _is_v1_entry_of(other, account_id)]
    hass.config_entries.async_update_entry(
        entry,
        title=username,
        unique_id=account_id,
        data={CONF_USERNAME: username, CONF_PASSWORD: entry.data[CONF_PASSWORD]},
        version=2,
    )
    for sibling in siblings:
        _LOGGER.info("Merging Neakasa entry %s into the account entry %s", sibling.title, entry.title)
        _move_registry_entries(hass, sibling, entry)
        _schedule_removal(hass, sibling)
    return True
