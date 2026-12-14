"""Client for the Neakasa cloud (an Alibaba Cloud IoT living platform app)."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
from datetime import timedelta
from typing import Any

from aiohttp import ClientError, ClientSession, ClientTimeout

from .crypto import AccountSession
from .gateway import GatewayRequest, build_api_request, build_form_request

# The Neakasa app's credentials for the Alibaba Cloud IoT platform.
APP_KEY = "32715650"
APP_SECRET = "698ee0ef531c3df2ddded87563643860"

REQUEST_TIMEOUT = ClientTimeout(total=30)
# The IoT gateway timeouts of the Alibaba Cloud SDK this replaces.
GATEWAY_TIMEOUT = ClientTimeout(total=30, sock_connect=5, sock_read=10)
DEVICE_PAGE_SIZE = 50
MAX_DEVICE_PAGES = 20
RECORDS_PERIOD = timedelta(days=7)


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
    """One signed-in session with the Neakasa cloud.

    Signing in takes several steps across two services. The Neakasa account
    server checks the username and password and returns an authorization
    code for Alibaba Cloud's IoT platform, which hosts the devices. That
    code is traded for an OA session id, and the session id for the IoT
    token that every device call carries.
    """

    def __init__(
        self,
        session: ClientSession,
        app_key: str = APP_KEY,
        app_secret: str = APP_SECRET,
        language: str = "en-US",
    ) -> None:
        self._session = session
        self._app_key = app_key
        self._app_secret = app_secret
        self._language = language
        self.connected = False
        self._iot_token: str | None = None
        self._account: AccountSession | None = None

    async def connect(self, username: str, password: str) -> None:
        """Sign in; raises APIInvalidCredentials if the cloud rejects the login."""
        # The IoT session is occasionally refused right after a fresh sign-in;
        # signing in once more is enough.
        for attempt in (1, 2):
            await self._sign_in(username, password)
            try:
                self._iot_token = await self._create_iot_session()
            except APIInvalidCredentials:
                raise
            except APIAuthError:
                if attempt == 2:
                    raise
            else:
                self.connected = True
                return

    async def _sign_in(self, username: str, password: str) -> None:
        self.baseurl = await self._find_account_server(username)
        await self._log_in_to_account(username, password)
        await self._find_gateways()
        self._oa_session_id = await self._open_oa_session(await self._register_oa_client())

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

    async def _find_account_server(self, username: str) -> str:
        """The account server for this account's region."""
        reply = await self._account_request(
            "GET",
            "https://global.genhigh.com/global/baseurl/account",
            params={"account": hashlib.md5(username.encode()).hexdigest()},
            headers=self._signed_headers(),
        )
        if reply.get("code") != 0:
            raise APIInvalidCredentials(f"Unknown account (code {reply.get('code')})")
        return reply["data"]["web"]

    async def _log_in_to_account(self, username: str, password: str) -> None:
        # The app identifies itself as Neakasa app 2.0.9 on Android 14 and
        # sends md5(md5(password)).
        password_hash = hashlib.md5(hashlib.md5(password.encode()).hexdigest().encode()).hexdigest()
        reply = await self._account_request(
            "POST",
            f"{self.baseurl}/login/user",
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
                "password": password_hash,
            },
            headers=self._signed_headers(),
        )
        if reply.get("code") != 0:
            raise APIInvalidCredentials(f"Login rejected (code {reply.get('code')})")
        self._iot_auth_code = reply["data"]["user_info"]["ali_authentication_token"]
        self._account = AccountSession.from_login_token(reply["data"]["login_token"])

    async def get_records(self, device_name: str) -> dict[str, Any]:
        """The cats and the litter box visits of the last 7 days."""
        if self._account is None:
            raise APISessionExpired("not signed in")
        now = int(time.time())
        reply = await self._account_request(
            "GET",
            f"{self.baseurl}/catbox/record",
            params={
                "user_id": self._account.user_id,
                "device_name": device_name,
                "bind_status": 2,
                "start_time": now - int(RECORDS_PERIOD.total_seconds()),
                "end_time": now,
            },
            headers={
                "Request-Id": self._signed_headers()["Request-Id"],
                "Token": self._account.request_token(),
                "Uid": self._account.encrypted_user_id,
                "Accept-Language": "en",
            },
        )
        if reply.get("code") != 0:
            raise APIConnectionError("Error getting records: " + _message(reply))
        return reply["data"]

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
            iot_token=self._iot_token if with_token else None,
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

    async def _find_gateways(self) -> None:
        """Look up the region's gateways for OA logins and IoT calls."""
        reply = await self._iot_request(
            "/living/account/region/get",
            "1.0.2",
            {"authCode": self._iot_auth_code, "type": "THIRD_AUTHCODE"},
            domain="cn-shanghai.api-iot.aliyuncs.com",
            with_token=False,
        )
        if reply.get("code") != 200:
            raise APIConnectionError("Error loading region data: " + _message(reply))
        self.oaApiGatewayEndpoint = reply["data"]["oaApiGatewayEndpoint"]
        self.apiGatewayEndpoint = reply["data"]["apiGatewayEndpoint"]

    async def _register_oa_client(self) -> str:
        """Register this client with the OA service; returns its vid."""
        reply = await self._form_request(
            "/api/prd/connect.json",
            {
                "request": {
                    "context": {"appKey": self._app_key},
                    "config": {"version": 0, "lastModify": 0},
                    "device": {},
                }
            },
        )
        data = reply.get("data") or {}
        if reply.get("success") != "true" or data.get("successful") != "true":
            raise APIConnectionError("Error registering the client: " + _message(reply))
        return data["vid"]

    async def _open_oa_session(self, vid: str) -> str:
        """Trade the authorization code for an OA session id."""
        reply = await self._form_request(
            "/api/prd/loginbyoauth.json",
            {
                "loginByOauthRequest": {
                    "authCode": self._iot_auth_code,
                    "oauthPlateform": 23,
                    "oauthAppKey": self._app_key,
                    "riskControlInfo": {},
                }
            },
            {"Vid": vid},
        )
        data = reply.get("data") or {}
        if reply.get("success") != "true" or data.get("successful") != "true":
            raise APIAuthError("Error opening the OA session: " + _message(reply, "errorMsg"))
        return data["data"]["loginSuccessResult"]["sid"]

    async def _create_iot_session(self) -> str:
        """Trade the OA session id for the IoT token."""
        reply = await self._iot_request(
            "/account/createSessionByAuthCode",
            "1.0.4",
            {"request": {"authCode": self._oa_session_id, "accountType": "OA_SESSION", "appKey": self._app_key}},
            with_token=False,
        )
        if reply.get("code") != 200:
            self.connected = False
            raise APIAuthError("Error creating the IoT session: " + _message(reply))
        return reply["data"]["iotToken"]

    async def get_devices(self) -> list[dict[str, Any]]:
        """Every device bound to the account, across all pages."""
        devices: list[dict[str, Any]] = []
        for page in range(1, MAX_DEVICE_PAGES + 1):
            reply = await self._iot_request(
                "/uc/listBindingByAccount",
                "1.0.8",
                {"pageSize": DEVICE_PAGE_SIZE, "thingType": "DEVICE", "nodeType": "DEVICE", "pageNo": page},
            )
            self._check_response(reply, "getting devices")
            batch = (reply.get("data") or {}).get("data") or []
            devices.extend(batch)
            if len(batch) < DEVICE_PAGE_SIZE:
                break
        return devices

    async def get_device_properties(self, iot_id: str) -> dict[str, Any]:
        reply = await self._iot_request("/thing/properties/get", "1.0.4", {"iotId": iot_id})
        self._check_response(reply, "getting device properties")
        return reply["data"]

    async def set_device_properties(self, iot_id: str, items: dict[str, Any]) -> None:
        reply = await self._iot_request("/thing/properties/set", "1.0.4", {"items": items, "iotId": iot_id})
        self._check_response(reply, "setting device properties")

    async def _invoke_service(self, iot_id: str, service: str, args: dict[str, Any]) -> None:
        reply = await self._iot_request(
            "/thing/service/invoke",
            "1.0.5",
            {"args": args, "identifier": service, "iotId": iot_id},
        )
        self._check_response(reply, "invoking service")

    async def clean_now(self, iot_id: str) -> None:
        await self._invoke_service(iot_id, "cleanNow", {"bStartClean": 1})

    async def level_litter(self, iot_id: str) -> None:
        await self._invoke_service(iot_id, "sandLeveling", {"bStartLeveling": 1})
