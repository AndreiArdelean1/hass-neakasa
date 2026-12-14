"""The account server cipher, pinned to values from the app's original implementation."""

from __future__ import annotations

from unittest.mock import patch

import pytest

from custom_components.neakasa import crypto
from custom_components.neakasa.crypto import APP_CIPHER, AccountSession

LOGIN_TOKEN = "PFKc6XFiTMnEaOlH5yHblXPIy/TRjdZGNSsbzwnB5/OneuqL3fqSjSl7A2VtCJcsTdKSg6LZ6bheOJQ8i8qXGQ=="


@pytest.mark.parametrize(
    ("text", "encrypted"),
    [
        ("", ""),
        ("a", "zEFPwyzBaQTyGfP2VyNxeA=="),
        ("0123456789abcdef", "TYVS+P5qlYhpvSR5IDn0Hw=="),
        ("user@example.com", "dtvmmybWJCITYXeFm0RuKQ=="),
        ("zażółć ✓ 0123456789", "d53VY+UFuUL4R0te2EiwgS57d+/5zogAR+/TW58tVcc="),
    ],
)
def test_app_cipher(text: str, encrypted: str) -> None:
    assert APP_CIPHER.encrypt(text) == encrypted
    assert APP_CIPHER.decrypt(encrypted) == text


def test_login_token() -> None:
    # "+" may arrive as a space
    assert APP_CIPHER.decrypt(LOGIN_TOKEN.replace("+", " ")) == "account-token@user-1@0123456789abcdef@fedcba9876543210"

    session = AccountSession.from_login_token(LOGIN_TOKEN)
    assert session.token == "account-token"
    assert session.user_id == "user-1"
    assert session.encrypted_user_id == "VnGY+oU1gaxfP1h5PoZHJw=="
    assert session.cipher.key == b"0123456789abcdef"
    assert session.cipher.iv == b"fedcba9876543210"
    assert session.cipher.encrypt("hello") == "HtsO5gRwNQBua8vlXwDMMQ=="
    with patch.object(crypto.time, "time", return_value=1797249600.123456):
        assert session.request_token() == "ID4L+gM1kl8oE9M4dP0ofbj87y3kp+BCw5FJQrr+i/M="


def test_login_token_without_session_key() -> None:
    session = AccountSession.from_login_token(APP_CIPHER.encrypt("only-token"))
    assert session.token == "only-token"
    assert session.user_id is None
    assert session.encrypted_user_id is None
    assert session.cipher == APP_CIPHER
