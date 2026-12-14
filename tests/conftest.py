"""Shared fixtures: a fake Neakasa cloud."""

from __future__ import annotations

import copy
from typing import Any
from unittest.mock import patch

import pytest

from custom_components.neakasa.api import APIInvalidCredentials

USERNAME = "Cat.Owner@example.com"
PASSWORD = "secret"

DEVICES = [
    {"iotId": "iot-1", "deviceName": "box-one", "categoryKey": "CatLitter"},
    {"iotId": "iot-2", "deviceName": "box-two", "categoryKey": "CatLitter"},
    {"iotId": "iot-3", "deviceName": "camera", "categoryKey": "Camera"},
]

PROPERTIES = {
    "binFullWaitReset": {"value": 0},
    "cleanCfg": {"value": {"active": 1, "delay": 5}},
    "youngCatMode": {"value": 0},
    "childLockOnOff": {"value": 1},
    "autoBury": {"value": 1},
    "autoLevel": {"value": 0},
    "silentMode": {"value": 0},
    "autoForceInit": {"value": 1},
    "bIntrptRangeDet": {"value": 0},
    "Sand": {"value": {"percent": 80, "level": 2}},
    "NetWorkStatus": {"value": {"WiFi_RSSI": -55}},
    "bucketStatus": {"value": 0},
    "room_of_bin": {"value": 0},
    "catLeft": {"value": {"stayTime": 42}, "time": 1733579520000},
}

RECORDS = {
    "cat_list": [{"id": "cat-a", "name": "Mia"}],
    "record_list": [
        {"cat_id": "cat-a", "weight": 4.2, "start_time": 1733579400, "end_time": 1733579520},
        {"cat_id": "cat-a", "weight": 4.1, "start_time": 1733500000, "end_time": 1733500100},
    ],
}


class FakeCloud:
    """State of the fake cloud, shared by every FakeAPI instance."""

    def __init__(self) -> None:
        self.password = PASSWORD
        self.devices = copy.deepcopy(DEVICES)
        self.properties = {d["iotId"]: copy.deepcopy(PROPERTIES) for d in DEVICES}
        self.records = copy.deepcopy(RECORDS)
        self.logins = 0
        self.fail_connect: Exception | None = None
        self.set_calls: list[tuple[str, dict[str, Any]]] = []
        self.services: list[tuple[str, str]] = []


class FakeAPI:
    cloud: FakeCloud

    def __init__(self, *args, **kwargs) -> None:
        self.connected = False
        self._iot_token = None

    async def connect(self, username: str, password: str) -> None:
        if self.cloud.fail_connect is not None:
            raise self.cloud.fail_connect
        if password != self.cloud.password:
            raise APIInvalidCredentials("bad password")
        self.cloud.logins += 1
        self.connected = True
        self._iot_token = "token"

    async def get_devices(self):
        return copy.deepcopy(self.cloud.devices)

    async def get_device_properties(self, iot_id: str):
        return copy.deepcopy(self.cloud.properties[iot_id])

    async def get_records(self, device_name: str):
        return copy.deepcopy(self.cloud.records)

    async def set_device_properties(self, iot_id: str, items: dict[str, Any]):
        self.cloud.set_calls.append((iot_id, items))
        # The box reports a changed setting back, even one it had left out.
        for key, value in items.items():
            self.cloud.properties[iot_id].setdefault(key, {})["value"] = value

    async def clean_now(self, iot_id: str):
        self.cloud.services.append((iot_id, "clean"))

    async def level_litter(self, iot_id: str):
        self.cloud.services.append((iot_id, "level"))


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations):
    """Load the integration from custom_components/."""
    return


@pytest.fixture
def cloud():
    fake = FakeCloud()
    FakeAPI.cloud = fake
    with patch("custom_components.neakasa.account.NeakasaAPI", FakeAPI):
        yield fake
