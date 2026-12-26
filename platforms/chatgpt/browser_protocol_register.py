"""ChatGPT registration through in-page Fetch inside one Camoufox context.

The state machine remains protocol-oriented, but every API request is emitted
by the browser page.  Cross-origin authorization and callback transitions stay
as document navigations so browser cookie, CORS, and redirect rules remain in
force.
"""
from __future__ import annotations

import json
import random
import time
import uuid
from datetime import datetime, timedelta
from typing import Callable
from urllib.parse import urljoin

from .constants import (
    CHATGPT_APP,
    OPENAI_API_ENDPOINTS,
    OPENAI_AUTH,
)


FIRST_NAMES = (
    "James", "John", "Robert", "Michael", "David", "William", "Richard",
    "Joseph", "Thomas", "Daniel", "Matthew", "Anthony", "Mary", "Linda",
    "Jennifer", "Sarah", "Jessica", "Elizabeth",
)
LAST_NAMES = (
    "Smith", "Johnson", "Williams", "Brown", "Jones", "Garcia", "Miller",
    "Davis", "Wilson", "Anderson", "Taylor", "Thomas", "Moore", "Martin",
    "Lee", "White",
)


def _random_profile() -> tuple[str, str]:
    name = f"{random.choice(FIRST_NAMES)} {random.choice(LAST_NAMES)}"
    today = datetime.now().date()
    age = random.randint(24, 45)
    # 用真实随机生日而不是固定 age*365，避免同一天注册的账号生日完全一致。
    birth = today - timedelta(days=age * 365 + random.randint(0, 364))
    return name, birth.strftime("%Y-%m-%d")


def _check_cancelled(cancel_check: Callable[[], bool] | None) -> None:
    if callable(cancel_check) and cancel_check():
        raise RuntimeError("任务已取消")


def _response_error(result: dict) -> str:
    data = result.get("data") if isinstance(result.get("data"), dict) else {}
    error = data.get("error") if isinstance(data, dict) else None
    if isinstance(error, dict):
        code = str(error.get("code") or "").strip()
        message = str(error.get("message") or "").strip()
        if code and message and code not in message:
            return f"{code}: {message}"
        if message or code:
            return message or code
    if isinstance(error, str) and error:
        return error
    text = str(result.get("text") or "").strip()
    return text[:300] or f"HTTP {int(result.get('status') or 0)}"


def _require_success(result: dict, label: str) -> dict:
    data = result.get("data") if isinstance(result.get("data"), dict) else {}
    if not result.get("ok") or int(result.get("status") or 0) >= 400 or data.get("error"):
        raise RuntimeError(f"{label}: {_response_error(result)}")
    return data


_SENTINEL_SDK_PREDICATE = """
() => {
  const root = window.wrappedJSObject || window;
  const sdk = root.SentinelSDK || window.SentinelSDK;
  return Boolean(
    sdk
    && typeof sdk.token === 'function'
    && (
      (typeof sdk.sessionObserverToken === 'function')
      || (typeof sdk.init === 'function')
    )
  );
}
"""


def _wait_for_public_sentinel_sdk(page, log, timeout: float = 20) -> None:
    """等待页面自己加载的官方 Sentinel SDK 就绪。

    页面通过 nonce 脚本在 auth 域上下文中初始化 SDK，所以全局变量挂在
    Firefox 的 sandbox 扩展对象上，必须经 ``window.wrappedJSObject`` 访问，
    不能用 ``add_script_tag`` 注入（CSP strict-dynamic 会拦掉，且会与页面
    自己的 SDK 实例竞争）。
    """
    if not hasattr(page, "wait_for_function"):
        return
    try:
        page.wait_for_function(
            _SENTINEL_SDK_PREDICATE,
            timeout=max(int(timeout * 1000), 1000),
        )
        return
    except Exception:
        pass

    log("Browser Protocol 页面未发现 Sentinel SDK，等待官方脚本初始化...")
    try:
        page.wait_for_function(
            _SENTINEL_SDK_PREDICATE,
            timeout=max(int(timeout * 1000), 1000),
        )
    except Exception as exc:
        raise RuntimeError(f"Browser Protocol Sentinel SDK 初始化失败: {exc}") from exc


def _browser_sentinel_headers(page, flow: str, log) -> dict[str, str]:
    _wait_for_public_sentinel_sdk(page, log)
    result = None
    token = None
    missing: list[str] = []
    for attempt in range(1, 4):
        result = page.evaluate(
            """
            async (flow) => {
              const root = window.wrappedJSObject || window;
              const sdk = root.SentinelSDK || window.SentinelSDK;
              const parse = (value) => {
                if (value === null || value === undefined || value === '') return null;
                if (typeof value !== 'string') return value;
                try { return JSON.parse(value); } catch { return value; }
              };
              if (!sdk || typeof sdk.token !== 'function') {
                return { token: null, so: null, sdkMissing: true };
              }
              const withTimeout = (promise, ms, label) => Promise.race([
                promise,
                new Promise((_, reject) => setTimeout(() => reject(new Error(`${label} timeout`)), ms)),
              ]);
              let token = null;
              try {
                token = parse(await withTimeout(Promise.resolve(sdk.token(flow)), 25000, 'sentinel token'));
              } catch (error) {
                return { token: null, so: null, timeout: String(error && error.message || error) };
              }
              let so = null;
              if (typeof sdk.sessionObserverToken === 'function') {
                try {
                  const rawSo = await withTimeout(Promise.resolve(sdk.sessionObserverToken(flow)), 12000, 'session observer');
                  so = parse(rawSo);
                } catch {}
              }
              return { token, so };
            }
            """,
            flow,
        )
        if isinstance(result, dict) and result.get("sdkMissing"):
            if attempt < 3:
                _wait_for_public_sentinel_sdk(page, log, timeout=10)
                continue
        if isinstance(result, dict) and result.get("timeout"):
            if attempt < 3:
                log(f"Browser Protocol Sentinel token 超时，重试 ({attempt}/3): {result.get('timeout')}")
                continue
        token = result.get("token") if isinstance(result, dict) else None
        if isinstance(token, dict):
            missing = [key for key in ("p", "c", "id", "flow") if not str(token.get(key) or "")]
            if not missing:
                break
        else:
            missing = ["token"]
        if attempt < 3:
            log(
                f"Browser Protocol Sentinel token 不完整，重新生成 "
                f"({attempt}/3): {', '.join(missing)}"
            )
            time.sleep(1)
    if not isinstance(token, dict):
        raise RuntimeError("Browser Protocol Sentinel SDK 未返回 token 对象")
    if missing:
        raise RuntimeError("Browser Protocol Sentinel token 缺少字段: " + ", ".join(missing))

    headers = {
        "openai-sentinel-token": json.dumps(token, separators=(",", ":")),
    }
    # sessionObserverToken 有时返回包装对象 {"so": {...}}，有时直接返回
    # {"so": str, "c": ..., "id": ..., "flow": ...}；两种都按原样透传，
    # 让服务端校验它自己的签名结构。
    so = result.get("so") if isinstance(result, dict) else None
    if isinstance(so, dict) and so:
        if isinstance(so.get("so"), dict) and so.get("so"):
            headers["openai-sentinel-so-token"] = json.dumps(
                so["so"], separators=(",", ":")
            )
        else:
            headers["openai-sentinel-so-token"] = json.dumps(
                so, separators=(",", ":")
            )
    elif isinstance(so, str) and so:
        headers["openai-sentinel-so-token"] = so
    return headers


def _auth_json_fetch(
    page,
    url: str,
    *,
    method: str,
    payload: dict,
    headers: dict[str, str] | None = None,
    timeout_ms: int = 45_000,
) -> dict:
    from .browser_register import _browser_fetch

    request_headers = {
        "accept": "application/json",
        "content-type": "application/json",
        **dict(headers or {}),
    }
    return _browser_fetch(
        page,
        url,
        method=method,
        headers=request_headers,
        body=json.dumps(payload, separators=(",", ":")),
        redirect="follow",
        timeout_ms=timeout_ms,
    )


def _navigate(page, target: str, log) -> str:
    from .browser_register import _goto_with_retry

    url = urljoin(OPENAI_AUTH, str(target or "").strip())
    if not url:
        raise RuntimeError("Browser Protocol 缺少导航地址")
    _goto_with_retry(
        page,
        url,
        wait_until="domcontentloaded",
        timeout=45_000,
        log=log,
    )
    return str(getattr(page, "url", "") or url)


def _current_auth_page(page) -> str:
    """取当前 auth 会话的 page token（?auth_page=...）。

    OpenAI auth 用这个 token 把密码页/OTP 页绑定到同一个 sign-in session；
    丢掉它直接访问裸 URL 会得到 "Your session has ended"。
    """
    from urllib.parse import parse_qs, urlparse

    try:
        parsed = urlparse(str(getattr(page, "url", "") or ""))
        values = parse_qs(parsed.query)
        token = str((values.get("auth_page") or [""])[0] or "").strip()
        return token
    except Exception:
        return ""


def _auth_scoped_url(page, path: str) -> str:
    """把 auth 路径拼成带当前 auth_page token 的 URL。"""
    from urllib.parse import urlencode

    target = urljoin(OPENAI_AUTH, str(path or "").strip())
    token = _current_auth_page(page)
    if not token or "auth_page=" in target:
        return target
    sep = "&" if "?" in target else "?"
    return f"{target}{sep}{urlencode({'auth_page': token})}"


_AUTH_SESSION_COOKIES = {
    "__Secure-next-auth.session-token",
    "next-auth.session-token",
    "__Secure-authjs.session-token",
    "login_session",
    "oai-client-auth-session",
}


def _settle_session_cookies(page, log, timeout: float = 5.0) -> None:
    """等 ChatGPT 域会话 Cookie 落盘，避免下一步 session 请求抢跑拿到空 token。"""
    context = getattr(page, "context", None)
    cookies_fn = getattr(context, "cookies", None)
    if not callable(cookies_fn):
        return
    deadline = time.time() + max(float(timeout or 0), 0.5)
    while time.time() < deadline:
        try:
            names = {str(item.get("name") or "") for item in cookies_fn()}
        except Exception:
            return
        if names & _AUTH_SESSION_COOKIES:
            return
        time.sleep(0.25)
    log("Browser Protocol: 会话 Cookie 尚未出现，继续后续 session 获取")


def browser_protocol_registration_flow(
    page,
    email: str,
    password: str,
    otp_callback: Callable[[], str] | None,
    log,
    *,
    existing_account_callback: Callable[..., None] | None = None,
    cancel_check: Callable[[], bool] | None = None,
) -> dict:
    """Run the browser-backed API state machine in a single browser context."""
    from .browser_register import (
        _derive_registration_state_from_page,
        _handle_post_signup_onboarding,
        _is_registration_complete,
        _seed_browser_device_id,
        _start_browser_signup_via_authorize,
    )

    if not email:
        raise RuntimeError("Browser Protocol 缺少邮箱")
    if not password:
        raise RuntimeError("Browser Protocol 缺少注册密码")
    if not callable(otp_callback):
        raise RuntimeError("Browser Protocol 缺少邮箱验证码回调")

    device_id = str(uuid.uuid4())
    _seed_browser_device_id(page, device_id)
    _check_cancelled(cancel_check)
    log("Browser Protocol: 使用页面内 Fetch 初始化授权会话")
    _start_browser_signup_via_authorize(page, email, device_id, log)

    _check_cancelled(cancel_check)
    # 保持 auth_page token：浏览器模式也是从 OTP 页点 "Continue with password"
    # 带 auth_page 进入密码页；裸 URL 会触发 "Your session has ended"。
    password_path = "/create-account/password"
    password_url = _auth_scoped_url(page, password_path)
    log("Browser Protocol: 打开密码注册 Origin")
    _navigate(page, password_url, log)
    if "auth.openai.com" not in str(getattr(page, "url", "") or "").lower():
        raise RuntimeError("Browser Protocol 未进入 OpenAI Auth Origin")
    # 到达后 SDK 才能初始化（auth 页的 nonce 脚本加载需要时间），
    # 这里显式等一次，避免后续 token 生成拿到 undefined。
    _wait_for_public_sentinel_sdk(page, log, timeout=15)

    log("Browser Protocol: 页面内 Fetch 提交注册密码")
    password_headers = _browser_sentinel_headers(page, "username_password_create", log)
    password_result = _auth_json_fetch(
        page,
        OPENAI_API_ENDPOINTS["register"],
        method="POST",
        payload={"username": email, "password": password},
        headers=password_headers,
    )
    if not password_result.get("ok"):
        error_text = _response_error(password_result)
        lowered = error_text.lower()
        if callable(existing_account_callback) and any(
            marker in lowered for marker in ("already", "exists", "login", "user_exists")
        ):
            existing_account_callback(error_text)
        raise RuntimeError(f"Browser Protocol 设置密码失败: {error_text}")
    password_data = _require_success(password_result, "Browser Protocol 设置密码失败")
    password_continue = str(password_data.get("continue_url") or "").strip()
    if not password_continue:
        raise RuntimeError("Browser Protocol 设置密码成功但缺少 OTP 跳转地址")

    _check_cancelled(cancel_check)
    log("Browser Protocol: 跟随 OTP 发送导航")
    _navigate(page, password_continue, log)
    log("Browser Protocol: 等待邮箱验证码")
    code = str(otp_callback() or "").strip()
    if not code:
        raise RuntimeError("Browser Protocol 未收到邮箱验证码")

    _check_cancelled(cancel_check)
    log("Browser Protocol: 页面内 Fetch 校验邮箱验证码")
    _wait_for_public_sentinel_sdk(page, log, timeout=15)
    otp_headers = _browser_sentinel_headers(page, "email_otp_validate", log)
    otp_result = _auth_json_fetch(
        page,
        OPENAI_API_ENDPOINTS["validate_otp"],
        method="POST",
        payload={"code": code},
        headers=otp_headers,
    )
    otp_data = _require_success(otp_result, "Browser Protocol OTP 校验失败")
    otp_continue = str(otp_data.get("continue_url") or "/about-you").strip()
    _navigate(page, otp_continue, log)

    name, birthdate = _random_profile()
    created_data: dict | None = None
    last_error = ""
    for attempt in range(1, 4):
        _check_cancelled(cancel_check)
        log(f"Browser Protocol: 页面内 Fetch 创建账号资料 ({attempt}/3)")
        _wait_for_public_sentinel_sdk(page, log, timeout=15)
        create_headers = _browser_sentinel_headers(page, "oauth_create_account", log)
        create_result = _auth_json_fetch(
            page,
            OPENAI_API_ENDPOINTS["create_account"],
            method="POST",
            payload={"name": name, "birthdate": birthdate},
            headers=create_headers,
        )
        if create_result.get("ok") and not (
            isinstance(create_result.get("data"), dict)
            and create_result["data"].get("error")
        ):
            created_data = create_result.get("data") or {}
            break
        last_error = _response_error(create_result)
        if "registration_disallowed" not in last_error or attempt >= 3:
            break
        time.sleep(2)
    if created_data is None:
        raise RuntimeError(f"Browser Protocol 创建账号资料失败: {last_error}")

    callback_url = str(created_data.get("continue_url") or "").strip()
    if not callback_url:
        raise RuntimeError("Browser Protocol 创建账号成功但缺少 OAuth callback")
    _check_cancelled(cancel_check)
    log("Browser Protocol: 跟随 OAuth callback")
    _navigate(page, callback_url, log)

    deadline = time.time() + 30
    while time.time() < deadline:
        current_url = str(getattr(page, "url", "") or "")
        state = _derive_registration_state_from_page(page)
        if _is_registration_complete(state):
            _handle_post_signup_onboarding(page, log)
            _settle_session_cookies(page, log)
            state["registration_auth_mode"] = "password"
            state["browser_protocol"] = True
            return state
        if "chatgpt.com" in current_url.lower():
            state.update(
                {
                    "page_type": state.get("page_type") or "chatgpt_home",
                    "current_url": current_url,
                    "registration_auth_mode": "password",
                    "browser_protocol": True,
                }
            )
            _handle_post_signup_onboarding(page, log)
            _settle_session_cookies(page, log)
            return state
        time.sleep(0.25)
    raise RuntimeError(f"Browser Protocol OAuth callback 后未进入 ChatGPT: {getattr(page, 'url', '')}")
