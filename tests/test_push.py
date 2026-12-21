"""Live updates over MQTT, against a stand-in broker."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import time
from dataclasses import dataclass
from datetime import timedelta
from unittest.mock import patch

import aiomqtt
import pytest
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import MockConfigEntry, async_fire_time_changed

from custom_components.neakasa.const import CONF_LIVE_UPDATES, DOMAIN
from custom_components.neakasa.push import _tls_context, broker_credentials, parse_push

from .conftest import PASSWORD, USERNAME


@dataclass
class Message:
    topic: str
    payload: bytes


class FakeBroker:
    """An aiomqtt.Client stand-in: answers the bind, then delivers what a test queues."""

    instances: list[FakeBroker] = []
    bind_code = 200

    def __init__(self, **kwargs) -> None:
        self.kwargs = kwargs
        self.subscribed: list[str] = []
        self.published: list[tuple[str, dict]] = []
        self.queue: asyncio.Queue = asyncio.Queue()
        FakeBroker.instances.append(self)

    async def __aenter__(self) -> FakeBroker:
        return self

    async def __aexit__(self, *args) -> None:
        return None

    async def subscribe(self, topic: str, qos: int = 0) -> None:
        self.subscribed.append(topic)

    async def publish(self, topic: str, payload: bytes, qos: int = 0) -> None:
        body = json.loads(payload)
        self.published.append((topic, body))
        reply = {"id": body["id"], "code": FakeBroker.bind_code}
        self.queue.put_nowait(Message("/sys/pk/dn/app/down/account/bind_reply", json.dumps(reply).encode()))

    def push(self, device_name: str, items: dict) -> None:
        body = {"params": {"deviceName": device_name, "items": items}}
        self.queue.put_nowait(Message("/sys/pk/dn/app/down/thing/properties", json.dumps(body).encode()))

    @property
    def messages(self):
        return self._messages()

    async def _messages(self):
        while True:
            message = await self.queue.get()
            if isinstance(message, Exception):
                raise message
            yield message


@pytest.fixture
def broker():
    FakeBroker.instances = []
    FakeBroker.bind_code = 200
    with patch("custom_components.neakasa.push.aiomqtt.Client", FakeBroker):
        yield FakeBroker


async def _wait_for(condition, timeout: float = 5) -> None:
    deadline = time.monotonic() + timeout
    while not condition():
        assert time.monotonic() < deadline, "timed out"
        await asyncio.sleep(0.01)


async def _setup(hass: HomeAssistant, live: bool) -> MockConfigEntry:
    entry = MockConfigEntry(
        domain=DOMAIN,
        version=2,
        unique_id=USERNAME.lower(),
        data={CONF_USERNAME: USERNAME, CONF_PASSWORD: PASSWORD},
        options={CONF_LIVE_UPDATES: live},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


def test_broker_credentials() -> None:
    identity = {"productKey": "pk", "deviceName": "dn", "deviceSecret": "secret"}
    credentials = broker_credentials(identity, "eu-central-1.api-iot.aliyuncs.com")
    assert credentials["hostname"] == "pk.iot-as-mqtt.eu-central-1.aliyuncs.com"
    assert credentials["identifier"] == "dn&pk|securemode=2,signmethod=hmacsha1,ext=1|"
    assert credentials["username"] == "dn&pk"
    assert credentials["topic_prefix"] == "/sys/pk/dn"
    expected = hmac.new(b"secret", b"clientIddn&pkdeviceNamednproductKeypk", hashlib.sha1).hexdigest().upper()
    assert credentials["password"] == expected


def test_parse_push() -> None:
    body = json.dumps({"params": {"deviceName": "box", "items": {"Sand": {"value": {"percent": 3}}}}}).encode()
    assert parse_push("/sys/pk/dn/app/down/thing/properties", body) == ("box", {"Sand": {"value": {"percent": 3}}})
    assert parse_push("/sys/pk/dn/app/down/thing/events", body) is None
    assert parse_push("/sys/pk/dn/app/down/thing/properties", b"not json") is None
    assert parse_push("/sys/pk/dn/app/down/thing/properties", b'{"params": {"items": {}}}') is None


def test_tls_context_trusts_the_broker_root() -> None:
    context = _tls_context()
    assert any(cert["subject"][-1][0][1] == "GlobalSign Root CA" for cert in context.get_ca_certs())


async def test_off_by_default(hass: HomeAssistant, cloud, broker) -> None:
    entry = await _setup(hass, live=False)
    assert entry.runtime_data.push is None
    assert not broker.instances


async def test_live_updates(hass: HomeAssistant, cloud, broker) -> None:
    entry = await _setup(hass, live=True)
    push = entry.runtime_data.push
    await _wait_for(lambda: push.connected)
    client = broker.instances[0]
    assert client.kwargs["hostname"] == "pk.iot-as-mqtt.eu-central-1.aliyuncs.com"
    assert client.kwargs["port"] == 1883
    assert client.subscribed == ["/sys/pk/dn/app/down/#"]
    topic, bind = client.published[0]
    assert topic == "/sys/pk/dn/app/up/account/bind"
    assert bind["params"] == {"iotToken": "token-1"}

    client.push("box-two", {"Sand": {"time": 1, "value": {"percent": 33, "level": 1}}})
    await _wait_for(lambda: hass.states.get("sensor.box_two_litter_level").state == "33")
    assert hass.states.get("sensor.box_one_litter_level").state == "80"
    assert hass.states.get("sensor.box_two_litter_amount").state == "moderate"
    # A push doesn't put the next poll off; frequent pushes would stop it.
    box_two = entry.runtime_data.coordinators["iot-2"]
    scheduled = box_two._unsub_refresh
    client.push("box-two", {"Sand": {"time": 2, "value": {"percent": 34, "level": 1}}})
    await _wait_for(lambda: hass.states.get("sensor.box_two_litter_level").state == "34")
    assert box_two._unsub_refresh is scheduled

    # A new visit: the history is read again for the visit's record.
    coordinator = entry.runtime_data.coordinators["iot-1"]
    calls = len(cloud.records_calls)
    cat_left = {"time": 1733579999000, "value": {"stayTime": 50, "needClean": 1}}
    cloud.properties["iot-1"]["catLeft"] = cat_left  # the cloud keeps what the box reported
    client.push("box-one", {"catLeft": cat_left})
    # The refresh waits out the cooldown of the one made on connecting.
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=11))
    await _wait_for(lambda: len(cloud.records_calls) > calls)
    await hass.async_block_till_done()
    assert coordinator.data.lastUse == 1733579999000
    assert hass.states.get("binary_sensor.box_one_needs_cleaning").state == "on"

    assert await hass.config_entries.async_unload(entry.entry_id)
    assert not push.connected


async def test_live_updates_reconnect(hass: HomeAssistant, cloud, broker) -> None:
    with patch("custom_components.neakasa.push.INITIAL_BACKOFF", 0):
        entry = await _setup(hass, live=True)
        push = entry.runtime_data.push
        await _wait_for(lambda: push.connected)
        broker.instances[0].queue.put_nowait(aiomqtt.MqttError("connection lost"))
        await _wait_for(lambda: len(broker.instances) == 2 and push.connected)
        assert await hass.config_entries.async_unload(entry.entry_id)


async def test_refused_bind_renews_the_token(hass: HomeAssistant, cloud, broker) -> None:
    broker.bind_code = 401
    with patch("custom_components.neakasa.push.INITIAL_BACKOFF", 0):
        entry = await _setup(hass, live=True)
        await _wait_for(lambda: cloud.renewals >= 1)
        broker.bind_code = 200
        await _wait_for(lambda: entry.runtime_data.push.connected)
        _, bind = broker.instances[-1].published[0]
        assert bind["params"]["iotToken"].startswith("renewed-")
        # renewed, not signed in again
        assert cloud.logins == 1
        assert await hass.config_entries.async_unload(entry.entry_id)
