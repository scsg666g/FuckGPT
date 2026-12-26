from __future__ import annotations

from typing import Optional

from fastapi import APIRouter
from pydantic import BaseModel, Field

from core.auto_register_settings import save_auto_register_config
from services.auto_register import auto_register_service

router = APIRouter(prefix="/auto-register", tags=["auto-register"])


class AutoRegisterConfigRequest(BaseModel):
    auto_register_enabled: Optional[bool] = None
    auto_register_executor: Optional[str] = None
    auto_register_proxy_mode: Optional[str] = None
    auto_register_proxy_value: Optional[str] = None
    auto_register_mail_provider: Optional[str] = None
    auto_register_concurrency: Optional[int] = Field(default=None, ge=1, le=10)
    auto_register_poll_seconds: Optional[int] = Field(default=None, ge=2, le=3600)
    auto_register_enable_2fa: Optional[bool] = None
    auto_register_2fa_proxy_mode: Optional[str] = None
    auto_register_codex_oauth: Optional[bool] = None
    auto_register_failure_queue_mode: Optional[str] = None
    auto_register_failure_cooldown_seconds: Optional[int] = Field(default=None, ge=0, le=86400)
    auto_register_failure_max_retries: Optional[int] = Field(default=None, ge=1, le=20)
    auto_register_recovery_enabled: Optional[bool] = None
    auto_register_recovery_proxy_mode: Optional[str] = None
    auto_register_recovery_proxy_value: Optional[str] = None
    auto_register_recovery_otp_timeout_seconds: Optional[int] = Field(default=None, ge=30, le=1800)
    auto_register_recovery_enable_2fa: Optional[bool] = None
    auto_register_recovery_concurrency: Optional[int] = Field(default=None, ge=1, le=10)
    auto_register_recovery_max_attempts: Optional[int] = Field(default=None, ge=1, le=10)
    auto_register_recovery_cooldown_seconds: Optional[int] = Field(default=None, ge=0, le=86400)


class ResetRetriesRequest(BaseModel):
    email: str = ""


class RecoverMailboxRequest(BaseModel):
    resource_id: int = Field(ge=1)


class RecoverMailboxesRequest(BaseModel):
    resource_ids: list[int] = Field(min_length=1, max_length=200)


class DeleteRecoveryRecordsRequest(BaseModel):
    resource_ids: list[int] = Field(min_length=1, max_length=200)


@router.get("/status")
def get_auto_register_status():
    return auto_register_service.snapshot()


@router.put("/config")
def update_auto_register_config(body: AutoRegisterConfigRequest):
    data = body.model_dump(exclude_none=True)
    saved = save_auto_register_config(data)
    return {"ok": True, "config": saved, "status": auto_register_service.snapshot()}


@router.post("/start")
def start_auto_register():
    saved = save_auto_register_config({"auto_register_enabled": True})
    auto_register_service.start()
    return {"ok": True, "config": saved, "status": auto_register_service.snapshot()}


@router.post("/stop")
def stop_auto_register():
    saved = save_auto_register_config({"auto_register_enabled": False})
    auto_register_service.stop()
    return {"ok": True, "config": saved, "status": auto_register_service.snapshot()}


@router.post("/reset-retries")
def reset_auto_register_retries(body: ResetRetriesRequest | None = None):
    return auto_register_service.reset_retry_states((body.email if body else "") or "")


@router.post("/recover")
def trigger_pending_mailbox_recovery(body: RecoverMailboxRequest):
    result = auto_register_service.start_recovery(int(body.resource_id), manual=True)
    return {**result, "status": auto_register_service.snapshot()}


@router.post("/recover-batch")
def trigger_pending_mailboxes_recovery(body: RecoverMailboxesRequest):
    resource_ids = [int(item) for item in body.resource_ids]
    result = auto_register_service.start_recoveries(resource_ids, manual=True)
    return {**result, "status": auto_register_service.snapshot()}


@router.post("/recovery/delete")
def delete_pending_recovery_records(body: DeleteRecoveryRecordsRequest):
    resource_ids = [int(item) for item in body.resource_ids]
    result = auto_register_service.delete_recoveries(resource_ids)
    return {**result, "status": auto_register_service.snapshot()}
