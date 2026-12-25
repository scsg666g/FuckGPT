"""Canonical mailbox allocation lifecycle backed by SQLite.

Provider adapters describe and operate a mailbox.  This module alone decides
whether the mailbox may be allocated again and owns every state transition.
"""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import delete, func, or_, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import aliased
from sqlmodel import Session, select

from core import db
from core.datetime_utils import serialize_datetime
from core.db import (
    MailboxAccountLinkModel,
    MailboxAllocationModel,
    DataMigrationModel,
    MailboxProviderAccountModel,
    MailboxResourceModel,
    ProviderAccountModel,
    ProviderResourceModel,
)


def alias_group_key(identifier: str) -> str:
    """Group plus-aliases that share the same underlying inbox."""
    text = str(identifier or "").strip().lower()
    if "@" not in text:
        return text
    local, domain = text.rsplit("@", 1)
    return f"{local.split('+', 1)[0]}@{domain}"


RESOURCE_AVAILABLE = "available"
RESOURCE_ALLOCATED = "allocated"
RESOURCE_BOUND = "bound"
RESOURCE_EXPIRED = "expired"
RESOURCE_ARCHIVED = "archived"
RESOURCE_PENDING_REVIEW = "pending_review"

ALLOCATION_ACTIVE = "active"
ALLOCATION_SUCCEEDED = "succeeded"
ALLOCATION_FAILED = "failed"
ALLOCATION_CODE_TIMEOUT = "code_timeout"
ALLOCATION_CANCELLED = "cancelled"
ALLOCATION_INTERRUPTED = "interrupted"

TERMINAL_ALLOCATION_STATUSES = {
    ALLOCATION_CODE_TIMEOUT,
    ALLOCATION_SUCCEEDED,
    ALLOCATION_FAILED,
    ALLOCATION_CANCELLED,
    ALLOCATION_INTERRUPTED,
}


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _text(value: Any) -> str:
    return str(value or "").strip()


def _normalize_address(value: Any) -> str:
    return _text(value).lower()


FAILURE_METADATA_KEYS = (
    "failure_count",
    "cooldown_until",
    "last_failure_at",
    "last_failure_reason",
)

REVIEW_CATEGORY_RETRYABLE = "retryable"
REVIEW_CATEGORY_CONSUMED = "consumed_login"
REVIEW_CATEGORY_DEAD = "dead"
REVIEW_CATEGORY_MANUAL = "manual"

REVIEW_METADATA_KEYS = (
    "review_category",
    "failure_code",
    "failure_stage",
    "mailbox_consumed",
    "recoverable",
    "recover_action",
    "review_reason",
    "reviewed_at",
    "archived_reason",
)


def classify_failure(reason: Any) -> dict[str, Any]:
    """Classify a registration failure into a review bucket + structured fields."""
    text = _text(reason)
    lowered = text.lower()
    stage = ""
    if any(token in lowered for token in ("authorize", "cloudflare", "csrf", "auth_page")) or "授权" in text:
        stage = "authorize"
    elif "设置 chatgpt 密码" in lowered or "password" in lowered or "register" in lowered:
        stage = "password"
    elif any(token in text for token in ("验证码", "otp")) or "otp" in lowered:
        stage = "otp"
    elif any(token in text for token in ("创建 chatgpt 账号", "创建账号", "create_account", "unsupported_region")):
        stage = "create_account"
    elif "session" in lowered:
        stage = "session"
    elif any(token in text for token in ("撤销", "邮箱不存在", "invalid_access")):
        stage = "mailbox"

    def result(category: str, code: str, consumed: bool, recoverable: bool, action: str) -> dict[str, Any]:
        return {
            "review_category": category,
            "failure_code": code,
            "failure_stage": stage,
            "mailbox_consumed": bool(consumed),
            "recoverable": bool(recoverable),
            "recover_action": action,
        }

    if (
        any(token in lowered for token in ("api 邮箱不可用", "invalid_access", "invalid_email"))
        or any(token in text for token in ("邮箱不存在或已撤销", "已撤销", "邮箱不存在"))
    ):
        return result(REVIEW_CATEGORY_DEAD, "revoked", False, False, "none")
    if "account_creation_failed" in lowered:
        if "创建 chatgpt 账号失败" in text:
            stage = "create_account"
        return result(REVIEW_CATEGORY_DEAD, "domain_blocked", stage == "create_account", False, "none")
    if (
        "获取 chatgpt session 失败" in lowered
        or "unable to load site" in lowered
        or "session 未取回" in text
    ):
        return result(REVIEW_CATEGORY_CONSUMED, "session_failed", True, True, "login")
    if "invalid_auth_step" in lowered:
        if "创建" in text:
            stage = "create_account"
        return result(REVIEW_CATEGORY_CONSUMED, "invalid_auth_step", True, True, "login")
    if (
        "等待 api 邮箱验证码超时" in lowered
        or "等待验证码超时" in text
        or "验证码超时" in text
        or "code_timeout" in lowered
    ):
        return result(REVIEW_CATEGORY_CONSUMED, "otp_timeout", True, True, "login")
    if "wrong_email_otp_code" in lowered or "邮箱验证码校验失败" in text:
        return result(REVIEW_CATEGORY_CONSUMED, "wrong_otp_code", True, True, "login")
    if "unsupported_region" in lowered:
        return result(REVIEW_CATEGORY_CONSUMED, "unsupported_region", True, True, "login")
    if "registration_disallowed" in lowered:
        return result(REVIEW_CATEGORY_RETRYABLE, "registration_disallowed", False, True, "retry")
    if "授权页" in text or "cloudflare" in lowered or "cloudflare" in text or "csrf" in lowered:
        if "csrf" in lowered:
            code = "csrf_failed"
        elif "auth_page" in lowered:
            code = "auth_page_missing"
        else:
            code = "authorize_timeout"
        stage = "authorize"
        return result(REVIEW_CATEGORY_RETRYABLE, code, False, True, "retry")
    if "invalid_state" in lowered:
        stage = "authorize"
        return result(REVIEW_CATEGORY_RETRYABLE, "invalid_state", False, True, "retry")
    if any(token in text for token in ("已用尽", "没有可用邮箱", "未获取到可用邮箱")):
        return result(REVIEW_CATEGORY_MANUAL, "mailbox_pool_unavailable", False, True, "manual")
    return result(REVIEW_CATEGORY_MANUAL, "unknown", False, True, "manual")


def _parse_iso_datetime(value: Any) -> datetime | None:
    raw = _text(value)
    if not raw:
        return None
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _cooldown_remaining_seconds(metadata: dict[str, Any] | None, now: datetime | None = None) -> float:
    until = _parse_iso_datetime((metadata or {}).get("cooldown_until"))
    if until is None:
        return 0.0
    current = now or _utcnow()
    return max((until - current).total_seconds(), 0.0)


class MailboxUnavailableError(RuntimeError):
    pass


@dataclass(frozen=True)
class MailboxAllocation:
    id: str
    resource_id: int
    attempt_id: str
    address: str
    provider_name: str


class MailboxAllocationLifecycle:
    """Deep module for allocation, release, success linking, and recovery."""

    @staticmethod
    def material_from_account(mailbox_account: Any, provider: str = "") -> dict[str, Any]:
        extra = dict(getattr(mailbox_account, "extra", {}) or {})
        provider_account = dict(extra.get("provider_account") or {})
        provider_resource = dict(extra.get("provider_resource") or {})
        credentials = dict(provider_account.get("credentials") or {})
        resource_metadata = dict(provider_resource.get("metadata") or {})
        address = _text(
            provider_resource.get("handle")
            or resource_metadata.get("email")
            or getattr(mailbox_account, "email", "")
        )
        provider_name = _text(
            provider_resource.get("provider_name")
            or provider_account.get("provider_name")
            or provider
        )
        resource_identifier = _normalize_address(
            provider_resource.get("resource_identifier")
            or getattr(mailbox_account, "account_id", "")
            or address
        )
        parent_address = _text(
            credentials.get("email")
            or (provider_account.get("metadata") or {}).get("parent_email")
            or resource_metadata.get("parent_email")
            or address
        )
        if not provider_name or not resource_identifier or not address:
            raise ValueError("邮箱 provider 未返回完整的资源标识、地址和 provider 名称")
        return {
            "provider_name": provider_name,
            "resource_identifier": resource_identifier,
            "address": address,
            "parent_address": parent_address,
            "provider_account": provider_account,
            "provider_resource": provider_resource,
            "metadata": resource_metadata,
        }

    def is_available(self, *, provider_name: str, resource_identifier: str) -> bool:
        provider_name = _text(provider_name)
        resource_identifier = _normalize_address(resource_identifier)
        with Session(db.engine) as session:
            resource = session.exec(
                select(MailboxResourceModel)
                .where(MailboxResourceModel.provider_name == provider_name)
                .where(MailboxResourceModel.resource_identifier == resource_identifier)
            ).first()
            if resource is None:
                return True
            if resource.status != RESOURCE_AVAILABLE:
                return False
            return _cooldown_remaining_seconds(resource.get_metadata()) <= 0.0

    def allocated_identifiers(self, *, provider_name: str) -> set[str]:
        with Session(db.engine) as session:
            resources = session.exec(
                select(MailboxResourceModel)
                .where(MailboxResourceModel.provider_name == _text(provider_name))
                .where(MailboxResourceModel.status == RESOURCE_ALLOCATED)
            ).all()
            return {resource.resource_identifier for resource in resources}

    def unavailable_identifiers(self, *, provider_name: str) -> set[str]:
        now = _utcnow()
        with Session(db.engine) as session:
            resources = session.exec(
                select(MailboxResourceModel)
                .where(MailboxResourceModel.provider_name == _text(provider_name))
            ).all()
            return {
                resource.resource_identifier
                for resource in resources
                if resource.status != RESOURCE_AVAILABLE
                or _cooldown_remaining_seconds(resource.get_metadata(), now) > 0.0
            }

    def next_cooldown_remaining(self, *, provider_name: str) -> float | None:
        """Shortest remaining cooldown seconds among currently cooling resources."""
        now = _utcnow()
        with Session(db.engine) as session:
            resources = session.exec(
                select(MailboxResourceModel)
                .where(MailboxResourceModel.provider_name == _text(provider_name))
                .where(MailboxResourceModel.status == RESOURCE_AVAILABLE)
            ).all()
        remaining = [
            value
            for value in (
                _cooldown_remaining_seconds(resource.get_metadata(), now)
                for resource in resources
            )
            if value > 0.0
        ]
        return min(remaining) if remaining else None

    def next_retry_delay(self, *, provider_name: str) -> float | None:
        """Seconds to wait before a mailbox can be retried, or None when exhausted.

        Cooling mailboxes report their remaining cooldown; mailboxes currently
        claimed by another worker contribute a short poll delay.  Pending-review
        and bound/archived resources never become available again on their own.
        """
        now = _utcnow()
        with Session(db.engine) as session:
            resources = session.exec(
                select(MailboxResourceModel)
                .where(MailboxResourceModel.provider_name == _text(provider_name))
            ).all()
        delays: list[float] = []
        for resource in resources:
            if resource.status == RESOURCE_ALLOCATED:
                delays.append(1.0)
            elif resource.status == RESOURCE_AVAILABLE:
                remaining = _cooldown_remaining_seconds(resource.get_metadata(), now)
                delays.append(remaining if remaining > 0.0 else 0.0)
        if not delays:
            return None
        return min(delays)

    def allocate(
        self,
        *,
        mailbox_account: Any,
        provider: str,
        platform: str,
        attempt_id: str,
        task_id: str = "",
        subtask_id: str = "",
    ) -> MailboxAllocation:
        material = self.material_from_account(mailbox_account, provider)
        attempt_id = _text(attempt_id) or f"manual:{uuid.uuid4().hex}"
        now = _utcnow()
        try:
            with Session(db.engine) as session:
                existing_allocation = session.exec(
                    select(MailboxAllocationModel).where(MailboxAllocationModel.attempt_id == attempt_id)
                ).first()
                if existing_allocation:
                    resource = session.get(MailboxResourceModel, existing_allocation.resource_id)
                    if existing_allocation.status != ALLOCATION_ACTIVE or resource is None:
                        raise MailboxUnavailableError(f"注册尝试 {attempt_id} 已结束，不能重复领取邮箱")
                    return self._allocation_value(existing_allocation, resource)

                resource = session.exec(
                    select(MailboxResourceModel)
                    .where(MailboxResourceModel.provider_name == material["provider_name"])
                    .where(MailboxResourceModel.resource_identifier == material["resource_identifier"])
                ).first()
                provider_account_payload = material["provider_account"]
                provider_login_identifier = _normalize_address(
                    provider_account_payload.get("login_identifier")
                    or (provider_account_payload.get("credentials") or {}).get("login_account")
                    or material["parent_address"]
                )
                provider_account = session.exec(
                    select(MailboxProviderAccountModel)
                    .where(MailboxProviderAccountModel.provider_name == material["provider_name"])
                    .where(MailboxProviderAccountModel.login_identifier == provider_login_identifier)
                ).first()
                if provider_account is None:
                    provider_account = MailboxProviderAccountModel(
                        provider_name=material["provider_name"],
                        login_identifier=provider_login_identifier,
                    )
                provider_account.display_name = _text(
                    provider_account_payload.get("display_name") or material["parent_address"]
                )
                provider_account.set_credentials(provider_account_payload.get("credentials") or {})
                provider_account.set_metadata(provider_account_payload.get("metadata") or {})
                provider_account.updated_at = now
                session.add(provider_account)
                session.flush()
                if resource is None:
                    resource = MailboxResourceModel(
                        provider_account_id=int(provider_account.id or 0),
                        provider_name=material["provider_name"],
                        resource_identifier=material["resource_identifier"],
                        address=material["address"],
                        parent_address=material["parent_address"],
                    )
                elif resource.status != RESOURCE_AVAILABLE:
                    raise MailboxUnavailableError(
                        f"邮箱 {resource.address} 当前状态为 {resource.status}，不能再次分配"
                    )
                elif _cooldown_remaining_seconds(resource.get_metadata(), now) > 0.0:
                    raise MailboxUnavailableError(
                        f"邮箱 {resource.address} 处于失败冷却中，稍后再试"
                    )
                resource.address = material["address"]
                resource.parent_address = material["parent_address"]
                resource.provider_account_id = int(provider_account.id or 0)
                resource.status = RESOURCE_ALLOCATED
                resource.set_provider_resource(material["provider_resource"])
                metadata = resource.get_metadata()
                metadata.update(material["metadata"])
                metadata.pop("cooldown_until", None)
                resource.set_metadata(metadata)
                resource.updated_at = now
                session.add(resource)
                session.flush()

                allocation = MailboxAllocationModel(
                    id=f"mba_{uuid.uuid4().hex}",
                    resource_id=int(resource.id or 0),
                    attempt_id=attempt_id,
                    task_id=_text(task_id),
                    subtask_id=_text(subtask_id),
                    platform=_text(platform) or "chatgpt",
                    status=ALLOCATION_ACTIVE,
                    started_at=now,
                    updated_at=now,
                )
                session.add(allocation)
                session.commit()
                session.refresh(resource)
                session.refresh(allocation)
                return self._allocation_value(allocation, resource)
        except IntegrityError as exc:
            raise MailboxUnavailableError(
                f"邮箱 {material['address']} 已被另一个注册尝试领取"
            ) from exc

    def succeed(
        self,
        allocation_id: str,
        *,
        account_id: int,
        account_email: str,
        platform: str = "chatgpt",
    ) -> None:
        with Session(db.engine) as session:
            self.succeed_in_session(
                session,
                allocation_id,
                account_id=account_id,
                account_email=account_email,
                platform=platform,
            )
            session.commit()

    def succeed_in_session(
        self,
        session: Session,
        allocation_id: str,
        *,
        account_id: int,
        account_email: str,
        platform: str = "chatgpt",
    ) -> None:
        now = _utcnow()
        allocation = session.get(MailboxAllocationModel, _text(allocation_id))
        if allocation is None:
            raise ValueError("邮箱分配记录不存在")
        if allocation.status == ALLOCATION_SUCCEEDED:
            return
        if allocation.status != ALLOCATION_ACTIVE:
            raise ValueError(f"邮箱分配已经结束: {allocation.status}")
        resource = session.get(MailboxResourceModel, allocation.resource_id)
        if resource is None:
            raise ValueError("邮箱资源不存在")

        existing_resource_link = session.exec(
            select(MailboxAccountLinkModel).where(MailboxAccountLinkModel.resource_id == resource.id)
        ).first()
        existing_account_link = session.exec(
            select(MailboxAccountLinkModel).where(MailboxAccountLinkModel.account_id == int(account_id))
        ).first()
        if existing_resource_link or existing_account_link:
            link = existing_resource_link or existing_account_link
            if not (
                link
                and link.resource_id == resource.id
                and link.account_id == int(account_id)
            ):
                raise ValueError("GPT 账户与验证邮箱必须保持一对一关系")
        else:
            session.add(
                MailboxAccountLinkModel(
                    resource_id=int(resource.id or 0),
                    allocation_id=allocation.id,
                    account_id=int(account_id),
                    account_id_snapshot=int(account_id),
                    account_email=_text(account_email),
                    platform=_text(platform) or allocation.platform or "chatgpt",
                    linked_at=now,
                )
            )

        allocation.status = ALLOCATION_SUCCEEDED
        allocation.account_id = int(account_id)
        allocation.finished_at = now
        allocation.updated_at = now
        resource.status = RESOURCE_BOUND
        resource.updated_at = now
        metadata = resource.get_metadata()
        if metadata:
            for key in (*FAILURE_METADATA_KEYS, *REVIEW_METADATA_KEYS):
                metadata.pop(key, None)
            resource.set_metadata(metadata)
        session.add(allocation)
        session.add(resource)
        session.flush()

    def release(
        self,
        allocation_id: str,
        *,
        outcome: str,
        reason: str = "",
        retry_limit: int | None = None,
        cooldown_seconds: int | None = None,
        count_failure: bool = True,
    ) -> bool:
        if outcome not in {ALLOCATION_FAILED, ALLOCATION_CODE_TIMEOUT, ALLOCATION_CANCELLED, ALLOCATION_INTERRUPTED}:
            raise ValueError(f"无效的邮箱释放结果: {outcome}")
        if retry_limit is None or cooldown_seconds is None:
            from core.mailbox_retry_settings import get_mailbox_retry_settings

            settings = get_mailbox_retry_settings()
            if retry_limit is None:
                retry_limit = settings.retry_limit
            if cooldown_seconds is None:
                cooldown_seconds = settings.cooldown_seconds
        retry_limit = max(int(retry_limit), 1)
        cooldown_seconds = max(int(cooldown_seconds), 0)
        now = _utcnow()
        with Session(db.engine) as session:
            allocation = session.get(MailboxAllocationModel, _text(allocation_id))
            if allocation is None:
                return False
            if allocation.status in TERMINAL_ALLOCATION_STATUSES:
                return allocation.status == outcome
            resource = session.get(MailboxResourceModel, allocation.resource_id)
            allocation.status = outcome
            allocation.reason = _text(reason)
            allocation.finished_at = now
            allocation.updated_at = now
            session.add(allocation)
            if resource and resource.status == RESOURCE_ALLOCATED:
                metadata = resource.get_metadata()
                if metadata.get("existing_account"):
                    resource.status = RESOURCE_ARCHIVED
                    metadata.pop("cooldown_until", None)
                elif outcome in {ALLOCATION_FAILED, ALLOCATION_CODE_TIMEOUT} and count_failure:
                    failures = int(metadata.get("failure_count") or 0) + 1
                    metadata["failure_count"] = failures
                    metadata["last_failure_at"] = now.isoformat().replace("+00:00", "Z")
                    metadata["last_failure_reason"] = _text(reason)
                    metadata.pop("cooldown_until", None)
                    if failures >= retry_limit:
                        review = classify_failure(reason)
                        metadata.update(review)
                        if review.get("review_category") == REVIEW_CATEGORY_DEAD:
                            resource.status = RESOURCE_ARCHIVED
                            metadata["archived_reason"] = _text(reason)
                        else:
                            resource.status = RESOURCE_PENDING_REVIEW
                    else:
                        resource.status = RESOURCE_AVAILABLE
                        for key in REVIEW_METADATA_KEYS:
                            metadata.pop(key, None)
                        if cooldown_seconds > 0:
                            metadata["cooldown_until"] = (
                                now + timedelta(seconds=cooldown_seconds)
                            ).isoformat().replace("+00:00", "Z")
                else:
                    resource.status = RESOURCE_AVAILABLE
                resource.set_metadata(metadata)
                resource.updated_at = now
                session.add(resource)
            session.commit()
            return True

    def flag_existing_account(self, allocation_id: str, *, reason: str = "检测到已有账号") -> bool:
        """Persist the provider-side existing-account classification immediately.

        The allocation remains active so a successful password/OTP login can
        still bind the mailbox to the saved account.  Any later release or
        interruption will archive the resource instead of returning it to the
        new-registration pool.
        """
        now = _utcnow()
        with Session(db.engine) as session:
            allocation = session.get(MailboxAllocationModel, _text(allocation_id))
            if allocation is None or allocation.status != ALLOCATION_ACTIVE:
                return False
            resource = session.get(MailboxResourceModel, allocation.resource_id)
            if resource is None:
                return False
            metadata = resource.get_metadata()
            metadata.update(
                {
                    "existing_account": True,
                    "account_status": "existing_account",
                    "existing_account_reason": _text(reason),
                }
            )
            resource.set_metadata(metadata)
            resource.updated_at = now
            session.add(resource)
            session.commit()
            return True

    def mark_existing_account(self, allocation_id: str, *, reason: str = "检测到已有账号") -> bool:
        """Finish an allocation without returning its mailbox to registration.

        A provider-side ``login_password`` state proves that the address is no
        longer a fresh registration identity.  Archive it even when login
        authentication later fails, so another worker cannot retry account
        creation with a newly generated password.
        """
        now = _utcnow()
        with Session(db.engine) as session:
            allocation = session.get(MailboxAllocationModel, _text(allocation_id))
            if allocation is None:
                return False
            resource = session.get(MailboxResourceModel, allocation.resource_id)
            if allocation.status == ALLOCATION_ACTIVE:
                allocation.status = ALLOCATION_FAILED
                allocation.reason = _text(reason)
                allocation.finished_at = now
                allocation.updated_at = now
                session.add(allocation)
            if resource is not None and resource.status != RESOURCE_BOUND:
                metadata = resource.get_metadata()
                metadata.update(
                    {
                        "existing_account": True,
                        "account_status": "existing_account",
                        "existing_account_reason": _text(reason),
                    }
                )
                resource.set_metadata(metadata)
                resource.status = RESOURCE_ARCHIVED
                resource.updated_at = now
                session.add(resource)
            session.commit()
            return True

    def interrupt_active(self, *, reason: str = "进程异常退出") -> int:
        now = _utcnow()
        with Session(db.engine) as session:
            allocations = list(
                session.exec(
                    select(MailboxAllocationModel).where(MailboxAllocationModel.status == ALLOCATION_ACTIVE)
                ).all()
            )
            for allocation in allocations:
                allocation.status = ALLOCATION_INTERRUPTED
                allocation.reason = reason
                allocation.finished_at = now
                allocation.updated_at = now
                resource = session.get(MailboxResourceModel, allocation.resource_id)
                if resource and resource.status == RESOURCE_ALLOCATED:
                    resource.status = (
                        RESOURCE_ARCHIVED
                        if resource.get_metadata().get("existing_account")
                        else RESOURCE_AVAILABLE
                    )
                    resource.updated_at = now
                    session.add(resource)
                session.add(allocation)
            session.commit()
            return len(allocations)

    def migrate_legacy_json(self) -> dict[str, int]:
        """Import legacy mailbox JSON as history; never use it for availability."""

        from core.base_mailbox import MailboxAccount
        from core.mailbox_store import (
            ACCOUNT_MAILBOX_LINKS_FILE,
            MAILBOX_ACCOUNTS_FILE,
            MAILBOX_ADDRESSES_FILE,
        )

        def read_list(path) -> list[dict[str, Any]]:
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except Exception:
                return []
            if isinstance(data, dict):
                data = data.get("items") or []
            return [dict(item) for item in data if isinstance(item, dict)] if isinstance(data, list) else []

        imported, bound = self._migrate_legacy_account_graph()
        released = 0
        accounts = read_list(MAILBOX_ACCOUNTS_FILE)
        addresses = read_list(MAILBOX_ADDRESSES_FILE)
        links = read_list(ACCOUNT_MAILBOX_LINKS_FILE)
        account_by_id = {str(item.get("id") or ""): item for item in accounts}
        link_by_address = {
            str(item.get("mailbox_address_id") or ""): item
            for item in links
            if str(item.get("status") or "active") == "active"
        }
        for address in addresses:
            address_id = _text(address.get("id"))
            parent = account_by_id.get(_text(address.get("mailbox_account_id")))
            email = _text(address.get("address"))
            provider = _text((parent or {}).get("provider"))
            if not address_id or not parent or not email or not provider:
                continue
            attempt_id = f"legacy-mailbox:{address_id}"
            with Session(db.engine) as session:
                if session.exec(
                    select(MailboxAllocationModel).where(MailboxAllocationModel.attempt_id == attempt_id)
                ).first():
                    continue
            credentials = dict(parent.get("credentials") or {})
            credentials.setdefault("email", parent.get("email") or email)
            credentials.setdefault("login_account", parent.get("login_account") or parent.get("email") or email)
            identifier = _normalize_address(email) if provider == "api_mailbox" else address_id
            mailbox_account = MailboxAccount(
                email=email,
                account_id=identifier,
                extra={
                    "provider_account": {
                        "provider_type": "mailbox",
                        "provider_name": provider,
                        "login_identifier": parent.get("login_account") or parent.get("email") or email,
                        "display_name": parent.get("email") or email,
                        "credentials": credentials,
                        "metadata": dict(parent.get("metadata") or {}),
                    },
                    "provider_resource": {
                        "provider_type": "mailbox",
                        "provider_name": provider,
                        "resource_type": "mailbox",
                        "resource_identifier": identifier,
                        "handle": email,
                        "metadata": dict(address.get("metadata") or {}),
                    },
                },
            )
            try:
                allocation = self.allocate(
                    mailbox_account=mailbox_account,
                    provider=provider,
                    platform="chatgpt",
                    attempt_id=attempt_id,
                )
            except MailboxUnavailableError:
                continue
            imported += 1
            link = link_by_address.get(address_id)
            linked_account_id = int((link or {}).get("account_id") or 0)
            with Session(db.engine) as session:
                account_exists = bool(linked_account_id and session.get(db.AccountModel, linked_account_id))
            if link and account_exists:
                self.succeed(
                    allocation.id,
                    account_id=linked_account_id,
                    account_email=_text(link.get("account_email")) or email,
                    platform=_text(link.get("platform")) or "chatgpt",
                )
                bound += 1
            else:
                self.release(
                    allocation.id,
                    outcome=ALLOCATION_INTERRUPTED,
                    reason="从旧 JSON 迁移；不存在成功 GPT 账户关系，已立即回池",
                )
                released += 1
            if str(address.get("status") or "").lower() in {"disabled", "inactive"}:
                self.archive_resource(allocation.resource_id, reason="旧邮箱资源已禁用")
        return {"imported": imported, "bound": bound, "released": released}

    def _migrate_legacy_account_graph(self) -> tuple[int, int]:
        """Recover successful mailbox links even if mailbox JSON was deleted."""

        from core.base_mailbox import MailboxAccount

        imported = 0
        bound = 0
        with Session(db.engine) as session:
            graph_resources = list(
                session.exec(
                    select(ProviderResourceModel)
                    .where(ProviderResourceModel.provider_type == "mailbox")
                    .where(ProviderResourceModel.resource_type == "mailbox")
                    .order_by(ProviderResourceModel.account_id, ProviderResourceModel.id)
                ).all()
            )
        linked_accounts: set[int] = set()
        for graph_resource in graph_resources:
            account_id = int(graph_resource.account_id or 0)
            if not account_id or account_id in linked_accounts:
                continue
            with Session(db.engine) as session:
                account = session.get(db.AccountModel, account_id)
                if account is None or str(account.platform or "").lower() != "chatgpt":
                    continue
                if session.exec(
                    select(MailboxAccountLinkModel).where(MailboxAccountLinkModel.account_id == account_id)
                ).first():
                    linked_accounts.add(account_id)
                    continue
                graph_account = session.exec(
                    select(ProviderAccountModel)
                    .where(ProviderAccountModel.account_id == account_id)
                    .where(ProviderAccountModel.provider_type == "mailbox")
                    .where(ProviderAccountModel.provider_name == graph_resource.provider_name)
                ).first()
                account_email = account.email
                account_platform = account.platform
            provider = _text(graph_resource.provider_name)
            address = _text(graph_resource.handle or graph_resource.resource_identifier or account_email)
            identifier = _normalize_address(graph_resource.resource_identifier or address)
            if not provider or not address or not identifier:
                continue
            provider_account = {
                "provider_type": "mailbox",
                "provider_name": provider,
                "login_identifier": _text(getattr(graph_account, "login_identifier", "")) or address,
                "display_name": _text(getattr(graph_account, "display_name", "")) or address,
                "credentials": graph_account.get_credentials() if graph_account else {},
                "metadata": graph_account.get_metadata() if graph_account else {},
            }
            mailbox_account = MailboxAccount(
                email=address,
                account_id=identifier,
                extra={
                    "provider_account": provider_account,
                    "provider_resource": {
                        "provider_type": "mailbox",
                        "provider_name": provider,
                        "resource_type": "mailbox",
                        "resource_identifier": identifier,
                        "handle": address,
                        "metadata": graph_resource.get_metadata(),
                    },
                },
            )
            try:
                allocation = self.allocate(
                    mailbox_account=mailbox_account,
                    provider=provider,
                    platform=account_platform,
                    attempt_id=f"legacy-account:{account_id}:{int(graph_resource.id or 0)}",
                )
            except MailboxUnavailableError:
                continue
            imported += 1
            self.succeed(
                allocation.id,
                account_id=account_id,
                account_email=account_email,
                platform=account_platform,
            )
            with Session(db.engine) as session:
                session.exec(
                    delete(ProviderResourceModel)
                    .where(ProviderResourceModel.account_id == account_id)
                    .where(ProviderResourceModel.provider_type == "mailbox")
                )
                session.exec(
                    delete(ProviderAccountModel)
                    .where(ProviderAccountModel.account_id == account_id)
                    .where(ProviderAccountModel.provider_type == "mailbox")
                )
                session.commit()
            bound += 1
            linked_accounts.add(account_id)
        return imported, bound

    def migrate_legacy_json_once(self) -> dict[str, int]:
        migration_key = "mailbox-lifecycle-json-v1"
        with Session(db.engine) as session:
            marker = session.get(DataMigrationModel, migration_key)
            if marker is not None:
                return {"imported": 0, "bound": 0, "released": 0}
        result = self.migrate_legacy_json()
        with Session(db.engine) as session:
            marker = session.get(DataMigrationModel, migration_key)
            if marker is None:
                marker = DataMigrationModel(key=migration_key)
            marker.completed_at = _utcnow()
            marker.set_detail(result)
            session.add(marker)
            session.commit()
        return result

    @staticmethod
    def archive_account_mailboxes(session: Session, account_ids: list[int]) -> int:
        """Detach live references without losing history or committing the caller's transaction."""
        now = _utcnow()
        links = select(MailboxAccountLinkModel.resource_id).where(
            MailboxAccountLinkModel.account_id.in_(account_ids)
        )
        session.execute(
            update(MailboxResourceModel)
            .where(MailboxResourceModel.id.in_(links))
            .values(status=RESOURCE_ARCHIVED, updated_at=now)
            .execution_options(synchronize_session=False)
        )
        session.execute(
            update(MailboxAllocationModel)
            .where(MailboxAllocationModel.account_id.in_(account_ids))
            .values(account_id=None, updated_at=now)
        )
        detached = session.execute(
            update(MailboxAccountLinkModel)
            .where(MailboxAccountLinkModel.account_id.in_(account_ids))
            .values(account_id=None, archived_at=now)
        )
        return detached.rowcount

    def archive_account_mailbox(self, account_id: int) -> int:
        with Session(db.engine) as session, session.begin():
            return self.archive_account_mailboxes(session, [int(account_id)])

    def list_resources(self, *, resource_id: int | None = None) -> list[dict[str, Any]]:
        history = aliased(MailboxAllocationModel)
        latest_id = (
            select(history.id)
            .where(history.resource_id == MailboxResourceModel.id)
            .order_by(history.started_at.desc(), history.id.desc())
            .limit(1)
            .correlate(MailboxResourceModel)
            .scalar_subquery()
        )
        statement = (
            select(MailboxResourceModel, MailboxAllocationModel, MailboxAccountLinkModel)
            .join_from(MailboxResourceModel, MailboxAllocationModel, MailboxAllocationModel.id == latest_id, isouter=True)
            .join_from(
                MailboxResourceModel, MailboxAccountLinkModel,
                MailboxAccountLinkModel.resource_id == MailboxResourceModel.id, isouter=True,
            )
            .order_by(MailboxResourceModel.updated_at.desc(), MailboxResourceModel.id.desc())
        )
        if resource_id is not None:
            statement = statement.where(MailboxResourceModel.id == resource_id)
        with Session(db.engine) as session:
            return [self._serialize_resource(resource, latest, link) for resource, latest, link in session.exec(statement)]

    def get_resource(self, resource_id: int) -> MailboxResourceModel | None:
        with Session(db.engine) as session:
            resource = session.get(MailboxResourceModel, int(resource_id))
            if resource is None:
                return None
            # Detach all fields before the session closes.
            session.expunge(resource)
            return resource

    def get_provider_account_for_resource(self, resource_id: int) -> MailboxProviderAccountModel | None:
        with Session(db.engine) as session:
            resource = session.get(MailboxResourceModel, int(resource_id))
            if resource is None:
                return None
            provider_account = session.get(MailboxProviderAccountModel, resource.provider_account_id)
            if provider_account is None:
                return None
            session.expunge(provider_account)
            return provider_account

    def get_resource_for_account(self, account_id: int) -> MailboxResourceModel | None:
        with Session(db.engine) as session:
            link = session.exec(
                select(MailboxAccountLinkModel).where(MailboxAccountLinkModel.account_id == int(account_id))
            ).first()
            if link is None:
                return None
            resource = session.get(MailboxResourceModel, link.resource_id)
            if resource is None:
                return None
            session.expunge(resource)
            return resource

    @classmethod
    def purge_resources(cls, session: Session, ids: list[int], versions: dict[str, str]):
        """Permanently remove confirmed local resources, never their platform accounts."""
        removed = set()
        protected = set()
        addresses = set()
        resource = MailboxResourceModel
        allocation = MailboxAllocationModel
        link = MailboxAccountLinkModel
        graph = ProviderResourceModel
        for offset in range(0, len(ids), 400):
            batch = ids[offset:offset + 400]
            active = select(allocation.resource_id).where(allocation.status == ALLOCATION_ACTIVE)
            rows = session.exec(
                select(resource.id, resource.provider_account_id, resource.provider_name, resource.address,
                       resource.status, resource.updated_at, resource.id.in_(active).label("active"))
                .where(resource.id.in_(batch)).with_for_update()
            ).all()
            parents = set()
            targets = []
            for row in rows:
                key = cls.public_resource_id(row.id)
                if (row.active or row.status == RESOURCE_ALLOCATED or
                        (key in versions and versions[key] != serialize_datetime(row.updated_at))):
                    protected.add(key)
                    continue
                targets.append(row.id)
                removed.add(key)
                parents.add(row.provider_account_id)
                addresses.add((_text(row.provider_name).lower(), _normalize_address(row.address)))
            if not targets:
                continue

            # Remove only matching legacy projections that would otherwise display a stale binding.
            projections = (
                select(graph.id).select_from(link)
                .join(resource, resource.id == link.resource_id)
                .join(graph, graph.account_id == link.account_id)
                .where(link.resource_id.in_(targets), graph.provider_type == "mailbox",
                       graph.resource_type == "mailbox", graph.provider_name == resource.provider_name,
                       or_(func.lower(graph.handle) == func.lower(resource.address),
                           graph.resource_identifier == resource.resource_identifier))
            )
            session.execute(delete(graph).where(graph.id.in_(projections)).execution_options(synchronize_session=False))
            session.execute(delete(link).where(link.resource_id.in_(targets)))
            session.execute(delete(allocation).where(allocation.resource_id.in_(targets)))
            session.execute(delete(resource).where(resource.id.in_(targets)))
            parent = MailboxProviderAccountModel
            session.execute(delete(parent).where(
                parent.id.in_(parents),
                ~select(resource.id).where(resource.provider_account_id == parent.id).exists(),
            ).execution_options(synchronize_session=False))
        return removed, protected, addresses

    def archive_resource(self, resource_id: int, *, reason: str = "用户归档") -> bool:
        now = _utcnow()
        with Session(db.engine) as session:
            resource = session.get(MailboxResourceModel, int(resource_id))
            if resource is None:
                return False
            active = session.exec(
                select(MailboxAllocationModel)
                .where(MailboxAllocationModel.resource_id == int(resource_id))
                .where(MailboxAllocationModel.status == ALLOCATION_ACTIVE)
            ).first()
            if active:
                active.status = ALLOCATION_CANCELLED
                active.reason = _text(reason)
                active.finished_at = now
                active.updated_at = now
                session.add(active)
            resource.status = RESOURCE_ARCHIVED
            resource.updated_at = now
            session.add(resource)
            session.commit()
            return True

    def restore_reviewed(self, resource_id: int, allocation_id: str) -> bool:
        """Restore only the pending-review allocation the operator actually reviewed."""
        wanted = _text(allocation_id)
        with Session(db.engine) as session:
            resource = session.get(MailboxResourceModel, int(resource_id))
            if resource is None or resource.status != RESOURCE_PENDING_REVIEW:
                return False
            latest = session.exec(
                select(MailboxAllocationModel.id)
                .where(MailboxAllocationModel.resource_id == int(resource_id))
                .order_by(MailboxAllocationModel.started_at.desc(), MailboxAllocationModel.id.desc())
                .limit(1)
            ).first()
            if not wanted or latest != wanted:
                return False
            metadata = resource.get_metadata()
            for key in (*FAILURE_METADATA_KEYS, *REVIEW_METADATA_KEYS):
                metadata.pop(key, None)
            resource.set_metadata(metadata)
            resource.status = RESOURCE_AVAILABLE
            resource.updated_at = _utcnow()
            session.add(resource)
            session.commit()
            return True

    def mark_resource_dead(self, resource_id: int, *, reason: str) -> bool:
        """Archive a resource whose mailbox provider revoked / invalidated it."""
        now = _utcnow()
        with Session(db.engine) as session:
            resource = session.get(MailboxResourceModel, int(resource_id))
            if resource is None or resource.status == RESOURCE_BOUND:
                return False
            metadata = resource.get_metadata()
            metadata.update(classify_failure(reason))
            metadata["last_failure_at"] = now.isoformat().replace("+00:00", "Z")
            metadata["last_failure_reason"] = _text(reason)
            metadata["review_reason"] = _text(reason)
            metadata["reviewed_at"] = now.isoformat().replace("+00:00", "Z")
            metadata["archived_reason"] = _text(reason)
            metadata.pop("cooldown_until", None)
            resource.set_metadata(metadata)
            resource.status = RESOURCE_ARCHIVED
            resource.updated_at = now
            session.add(resource)
            session.commit()
            return True

    def backfill_review_categories(self) -> dict[str, int]:
        """Classify legacy pending_review / archived resources once."""
        counts: dict[str, int] = {"updated": 0}
        with Session(db.engine) as session:
            resources = list(
                session.exec(
                    select(MailboxResourceModel).where(
                        MailboxResourceModel.status.in_(
                            (RESOURCE_PENDING_REVIEW, RESOURCE_ARCHIVED)
                        )
                    )
                ).all()
            )
            for resource in resources:
                metadata = resource.get_metadata()
                if metadata.get("review_category"):
                    continue
                reason = _text(
                    metadata.get("review_reason") or metadata.get("last_failure_reason")
                )
                if not reason:
                    continue
                review = classify_failure(reason)
                metadata.update(review)
                if (
                    review["review_category"] == REVIEW_CATEGORY_DEAD
                    and resource.status == RESOURCE_PENDING_REVIEW
                ):
                    resource.status = RESOURCE_ARCHIVED
                    metadata["archived_reason"] = reason
                resource.set_metadata(metadata)
                resource.updated_at = _utcnow()
                session.add(resource)
                counts["updated"] += 1
                category = str(review["review_category"])
                counts[category] = counts.get(category, 0) + 1
            session.commit()
        return counts

    def release_resource(self, resource_id: int, *, reason: str = "用户释放") -> bool:
        with Session(db.engine) as session:
            resource = session.get(MailboxResourceModel, int(resource_id))
            if resource is None:
                return False
            if resource.status == RESOURCE_BOUND:
                raise ValueError("已关联 GPT 账户的邮箱不能释放；删除账户后只会归档")
            active = session.exec(
                select(MailboxAllocationModel)
                .where(MailboxAllocationModel.resource_id == int(resource_id))
                .where(MailboxAllocationModel.status == ALLOCATION_ACTIVE)
            ).first()
            allocation_id = active.id if active else ""
        if allocation_id:
            self.release(allocation_id, outcome=ALLOCATION_CANCELLED, reason=reason)
        return True

    @staticmethod
    def public_resource_id(resource_id: int) -> str:
        return f"mbr_{int(resource_id)}"

    @staticmethod
    def parse_public_resource_id(value: str) -> int | None:
        raw = _text(value)
        if not raw.startswith("mbr_"):
            return None
        try:
            return int(raw[4:])
        except ValueError:
            return None

    @staticmethod
    def allocation_id_from_platform(platform: Any) -> str:
        identity = getattr(platform, "_last_identity", None)
        metadata = dict(getattr(identity, "metadata", {}) or {})
        return _text(metadata.get("mailbox_allocation_id"))

    @staticmethod
    def allocation_id_from_account(account: Any) -> str:
        extra = dict(getattr(account, "extra", {}) or {})
        identity = dict(extra.get("identity") or {})
        metadata = dict(identity.get("metadata") or {})
        return _text(metadata.get("mailbox_allocation_id"))

    @staticmethod
    def _allocation_value(
        allocation: MailboxAllocationModel,
        resource: MailboxResourceModel,
    ) -> MailboxAllocation:
        return MailboxAllocation(
            id=allocation.id,
            resource_id=int(resource.id or 0),
            attempt_id=allocation.attempt_id,
            address=resource.address,
            provider_name=resource.provider_name,
        )

    @classmethod
    def _serialize_resource(
        cls,
        resource: MailboxResourceModel,
        latest: MailboxAllocationModel | None,
        link: MailboxAccountLinkModel | None,
    ) -> dict[str, Any]:
        metadata = resource.get_metadata()
        review_category = _text(metadata.get("review_category"))
        if not review_category and resource.status in {
            RESOURCE_PENDING_REVIEW,
            RESOURCE_ARCHIVED,
        }:
            legacy_reason = _text(
                metadata.get("review_reason") or metadata.get("last_failure_reason")
            )
            if legacy_reason:
                review = classify_failure(legacy_reason)
                metadata = {**review, **metadata}
                review_category = _text(review.get("review_category"))
        public_id = cls.public_resource_id(int(resource.id or 0))
        return {
            "id": public_id,
            "resource_kind": "address",
            "mailbox_account_id": public_id,
            "mailbox_address_id": public_id,
            "address": resource.address,
            "address_type": "alias"
            if resource.parent_address
            and resource.parent_address.lower() != resource.address.lower()
            else "primary",
            "provider": resource.provider_name,
            "parent_email": resource.parent_address,
            "login_account": resource.parent_address,
            "status": resource.status,
            "mailbox_status": "inactive"
            if resource.status in {RESOURCE_EXPIRED, RESOURCE_ARCHIVED}
            else "active",
            "reserved": resource.status in {RESOURCE_ALLOCATED, RESOURCE_BOUND},
            "reserved_for": {
                "task_id": latest.task_id,
                "subtask_id": latest.subtask_id,
                "platform": latest.platform,
            }
            if latest and latest.status == ALLOCATION_ACTIVE
            else {},
            "usage": {},
            "review_category": review_category,
            "failure_code": _text(metadata.get("failure_code")),
            "failure_stage": _text(metadata.get("failure_stage")),
            "mailbox_consumed": metadata.get("mailbox_consumed"),
            "recoverable": metadata.get("recoverable"),
            "recover_action": _text(metadata.get("recover_action")),
            "review_reason": _text(
                metadata.get("review_reason") or metadata.get("last_failure_reason")
            ),
            "archived_reason": _text(metadata.get("archived_reason")),
            "metadata": metadata,
            "chatgpt_account_id": int(link.account_id) if link and link.account_id else None,
            "chatgpt_account_email": link.account_email if link else "",
            "link_id": f"mbl_{link.id}" if link and link.id else "",
            "link_status": "archived" if link and link.archived_at else ("active" if link else ""),
            "allocation_id": latest.id if latest else "",
            "allocation_status": latest.status if latest else "",
            "allocation_reason": latest.reason if latest else "",
            "updated_at": serialize_datetime(resource.updated_at) or "",
            "created_at": serialize_datetime(resource.created_at) or "",
        }
