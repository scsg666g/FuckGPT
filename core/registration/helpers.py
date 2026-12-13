from __future__ import annotations

from typing import Any

from core.base_mailbox import MailboxCodeTimeout

from .errors import BrowserReuseRequiredError, IdentityResolutionError, RegistrationUnsupportedError
from .models import RegistrationContext


def has_reusable_oauth_browser(identity: Any) -> bool:
    return bool((getattr(identity, "chrome_user_data_dir", "") or "").strip() or (getattr(identity, "chrome_cdp_url", "") or "").strip())


def resolve_timeout(extra: dict[str, Any], keys: tuple[str, ...], default: int) -> int:
    for key in keys:
        value = extra.get(key)
        if value not in (None, ""):
            return int(value)
    return int(default)


def ensure_identity_email(ctx: RegistrationContext, message: str) -> None:
    if not getattr(ctx.identity, "email", ""):
        raise IdentityResolutionError(message)


def ensure_mailbox_identity(ctx: RegistrationContext, message: str) -> None:
    if not getattr(ctx.identity, "has_mailbox", False):
        raise IdentityResolutionError(message)


def ensure_oauth_executor_allowed(ctx: RegistrationContext, allowed_executor_types: tuple[str, ...] | None, message: str | None = None) -> None:
    if not allowed_executor_types:
        return
    if ctx.executor_type not in allowed_executor_types:
        expected = ", ".join(allowed_executor_types)
        raise RegistrationUnsupportedError(message or f"{ctx.platform_display_name} 当前 OAuth 仅支持 executor_type={expected}")


def ensure_oauth_browser_reuse(ctx: RegistrationContext, message: str) -> None:
    if not has_reusable_oauth_browser(ctx.identity):
        raise BrowserReuseRequiredError(message)


def _raise_if_cancelled(platform: Any) -> None:
    checker = getattr(platform, "raise_if_cancelled", None)
    if callable(checker):
        checker()


def build_otp_callback(
    ctx: RegistrationContext,
    *,
    keyword: str = "",
    timeout: int | None = None,
    code_pattern: str | None = None,
    wait_message: str = "等待验证码...",
    success_label: str = "验证码",
):
    mailbox = getattr(ctx.platform, "mailbox", None)
    mail_acct = getattr(ctx.identity, "mailbox_account", None)
    if not mailbox or not mail_acct:
        return None

    before_ids_ref = {"value": getattr(ctx.identity, "before_ids", set())}

    def otp_cb():
        _raise_if_cancelled(ctx.platform)
        ctx.log(wait_message)
        kwargs = {"keyword": keyword, "before_ids": before_ids_ref["value"]}
        if timeout is not None:
            kwargs["timeout"] = timeout
        if code_pattern:
            kwargs["code_pattern"] = code_pattern
        try:
            code = mailbox.wait_for_code(mail_acct, **kwargs)
        except MailboxCodeTimeout as exc:
            # Isolated browser workers can wrap the exception before it reaches the task.
            ctx.platform.mailbox_code_timeout = str(exc)
            raise
        ctx.platform.mailbox_code_timeout = ""
        _raise_if_cancelled(ctx.platform)
        if code:
            ctx.log(f"{success_label}已获取")
        return code

    def refresh_before_ids():
        _raise_if_cancelled(ctx.platform)
        before_ids_ref["value"] = mailbox.get_current_ids(mail_acct)
        return before_ids_ref["value"]

    otp_cb.refresh_before_ids = refresh_before_ids  # type: ignore[attr-defined]

    return otp_cb


def build_link_callback(
    ctx: RegistrationContext,
    *,
    keyword: str = "",
    timeout: int | None = None,
    wait_message: str = "等待验证链接邮件...",
    success_label: str = "验证链接",
    preview_chars: int = 80,
):
    mailbox = getattr(ctx.platform, "mailbox", None)
    mail_acct = getattr(ctx.identity, "mailbox_account", None)
    if not mailbox or not mail_acct:
        return None

    def link_cb():
        _raise_if_cancelled(ctx.platform)
        ctx.log(wait_message)
        before_ids = mailbox.get_current_ids(mail_acct)
        kwargs = {"keyword": keyword, "before_ids": before_ids}
        if timeout is not None:
            kwargs["timeout"] = timeout
        link = mailbox.wait_for_link(mail_acct, **kwargs)
        _raise_if_cancelled(ctx.platform)
        if link:
            preview = link if len(link) <= preview_chars else f"{link[:preview_chars]}..."
            ctx.log(f"{success_label}: {preview}")
        return link

    return link_cb
