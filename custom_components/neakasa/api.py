"""Client for the Neakasa cloud (an Alibaba Cloud IoT living platform app)."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
from datetime import datetime, timedelta
from typing import Any

from aiohttp import ClientError, ClientTimeout

from .api_encryption import APIEncryption
from .gateway import GatewayRequest, build_api_request, build_form_request

# Neakasa cloud API. The login flow and request encryption were originally
# written by @timniklas for the first version of this integration.

REQUEST_TIMEOUT = ClientTimeout(total=30)
# The IoT gateway timeouts of the Alibaba Cloud SDK this replaces.
GATEWAY_TIMEOUT = ClientTimeout(total=30, sock_connect=5, sock_read=10)
DEVICE_PAGE_SIZE = 50
MAX_DEVICE_PAGES = 20


class APIAuthError(Exception):
    """Authentication with the cloud failed."""


class APIInvalidCredentials(APIAuthError):
    """The cloud rejected the username or password."""


class APIConnectionError(Exception):
    """The cloud could not be reached or returned an error."""


class APISessionExpired(APIConnectionError):
    """The IoT session is no longer valid; logging in again fixes it."""


def _parse_json(body: bytes) -> Any:
    """Parse a reply body; an empty body gives None. Raises ValueError."""
    return json.loads(body) if body.strip() else None


def _message(response: dict[str, Any], *keys: str) -> str:
    """Return the first error message found in a cloud response."""
    for key in keys or ("message",):
        value = response.get(key)
        if isinstance(value, str) and value:
            return value
    data = response.get("data")
    if isinstance(data, dict) and isinstance(data.get("message"), str):
        return data["message"]
    return "unknown error"


class NeakasaAPI:
    def __init__(
        self,
        session,
        app_key: str = "32715650",
        app_secret: str = "698ee0ef531c3df2ddded87563643860",
        language="en-US",
    ) -> None:
        self._app_key = app_key
        self._app_secret = app_secret
        self._language = language
        self._session = session
        self._encryption = APIEncryption()
        self.connected: bool = False
        self._iotToken: str | None = None

    async def connect(self, username: str, password: str, firstRun: bool = True):
        if not self.connected:
            await self._loadBaseUrlByAccount(username)
            await self.loadAuthTokens(username, password)
            await self._loadRegionData()
            vid = await self._getVid()
            self._sid = await self._getSidByVid(vid)
        try:
            self._iotToken = await self._getIotTokenBySid(self._sid)
            self.connected = True
        except APIAuthError:
            if firstRun:
                await self.connect(username, password, False)
            else:
                raise

    # ------------------------------------------------------------------
    # Neakasa account server (plain HTTPS + JSON)
    # ------------------------------------------------------------------

    def _signed_headers(self) -> dict[str, str]:
        timestamp = str(int(time.time()))
        signature_raw = hmac.new(
            self._app_secret.encode(),
            (self._app_key + timestamp).encode(),
            digestmod=hashlib.sha256,
        )
        signature = base64.b64encode(signature_raw.digest()).decode("utf-8")
        return {
            "Request-Id": signature,
            "Appid": self._app_key,
            "Timestamp": timestamp,
            "Sign": signature,
        }

    async def _account_request(self, method: str, url: str, **kwargs) -> dict[str, Any]:
        try:
            async with self._session.request(method, url, timeout=REQUEST_TIMEOUT, **kwargs) as response:
                data = _parse_json(await response.read())
                status = response.status
        except (ClientError, TimeoutError, ValueError) as exc:
            raise APIConnectionError("Error connecting to api.") from exc
        if not isinstance(data, dict):
            raise APIConnectionError(f"Unexpected reply from the account server (HTTP {status})")
        return data

    async def _loadBaseUrlByAccount(self, username: str):
        response_json = await self._account_request(
            "GET",
            "https://global.genhigh.com/global/baseurl/account",
            params={"account": hashlib.md5(username.encode()).hexdigest()},
            headers=self._signed_headers(),
        )
        if response_json.get("code") != 0:
            raise APIInvalidCredentials(f"Unknown account (code {response_json.get('code')})")
        self.baseurl = response_json["data"]["web"]

    async def loadAuthTokens(self, username: str, password: str):
        response_json = await self._account_request(
            "POST",
            self.baseurl + "/login/user",
            json={
                "product_id": "a123nCqsrQm3vEbt",
                "system": 2,
                "system_version": "Android14,SDK:34",
                "system_number": (
                    "GOOGLE_sdk_gphone64_x86_64-userdebug 14 UE1A.230829.050 12077443 dev-keys_sdk_gphone64_x86_64"
                ),
                "app_version": "2.0.9",
                "account": username,
                "type": 3,
                # the app hashes the password twice
                "password": hashlib.md5(hashlib.md5(password.encode()).hexdigest().encode()).hexdigest(),
            },
            headers=self._signed_headers(),
        )
        if response_json.get("code") != 0:
            raise APIInvalidCredentials(f"Login rejected (code {response_json.get('code')})")
        self._ali_authentication_token = response_json["data"]["user_info"]["ali_authentication_token"]
        await self._encryption.decodeLoginToken(response_json["data"]["login_token"])

    async def getRecords(self, deviceName: str):
        """Return the cat list and usage records of the last 7 days."""
        timestamp = int(time.time())
        response_json = await self._account_request(
            "GET",
            self.baseurl + "/catbox/record",
            params={
                "user_id": self._encryption.userid,
                "device_name": deviceName,
                "bind_status": 2,
                "start_time": int((datetime.fromtimestamp(timestamp) - timedelta(days=7)).timestamp()),
                "end_time": timestamp,
            },
            headers={
                "Request-Id": self._signed_headers()["Request-Id"],
                "Token": str(await self._encryption.getToken()),
                "Uid": self._encryption.uid,
                "Accept-Language": "en",
            },
        )
        if response_json.get("code") != 0:
            raise APIConnectionError("Error getting records: " + _message(response_json))
        return response_json["data"]

    # ------------------------------------------------------------------
    # Alibaba Cloud IoT API gateway
    # ------------------------------------------------------------------

    async def _send(self, request: GatewayRequest) -> dict[str, Any]:
        path = request.url.split("/", 3)[-1]
        try:
            async with self._session.post(
                request.url, data=request.body, headers=request.headers, timeout=GATEWAY_TIMEOUT
            ) as response:
                data = _parse_json(await response.read())
                status = response.status
                # The gateway rejects requests (signature, clock skew, throttling)
                # with an empty body and the reason in this header.
                gateway_error = response.headers.get("X-Ca-Error-Message")
        except (ClientError, TimeoutError, ValueError) as exc:
            raise APIConnectionError(f"Error calling /{path}: {type(exc).__name__}") from exc
        if not isinstance(data, dict):
            reason = f": {gateway_error}" if gateway_error else ""
            raise APIConnectionError(f"Error calling /{path}: HTTP {status}{reason}")
        return data

    async def _iot_request(
        self,
        path: str,
        api_ver: str,
        params: dict[str, Any],
        domain: str | None = None,
        with_token: bool = True,
    ) -> dict[str, Any]:
        if with_token and not self.connected:
            raise APISessionExpired("api not connected")
        request = build_api_request(
            domain or self.apiGatewayEndpoint,
            path,
            self._app_key,
            self._app_secret,
            api_ver,
            params,
            iot_token=self._iotToken if with_token else None,
            language=self._language,
        )
        return await self._send(request)

    async def _form_request(
        self, path: str, fields: dict[str, Any], headers: dict[str, str] | None = None
    ) -> dict[str, Any]:
        request = build_form_request(self.oaApiGatewayEndpoint, path, self._app_key, self._app_secret, fields, headers)
        return await self._send(request)

    def _check_response(self, response_data: dict[str, Any], what: str) -> None:
        """Raise the matching error for a failed IoT call."""
        if response_data.get("code") == 200:
            return
        message = _message(response_data)
        if "identityId is blank" in message or response_data.get("code") == 401:
            self.connected = False
            raise APISessionExpired(f"Error {what}: {message}")
        raise APIConnectionError(f"Error {what}: {message}")

    async def _loadRegionData(self):
        response_data = await self._iot_request(
            "/living/account/region/get",
            "1.0.2",
            {"authCode": self._ali_authentication_token, "type": "THIRD_AUTHCODE"},
            domain="cn-shanghai.api-iot.aliyuncs.com",
            with_token=False,
        )
        if response_data.get("code") != 200:
            raise APIConnectionError("Error loading region data: " + _message(response_data))
        self.oaApiGatewayEndpoint = response_data["data"]["oaApiGatewayEndpoint"]
        self.apiGatewayEndpoint = response_data["data"]["apiGatewayEndpoint"]

    async def _getVid(self):
        body = {
            "request": {
                "context": {"appKey": self._app_key},
                "config": {"version": 0, "lastModify": 0},
                "device": {},
            }
        }
        response_data = await self._form_request("/api/prd/connect.json", body)
        if response_data.get("success") != "true":
            raise APIConnectionError("Error getting vid.")
        if response_data["data"].get("successful") != "true":
            raise APIConnectionError("Error getting vid: " + _message(response_data))
        return response_data["data"]["vid"]

    async def _getSidByVid(self, vid: str):
        body = {
            "loginByOauthRequest": {
                "authCode": self._ali_authentication_token,
                "oauthPlateform": 23,
                "oauthAppKey": self._app_key,
                "riskControlInfo": {},
            }
        }
        response_data = await self._form_request("/api/prd/loginbyoauth.json", body, {"Vid": vid})
        if response_data.get("success") != "true":
            raise APIAuthError("Error getting sid: " + _message(response_data, "errorMsg"))
        if response_data["data"].get("successful") != "true":
            raise APIAuthError("Error getting sid: " + _message(response_data))
        return response_data["data"]["data"]["loginSuccessResult"]["sid"]

    async def _getIotTokenBySid(self, sid: str):
        response_data = await self._iot_request(
            "/account/createSessionByAuthCode",
            "1.0.4",
            {"request": {"authCode": sid, "accountType": "OA_SESSION", "appKey": self._app_key}},
            with_token=False,
        )
        if response_data.get("code") != 200:
            self.connected = False
            raise APIAuthError("Error getting iot token: " + _message(response_data))
        return response_data["data"]["iotToken"]

    async def getDevices(self) -> list[dict[str, Any]]:
        """Return every device bound to the account, across all pages."""
        devices: list[dict[str, Any]] = []
        for page in range(1, MAX_DEVICE_PAGES + 1):
            response_data = await self._iot_request(
                "/uc/listBindingByAccount",
                "1.0.8",
                {"pageSize": DEVICE_PAGE_SIZE, "thingType": "DEVICE", "nodeType": "DEVICE", "pageNo": page},
            )
            self._check_response(response_data, "getting devices")
            batch = (response_data.get("data") or {}).get("data") or []
            devices.extend(batch)
            if len(batch) < DEVICE_PAGE_SIZE:
                break
        return devices

    async def getDeviceProperties(self, iotId: str):
        response_data = await self._iot_request("/thing/properties/get", "1.0.4", {"iotId": iotId})
        self._check_response(response_data, "getting device properties")
        return response_data["data"]

    async def setDeviceProperties(self, iotId: str, items: dict[str, Any]):
        response_data = await self._iot_request("/thing/properties/set", "1.0.4", {"items": items, "iotId": iotId})
        self._check_response(response_data, "setting device properties")

    async def _invokeService(self, iotId: str, identifier: str, args: dict[str, Any]):
        response_data = await self._iot_request(
            "/thing/service/invoke",
            "1.0.5",
            {"args": args, "identifier": identifier, "iotId": iotId},
        )
        self._check_response(response_data, "invoking service")

    async def cleanNow(self, iotId: str):
        await self._invokeService(iotId, "cleanNow", {"bStartClean": 1})

    async def sandLeveling(self, iotId: str):
        await self._invokeService(iotId, "sandLeveling", {"bStartLeveling": 1})
