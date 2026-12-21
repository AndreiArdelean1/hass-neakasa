"""Coordinator: parsing, session renewal and failure handling."""

from __future__ import annotations

import copy

import pytest
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME
from homeassistant.core import HomeAssistant
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.neakasa.api import APIAccountSessionExpired, APIAuthError, APIConnectionError, APISessionExpired
from custom_components.neakasa.const import DOMAIN
from custom_components.neakasa.coordinator import parse_device_data

from .conftest import PASSWORD, PROPERTIES, RECORDS, USERNAME, FakeAPI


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


def test_parse_device_data() -> None:
    data = parse_device_data(PROPERTIES, RECORDS)
    assert data.sandLevelPercent == 80
    assert data.childLockOnOff is True
    assert data.youngCatMode is False
    assert data.stayTime == 42
    assert data.lastUse == 1733579520000
    assert data.cleanCfg == {"active": 1, "delay": 5}
    assert data.cat_list == RECORDS["cat_list"]


def test_parse_device_data_tolerates_missing_cat_left() -> None:
    properties = copy.deepcopy(PROPERTIES)
    del properties["catLeft"]
    data = parse_device_data(properties, {})
    assert data.stayTime == 0
    assert data.lastUse is None
    assert data.cat_list == []


def test_parse_device_data_tolerates_missing_or_malformed_properties() -> None:
    properties = copy.deepcopy(PROPERTIES)
    del properties["youngCatMode"]
    properties["Sand"] = {"value": None}
    properties["NetWorkStatus"] = "garbage"
    properties["catLeft"] = {"value": "garbage", "time": "garbage"}
    data = parse_device_data(properties, RECORDS)
    assert data.youngCatMode is None
    assert data.sandLevelPercent is None
    assert data.wifiRssi is None
    assert data.childLockOnOff is True
    assert data.stayTime == 0
    assert data.lastUse is None


@pytest.mark.parametrize("properties", [None, [], {}, {"somethingElse": {"value": 1}}])
def test_parse_device_data_rejects_unrecognisable_data(properties) -> None:
    with pytest.raises(ValueError):
        parse_device_data(properties, RECORDS)


async def test_expired_session_logs_in_once_for_all_devices(hass: HomeAssistant, cloud, entry) -> None:
    coordinators = list(entry.runtime_data.coordinators.values())
    assert cloud.logins == 1

    original = FakeAPI.get_device_properties

    async def expire_old_session(self, iot_id):
        if self.iot_token == "token-1":
            raise APISessionExpired("identityId is blank")
        return await original(self, iot_id)

    FakeAPI.get_device_properties = expire_old_session
    try:
        for coordinator in coordinators:
            coordinator._properties_cache.clear()
        for coordinator in coordinators:
            await coordinator.async_refresh()
    finally:
        FakeAPI.get_device_properties = original

    assert all(c.last_update_success for c in coordinators)
    # The IoT token is renewed, once, without signing in (and out of the app).
    assert cloud.renewals == 1
    assert cloud.logins == 1


async def test_reauth_after_repeated_login_rejections(hass: HomeAssistant, cloud, entry) -> None:
    """One rejected login can be a throttled server; three in a row mean a changed password."""
    coordinator = entry.runtime_data.coordinators["iot-1"]
    original = FakeAPI.get_device_properties

    async def expired(self, iot_id):
        raise APISessionExpired("identityId is blank")

    def reauth_flows():
        return [
            flow
            for flow in hass.config_entries.flow.async_progress_by_handler(DOMAIN)
            if flow["context"]["source"] == "reauth"
        ]

    cloud.password = "changed-in-the-app"
    cloud.fail_renew = APIAuthError("authorization code expired")
    FakeAPI.get_device_properties = expired
    try:
        for attempt in range(1, 4):
            # skip the 5-minute grace period of the cached properties
            coordinator._properties_cache.clear()
            await coordinator.async_refresh()
            await hass.async_block_till_done()
            assert not coordinator.last_update_success
            assert len(reauth_flows()) == (1 if attempt == 3 else 0), attempt
    finally:
        FakeAPI.get_device_properties = original
    assert entry.state is ConfigEntryState.LOADED


async def test_rejected_login_skips_the_cached_fallback(hass: HomeAssistant, cloud, entry) -> None:
    """A rejected login is reported at once, not hidden behind cached data."""
    coordinator = entry.runtime_data.coordinators["iot-1"]
    original = FakeAPI.get_device_properties

    async def expired(self, iot_id):
        raise APISessionExpired("identityId is blank")

    cloud.password = "changed-in-the-app"
    cloud.fail_renew = APIAuthError("authorization code expired")
    FakeAPI.get_device_properties = expired
    try:
        coordinator._properties_cache.invalidate()  # cached value still within its grace period
        await coordinator.async_refresh()
    finally:
        FakeAPI.get_device_properties = original
    assert not coordinator.last_update_success


async def test_records_failure_keeps_the_device_available(hass: HomeAssistant, cloud, entry) -> None:
    coordinator = entry.runtime_data.coordinators["iot-1"]
    original = FakeAPI.get_records

    async def fail(self, *args):
        raise APIConnectionError("records server down")

    FakeAPI.get_records = fail
    try:
        coordinator._records_cache.clear()
        await coordinator.async_refresh()
        await hass.async_block_till_done()
    finally:
        FakeAPI.get_records = original
    assert coordinator.last_update_success
    assert hass.states.get("sensor.box_one_litter_level").state == "80"
    # Without the history the cats aren't known, so their entities are unavailable.
    assert hass.states.get("sensor.mia_measured_weight").state == "unavailable"


async def test_records_failure_logs_in_again_after_an_hour(hass: HomeAssistant, cloud, entry) -> None:
    coordinator = entry.runtime_data.coordinators["iot-1"]
    account = entry.runtime_data.account
    original = FakeAPI.get_records

    async def expired_token_until_relogin(self, *args):
        if cloud.logins == 1:
            raise APIAccountSessionExpired("TokenInvalid: token is abnormal")
        return await original(self, *args)

    account._logged_in_at -= 2 * 3600
    FakeAPI.get_records = expired_token_until_relogin
    try:
        coordinator._records_cache.clear()
        await coordinator.async_refresh()
        await hass.async_block_till_done()
    finally:
        FakeAPI.get_records = original
    assert cloud.logins == 2
    assert hass.states.get("sensor.mia_measured_weight").state == "4.2"


@pytest.mark.parametrize("properties", [None, ["garbage"]])
async def test_unrecognisable_properties_fail_the_update_cleanly(
    hass: HomeAssistant, cloud, entry, caplog, properties
) -> None:
    coordinator = entry.runtime_data.coordinators["iot-1"]
    cloud.properties["iot-1"] = properties
    await coordinator.async_refresh()
    assert not coordinator.last_update_success
    assert "Unexpected data from the Neakasa cloud for box-one" in caplog.text
    assert "Unexpected error" not in caplog.text


async def test_malformed_cat_left_keeps_updating(hass: HomeAssistant, cloud, entry) -> None:
    coordinator = entry.runtime_data.coordinators["iot-1"]
    cloud.properties["iot-1"]["catLeft"] = "garbage"
    await coordinator.async_refresh()
    assert coordinator.last_update_success
    assert coordinator.data.lastUse is None


async def test_malformed_litter_added_time_keeps_updating(hass: HomeAssistant, cloud, entry) -> None:
    """A date that doesn't exist falls back to when the box reported it."""
    coordinator = entry.runtime_data.coordinators["iot-1"]
    cloud.properties["iot-1"]["latestAddSandTime"] = {"value": "2026-13-45 99:00:00", "time": 1733047200000}
    await coordinator.async_refresh()
    assert coordinator.last_update_success
    assert coordinator.data.litterAdded.timestamp() == 1733047200


async def test_history_is_read_again_until_the_new_record_shows_up(hass: HomeAssistant, cloud, entry) -> None:
    """The cloud can add a visit's record minutes after the visit ends."""
    coordinator = entry.runtime_data.coordinators["iot-1"]

    async def poll(minutes_later: float = 0) -> int:
        coordinator._rechecked_at -= minutes_later * 60
        calls = len(cloud.records_calls)
        await coordinator.async_refresh()
        return len(cloud.records_calls) - calls

    cloud.properties["iot-1"]["catLeft"] = {"value": {"stayTime": 30}, "time": 1733580000000}
    assert await poll() == 1  # the visit is news: read at once
    assert await poll() == 0
    assert await poll(minutes_later=3) == 1  # its record isn't there yet: read again
    cloud.records["record_list"].append(
        {"record_id": 104, "type": 1, "cat_id": 7, "weight": 4.3, "start_time": 1733579900, "end_time": 1733579990}
    )
    assert await poll(minutes_later=3) == 1
    assert await poll(minutes_later=3) == 0  # it came in: back to the usual cache


async def test_history_stops_being_read_again_after_a_while(hass: HomeAssistant, cloud, entry) -> None:
    coordinator = entry.runtime_data.coordinators["iot-1"]
    cloud.properties["iot-1"]["catLeft"] = {"value": {"stayTime": 30}, "time": 1733580000000}
    await coordinator.async_refresh()
    coordinator._recheck_until -= 11 * 60
    coordinator._rechecked_at -= 11 * 60
    calls = len(cloud.records_calls)
    await coordinator.async_refresh()
    assert len(cloud.records_calls) == calls
