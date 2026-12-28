"""Live updates: the cloud pushes property changes over MQTT.

The Neakasa app keeps an MQTT connection to the Alibaba Cloud IoT broker
of the account's region and receives each property a device reports.
This does the same:

1. ``/app/aepauth/handle`` gives a short-lived (productKey, deviceName,
   deviceSecret) with which the client connects as the app does.
2. The client subscribes to its ``/sys/<pk>/<dn>/app/down/#`` topics and
   binds the connection to the account by publishing the IoT token on
   ``/app/up/account/bind``.
3. Property changes then arrive on ``.../thing/properties`` topics.

The protocol details come from roquerodrigo/neakasa-litterbox-sdk, Copyright (c)
2026 Rodrigo Roque, MIT license (see THIRD_PARTY_NOTICES).
Polling continues alongside, so a dropped connection only delays updates.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import ssl
import time
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any

import aiomqtt
import certifi
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback

from .account import NeakasaAccount
from .api import APIInvalidCredentials, APISessionExpired
from .const import _LOGGER, DOMAIN
from .coordinator import NeakasaCoordinator

# The broker's chain ends at GlobalSign Root CA (R1), which current trust
# stores no longer carry. It is valid until 2028-01-28.
BROKER_ROOT_CA = Path(__file__).parent / "certs" / "globalsign_root_ca_r1.pem"
# The app's broker speaks TLS on 1883, not 8883.
BROKER_PORT = 1883
CLIENT_ID_SUFFIX = "|securemode=2,signmethod=hmacsha1,ext=1|"
KEEPALIVE = 60  # seconds
BIND_TIMEOUT = 15  # seconds

INITIAL_BACKOFF = 5  # seconds
MAX_BACKOFF = 300
# A connection that lasted this long resets the backoff.
STABLE_AFTER = 60


def _tls_context() -> ssl.SSLContext:
    """A verifying TLS context that also trusts the broker's root (file I/O)."""
    context = ssl.create_default_context(cafile=certifi.where())
    context.load_verify_locations(cafile=str(BROKER_ROOT_CA))
    return context


def broker_credentials(identity: dict[str, str], api_gateway: str) -> dict[str, Any]:
    """MQTT host, client id, username and password for a push identity."""
    product_key, device_name = identity["productKey"], identity["deviceName"]
    region = api_gateway.split(".api-iot.aliyuncs.com", 1)[0]
    client = f"{device_name}&{product_key}"
    password = (
        hmac.new(
            identity["deviceSecret"].encode(),
            f"clientId{client}deviceName{device_name}productKey{product_key}".encode(),
            hashlib.sha1,
        )
        .hexdigest()
        .upper()
    )
    return {
        "hostname": f"{product_key}.iot-as-mqtt.{region}.aliyuncs.com",
        "identifier": client + CLIENT_ID_SUFFIX,
        "username": client,
        "password": password,
        "topic_prefix": f"/sys/{product_key}/{device_name}",
    }


def parse_push(topic: str, payload: bytes) -> tuple[str, dict[str, Any]] | None:
    """The device name and property items of a property push, else None."""
    if "/thing/properties" not in topic:
        return None
    try:
        body = json.loads(payload)
    except ValueError:
        return None
    params = body.get("params") if isinstance(body, dict) else None
    if not isinstance(params, dict):
        return None
    device_name, items = params.get("deviceName"), params.get("items")
    if not isinstance(device_name, str) or not isinstance(items, dict):
        return None
    return device_name, items


class NeakasaPush:
    """Keeps the live update connection of one account open."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry,
        account: NeakasaAccount,
        coordinators: Callable[[], list[NeakasaCoordinator]],
    ) -> None:
        self._hass = hass
        self._entry = entry
        self._account = account
        self._coordinators = coordinators
        self._task: asyncio.Task[None] | None = None
        self._renew_token = False
        self.connected = False

    @callback
    def async_start(self) -> None:
        if self._task is None:
            self._task = self._entry.async_create_background_task(
                self._hass, self._run(), name=f"{DOMAIN} live updates"
            )

    async def async_stop(self) -> None:
        task, self._task = self._task, None
        if task is not None:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
        self.connected = False

    @callback
    def async_restart(self) -> None:
        """Reconnect, for example after the session was taken back."""
        if self._task is None:
            return

        async def restart() -> None:
            await self.async_stop()
            self.async_start()

        self._hass.async_create_task(restart())

    async def _run(self) -> None:
        backoff = INITIAL_BACKOFF
        failures = 0
        loop = asyncio.get_running_loop()
        while True:
            started = loop.time()
            try:
                await self._connection()
                reason = "the connection closed"
            except APIInvalidCredentials:
                # Reauthentication is up to the user; don't retry the password.
                _LOGGER.warning("Live updates for %s stopped: the login was rejected", self._account.masked_username)
                self.connected = False
                return
            except (aiomqtt.MqttError, OSError, TimeoutError, ValueError) as err:
                reason = f"{type(err).__name__}: {err}"
            except Exception as err:  # noqa: BLE001 - never stop retrying; polling covers the gap
                reason = type(err).__name__
            self.connected = False
            if loop.time() - started >= STABLE_AFTER:
                backoff, failures = INITIAL_BACKOFF, 0
            failures += 1
            # One warning per outage; the retries after it are debug.
            log = _LOGGER.warning if failures == 1 else _LOGGER.debug
            log("Live updates for %s stopped (%s); retrying in %ss", self._account.masked_username, reason, backoff)
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, MAX_BACKOFF)

    async def _connection(self) -> None:
        # Never sign in from here: a sign-in signs the app out, and a broker
        # that keeps refusing would do it at every retry. The polling signs in
        # when it must; the next retry then uses that session.
        api = self._account.current_api if self._renew_token else None
        api = await self._account.async_get_api(stale=api, may_sign_in=False)
        self._renew_token = False
        try:
            identity = await api.get_push_identity()
        except APISessionExpired:
            api = await self._account.async_get_api(stale=api, may_sign_in=False)
            identity = await api.get_push_identity()
        broker = broker_credentials(identity, api.apiGatewayEndpoint or "")
        tls = await self._hass.async_add_executor_job(_tls_context)
        prefix = broker.pop("topic_prefix")
        async with aiomqtt.Client(
            port=BROKER_PORT,
            tls_context=tls,
            keepalive=KEEPALIVE,
            clean_session=True,
            **broker,
        ) as client:
            await client.subscribe(f"{prefix}/app/down/#", qos=1)
            await self._bind(client, prefix, broker["username"], api.iot_token or "")
            self.connected = True
            _LOGGER.info("Live updates for %s connected", self._account.masked_username)
            # Changes made while disconnected weren't pushed.
            for coordinator in self._coordinators():
                self._hass.async_create_task(coordinator.async_request_refresh(), eager_start=False)
            async for message in client.messages:
                self._handle(str(message.topic), message.payload)

    async def _bind(self, client: aiomqtt.Client, prefix: str, client_name: str, iot_token: str) -> None:
        """Tie the connection to the account, so its devices' pushes reach it."""
        request_id = uuid.uuid4().hex
        body = {
            "id": request_id,
            "system": {"version": "1.0", "time": str(int(time.time() * 1000))},
            "request": {"clientId": client_name},
            "params": {"iotToken": iot_token},
        }
        await client.publish(f"{prefix}/app/up/account/bind", json.dumps(body).encode(), qos=1)
        async with asyncio.timeout(BIND_TIMEOUT):
            async for message in client.messages:
                reply = _json(message.payload)
                if reply.get("id") != request_id:
                    self._handle(str(message.topic), message.payload)
                    continue
                if reply.get("code") != 200:
                    # An IoT token the broker refuses: renew it before the retry.
                    self._renew_token = True
                    raise ValueError(f"the account bind was refused (code {reply.get('code')})")
                return

    @callback
    def _handle(self, topic: str, payload: Any) -> None:
        push = parse_push(topic, payload if isinstance(payload, bytes) else str(payload).encode())
        if push is None:
            return
        device_name, items = push
        for coordinator in self._coordinators():
            if coordinator.device_name == device_name:
                coordinator.async_apply_push(items)
                return


def _json(payload: Any) -> dict[str, Any]:
    try:
        body = json.loads(payload)
    except (TypeError, ValueError):
        return {}
    return body if isinstance(body, dict) else {}
