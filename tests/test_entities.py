"""Entity states, including the bugs fixed in the entity rewrite."""

from __future__ import annotations

import pytest
from homeassistant.const import (
    ATTR_ENTITY_ID,
    CONF_PASSWORD,
    CONF_USERNAME,
    STATE_OFF,
    STATE_ON,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.neakasa.api import APIConnectionError
from custom_components.neakasa.const import DOMAIN

from .conftest import PASSWORD, USERNAME, FakeAPI


@pytest.fixture
async def entry(hass: HomeAssistant, cloud) -> MockConfigEntry:
    entry = MockConfigEntry(
        domain=DOMAIN,
        version=2,
        unique_id=USERNAME.lower(),
        data={CONF_USERNAME: USERNAME, CONF_PASSWORD: PASSWORD},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


async def _refresh(hass: HomeAssistant, entry: MockConfigEntry, iot_id: str = "iot-1") -> None:
    coordinator = entry.runtime_data.coordinators[iot_id]
    coordinator._records_cache.invalidate()
    await coordinator.async_refresh()
    await hass.async_block_till_done()


async def test_states(hass: HomeAssistant, entry) -> None:
    assert hass.states.get("sensor.box_one_litter_level").state == "80"
    assert hass.states.get("sensor.box_one_status").state == "idle"
    assert hass.states.get("sensor.box_one_litter_amount").state == "sufficient"
    assert hass.states.get("binary_sensor.box_one_waste_bin_full").state == STATE_OFF
    assert hass.states.get("switch.box_one_child_lock").state == STATE_ON
    assert hass.states.get("switch.box_one_automatic_cleaning").state == STATE_ON
    # timezone-aware UTC timestamp
    assert hass.states.get("sensor.box_one_last_visit").state == "2024-12-07T13:52:00+00:00"
    cat = hass.states.get("sensor.mia_measured_weight")
    assert cat.state == "4.2"
    assert cat.attributes["unit_of_measurement"] == "kg"
    assert cat.attributes["state_class"] == "measurement"


async def test_unique_ids_are_unchanged(hass: HomeAssistant, entry) -> None:
    registry = er.async_get(hass)
    unique_ids = {e.unique_id for e in er.async_entries_for_config_entry(registry, entry.entry_id)}
    for expected in (
        "iot-1-sand_percent",
        "iot-1-current_status",
        "iot-1-cat-7",
        "iot-1-clean",
        "iot-2-auto_clean",
    ):
        assert expected in unique_ids


async def test_cat_without_recent_visit_is_unknown(hass: HomeAssistant, cloud, entry) -> None:
    cloud.records["record_list"] = []
    await _refresh(hass, entry)
    assert hass.states.get("sensor.mia_measured_weight").state == STATE_UNKNOWN


async def test_new_cat_gets_a_device(hass: HomeAssistant, cloud, entry) -> None:
    cloud.cats.append({"id": 8, "name": "Leo", "weight": 5.0, "unit": "kg", "avatar": ""})
    await _refresh(hass, entry)
    assert hass.states.get("sensor.leo_measured_weight") is not None
    assert hass.states.get("number.leo_profile_weight").state == "5.0"


async def test_unknown_status_value(hass: HomeAssistant, cloud, entry) -> None:
    for value in (8, -1):
        cloud.properties["iot-1"]["bucketStatus"]["value"] = value
        await _refresh(hass, entry)
        state = hass.states.get("sensor.box_one_status")
        assert state.state == STATE_UNKNOWN
        assert state.attributes["raw_value"] == value


async def test_property_the_device_does_not_report(hass: HomeAssistant, cloud, entry, caplog) -> None:
    """Some firmware omits properties until they change (seen: youngCatMode, childLockOnOff).

    Sensors of missing properties go unavailable; a missing on/off setting is
    unknown but can still be switched, which makes the box report it again.
    """
    registry = er.async_get(hass)
    for entity_id in ("switch.box_one_kitten_mode", "sensor.box_one_wi_fi_signal"):
        registry.async_update_entity(entity_id, disabled_by=None)
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert hass.states.get("switch.box_one_kitten_mode").state == STATE_OFF
    del cloud.properties["iot-1"]["youngCatMode"]
    del cloud.properties["iot-1"]["cleanCfg"]
    del cloud.properties["iot-1"]["binFullWaitReset"]
    del cloud.properties["iot-1"]["NetWorkStatus"]
    del cloud.properties["iot-1"]["room_of_bin"]
    caplog.clear()
    await _refresh(hass, entry)
    assert entry.runtime_data.coordinators["iot-1"].last_update_success
    for entity_id in (
        # auto clean lives in cleanCfg and can't be written without the rest of it
        "switch.box_one_automatic_cleaning",
        "binary_sensor.box_one_waste_bin_full",
        "sensor.box_one_wi_fi_signal",
        "sensor.box_one_waste_bin",
    ):
        assert hass.states.get(entity_id).state == STATE_UNAVAILABLE, entity_id
    assert hass.states.get("switch.box_one_kitten_mode").state == STATE_UNKNOWN
    assert hass.states.get("switch.box_one_child_lock").state == STATE_ON
    assert hass.states.get("sensor.box_one_litter_level").state == "80"
    assert not [r for r in caplog.records if r.levelname in ("WARNING", "ERROR")]
    assert "doesn't report" in caplog.text

    await hass.services.async_call("switch", "turn_on", {ATTR_ENTITY_ID: "switch.box_one_kitten_mode"}, blocking=True)
    assert cloud.set_calls[-1] == ("iot-1", {"youngCatMode": 1})
    assert hass.states.get("switch.box_one_kitten_mode").state == STATE_ON
    await _refresh(hass, entry)
    assert hass.states.get("switch.box_one_kitten_mode").state == STATE_ON


async def test_switch_writes_a_copy_and_keeps_state_on_failure(hass: HomeAssistant, cloud, entry) -> None:
    coordinator = entry.runtime_data.coordinators["iot-1"]
    original = FakeAPI.set_device_properties

    async def fail(self, iot_id, items):
        raise APIConnectionError("cloud down")

    FakeAPI.set_device_properties = fail
    try:
        with pytest.raises(HomeAssistantError):
            await hass.services.async_call(
                "switch", "turn_off", {ATTR_ENTITY_ID: "switch.box_one_automatic_cleaning"}, blocking=True
            )
    finally:
        FakeAPI.set_device_properties = original
    assert coordinator.data.cleanCfg == {"active": 1, "delay": 5}
    assert hass.states.get("switch.box_one_automatic_cleaning").state == STATE_ON

    await hass.services.async_call(
        "switch", "turn_off", {ATTR_ENTITY_ID: "switch.box_one_automatic_cleaning"}, blocking=True
    )
    assert cloud.set_calls[-1] == ("iot-1", {"cleanCfg": {"active": 0, "delay": 5}})
    assert hass.states.get("switch.box_one_automatic_cleaning").state == STATE_OFF


async def test_buttons(hass: HomeAssistant, cloud, entry) -> None:
    await hass.services.async_call("button", "press", {ATTR_ENTITY_ID: "button.box_two_start_cleaning"}, blocking=True)
    await hass.services.async_call("button", "press", {ATTR_ENTITY_ID: "button.box_one_level_litter"}, blocking=True)
    assert cloud.services == [("iot-2", "clean"), ("iot-1", "level")]


def test_state_values_match_version_1() -> None:
    """Automations use these state values; they must stay as v1 reported them (by raw value)."""
    from custom_components.neakasa.sensor import BIN_STATE, BUCKET_STATUS, SAND_STATE

    v1_status = [
        "idle",
        "cleaning",
        "cleaning",
        "leveling",
        "flipover",
        "cat_present",
        "paused",
        "side_bin_locking_panels_missing",
        None,
        "cleaning_interrupted",
    ]
    assert BUCKET_STATUS == {raw: state for raw, state in enumerate(v1_status) if state is not None}
    assert SAND_STATE == dict(enumerate(["insufficient", "moderate", "sufficient", "overfilled"]))
    assert BIN_STATE == dict(enumerate(["normal", "full", "missing"]))
