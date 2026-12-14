"""Data update coordinator for one Neakasa litter box."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any, TypeVar

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, HomeAssistantError
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .account import NeakasaAccount
from .api import APIAuthError, APIConnectionError, APIInvalidCredentials, APISessionExpired, NeakasaAPI
from .const import _LOGGER, CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL, DOMAIN
from .value_cacher import ValueCacher

T = TypeVar("T")

# When the cloud fails, keep showing the last good device data for this long
# before the entities become unavailable.
PROPERTIES_GRACE_PERIOD = timedelta(minutes=5)
# How old a session must be before a records failure triggers a new login.
RECORDS_RELOGIN_AFTER = timedelta(hours=1)
# Rejected logins in a row before the user is asked to sign in again.
CREDENTIAL_REJECTIONS_BEFORE_REAUTH = 3


@dataclass
class NeakasaAPIData:
    """Parsed state of a litter box.

    A field is None when the device doesn't report that property; not every
    model or firmware has every feature. Entities of missing properties
    show as unavailable.
    """

    binFullWaitReset: bool | None
    cleanCfg: dict[str, Any] | None
    sandLevelState: int | None
    sandLevelPercent: int | None
    bucketStatus: int | None
    room_of_bin: int | None
    youngCatMode: bool | None
    childLockOnOff: bool | None
    autoBury: bool | None
    autoLevel: bool | None
    silentMode: bool | None
    wifiRssi: int | None
    autoForceInit: bool | None
    bIntrptRangeDet: bool | None
    stayTime: int
    lastUse: int | None
    cat_list: list[dict[str, Any]] = field(default_factory=list)
    record_list: list[dict[str, Any]] = field(default_factory=list)


# Properties the integration reads; logged when a device doesn't report some.
KNOWN_PROPERTIES = (
    "binFullWaitReset",
    "cleanCfg",
    "youngCatMode",
    "childLockOnOff",
    "autoBury",
    "autoLevel",
    "silentMode",
    "autoForceInit",
    "bIntrptRangeDet",
    "Sand",
    "NetWorkStatus",
    "bucketStatus",
    "room_of_bin",
    "catLeft",
)


def _last_use(properties: Any) -> int | None:
    """When a cat last left the box, in ms since the epoch, if reported."""
    cat_left = properties.get("catLeft") if isinstance(properties, dict) else None
    time = cat_left.get("time") if isinstance(cat_left, dict) else None
    return time if isinstance(time, int) and not isinstance(time, bool) else None


def parse_device_data(properties: dict[str, Any], records: dict[str, Any]) -> NeakasaAPIData:
    """Turn the cloud's property and record payloads into NeakasaAPIData.

    Missing or malformed properties become None. Raises ValueError only when
    the payload isn't a property map at all, or has none of the known ones.
    """
    if not isinstance(properties, dict) or not any(key in properties for key in KNOWN_PROPERTIES):
        raise ValueError("no known device properties")

    def value(key: str) -> Any:
        entry = properties.get(key)
        return entry.get("value") if isinstance(entry, dict) else None

    def flag(key: str) -> bool | None:
        raw = value(key)
        return None if raw is None else raw == 1

    def nested(key: str, subkey: str) -> Any:
        raw = value(key)
        return raw.get(subkey) if isinstance(raw, dict) else None

    clean_cfg = value("cleanCfg")
    cat_left = properties.get("catLeft") if isinstance(properties.get("catLeft"), dict) else {}
    return NeakasaAPIData(
        binFullWaitReset=flag("binFullWaitReset"),
        cleanCfg=dict(clean_cfg) if isinstance(clean_cfg, dict) else None,
        youngCatMode=flag("youngCatMode"),
        childLockOnOff=flag("childLockOnOff"),
        autoBury=flag("autoBury"),
        autoLevel=flag("autoLevel"),
        silentMode=flag("silentMode"),
        autoForceInit=flag("autoForceInit"),
        bIntrptRangeDet=flag("bIntrptRangeDet"),
        sandLevelPercent=nested("Sand", "percent"),
        sandLevelState=nested("Sand", "level"),
        wifiRssi=nested("NetWorkStatus", "WiFi_RSSI"),
        bucketStatus=value("bucketStatus"),
        room_of_bin=value("room_of_bin"),
        stayTime=(cat_left.get("value") if isinstance(cat_left.get("value"), dict) else {}).get("stayTime", 0),
        lastUse=_last_use(properties),
        cat_list=list(records.get("cat_list") or []),
        record_list=list(records.get("record_list") or []),
    )


class NeakasaCoordinator(DataUpdateCoordinator[NeakasaAPIData]):
    """Polls one litter box."""

    def __init__(
        self,
        hass: HomeAssistant,
        config_entry: ConfigEntry,
        account: NeakasaAccount,
        device: dict[str, Any],
    ) -> None:
        self.account = account
        self.deviceid: str = device["iotId"]
        self.device_name: str = device.get("deviceName") or self.deviceid
        self.device = device
        self.last_properties: dict[str, Any] | None = None
        self._last_use = None
        self._missing_properties: list[str] = []

        self._records_cache = ValueCacher(refresh_after=timedelta(minutes=30), discard_after=timedelta(hours=4))
        self._properties_cache = ValueCacher(refresh_after=timedelta(seconds=0), discard_after=PROPERTIES_GRACE_PERIOD)

        super().__init__(
            hass,
            _LOGGER,
            config_entry=config_entry,
            name=f"{DOMAIN} ({self.deviceid})",
            update_interval=timedelta(seconds=config_entry.options.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL)),
        )

    async def _with_api(self, call: Callable[[NeakasaAPI], Awaitable[T]]) -> T:
        """Run a cloud call, logging in again once if the session expired."""
        api = await self.account.async_get_api()
        try:
            return await call(api)
        except APIInvalidCredentials:
            raise
        except (APISessionExpired, APIAuthError):
            _LOGGER.debug("Session for %s expired, logging in again", self.device_name)
            api = await self.account.async_get_api(stale=api)
            return await call(api)

    async def _fetch_records(self) -> dict[str, Any]:
        """Fetch cat records; they come from a separate server with its own token.

        That token is renewed by logging in again, which also signs the
        mobile app out, so this happens at most once per RECORDS_RELOGIN_AFTER.
        """
        try:
            return await self._with_api(lambda api: api.getRecords(self.device_name))
        except APIInvalidCredentials:
            raise
        except (APIAuthError, APIConnectionError):
            if not self.account.logged_in_longer_than(RECORDS_RELOGIN_AFTER.total_seconds()):
                raise
            _LOGGER.debug("Records for %s failed, logging in again", self.device_name)
            api = await self.account.async_get_api(stale=self.account.current_api)
            return await api.getRecords(self.device_name)

    async def _async_update_data(self) -> NeakasaAPIData:
        try:
            properties = await self._properties_cache.get_or_update(
                lambda: self._with_api(lambda api: api.getDeviceProperties(self.deviceid)),
                reraise=(APIInvalidCredentials,),
            )
            last_use = _last_use(properties)
            if last_use != self._last_use:
                self._records_cache.mark_as_stale()
                self._last_use = last_use
            try:
                records = await self._records_cache.get_or_update(self._fetch_records, reraise=(APIInvalidCredentials,))
            except APIInvalidCredentials:
                raise
            except (APIAuthError, APIConnectionError) as err:
                # Only the cat sensors depend on records; keep the rest working.
                _LOGGER.debug("No cat records for %s: %s", self.device_name, err)
                records = {}
        except APIInvalidCredentials as err:
            if self.account.credential_rejections >= CREDENTIAL_REJECTIONS_BEFORE_REAUTH:
                raise ConfigEntryAuthFailed("The Neakasa cloud rejected the username or password") from err
            raise UpdateFailed(f"The Neakasa cloud rejected the login: {err}") from err
        except (APIAuthError, APIConnectionError) as err:
            raise UpdateFailed(f"Error talking to the Neakasa cloud: {err}") from err

        self.last_properties = properties
        try:
            data = parse_device_data(properties, records)
        except ValueError as err:
            _LOGGER.warning("Unexpected data from the Neakasa cloud for %s: %s", self.device_name, err)
            raise UpdateFailed("Unexpected data from the Neakasa cloud") from err

        # catLeft is absent until the first visit, which isn't a missing feature.
        missing = sorted(key for key in KNOWN_PROPERTIES if key not in properties and key != "catLeft")
        if missing != self._missing_properties:
            self._missing_properties = missing
            if missing:
                _LOGGER.info(
                    "%s doesn't report %s; the matching entities are unavailable",
                    self.device_name,
                    ", ".join(missing),
                )
        return data

    async def async_set_property(self, key: str, value: Any) -> None:
        """Write a device property, then update the local state."""
        try:
            await self._with_api(lambda api: api.setDeviceProperties(self.deviceid, {key: value}))
        except (APIAuthError, APIConnectionError) as err:
            raise HomeAssistantError(f"Could not change {key} on {self.device_name}: {err}") from err
        setattr(self.data, key, value)
        self.async_set_updated_data(self.data)

    async def async_invoke_service(self, service: str) -> None:
        """Start a cleaning or leveling cycle."""
        calls = {
            "clean": lambda api: api.cleanNow(self.deviceid),
            "level": lambda api: api.sandLeveling(self.deviceid),
        }
        if service not in calls:
            raise ValueError(f"Unknown Neakasa service {service}")
        try:
            await self._with_api(calls[service])
        except (APIAuthError, APIConnectionError) as err:
            raise HomeAssistantError(f"Could not start {service} on {self.device_name}: {err}") from err
