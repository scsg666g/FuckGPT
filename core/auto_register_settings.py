"""Persistent settings for the automatic registration service."""
from __future__ import annotations

from typing import Any

from core.config_store import config_store

DEFAULTS: dict[str, str] = {
    "auto_register_enabled": "false",
    "auto_register_executor": "protocol",
    "auto_register_proxy_mode": "direct",
    "auto_register_proxy_value": "",
    "auto_register_mail_provider": "",
    "auto_register_concurrency": "1",
    "auto_register_poll_seconds": "15",
    "auto_register_enable_2fa": "true",
    "auto_register_2fa_proxy_mode": "follow_platform",
    "auto_register_codex_oauth": "false",
    "auto_register_failure_queue_mode": "tail",
    "auto_register_failure_cooldown_seconds": "300",
    "auto_register_failure_max_retries": "3",
    "auto_register_recovery_enabled": "false",
    "auto_register_recovery_proxy_mode": "follow_platform",
    "auto_register_recovery_proxy_value": "",
    "auto_register_recovery_otp_timeout_seconds": "180",
    "auto_register_recovery_enable_2fa": "true",
    "auto_register_recovery_concurrency": "2",
    "auto_register_recovery_max_attempts": "2",
    "auto_register_recovery_cooldown_seconds": "600",
}

SETTING_KEYS = frozenset(DEFAULTS)


def _truthy(value: Any) -> bool:
    return str(value if value is not None else "").strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
        "是",
        "开启",
        "启用",
    }


def _bounded_int(value: Any, default: int, minimum: int, maximum: int) -> int:
    try:
        parsed = int(str(value if value not in (None, "") else default).strip())
    except (TypeError, ValueError):
        parsed = default
    return min(max(parsed, minimum), maximum)


def normalize_auto_register_config(values: dict[str, Any]) -> dict[str, Any]:
    merged = {**DEFAULTS, **{key: str(value or "") for key, value in (values or {}).items() if key in SETTING_KEYS}}
    enabled = _truthy(merged["auto_register_enabled"])
    executor = str(merged["auto_register_executor"] or "protocol").strip().lower()
    if executor not in {"protocol", "browser_protocol", "browser", "headless", "headed"}:
        executor = "protocol"
    proxy_mode = str(merged["auto_register_proxy_mode"] or "direct").strip().lower()
    if proxy_mode not in {"direct", "proxy_service", "manual", "front_proxy"}:
        proxy_mode = "direct"
    two_fa_mode = str(merged["auto_register_2fa_proxy_mode"] or "follow_platform").strip().lower()
    if two_fa_mode not in {"follow_platform", "direct", "front_proxy"}:
        two_fa_mode = "follow_platform"
    queue_mode = str(merged["auto_register_failure_queue_mode"] or "tail").strip().lower()
    if queue_mode not in {"tail", "fallback"}:
        queue_mode = "tail"
    recovery_proxy_mode = str(merged["auto_register_recovery_proxy_mode"] or "follow_platform").strip().lower()
    if recovery_proxy_mode not in {"follow_platform", "direct", "front_proxy", "manual", "proxy_service"}:
        recovery_proxy_mode = "follow_platform"
    return {
        "auto_register_enabled": enabled,
        "auto_register_executor": executor,
        "auto_register_proxy_mode": proxy_mode,
        "auto_register_proxy_value": str(merged["auto_register_proxy_value"] or "").strip(),
        "auto_register_mail_provider": str(merged["auto_register_mail_provider"] or "").strip(),
        "auto_register_concurrency": _bounded_int(merged["auto_register_concurrency"], 1, 1, 10),
        "auto_register_poll_seconds": _bounded_int(merged["auto_register_poll_seconds"], 15, 2, 3600),
        "auto_register_enable_2fa": _truthy(merged["auto_register_enable_2fa"]),
        "auto_register_2fa_proxy_mode": two_fa_mode,
        "auto_register_codex_oauth": _truthy(merged["auto_register_codex_oauth"]),
        "auto_register_failure_queue_mode": queue_mode,
        "auto_register_failure_cooldown_seconds": _bounded_int(
            merged["auto_register_failure_cooldown_seconds"], 300, 0, 86400
        ),
        "auto_register_failure_max_retries": _bounded_int(
            merged["auto_register_failure_max_retries"], 3, 1, 20
        ),
        "auto_register_recovery_enabled": _truthy(merged["auto_register_recovery_enabled"]),
        "auto_register_recovery_proxy_mode": recovery_proxy_mode,
        "auto_register_recovery_proxy_value": str(merged["auto_register_recovery_proxy_value"] or "").strip(),
        "auto_register_recovery_otp_timeout_seconds": _bounded_int(
            merged["auto_register_recovery_otp_timeout_seconds"], 180, 30, 1800
        ),
        "auto_register_recovery_enable_2fa": _truthy(merged["auto_register_recovery_enable_2fa"]),
        "auto_register_recovery_concurrency": _bounded_int(
            merged["auto_register_recovery_concurrency"], 2, 1, 10
        ),
        "auto_register_recovery_max_attempts": _bounded_int(
            merged["auto_register_recovery_max_attempts"], 2, 1, 10
        ),
        "auto_register_recovery_cooldown_seconds": _bounded_int(
            merged["auto_register_recovery_cooldown_seconds"], 600, 0, 86400
        ),
    }


def get_auto_register_config() -> dict[str, Any]:
    stored = config_store.get_all()
    return normalize_auto_register_config(stored)


def save_auto_register_config(updates: dict[str, Any]) -> dict[str, Any]:
    current = get_auto_register_config()
    payload: dict[str, Any] = {**current, **{key: value for key, value in (updates or {}).items() if key in SETTING_KEYS}}
    normalized = normalize_auto_register_config(payload)
    config_store.set_many(
        {
            key: ("true" if value else "false") if isinstance(value, bool) else str(value)
            for key, value in normalized.items()
        }
    )
    return normalized
