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
    {"iotId": "iot-1", "deviceName": "box-one", "categoryKey": "CatLitter", "owned": 1},
    {"iotId": "iot-2", "deviceName": "box-two", "categoryKey": "CatLitter", "owned": 0},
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
    "catLeft": {"value": {"stayTime": 42, "needClean": 0}, "time": 1733579520000},
    "latestAddSandTime": {"value": "2024-12-01 10:00:00", "time": 1733043600000},
}

RECORDS = {
    "cat_list": [{"id": 7, "name": "Mia"}],
    "record_list": [
        {
            "record_id": 101,
            "type": 1,
            "cat_id": 7,
            "weight": 4.2,
            "unit": "kg",
            "start_time": 1733579400,
            "end_time": 1733579520,
        },
        {
            "record_id": 100,
            "type": 1,
            "cat_id": 7,
            "weight": 4.1,
            "unit": "kg",
            "start_time": 1733500000,
            "end_time": 1733500100,
        },
        {
            "record_id": 55,
            "type": 2,
            "cat_id": 0,
            "weight": 20,
            "unit": "",
            "start_time": 1733500200,
            "end_time": 1733500300,
        },
    ],
}

CATS = [
    {"id": 7, "name": "Mia", "weight": 4.0, "unit": "kg", "avatar": "https://example.com/mia.jpg", "path": "mia.jpg"}
]


class FakeCloud:
    """State of the fake cloud, shared by every FakeAPI instance."""

    def __init__(self) -> None:
        self.password = PASSWORD
        self.devices = copy.deepcopy(DEVICES)
        self.properties = {d["iotId"]: copy.deepcopy(PROPERTIES) for d in DEVICES}
        self.records = copy.deepcopy(RECORDS)
        self.cats: list[dict[str, Any]] | Exception = copy.deepcopy(CATS)
        self.logins = 0
        self.renewals = 0
        self.fail_renew: Exception | None = None
        self.records_calls: list[tuple[str, int, int]] = []
        self.cat_weights: list[tuple[str, int, int, float, str]] = []
        self.fail_connect: Exception | None = None
        self.set_calls: list[tuple[str, dict[str, Any]]] = []
        self.services: list[tuple[str, str]] = []


class FakeAPI:
    cloud: FakeCloud

    apiGatewayEndpoint = "eu-central-1.api-iot.aliyuncs.com"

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
        self._iot_token = f"token-{self.cloud.logins}"

    async def renew_iot_session(self) -> None:
        if self.cloud.fail_renew is not None:
            raise self.cloud.fail_renew
        self.cloud.renewals += 1
        self.connected = True
        self._iot_token = f"renewed-{self.cloud.renewals}"

    def export_session(self):
        return {"iot_token": self._iot_token} if self.connected else None

    def restore_session(self, saved):
        if not saved.get("iot_token"):
            return False
        self._iot_token = saved["iot_token"]
        self.connected = True
        return True

    @property
    def iot_token(self):
        return self._iot_token

    async def get_push_identity(self):
        return {"productKey": "pk", "deviceName": "dn", "deviceSecret": "secret"}

    async def get_devices(self):
        return copy.deepcopy(self.cloud.devices)

    async def get_device_properties(self, iot_id: str):
        return copy.deepcopy(self.cloud.properties[iot_id])

    async def get_records(self, device_name: str, bind: int, days: int):
        self.cloud.records_calls.append((device_name, bind, days))
        return copy.deepcopy(self.cloud.records)

    async def get_cats(self, device_name: str, bind: int):
        if isinstance(self.cloud.cats, Exception):
            raise self.cloud.cats
        return copy.deepcopy(self.cloud.cats)

    async def set_cat_weight(self, device_name, bind, cat_id, weight, unit, zone):
        self.cloud.cat_weights.append((device_name, bind, cat_id, weight, unit))
        for cat in self.cloud.cats:
            if cat["id"] == cat_id:
                cat["weight"], cat["unit"] = weight, unit

    async def set_device_properties(self, iot_id: str, items: dict[str, Any]):
        self.cloud.set_calls.append((iot_id, items))
        # The box reports a changed setting back, even one it had left out.
        for key, value in items.items():
            self.cloud.properties[iot_id].setdefault(key, {})["value"] = value

    async def clean_now(self, iot_id: str):
        self.cloud.services.append((iot_id, "clean"))

    async def level_litter(self, iot_id: str):
        self.cloud.services.append((iot_id, "level"))

    async def stop_cleaning(self, iot_id: str):
        self.cloud.services.append((iot_id, "stop_cleaning"))

    async def stop_leveling(self, iot_id: str):
        self.cloud.services.append((iot_id, "stop_leveling"))

    async def calibrate_litter(self, iot_id: str, percent: int):
        self.cloud.services.append((iot_id, f"calibrate {percent}"))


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
