"""Runtime settings for mailbox failure retry and cooldown policy."""
from __future__ import annotations

from dataclasses import dataclass

from core.config_store import config_store


DEFAULTS: dict[str, str] = {
    "mailbox_retry_limit": "3",
    "mailbox_failure_cooldown_seconds": "10",
}

SETTING_KEYS = frozenset(DEFAULTS)


def _bounded_int(value: object, default: int, minimum: int, maximum: int) -> int:
    try:
        parsed = int(str(value if value not in (None, "") else default).strip())
    except (TypeError, ValueError):
        parsed = default
    return min(max(parsed, minimum), maximum)


@dataclass(frozen=True, slots=True)
class MailboxRetrySettings:
    retry_limit: int = 3
    cooldown_seconds: int = 10


def get_mailbox_retry_settings() -> MailboxRetrySettings:
    stored = config_store.get_all()
    data = {**DEFAULTS, **{key: str(value or "") for key, value in stored.items() if key in SETTING_KEYS}}
    return MailboxRetrySettings(
        retry_limit=_bounded_int(data["mailbox_retry_limit"], 3, 1, 100),
        cooldown_seconds=_bounded_int(data["mailbox_failure_cooldown_seconds"], 10, 0, 86400),
    )
