"""AES for the Neakasa account server.

The account server sends the login token encrypted, and expects the
per-request token and the user id encrypted in return. All of it is
AES-CBC over UTF-8 text padded with zero bytes to the block size, then
base64 encoded. The app ships a fixed key and IV; the login token carries
the key and IV for the rest of the session.
"""

from __future__ import annotations

import time
from base64 import b64decode, b64encode
from dataclasses import dataclass

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from .const import AES_IV_DEFAULT, AES_KEY_DEFAULT

_BLOCK_SIZE = 16


@dataclass(frozen=True)
class TextCipher:
    """AES-CBC with zero padding, between text and base64."""

    key: bytes
    iv: bytes

    def _cipher(self) -> Cipher:
        return Cipher(algorithms.AES(self.key), modes.CBC(self.iv))

    def encrypt(self, text: str) -> str:
        data = text.encode()
        data += b"\0" * (-len(data) % _BLOCK_SIZE)
        encryptor = self._cipher().encryptor()
        return b64encode(encryptor.update(data) + encryptor.finalize()).decode()

    def decrypt(self, text: str) -> str:
        # A "+" in base64 can reach us as a space after URL decoding.
        data = b64decode(text.replace(" ", "+"))
        decryptor = self._cipher().decryptor()
        return (decryptor.update(data) + decryptor.finalize()).rstrip(b"\0").decode()


APP_CIPHER = TextCipher(AES_KEY_DEFAULT, AES_IV_DEFAULT)


@dataclass(frozen=True)
class AccountSession:
    """The account server session, as carried by the login token.

    The decrypted login token reads ``token@user_id@key@iv``; the user id,
    key and IV may be missing.
    """

    token: str
    user_id: str | None
    cipher: TextCipher

    @classmethod
    def from_login_token(cls, login_token: str) -> AccountSession:
        fields = APP_CIPHER.decrypt(login_token).split("@")
        token, user_id, key, iv = (fields + [None] * 4)[:4]
        return cls(
            token=token,
            user_id=user_id,
            cipher=TextCipher(
                key.encode() if key is not None else APP_CIPHER.key,
                iv.encode() if iv is not None else APP_CIPHER.iv,
            ),
        )

    @property
    def encrypted_user_id(self) -> str | None:
        """The user id for the Uid header, encrypted with the app's own key."""
        return APP_CIPHER.encrypt(self.user_id) if self.user_id is not None else None

    def request_token(self) -> str:
        """A fresh Token header: the session token and the time, encrypted."""
        return self.cipher.encrypt(f"{self.token}@{time.time():.6f}")
