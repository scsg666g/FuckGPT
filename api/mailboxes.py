from __future__ import annotations

from typing import Annotated, Any, Optional

from fastapi import APIRouter, HTTPException, Query, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from core.api_mailbox import ApiMailboxPool, ApiMailboxPoolEmptyError
from core.mailbox_lifecycle import MailboxAllocationLifecycle
from core.mailbox_store import (
    ACCOUNT_MAILBOX_LINKS_FILE,
    MAILBOX_ACCOUNTS_FILE,
    MAILBOX_ADDRESSES_FILE,
    MailboxStore,
)
from infrastructure.mailbox_pages import SUMMARY_FIELDS, mailbox_page
from infrastructure.provider_settings_repository import ProviderSettingsRepository


router = APIRouter(prefix="/mailboxes", tags=["mailboxes"])


class MailboxAccountRequest(BaseModel):
    provider: str = "local_ms_pool"
    email: str
    login_account: str = ""
    status: str = "active"
    credentials: dict[str, Any] = Field(default_factory=dict)
    capabilities: dict[str, Any] = Field(default_factory=dict)
    usage: dict[str, Any] = Field(default_factory=dict)
    metadata: dict[str, Any] = Field(default_factory=dict)


class MailboxAccountPatchRequest(BaseModel):
    provider: Optional[str] = None
    email: Optional[str] = None
    login_account: Optional[str] = None
    status: Optional[str] = None
    credentials: Optional[dict[str, Any]] = None
    capabilities: Optional[dict[str, Any]] = None
    usage: Optional[dict[str, Any]] = None
    metadata: Optional[dict[str, Any]] = None


class MailboxAddressReserveRequest(BaseModel):
    mailbox_account_id: str
    address: str = ""
    address_type: str = "primary"
    alias_index: int = 0
    reserved: bool = True
    reserved_for: dict[str, Any] = Field(default_factory=dict)
    metadata: dict[str, Any] = Field(default_factory=dict)


class AccountMailboxLinkRequest(BaseModel):
    platform: str = "chatgpt"
    account_id: int
    account_email: str = ""
    mailbox_address_id: str
    purpose: str = "verification"


def _store() -> MailboxStore:
    return MailboxStore()


def _paths() -> dict[str, str]:
    return {
        "accounts": str(MAILBOX_ACCOUNTS_FILE),
        "addresses": str(MAILBOX_ADDRESSES_FILE),
        "links": str(ACCOUNT_MAILBOX_LINKS_FILE),
    }


@router.get("")
def get_mailboxes():
    store = _store()
    return {
        "resources": store.list_resources(),
        "accounts": store.list_accounts(),
        "addresses": store.list_addresses(),
        "links": store.list_links(),
        "paths": _paths(),
    }


@router.get("/resources")
def list_mailbox_resources(
    summary: bool = False,
    page: Annotated[int | None, Query(ge=1, le=2**31 - 1)] = None,
    page_size: Annotated[int, Query(ge=1, le=200)] = 50,
    status: str = "all",
    provider: str = "all",
    search: str = "",
    select_all: bool = False,
    category: str = "all",
):
    store = _store()
    try:
        MailboxAllocationLifecycle().backfill_review_categories()
    except Exception:
        pass
    config = ProviderSettingsRepository().resolve_runtime_settings("mailbox", "api_mailbox")
    try:
        entries, available = ApiMailboxPool.from_config(config).inventory()
        pool_keys = {entry.key for entry in entries}
        pool = {"total": len(entries), "allocatable": len(available)}
    except ApiMailboxPoolEmptyError:
        pool_keys = set()
        pool = {"total": 0, "allocatable": 0}
    except (OSError, ValueError, RuntimeError):
        pool_keys = None
        pool = {"error": "读取 API 邮箱池失败，请检查邮箱服务的池配置。"}

    if page is not None:
        result = mailbox_page(
            store, status=status, provider=provider, search=search, pool_keys=pool_keys,
            offset=(page - 1) * page_size, limit=None if select_all else page_size,
            category=category,
        )
    else:
        # Preserve the unpaged API for existing callers, including archived rows.
        items = store.list_resources()
        if summary:
            items = [{key: item.get(key) for key in SUMMARY_FIELDS} for item in items]
        result = {"items": items}
    if pool_keys is not None:
        for item in result["items"]:
            if item.get("provider") == "api_mailbox":
                item["in_api_pool"] = str(item.get("address") or "").strip().lower() in pool_keys
    payload = {**result, "paths": _paths(), "api_mailbox_pool": pool}
    # Encode large explicit selections in this worker, not on the event loop.
    return JSONResponse(payload) if page is not None else payload


class ResourceDeleteRequest(BaseModel):
    ids: list[str] = Field(min_length=1)
    versions: dict[str, str] = Field(default_factory=dict)


class ResourceValidateRequest(BaseModel):
    ids: list[str] = Field(min_length=1)


@router.post("/resources/validate-dead")
def validate_dead_mailbox_resources(body: ResourceValidateRequest):
    """Probe provider APIs for selected resources and archive revoked ones."""
    config = ProviderSettingsRepository().resolve_runtime_settings("mailbox", "api_mailbox")
    try:
        pool = ApiMailboxPool.from_config(config)
        entries = pool._entries()
    except Exception as exc:
        raise HTTPException(400, f"读取邮箱池失败: {exc}") from exc
    by_email: dict[str, Any] = {}
    for entry in entries:
        key = str(entry.email or entry.key).strip().lower()
        if key:
            by_email.setdefault(key, entry)
    lifecycle = MailboxAllocationLifecycle()
    checked = valid = archived = skipped = failed = 0
    errors: list[str] = []
    for public_id in body.ids:
        resource_id = lifecycle.parse_public_resource_id(public_id)
        if resource_id is None:
            skipped += 1
            continue
        rows = lifecycle.list_resources(resource_id=resource_id)
        if not rows:
            skipped += 1
            continue
        item = rows[0]
        if str(item.get("status") or "") in {"bound", "allocated"}:
            skipped += 1
            continue
        checked += 1
        address = str(item.get("address") or "").strip().lower()
        entry = by_email.get(address)
        if entry is None:
            failed += 1
            errors.append(f"{address}: 当前邮箱池未找到配置")
            continue
        try:
            pool._request(entry)
            valid += 1
        except Exception as exc:
            if getattr(exc, "mailbox_invalid", False):
                lifecycle.mark_resource_dead(resource_id, reason=str(exc))
                archived += 1
            else:
                failed += 1
                errors.append(f"{address}: {str(exc)[:100]}")
    return {
        "checked": checked,
        "valid": valid,
        "archived": archived,
        "skipped": skipped,
        "failed": failed,
        "errors": errors[:10],
    }


@router.post("/resources/batch-delete")
def delete_mailbox_resources(body: ResourceDeleteRequest):
    try:
        return _store().purge_resources(body.ids, body.versions)
    except (ValueError, OSError) as exc:
        raise HTTPException(409, "邮箱资源 ID、历史文件或邮箱池文件异常，删除已中止") from exc


@router.delete("/resources/{address_id}")
def delete_mailbox_resource(address_id: str):
    result = delete_mailbox_resources(ResourceDeleteRequest(ids=[address_id]))
    if result["protected_ids"]:
        raise HTTPException(409, "邮箱正在使用，不能删除")
    if result["missing"]:
        raise HTTPException(404, "邮箱资源不存在")
    return result


@router.get("/resources/{address_id}")
def get_mailbox_resource(address_id: str, response: Response):
    detail = _store().get_resource_details(address_id)
    if detail is None:
        raise HTTPException(404, "邮箱资源不存在")
    response.headers["Cache-Control"] = "no-store"
    return detail


@router.get("/accounts")
def list_mailbox_accounts():
    return {"items": _store().list_accounts(), "path": str(MAILBOX_ACCOUNTS_FILE)}


@router.post("/accounts")
def create_mailbox_account(body: MailboxAccountRequest):
    try:
        return _store().create_account(body.model_dump())
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.patch("/accounts/{mailbox_account_id}")
def update_mailbox_account(mailbox_account_id: str, body: MailboxAccountPatchRequest):
    payload = body.model_dump(exclude_unset=True)
    try:
        item = _store().update_account(mailbox_account_id, payload)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    if not item:
        raise HTTPException(404, "邮箱账号不存在")
    return item


@router.delete("/accounts/{mailbox_account_id}")
def delete_mailbox_account(mailbox_account_id: str):
    if not _store().delete_account(mailbox_account_id):
        raise HTTPException(404, "邮箱账号不存在")
    return {"ok": True}


@router.get("/addresses")
def list_mailbox_addresses():
    return {"items": _store().list_addresses(), "path": str(MAILBOX_ADDRESSES_FILE)}


@router.post("/addresses/reserve")
def reserve_mailbox_address(body: MailboxAddressReserveRequest):
    try:
        return _store().reserve_address(body.model_dump())
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.post("/addresses/{mailbox_address_id}/release")
def release_mailbox_address(mailbox_address_id: str):
    item = _store().release_address(mailbox_address_id)
    if not item:
        raise HTTPException(404, "邮箱地址不存在")
    return item


@router.post("/addresses/{mailbox_address_id}/restore")
def restore_reviewed_mailbox(mailbox_address_id: str, allocation_id: str):
    lifecycle = MailboxAllocationLifecycle()
    resource_id = lifecycle.parse_public_resource_id(mailbox_address_id)
    if resource_id is None:
        raise HTTPException(404, "邮箱资源不存在")
    if not lifecycle.restore_reviewed(resource_id, allocation_id):
        raise HTTPException(409, "邮箱复核状态已变化，请刷新列表")
    return {"ok": True}


@router.get("/addresses/{mailbox_address_id}/messages")
def list_mailbox_address_messages(mailbox_address_id: str, limit: int = 10):
    try:
        return {"items": _store().list_messages_for_address(mailbox_address_id=mailbox_address_id, limit=limit)}
    except RuntimeError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.get("/links")
def list_account_mailbox_links():
    return {"items": _store().list_links(), "path": str(ACCOUNT_MAILBOX_LINKS_FILE)}


@router.get("/accounts/{account_id}/link")
def get_account_mailbox_link(account_id: int, platform: str = "chatgpt", purpose: str = "verification"):
    item = _store().get_link_for_account(platform=platform, account_id=account_id, purpose=purpose)
    if not item:
        raise HTTPException(404, "账号未绑定验证邮箱")
    return item


@router.post("/account-link")
def link_account_mailbox(body: AccountMailboxLinkRequest):
    try:
        return _store().link_account(**body.model_dump())
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.delete("/accounts/{account_id}/link")
def unlink_account_mailbox(account_id: int, platform: str = "chatgpt", purpose: str = "verification"):
    if not _store().unlink_account(platform=platform, account_id=account_id, purpose=purpose):
        raise HTTPException(404, "账号未绑定验证邮箱")
    return {"ok": True}
