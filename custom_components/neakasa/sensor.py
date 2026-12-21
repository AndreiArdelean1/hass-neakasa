"""Sensors of a Neakasa litter box."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import (
    PERCENTAGE,
    SIGNAL_STRENGTH_DECIBELS,
    EntityCategory,
    UnitOfMass,
    UnitOfTime,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.typing import StateType
from homeassistant.util import dt as dt_util

from . import NeakasaConfigEntry
from .account import SESSION_STATES, NeakasaAccount
from .const import _LOGGER
from .coordinator import NeakasaAPIData, NeakasaCoordinator
from .entity import (
    NeakasaCatEntity,
    NeakasaEntity,
    account_device_info,
    async_add_box_entities,
    async_add_cat_entities,
)

# Raw values reported by the device, mapped to the states shown in HA.
BUCKET_STATUS = {
    0: "idle",
    1: "cleaning",
    2: "cleaning",
    3: "leveling",
    4: "flipover",
    5: "cat_present",
    6: "paused",
    7: "side_bin_locking_panels_missing",
    9: "cleaning_interrupted",
}
SAND_STATE = {0: "insufficient", 1: "moderate", 2: "sufficient", 3: "overfilled"}
BIN_STATE = {0: "normal", 1: "full", 2: "missing"}


def _timestamp(milliseconds: int | None) -> datetime | None:
    if not milliseconds:
        return None
    return dt_util.utc_from_timestamp(milliseconds / 1000)


@dataclass(frozen=True, kw_only=True)
class NeakasaSensorEntityDescription(SensorEntityDescription):
    """Describes a sensor read from NeakasaAPIData."""

    value_fn: Callable[[NeakasaAPIData], StateType | datetime]


@dataclass(frozen=True, kw_only=True)
class NeakasaEnumSensorEntityDescription(SensorEntityDescription):
    """Describes a sensor that maps a raw device value to a named state."""

    raw_fn: Callable[[NeakasaAPIData], Any]
    states: dict[int, str]
    device_class: SensorDeviceClass = SensorDeviceClass.ENUM


SENSORS: tuple[NeakasaSensorEntityDescription, ...] = (
    NeakasaSensorEntityDescription(
        key="sand_percent",
        translation_key="sand_percent",
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda data: data.sandLevelPercent,
    ),
    NeakasaSensorEntityDescription(
        key="wifi_rssi",
        translation_key="wifi_rssi",
        device_class=SensorDeviceClass.SIGNAL_STRENGTH,
        native_unit_of_measurement=SIGNAL_STRENGTH_DECIBELS,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        value_fn=lambda data: data.wifiRssi,
    ),
    NeakasaSensorEntityDescription(
        key="stay_time",
        translation_key="stay_time",
        device_class=SensorDeviceClass.DURATION,
        native_unit_of_measurement=UnitOfTime.SECONDS,
        state_class=SensorStateClass.MEASUREMENT,
        entity_registry_enabled_default=False,
        value_fn=lambda data: data.stayTime,
    ),
    NeakasaSensorEntityDescription(
        key="last_usage",
        translation_key="last_usage",
        device_class=SensorDeviceClass.TIMESTAMP,
        value_fn=lambda data: _timestamp(data.lastUse),
    ),
    NeakasaSensorEntityDescription(
        key="litter_added",
        translation_key="litter_added",
        device_class=SensorDeviceClass.TIMESTAMP,
        value_fn=lambda data: data.litterAdded,
    ),
)

ENUM_SENSORS: tuple[NeakasaEnumSensorEntityDescription, ...] = (
    NeakasaEnumSensorEntityDescription(
        key="current_status",
        translation_key="current_status",
        states=BUCKET_STATUS,
        options=sorted(set(BUCKET_STATUS.values())),
        raw_fn=lambda data: data.bucketStatus,
    ),
    NeakasaEnumSensorEntityDescription(
        key="sand_state",
        translation_key="sand_state",
        states=SAND_STATE,
        options=list(SAND_STATE.values()),
        raw_fn=lambda data: data.sandLevelState,
    ),
    NeakasaEnumSensorEntityDescription(
        key="bin_state",
        translation_key="bin_state",
        states=BIN_STATE,
        options=list(BIN_STATE.values()),
        raw_fn=lambda data: data.room_of_bin,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: NeakasaConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the sensors of the account, its litter boxes and their cats."""
    async_add_entities([NeakasaSessionSensor(entry)])

    def box_sensors(coordinator: NeakasaCoordinator) -> list[SensorEntity]:
        entities: list[SensorEntity] = [NeakasaSensor(coordinator, description) for description in SENSORS]
        entities += [NeakasaEnumSensor(coordinator, description) for description in ENUM_SENSORS]
        return entities

    def cat_sensors(coordinator: NeakasaCoordinator, cat_id: Any) -> list[SensorEntity]:
        return [
            NeakasaCatSensor(coordinator, cat_id),
            NeakasaCatLastVisitSensor(coordinator, cat_id),
            NeakasaCatVisitsTodaySensor(coordinator, cat_id),
            NeakasaCatTimeTodaySensor(coordinator, cat_id),
        ]

    async_add_box_entities(hass, entry, async_add_entities, box_sensors)
    async_add_cat_entities(hass, entry, async_add_entities, cat_sensors)


class NeakasaSensor(NeakasaEntity, SensorEntity):
    """A sensor read straight from the device data."""

    entity_description: NeakasaSensorEntityDescription

    def __init__(self, coordinator: NeakasaCoordinator, description: NeakasaSensorEntityDescription) -> None:
        super().__init__(coordinator, description.key)
        self.entity_description = description

    @property
    def available(self) -> bool:
        """Unavailable when the device doesn't report this property.

        "Last usage" stays available: no timestamp just means no visit yet.
        """
        if not super().available:
            return False
        return self.entity_description.key in ("last_usage", "litter_added") or self.native_value is not None

    @property
    def native_value(self) -> StateType | datetime:
        return self.entity_description.value_fn(self.coordinator.data)


class NeakasaEnumSensor(NeakasaEntity, SensorEntity):
    """A sensor with named states.

    A raw value the integration does not know yet shows as unknown, with
    the raw number in the ``raw_value`` attribute so it can be reported.
    """

    entity_description: NeakasaEnumSensorEntityDescription

    def __init__(self, coordinator: NeakasaCoordinator, description: NeakasaEnumSensorEntityDescription) -> None:
        super().__init__(coordinator, description.key)
        self.entity_description = description
        self._reported_unknown: set[Any] = set()

    @property
    def _raw(self) -> Any:
        return self.entity_description.raw_fn(self.coordinator.data)

    @property
    def available(self) -> bool:
        """Unavailable when the device doesn't report this property."""
        return super().available and self._raw is not None

    @property
    def native_value(self) -> str | None:
        raw = self._raw
        if raw is None:
            return None
        state = self.entity_description.states.get(raw) if isinstance(raw, int) else None
        if state is None and raw not in self._reported_unknown:
            self._reported_unknown.add(raw)
            _LOGGER.warning(
                "Unknown %s value %s from %s; please report it at "
                "https://github.com/AndreiArdelean1/hass-neakasa/issues",
                self.entity_description.key,
                raw,
                self.coordinator.device_name,
            )
        return state

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {"raw_value": self._raw}


def _today_visits(coordinator: NeakasaCoordinator, cat_id: Any) -> list[dict[str, Any]]:
    midnight = dt_util.start_of_local_day().timestamp()
    return [record for record in coordinator.data.cat_visits(cat_id) if record["end_time"] >= midnight]


class NeakasaCatSensor(NeakasaCatEntity, SensorEntity):
    """The weight of one cat at its most recent visit in the history."""

    _attr_translation_key = "cat_weight"
    _attr_device_class = SensorDeviceClass.WEIGHT
    _attr_native_unit_of_measurement = UnitOfMass.KILOGRAMS
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(self, coordinator: NeakasaCoordinator, cat_id: Any) -> None:
        super().__init__(coordinator, cat_id, None)

    @property
    def _last_record(self) -> dict[str, Any] | None:
        records = self.coordinator.data.cat_visits(self.cat_id)
        if not records:
            return None
        return max(records, key=lambda record: record["end_time"])

    @property
    def native_value(self) -> float | None:
        record = self._last_record
        return None if record is None else record.get("weight")

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        record = self._last_record
        if record is None or not isinstance(record.get("start_time"), int):
            return {}
        return {
            "start_time": dt_util.utc_from_timestamp(record["start_time"]),
            "end_time": dt_util.utc_from_timestamp(record["end_time"]),
        }


class NeakasaCatLastVisitSensor(NeakasaCatEntity, SensorEntity):
    """When the cat last left the box, within the history."""

    _attr_translation_key = "cat_last_visit"
    _attr_device_class = SensorDeviceClass.TIMESTAMP

    def __init__(self, coordinator: NeakasaCoordinator, cat_id: Any) -> None:
        super().__init__(coordinator, cat_id, "last_visit")

    @property
    def native_value(self) -> datetime | None:
        ends = [record["end_time"] for record in self.coordinator.data.cat_visits(self.cat_id)]
        return dt_util.utc_from_timestamp(max(ends)) if ends else None


class NeakasaCatVisitsTodaySensor(NeakasaCatEntity, SensorEntity):
    """How many times the cat used the box since midnight."""

    _attr_translation_key = "cat_visits_today"
    _attr_state_class = SensorStateClass.TOTAL

    def __init__(self, coordinator: NeakasaCoordinator, cat_id: Any) -> None:
        super().__init__(coordinator, cat_id, "visits_today")

    @property
    def last_reset(self) -> datetime:
        return dt_util.start_of_local_day()

    @property
    def native_value(self) -> int:
        return len(_today_visits(self.coordinator, self.cat_id))


class NeakasaCatTimeTodaySensor(NeakasaCatEntity, SensorEntity):
    """How long the cat spent in the box since midnight."""

    _attr_translation_key = "cat_time_today"
    _attr_device_class = SensorDeviceClass.DURATION
    _attr_state_class = SensorStateClass.TOTAL
    _attr_native_unit_of_measurement = UnitOfTime.MINUTES
    _attr_suggested_display_precision = 1

    def __init__(self, coordinator: NeakasaCoordinator, cat_id: Any) -> None:
        super().__init__(coordinator, cat_id, "time_today")

    @property
    def last_reset(self) -> datetime:
        return dt_util.start_of_local_day()

    @property
    def native_value(self) -> float:
        seconds = sum(
            max(0, record["end_time"] - record["start_time"])
            for record in _today_visits(self.coordinator, self.cat_id)
            if isinstance(record.get("start_time"), int)
        )
        return round(seconds / 60, 2)


class NeakasaSessionSensor(SensorEntity):
    """Who holds the account's cloud session, as far as can be told.

    "Home Assistant" means the account server accepted the last call. "Taken
    over" means it refused the session: the Neakasa app signed in with the
    same account, or the session aged out (a refusal can't tell which).
    """

    _attr_has_entity_name = True
    _attr_should_poll = False
    _attr_translation_key = "session_status"
    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = SESSION_STATES
    _unrecorded_attributes = frozenset({"last_accepted"})

    def __init__(self, entry: NeakasaConfigEntry) -> None:
        self._account: NeakasaAccount = entry.runtime_data.account
        self._attr_unique_id = f"{entry.entry_id}-session_status"
        self._attr_device_info = account_device_info(entry)

    async def async_added_to_hass(self) -> None:
        self.async_on_remove(self._account.async_add_listener(self.async_write_ha_state))

    @property
    def native_value(self) -> str:
        return self._account.session_state

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return self._account.session_attributes
