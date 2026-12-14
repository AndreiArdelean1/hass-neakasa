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
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.typing import StateType
from homeassistant.util import dt as dt_util

from . import NeakasaConfigEntry
from .const import _LOGGER
from .coordinator import NeakasaAPIData, NeakasaCoordinator
from .entity import NeakasaEntity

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
    """Set up the sensors of every litter box of the account."""
    for coordinator in entry.runtime_data.coordinators.values():
        entities: list[SensorEntity] = [NeakasaSensor(coordinator, description) for description in SENSORS]
        entities += [NeakasaEnumSensor(coordinator, description) for description in ENUM_SENSORS]
        async_add_entities(entities)

        # One weight sensor per cat; cats added in the app later appear too.
        known_cats: set[str] = set()

        @callback
        def add_new_cats(coordinator: NeakasaCoordinator = coordinator, known_cats: set[str] = known_cats) -> None:
            if coordinator.data is None:
                return
            new_cats = [cat for cat in coordinator.data.cat_list if str(cat["id"]) not in known_cats]
            if not new_cats:
                return
            known_cats.update(str(cat["id"]) for cat in new_cats)
            async_add_entities(NeakasaCatSensor(coordinator, cat["id"], cat.get("name", "")) for cat in new_cats)

        add_new_cats()
        entry.async_on_unload(coordinator.async_add_listener(add_new_cats))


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
        return self.entity_description.key == "last_usage" or self.native_value is not None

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


class NeakasaCatSensor(NeakasaEntity, SensorEntity):
    """The weight of one cat at its most recent visit in the last 7 days."""

    _attr_translation_key = "cat_sensor"
    _attr_device_class = SensorDeviceClass.WEIGHT
    _attr_native_unit_of_measurement = UnitOfMass.KILOGRAMS
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(self, coordinator: NeakasaCoordinator, cat_id: Any, cat_name: str) -> None:
        super().__init__(coordinator, f"cat-{cat_id}")
        self._cat_id = cat_id
        self._attr_translation_placeholders = {"name": cat_name}

    @property
    def _last_record(self) -> dict[str, Any] | None:
        records = [r for r in self.coordinator.data.record_list if r.get("cat_id") == self._cat_id]
        if not records:
            return None
        return max(records, key=lambda record: record.get("end_time") or 0)

    @property
    def native_value(self) -> float | None:
        record = self._last_record
        return None if record is None else record.get("weight")

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        record = self._last_record
        if record is None:
            return {}
        return {
            "start_time": dt_util.utc_from_timestamp(record["start_time"]),
            "end_time": dt_util.utc_from_timestamp(record["end_time"]),
        }
