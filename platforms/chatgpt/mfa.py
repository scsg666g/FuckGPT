"""TOTP 2FA enrollment / challenge helpers for ChatGPT accounts.

The enrollment flow follows the observed OpenAI web backend:
  1. GET  /backend-api/accounts/mfa_info
  2. POST /backend-api/accounts/mfa/enroll              -> secret + session_id + factor.id
  3. POST /backend-api/accounts/mfa/user/activate_enrollment  (current TOTP code)
  4. GET  /backend-api/accounts/mfa_info                -> optional confirmation

Transport is injected so the same logic works with curl_cffi (protocol
registration) and page-internal fetch (browser automation).
"""
from __future__ import annotations

from typing import Any, Callable

from .constants import CHATGPT_APP
from core.totp import totp_code

MFA_INFO_URL = f"{CHATGPT_APP}/backend-api/accounts/mfa_info"
MFA_ENROLL_URL = f"{CHATGPT_APP}/backend-api/accounts/mfa/enroll"
MFA_ACTIVATE_URL = f"{CHATGPT_APP}/backend-api/accounts/mfa/user/activate_enrollment"

RequestFn = Callable[[str, str, dict[str, str], dict[str, Any] | None], tuple[int, Any, str]]


class TotpSetupError(RuntimeError):
    """2FA setup failed; ``pending`` keeps secret material when safe to retry."""

    def __init__(self, message: str, *, pending: dict[str, Any] | None = None):
        super().__init__(message)
        self.pending = dict(pending) if isinstance(pending, dict) and pending else None


def _unwrap(payload: Any) -> dict[str, Any]:
    if not isinstance(payload, dict):
        return {}
    nested = payload.get("data")
    if isinstance(nested, dict) and not any(
        key in payload
        for key in ("secret", "session_id", "mfa_enabled", "success", "factors", "error")
    ):
        merged = dict(nested)
        for key in ("success", "error", "message"):
            if key in payload and key not in merged:
                merged[key] = payload[key]
        return merged
    return payload


def _response_error(status: int, payload: Any, text: str) -> str:
    data = _unwrap(payload)
    error = data.get("error")
    if isinstance(error, dict):
        code = str(error.get("code") or error.get("type") or "").strip()
        message = str(error.get("message") or "").strip()
        if code and message and code not in message:
            return f"{code}: {message}"
        if code or message:
            return code or message
    if isinstance(error, str) and error.strip():
        return error.strip()
    for key in ("message", "detail", "reason", "code"):
        value = data.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    snippet = str(text or "").strip().replace("\n", " ")[:200]
    return snippet or f"HTTP {status}"


def _headers(access_token: str, device_id: str, language: str = "en-US") -> dict[str, str]:
    return {
        "accept": "application/json",
        "content-type": "application/json",
        "authorization": f"Bearer {access_token}",
        "oai-device-id": str(device_id or ""),
        "oai-language": str(language or "en-US"),
        "origin": CHATGPT_APP,
        "referer": f"{CHATGPT_APP}/",
    }


def _factor_id(info: dict[str, Any]) -> str:
    factors = info.get("factors")
    factor = None
    if isinstance(factors, dict):
        factor = factors.get("totp")
    elif isinstance(factors, list):
        factor = next(
            (
                item
                for item in factors
                if isinstance(item, dict)
                and str(item.get("type") or item.get("factor_type") or "").lower() in {"totp", ""}
            ),
            None,
        )
    if isinstance(factor, dict):
        return str(factor.get("id") or "").strip()
    return ""


def _pending_valid(pending: dict[str, Any] | None) -> dict[str, Any] | None:
    if not isinstance(pending, dict):
        return None
    secret = str(pending.get("secret") or "").strip()
    session_id = str(pending.get("session_id") or "").strip()
    if not secret or not session_id:
        return None
    return {
        "secret": secret,
        "session_id": session_id,
        "factor_id": str(pending.get("factor_id") or "").strip(),
    }


def setup_totp(
    request: RequestFn,
    *,
    access_token: str,
    device_id: str,
    log: Callable[[str], None] | None = None,
    pending: dict[str, Any] | None = None,
    language: str = "en-US",
) -> dict[str, Any]:
    """Enroll and activate TOTP for an authenticated account.

    Returns a dict containing ``totp_secret``, ``totp_enabled`` and
    ``mfa_enabled``. On activation ambiguity raises ``TotpSetupError`` carrying
    ``pending`` so callers can persist the one-time secret before retrying.
    """
    emit = log or (lambda _message: None)
    if not str(access_token or "").strip():
        raise RuntimeError("开启 2FA 缺少 access_token")
    headers = _headers(access_token, device_id, language)

    def call(method: str, url: str, payload: dict[str, Any] | None = None, *, step: str) -> dict[str, Any]:
        status, data, text = request(method, url, dict(headers), payload)
        if status < 200 or status >= 300:
            raise RuntimeError(f"{step}失败 HTTP {status}: {_response_error(status, data, text)}")
        body = _unwrap(data)
        if body.get("success") is False or body.get("error"):
            raise RuntimeError(f"{step}失败: {_response_error(status, data, text)}")
        return body

    pending_data = _pending_valid(pending)
    info = call("GET", MFA_INFO_URL, None, step="读取 2FA 状态")
    mfa_enabled = bool(info.get("mfa_enabled"))
    factor_id = _factor_id(info)
    if mfa_enabled:
        if pending_data and pending_data.get("secret") and (
            not pending_data.get("factor_id")
            or not factor_id
            or factor_id == pending_data["factor_id"]
        ):
            emit("检测到 2FA 已启用且与待确认密钥一致，保存密钥")
            return {
                "totp_secret": pending_data["secret"],
                "totp_enabled": True,
                "mfa_enabled": True,
                "totp_pending_enrollment": None,
                "totp_factor_id": factor_id,
            }
        raise RuntimeError("账号已启用 TOTP 2FA，但本地缺少对应的 TOTP 密钥，无法重复绑定")

    if pending_data:
        secret = pending_data["secret"]
        session_id = pending_data["session_id"]
        factor_id = pending_data.get("factor_id") or factor_id
        emit("恢复待确认的 TOTP enrollment，不重新绑定")
    else:
        emit("正在向 OpenAI 申请 TOTP 2FA enrollment...")
        enrolled = call("POST", MFA_ENROLL_URL, {"factor_type": "totp"}, step="注册 TOTP")
        secret = str(enrolled.get("secret") or "").strip()
        session_id = str(enrolled.get("session_id") or "").strip()
        factor = enrolled.get("factor") if isinstance(enrolled.get("factor"), dict) else {}
        factor_id = str(factor.get("id") or enrolled.get("factor_id") or "").strip()
        if not secret or not session_id:
            raise TotpSetupError("TOTP enrollment 响应缺少 secret 或 session_id")
        pending_data = {
            "secret": secret,
            "session_id": session_id,
            "factor_id": factor_id,
        }
        emit("TOTP 密钥已生成，正在激活")

    code = totp_code(secret)
    activation_confirmed = False
    try:
        activated = call(
            "POST",
            MFA_ACTIVATE_URL,
            {"code": code, "factor_type": "totp", "session_id": session_id},
            step="激活 TOTP",
        )
        activation_confirmed = activated.get("success") is not False
    except Exception as exc:
        # The activation response may be lost after the server accepted it.
        # Confirm by looking up the exact factor id before declaring failure.
        try:
            info_after = call("GET", MFA_INFO_URL, None, step="确认 2FA 状态")
            confirmed_id = _factor_id(info_after)
            if bool(info_after.get("mfa_enabled")) and (
                not factor_id or not confirmed_id or confirmed_id == factor_id
            ):
                emit("激活响应异常，但服务端已确认启用 2FA")
                activation_confirmed = True
            else:
                raise TotpSetupError(
                    f"激活 TOTP 未确认: {str(exc)[:200]}",
                    pending=pending_data,
                ) from exc
        except TotpSetupError:
            raise
        except Exception:
            raise TotpSetupError(
                f"激活 TOTP 未确认: {str(exc)[:200]}",
                pending=pending_data,
            ) from exc

    if not activation_confirmed:
        raise TotpSetupError("激活 TOTP 返回失败", pending=pending_data)

    try:
        info_after = call("GET", MFA_INFO_URL, None, step="复核 2FA 状态")
        if not info_after.get("mfa_enabled"):
            emit("提示: 激活接口已确认成功，但 mfa_info 暂未显示启用")
    except TotpSetupError:
        raise
    except Exception as exc:
        emit(f"提示: 2FA 激活确认读取失败（已按成功保存）: {str(exc)[:120]}")

    emit("2FA/TOTP 开启成功")
    return {
        "totp_secret": secret,
        "totp_enabled": True,
        "mfa_enabled": True,
        "totp_pending_enrollment": None,
        "totp_factor_id": factor_id,
    }
