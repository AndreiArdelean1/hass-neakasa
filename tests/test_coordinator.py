"""Coordinator: parsing, session renewal and failure handling."""

from __future__ import annotations

import copy

import pytest
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME
from homeassistant.core import HomeAssistant
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.neakasa.api import APISessionExpired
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


def test_parse_device_data_rejects_missing_property() -> None:
    properties = copy.deepcopy(PROPERTIES)
    del properties["Sand"]
    with pytest.raises(KeyError):
        parse_device_data(properties, RECORDS)


async def test_expired_session_logs_in_once_for_all_devices(hass: HomeAssistant, cloud, entry) -> None:
    coordinators = list(entry.runtime_data.coordinators.values())
    assert cloud.logins == 1

    original = FakeAPI.getDeviceProperties

    async def expire_old_session(self, iot_id):
        if cloud.logins == 1:
            raise APISessionExpired("identityId is blank")
        return await original(self, iot_id)

    FakeAPI.getDeviceProperties = expire_old_session
    try:
        for coordinator in coordinators:
            coordinator._properties_cache.clear()
        for coordinator in coordinators:
            await coordinator.async_refresh()
    finally:
        FakeAPI.getDeviceProperties = original

    assert all(c.last_update_success for c in coordinators)
    assert cloud.logins == 2


async def test_rejected_password_during_update_starts_reauth(hass: HomeAssistant, cloud, entry) -> None:
    coordinator = entry.runtime_data.coordinators["iot-1"]
    original = FakeAPI.getDeviceProperties

    async def expired(self, iot_id):
        raise APISessionExpired("identityId is blank")

    cloud.password = "changed-in-the-app"
    FakeAPI.getDeviceProperties = expired
    try:
        coordinator._properties_cache.clear()
        await coordinator.async_refresh()
        await hass.async_block_till_done()
    finally:
        FakeAPI.getDeviceProperties = original

    assert not coordinator.last_update_success
    flows = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert [flow["context"]["source"] for flow in flows] == ["reauth"]
    assert entry.state is ConfigEntryState.LOADED
