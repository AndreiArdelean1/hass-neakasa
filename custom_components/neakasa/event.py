"""Activity event: each cat visit, cleaning and leveling the cloud records."""

from __future__ import annotations

from typing import Any

from homeassistant.components.event import EventEntity
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.util import dt as dt_util

from . import NeakasaConfigEntry
from .coordinator import ACTIVITY_EVENTS, RECORD_CAT_VISIT, NeakasaCoordinator
from .entity import NeakasaEntity, async_add_box_entities


async def async_setup_entry(
    hass: HomeAssistant,
    entry: NeakasaConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the activity event of every litter box of the account."""
    async_add_box_entities(hass, entry, async_add_entities, lambda coordinator: [NeakasaActivityEvent(coordinator)])


class NeakasaActivityEvent(NeakasaEntity, EventEntity):
    """Fires once for every visit, cleaning and leveling, even across restarts.

    Activity comes with the history, so an event can fire some minutes
    after it happened; ``started_at`` and ``ended_at`` give the real time.
    """

    _attr_translation_key = "activity"
    _attr_event_types = list(ACTIVITY_EVENTS.values())

    def __init__(self, coordinator: NeakasaCoordinator) -> None:
        super().__init__(coordinator, "activity")

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(self.coordinator.async_add_activity_listener(self._handle_activity))

    @callback
    def _handle_activity(self, records: list[dict[str, Any]]) -> None:
        for record in records:
            self._trigger_event(ACTIVITY_EVENTS[record["type"]], self._attributes(record))
            self.async_write_ha_state()

    def _attributes(self, record: dict[str, Any]) -> dict[str, Any]:
        attributes: dict[str, Any] = {
            "started_at": dt_util.utc_from_timestamp(record["start_time"]).isoformat(),
            "ended_at": dt_util.utc_from_timestamp(record["end_time"]).isoformat(),
            "duration_seconds": record["end_time"] - record["start_time"],
            "record_id": record["record_id"],
        }
        if record["type"] == RECORD_CAT_VISIT:
            cat_id = record.get("cat_id") or None
            cat = self.coordinator.data.cat(cat_id) if cat_id and self.coordinator.data else None
            attributes |= {
                "cat_id": cat_id,
                "cat_name": cat.get("name") if cat else None,
                "weight": record.get("weight"),
                "weight_unit": record.get("unit") or "kg",
            }
        return attributes
