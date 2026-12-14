"""The gateway signing must match what the Alibaba Cloud SDK sent.

sdk_requests.json was recorded from alibabacloud_iot_api_gateway 0.0.4 (and
the vendored client the integration used for the OA login endpoints) with
nonce, date and timestamp fixed, for every call the integration makes.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from custom_components.neakasa.gateway import build_api_request, build_form_request

RECORDED = json.loads((Path(__file__).parent / "sdk_requests.json").read_text())


@pytest.mark.parametrize(
    "recorded", RECORDED["requests"], ids=[r["kind"] + r["input"]["path"] for r in RECORDED["requests"]]
)
def test_requests_match_the_sdk(recorded) -> None:
    given = recorded["input"]
    common = (given["domain"], given["path"], RECORDED["app_key"], RECORDED["app_secret"])
    if recorded["kind"] == "api":
        request = build_api_request(
            *common,
            given["api_ver"],
            given["params"],
            iot_token=given["iot_token"],
            language=given["language"],
            request_id=given["request_id"],
            nonce=given["nonce"],
            date=given["date"],
        )
    else:
        request = build_form_request(
            *common,
            given["fields"],
            given["extra_headers"],
            nonce=given["nonce"],
            date=given["date"],
            timestamp=given["timestamp"],
        )

    headers = dict(request.headers)
    assert headers.pop("user-agent").startswith("AlibabaCloud (")
    assert request.url == recorded["sdk"]["url"]
    assert headers == recorded["sdk"]["headers"]
    assert request.body.decode() == recorded["sdk"]["body"]


def test_nonce_and_request_id_are_unique() -> None:
    first = build_api_request("api.example", "/x", "key", "secret", "1.0", {})
    second = build_api_request("api.example", "/x", "key", "secret", "1.0", {})
    assert first.headers["x-ca-nonce"] != second.headers["x-ca-nonce"]
    assert json.loads(first.body)["id"] != json.loads(second.body)["id"]
