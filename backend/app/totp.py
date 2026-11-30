"""Time-based one-time passwords (RFC 6238 over RFC 4226 HOTP), as authenticator apps use.

SHA-1, 6 digits, 30-second steps: the parameters every common authenticator app supports.
Pure functions; storage, encryption and replay tracking live in ``app.mfa``.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
import struct
import time
from urllib.parse import quote, urlencode

DIGITS = 6
STEP_SECONDS = 30
# Accept the previous and next step too, for phone clocks a little off.
DRIFT_STEPS = 1
SECRET_BYTES = 20  # 160 bits, RFC 4226's recommended key length

__all__ = [
    "DIGITS",
    "STEP_SECONDS",
    "b32_secret",
    "current_step",
    "hotp",
    "matching_step",
    "new_secret",
    "provisioning_uri",
    "secret_from_b32",
]


def new_secret() -> bytes:
    return secrets.token_bytes(SECRET_BYTES)


def b32_secret(secret: bytes) -> str:
    """The secret as authenticator apps expect it (base32, no padding)."""
    return base64.b32encode(secret).decode().rstrip("=")


def secret_from_b32(text: str) -> bytes:
    cleaned = text.replace(" ", "").upper()
    return base64.b32decode(cleaned + "=" * (-len(cleaned) % 8))


def hotp(secret: bytes, counter: int, digits: int = DIGITS) -> str:
    """RFC 4226 HOTP value for ``counter``."""
    digest = hmac.new(secret, struct.pack(">Q", counter), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    number = struct.unpack(">I", digest[offset : offset + 4])[0] & 0x7FFFFFFF
    return str(number % 10**digits).zfill(digits)


def current_step(now: float | None = None) -> int:
    return int((time.time() if now is None else now) // STEP_SECONDS)


def matching_step(
    secret: bytes, code: str, *, now: float | None = None, after_step: int | None = None
) -> int | None:
    """The time step ``code`` belongs to, or ``None``.

    Only steps within the drift window are tried, and only steps strictly after
    ``after_step`` (the last one used), so a code can't be replayed, not even within its
    own 30 seconds. Every candidate is compared in constant time.
    """
    if not isinstance(code, str) or len(code) != DIGITS or not code.isdigit():
        return None
    base = current_step(now)
    found = None
    for step in range(base - DRIFT_STEPS, base + DRIFT_STEPS + 1):
        if after_step is not None and step <= after_step:
            continue
        if hmac.compare_digest(hotp(secret, step), code) and found is None:
            found = step
    return found


def provisioning_uri(secret: bytes, *, account: str, issuer: str) -> str:
    """The ``otpauth://`` URI authenticator apps read from a QR code."""
    label = quote(f"{issuer}:{account}", safe="@:")
    query = urlencode(
        {
            "secret": b32_secret(secret),
            "issuer": issuer,
            "algorithm": "SHA1",
            "digits": DIGITS,
            "period": STEP_SECONDS,
        }
    )
    return f"otpauth://totp/{label}?{query}"
