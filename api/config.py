from __future__ import annotations

from fastapi import APIRouter
from pydantic import BaseModel, Field, field_validator

from application.config import ConfigService

router = APIRouter(prefix="/config", tags=["config"])
service = ConfigService()


class ConfigUpdateRequest(BaseModel):
    data: dict[str, str] = Field(default_factory=dict)

    @field_validator("data")
    @classmethod
    def validate_mail_code_timeout(cls, data: dict[str, str]) -> dict[str, str]:
        key = "registration_mail_code_timeout_seconds"
        if key in data:
            value = data[key].strip()
            if value and not (value.isascii() and value.isdecimal() and 0 < int(value) <= 2147483647):
                raise ValueError("邮箱验证码等待时间须为正整数秒，或留空使用默认值")
            data[key] = str(int(value)) if value else ""
        limits = {
            "mailbox_retry_limit": (1, 100, "邮箱重试次数须为 1 至 100 之间的整数"),
            "mailbox_failure_cooldown_seconds": (0, 86400, "失败冷却间隔须为 0 至 86400 秒之间的整数"),
        }
        for limit_key, (minimum, maximum, message) in limits.items():
            if limit_key not in data:
                continue
            raw = str(data[limit_key]).strip()
            if not (raw.isascii() and raw.isdecimal() and minimum <= int(raw) <= maximum):
                raise ValueError(message)
            data[limit_key] = str(int(raw))
        if "front_proxy_url" in data:
            from core.proxy_chain import validate_front_proxy_url

            data["front_proxy_url"] = validate_front_proxy_url(data["front_proxy_url"])
        return data


@router.get("")
def get_config():
    return service.get_config()


@router.get("/options")
def get_config_options():
    return service.get_options()


@router.put("")
def update_config(body: ConfigUpdateRequest):
    return service.update_config(body.data)
