"""ChatGPT existing-account protocol login.

Uses the same curl_cffi + Camoufox Sentinel runtime as protocol registration,
but walks the existing-account login chain:
  authorize -> email continue (screen_hint=login) -> password verify
  -> TOTP MFA verify -> OAuth callback -> /api/auth/session

Password + TOTP is attempted first; the mailbox OTP branch is only used when
the server actually returns an email-verification step.
"""
from __future__ import annotations

import base64
import hashlib
import json
import re
import secrets
import time
import uuid
from urllib.parse import parse_qs, quote, urlencode, urljoin, urlparse

from core.totp import normalize_secret, totp_code
from .constants import CHATGPT_APP, OPENAI_AUTH
from .mfa import TotpSetupError, setup_totp
from .protocol_register import ChatGPTProtocolRegister, _random_profile, _response_error, _response_json


def _step(data: dict | None) -> tuple[str, str]:
    payload = data if isinstance(data, dict) else {}
    page = payload.get("page") if isinstance(payload.get("page"), dict) else {}
    inner = page.get("payload") if isinstance(page.get("payload"), dict) else {}
    page_type = str(page.get("type") or payload.get("type") or "").strip().lower().replace("-", "_")
    url = ""
    for source in (payload, page, inner):
        if not isinstance(source, dict):
            continue
        for key in ("continue_url", "external_url", "redirect_url", "url"):
            value = source.get(key)
            if value:
                url = str(value).strip()
                break
        if url:
            break
    if url:
        url = urljoin(OPENAI_AUTH + "/", url)
    return page_type, url


def _login_methods(data: dict | None) -> set[str]:
    payload = data if isinstance(data, dict) else {}
    page = payload.get("page") if isinstance(payload.get("page"), dict) else {}
    inner = page.get("payload") if isinstance(page.get("payload"), dict) else {}
    methods = inner.get("login_methods")
    result: set[str] = set()
    if isinstance(methods, list):
        for item in methods:
            if isinstance(item, dict):
                value = str(item.get("type") or "").strip().lower()
            else:
                value = str(item or "").strip().lower()
            if value:
                result.add(value)
    return result


def _mfa_factor_id(page_type: str, url: str, payload: dict | None = None) -> str:
    match = re.search(r"/mfa[-_]challenge/([^/?#]+)", str(url or ""), flags=re.I)
    if match:
        return match.group(1)
    data = payload if isinstance(payload, dict) else {}
    sources: list[dict] = [data]
    page = data.get("page") if isinstance(data.get("page"), dict) else {}
    sources.append(page)
    inner = page.get("payload") if isinstance(page.get("payload"), dict) else {}
    sources.append(inner)
    for source in sources:
        factor = source.get("factor_id") or source.get("factorId")
        if not factor and str(source.get("type") or "").lower() in {"mfa", "mfa_challenge", "totp"}:
            factor = source.get("id")
        if factor:
            return str(factor).strip()
    return ""


def _ensure_login_authorize_context(authorize_url: str, device_id: str) -> str:
    """Ask Auth for the password-capable login methods UI."""
    try:
        parsed = urlparse(str(authorize_url or ""))
        if parsed.hostname != "auth.openai.com":
            return authorize_url
        params = parse_qs(parsed.query, keep_blank_values=True)
        required = {
            "ext-oai-did": str(device_id or ""),
            "screen_hint": "login_or_signup",
            "ui_locales": "en-US",
            "ccaps": "login_methods chatgpt_login_finalizer_v1",
            "auth_return_target_category": "chatgpt_home",
        }
        changed = False
        for key, value in required.items():
            if value and key not in params:
                params[key] = [value]
                changed = True
        if not changed:
            return authorize_url
        return parsed._replace(query=urlencode(params, doseq=True)).geturl()
    except Exception:
        return authorize_url


class ChatGPTProtocolLogin(ChatGPTProtocolRegister):
    """Reuse protocol registration transport/sentinel for existing-account login."""

    def _auth_post(
        self,
        path: str,
        body: dict | None,
        referer: str,
        flow: str = "",
    ) -> dict:
        self._sync_device_id()
        headers = self._common_headers(referer)
        if flow:
            headers.update(self.sentinel.build_headers(self.device_id, flow))
        response = self.session.post(
            f"{OPENAI_AUTH}{path}",
            json=body,
            headers=headers,
            allow_redirects=False,
        )
        payload = _response_json(response)
        status = int(getattr(response, "status_code", 0) or 0)
        if status >= 400 or payload.get("error") or payload.get("success") is False:
            raise RuntimeError(f"登录接口 {path} 失败: {_response_error(response, payload)}")
        return payload

    def _bootstrap_login_session(self, email: str) -> str:
        """Create an auth-page session without pre-submitting login_hint.

        Sending login_hint in NextAuth signin made the server choose email OTP
        directly.  Entering the auth page first and submitting the email through
        authorize/continue lets password accounts receive /log-in/password.
        """
        from platforms.chatgpt.browser_register import (
            _browser_fetch,
            _get_browser_csrf_token,
            _goto_with_retry,
        )

        runtime = self._browser_runtime()
        page = runtime._page
        csrf_token = ""
        # Load only the lightweight JSON CSRF endpoint instead of the full
        # chatgpt.com SPA; same-origin fetches below supply cookies.
        runtime._strict_asset_blocking = True
        for attempt in range(1, 4):
            try:
                _goto_with_retry(
                    page,
                    f"{CHATGPT_APP}/api/auth/csrf",
                    wait_until="domcontentloaded",
                    timeout=30000,
                    log=self.log,
                )
            except Exception as exc:
                self.log(f"登录 CSRF 页访问失败 ({attempt}/3): {str(exc)[:120]}")
            csrf_token = runtime._read_csrf_from_page(timeout=12.0) or _get_browser_csrf_token(page)
            if csrf_token:
                break
            if attempt < 3:
                time.sleep(1.0 * attempt)
        if not csrf_token:
            raise RuntimeError("登录初始化失败: 未获取到 CSRF token")
        query = urlencode(
            {
                "prompt": "login",
                "ext-oai-did": self.device_id,
                "auth_session_logging_id": str(uuid.uuid4()),
                "screen_hint": "login_or_signup",
            }
        )
        response = _browser_fetch(
            page,
            f"{CHATGPT_APP}/api/auth/signin/openai?{query}",
            method="POST",
            headers={
                "accept": "application/json",
                "referer": f"{CHATGPT_APP}/",
                "origin": CHATGPT_APP,
                "content-type": "application/x-www-form-urlencoded",
                "sec-fetch-site": "same-origin",
            },
            body=urlencode(
                {
                    "callbackUrl": f"{CHATGPT_APP}/",
                    "csrfToken": csrf_token,
                    "json": "true",
                }
            ),
            redirect="follow",
        )
        data = response.get("data") if isinstance(response.get("data"), dict) else {}
        authorize_url = str(data.get("url") or "").strip()
        if not response.get("ok") or not authorize_url:
            raise RuntimeError(
                f"登录初始化失败: {str(response.get('text') or '')[:200] or '未返回授权地址'}"
            )
        authorize_url = _ensure_login_authorize_context(authorize_url, self.device_id)
        runtime._strict_asset_blocking = False
        final_url = runtime._authorize_signup(authorize_url)
        runtime.export_cookies()
        self._sync_device_id()
        self._auth_page_url = final_url
        return final_url

    def _send_email_otp(self, email: str) -> None:
        referer = f"{OPENAI_AUTH}/email-verification"
        for path, body in (
            ("/api/accounts/email-otp/send", None),
            ("/api/accounts/email-otp/resend", None),
            ("/api/accounts/passwordless/send-otp", {}),
        ):
            headers = self._common_headers(referer)
            response = self.session.post(
                f"{OPENAI_AUTH}{path}",
                json=body,
                headers=headers,
                allow_redirects=False,
            )
            if int(getattr(response, "status_code", 0) or 0) in {200, 201, 204}:
                self.log("邮箱验证码已发送")
                return
        raise RuntimeError("无法触发邮箱验证码发送")

    def _open_password_page(self, auth_url: str, password_url: str) -> None:
        """Load /log-in/password in the Sentinel browser context before verify."""
        runtime = self._browser_runtime()
        page = runtime._page
        runtime.sync_cookies_from_session()
        page.goto(password_url, wait_until="domcontentloaded", timeout=30000)
        runtime.export_cookies()
        self._sync_device_id()
        self._auth_page_url = str(getattr(page, "url", "") or password_url)

    def _open_sentinel_page(self, target_url: str) -> None:
        from .browser_register import _goto_with_retry

        url = urljoin(OPENAI_AUTH + "/", str(target_url or "").strip())
        runtime = self._browser_runtime()
        runtime.sync_cookies_from_session()
        _goto_with_retry(
            runtime._page,
            url,
            wait_until="domcontentloaded",
            timeout=30000,
            attempts=1,
            log=self.log,
        )

    def _complete_callback(self, continue_url: str) -> None:
        runtime = self._browser_runtime()
        url = str(continue_url or "").strip()
        if not url:
            raise RuntimeError("登录未返回可继续的 OAuth 回调地址")
        runtime.complete_oauth_callback(url)
        self._sync_device_id()

    def login_existing(
        self,
        *,
        email: str,
        password: str = "",
        totp_secret: str = "",
        totp_pending: dict | None = None,
        enable_2fa: bool = False,
        otp_callback=None,
        close_sentinel: bool = True,
        on_credentials=None,
    ) -> dict:
        email = str(email or "").strip()
        password = str(password or "")
        secret = normalize_secret(totp_secret)
        self.log(f"开始协议登录: {email}")
        self._check_cancelled()
        try:
            final_url = self._bootstrap_login_session(email)
            page_type = ""
            current_url = final_url
            auth_mode = ""
            data: dict = {"continue_url": final_url}
            password_used = False
            password_attempted = False
            password_error = ""
            otp_used = False
            mfa_used = False
            visited: set[str] = set()

            for _ in range(10):
                self._check_cancelled()
                page_type, next_url = _step(data)
                if next_url:
                    current_url = next_url
                signature = f"{page_type}|{current_url}"
                if signature in visited:
                    raise RuntimeError(f"登录状态重复: page={page_type or '-'} url={current_url[:120]}")
                visited.add(signature)
                parsed = urlparse(current_url)
                host = str(parsed.hostname or "").lower()
                path = parsed.path.rstrip("/") or "/"
                if "auth_page=" in current_url:
                    self._auth_page_url = current_url
                kind = page_type
                if host == "chatgpt.com":
                    kind = "complete"
                elif path.startswith("/mfa-challenge/"):
                    kind = "mfa_challenge"
                elif path == "/log-in/password":
                    kind = "login_password"
                elif path == "/log-in":
                    kind = "login"
                elif path == "/email-verification":
                    kind = "email_otp_verification"
                elif path.startswith("/about-you"):
                    kind = "about_you"
                elif path == "/add-phone":
                    kind = "add_phone"
                elif path in {"/authorize/continue", "/workspace", "/consent", "/choose-an-account"} or path.startswith(
                    ("/workspace/", "/consent/", "/sign-in-with-chatgpt/")
                ):
                    kind = "external_url"
                elif not page_type and path == "/":
                    kind = "login"

                if kind in {"complete", "external_url", "callback", "oauth_callback"}:
                    if host == "chatgpt.com" or "api/auth/callback" in path:
                        self._complete_callback(current_url)
                    else:
                        self._complete_callback(current_url)
                    break

                if kind in {"login", ""}:
                    self.log("提交登录邮箱，请求密码登录步骤")
                    data = self._auth_post(
                        "/api/accounts/authorize/continue",
                        {"username": {"value": email, "kind": "email"}, "screen_hint": "login"},
                        f"{OPENAI_AUTH}/log-in",
                        "authorize_continue",
                    )
                    continue

                if kind == "login_password":
                    if not password:
                        self.log("账号没有可用密码，改用邮箱验证码登录")
                        data = self._auth_post(
                            "/api/accounts/passwordless/send-otp",
                            {},
                            f"{OPENAI_AUTH}/log-in/password",
                            "authorize_continue",
                        )
                        if not _step(data)[0] and not _step(data)[1]:
                            data = {
                                "page": {"type": "email_otp_verification"},
                                "continue_url": f"{OPENAI_AUTH}/email-verification",
                            }
                        continue
                    if password_attempted:
                        raise RuntimeError("密码验证后仍返回密码页")
                    self.log("提交账号密码...")
                    data = self._auth_post(
                        "/api/accounts/password/verify",
                        {"password": password},
                        f"{OPENAI_AUTH}/log-in/password",
                        "password_verify",
                    )
                    password_used = True
                    password_attempted = True
                    auth_mode = "password"
                    self.log("密码验证通过")
                    continue

                if kind in {"mfa_challenge", "mfa", "mfa_verification"}:
                    if not secret:
                        raise RuntimeError("账号已开启 2FA/MFA，但本地缺少 TOTP 密钥")
                    factor_id = _mfa_factor_id(page_type, current_url, data)
                    if not factor_id:
                        raise RuntimeError("检测到 2FA 验证但缺少 factor_id")
                    self.log(f"提交 TOTP 验证码（factor_id={factor_id[:8]}...）")
                    data = self._auth_post(
                        "/api/accounts/mfa/verify",
                        {
                            "code": totp_code(secret),
                            "type": "totp",
                            "id": factor_id,
                        },
                        current_url,
                    )
                    mfa_used = True
                    auth_mode = f"{auth_mode}_totp" if auth_mode else "totp"
                    self.log("2FA/TOTP 验证通过")
                    continue

                if kind in {"email_otp_verification", "passwordless_login", "email_otp"}:
                    # Try password verification first even when the initial
                    # login_methods list only advertises OTP: 2FA-enabled
                    # accounts can still use password + TOTP without an email
                    # verification code.
                    if password and not password_attempted and not otp_used:
                        token = ""
                        try:
                            token = str(
                                (parse_qs(urlparse(current_url).query).get("auth_page") or [""])[0]
                            )
                        except Exception:
                            token = ""
                        if token:
                            password_url = f"{OPENAI_AUTH}/log-in/password?auth_page={token}"
                            self.log("尝试密码登录（避免邮箱验证码）")
                            self._open_password_page(current_url, password_url)
                            password_attempted = True
                            try:
                                data = self._auth_post(
                                    "/api/accounts/password/verify",
                                    {"password": password},
                                    password_url,
                                    "password_verify",
                                )
                                password_used = True
                                auth_mode = "password"
                                self.log("密码验证通过")
                                continue
                            except Exception as exc:
                                password_error = str(exc)
                                if "password_reset_required" in password_error:
                                    self.log("OpenAI 要求重置密码，回退到邮箱验证码登录")
                                else:
                                    self.log(f"密码验证未通过，回退到邮箱验证码登录: {password_error[:180]}")
                        else:
                            self.log("验证码页面缺少 auth_page，保持邮箱验证码登录")
                    if not callable(otp_callback):
                        detail = f"；密码验证结果: {password_error[:180]}" if password_error else ""
                        raise RuntimeError(f"登录需要邮箱验证码，但当前账号未绑定可收码邮箱{detail}")
                    if not otp_used:
                        self._send_email_otp(email)
                        self.log("等待登录邮箱验证码...")
                        code = str(otp_callback() or "").strip()
                        if not code:
                            raise RuntimeError("未获取到登录邮箱验证码")
                        data = self._auth_post(
                            "/api/accounts/email-otp/validate",
                            {"code": code},
                            f"{OPENAI_AUTH}/email-verification",
                            "email_otp_validate",
                        )
                        otp_used = True
                        auth_mode = f"{auth_mode}_email_otp" if auth_mode else "email_otp"
                        self.log("登录邮箱验证码校验通过")
                        continue
                    raise RuntimeError("邮箱验证码验证后仍返回验证码页面")

                if kind == "about_you":
                    self.log("登录验证进入 about-you 资料页，正在完成账号资料创建...")
                    headers = {
                        "referer": self._auth_page_url or f"{OPENAI_AUTH}/email-verification",
                        "user-agent": self.user_agent,
                    }
                    about_response = self.session.get(
                        current_url,
                        headers=headers,
                        allow_redirects=True,
                    )
                    if int(getattr(about_response, "status_code", 0) or 0) >= 400:
                        raise RuntimeError(
                            f"ChatGPT 资料页访问失败: {_response_error(about_response)}"
                        )
                    about_final_url = self._remember_auth_url(about_response, current_url)
                    name, birthdate = _random_profile()
                    created = self._create_account(
                        name,
                        birthdate,
                        about_final_url,
                        refresh_url=current_url,
                        refresh_referer=headers["referer"],
                    )
                    self.log("ChatGPT 账号资料创建成功")
                    continue_url = str(created.get("continue_url") or "").strip()
                    if not continue_url:
                        raise RuntimeError("创建账号资料成功但未返回 OAuth callback 地址")
                    data = {
                        "page": {"type": "external_url"},
                        "continue_url": urljoin(OPENAI_AUTH, continue_url),
                    }
                    continue

                if kind == "add_phone":
                    raise RuntimeError("登录需要手机号验证，当前协议登录流程不支持")

                raise RuntimeError(f"登录进入未支持状态: page={page_type or '-'} path={path}")

            result = self._session_result(email, password, self._browser_runtime())
            result["registration_auth_mode"] = auth_mode or ("password_totp" if mfa_used else "password" if password_used else "email_otp")
            self.log("协议登录成功并获取新的 session")
            if callable(on_credentials):
                try:
                    on_credentials({**result})
                except Exception as exc:
                    self.log(f"登录凭证检查点保存失败: {str(exc)[:160]}")
            if secret:
                result["totp_enabled"] = True
                result["mfa_enabled"] = True
                result["totp_setup_status"] = "already_enabled"
                result["totp_setup_error"] = ""
            elif enable_2fa:
                self.log("登录成功，正在开启 TOTP 2FA...")
                try:
                    totp_result = setup_totp(
                        self._totp_request(str(result.get("access_token") or "")),
                        access_token=str(result.get("access_token") or ""),
                        device_id=self.device_id,
                        log=self.log,
                        pending=totp_pending,
                    )
                    result["totp_secret"] = totp_result.get("totp_secret", "")
                    result["totp_enabled"] = True
                    result["mfa_enabled"] = True
                    result["totp_setup_status"] = "succeeded"
                    result["totp_setup_error"] = ""
                except TotpSetupError as exc:
                    pending = exc.pending or {}
                    result["totp_pending_enrollment"] = (
                        json.dumps(pending, separators=(",", ":")) if pending else ""
                    )
                    result["totp_enabled"] = False
                    result["mfa_enabled"] = False
                    result["totp_setup_status"] = "failed"
                    result["totp_setup_error"] = str(exc)[:500]
                    self.log(f"登录成功，但开启 2FA 失败: {str(exc)[:200]}")
                except Exception as exc:
                    result["totp_enabled"] = False
                    result["mfa_enabled"] = False
                    result["totp_setup_status"] = "failed"
                    result["totp_setup_error"] = str(exc)[:500]
                    self.log(f"登录成功，但开启 2FA 失败: {str(exc)[:200]}")
            return result
        finally:
            if close_sentinel:
                try:
                    self.sentinel.close()
                except Exception:
                    pass

    def reset_password_existing(
        self,
        *,
        email: str,
        new_password: str,
        totp_secret: str = "",
        otp_callback=None,
    ) -> dict:
        """Reset an existing account password via email OTP + TOTP."""
        email = str(email or "").strip()
        password = str(new_password or "").strip()
        if not email:
            raise RuntimeError("重置密码缺少邮箱")
        if len(password) < 8:
            raise RuntimeError("新密码长度不足 8 位")
        secret = normalize_secret(totp_secret)
        if not callable(otp_callback):
            raise RuntimeError("重置密码缺少可用的邮箱验证码回调")
        self.log(f"开始重置账号密码: {email}")
        self._check_cancelled()
        try:
            try:
                self.session.cookies.set(
                    "oai-did", self.device_id, domain=".openai.com", path="/"
                )
            except Exception:
                try:
                    self.session.cookies.set("oai-did", self.device_id)
                except Exception:
                    pass
            self._sync_device_id()
            bootstrap_url = self._bootstrap_login_session(email)
            data = self._auth_post(
                "/api/accounts/authorize/continue",
                {
                    "username": {"value": email, "kind": "email"},
                    "screen_hint": "login",
                },
                bootstrap_url,
                "authorize_continue",
            )
            page_type, next_url = _step(data)
            auth_url = next_url or ""
            self.log(f"重置密码授权步骤: {page_type or 'email_verification'}")
            token = ""
            for candidate in (next_url, bootstrap_url):
                try:
                    token = str(
                        (parse_qs(urlparse(candidate).query).get("auth_page") or [""])[0]
                    ).strip()
                except Exception:
                    token = ""
                if token:
                    break
            if not token:
                raise RuntimeError("重置密码初始化失败: 缺少 auth_page")
            password_url = f"{OPENAI_AUTH}/log-in/password?auth_page={token}"
            page_response = self.session.get(
                password_url,
                headers={
                    "accept": "text/html,application/xhtml+xml",
                    "referer": auth_url or f"{OPENAI_AUTH}/log-in",
                    "user-agent": self.user_agent,
                },
                allow_redirects=True,
            )
            if int(getattr(page_response, "status_code", 0) or 0) >= 400:
                raise RuntimeError(
                    f"重置密码页面访问失败: {_response_error(page_response)}"
                )
            self._remember_auth_url(page_response, password_url)
            self._sync_device_id()
            self._open_sentinel_page(password_url)
            self.log("请求重置密码邮箱验证码...")
            self._auth_post(
                "/api/accounts/password/send-otp",
                {},
                password_url,
                "authorize_continue",
            )
            self.log("等待重置密码邮箱验证码...")
            code = str(otp_callback() or "").strip()
            if not code:
                raise RuntimeError("未获取到重置密码邮箱验证码")
            validation = self._auth_post(
                "/api/accounts/email-otp/validate",
                {"code": code},
                f"{OPENAI_AUTH}/email-verification",
                "email_otp_validate",
            )
            self.log("重置密码邮箱验证码校验通过")
            verify_type, verify_url = _step(validation)
            current_url = verify_url or f"{OPENAI_AUTH}/email-verification"
            is_mfa = (
                verify_type in {"mfa_challenge", "mfa", "mfa_verification"}
                or "/mfa-challenge/" in current_url
                or (isinstance(validation, dict) and bool(validation.get("mfa")))
            )
            if is_mfa:
                if not secret:
                    raise RuntimeError("重置密码需要 TOTP 验证，但本地缺少 2FA 密钥")
                factor_id = _mfa_factor_id(verify_type, current_url, validation)
                if not factor_id:
                    raise RuntimeError("重置密码 MFA 验证缺少 factor_id")
                self.log(f"提交 TOTP 验证码（factor_id={factor_id[:8]}...）")
                validation = self._auth_post(
                    "/api/accounts/mfa/verify",
                    {"code": totp_code(secret), "type": "totp", "id": factor_id},
                    current_url,
                )
                self.log("2FA/TOTP 验证通过")
                verify_type, verify_url = _step(validation)
            if verify_type in {"external_url", "oauth_callback", "chatgpt_home", "mfa_challenge"}:
                raise RuntimeError(f"重置密码步骤异常: page={verify_type}")
            if verify_type and verify_type not in {"reset_password_new_password", ""}:
                # Some auth responses wrap the reset page without a URL; keep
                # going only for known reset-ready pages.
                self.log(f"重置密码页面类型: {verify_type}")
            reset_token = self._auth_page_token(verify_url or password_url) or token
            reset_url = (
                verify_url
                if verify_url and "/reset-password" in verify_url
                else f"{OPENAI_AUTH}/reset-password?auth_page={reset_token}"
            )
            self._open_sentinel_page(reset_url)
            self.log("正在提交新密码...")
            self._auth_post(
                "/api/accounts/password/reset",
                {"password": password},
                reset_url,
                "password_reset",
            )
            self.log("ChatGPT 账号密码重置成功")
            return {
                "ok": True,
                "email": email,
                "registration_auth_mode": "password_reset",
            }
        finally:
            try:
                self.sentinel.close()
            except Exception:
                pass


    def add_password_existing(
        self,
        *,
        email: str,
        new_password: str,
        totp_secret: str = "",
        otp_callback=None,
    ) -> dict:
        """Set an initial password for an account the server treats as passwordless."""
        email = str(email or "").strip()
        password = str(new_password or "").strip()
        if not email:
            raise RuntimeError("补设密码缺少邮箱")
        if len(password) < 8:
            raise RuntimeError("新密码长度不足 8 位")
        secret = normalize_secret(totp_secret)
        if not callable(otp_callback):
            raise RuntimeError("补设密码缺少可用的邮箱验证码回调")
        self.log(f"开始为账号补设密码: {email}")
        self._check_cancelled()
        try:
            verifier = secrets.token_urlsafe(64)
            challenge = base64.urlsafe_b64encode(
                hashlib.sha256(verifier.encode("ascii")).digest()
            ).decode("ascii").rstrip("=")
            params = {
                "client_id": "app_X8zY6vW2pQ9tR3dE7nK1jL5gH",
                "scope": "openid email profile offline_access model.request model.read organization.read organization.write",
                "response_type": "code",
                "redirect_uri": f"{CHATGPT_APP}/api/auth/callback/openai",
                "audience": "https://api.openai.com/v1",
                "device_id": self.device_id,
                "prompt": "login",
                "screen_hint": "login_or_signup",
                "reauth": "password",
                "max_age": "0",
                "login_hint": email,
                "post_login_add_password": "true",
                "ccaps": "login_methods chatgpt_login_finalizer_v1",
                "state": secrets.token_urlsafe(16),
                "code_challenge": challenge,
                "code_challenge_method": "S256",
            }
            authorize_url = f"{OPENAI_AUTH}/oauth/authorize?{urlencode(params)}"
            runtime = self._browser_runtime()
            runtime._strict_asset_blocking = False
            try:
                self.session.cookies.set(
                    "oai-did", self.device_id, domain=".openai.com", path="/"
                )
            except Exception:
                pass
            runtime.sync_cookies_from_session()
            final_url = runtime._authorize_signup(authorize_url)
            runtime.export_cookies()
            self._sync_device_id()
            token = str(
                (parse_qs(urlparse(final_url).query).get("auth_page") or [""])[0]
            ).strip()
            if not token:
                raise RuntimeError("补设密码授权页缺少 auth_page")
            verify_url = f"{OPENAI_AUTH}/email-verification?auth_page={quote(token)}"
            page_response = self.session.get(
                verify_url,
                headers={
                    "accept": "text/html,application/xhtml+xml",
                    "referer": final_url or f"{OPENAI_AUTH}/",
                    "user-agent": self.user_agent,
                },
                allow_redirects=True,
            )
            if int(getattr(page_response, "status_code", 0) or 0) >= 400:
                raise RuntimeError(
                    f"补设密码邮箱验证页访问失败: {_response_error(page_response)}"
                )
            self._remember_auth_url(page_response, verify_url)
            self._sync_device_id()
            runtime.sync_cookies_from_session()
            self._open_sentinel_page(verify_url)
            self.log("请求补设密码邮箱验证码...")
            headers = self._common_headers(verify_url)
            headers.update(self.sentinel.build_headers(self.device_id, "authorize_continue"))
            send_response = self.session.get(
                f"{OPENAI_AUTH}/api/accounts/email-otp/send",
                headers=headers,
                allow_redirects=False,
            )
            if int(getattr(send_response, "status_code", 0) or 0) not in {200, 202, 204}:
                raise RuntimeError(
                    f"补设密码验证码发送失败: {_response_error(send_response)}"
                )
            self.log("等待补设密码邮箱验证码...")
            code = str(otp_callback() or "").strip()
            if not code:
                raise RuntimeError("未获取到补设密码邮箱验证码")
            validation = self._auth_post(
                "/api/accounts/email-otp/validate",
                {"code": code},
                verify_url,
                "email_otp_validate",
            )
            self.log("补设密码邮箱验证码校验通过")
            verify_type, verify_next = _step(validation)
            current_url = verify_next or verify_url
            is_mfa = (
                verify_type in {"mfa_challenge", "mfa", "mfa_verification"}
                or "/mfa-challenge/" in current_url
                or (isinstance(validation, dict) and bool(validation.get("mfa")))
            )
            if is_mfa:
                if not secret:
                    raise RuntimeError("补设密码需要 TOTP 验证，但本地缺少 2FA 密钥")
                factor_id = _mfa_factor_id(verify_type, current_url, validation)
                if not factor_id:
                    raise RuntimeError("补设密码 MFA 验证缺少 factor_id")
                self.log(f"提交 TOTP 验证码（factor_id={factor_id[:8]}...）")
                validation = self._auth_post(
                    "/api/accounts/mfa/verify",
                    {"code": totp_code(secret), "type": "totp", "id": factor_id},
                    current_url,
                )
                self.log("2FA/TOTP 验证通过")
                verify_type, verify_next = _step(validation)
            if verify_type in {"external_url", "oauth_callback", "chatgpt_home", "mfa_challenge"}:
                raise RuntimeError(f"补设密码步骤异常: page={verify_type}")
            reset_url = f"{OPENAI_AUTH}/reset-password?auth_page={quote(token)}"
            self._open_sentinel_page(reset_url)
            self.log("正在设置新密码...")
            self._auth_post(
                "/api/accounts/password/add",
                {"password": password},
                reset_url,
                "password_reset",
            )
            self.log("ChatGPT 账号密码补设成功")
            return {
                "ok": True,
                "email": email,
                "registration_auth_mode": "password_add",
            }
        finally:
            try:
                self.sentinel.close()
            except Exception:
                pass


def perform_chatgpt_password_add(
    *,
    email: str,
    new_password: str,
    totp_secret: str = "",
    proxy: str | None = None,
    otp_callback=None,
    cancel_check=None,
    log_fn=None,
) -> dict:
    worker = ChatGPTProtocolLogin(
        proxy=proxy,
        otp_callback=otp_callback,
        log_fn=log_fn or (lambda _message: None),
        cancel_check=cancel_check,
    )
    try:
        return worker.add_password_existing(
            email=email,
            new_password=new_password,
            totp_secret=totp_secret,
            otp_callback=otp_callback,
        )
    finally:
        try:
            worker.sentinel.close()
        except Exception:
            pass


def perform_chatgpt_password_reset(
    *,
    email: str,
    new_password: str,
    totp_secret: str = "",
    proxy: str | None = None,
    otp_callback=None,
    cancel_check=None,
    log_fn=None,
) -> dict:
    worker = ChatGPTProtocolLogin(
        proxy=proxy,
        otp_callback=otp_callback,
        log_fn=log_fn or (lambda _message: None),
        cancel_check=cancel_check,
    )
    try:
        return worker.reset_password_existing(
            email=email,
            new_password=new_password,
            totp_secret=totp_secret,
            otp_callback=otp_callback,
        )
    finally:
        try:
            worker.sentinel.close()
        except Exception:
            pass


def perform_chatgpt_protocol_relogin(
    *,
    email: str,
    password: str = "",
    totp_secret: str = "",
    totp_pending: dict | None = None,
    enable_2fa: bool = False,
    proxy: str | None = None,
    otp_callback=None,
    cancel_check=None,
    log_fn=None,
    on_credentials=None,
) -> dict:
    worker = ChatGPTProtocolLogin(
        proxy=proxy,
        otp_callback=otp_callback,
        log_fn=log_fn or (lambda _message: None),
        cancel_check=cancel_check,
        enable_2fa=enable_2fa,
    )
    try:
        return worker.login_existing(
            email=email,
            password=password,
            totp_secret=totp_secret,
            totp_pending=totp_pending,
            enable_2fa=enable_2fa,
            otp_callback=otp_callback,
            on_credentials=on_credentials,
        )
    finally:
        try:
            worker.sentinel.close()
        except Exception:
            pass
