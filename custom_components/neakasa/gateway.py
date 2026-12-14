"""Signed requests for the Alibaba Cloud IoT API gateway.

This replaces the Alibaba Cloud SDK (alibabacloud_iot_api_gateway and its
helpers), which the integration only used to sign requests. The functions
build exactly the requests the SDK built: same URL, headers, body and
signature. tests/test_gateway.py checks them against requests recorded from
the SDK.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import platform
import secrets
import time
from dataclasses import dataclass
from email.utils import formatdate
from typing import Any
from urllib.parse import quote_plus

ACCEPT = "application/json"
# The SDK's own user agent, so the gateway sees the same client as before.
USER_AGENT = (
    f"AlibabaCloud ({platform.system()}; {platform.machine()}) Python/{platform.python_version()} Core/0.4.3 TeaDSL/1"
)

# Headers the gateway leaves out of the signed header list.
_UNSIGNED_HEADERS = {
    "x-ca-signature",
    "x-ca-signature-headers",
    "accept",
    "content-md5",
    "content-type",
    "date",
    "host",
    "token",
    "user-agent",
}


@dataclass(frozen=True)
class GatewayRequest:
    """A signed HTTPS POST to the gateway."""

    url: str
    headers: dict[str, str]
    body: bytes


def new_nonce() -> str:
    return secrets.token_hex(16)


def http_date() -> str:
    return formatdate(usegmt=True)


def _hmac_sha256(secret: str, text: str) -> str:
    digest = hmac.new(secret.encode(), text.encode(), hashlib.sha256).digest()
    return base64.b64encode(digest).decode()


def build_api_request(
    domain: str,
    path: str,
    app_key: str,
    app_secret: str,
    api_ver: str,
    params: dict[str, Any],
    *,
    iot_token: str | None = None,
    language: str | None = None,
    request_id: str | None = None,
    nonce: str | None = None,
    date: str | None = None,
) -> GatewayRequest:
    """An IoT API call with a JSON body (the SDK's ``Client.do_request``)."""
    common: dict[str, Any] = {"apiVer": api_ver}
    if iot_token is not None:
        common["iotToken"] = iot_token
    if language is not None:
        common["language"] = language
    payload = {
        "id": request_id or new_nonce(),
        "version": "1.0",
        "params": params,
        "request": common,
    }
    body = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    content_md5 = base64.b64encode(hashlib.md5(body.encode()).digest()).decode()

    headers = {
        "host": domain,
        "date": date or http_date(),
        "x-ca-nonce": nonce or new_nonce(),
        "x-ca-key": app_key,
        "x-ca-signaturemethod": "HmacSHA256",
        "accept": ACCEPT,
        "user-agent": USER_AGENT,
        "content-type": "application/octet-stream",
        "content-md5": content_md5,
    }
    signed = sorted(key for key in headers if key not in _UNSIGNED_HEADERS)
    string_to_sign = "\n".join(
        [
            "POST",
            ACCEPT,
            content_md5,
            headers["content-type"],
            headers["date"],
            "\n".join(f"{key}:{headers[key]}" for key in signed),
            path,
        ]
    )
    headers["x-ca-signature-headers"] = ",".join(signed)
    headers["x-ca-signature"] = _hmac_sha256(app_secret, string_to_sign)
    return GatewayRequest(f"https://{domain}{path}", headers, body.encode())


def build_form_request(
    domain: str,
    path: str,
    app_key: str,
    app_secret: str,
    fields: dict[str, Any],
    extra_headers: dict[str, str] | None = None,
    *,
    nonce: str | None = None,
    date: str | None = None,
    timestamp: str | None = None,
) -> GatewayRequest:
    """A call with a form body, used for the OA login endpoints."""
    headers = {
        "host": domain,
        "date": date or http_date(),
        "x-ca-nonce": nonce or new_nonce(),
        "x-ca-key": app_key,
        "x-ca-signature-method": "HmacSHA256",
        "x-ca-signature-Headers": "x-ca-nonce,x-ca-timestamp,x-ca-key,x-ca-signature-method",
        "x-ca-timestamp": timestamp or str(int(time.time())),
        "accept": ACCEPT,
        "user-agent": USER_AGENT,
        **(extra_headers or {}),
        "content-type": "application/x-www-form-urlencoded",
    }
    body = "&".join(f"{key}={quote_plus(json.dumps(value))}" for key, value in fields.items())
    # The signature covers the fields unencoded, as a query string.
    query = "&".join(f"{key}={json.dumps(value)}" for key, value in fields.items())
    string_to_sign = "\n".join(
        [
            "POST",
            ACCEPT,
            "",
            headers["content-type"],
            headers["date"],
            f"x-ca-key:{headers['x-ca-key']}",
            f"x-ca-nonce:{headers['x-ca-nonce']}",
            f"x-ca-signature-method:{headers['x-ca-signature-method']}",
            f"x-ca-timestamp:{headers['x-ca-timestamp']}",
            f"{path}?{query}",
        ]
    )
    headers["x-ca-signature"] = _hmac_sha256(app_secret, string_to_sign)
    return GatewayRequest(f"https://{domain}{path}", headers, body.encode())
