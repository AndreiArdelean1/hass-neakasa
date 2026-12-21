"""Setup, migration of per-device entries, and auth failures."""

from __future__ import annotations

from homeassistant.config_entries import ConfigEntryDisabler, ConfigEntryState
from homeassistant.const import CONF_DEVICE_ID, CONF_FRIENDLY_NAME, CONF_PASSWORD, CONF_USERNAME, STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.neakasa.api import APIConnectionError
from custom_components.neakasa.const import DOMAIN

from .conftest import PASSWORD, USERNAME, FakeAPI


def _device_entries(device) -> set[str]:
    """The config entries of a device: one since HA 2026.10, a set before."""
    if hasattr(device, "config_entry_id"):
        return {device.config_entry_id}
    return set(device.config_entries)


def _v1_entry(device_id: str, name: str, username: str = USERNAME, password: str = PASSWORD) -> MockConfigEntry:
    return MockConfigEntry(
        domain=DOMAIN,
        version=1,
        unique_id=device_id,
        title=name,
        data={
            CONF_DEVICE_ID: device_id,
            CONF_FRIENDLY_NAME: name,
            CONF_USERNAME: username,
            CONF_PASSWORD: password,
        },
    )


async def test_setup_creates_a_device_per_litter_box(hass: HomeAssistant, cloud) -> None:
    entry = MockConfigEntry(
        domain=DOMAIN,
        version=2,
        unique_id=USERNAME.lower(),
        data={CONF_USERNAME: USERNAME, CONF_PASSWORD: PASSWORD},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED
    assert set(entry.runtime_data.coordinators) == {"iot-1", "iot-2"}
    # both devices share one login
    assert cloud.logins == 1
    devices = dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)
    identifiers = {next(iter(d.identifiers))[1] for d in devices}
    # the boxes, a device per cat of each box, and the account
    assert identifiers == {"iot-1", "iot-2", "iot-1-cat-7", "iot-2-cat-7", f"account-{entry.entry_id}"}


async def test_wrong_password_starts_reauth(hass: HomeAssistant, cloud) -> None:
    entry = MockConfigEntry(
        domain=DOMAIN,
        version=2,
        unique_id=USERNAME.lower(),
        data={CONF_USERNAME: USERNAME, CONF_PASSWORD: "old"},
    )
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.SETUP_ERROR
    flows = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert [flow["context"]["source"] for flow in flows] == ["reauth"]


async def test_migration_merges_entries_of_one_account(hass: HomeAssistant, cloud) -> None:
    """Two 1.x entries of one account become one entry; entities keep their ids."""
    first = _v1_entry("iot-1", "box-one")
    second = _v1_entry("iot-2", "box-two", username=USERNAME.upper())
    # The fake cloud serves the same devices to everyone, so keep the other
    # account from loading: it must only be migrated, not merged.
    other_account = _v1_entry("iot-9", "elsewhere", username="someone@example.com", password="other")
    for entry in (first, second, other_account):
        entry.add_to_hass(hass)

    # Registry state as 1.x left it: each entry owns its device and entities.
    device_registry = dr.async_get(hass)
    entity_registry = er.async_get(hass)
    old_ids = {}
    for entry, iot_id in ((first, "iot-1"), (second, "iot-2")):
        device = device_registry.async_get_or_create(
            config_entry_id=entry.entry_id, identifiers={(DOMAIN, iot_id)}, name=entry.title
        )
        registered = entity_registry.async_get_or_create(
            "sensor",
            DOMAIN,
            f"{iot_id}-sand_percent",
            config_entry=entry,
            device_id=device.id,
            suggested_object_id=f"{entry.title}_litter_custom",
        )
        old_ids[iot_id] = registered.entity_id

    cloud.devices = [d for d in cloud.devices if d["iotId"] in ("iot-1", "iot-2")]
    await hass.config_entries.async_setup(first.entry_id)
    await hass.async_block_till_done()

    entries = hass.config_entries.async_entries(DOMAIN)
    assert other_account in entries
    assert other_account.version == 2
    assert other_account.unique_id == "someone@example.com"
    assert second not in entries
    assert first.version == 2
    assert first.unique_id == USERNAME.lower()
    assert first.data == {CONF_USERNAME: USERNAME, CONF_PASSWORD: PASSWORD}
    assert first.state is ConfigEntryState.LOADED

    for entity_id in old_ids.values():
        entity = entity_registry.async_get(entity_id)
        assert entity is not None, entity_id
        assert entity.config_entry_id == first.entry_id
        assert hass.states.get(entity_id).state == "80"
        device = device_registry.async_get(entity.device_id)
        assert _device_entries(device) == {first.entry_id}


async def test_one_offline_litter_box_does_not_block_the_others(hass: HomeAssistant, cloud) -> None:
    original = FakeAPI.get_device_properties

    async def box_two_offline(self, iot_id):
        if iot_id == "iot-2":
            raise APIConnectionError("device offline")
        return await original(self, iot_id)

    entry = MockConfigEntry(
        domain=DOMAIN,
        version=2,
        unique_id=USERNAME.lower(),
        data={CONF_USERNAME: USERNAME, CONF_PASSWORD: PASSWORD},
    )
    entry.add_to_hass(hass)
    FakeAPI.get_device_properties = box_two_offline
    try:
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        assert entry.state is ConfigEntryState.LOADED
        assert hass.states.get("sensor.box_one_litter_level").state == "80"
        assert hass.states.get("sensor.box_two_litter_level").state == STATE_UNAVAILABLE
    finally:
        FakeAPI.get_device_properties = original

    # box two comes back on a later poll
    await entry.runtime_data.coordinators["iot-2"].async_refresh()
    await hass.async_block_till_done()
    assert hass.states.get("sensor.box_two_litter_level").state == "80"


async def test_migration_keeps_a_disabled_entry_disabled(hass: HomeAssistant, cloud) -> None:
    first = _v1_entry("iot-1", "box-one")
    disabled = _v1_entry("iot-2", "box-two")
    disabled.disabled_by = ConfigEntryDisabler.USER
    first.add_to_hass(hass)
    disabled.add_to_hass(hass)

    device_registry = dr.async_get(hass)
    entity_registry = er.async_get(hass)
    device = device_registry.async_get_or_create(
        config_entry_id=disabled.entry_id, identifiers={(DOMAIN, "iot-2")}, name="box-two"
    )
    device_registry.async_update_device(device.id, disabled_by=dr.DeviceEntryDisabler.CONFIG_ENTRY)
    entity = entity_registry.async_get_or_create(
        "sensor",
        DOMAIN,
        "iot-2-sand_percent",
        config_entry=disabled,
        device_id=device.id,
        disabled_by=er.RegistryEntryDisabler.CONFIG_ENTRY,
    )

    await hass.config_entries.async_setup(first.entry_id)
    await hass.async_block_till_done()

    assert hass.config_entries.async_entries(DOMAIN) == [first]
    moved = entity_registry.async_get(entity.entity_id)
    assert moved.config_entry_id == first.entry_id
    assert moved.disabled_by is er.RegistryEntryDisabler.USER
    device = device_registry.async_get(device.id)
    assert _device_entries(device) == {first.entry_id}
    assert device.disabled_by is dr.DeviceEntryDisabler.USER
