"""Diagnostics: a redacted dump users can attach to bug reports."""

from __future__ import annotations

from typing import Any

from homeassistant.components.diagnostics import REDACTED
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME
from homeassistant.core import HomeAssistant

from . import NeakasaConfigEntry

_SENSITIVE_PARTS = ("mac", "ssid", "wifi_name", "token", "password", "serial", "openid")
_SENSITIVE_KEYS = {"ip", "ipaddress", "ip_address", "ip_addr", "localip", "wifi_ip", "devicesecret", "nickname"}


def _is_sensitive(key: str) -> bool:
    lowered = key.lower()
    return lowered in _SENSITIVE_KEYS or lowered.endswith("_ip") or any(part in lowered for part in _SENSITIVE_PARTS)


def _redact(value: Any) -> Any:
    """Redact network identifiers and secrets at any depth."""
    if isinstance(value, dict):
        return {key: REDACTED if _is_sensitive(str(key)) else _redact(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_redact(item) for item in value]
    return value


async def async_get_config_entry_diagnostics(hass: HomeAssistant, entry: NeakasaConfigEntry) -> dict[str, Any]:
    """Return diagnostics for a Neakasa account."""
    devices = []
    for index, coordinator in enumerate(entry.runtime_data.coordinators.values()):
        data = coordinator.data
        devices.append(
            {
                # Device ids and names identify the hardware; number them instead.
                "device": index + 1,
                "product_name": coordinator.device.get("productName"),
                "product_key": coordinator.device.get("productKey"),
                "category": coordinator.device.get("categoryKey"),
                "last_update_success": coordinator.last_update_success,
                "properties": _redact(coordinator.last_properties),
                "owned": coordinator.bind_status == 1,
                "cats": len(data.cats) if data else None,
                "cat_profiles_read": data.cat_profiles is not None if data else None,
                "history_days": coordinator.history_days,
                "records": len(data.record_list) if data else None,
            }
        )
    return {
        "entry": {
            "version": entry.version,
            "data": {CONF_USERNAME: REDACTED, CONF_PASSWORD: REDACTED},
            "options": dict(entry.options),
        },
        "devices": devices,
        "session": {
            "state": entry.runtime_data.account.session_state,
            "sign_ins": entry.runtime_data.account.sign_ins,
        },
        "live_updates_connected": entry.runtime_data.push.connected if entry.runtime_data.push else None,
    }
