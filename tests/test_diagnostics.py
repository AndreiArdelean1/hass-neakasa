"""Diagnostics must not leak credentials or network identifiers."""

from __future__ import annotations

import json

from homeassistant.const import CONF_PASSWORD, CONF_USERNAME
from homeassistant.core import HomeAssistant
from homeassistant.setup import async_setup_component
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.components.diagnostics import get_diagnostics_for_config_entry

from custom_components.neakasa.const import DOMAIN

from .conftest import PASSWORD, USERNAME


async def test_diagnostics_are_redacted(hass: HomeAssistant, hass_client, cloud) -> None:
    cloud.properties["iot-1"]["NetWorkStatus"]["value"].update(
        {"WiFi_SSID": "home-wifi", "MAC": "aa:bb:cc:dd:ee:ff", "IP": "192.168.1.20"}
    )
    cloud.properties["iot-1"]["userOpenId"] = {"value": "open-id-123"}
    # The key names a Neakasa M1 actually reports.
    cloud.properties["iot-2"]["NetWorkStatus"]["value"].update(
        {"WiFi_Name": "other-wifi", "IP_Addr": "192.168.1.21", "MAC_Addr": "aa:bb:cc:dd:ee:00"}
    )
    entry = MockConfigEntry(
        domain=DOMAIN,
        version=2,
        unique_id=USERNAME.lower(),
        data={CONF_USERNAME: USERNAME, CONF_PASSWORD: PASSWORD},
    )
    entry.add_to_hass(hass)
    assert await async_setup_component(hass, "diagnostics", {})
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    result = await get_diagnostics_for_config_entry(hass, hass_client, entry)
    dumped = json.dumps(result)
    for secret in (
        USERNAME,
        PASSWORD,
        "home-wifi",
        "aa:bb:cc:dd:ee:ff",
        "192.168.1.20",
        "iot-1",
        "box-one",
        "other-wifi",
        "192.168.1.21",
        "aa:bb:cc:dd:ee:00",
        "open-id-123",
    ):
        assert secret not in dumped
    assert len(result["devices"]) == 2
    assert result["devices"][0]["properties"]["Sand"]["value"]["percent"] == 80
