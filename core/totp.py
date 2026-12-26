"""TOTP (RFC 6238) helpers for account 2FA.

Kept dependency-free so registration/relogin workers can use the same
implementation in the main process and in isolated child processes.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
import struct
import time
from urllib.parse import quote

BASE32_ALPHABET = "ABCDEFGHIJKLMNOPQRSTUVWXYZ234567"


def generate_secret(length: int = 32) -> str:
    """Generate a base32 TOTP secret (length 32 = 160 bits, 20-byte key)."""
    size = max(int(length or 32), 16)
    return "".join(secrets.choice(BASE32_ALPHABET) for _ in range(size))


def normalize_secret(secret: object) -> str:
    text = str(secret or "").strip().upper().replace(" ", "").replace("-", "")
    return "".join(ch for ch in text if ch in BASE32_ALPHABET)


def _decode_secret(secret: object) -> bytes:
    normalized = normalize_secret(secret)
    if not normalized:
        raise ValueError("TOTP 密钥为空或格式无效")
    padding = "=" * (-len(normalized) % 8)
    try:
        return base64.b32decode(normalized + padding, casefold=True)
    except Exception as exc:  # noqa: BLE001 - normalize bad input
        raise ValueError("TOTP 密钥不是有效的 Base32") from exc


def totp_code(
    secret: object,
    *,
    at: float | None = None,
    digits: int = 6,
    period: int = 30,
) -> str:
    """Return the current (or ``at``) TOTP code."""
    key = _decode_secret(secret)
    step = max(int(period or 30), 1)
    counter = int((time.time() if at is None else float(at)) // step)
    digest = hmac.new(key, struct.pack(">Q", counter), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    number = struct.unpack(">I", digest[offset:offset + 4])[0] & 0x7FFFFFFF
    return str(number % (10 ** max(int(digits or 6), 6))).zfill(max(int(digits or 6), 6))


def remaining_seconds(*, at: float | None = None, period: int = 30) -> int:
    step = max(int(period or 30), 1)
    current = time.time() if at is None else float(at)
    return max(step - int(current % step), 0)


def provisioning_uri(secret: object, email: str, *, issuer: str = "OpenAI") -> str:
    normalized = normalize_secret(secret)
    label = quote(f"{issuer}:{str(email or '').strip()}", safe="")
    return (
        f"otpauth://totp/{label}"
        f"?secret={normalized}&issuer={quote(issuer, safe='')}"
        "&algorithm=SHA1&digits=6&period=30"
    )
