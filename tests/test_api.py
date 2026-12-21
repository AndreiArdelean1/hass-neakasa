"""NeakasaAPI end to end against a mocked cloud, over Home Assistant's aiohttp session."""

from __future__ import annotations

import hashlib
import hmac
import json
from urllib.parse import parse_qsl

import pytest
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMocker, AiohttpClientMockResponse

from custom_components.neakasa.api import (
    APIAccountSessionExpired,
    APIConnectionError,
    APIInvalidCredentials,
    APISessionExpired,
    NeakasaAPI,
    bind_status,
    is_expired_account_session,
    is_expired_iot_session,
)
from custom_components.neakasa.crypto import APP_CIPHER

WEB = "https://web.example"
OA = "oa.example"
GATEWAY = "api.example"


def _login_token() -> str:
    return APP_CIPHER.encrypt("account-token@user-1@0123456789abcdef@fedcba9876543210")


@pytest.fixture
async def cloud_mock(aioclient_mock: AiohttpClientMocker) -> AiohttpClientMocker:
    aioclient_mock.get("https://global.genhigh.com/global/baseurl/account", json={"code": 0, "data": {"web": WEB}})
    aioclient_mock.post(
        f"{WEB}/login/user",
        json={
            "code": 0,
            "data": {"user_info": {"ali_authentication_token": "ali-auth"}, "login_token": _login_token()},
        },
    )
    aioclient_mock.post(
        "https://cn-shanghai.api-iot.aliyuncs.com/living/account/region/get",
        json={"code": 200, "data": {"oaApiGatewayEndpoint": OA, "apiGatewayEndpoint": GATEWAY}},
    )
    aioclient_mock.post(
        f"https://{OA}/api/prd/connect.json", json={"success": "true", "data": {"successful": "true", "vid": "vid-1"}}
    )
    aioclient_mock.post(
        f"https://{OA}/api/prd/loginbyoauth.json",
        json={"success": "true", "data": {"successful": "true", "data": {"loginSuccessResult": {"sid": "sid-1"}}}},
    )
    aioclient_mock.post(
        f"https://{GATEWAY}/account/createSessionByAuthCode", json={"code": 200, "data": {"iotToken": "iot-token"}}
    )
    return aioclient_mock


def _calls(mock: AiohttpClientMocker, path: str) -> list:
    return [call for call in mock.mock_calls if str(call[1]).split("?")[0].endswith(path)]


async def test_login_and_calls(hass: HomeAssistant, cloud_mock: AiohttpClientMocker) -> None:
    cloud_mock.post(f"https://{GATEWAY}/thing/properties/get", json={"code": 200, "data": {"Sand": {"value": 1}}})
    api = NeakasaAPI(async_get_clientsession(hass))
    await api.connect("me@example.com", "secret")
    assert api.connected
    assert api._iot_token == "iot-token"

    assert await api.get_device_properties("iot-1") == {"Sand": {"value": 1}}

    # IoT gateway call: signed, JSON body with the session token
    _, url, data, headers = _calls(cloud_mock, "/thing/properties/get")[0]
    assert str(url) == f"https://{GATEWAY}/thing/properties/get"
    body = json.loads(data)
    assert body["params"] == {"iotId": "iot-1"}
    assert body["request"] == {"apiVer": "1.0.4", "iotToken": "iot-token", "language": "en-US"}
    assert headers["host"] == GATEWAY
    assert headers["x-ca-key"] == "32715650"
    assert headers["x-ca-signature"]

    # The region call is made before there is a token
    region = json.loads(_calls(cloud_mock, "/living/account/region/get")[0][2])
    assert region["request"] == {"apiVer": "1.0.2", "language": "en-US"}
    assert region["params"] == {"authCode": "ali-auth", "type": "THIRD_AUTHCODE"}

    # OA login: form body, Vid header
    _, _, data, headers = _calls(cloud_mock, "/api/prd/loginbyoauth.json")[0]
    assert headers["Vid"] == "vid-1"
    assert headers["content-type"] == "application/x-www-form-urlencoded"
    fields = dict(parse_qsl(data.decode()))
    assert json.loads(fields["loginByOauthRequest"])["authCode"] == "ali-auth"


async def test_device_pages(hass: HomeAssistant, cloud_mock: AiohttpClientMocker) -> None:
    pages = iter([[{"iotId": str(i)} for i in range(50)], [{"iotId": "last"}]])

    async def page(method, url, data):
        return AiohttpClientMockResponse(method, url, json={"code": 200, "data": {"data": next(pages)}})

    cloud_mock.post(f"https://{GATEWAY}/uc/listBindingByAccount", side_effect=page)
    api = NeakasaAPI(async_get_clientsession(hass))
    await api.connect("me@example.com", "secret")
    devices = await api.get_devices()
    assert len(devices) == 51
    assert [json.loads(c[2])["params"]["pageNo"] for c in _calls(cloud_mock, "/uc/listBindingByAccount")] == [1, 2]


async def test_expired_session(hass: HomeAssistant, cloud_mock: AiohttpClientMocker) -> None:
    cloud_mock.post(f"https://{GATEWAY}/thing/properties/get", json={"code": 460, "message": "identityId is blank"})
    api = NeakasaAPI(async_get_clientsession(hass))
    await api.connect("me@example.com", "secret")
    with pytest.raises(APISessionExpired):
        await api.get_device_properties("iot-1")
    assert not api.connected


async def test_gateway_unreachable(hass: HomeAssistant, cloud_mock: AiohttpClientMocker) -> None:
    cloud_mock.post(f"https://{GATEWAY}/thing/properties/get", exc=TimeoutError())
    api = NeakasaAPI(async_get_clientsession(hass))
    await api.connect("me@example.com", "secret")
    with pytest.raises(APIConnectionError):
        await api.get_device_properties("iot-1")


async def test_gateway_rejection_with_empty_body(hass: HomeAssistant, cloud_mock: AiohttpClientMocker) -> None:
    cloud_mock.post(
        f"https://{GATEWAY}/thing/properties/get",
        status=400,
        text="",
        headers={"X-Ca-Error-Message": "Invalid Signature"},
    )
    api = NeakasaAPI(async_get_clientsession(hass))
    await api.connect("me@example.com", "secret")
    with pytest.raises(APIConnectionError, match="HTTP 400: Invalid Signature"):
        await api.get_device_properties("iot-1")


async def test_rejected_login(hass: HomeAssistant, aioclient_mock: AiohttpClientMocker) -> None:
    aioclient_mock.get("https://global.genhigh.com/global/baseurl/account", json={"code": 0, "data": {"web": WEB}})
    aioclient_mock.post(f"{WEB}/login/user", json={"code": 1001, "message": "wrong password"})
    api = NeakasaAPI(async_get_clientsession(hass))
    with pytest.raises(APIInvalidCredentials, match="code 1001"):
        await api.connect("me@example.com", "wrong")


@pytest.mark.parametrize(
    ("message", "expired"),
    [
        ("identityId is blank", True),
        ("request auth error", True),
        ("iotToken is invalid", True),
        ("Session expired", True),
        ("auth error", False),
        ("unauthorized", False),
        ("device offline", False),
        ("server busy", False),
    ],
)
def test_expired_iot_session_messages(message: str, expired: bool) -> None:
    assert is_expired_iot_session(message) is expired


@pytest.mark.parametrize(
    ("message", "expired"),
    [
        ("TokenInvalid", True),
        ("token_invalid", True),
        ("token is abnormal", True),
        ("Token expired", True),
        ("unauthorized", False),
        ("no permission", False),
        ("server busy", False),
    ],
)
def test_expired_account_session_messages(message: str, expired: bool) -> None:
    assert is_expired_account_session(message) is expired


def test_bind_status() -> None:
    assert bind_status({"owned": 1}) == 1
    assert bind_status({"owned": 0}) == 2
    assert bind_status({}) == 2


async def test_gateway_auth_error_is_an_expired_session(hass: HomeAssistant, cloud_mock: AiohttpClientMocker) -> None:
    cloud_mock.post(f"https://{GATEWAY}/thing/properties/get", json={"code": 2401, "message": "request auth error"})
    api = NeakasaAPI(async_get_clientsession(hass))
    await api.connect("me@example.com", "secret")
    with pytest.raises(APISessionExpired):
        await api.get_device_properties("iot-1")


async def test_records_use_the_role_and_history_length(hass: HomeAssistant, cloud_mock: AiohttpClientMocker) -> None:
    cloud_mock.get(f"{WEB}/catbox/record", json={"code": 0, "data": {"record_list": [], "cat_list": []}})
    api = NeakasaAPI(async_get_clientsession(hass))
    await api.connect("me@example.com", "secret")
    assert await api.get_records("box-1", 1, 14) == {"record_list": [], "cat_list": []}
    url = _calls(cloud_mock, "/catbox/record")[0][1]
    query = dict(url.query)
    assert query["bind_status"] == "1"
    assert query["user_id"] == "user-1"
    assert int(query["end_time"]) - int(query["start_time"]) == 14 * 86400


async def test_refused_account_token(hass: HomeAssistant, cloud_mock: AiohttpClientMocker) -> None:
    cloud_mock.get(f"{WEB}/catbox/cat/list", json={"code": 401, "message": "TokenInvalid: token is abnormal"})
    api = NeakasaAPI(async_get_clientsession(hass))
    await api.connect("me@example.com", "secret")
    with pytest.raises(APIAccountSessionExpired):
        await api.get_cats("box-1", 2)


async def test_cats_and_cat_weight(hass: HomeAssistant, cloud_mock: AiohttpClientMocker) -> None:
    cloud_mock.get(f"{WEB}/catbox/cat/list", json={"code": 0, "data": [{"id": 7, "name": "Mia"}]})
    cloud_mock.post(f"{WEB}/catbox/cat/update", json={"code": 0, "data": None})
    api = NeakasaAPI(async_get_clientsession(hass))
    await api.connect("me@example.com", "secret")
    assert await api.get_cats("box-1", 2) == [{"id": 7, "name": "Mia"}]
    await api.set_cat_weight("box-1", 2, 7, 4.5, "kg", 7200)
    _, _, body, headers = _calls(cloud_mock, "/catbox/cat/update")[0]
    assert body == {
        "user_id": "user-1",
        "device_name": "box-1",
        "bind_status": 2,
        "id": 7,
        "weight": 4.5,
        "unit": "kg",
        "scene": "catDetail",
        "zone": 7200,
    }
    assert headers["Token"] and headers["Uid"]


async def test_service_calls(hass: HomeAssistant, cloud_mock: AiohttpClientMocker) -> None:
    cloud_mock.post(f"https://{GATEWAY}/thing/service/invoke", json={"code": 200, "data": {}})
    api = NeakasaAPI(async_get_clientsession(hass))
    await api.connect("me@example.com", "secret")
    await api.stop_cleaning("iot-1")
    await api.stop_leveling("iot-1")
    await api.calibrate_litter("iot-1", 60)
    params = [json.loads(c[2])["params"] for c in _calls(cloud_mock, "/thing/service/invoke")]
    assert params == [
        {"args": {"bStartClean": 0}, "identifier": "cleanNow", "iotId": "iot-1"},
        {"args": {"bStartLeveling": 0}, "identifier": "sandLeveling", "iotId": "iot-1"},
        {"args": {"percent": 60}, "identifier": "sandAdj", "iotId": "iot-1"},
    ]


async def test_saved_session_and_renewal(hass: HomeAssistant, cloud_mock: AiohttpClientMocker) -> None:
    api = NeakasaAPI(async_get_clientsession(hass))
    await api.connect("me@example.com", "secret")
    saved = api.export_session()
    assert saved["iot_token"] == "iot-token"
    logins = len(_calls(cloud_mock, "/login/user"))

    restored = NeakasaAPI(async_get_clientsession(hass))
    assert restored.restore_session(json.loads(json.dumps(saved)))
    assert restored.connected
    assert restored.iot_token == "iot-token"
    assert restored._account.user_id == "user-1"

    await restored.renew_iot_session()
    assert restored.connected
    # renewed from the saved authorization code: no new sign-in
    assert len(_calls(cloud_mock, "/login/user")) == logins
    assert (
        json.loads(
            dict(parse_qsl(_calls(cloud_mock, "/api/prd/loginbyoauth.json")[-1][2].decode()))["loginByOauthRequest"]
        )["authCode"]
        == "ali-auth"
    )

    assert not NeakasaAPI(async_get_clientsession(hass)).restore_session({"login_token": "x"})
    assert not NeakasaAPI(async_get_clientsession(hass)).restore_session({**saved, "iot_token": None})


async def test_push_identity(hass: HomeAssistant, cloud_mock: AiohttpClientMocker) -> None:
    cloud_mock.post(
        f"https://{GATEWAY}/app/aepauth/handle",
        json={"code": 200, "data": {"productKey": "pk", "deviceName": "dn", "deviceSecret": "secret"}},
    )
    api = NeakasaAPI(async_get_clientsession(hass))
    await api.connect("me@example.com", "secret")
    assert await api.get_push_identity() == {"productKey": "pk", "deviceName": "dn", "deviceSecret": "secret"}
    body = json.loads(_calls(cloud_mock, "/app/aepauth/handle")[0][2])
    auth = body["params"]["authInfo"]
    assert body["request"]["apiVer"] == "1.0.0"
    assert "iotToken" not in body["request"]
    expected = hmac.new(
        b"698ee0ef531c3df2ddded87563643860",
        f"appKey32715650clientId{auth['clientId']}deviceSn{auth['deviceSn']}timestamp{auth['timestamp']}".encode(),
        hashlib.sha1,
    ).hexdigest()
    assert auth["sign"] == expected


async def test_refused_push_identity_keeps_session(hass: HomeAssistant, cloud_mock: AiohttpClientMocker) -> None:
    """The push identity call carries no IoT token, so its refusal ends no session."""
    cloud_mock.post(f"https://{GATEWAY}/app/aepauth/handle", json={"code": 401, "message": "request auth error"})
    api = NeakasaAPI(async_get_clientsession(hass))
    await api.connect("me@example.com", "secret")
    with pytest.raises(APIConnectionError) as err:
        await api.get_push_identity()
    assert not isinstance(err.value, APISessionExpired)
    assert api.connected
