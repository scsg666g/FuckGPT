from __future__ import annotations

from infrastructure.provider_definitions_repository import ProviderDefinitionsRepository
from infrastructure.provider_settings_repository import ProviderSettingsRepository

CPA_PUSH_INTERVAL_KEY = "cpa_push_interval_seconds"
CPA_PUSH_INTERVAL_MAX = 2**53 - 1


def parse_cpa_push_interval(value: str | None) -> int:
    raw = "0" if value is None else str(value).strip()
    digits = raw.lstrip("0")
    if raw.isascii() and raw.isdecimal() and len(digits) <= 16:
        seconds = int(digits or "0")
        if seconds <= CPA_PUSH_INTERVAL_MAX:
            return seconds
    raise ValueError("定时推送间隔须填写有效的非负整数秒")


def get_cpa_push_interval() -> int:
    setting = ProviderSettingsRepository().get_by_key("push", "cpa")
    if not setting or not setting.enabled:
        return 0
    try:
        return parse_cpa_push_interval(setting.get_config().get(CPA_PUSH_INTERVAL_KEY))
    except ValueError:
        return 0


class ProviderSettingsService:
    def __init__(self, repository: ProviderSettingsRepository | None = None):
        self.repository = repository or ProviderSettingsRepository()
        self.definitions = ProviderDefinitionsRepository()

    def list_settings(self, provider_type: str) -> list[dict]:
        items = self.repository.list_by_type(provider_type)
        return [self._serialize(item) for item in items]

    def save_setting(self, payload: dict) -> dict:
        config = dict(payload.get("config") or {})
        if (payload.get("provider_type"), payload.get("provider_key")) == ("push", "cpa"):
            if CPA_PUSH_INTERVAL_KEY in config:
                config[CPA_PUSH_INTERVAL_KEY] = str(parse_cpa_push_interval(config[CPA_PUSH_INTERVAL_KEY]))
        item = self.repository.save(
            setting_id=payload.get("id"),
            provider_type=str(payload.get("provider_type") or ""),
            provider_key=str(payload.get("provider_key") or ""),
            display_name=str(payload.get("display_name") or ""),
            auth_mode=str(payload.get("auth_mode") or ""),
            enabled=bool(payload.get("enabled", True)),
            is_default=bool(payload.get("is_default", False)),
            config=config,
            auth=dict(payload.get("auth") or {}),
            metadata=dict(payload.get("metadata") or {}),
        )
        return {
            "ok": True,
            "item": self._serialize(item),
        }

    def delete_setting(self, setting_id: int) -> dict:
        return {"ok": self.repository.delete(setting_id)}

    def get_catalog_options(self) -> dict:
        return {
            "mailbox_settings": self.list_settings("mailbox"),
            "captcha_settings": self.list_settings("captcha"),
            "sms_settings": self.list_settings("sms"),
            "captcha_policy": self.get_captcha_policy(),
        }

    def get_captcha_policy(self) -> dict:
        browser_default = self.repository.get_default_provider_key("captcha")
        return {
            "browser_mode": browser_default,
        }

    def _serialize(self, item) -> dict:
        definition = self.definitions.get_by_key(item.provider_type, item.provider_key)
        auth = item.get_auth()
        auth_modes = definition.get_auth_modes() if definition else []
        fields = definition.get_fields() if definition else []
        return {
            "id": int(item.id or 0),
            "provider_type": item.provider_type,
            "provider_key": item.provider_key,
            "display_name": item.display_name,
            "catalog_label": definition.label if definition else item.provider_key,
            "description": definition.description if definition else "",
            "driver_type": definition.driver_type if definition else "",
            "auth_mode": item.auth_mode,
            "auth_modes": auth_modes,
            "enabled": bool(item.enabled),
            "is_default": bool(item.is_default),
            "is_builtin": bool(getattr(definition, "is_builtin", False)) if definition else False,
            "category": str(getattr(definition, "category", "") or "") if definition else "",
            "fields": fields,
            "config": item.get_config(),
            "auth": auth,
            "auth_preview": {key: self._preview_secret(value) for key, value in auth.items()},
            "metadata": item.get_metadata(),
        }

    @staticmethod
    def _preview_secret(value: str) -> str:
        text = str(value or "")
        if not text:
            return ""
        if len(text) <= 10:
            return text
        return f"{text[:6]}...{text[-4:]}"
