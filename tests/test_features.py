"""Activity events, cats, actions, the saved session, new boxes, the account device."""

from __future__ import annotations

import time

import pytest
from homeassistant.const import ATTR_ENTITY_ID, CONF_PASSWORD, CONF_USERNAME, STATE_OFF, STATE_ON, STATE_UNKNOWN
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import device_registry as dr
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.neakasa import async_discover_litter_boxes, async_remove_config_entry_device
from custom_components.neakasa.api import APIAccountSessionExpired, APIConnectionError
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
    coordinator.async_reload_history()
    await coordinator.async_refresh()
    await hass.async_block_till_done()


def _device(hass: HomeAssistant, identifier: str) -> dr.DeviceEntry:
    # async_get_device is deprecated from HA 2026.10; this works on every version.
    entries = hass.config_entries.async_entries(DOMAIN)
    devices = [
        device
        for entry in entries
        for device in dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)
        if (DOMAIN, identifier) in device.identifiers
    ]
    assert len(devices) == 1
    return devices[0]


async def test_records_use_the_role_of_each_box(hass: HomeAssistant, cloud, entry) -> None:
    """The account paired box one and was given box two: the history must say so."""
    assert ("box-one", 1, 7) in cloud.records_calls
    assert ("box-two", 2, 7) in cloud.records_calls


async def test_new_sensors(hass: HomeAssistant, cloud, entry) -> None:
    assert hass.states.get("binary_sensor.box_one_needs_cleaning").state == STATE_OFF
    added = hass.states.get("sensor.box_one_last_litter_added").state
    assert dt_util.parse_datetime(added) == dt_util.as_utc(
        dt_util.parse_datetime("2024-12-01T10:00:00").replace(tzinfo=dt_util.get_default_time_zone())
    )
    assert hass.states.get("sensor.box_one_cloud_session") is None
    assert hass.states.get("sensor.neakasa_account_cloud_session").state == "home_assistant"


async def test_needs_cleaning_turns_off_after_a_cleaning(hass: HomeAssistant, cloud, entry) -> None:
    now = int(time.time())
    cloud.properties["iot-1"]["catLeft"] = {"value": {"stayTime": 30, "needClean": 1}, "time": (now - 600) * 1000}
    await _refresh(hass, entry)
    assert hass.states.get("binary_sensor.box_one_needs_cleaning").state == STATE_ON

    # The box keeps the flag until the next visit; a recorded cleaning ends it.
    cloud.records["record_list"].append(
        {"record_id": 56, "type": 2, "cat_id": 0, "start_time": now - 300, "end_time": now - 200}
    )
    await _refresh(hass, entry)
    assert hass.states.get("binary_sensor.box_one_needs_cleaning").state == STATE_OFF


async def test_cat_device_and_sensors(hass: HomeAssistant, cloud, entry) -> None:
    cat = _device(hass, "iot-1-cat-7")
    assert cat.name == "Mia"
    assert cat.via_device_id == _device(hass, "iot-1").id

    now = int(time.time())
    cloud.records["record_list"] += [
        {"record_id": 102, "type": 1, "cat_id": 7, "weight": 4.3, "start_time": now - 400, "end_time": now - 280},
        {"record_id": 103, "type": 1, "cat_id": 7, "weight": 4.4, "start_time": now - 120, "end_time": now - 60},
    ]
    await _refresh(hass, entry)
    assert hass.states.get("sensor.mia_measured_weight").state == "4.4"
    assert hass.states.get("sensor.mia_visits_today").state == "2"
    assert hass.states.get("sensor.mia_time_in_box_today").state == "3.0"
    assert dt_util.parse_datetime(hass.states.get("sensor.mia_last_visit").state) == dt_util.utc_from_timestamp(
        now - 60
    )
    assert hass.states.get("number.mia_profile_weight").state == "4.0"
    assert hass.states.get("image.mia_photo") is not None


async def test_cat_profile_weight(hass: HomeAssistant, cloud, entry) -> None:
    await hass.services.async_call(
        "number", "set_value", {ATTR_ENTITY_ID: "number.mia_profile_weight", "value": 4.6}, blocking=True
    )
    assert cloud.cat_weights[-1] == ("box-one", 1, 7, 4.6, "kg")
    await hass.async_block_till_done()
    assert hass.states.get("number.mia_profile_weight").state == "4.6"


async def test_cat_profiles_unreadable_fall_back_to_the_history(hass: HomeAssistant, cloud, entry) -> None:
    cloud.cats = APIAccountSessionExpired("TokenInvalid")
    await _refresh(hass, entry)
    assert hass.states.get("sensor.mia_measured_weight").state == "4.2"
    assert hass.states.get("number.mia_profile_weight").state == "unavailable"


async def test_cat_profiles_error_signs_in_only_when_refused(hass: HomeAssistant, cloud, entry) -> None:
    """Signing in signs the app out, so another kind of error mustn't cause it."""
    account = entry.runtime_data.account
    account._logged_in_at -= 2 * 3600
    cloud.cats = APIConnectionError("no permission")
    await _refresh(hass, entry)
    assert cloud.logins == 1
    assert hass.states.get("number.mia_profile_weight").state == "unavailable"

    cloud.cats = APIAccountSessionExpired("TokenInvalid")
    await _refresh(hass, entry)
    assert cloud.logins == 2


async def test_set_cat_weight_action(hass: HomeAssistant, cloud, entry) -> None:
    cat = _device(hass, "iot-1-cat-7")
    await hass.services.async_call(DOMAIN, "set_cat_weight", {"device_id": cat.id, "weight": 10}, blocking=True)
    assert cloud.cat_weights[-1] == ("box-one", 1, 7, 10.0, "kg")
    await hass.services.async_call(
        DOMAIN, "set_cat_weight", {"device_id": cat.id, "weight": 10, "unit": "lb"}, blocking=True
    )
    assert cloud.cat_weights[-1] == ("box-one", 1, 7, 10.0, "lb")

    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            DOMAIN, "set_cat_weight", {"device_id": _device(hass, "iot-1").id, "weight": 4}, blocking=True
        )


async def test_calibrate_litter_action(hass: HomeAssistant, cloud, entry) -> None:
    box = _device(hass, "iot-2")
    await hass.services.async_call(DOMAIN, "calibrate_litter", {"device_id": box.id, "percent": 60}, blocking=True)
    assert cloud.services[-1] == ("iot-2", "calibrate 60")

    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            DOMAIN, "calibrate_litter", {"device_id": _device(hass, "iot-1-cat-7").id, "percent": 60}, blocking=True
        )
    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(DOMAIN, "calibrate_litter", {"device_id": "nope", "percent": 60}, blocking=True)
    with pytest.raises(Exception):  # noqa: B017 - voluptuous rejects the range
        await hass.services.async_call(DOMAIN, "calibrate_litter", {"device_id": box.id, "percent": 0}, blocking=True)


async def test_stop_buttons(hass: HomeAssistant, cloud, entry) -> None:
    await hass.services.async_call("button", "press", {ATTR_ENTITY_ID: "button.box_one_stop_cleaning"}, blocking=True)
    await hass.services.async_call("button", "press", {ATTR_ENTITY_ID: "button.box_two_stop_leveling"}, blocking=True)
    assert cloud.services == [("iot-1", "stop_cleaning"), ("iot-2", "stop_leveling")]


async def test_activity_events(hass: HomeAssistant, cloud, entry) -> None:
    # Past activity isn't reported when a box is first seen.
    assert hass.states.get("event.box_one_activity").state == STATE_UNKNOWN

    now = int(time.time())
    cloud.records["record_list"] += [
        {
            "record_id": 102,
            "type": 1,
            "cat_id": 7,
            "weight": 4.3,
            "unit": "kg",
            "start_time": now - 400,
            "end_time": now - 280,
        },
        {"record_id": 57, "type": 2, "cat_id": 0, "start_time": now - 250, "end_time": now - 150},
    ]
    events = []
    hass.bus.async_listen("state_changed", callback(lambda event: events.append(event.data["new_state"])))
    await _refresh(hass, entry)
    fired = [state for state in events if state.entity_id == "event.box_one_activity"]
    assert [state.attributes["event_type"] for state in fired] == ["cat_visit", "cleaning_completed"]
    visit = fired[0].attributes
    assert visit["cat_name"] == "Mia"
    assert visit["cat_id"] == 7
    assert visit["weight"] == 4.3
    assert visit["duration_seconds"] == 120
    assert visit["record_id"] == 102

    # Each record is reported once, also after a restart (which restores the last event).
    last = hass.states.get("event.box_one_activity")
    await _refresh(hass, entry)
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    await _refresh(hass, entry)
    after = hass.states.get("event.box_one_activity")
    assert after.state == last.state
    assert after.attributes["record_id"] == 57


async def test_session_is_saved_across_restarts(hass: HomeAssistant, cloud, entry) -> None:
    assert cloud.logins == 1
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert cloud.logins == 1
    assert entry.runtime_data.coordinators["iot-1"].last_update_success


async def test_session_taken_over_and_refresh_button(hass: HomeAssistant, cloud, entry) -> None:
    original = FakeAPI.get_records

    async def refused(self, *args):
        raise APIAccountSessionExpired("TokenInvalid: token is abnormal")

    FakeAPI.get_records = refused
    try:
        await _refresh(hass, entry)
    finally:
        FakeAPI.get_records = original
    state = hass.states.get("sensor.neakasa_account_cloud_session")
    assert state.state == "taken_over"
    assert state.attributes["last_refused"] is not None
    # A session signed in less than an hour ago isn't taken back on its own.
    assert cloud.logins == 1

    await hass.services.async_call(
        "button", "press", {ATTR_ENTITY_ID: "button.neakasa_account_refresh_data_now"}, blocking=True
    )
    await hass.async_block_till_done()
    assert cloud.logins == 2
    assert hass.states.get("sensor.neakasa_account_cloud_session").state == "home_assistant"


async def test_new_litter_box_is_added(hass: HomeAssistant, cloud, entry) -> None:
    cloud.devices.append({"iotId": "iot-4", "deviceName": "box-four", "categoryKey": "CatLitter"})
    cloud.properties["iot-4"] = cloud.properties["iot-1"]
    await async_discover_litter_boxes(hass, entry)
    await hass.async_block_till_done()
    assert "iot-4" in entry.runtime_data.coordinators
    assert hass.states.get("sensor.box_four_litter_level").state == "80"
    assert hass.states.get("switch.box_four_child_lock").state == STATE_ON
    assert hass.states.get("event.box_four_activity") is not None

    # Looking again adds nothing twice.
    await async_discover_litter_boxes(hass, entry)
    await hass.async_block_till_done()
    assert len(entry.runtime_data.coordinators) == 3


async def test_devices_can_be_removed_once_gone(hass: HomeAssistant, cloud, entry) -> None:
    box, cat, account = _device(hass, "iot-1"), _device(hass, "iot-1-cat-7"), _device(hass, f"account-{entry.entry_id}")
    assert not await async_remove_config_entry_device(hass, entry, box)
    assert not await async_remove_config_entry_device(hass, entry, cat)
    assert not await async_remove_config_entry_device(hass, entry, account)

    cloud.cats = []
    cloud.records["cat_list"] = []
    await _refresh(hass, entry)
    assert await async_remove_config_entry_device(hass, entry, cat)

    cloud.devices = [device for device in cloud.devices if device["iotId"] != "iot-1"]
    await async_discover_litter_boxes(hass, entry)
    assert await async_remove_config_entry_device(hass, entry, box)


async def test_refused_saved_session_is_replaced_at_once(hass: HomeAssistant, cloud, entry) -> None:
    """The app signed in while Home Assistant was stopped: take the session back on start."""
    original = FakeAPI.get_records

    async def refused_until_sign_in(self, *args):
        if cloud.logins == 1:
            raise APIAccountSessionExpired("TokenInvalid")
        return await original(self, *args)

    FakeAPI.get_records = refused_until_sign_in
    try:
        await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()
    finally:
        FakeAPI.get_records = original
    assert cloud.logins == 2
    assert hass.states.get("sensor.mia_measured_weight").state == "4.2"
    assert hass.states.get("sensor.neakasa_account_cloud_session").state == "home_assistant"
