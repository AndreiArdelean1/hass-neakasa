from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass
from typing import Dict

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryNotReady
from homeassistant.helpers.device_registry import DeviceEntry
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .const import DOMAIN, _LOGGER
from .coordinator import NeakasaCoordinator
from .api import NeakasaAPI

PLATFORMS: list[Platform] = [Platform.SENSOR, Platform.BINARY_SENSOR, Platform.SWITCH, Platform.BUTTON]


@dataclass
class RuntimeData:
    """Class to hold your data."""

    coordinator: DataUpdateCoordinator
    cancel_update_listener: Callable


# Global shared API instances and locks, keyed by account (lower-cased username).
# The password is deliberately not part of the key so it is not copied around in memory.
_shared_apis: Dict[str, NeakasaAPI] = {}
_shared_locks: Dict[str, asyncio.Lock] = {}


def _account_key(username: str) -> str:
    return username.strip().lower()


def mask_username(username: str) -> str:
    """Return a masked form of the account name that is safe to write to logs."""
    name, sep, domain = username.partition("@")
    masked = (name[:1] + "***") if name else "***"
    return f"{masked}{sep}{domain}"


def _get_lock(key: str) -> asyncio.Lock:
    # Locks are never removed: deleting a lock that another coroutine holds or
    # waits on would let a second, concurrent login start with a new lock.
    lock = _shared_locks.get(key)
    if lock is None:
        lock = _shared_locks[key] = asyncio.Lock()
    return lock


async def get_shared_api(
    hass: HomeAssistant, username: str, password: str, force_reconnect: bool = False
) -> NeakasaAPI:
    """Get or create a shared API instance for the given account."""
    key = _account_key(username)
    masked = mask_username(username)

    # Use lock to prevent concurrent authentication attempts
    async with _get_lock(key):
        api = _shared_apis.get(key)
        if api is not None:
            if force_reconnect:
                _LOGGER.debug("Forcing reconnect of shared API instance for %s", masked)
                del _shared_apis[key]
            elif api.connected and getattr(api, "_iotToken", None):
                _LOGGER.debug("Reusing existing shared API instance for %s", masked)
                return api
            else:
                _LOGGER.debug("Clearing invalid API instance for %s", masked)
                del _shared_apis[key]

        # Create new API instance
        session = async_get_clientsession(hass)
        api = NeakasaAPI(session, hass.async_add_executor_job)

        try:
            _LOGGER.debug("Authenticating new shared API instance for %s", masked)
            await api.connect(username, password)
        except Exception as e:
            _LOGGER.error("Failed to authenticate shared API for %s: %s", masked, e)
            raise
        _shared_apis[key] = api
        _LOGGER.debug("Successfully authenticated shared API instance for %s", masked)
        return api


def clear_shared_api(username: str) -> None:
    """Drop the shared API instance for the given account (the lock is kept)."""
    _shared_apis.pop(_account_key(username), None)


async def force_reconnect_api(hass: HomeAssistant, username: str, password: str) -> NeakasaAPI:
    """Force reconnection of the API for the given account."""
    return await get_shared_api(hass, username, password, force_reconnect=True)


async def async_setup_entry(hass: HomeAssistant, config_entry: ConfigEntry) -> bool:
    """Set up Example Integration from a config entry."""

    hass.data.setdefault(DOMAIN, {})

    # Initialise the coordinator that manages data updates from your api.
    # This is defined in coordinator.py
    coordinator = NeakasaCoordinator(hass, config_entry)

    # Perform an initial data load from api.
    # async_config_entry_first_refresh() is special in that it does not log errors if it fails
    await coordinator.async_config_entry_first_refresh()

    # Test to see if api initialised correctly, else raise ConfigNotReady to make HA retry setup
    # The API connection is now handled by the shared API manager
    # We'll let the coordinator handle any connection issues during data updates

    # Initialise a listener for config flow options changes.
    # See config_flow for defining an options setting that shows up as configure on the integration.
    cancel_update_listener = config_entry.add_update_listener(_async_update_listener)

    # Add the coordinator and update listener to hass data to make
    hass.data[DOMAIN][config_entry.entry_id] = RuntimeData(
        coordinator, cancel_update_listener
    )

    # Setup platforms (based on the list of entity types in PLATFORMS defined above)
    # This calls the async_setup method in each of your entity type files.
    await hass.config_entries.async_forward_entry_setups(config_entry, PLATFORMS);

    # Return true to denote a successful setup.
    return True


async def _async_update_listener(hass: HomeAssistant, config_entry):
    """Handle config options update."""
    # Reload the integration when the options change.
    await hass.config_entries.async_reload(config_entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, config_entry: ConfigEntry) -> bool:
    """Unload a config entry."""
    # This is called when you remove your integration or shutdown HA.
    # If you have created any custom services, they need to be removed here too.

    # Remove the config options update listener
    hass.data[DOMAIN][config_entry.entry_id].cancel_update_listener()

    # Unload platforms
    unload_ok = await hass.config_entries.async_unload_platforms(
        config_entry, PLATFORMS
    )

    # Remove the config entry from the hass data object.
    if unload_ok:
        # Get coordinator info before removing the entry
        coordinator = hass.data[DOMAIN][config_entry.entry_id].coordinator
        username = coordinator.username

        # Remove the entry from hass data
        hass.data[DOMAIN].pop(config_entry.entry_id)

        # Only clear the shared API if no other device uses the same account
        other_devices_using_account = any(
            _account_key(runtime_data.coordinator.username) == _account_key(username)
            for runtime_data in hass.data[DOMAIN].values()
        )
        if not other_devices_using_account:
            clear_shared_api(username)

    # Return that unloading was successful.
    return unload_ok
