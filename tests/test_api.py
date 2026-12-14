"""NeakasaAPI end to end against a mocked cloud, over Home Assistant's aiohttp session."""

from __future__ import annotations

import json
from urllib.parse import parse_qsl

import pytest
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMocker, AiohttpClientMockResponse

from custom_components.neakasa.api import APIConnectionError, APIInvalidCredentials, APISessionExpired, NeakasaAPI
from custom_components.neakasa.api_encryption import APIEncryption

WEB = "https://web.example"
OA = "oa.example"
GATEWAY = "api.example"


async def _login_token() -> str:
    return await APIEncryption().encrypt("account-token@user-1@0123456789abcdef@fedcba9876543210")


@pytest.fixture
async def cloud_mock(aioclient_mock: AiohttpClientMocker) -> AiohttpClientMocker:
    aioclient_mock.get("https://global.genhigh.com/global/baseurl/account", json={"code": 0, "data": {"web": WEB}})
    aioclient_mock.post(
        f"{WEB}/login/user",
        json={
            "code": 0,
            "data": {"user_info": {"ali_authentication_token": "ali-auth"}, "login_token": await _login_token()},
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
    assert api._iotToken == "iot-token"

    assert await api.getDeviceProperties("iot-1") == {"Sand": {"value": 1}}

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
    devices = await api.getDevices()
    assert len(devices) == 51
    assert [json.loads(c[2])["params"]["pageNo"] for c in _calls(cloud_mock, "/uc/listBindingByAccount")] == [1, 2]


async def test_expired_session(hass: HomeAssistant, cloud_mock: AiohttpClientMocker) -> None:
    cloud_mock.post(f"https://{GATEWAY}/thing/properties/get", json={"code": 460, "message": "identityId is blank"})
    api = NeakasaAPI(async_get_clientsession(hass))
    await api.connect("me@example.com", "secret")
    with pytest.raises(APISessionExpired):
        await api.getDeviceProperties("iot-1")
    assert not api.connected


async def test_gateway_unreachable(hass: HomeAssistant, cloud_mock: AiohttpClientMocker) -> None:
    cloud_mock.post(f"https://{GATEWAY}/thing/properties/get", exc=TimeoutError())
    api = NeakasaAPI(async_get_clientsession(hass))
    await api.connect("me@example.com", "secret")
    with pytest.raises(APIConnectionError):
        await api.getDeviceProperties("iot-1")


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
        await api.getDeviceProperties("iot-1")


async def test_rejected_login(hass: HomeAssistant, aioclient_mock: AiohttpClientMocker) -> None:
    aioclient_mock.get("https://global.genhigh.com/global/baseurl/account", json={"code": 0, "data": {"web": WEB}})
    aioclient_mock.post(f"{WEB}/login/user", json={"code": 1001, "message": "wrong password"})
    api = NeakasaAPI(async_get_clientsession(hass))
    with pytest.raises(APIInvalidCredentials, match="code 1001"):
        await api.connect("me@example.com", "wrong")
