"""Login/recovery flow for mailboxes stuck in pending_review."""
from __future__ import annotations

from datetime import datetime, timezone
import secrets
import string
import time
import uuid
from typing import Any, Callable

from sqlmodel import Session, select

from core.base_platform import Account, AccountStatus
from core.db import (
    AccountAuthCredentialModel,
    AccountModel,
    MailboxAccountLinkModel,
    MailboxAllocationModel,
    MailboxResourceModel,
    engine,
    save_account,
)
from core.mailbox_lifecycle import (
    RESOURCE_ARCHIVED,
    RESOURCE_BOUND,
    RESOURCE_PENDING_REVIEW,
)
from core.mailbox_store import MailboxStore
from platforms.chatgpt.protocol_login import ChatGPTProtocolLogin


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _utcnow_iso() -> str:
    return _utcnow().isoformat().replace("+00:00", "Z")


def generate_recovery_password() -> str:
    chars = [secrets.choice(string.ascii_letters + string.digits) for _ in range(12)]
    chars.extend(["A", "a", "2", "#"])
    secrets.SystemRandom().shuffle(chars)
    return "".join(chars)


def _resource_json(resource: MailboxResourceModel) -> dict[str, Any]:
    metadata = resource.get_metadata()
    return {
        "resource_id": int(resource.id or 0),
        "email": resource.address,
        "provider_name": resource.provider_name,
        "status": resource.status,
        "review_category": str(metadata.get("review_category") or ""),
        "failure_code": str(metadata.get("failure_code") or ""),
        "failure_stage": str(metadata.get("failure_stage") or ""),
        "recoverable": bool(metadata.get("recoverable")),
        "recover_action": str(metadata.get("recover_action") or ""),
        "recovery_attempts": int(metadata.get("recovery_attempts") or 0),
        "recovery_next_at": float(metadata.get("recovery_next_at") or 0),
        "recovery_last_error": str(metadata.get("recovery_last_error") or ""),
        "recovery_exhausted": bool(metadata.get("recovery_exhausted")),
        "last_failure_reason": str(metadata.get("last_failure_reason") or metadata.get("review_reason") or ""),
    }


def list_pending_recoverable_resources() -> list[dict[str, Any]]:
    with Session(engine) as session:
        rows = session.exec(
            select(MailboxResourceModel)
            .where(MailboxResourceModel.status == RESOURCE_PENDING_REVIEW)
            .order_by(MailboxResourceModel.updated_at, MailboxResourceModel.id)
        ).all()
    result = []
    for resource in rows:
        item = _resource_json(resource)
        if (
            item["review_category"] == "consumed_login"
            or item["recover_action"] == "login"
            or item["recoverable"]
        ):
            result.append(item)
    return result


def get_recoverable_resource(resource_id: int) -> dict[str, Any]:
    with Session(engine) as session:
        resource = session.get(MailboxResourceModel, int(resource_id))
        if resource is None:
            raise RuntimeError(f"邮箱资源不存在: {resource_id}")
        item = _resource_json(resource)
        if resource.status != RESOURCE_PENDING_REVIEW:
            raise RuntimeError(f"邮箱状态不是待复核: {resource.status}")
        if not (
            item["review_category"] == "consumed_login"
            or item["recover_action"] == "login"
            or item["recoverable"]
        ):
            raise RuntimeError("该待复核邮箱不支持登录恢复")
        return item


def record_recovery_failure(
    resource_id: int,
    error: str,
    *,
    max_attempts: int = 2,
    cooldown_seconds: int = 600,
) -> dict[str, Any]:
    now = time.time()
    with Session(engine) as session:
        resource = session.get(MailboxResourceModel, int(resource_id))
        if resource is None:
            raise RuntimeError(f"邮箱资源不存在: {resource_id}")
        metadata = resource.get_metadata()
        attempts = int(metadata.get("recovery_attempts") or 0) + 1
        metadata["recovery_attempts"] = attempts
        metadata["recovery_last_at"] = _utcnow_iso()
        metadata["recovery_last_error"] = str(error or "")[:500]
        metadata["recovery_exhausted"] = attempts >= max(int(max_attempts), 1)
        metadata["recovery_next_at"] = 0.0 if metadata["recovery_exhausted"] else now + max(int(cooldown_seconds), 0)
        resource.set_metadata(metadata)
        resource.updated_at = _utcnow()
        session.add(resource)
        session.commit()
        return _resource_json(resource)


def clear_recovery_failure(resource_id: int) -> None:
    with Session(engine) as session:
        resource = session.get(MailboxResourceModel, int(resource_id))
        if resource is None:
            return
        metadata = resource.get_metadata()
        metadata.pop("recovery_attempts", None)
        metadata.pop("recovery_next_at", None)
        metadata.pop("recovery_last_error", None)
        metadata.pop("recovery_last_at", None)
        metadata.pop("recovery_exhausted", None)
        resource.set_metadata(metadata)
        session.add(resource)
        session.commit()


def allow_manual_recovery(resource_id: int) -> None:
    """Clear exhausted/cooldown flags so the operator can retry manually."""
    with Session(engine) as session:
        resource = session.get(MailboxResourceModel, int(resource_id))
        if resource is None or resource.status != RESOURCE_PENDING_REVIEW:
            return
        metadata = resource.get_metadata()
        changed = False
        if metadata.get("recovery_exhausted"):
            metadata.pop("recovery_exhausted", None)
            changed = True
        if float(metadata.get("recovery_next_at") or 0) > 0:
            metadata["recovery_next_at"] = 0.0
            changed = True
        if not changed:
            return
        resource.set_metadata(metadata)
        resource.updated_at = _utcnow()
        session.add(resource)
        session.commit()


def delete_pending_recovery_resource(resource_id: int) -> bool:
    """Remove one record from the pending-review list by archiving the resource."""
    with Session(engine) as session:
        resource = session.get(MailboxResourceModel, int(resource_id))
        if resource is None or resource.status != RESOURCE_PENDING_REVIEW:
            return False
        metadata = resource.get_metadata()
        metadata["pending_review_deleted_at"] = _utcnow_iso()
        metadata["pending_review_deleted_reason"] = "用户从待复核恢复列表删除"
        metadata.pop("recovery_next_at", None)
        resource.set_metadata(metadata)
        resource.status = RESOURCE_ARCHIVED
        resource.updated_at = _utcnow()
        session.add(resource)
        session.commit()
        return True


def _bind_recovered_account(resource_id: int, *, account_id: int, email: str) -> None:
    now = _utcnow()
    with Session(engine) as session:
        resource = session.get(MailboxResourceModel, int(resource_id))
        if resource is None:
            raise RuntimeError(f"邮箱资源不存在: {resource_id}")
        existing_resource_link = session.exec(
            select(MailboxAccountLinkModel).where(
                MailboxAccountLinkModel.resource_id == int(resource_id)
            )
        ).first()
        existing_account_link = session.exec(
            select(MailboxAccountLinkModel).where(
                MailboxAccountLinkModel.account_id == int(account_id)
            )
        ).first()
        if existing_resource_link or existing_account_link:
            link = existing_resource_link or existing_account_link
            if not (
                link
                and int(link.resource_id or 0) == int(resource_id)
                and int(link.account_id or 0) == int(account_id)
            ):
                raise RuntimeError("GPT 账号与该邮箱的一对一绑定关系冲突")
            link.archived_at = None
            session.add(link)
        else:
            allocation_id = f"recover_{uuid.uuid4().hex}"
            session.add(
                MailboxAllocationModel(
                    id=allocation_id,
                    resource_id=int(resource_id),
                    attempt_id=f"recover:{resource_id}:{allocation_id}",
                    task_id="pending-review-recovery",
                    subtask_id="",
                    platform="chatgpt",
                    status="succeeded",
                    reason="pending_review_login_recovery",
                    account_id=int(account_id),
                    started_at=now,
                    finished_at=now,
                    updated_at=now,
                )
            )
            session.flush()
            session.add(
                MailboxAccountLinkModel(
                    resource_id=int(resource_id),
                    allocation_id=allocation_id,
                    account_id=int(account_id),
                    account_id_snapshot=int(account_id),
                    account_email=email,
                    platform="chatgpt",
                    linked_at=now,
                )
            )
        metadata = resource.get_metadata()
        for key in (
            "failure_count",
            "cooldown_until",
            "last_failure_at",
            "last_failure_reason",
            "review_category",
            "failure_code",
            "failure_stage",
            "mailbox_consumed",
            "recoverable",
            "recover_action",
            "review_reason",
            "reviewed_at",
            "archived_reason",
            "recovery_attempts",
            "recovery_next_at",
            "recovery_last_error",
            "recovery_last_at",
            "recovery_exhausted",
        ):
            metadata.pop(key, None)
        metadata["recovered_at"] = _utcnow_iso()
        metadata["recovery_source"] = "pending_review_login_recovery"
        resource.set_metadata(metadata)
        resource.status = RESOURCE_BOUND
        resource.updated_at = now
        session.add(resource)
        session.commit()


def _save_recovered_account(
    *,
    email: str,
    password: str,
    result: dict[str, Any],
) -> tuple[int, bool]:
    from core.account_graph import patch_account_graph

    existing = None
    with Session(engine) as session:
        existing = session.exec(
            select(AccountModel).where(AccountModel.platform == "chatgpt")
        ).all()
        existing = next((item for item in existing if str(item.email or "").strip().lower() == email.lower()), None)
    existing_account_id = int(existing.id or 0) if existing is not None else 0

    profile = result.get("profile") if isinstance(result.get("profile"), dict) else {}
    account_id_value = str(result.get("account_id") or profile.get("id") or "")
    access_token = str(result.get("access_token") or "")
    if not access_token:
        raise RuntimeError("登录成功但未返回 access_token")
    extra: dict[str, Any] = {}
    for key in (
        "access_token",
        "refresh_token",
        "id_token",
        "session_token",
        "account_id",
        "workspace_id",
        "client_id",
        "totp_secret",
        "totp_enabled",
        "mfa_enabled",
        "totp_setup_status",
        "totp_setup_error",
        "totp_pending_enrollment",
        "registration_auth_mode",
        "checked_at",
        "last_login_at",
        "last_login_status",
        "last_login_auth_mode",
        "last_login_failure_code",
    ):
        value = result.get(key)
        if value in (None, ""):
            continue
        if key == "totp_pending_enrollment" and isinstance(value, dict):
            import json

            value = json.dumps(value, separators=(",", ":"))
        extra[key] = value
    cookies = result.get("cookies")
    if cookies not in (None, ""):
        if isinstance(cookies, (dict, list)):
            import json

            cookies = json.dumps(cookies, ensure_ascii=False, separators=(",", ":"))
        extra["cookies"] = str(cookies)
    extra["profile"] = profile
    extra["remote_email"] = str(profile.get("email") or email).strip()
    extra["email"] = email
    extra["account_id"] = account_id_value
    extra["account_source"] = "pending_review_login_recovery"
    if password:
        extra["password"] = password

    if existing_account_id:
        local_account_id = existing_account_id
    else:
        account = Account(
            platform="chatgpt",
            email=email,
            password=password or "",
            user_id=account_id_value,
            token=access_token,
            status=AccountStatus.REGISTERED,
            extra=extra,
        )
        saved = save_account(account)
        local_account_id = int(saved.id or 0)

    auth_mode = str(result.get("registration_auth_mode") or ("password_totp" if result.get("totp_secret") else "email_otp"))
    totp_status = str(
        result.get("totp_setup_status")
        or ("succeeded" if result.get("totp_secret") else "not_configured")
    )
    now = _utcnow_iso()
    credential_updates: dict[str, Any] = {}
    for key in (
        "access_token",
        "refresh_token",
        "id_token",
        "session_token",
        "account_id",
        "workspace_id",
        "cookies",
        "totp_secret",
        "totp_pending_enrollment",
    ):
        value = extra.get(key)
        if value not in (None, ""):
            credential_updates[key] = value
    with Session(engine) as session:
        model = session.get(AccountModel, local_account_id)
        if model is None:
            raise RuntimeError("保存恢复账号失败")
        if password:
            model.password = password
        if account_id_value:
            model.user_id = account_id_value
        model.updated_at = _utcnow()
        patch_account_graph(
            session,
            model,
            summary_updates={
                "checked_at": now,
                "valid": True,
                "last_error": "",
                "profile": profile,
                "remote_email": email,
                "registration_auth_mode": auth_mode,
                "security_raw": {
                    "last_login_at": now,
                    "last_login_status": "succeeded",
                    "last_login_auth_mode": auth_mode,
                    "last_login_failure_code": "",
                    "totp_setup_status": totp_status,
                    "totp_setup_error": str(result.get("totp_setup_error") or "")[:500],
                    "recovery_source": "pending_review_login_recovery",
                    "recovered_at": now,
                },
            },
            credential_updates=credential_updates,
        )
        session.add(model)
        session.commit()
    return local_account_id, totp_status == "succeeded"


def _make_otp_callback(
    mailbox: Any,
    mailbox_account: Any,
    *,
    otp_timeout: int,
    label: str,
    log_fn: Callable[[str], None],
) -> Callable[[], str]:
    before_ids = mailbox.get_current_ids(mailbox_account)

    def _callback() -> str:
        log_fn(f"等待{label}邮箱验证码（最长 {otp_timeout} 秒）...")
        code = mailbox.wait_for_code(
            mailbox_account,
            keyword="",
            timeout=otp_timeout,
            before_ids=before_ids,
        )
        if not code:
            raise RuntimeError(f"未获取到{label}邮箱验证码")
        log_fn(f"已获取{label}邮箱验证码")
        return str(code)

    return _callback


def _new_login_worker(proxy: str | None, log_fn: Callable[[str], None]) -> ChatGPTProtocolLogin:
    return ChatGPTProtocolLogin(
        proxy=proxy,
        otp_callback=None,
        log_fn=log_fn,
    )


def _close_worker(worker: ChatGPTProtocolLogin) -> None:
    try:
        worker.sentinel.close()
    except Exception:
        pass


def recover_pending_mailbox(
    resource_id: int,
    *,
    proxy: str | None = None,
    otp_timeout: int = 180,
    enable_2fa: bool = True,
    log_fn: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    log = log_fn or (lambda _message: None)
    resource = get_recoverable_resource(resource_id)
    email = str(resource["email"] or "").strip()
    provider = str(resource["provider_name"] or "api_mailbox").strip()
    if provider != "api_mailbox":
        error = f"待复核登录恢复目前仅支持 api_mailbox，当前 provider={provider}"
        log(error)
        return {"ok": False, "resource_id": int(resource_id), "email": email, "error": error}
    log(f"开始待复核邮箱登录恢复: {email}（resource #{resource_id}）")
    steps: list[str] = []
    try:
        mailbox, mailbox_account, _context = MailboxStore().resolve_mailbox_for_address(
            mailbox_address_id=f"mbr_{int(resource_id)}",
            proxy=None,
            extra={},
        )
    except Exception as exc:
        error = f"无法初始化邮箱取码: {str(exc)[:300]}"
        log(error)
        return {"ok": False, "resource_id": int(resource_id), "email": email, "error": error}

    password = generate_recovery_password()
    login_result: dict[str, Any] | None = None
    password_saved = False
    errors: list[str] = []
    existing_totp_secret = ""
    try:
        with Session(engine) as session:
            existing_account = next(
                (
                    item
                    for item in session.exec(
                        select(AccountModel).where(AccountModel.platform == "chatgpt")
                    ).all()
                    if str(item.email or "").strip().lower() == email.lower()
                ),
                None,
            )
            if existing_account is not None:
                totp_row = session.exec(
                    select(AccountAuthCredentialModel)
                    .where(AccountAuthCredentialModel.account_id == int(existing_account.id or 0))
                    .where(AccountAuthCredentialModel.key == "totp_secret")
                ).first()
                if totp_row is not None:
                    existing_totp_secret = str(totp_row.value or "").strip()
    except Exception:
        existing_totp_secret = ""
    if existing_totp_secret:
        log("检测到本地已有恢复账号，登录时将复用已保存的 TOTP 密钥")

    # 方案 A：邮箱 OTP 重置密码 → 用新密码登录（账号已设置过密码时成功率高）
    try:
        log("恢复方案 A: 尝试邮箱验证码重置密码...")
        worker = _new_login_worker(proxy, log)
        try:
            otp_cb = _make_otp_callback(
                mailbox, mailbox_account, otp_timeout=max(int(otp_timeout), 30),
                label="重置密码", log_fn=log,
            )
            worker.reset_password_existing(
                email=email,
                new_password=password,
                totp_secret=existing_totp_secret,
                otp_callback=otp_cb,
            )
        finally:
            _close_worker(worker)
        password_saved = True
        steps.append("reset_password:ok")
        log("重置密码成功，正在使用新密码登录并验证...")
        worker = _new_login_worker(proxy, log)
        try:
            otp_cb = _make_otp_callback(
                mailbox, mailbox_account, otp_timeout=max(int(otp_timeout), 30),
                label="登录", log_fn=log,
            )
            login_result = worker.login_existing(
                email=email,
                password=password,
                totp_secret=existing_totp_secret,
                otp_callback=otp_cb,
                enable_2fa=bool(enable_2fa),
            )
        finally:
            _close_worker(worker)
        steps.append("login_with_new_password:ok")
    except Exception as exc:
        error = str(exc)[:300]
        errors.append(f"方案A失败: {error}")
        steps.append(f"reset_password:{error}")
        log(f"方案 A 失败: {error}")

    # 方案 B：邮箱验证码免密登录
    if login_result is None:
        try:
            log("恢复方案 B: 尝试邮箱验证码登录...")
            worker = _new_login_worker(proxy, log)
            try:
                otp_cb = _make_otp_callback(
                    mailbox, mailbox_account, otp_timeout=max(int(otp_timeout), 30),
                    label="登录", log_fn=log,
                )
                login_result = worker.login_existing(
                    email=email,
                    password="",
                    totp_secret=existing_totp_secret,
                    otp_callback=otp_cb,
                    enable_2fa=bool(enable_2fa),
                )
            finally:
                _close_worker(worker)
            steps.append("passwordless_login:ok")
            log("邮箱验证码登录成功")
            if not password_saved:
                reset_succeeded = False
                try:
                    log("登录成功，尝试通过邮箱验证码重置为新密码...")
                    worker = _new_login_worker(proxy, log)
                    try:
                        otp_cb = _make_otp_callback(
                            mailbox, mailbox_account, otp_timeout=max(int(otp_timeout), 30),
                            label="重置密码", log_fn=log,
                        )
                        worker.reset_password_existing(
                            email=email,
                            new_password=password,
                            totp_secret=existing_totp_secret,
                            otp_callback=otp_cb,
                        )
                    finally:
                        _close_worker(worker)
                    reset_succeeded = True
                    password_saved = True
                    steps.append("reset_password_after_login:ok")
                    log("密码已重置为新密码")
                except Exception as exc:
                    error = str(exc)[:240]
                    steps.append(f"reset_password_after_login:{error}")
                    log(f"登录成功，但设置新密码失败（账号仍可按本次登录 token 恢复）: {error}")
                if reset_succeeded:
                    final_totp_secret = str(
                        login_result.get("totp_secret")
                        or existing_totp_secret
                        or ""
                    )
                    final_enable_2fa = bool(enable_2fa) and not final_totp_secret
                    login_result = None
                    relogin_errors: list[str] = []
                    log("密码重置成功，正在使用新密码重新登录以获取最终有效凭据...")
                    try:
                        worker = _new_login_worker(proxy, log)
                        try:
                            otp_cb = _make_otp_callback(
                                mailbox, mailbox_account, otp_timeout=max(int(otp_timeout), 30),
                                label="登录", log_fn=log,
                            )
                            login_result = worker.login_existing(
                                email=email,
                                password=password,
                                totp_secret=final_totp_secret,
                                otp_callback=otp_cb,
                                enable_2fa=final_enable_2fa,
                            )
                        finally:
                            _close_worker(worker)
                        steps.append("relogin_after_reset_password:ok")
                    except Exception as exc:
                        relogin_errors.append(str(exc)[:240])
                        steps.append(
                            f"relogin_after_reset_password:{relogin_errors[-1]}"
                        )
                        log(
                            "新密码登录失败，尝试使用邮箱验证码重新登录获取最终凭据: "
                            f"{relogin_errors[-1]}"
                        )
                    if login_result is None:
                        try:
                            worker = _new_login_worker(proxy, log)
                            try:
                                otp_cb = _make_otp_callback(
                                    mailbox, mailbox_account, otp_timeout=max(int(otp_timeout), 30),
                                    label="登录", log_fn=log,
                                )
                                login_result = worker.login_existing(
                                    email=email,
                                    password="",
                                    totp_secret=final_totp_secret,
                                    otp_callback=otp_cb,
                                    enable_2fa=final_enable_2fa,
                                )
                            finally:
                                _close_worker(worker)
                            steps.append("passwordless_relogin_after_reset_password:ok")
                        except Exception as exc:
                            error = str(exc)[:240]
                            relogin_errors.append(error)
                            steps.append(
                                f"passwordless_relogin_after_reset_password:{error}"
                            )
                            log(f"邮箱验证码重新登录失败: {error}")
                    if login_result is None:
                        error = "；".join(relogin_errors) or "密码已重置但重新登录未完成"
                        errors.append(f"方案B改密后重新登录失败: {error}")
                        log(f"密码重置成功但重新登录失败，不保存已失效旧 token: {error[:300]}")
                    else:
                        if final_totp_secret:
                            login_result["totp_secret"] = (
                                str(login_result.get("totp_secret") or "") or final_totp_secret
                            )
                            login_result["totp_enabled"] = True
                            login_result["mfa_enabled"] = True
                            if not login_result.get("totp_setup_status"):
                                login_result["totp_setup_status"] = "already_enabled"
                        log("已使用新密码重新登录并获取最终有效凭据")
        except Exception as exc:
            error = str(exc)[:300]
            errors.append(f"方案B失败: {error}")
            steps.append(f"passwordless_login:{error}")
            log(f"方案 B 失败: {error}")

    # 方案 C：post_login_add_password 补设密码后登录
    if login_result is None and not password_saved:
        try:
            log("恢复方案 C: 尝试补设密码流程...")
            worker = _new_login_worker(proxy, log)
            try:
                otp_cb = _make_otp_callback(
                    mailbox, mailbox_account, otp_timeout=max(int(otp_timeout), 30),
                    label="补设密码", log_fn=log,
                )
                worker.add_password_existing(
                    email=email,
                    new_password=password,
                    totp_secret=existing_totp_secret,
                    otp_callback=otp_cb,
                )
            finally:
                _close_worker(worker)
            password_saved = True
            steps.append("add_password:ok")
            worker = _new_login_worker(proxy, log)
            try:
                otp_cb = _make_otp_callback(
                    mailbox, mailbox_account, otp_timeout=max(int(otp_timeout), 30),
                    label="登录", log_fn=log,
                )
                login_result = worker.login_existing(
                    email=email,
                    password=password,
                    totp_secret=existing_totp_secret,
                    otp_callback=otp_cb,
                    enable_2fa=bool(enable_2fa),
                )
            finally:
                _close_worker(worker)
            steps.append("login_after_add_password:ok")
        except Exception as exc:
            error = str(exc)[:300]
            errors.append(f"方案C失败: {error}")
            steps.append(f"add_password:{error}")
            log(f"方案 C 失败: {error}")

    if login_result is None:
        error = "；".join(errors) if errors else "登录恢复失败"
        log(f"恢复失败: {error[:500]}")
        return {
            "ok": False,
            "resource_id": int(resource_id),
            "email": email,
            "error": error[:500],
            "steps": steps,
            "password_saved": password_saved,
        }
    if existing_totp_secret:
        if not login_result.get("totp_secret"):
            login_result["totp_secret"] = existing_totp_secret
        login_result["totp_enabled"] = True
        login_result["mfa_enabled"] = True
        if not login_result.get("totp_setup_status"):
            login_result["totp_setup_status"] = "succeeded"

    try:
        local_account_id, totp_enabled = _save_recovered_account(
            email=email,
            password=password if password_saved else "",
            result=login_result,
        )
        log(f"恢复账号已保存: 账号 #{local_account_id}，2FA={'已开启' if totp_enabled else '未开启'}")
    except Exception as exc:
        error = f"保存恢复账号失败: {str(exc)[:300]}"
        log(error)
        return {
            "ok": False,
            "resource_id": int(resource_id),
            "email": email,
            "error": error,
            "steps": steps,
            "password_saved": password_saved,
        }

    try:
        _bind_recovered_account(resource_id, account_id=local_account_id, email=email)
        log(f"邮箱 {email} 已从待复核恢复并绑定账号 #{local_account_id}")
    except Exception as exc:
        error = f"账号已保存但绑定邮箱失败: {str(exc)[:300]}"
        log(error)
        return {
            "ok": False,
            "resource_id": int(resource_id),
            "email": email,
            "account_id": local_account_id,
            "error": error,
            "steps": steps,
            "password_saved": password_saved,
        }

    return {
        "ok": True,
        "resource_id": int(resource_id),
        "email": email,
        "account_id": local_account_id,
        "password_saved": password_saved,
        "totp_enabled": totp_enabled,
        "steps": steps,
        "message": f"登录恢复成功，已保存账号 #{local_account_id}" + ("（含 2FA）" if totp_enabled else ""),
    }
