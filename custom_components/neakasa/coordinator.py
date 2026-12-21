"""Data update coordinator for one Neakasa litter box."""

from __future__ import annotations

import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, TypeVar

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed, HomeAssistantError
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .account import NeakasaAccount
from .api import (
    APIAccountSessionExpired,
    APIAuthError,
    APIConnectionError,
    APIInvalidCredentials,
    APISessionExpired,
    NeakasaAPI,
    bind_status,
)
from .cache import TimedCache
from .const import (
    _LOGGER,
    CONF_HISTORY_DAYS,
    CONF_SCAN_INTERVAL,
    DEFAULT_HISTORY_DAYS,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
)
from .storage import NeakasaStore

T = TypeVar("T")

# When the cloud fails, keep showing the last good device data for this long
# before the entities become unavailable.
PROPERTIES_GRACE_PERIOD = timedelta(minutes=5)
# How old a session must be before a records failure triggers a new login.
RECORDS_RELOGIN_AFTER = timedelta(hours=1)
# Rejected logins in a row before the user is asked to sign in again.
CREDENTIAL_REJECTIONS_BEFORE_REAUTH = 3

# Record types of the activity history.
RECORD_CAT_VISIT = 1
RECORD_CLEANING = 2
RECORD_LEVELING = 3
# Event type of each record type, as the activity event entity fires them.
ACTIVITY_EVENTS = {
    RECORD_CAT_VISIT: "cat_visit",
    RECORD_CLEANING: "cleaning_completed",
    RECORD_LEVELING: "leveling_completed",
}
# Activity waiting for the event entity is capped, in case it never comes.
MAX_PENDING_ACTIVITY = 50
# The cloud can add a record a while after the visit or cycle ends. Until a
# new one shows up, the history is read again every RECORDS_RECHECK_EVERY,
# for at most RECORDS_RECHECK_FOR.
RECORDS_RECHECK_FOR = timedelta(minutes=10)
RECORDS_RECHECK_EVERY = timedelta(minutes=2)

BUCKET_IDLE = 0


def _int(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


@dataclass
class NeakasaAPIData:
    """Parsed state of a litter box.

    A field is None when the device doesn't report that property: some
    firmware leaves properties out until they change. Sensors of missing
    properties show as unavailable, settings as unknown.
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
    needClean: bool | None = None
    litterAdded: datetime | None = None
    cat_list: list[dict[str, Any]] = field(default_factory=list)
    record_list: list[dict[str, Any]] = field(default_factory=list)
    # Cat profiles (with photo and profile weight); None if they couldn't be read.
    cat_profiles: list[dict[str, Any]] | None = None

    @property
    def cats(self) -> list[dict[str, Any]]:
        """The cats of the box, from their profiles if those could be read."""
        cats = self.cat_profiles if self.cat_profiles is not None else self.cat_list
        return [cat for cat in cats if isinstance(cat, dict) and cat.get("id") is not None]

    def cat(self, cat_id: Any) -> dict[str, Any] | None:
        return next((cat for cat in self.cats if str(cat["id"]) == str(cat_id)), None)

    def records_of_type(self, record_type: int) -> list[dict[str, Any]]:
        def is_type(record: dict[str, Any]) -> bool:
            if "type" in record:
                return record["type"] == record_type
            # Records without a type: a cat visit carries a cat.
            return (record_type == RECORD_CAT_VISIT) == bool(record.get("cat_id"))

        return [record for record in self.record_list if isinstance(record, dict) and is_type(record)]

    def cat_visits(self, cat_id: Any) -> list[dict[str, Any]]:
        return [
            record
            for record in self.records_of_type(RECORD_CAT_VISIT)
            if str(record.get("cat_id")) == str(cat_id) and _int(record.get("end_time")) is not None
        ]

    @property
    def last_cleaning_end(self) -> int | None:
        """When the last recorded cleaning ended, in seconds since the epoch."""
        ends = [_int(record.get("end_time")) for record in self.records_of_type(RECORD_CLEANING)]
        return max((end for end in ends if end is not None), default=None)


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
    return _int(cat_left.get("time")) if isinstance(cat_left, dict) else None


def _bucket_status(properties: Any) -> Any:
    entry = properties.get("bucketStatus") if isinstance(properties, dict) else None
    return entry.get("value") if isinstance(entry, dict) else None


def _records_mark(records: dict[str, Any]) -> frozenset[tuple[Any, Any]]:
    """The records a history holds, to tell whether a new one came in."""
    record_list = records.get("record_list")
    if not isinstance(record_list, list):
        return frozenset()
    return frozenset((r.get("type"), r.get("record_id")) for r in record_list if isinstance(r, dict))


def _litter_added(properties: dict[str, Any]) -> datetime | None:
    """When litter was last added.

    The box reports it as local time ("2026-11-20 09:38:56"), read here in
    Home Assistant's time zone. The time the property was reported is the
    fallback.
    """
    entry = properties.get("latestAddSandTime")
    if not isinstance(entry, dict):
        return None
    value = entry.get("value")
    if isinstance(value, str) and value.strip():
        try:
            parsed = dt_util.parse_datetime(value.strip().replace(" ", "T", 1))
        except ValueError:
            parsed = None  # A date that doesn't exist, such as month 13.
        if parsed is not None:
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=dt_util.get_default_time_zone())
            return dt_util.as_utc(parsed)
    reported = _int(entry.get("time"))
    return dt_util.utc_from_timestamp(reported / 1000) if reported else None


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
    need_clean = nested("catLeft", "needClean")
    stay_time = nested("catLeft", "stayTime")
    profiles = records.get("cat_profiles")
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
        stayTime=stay_time if stay_time is not None else 0,
        lastUse=_last_use(properties),
        needClean=None if need_clean is None else need_clean == 1,
        litterAdded=_litter_added(properties),
        cat_list=list(records.get("cat_list") or []),
        record_list=list(records.get("record_list") or []),
        cat_profiles=list(profiles) if isinstance(profiles, list) else None,
    )


class NeakasaCoordinator(DataUpdateCoordinator[NeakasaAPIData]):
    """Polls one litter box, and takes the changes it pushes."""

    def __init__(
        self,
        hass: HomeAssistant,
        config_entry: ConfigEntry,
        account: NeakasaAccount,
        device: dict[str, Any],
        store: NeakasaStore | None = None,
    ) -> None:
        self.account = account
        self.deviceid: str = device["iotId"]
        self.device_name: str = device.get("deviceName") or self.deviceid
        self.device = device
        self.bind_status = bind_status(device)
        self.history_days: int = config_entry.options.get(CONF_HISTORY_DAYS, DEFAULT_HISTORY_DAYS)
        self.last_properties: dict[str, Any] | None = None
        self._records: dict[str, Any] = {}
        # While news is expected in the history: until when (monotonic), the
        # records it held when the news came, and when it was last read.
        self._recheck_until: float | None = None
        self._recheck_mark: frozenset[tuple[Any, Any]] = frozenset()
        self._rechecked_at = 0.0
        self._last_use: int | None = None
        self._bucket_status: Any = None
        self._missing_properties: list[str] = []
        self._store = store
        self._pending_activity: list[dict[str, Any]] = []
        self._activity_listeners: list[Callable[[list[dict[str, Any]]], None]] = []

        self._records_cache = TimedCache(fresh_for=timedelta(minutes=30), usable_for=timedelta(hours=4))
        self._properties_cache = TimedCache(fresh_for=timedelta(0), usable_for=PROPERTIES_GRACE_PERIOD)

        super().__init__(
            hass,
            _LOGGER,
            config_entry=config_entry,
            name=f"{DOMAIN} ({self.deviceid})",
            update_interval=timedelta(seconds=config_entry.options.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL)),
        )

    async def _with_api(self, call: Callable[[NeakasaAPI], Awaitable[T]]) -> T:
        """Run a cloud call, renewing the session once if it expired."""
        api = await self.account.async_get_api()
        try:
            return await call(api)
        except APIInvalidCredentials:
            raise
        except (APISessionExpired, APIAuthError):
            _LOGGER.debug("Session for %s expired, renewing it", self.device_name)
            api = await self.account.async_get_api(stale=api)
            return await call(api)

    async def _with_account_session(
        self, call: Callable[[NeakasaAPI], Awaitable[T]], *, sign_in_on_any_error: bool = False
    ) -> T:
        """Run a call to the account server (records, cats).

        Its session token is renewed only by signing in again, which also
        signs the Neakasa app out, so that happens at most once per
        RECORDS_RELOGIN_AFTER, and only when the server refused the session.
        ``sign_in_on_any_error`` also signs in for other errors (for the
        history, as before, in case the server words a refusal differently).
        """
        api = await self.account.async_get_api()
        try:
            result = await call(api)
        except APIInvalidCredentials:
            raise
        except (APIAuthError, APIConnectionError) as err:
            refused = isinstance(err, APIAccountSessionExpired)
            if refused:
                self.account.report_refused()
            # A saved session the server refuses is replaced at once: it
            # ended while Home Assistant was stopped. Otherwise at most once
            # per RECORDS_RELOGIN_AFTER, as signing in signs the app out.
            retake = refused and self.account.session_unconfirmed
            if not (refused or sign_in_on_any_error):
                raise
            if not retake and not self.account.logged_in_longer_than(RECORDS_RELOGIN_AFTER.total_seconds()):
                raise
            _LOGGER.debug("Account server call for %s failed, logging in again", self.device_name)
            api = await self.account.async_get_api(stale=api, renew=False)
            result = await call(api)
        self.account.report_accepted()
        return result

    async def _fetch_records(self) -> dict[str, Any]:
        """The activity history and the cat profiles."""
        records = await self._with_account_session(
            lambda api: api.get_records(self.device_name, self.bind_status, self.history_days),
            sign_in_on_any_error=True,
        )
        try:
            profiles = await self._with_account_session(lambda api: api.get_cats(self.device_name, self.bind_status))
        except APIInvalidCredentials:
            raise
        except (APIAuthError, APIConnectionError) as err:
            _LOGGER.debug("No cat profiles for %s: %s", self.device_name, err)
            profiles = None
        return {**records, "cat_profiles": profiles}

    @callback
    def _note_changes(self, properties: dict[str, Any]) -> bool:
        """Remember the visit and status; True if the history has news.

        A new visit, or a cycle that just ended, adds a record to the
        history, so it is read again instead of waiting for the cache.
        """
        news = False
        last_use = _last_use(properties)
        if last_use != self._last_use:
            news = self._last_use is not None or last_use is not None
            self._last_use = last_use
        status = _bucket_status(properties)
        if status != self._bucket_status:
            if status == BUCKET_IDLE and self._bucket_status not in (None, BUCKET_IDLE):
                news = True
            self._bucket_status = status
        if news:
            self._records_cache.invalidate()
            if self._recheck_until is None:
                self._recheck_mark = _records_mark(self._records)
            self._recheck_until = time.monotonic() + RECORDS_RECHECK_FOR.total_seconds()
            self._rechecked_at = time.monotonic()
        return news

    @callback
    def _recheck_records(self) -> None:
        """Read the history again if news is expected and hasn't shown up."""
        if self._recheck_until is None:
            return
        now = time.monotonic()
        if now >= self._recheck_until:
            self._recheck_until = None
        elif now - self._rechecked_at >= RECORDS_RECHECK_EVERY.total_seconds():
            self._rechecked_at = now
            self._records_cache.invalidate()

    @callback
    def _records_read(self, records: dict[str, Any]) -> None:
        """Stop re-reading the history once it holds a new record."""
        if self._recheck_until is not None and "record_list" in records:
            if _records_mark(records) - self._recheck_mark:
                self._recheck_until = None

    async def _async_update_data(self) -> NeakasaAPIData:
        try:
            properties = await self._properties_cache.get(
                lambda: self._with_api(lambda api: api.get_device_properties(self.deviceid)),
                reraise=(APIInvalidCredentials,),
            )
            self._note_changes(properties)
            self._recheck_records()
            try:
                records = await self._records_cache.get(self._fetch_records, reraise=(APIInvalidCredentials,))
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

        try:
            data = parse_device_data(properties, records)
        except ValueError as err:
            _LOGGER.warning("Unexpected data from the Neakasa cloud for %s: %s", self.device_name, err)
            raise UpdateFailed("Unexpected data from the Neakasa cloud") from err
        self.last_properties = properties
        if records is not self._records:
            self._records = records
            self._records_read(records)
            if "record_list" in records:
                self._collect_activity(data.record_list)

        # catLeft is absent until the first visit, which isn't a missing feature.
        missing = sorted(key for key in KNOWN_PROPERTIES if key not in properties and key != "catLeft")
        if missing != self._missing_properties:
            self._missing_properties = missing
            if missing:
                _LOGGER.info(
                    "%s doesn't report %s; these show no value until the box reports them",
                    self.device_name,
                    ", ".join(missing),
                )
        return data

    # ------------------------------------------------------------------
    # Live updates
    # ------------------------------------------------------------------

    @callback
    def async_apply_push(self, items: dict[str, Any]) -> None:
        """Take properties the box pushed: ``{name: {"time": ..., "value": ...}}``."""
        if self.last_properties is None or self.data is None:
            return
        changed = {key: item for key, item in items.items() if isinstance(item, dict) and "value" in item}
        if not changed:
            return
        properties = {**self.last_properties, **changed}
        try:
            data = parse_device_data(properties, self._records)
        except ValueError:
            return
        self.last_properties = properties
        _LOGGER.debug("%s pushed %s", self.device_name, ", ".join(sorted(changed)))
        if self._note_changes(properties):
            self.hass.async_create_task(self.async_request_refresh(), eager_start=False)
        # Not async_set_updated_data: that also restarts the poll timer, and
        # pushes coming more often than the poll would stop the polling.
        self.data = data
        self.async_update_listeners()

    # ------------------------------------------------------------------
    # Activity events
    # ------------------------------------------------------------------

    @callback
    def _collect_activity(self, record_list: list[dict[str, Any]]) -> None:
        """Queue the finished records not reported yet, oldest first.

        Each record type is numbered from its own sequence, so the newest
        reported id is kept per type. A box seen for the first time only
        remembers where the history ends: past activity isn't news.
        """
        if self._store is None:
            return
        now = time.time()
        finished = []
        for record in record_list:
            if not isinstance(record, dict) or record.get("type") not in ACTIVITY_EVENTS:
                continue
            start, end = _int(record.get("start_time")), _int(record.get("end_time"))
            record_id = _int(record.get("record_id"))
            if record_id is None or start is None or end is None or not start <= end <= now + 60:
                continue
            finished.append(record)

        cursors = self._store.activity_cursors(self.deviceid)
        first_time = cursors is None
        cursors = cursors or {}
        new = []
        for record in sorted(finished, key=lambda r: r["record_id"]):
            record_type = str(record["type"])
            if record["record_id"] > cursors.get(record_type, 0):
                cursors[record_type] = record["record_id"]
                new.append(record)
        if first_time or new:
            self._store.save_activity_cursors(self.deviceid, cursors)
        if first_time or not new:
            return
        self._pending_activity = [*self._pending_activity, *sorted(new, key=lambda r: r["end_time"])][
            -MAX_PENDING_ACTIVITY:
        ]
        self._deliver_activity()

    @callback
    def _deliver_activity(self) -> None:
        if not self._activity_listeners or not self._pending_activity:
            return
        pending, self._pending_activity = self._pending_activity, []
        for listener in list(self._activity_listeners):
            listener(pending)

    @callback
    def async_add_activity_listener(self, listener: Callable[[list[dict[str, Any]]], None]) -> CALLBACK_TYPE:
        """Call ``listener`` with each batch of new activity records."""
        self._activity_listeners.append(listener)
        self._deliver_activity()
        return lambda: self._activity_listeners.remove(listener)

    # ------------------------------------------------------------------
    # Commands
    # ------------------------------------------------------------------

    async def async_set_property(self, key: str, value: Any) -> None:
        """Write a device property, then update the local state."""
        try:
            await self._with_api(lambda api: api.set_device_properties(self.deviceid, {key: value}))
        except (APIAuthError, APIConnectionError) as err:
            raise HomeAssistantError(f"Could not change {key} on {self.device_name}: {err}") from err
        setattr(self.data, key, value)
        self.async_set_updated_data(self.data)

    async def async_invoke_service(self, service: str) -> None:
        """Start or stop a cleaning or leveling cycle."""
        calls = {
            "clean": lambda api: api.clean_now(self.deviceid),
            "level": lambda api: api.level_litter(self.deviceid),
            "stop_cleaning": lambda api: api.stop_cleaning(self.deviceid),
            "stop_leveling": lambda api: api.stop_leveling(self.deviceid),
        }
        if service not in calls:
            raise ValueError(f"Unknown Neakasa service {service}")
        try:
            await self._with_api(calls[service])
        except (APIAuthError, APIConnectionError) as err:
            raise HomeAssistantError(f"Could not run {service} on {self.device_name}: {err}") from err
        await self.async_request_refresh()

    async def async_calibrate_litter(self, percent: int) -> None:
        """Tell the box how full the litter is now."""
        try:
            await self._with_api(lambda api: api.calibrate_litter(self.deviceid, percent))
        except (APIAuthError, APIConnectionError) as err:
            raise HomeAssistantError(f"Could not calibrate the litter of {self.device_name}: {err}") from err
        await self.async_request_refresh()

    async def async_set_cat_weight(self, cat_id: Any, weight: float, unit: str) -> None:
        """Save a weight to a cat's profile."""
        offset = dt_util.now().utcoffset()
        zone = int(offset.total_seconds()) if offset else 0
        try:
            await self._with_account_session(
                lambda api: api.set_cat_weight(self.device_name, self.bind_status, int(cat_id), weight, unit, zone)
            )
        except (APIAuthError, APIConnectionError, ValueError) as err:
            raise HomeAssistantError(f"Could not save the weight of the cat: {err}") from err
        self._records_cache.invalidate()
        await self.async_request_refresh()

    @callback
    def async_reload_history(self) -> None:
        """Read the history and properties again at the next refresh."""
        self._records_cache.invalidate()
        self._properties_cache.invalidate()
