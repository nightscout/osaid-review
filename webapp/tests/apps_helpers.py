"""Shared pieces of the GitHub App tests (not collected as tests): a test-generated RSA key,
the environment of a connection, canned answers from GitHub, and a clock that moves when told."""

from datetime import UTC, datetime
from functools import cache

import jwt
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

API = "https://api.github.com"
START = 1_750_000_000  # the test clock's first moment


@cache
def _keys() -> tuple[str, str]:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    private = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode()
    public = (
        key.public_key()
        .public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
        .decode()
    )
    return private, public


PRIVATE_KEY = _keys()[0]
PUBLIC_KEY = _keys()[1]


def configure(monkeypatch, name="nightscout", app_id="1001", installation="99", key=None):
    """Set the environment of the connection called `name` (None leaves a variable unset)."""
    prefix = f"CONN_{name.upper().replace('-', '_')}_"
    for suffix, value in (
        ("APP_ID", app_id),
        ("PRIVATE_KEY", PRIVATE_KEY if key is None else key),
        ("INSTALLATION_ID", installation),
    ):
        if value is None:
            monkeypatch.delenv(prefix + suffix, raising=False)
        else:
            monkeypatch.setenv(prefix + suffix, value)


def claims(authorization: str) -> dict:
    """The claims of the JWT in an `Authorization: Bearer <jwt>` header (signature checked)."""
    token = authorization.removeprefix("Bearer ")
    return jwt.decode(
        token, PUBLIC_KEY, algorithms=["RS256"], options={"verify_exp": False, "verify_iat": False}
    )


def stamp(seconds: float) -> str:
    return datetime.fromtimestamp(seconds, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def token_body(token: str, expires_at: float) -> dict:
    return {"token": token, "expires_at": stamp(expires_at), "permissions": {}}


class Clock:
    """The App client's clock, moved only when told."""

    def __init__(self) -> None:
        self.current = float(START)

    def __call__(self) -> float:
        return self.current

    def advance(self, seconds: float) -> None:
        self.current += seconds
