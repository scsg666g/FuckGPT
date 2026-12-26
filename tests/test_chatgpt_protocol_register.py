from __future__ import annotations

import json
import sys
import types

import pytest

from platforms.chatgpt.constants import CHATGPT_APP, OPENAI_API_ENDPOINTS, SENTINEL_REQ_URL
from platforms.chatgpt.plugin import ChatGPTPlatform
from platforms.chatgpt.protocol_register import (
    ChatGPTProtocolRegister,
    OpenAISentinelClient,
    _SentinelBrowserRuntime,
)
from platforms.chatgpt.browser_register import (
    ABOUT_YOU_SUBMIT_SELECTORS,
    ABOUT_YOU_SUBMIT_TEXTS,
    ChatGPTBrowserRegister,
    ExistingAccountAuthenticationError,
    OTP_SUBMIT_SELECTORS,
    _about_you_checkbox_is_master,
    _about_you_checkbox_is_required,
    _browser_registration_flow,
    _check_required_about_you_consents,
    _click_first,
    _click_visible_button_by_text,
    _click_otp_submit_button,
    _collect_visible_text_inputs,
    _extract_auth_error_text,
    _derive_registration_state_from_page,
    _infer_about_you_mode,
    _is_account_deactivated_error,
    _is_login_password_url,
    _pick_best_about_you_input,
    _press_enter_on_input,
    _probe_password_registration_page,
    _start_browser_signup_via_authorize,
    _submit_password_via_page,
    _submit_otp_via_page,
    _wait_for_about_you_submit_progress,
)


def test_google_oauth_url_wins_over_hidden_password_inputs():
    class HiddenNode:
        def is_visible(self):
            return False

    class Page:
        url = (
            "https://accounts.google.com/v3/signin/identifier?"
            "redirect_uri=https%3A%2F%2Fauth.openai.com%2Fapi%2Faccounts%2Fcallback%2Fgoogle"
        )

        def query_selector(self, _selector):
            return HiddenNode()

    state = _derive_registration_state_from_page(Page())

    assert state["page_type"] == "google_oauth"


def test_google_oauth_stops_registration_and_marks_mailbox_existing(monkeypatch):
    logs = []
    reasons = []

    class Page:
        url = "https://accounts.google.com/v3/signin/identifier"

    monkeypatch.setattr("platforms.chatgpt.browser_register._seed_browser_device_id", lambda *args, **kwargs: None)
    monkeypatch.setattr(
        "platforms.chatgpt.browser_register._start_browser_signup_via_authorize",
        lambda *args, **kwargs: {"page_type": "google_oauth", "current_url": Page.url},
    )
    monkeypatch.setattr("platforms.chatgpt.browser_register._get_cookies", lambda page: {})

    with pytest.raises(ExistingAccountAuthenticationError, match="已通过 Google 账户注册 ChatGPT") as caught:
        _browser_registration_flow(
            Page(),
            "existing@gmail.com",
            "generated-password-must-not-be-used",
            lambda: "123456",
            logs.append,
            existing_account_callback=reasons.append,
        )

    assert caught.value.preserve_mailbox is True
    assert reasons == ["该邮箱已通过 Google 账户注册 ChatGPT"]
    assert any("停止注册并停用邮箱" in item for item in logs)


def test_about_you_mode_uses_stable_age_attributes_for_unknown_locale():
    entries = [
        {
            "visibleIndex": 0,
            "type": "text",
            "name": "name",
            "id": "_r_3_-name",
            "labels": ["성명"],
        },
        {
            "visibleIndex": 1,
            "type": "text",
            "name": "age",
            "id": "_r_3_-age",
            "inputMode": "numeric",
            "labels": ["연령"],
        },
    ]

    age_entry = _pick_best_about_you_input(entries, "age", exclude_visible_indices={0})

    assert age_entry is entries[1]
    assert _infer_about_you_mode(entries, {"hasAge": False, "hasBirthday": False}) == "age"


def test_about_you_mode_prefers_visible_birthday_semantics():
    entries = [
        {"visibleIndex": 0, "type": "text", "name": "name", "id": "profile-name"},
        {"visibleIndex": 1, "type": "date", "name": "birthdate", "id": "profile-birthdate"},
    ]

    assert _infer_about_you_mode(entries, {}) == "birthday"
    assert _infer_about_you_mode(entries[:1], {}, has_segmented_birthday=True) == "birthday"
    assert _infer_about_you_mode(entries[:1], {}, has_birthday_select=True) == "birthday_select"


def test_collect_visible_text_inputs_excludes_consent_checkboxes():
    class Page:
        def evaluate(self, _script, _selector):
            return [
                {"visibleIndex": 0, "type": "text", "name": "name"},
                {"visibleIndex": 1, "type": "number", "name": "age"},
                {"visibleIndex": 2, "type": "checkbox", "name": "allcheckboxes"},
                {"visibleIndex": 3, "type": "checkbox", "name": "privacy"},
            ]

    assert [item["name"] for item in _collect_visible_text_inputs(Page())] == ["name", "age"]


def test_about_you_consent_classifier_skips_master_and_optional_items():
    master = {"name": "allcheckboxes", "id": "_r_3_-allcheckboxes", "labels": ["Agree to all"]}
    required_native = {"name": "privacy", "required": True, "labels": ["Privacy"]}
    required_korean = {"name": "privacy", "labels": ["개인정보 수집 및 사용(필수)"]}
    optional = {"name": "marketing", "labels": ["Marketing updates (optional)"]}

    assert _about_you_checkbox_is_master(master) is True
    assert _about_you_checkbox_is_required(required_native) is True
    assert _about_you_checkbox_is_required(required_korean) is True
    assert _about_you_checkbox_is_required(optional) is False


def test_about_you_checks_only_required_individual_consents():
    entries = [
        {"visibleIndex": 0, "name": "allcheckboxes", "required": True},
        {"visibleIndex": 1, "name": "privacy", "required": True},
        {"visibleIndex": 2, "name": "marketing", "labels": ["Optional updates"]},
        {"visibleIndex": 3, "name": "terms", "ariaRequired": True, "checked": True},
    ]

    class Checkbox:
        def __init__(self, checked=False):
            self.checked = checked
            self.check_calls = 0

        def is_checked(self, **_kwargs):
            return self.checked

        def check(self, **_kwargs):
            self.check_calls += 1
            self.checked = True

        def click(self, **_kwargs):
            raise AssertionError("native check should succeed")

    controls = [Checkbox(), Checkbox(), Checkbox(), Checkbox(checked=True)]

    class Locator:
        def nth(self, index):
            return controls[index]

    class Page:
        def evaluate(self, _script):
            return entries

        def locator(self, selector):
            assert selector == "input[type='checkbox']:visible:not([disabled])"
            return Locator()

    logs = []
    assert _check_required_about_you_consents(Page(), logs.append) == 2
    assert [control.check_calls for control in controls] == [0, 1, 0, 0]
    assert "required=2" in logs[-1]
    assert "master_skipped=1" in logs[-1]


class _FakeCookies:
    def get(self, key):
        return "device-from-cookie" if key == "oai-did" else None

    def get_dict(self):
        return {"oai-did": "device-from-cookie"}


def test_login_password_url_recognizes_password_form_on_log_in_root():
    assert _is_login_password_url("https://auth.openai.com/log-in") is True
    assert _is_login_password_url("https://auth.openai.com/log-in/password") is True
    assert _is_login_password_url("https://auth.openai.com/create-account/password") is False


class _FakeResponse:
    def __init__(self, status_code=200, payload=None, *, headers=None, text=""):
        self.status_code = status_code
        self._payload = payload if payload is not None else {}
        self.headers = headers or {}
        self.text = text

    def json(self):
        return self._payload


class _FakeSession:
    def __init__(self):
        self.cookies = _FakeCookies()
        self.calls = []
        self.create_headers = {}
        self.password_body = {}
        self.closed = False

    def get(self, url, **kwargs):
        self.calls.append(("GET", url, kwargs))
        if url == f"{CHATGPT_APP}/api/auth/csrf":
            return _FakeResponse(payload={"csrfToken": "csrf-token"})
        if url == "https://auth.openai.com/authorize-start":
            return _FakeResponse(headers={"location": "/email-verification"})
        if url == f"{CHATGPT_APP}/api/auth/session":
            return _FakeResponse(
                payload={
                    "accessToken": "header.payload.signature",
                    "sessionToken": "session-token",
                    "expires": "2026-08-01T00:00:00Z",
                    "account": {"id": "account-123", "planType": "free"},
                }
            )
        return _FakeResponse()

    def post(self, url, **kwargs):
        self.calls.append(("POST", url, kwargs))
        if url.startswith(f"{CHATGPT_APP}/api/auth/signin/openai?"):
            return _FakeResponse(payload={"url": "https://auth.openai.com/authorize-start"})
        if url == OPENAI_API_ENDPOINTS["validate_otp"]:
            assert kwargs["json"] == {"code": "123456"}
            return _FakeResponse(payload={"continue_url": "/about-you"})
        if url == SENTINEL_REQ_URL:
            request_payload = json.loads(kwargs["data"])
            return _FakeResponse(
                payload={
                    "token": "challenge-token",
                    "proofofwork": {"required": False},
                    "flow": request_payload["flow"],
                }
            )
        if url == OPENAI_API_ENDPOINTS["create_account"]:
            self.create_headers = kwargs["headers"]
            return _FakeResponse(
                payload={
                    "continue_url": f"{CHATGPT_APP}/api/auth/callback/openai?code=ok&state=test"
                }
            )
        if url == OPENAI_API_ENDPOINTS["register"]:
            self.password_body = kwargs["json"]
            return _FakeResponse(payload={"continue_url": "/api/accounts/email-otp/send"})
        raise AssertionError(f"unexpected POST {url}")

    def close(self):
        self.closed = True


def test_browser_registration_retries_about_you_after_no_navigation(monkeypatch):
    logs = []
    responses = iter(
        [
            {"ok": False, "status": 0, "url": "https://auth.openai.com/about-you", "text": "about_you 提交后未跳转"},
            {"ok": True, "status": 200, "url": "https://chatgpt.com/", "text": ""},
        ]
    )

    class Page:
        url = "https://auth.openai.com/about-you"

        def __init__(self):
            self.reloads = 0

        def reload(self, **kwargs):
            self.reloads += 1

    page = Page()

    monkeypatch.setattr("platforms.chatgpt.browser_register._seed_browser_device_id", lambda *args, **kwargs: None)
    monkeypatch.setattr(
        "platforms.chatgpt.browser_register._start_browser_signup_via_authorize",
        lambda *args, **kwargs: {"page_type": "about_you", "current_url": "https://auth.openai.com/about-you"},
    )
    monkeypatch.setattr("platforms.chatgpt.browser_register._get_cookies", lambda page: {})
    monkeypatch.setattr("platforms.chatgpt.browser_register._submit_about_you_via_page", lambda page, log: next(responses))
    monkeypatch.setattr("platforms.chatgpt.browser_register._extract_flow_state", lambda data, url: {"page_type": "chatgpt_home", "current_url": url})
    monkeypatch.setattr("platforms.chatgpt.browser_register._handle_post_signup_onboarding", lambda page, log: None)

    result = _browser_registration_flow(page, "user@example.com", "Secret123!", lambda: "123456", logs.append)

    assert result["page_type"] == "chatgpt_home"
    assert page.reloads == 1
    assert any("about_you 提交后观察 20 秒仍确认停留当前页" in item for item in logs)


def test_browser_registration_falls_back_to_visible_page_after_nextauth_failure(monkeypatch):
    calls = []
    logs = []

    class Page:
        url = "https://chatgpt.com/"

    monkeypatch.setattr("platforms.chatgpt.browser_register._seed_browser_device_id", lambda *args, **kwargs: None)
    monkeypatch.setattr(
        "platforms.chatgpt.browser_register._start_browser_signup_via_authorize",
        lambda *args, **kwargs: (_ for _ in ()).throw(RuntimeError("missing authorize URL")),
    )
    monkeypatch.setattr("platforms.chatgpt.browser_register._derive_registration_state_from_page", lambda page: {})
    monkeypatch.setattr(
        "platforms.chatgpt.browser_register._start_browser_signup_via_page",
        lambda page, email, log: calls.append(("visible", email)) or {"page_type": "chatgpt_home"},
    )
    monkeypatch.setattr("platforms.chatgpt.browser_register._get_cookies", lambda page: {})
    monkeypatch.setattr("platforms.chatgpt.browser_register._handle_post_signup_onboarding", lambda page, log: None)
    monkeypatch.setattr(
        "platforms.chatgpt.browser_register._extract_flow_state",
        lambda data, url: {"page_type": "chatgpt_home", "current_url": url},
    )

    result = _browser_registration_flow(Page(), "user@example.com", "Secret123!", lambda: "123456", logs.append)

    assert result["page_type"] == "chatgpt_home"
    assert calls == [("visible", "user@example.com")]
    assert any("改用可见 OpenAI 注册页面" in item for item in logs)


def test_probe_password_registration_page_clicks_official_create_password_link(monkeypatch):
    calls = []
    logs = []

    class Page:
        url = "https://auth.openai.com/email-verification"

    page = Page()

    def fake_click(page, selectors, **kwargs):
        calls.append(list(selectors))
        page.url = "https://auth.openai.com/create-account/password"
        return 'a[href="/create-account/password"]'

    monkeypatch.setattr("platforms.chatgpt.browser_register._click_first", fake_click)
    monkeypatch.setattr(
        "platforms.chatgpt.browser_register._derive_registration_state_from_page",
        lambda page: {"page_type": "create_account_password", "current_url": page.url},
    )

    result = _probe_password_registration_page(
        page,
        {"page_type": "email_otp_verification", "current_url": page.url},
        logs.append,
    )

    assert result["page_type"] == "create_account_password"
    assert len(calls) == 1
    assert 'a[href="/create-account/password"]' in calls[0]
    assert any("官方入口进入密码创建页" in item for item in logs)


def test_probe_password_registration_page_keeps_otp_when_official_link_is_absent(monkeypatch):
    logs = []

    class Page:
        url = "https://auth.openai.com/email-verification"

    state = {"page_type": "email_otp_verification", "current_url": Page.url}
    monkeypatch.setattr("platforms.chatgpt.browser_register._click_first", lambda *args, **kwargs: None)
    monkeypatch.setattr(
        "platforms.chatgpt.browser_register._goto_with_retry",
        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("must not synthesize a password URL")),
    )

    result = _probe_password_registration_page(Page(), state, logs.append)

    assert result is state
    assert any("未提供官方密码入口" in item for item in logs)


def test_probe_password_registration_page_follows_official_existing_account_link(monkeypatch):
    logs = []

    class Page:
        url = "https://auth.openai.com/email-verification"

    page = Page()

    def fake_click(page, selectors, **kwargs):
        page.url = "https://auth.openai.com/log-in/password"
        return 'a[href="/log-in/password"]'

    monkeypatch.setattr("platforms.chatgpt.browser_register._click_first", fake_click)
    monkeypatch.setattr(
        "platforms.chatgpt.browser_register._derive_registration_state_from_page",
        lambda page: {"page_type": "login_password", "current_url": page.url},
    )

    result = _probe_password_registration_page(
        page,
        {"page_type": "email_otp_verification", "current_url": page.url},
        logs.append,
    )

    assert result["page_type"] == "login_password"
    assert any("已有账号密码页" in item for item in logs)


def test_existing_account_never_submits_generated_registration_password(monkeypatch):
    logs = []
    calls = []
    markers = []

    class Page:
        url = "https://auth.openai.com/log-in/password"

    page = Page()

    monkeypatch.setattr("platforms.chatgpt.browser_register._seed_browser_device_id", lambda *args, **kwargs: None)
    monkeypatch.setattr(
        "platforms.chatgpt.browser_register._start_browser_signup_via_authorize",
        lambda *args, **kwargs: {"page_type": "login_password", "current_url": page.url},
    )
    monkeypatch.setattr("platforms.chatgpt.browser_register._get_cookies", lambda page: {})
    monkeypatch.setattr("platforms.chatgpt.browser_register._click_passwordless_login_if_available", lambda *args, **kwargs: calls.append("otp") or True)
    monkeypatch.setattr(
        "platforms.chatgpt.browser_register._wait_for_passwordless_login_state",
        lambda page: {"page_type": "email_otp_verification", "current_url": "https://auth.openai.com/email-verification"},
    )
    monkeypatch.setattr(
        "platforms.chatgpt.browser_register._submit_oauth_password_direct",
        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("generated password must not be submitted")),
    )
    monkeypatch.setattr(
        "platforms.chatgpt.browser_register._submit_otp_via_page",
        lambda page, code, log, **kwargs: page.__dict__.update(url="https://chatgpt.com/") or {"ok": True, "status": 200, "url": page.url},
    )
    monkeypatch.setattr("platforms.chatgpt.browser_register._handle_post_signup_onboarding", lambda page, log: None)

    result = _browser_registration_flow(
        page,
        "existing@example.com",
        "generated-not-a-real-password",
        lambda: "123456",
        logs.append,
        password_provided=False,
        existing_account_callback=lambda: markers.append("existing"),
    )

    assert result["existing_account"] is True
    assert result["account_status"] == "existing_account"
    assert result["registration_auth_mode"] == "email_otp"
    assert calls == ["otp"]
    assert markers == ["existing"]
    assert any("禁止使用随机注册密码" in item for item in logs)


def test_existing_account_uses_explicit_password_when_provided(monkeypatch):
    logs = []
    submitted = []

    class Page:
        url = "https://auth.openai.com/log-in/password"

    page = Page()

    monkeypatch.setattr("platforms.chatgpt.browser_register._seed_browser_device_id", lambda *args, **kwargs: None)
    monkeypatch.setattr(
        "platforms.chatgpt.browser_register._start_browser_signup_via_authorize",
        lambda *args, **kwargs: {"page_type": "login_password", "current_url": page.url},
    )
    monkeypatch.setattr("platforms.chatgpt.browser_register._get_cookies", lambda page: {})
    monkeypatch.setattr(
        "platforms.chatgpt.browser_register._submit_oauth_password_direct",
        lambda page, password, log: submitted.append(password) or {"ok": True, "status": 200, "url": "https://chatgpt.com/"},
    )
    monkeypatch.setattr("platforms.chatgpt.browser_register._extract_flow_state", lambda data, url: {"page_type": "chatgpt_home", "current_url": url})
    monkeypatch.setattr("platforms.chatgpt.browser_register._handle_post_signup_onboarding", lambda page, log: None)

    result = _browser_registration_flow(
        page,
        "existing@example.com",
        "real-password-supplied-by-user",
        None,
        logs.append,
        password_provided=True,
    )

    assert submitted == ["real-password-supplied-by-user"]
    assert result["existing_account"] is True
    assert result["registration_auth_mode"] == "password"


def test_existing_account_otp_success_does_not_persist_rejected_password(monkeypatch):
    class Browser:
        def new_page(self):
            return object()

    class BrowserContext:
        def __enter__(self):
            return Browser()

        def __exit__(self, *args):
            return None

    worker = ChatGPTBrowserRegister(headless=True, otp_callback=lambda: "123456")
    monkeypatch.setattr(worker, "_open_browser", lambda launch_opts: BrowserContext())
    monkeypatch.setattr(
        "platforms.chatgpt.browser_register._browser_registration_flow",
        lambda *args, **kwargs: {
            "page_type": "chatgpt_home",
            "existing_account": True,
            "account_status": "existing_account",
            "registration_auth_mode": "email_otp",
        },
    )
    monkeypatch.setattr("platforms.chatgpt.browser_register._get_cookies", lambda page: {})
    monkeypatch.setattr("platforms.chatgpt.browser_register._fetch_chatgpt_session_from_page", lambda *args: {})

    result = worker.run(
        "existing@example.com",
        "rejected-user-password",
        password_provided=True,
    )

    assert result["password"] == ""
    assert result["registration_auth_mode"] == "email_otp"


def test_browser_register_isolated_serializes_config_and_callbacks(monkeypatch):
    captured = {}
    otp_callback = lambda: "123456"

    def fake_run(call, **kwargs):
        captured["call"] = call
        captured["kwargs"] = kwargs
        return {"ok": True}

    monkeypatch.setattr("core.isolated_worker.run_isolated_call", fake_run)
    worker = ChatGPTBrowserRegister(
        headless=True,
        proxy="http://127.0.0.1:8080",
        otp_callback=otp_callback,
        worker_idle_timeout=75,
        worker_hard_timeout=700,
    )

    result = worker.run_isolated("user@example.com", "password", password_provided=False)

    assert result == {"ok": True}
    assert captured["call"].callable_path.endswith(":_run_chatgpt_browser_process")
    child_config = captured["call"].args[0]
    assert child_config["init"]["proxy"] == "http://127.0.0.1:8080"
    assert child_config["callbacks"]["otp"] is True
    assert captured["kwargs"]["callbacks"]["otp"] is otp_callback
    assert captured["kwargs"]["idle_timeout"] == 75
    assert captured["kwargs"]["hard_timeout"] == 700


def test_browser_register_total_deadline_is_disabled_by_default():
    worker = ChatGPTBrowserRegister(headless=True)

    assert worker.worker_idle_timeout == 120
    assert worker.worker_hard_timeout == 0


def test_signup_authorize_retries_csrf_without_repeating_email_submission(monkeypatch):
    csrf_values = iter(["", "", "csrf-token"])
    calls = []
    logs = []

    class Page:
        url = "https://chatgpt.com/"

    monkeypatch.setattr("platforms.chatgpt.browser_register._goto_with_retry", lambda *args, **kwargs: calls.append("goto"))
    monkeypatch.setattr("platforms.chatgpt.browser_register._get_browser_csrf_token", lambda page: next(csrf_values))
    monkeypatch.setattr(
        "platforms.chatgpt.browser_register._start_browser_signin",
        lambda page, email, device_id, csrf: calls.append(("signin", email, csrf)) or "https://auth.openai.com/authorize",
    )
    monkeypatch.setattr(
        "platforms.chatgpt.browser_register._browser_authorize",
        lambda page, url, log: calls.append(("authorize", url)) or "https://auth.openai.com/email-verification",
    )
    monkeypatch.setattr(
        "platforms.chatgpt.browser_register._derive_registration_state_from_page",
        lambda page: {"page_type": "email_otp_verification"},
    )
    monkeypatch.setattr("platforms.chatgpt.browser_register.time.sleep", lambda seconds: calls.append(("sleep", seconds)))

    result = _start_browser_signup_via_authorize(Page(), "user@example.com", "device-id", logs.append)

    assert result["page_type"] == "email_otp_verification"
    assert [item for item in calls if isinstance(item, tuple) and item[0] == "signin"] == [
        ("signin", "user@example.com", "csrf-token")
    ]
    assert [item for item in calls if isinstance(item, tuple) and item[0] == "sleep"] == [
        ("sleep", 1.5),
        ("sleep", 3.0),
    ]
    assert sum("CSRF token 瞬时获取失败" in item for item in logs) == 2


def test_password_submit_observes_slow_proxy_transition_without_resubmitting(monkeypatch):
    now = {"value": 1000.0}
    calls = []
    logs = []

    class Page:
        url = "https://auth.openai.com/create-account/password"

    monkeypatch.setattr("platforms.chatgpt.browser_register._recover_signup_password_page", lambda *args: False)
    monkeypatch.setattr("platforms.chatgpt.browser_register._wait_for_any_selector", lambda *args, **kwargs: 'input[type="password"]')
    monkeypatch.setattr("platforms.chatgpt.browser_register._fill_input_like_user", lambda *args: calls.append("fill") or True)
    monkeypatch.setattr("platforms.chatgpt.browser_register._click_first", lambda *args, **kwargs: calls.append("click") or 'button[type="submit"]')
    monkeypatch.setattr("platforms.chatgpt.browser_register._browser_pause", lambda *args, **kwargs: None)
    monkeypatch.setattr("platforms.chatgpt.browser_register._extract_auth_error_text", lambda page: "")
    monkeypatch.setattr(
        "platforms.chatgpt.browser_register._derive_registration_state_from_page",
        lambda page: {"page_type": "email_otp_verification" if now["value"] >= 1025.0 else "create_account_password"},
    )
    monkeypatch.setattr("platforms.chatgpt.browser_register.time.time", lambda: now["value"])
    monkeypatch.setattr(
        "platforms.chatgpt.browser_register.time.sleep",
        lambda seconds: now.__setitem__("value", now["value"] + seconds),
    )

    result = _submit_password_via_page(Page(), "Secret123!", logs.append)

    assert result["ok"] is True
    assert calls == ["fill", "click"]
    assert sum("密码提交后 20 秒仍无跳转" in item for item in logs) == 1


def test_click_first_skips_hidden_and_disabled_matches():
    clicked = []

    class Target:
        def __init__(self, *, visible=True, enabled=True, name=""):
            self.visible = visible
            self.enabled = enabled
            self.name = name

        def is_visible(self, **kwargs):
            return self.visible

        def is_enabled(self, **kwargs):
            return self.enabled

        def click(self, **kwargs):
            clicked.append(self.name)

    class Locator:
        def __init__(self, targets):
            self.targets = targets

        def count(self):
            return len(self.targets)

        def nth(self, index):
            return self.targets[index]

    class Page:
        def locator(self, selector):
            assert selector == 'button[type="submit"]'
            return Locator(
                [
                    Target(visible=False, name="hidden"),
                    Target(enabled=False, name="disabled"),
                    Target(name="enabled"),
                ]
            )

    selector = _click_first(Page(), ['button[type="submit"]'], timeout=1)

    assert selector == 'button[type="submit"] nth=2'
    assert clicked == ["enabled"]


def test_press_enter_on_input_uses_real_locator_keyboard_event():
    actions = []

    class Target:
        def is_visible(self, **kwargs):
            return True

        def is_enabled(self, **kwargs):
            return True

        def click(self, **kwargs):
            actions.append("click")

        def press(self, key, **kwargs):
            actions.append(("press", key))

    class Locator:
        first = Target()

    class Page:
        def locator(self, selector):
            assert selector == 'input[type="email"]'
            return Locator()

    assert _press_enter_on_input(Page(), 'input[type="email"]') is True
    assert actions == ["click", ("press", "Enter")]


def test_press_enter_on_input_focuses_when_pointer_click_is_intercepted():
    actions = []

    class Target:
        def is_visible(self, **kwargs):
            return True

        def is_enabled(self, **kwargs):
            return True

        def click(self, **kwargs):
            raise RuntimeError("pointer intercepted")

        def focus(self, **kwargs):
            actions.append("focus")

        def press(self, key, **kwargs):
            actions.append(("press", key))

    class Locator:
        first = Target()

    class Page:
        def locator(self, selector):
            return Locator()

    assert _press_enter_on_input(Page(), "input[autocomplete='one-time-code']") is True
    assert actions == ["focus", ("press", "Enter")]


def test_otp_submit_selectors_prioritize_japanese_continue_over_generic_submit():
    japanese_continue = 'button:text-is("続行")'

    assert japanese_continue in OTP_SUBMIT_SELECTORS
    assert OTP_SUBMIT_SELECTORS.index(japanese_continue) < OTP_SUBMIT_SELECTORS.index('button[type="submit"]')


def test_extract_auth_error_text_recognizes_japanese_expired_code():
    class Target:
        def __init__(self, text=""):
            self.text = text

        @property
        def first(self):
            return self

        def text_content(self, **kwargs):
            return self.text

        def inner_text(self, **kwargs):
            return self.text

    class Page:
        def locator(self, selector):
            if selector == "body":
                return Target("コードの有効期限が切れています。メールを再送信してください。")
            return Target("")

    assert _extract_auth_error_text(Page()) == "コードの有効期限が切れ"


def test_extract_auth_error_text_recognizes_account_deactivated_page():
    class Target:
        def __init__(self, text=""):
            self.text = text

        @property
        def first(self):
            return self

        def text_content(self, **kwargs):
            return self.text

        def inner_text(self, **kwargs):
            return self.text

    class Page:
        def locator(self, selector):
            if selector == "body":
                return Target(
                    "認証エラー\n"
                    "アカウントは削除または無効化されているため、ご利用いただけません。\n"
                    "誤りと思われる場合は、help.openai.comのへルプセンタ一からお問い合わせください。\n"
                    "error_code: account_deactivated\n"
                    "request_id: req_test"
                )
            return Target("")

    error_text = _extract_auth_error_text(Page())
    assert _is_account_deactivated_error(error_text)
    assert "account_deactivated" in error_text
    assert "認証エラー" in error_text
    assert "アカウントは削除または無効化されているため、ご利用いただけません" in error_text


def test_click_otp_submit_button_skips_hidden_submit():
    clicks = []

    class Button:
        def __init__(self, *, visible, enabled=True):
            self.visible = visible
            self.enabled = enabled

        def is_visible(self, **kwargs):
            return self.visible

        def is_enabled(self, **kwargs):
            return self.enabled

        def click(self, **kwargs):
            clicks.append(kwargs.get("timeout"))

    class Locator:
        def __init__(self, buttons):
            self.buttons = buttons

        def count(self):
            return len(self.buttons)

        def nth(self, index):
            return self.buttons[index]

    class Page:
        def locator(self, selector):
            if selector == 'button[type="submit"]':
                return Locator([Button(visible=False), Button(visible=True)])
            return Locator([])

    selector = _click_otp_submit_button(Page(), lambda message: None, timeout=1)

    assert selector == 'button[type="submit"] nth=1'
    assert clicks == [3000]


def test_click_otp_submit_button_does_not_use_unbounded_locator_count():
    class Button:
        def is_visible(self, **kwargs):
            return True

        def is_enabled(self, **kwargs):
            return True

        def evaluate(self, script):
            return "BUTTON|||continue|Continue"

        def click(self, **kwargs):
            return None

    class Locator:
        def __init__(self, available):
            self.available = available

        def count(self):
            raise AssertionError("locator.count() must not be called")

        def nth(self, index):
            if not self.available or index:
                raise IndexError(index)
            return Button()

    class Page:
        def locator(self, selector):
            return Locator(selector == 'button[data-testid="continue-button"]')

    selector = _click_otp_submit_button(Page(), lambda message: None, timeout=1)

    assert selector == 'button[data-testid="continue-button"]'


def test_click_otp_submit_button_skips_oauth_provider_submit():
    clicks = []

    class Button:
        def __init__(self, text):
            self.text = text

        def is_visible(self, **kwargs):
            return True

        def is_enabled(self, **kwargs):
            return True

        def evaluate(self, script):
            return f"BUTTON|||submit|{self.text}"

        def click(self, **kwargs):
            clicks.append(self.text)

    class Locator:
        def __init__(self, items):
            self.items = items

        def count(self):
            return len(self.items)

        def nth(self, index):
            return self.items[index]

    class Page:
        def locator(self, selector):
            if selector == 'button[type="submit"]':
                return Locator([Button("Google で続行"), Button("続行")])
            return Locator([])

    selector = _click_otp_submit_button(Page(), lambda message: None, timeout=1)

    assert selector == 'button[type="submit"] nth=1'
    assert clicks == ["続行"]


def test_click_otp_submit_button_uses_keyboard_when_pointer_click_is_intercepted(monkeypatch):
    now = {"value": 1000.0}
    actions = []

    class Button:
        def __init__(self, page):
            self.page = page

        def is_visible(self, **kwargs):
            return True

        def is_enabled(self, **kwargs):
            return True

        def click(self, **kwargs):
            raise RuntimeError("pointer intercepted")

        def focus(self, **kwargs):
            actions.append("focus")

        def press(self, key, **kwargs):
            actions.append(("press", key))
            self.page.url = "https://auth.openai.com/about-you"

    class Locator:
        def __init__(self, page, available):
            self.page = page
            self.available = available

        def count(self):
            return 1 if self.available else 0

        def nth(self, index):
            if not self.available or index:
                raise IndexError(index)
            return Button(self.page)

    class Page:
        url = "https://auth.openai.com/email-verification"

        def locator(self, selector):
            return Locator(self, selector == 'button:text-is("続行")')

    monkeypatch.setattr("platforms.chatgpt.browser_register.time.time", lambda: now["value"])
    monkeypatch.setattr(
        "platforms.chatgpt.browser_register.time.sleep",
        lambda seconds: now.__setitem__("value", now["value"] + seconds),
    )

    selector = _click_otp_submit_button(Page(), lambda message: None, timeout=1)

    assert selector == 'button:text-is("続行") nth=0 keyboard Enter'
    assert actions == ["focus", ("press", "Enter")]


def test_click_otp_submit_button_uses_real_mouse_after_confirmed_hit_test(monkeypatch):
    now = {"value": 1000.0}
    actions = []

    class Button:
        def __init__(self, page):
            self.page = page

        def is_visible(self, **kwargs):
            return True

        def is_enabled(self, **kwargs):
            return True

        def evaluate(self, script):
            if "join('|')" in script:
                return "BUTTON|||continue|続行"
            return True

        def bounding_box(self):
            return {"x": 10, "y": 20, "width": 100, "height": 40}

        def click(self, **kwargs):
            raise RuntimeError("pointer actionability timeout")

    class Locator:
        def __init__(self, page, available):
            self.page = page
            self.available = available

        def count(self):
            return 1 if self.available else 0

        def nth(self, index):
            if not self.available or index:
                raise IndexError(index)
            return Button(self.page)

    class Mouse:
        def __init__(self, page):
            self.page = page

        def move(self, x, y, **kwargs):
            actions.append(("move", x, y))

        def click(self, x, y):
            actions.append(("click", x, y))
            self.page.url = "https://auth.openai.com/about-you"

    class Page:
        url = "https://auth.openai.com/email-verification"

        def __init__(self):
            self.mouse = Mouse(self)

        def locator(self, selector):
            return Locator(self, selector == 'button:text-is("続行")')

    monkeypatch.setattr("platforms.chatgpt.browser_register.time.time", lambda: now["value"])
    monkeypatch.setattr(
        "platforms.chatgpt.browser_register.time.sleep",
        lambda seconds: now.__setitem__("value", now["value"] + seconds),
    )

    selector = _click_otp_submit_button(Page(), lambda message: None, timeout=1)

    assert selector == 'button:text-is("続行") nth=0 real mouse'
    assert actions == [("move", 60.0, 40.0), ("click", 60.0, 40.0)]


def test_click_otp_submit_button_treats_timeout_then_navigation_as_progress(monkeypatch):
    now = {"value": 1000.0}

    class Button:
        def __init__(self, page):
            self.page = page

        def is_visible(self, **kwargs):
            return True

        def is_enabled(self, **kwargs):
            return True

        def click(self, **kwargs):
            self.page.url = "https://auth.openai.com/about-you"
            raise RuntimeError("Locator.click: Timeout 3000ms exceeded")

    class Locator:
        def __init__(self, page, available):
            self.page = page
            self.available = available

        def count(self):
            return 1 if self.available else 0

        def nth(self, index):
            if not self.available or index:
                raise IndexError(index)
            return Button(self.page)

    class Page:
        url = "https://auth.openai.com/email-verification"

        def locator(self, selector):
            return Locator(self, selector == 'button[type="submit"]')

    monkeypatch.setattr("platforms.chatgpt.browser_register.time.time", lambda: now["value"])
    monkeypatch.setattr("platforms.chatgpt.browser_register.time.sleep", lambda seconds: now.__setitem__("value", now["value"] + seconds))

    selector = _click_otp_submit_button(Page(), lambda message: None, timeout=1)

    assert selector == 'button[type="submit"] nth=0 delayed'


def test_about_you_submit_selectors_support_japanese_continue_button():
    clicks = []

    class Button:
        def is_visible(self, **kwargs):
            return True

        def is_enabled(self, **kwargs):
            return True

        def click(self, **kwargs):
            clicks.append(True)

    class Locator:
        def __init__(self, available):
            self.available = available

        def count(self):
            return 1 if self.available else 0

        def nth(self, index):
            if not self.available or index:
                raise IndexError(index)
            return Button()

    class Page:
        def locator(self, selector):
            return Locator(selector == 'button:has-text("続ける")')

    selector = _click_first(Page(), ABOUT_YOU_SUBMIT_SELECTORS, timeout=1)

    assert selector == 'button:has-text("続ける")'
    assert clicks == [True]


def test_about_you_submit_dom_text_fallback_clicks_japanese_continue_button():
    calls = []

    class Page:
        def evaluate(self, _script, texts):
            assert "続行" in texts
            calls.append(list(texts))
            return "続行"

    selector = _click_visible_button_by_text(Page(), ABOUT_YOU_SUBMIT_TEXTS, timeout=1)

    assert selector == 'text="続行"'
    assert calls


def test_click_first_does_not_use_locator_count():
    clicks = []

    class Button:
        def is_visible(self, **kwargs):
            return True

        def is_enabled(self, **kwargs):
            return True

        def click(self, **kwargs):
            clicks.append(True)

    class Locator:
        def count(self):
            raise AssertionError("count must not be used on dynamic auth pages")

        def nth(self, index):
            if index:
                raise IndexError(index)
            return Button()

    class Page:
        def locator(self, selector):
            return Locator()

    selector = _click_first(Page(), ["button[type='submit']"], timeout=1)

    assert selector == "button[type='submit']"
    assert clicks == [True]


@pytest.mark.parametrize(
    "url",
    [
        "https://auth.openai.com/create-account/password",
        "https://auth.openai.com/log-in/password",
    ],
)
def test_otp_submit_progress_recognizes_password_pages(url):
    from platforms.chatgpt.browser_register import _otp_submit_progress_url

    assert _otp_submit_progress_url(url) is True


def test_about_you_submit_progress_rejects_unchanged_about_you_url(monkeypatch):
    now = {"value": 1000.0}

    class Page:
        url = "https://auth.openai.com/about-you"

    monkeypatch.setattr("platforms.chatgpt.browser_register.time.time", lambda: now["value"])
    monkeypatch.setattr(
        "platforms.chatgpt.browser_register.time.sleep",
        lambda seconds: now.__setitem__("value", now["value"] + seconds),
    )

    assert (
        _wait_for_about_you_submit_progress(
            Page(),
            start_url="https://auth.openai.com/about-you",
            timeout=1,
        )
        is False
    )


def test_about_you_submit_progress_accepts_changed_chatgpt_url(monkeypatch):
    now = {"value": 1000.0}

    class Page:
        @property
        def url(self):
            return (
                "https://auth.openai.com/about-you"
                if now["value"] < 1000.5
                else "https://chatgpt.com/"
            )

    monkeypatch.setattr("platforms.chatgpt.browser_register.time.time", lambda: now["value"])
    monkeypatch.setattr(
        "platforms.chatgpt.browser_register.time.sleep",
        lambda seconds: now.__setitem__("value", now["value"] + seconds),
    )

    assert (
        _wait_for_about_you_submit_progress(
            Page(),
            start_url="https://auth.openai.com/about-you",
            timeout=1,
        )
        is True
    )


def test_submit_otp_keyboard_refill_after_dom_fallback_enables_submit(monkeypatch):
    logs = []
    now = {"value": 1000.0}

    class Input:
        def __init__(self, page):
            self.page = page

        @property
        def first(self):
            return self

        def wait_for(self, **kwargs):
            return None

        def click(self, **kwargs):
            return None

        def fill(self, value):
            self.page.otp_value = value

        def type(self, value, **kwargs):
            raise RuntimeError("force DOM fallback")

        def is_visible(self, **kwargs):
            return True

        def is_enabled(self, **kwargs):
            return True

        def input_value(self):
            return self.page.otp_value if self.page.dom_fallback_started else ""

    class Button:
        def __init__(self, page):
            self.page = page

        def is_visible(self, **kwargs):
            return True

        def is_enabled(self, **kwargs):
            return self.page.keyboard_refilled

        def click(self, **kwargs):
            self.page.url = "https://auth.openai.com/about-you"

    class Locator:
        def __init__(self, items):
            self.items = items

        @property
        def first(self):
            return self.nth(0)

        def count(self):
            return len(self.items)

        def nth(self, index):
            return self.items[index]

    class Keyboard:
        def __init__(self, page):
            self.page = page

        def press(self, key):
            if key == "Backspace":
                self.page.otp_value = ""

        def type(self, value, **kwargs):
            self.page.otp_value = value
            self.page.keyboard_refilled = True

    class Page:
        url = "https://auth.openai.com/email-verification"

        def __init__(self):
            self.otp_value = ""
            self.dom_fallback_started = False
            self.keyboard_refilled = False
            self.keyboard = Keyboard(self)

        def wait_for_load_state(self, **kwargs):
            return None

        def locator(self, selector):
            if selector == 'button[type="submit"]':
                return Locator([Button(self)])
            if selector.startswith("input") or "input[" in selector:
                return Locator([Input(self)])
            return Locator([])

        def get_by_label(self, *args, **kwargs):
            return Locator([Input(self)])

        def get_by_role(self, *args, **kwargs):
            return Locator([Input(self)])

        def evaluate(self, script, *args):
            if args:
                self.dom_fallback_started = True
                self.otp_value = str(args[0])
                return {"ok": True, "selector": 'input[autocomplete="one-time-code"]', "value": self.otp_value}
            return {"buttons": [{"text": "Continue", "visible": True, "disabled": True}], "inputs": [{"visible": True, "disabled": False, "readOnly": False, "valueLength": len(self.otp_value)}]}

    monkeypatch.setattr("platforms.chatgpt.browser_register.time.sleep", lambda seconds: now.__setitem__("value", now["value"] + seconds))
    monkeypatch.setattr("platforms.chatgpt.browser_register.time.time", lambda: now["value"])
    monkeypatch.setattr("platforms.chatgpt.browser_register._browser_pause", lambda *args, **kwargs: None)
    monkeypatch.setattr("platforms.chatgpt.browser_register._extract_auth_error_text", lambda page: "")

    result = _submit_otp_via_page(Page(), "112450", logs.append)

    assert result["ok"] is True
    assert result["status"] == 200
    assert any("DOM fallback 后提交按钮不可点击" in item for item in logs)
    assert any("键盘 fallback 重新填写输入框" in item for item in logs)


def test_submit_otp_accepts_single_input_auto_submit_without_clicking_button(monkeypatch):
    logs = []

    class EmptyLocator:
        def count(self):
            return 0

    class Input:
        def __init__(self, page):
            self.page = page
            self.value = ""

        @property
        def first(self):
            return self

        def wait_for(self, **kwargs):
            return None

        def click(self, **kwargs):
            return None

        def press(self, key, **kwargs):
            if key == "Backspace":
                self.value = ""

        def fill(self, value):
            self.value = value

        def type(self, value, **kwargs):
            self.value += value
            self.page.url = "https://auth.openai.com/about-you"

        def input_value(self):
            return self.value

    class Candidate:
        def __init__(self, target):
            self.target = target

        @property
        def first(self):
            return self.target

    class Page:
        def __init__(self):
            self.url = "https://auth.openai.com/email-verification"
            self.input = Input(self)

        def wait_for_load_state(self, **kwargs):
            return None

        def locator(self, selector):
            return EmptyLocator()

        def get_by_label(self, *args, **kwargs):
            return Candidate(self.input)

        def get_by_role(self, *args, **kwargs):
            return Candidate(self.input)

    def fail_click(*args, **kwargs):
        raise AssertionError("auto-submit flow must not search for a Continue button")

    monkeypatch.setattr("platforms.chatgpt.browser_register.time.sleep", lambda seconds: None)
    monkeypatch.setattr("platforms.chatgpt.browser_register._click_otp_submit_button", fail_click)

    result = _submit_otp_via_page(Page(), "112450", logs.append)

    assert result["ok"] is True
    assert result["url"] == "https://auth.openai.com/about-you"
    assert any("页面已自动提交" in item for item in logs)


def test_submit_otp_presses_enter_on_existing_input_before_button_scan(monkeypatch):
    logs = []

    class EmptyLocator:
        def count(self):
            return 0

    class Input:
        def __init__(self, page):
            self.page = page
            self.value = ""

        @property
        def first(self):
            return self

        def wait_for(self, **kwargs):
            return None

        def click(self, **kwargs):
            return None

        def press(self, key, **kwargs):
            if key == "Backspace":
                self.value = ""
            if key == "Enter":
                self.page.url = "https://auth.openai.com/create-account/password"

        def fill(self, value):
            self.value = value

        def type(self, value, **kwargs):
            self.value += value

        def input_value(self):
            return self.value

    class Candidate:
        def __init__(self, target):
            self.target = target

        @property
        def first(self):
            return self.target

    class Page:
        def __init__(self):
            self.url = "https://auth.openai.com/email-verification"
            self.input = Input(self)

        def wait_for_load_state(self, **kwargs):
            return None

        def locator(self, selector):
            return EmptyLocator()

        def get_by_label(self, *args, **kwargs):
            return Candidate(self.input)

        def get_by_role(self, *args, **kwargs):
            return Candidate(self.input)

    def progressed(page, *, start_url, timeout):
        return page.url != start_url

    def fail_click(*args, **kwargs):
        raise AssertionError("existing OTP input should submit before button scan")

    monkeypatch.setattr("platforms.chatgpt.browser_register.time.sleep", lambda seconds: None)
    monkeypatch.setattr("platforms.chatgpt.browser_register._wait_for_otp_submit_progress", progressed)
    monkeypatch.setattr("platforms.chatgpt.browser_register._click_otp_submit_button", fail_click)

    result = _submit_otp_via_page(Page(), "112450", logs.append)

    assert result["ok"] is True
    assert result["url"] == "https://auth.openai.com/create-account/password"
    assert any("按 Enter 后页面已推进" in item for item in logs)


def test_protocol_register_uses_supported_coherent_default_impersonation(monkeypatch):
    captured = {}
    session = object()

    def create_session(**kwargs):
        captured.update(kwargs)
        return session

    monkeypatch.setattr("platforms.chatgpt.protocol_register.requests.Session", create_session)

    worker = ChatGPTProtocolRegister(sentinel_runtime=False)

    assert worker.session is session
    assert captured["impersonate"] == "chrome136"
    assert "Chrome/136.0.0.0" in worker.user_agent


def test_protocol_register_completes_email_flow_without_browser():
    session = _FakeSession()
    logs = []
    worker = ChatGPTProtocolRegister(
        session=session,
        otp_callback=lambda: "123456",
        log_fn=logs.append,
        sentinel_runtime=False,
    )

    result = worker.run(email="user@outlook.com", password="StrongPass123!")

    assert result["email"] == "user@outlook.com"
    assert result["password"] == "StrongPass123!"
    assert result["access_token"] == "header.payload.signature"
    assert result["session_token"] == "session-token"
    assert result["account_id"] == "account-123"
    assert session.password_body == {
        "username": "user@outlook.com",
        "password": "StrongPass123!",
    }
    assert session.closed is True
    sentinel = json.loads(session.create_headers["openai-sentinel-token"])
    assert sentinel["flow"] == "oauth_create_account"
    assert sentinel["c"] == "challenge-token"
    request_order = [url for method, url, _ in session.calls if method == "POST"]
    assert request_order.index(OPENAI_API_ENDPOINTS["register"]) < request_order.index(
        OPENAI_API_ENDPOINTS["validate_otp"]
    )
    assert any("协议注册完成" in line for line in logs)


def test_protocol_registration_accepts_current_chatgpt_otp_subjects():
    adapter = ChatGPTPlatform().build_protocol_mailbox_adapter()

    # Current messages are titled "Your temporary ChatGPT ... code" and may
    # not contain the old OpenAI brand keyword.
    assert adapter.otp_spec is not None
    assert adapter.otp_spec.keyword == ""


def test_protocol_session_result_prefers_browser_context_json():
    class _Cookies:
        def get(self, _key):
            return None

        def get_dict(self):
            return {"__Secure-next-auth.session-token": "cookie-1"}

    class _Runtime:
        def __init__(self):
            self.urls = []

        def fetch_json(self, url):
            self.urls.append(url)
            return {
                "accessToken": "header.payload.signature",
                "sessionToken": "session-browser",
                "account": {"id": "acc-browser"},
                "expires": "2026-12-31T00:00:00Z",
            }

    class _Session:
        def __init__(self):
            self.cookies = _Cookies()
            self.urls = []

        def get(self, url, **_kwargs):
            self.urls.append(url)
            raise AssertionError("browser session fetch succeeded; curl should not be called")

    session = _Session()
    worker = ChatGPTProtocolRegister(
        session=session,
        sentinel_runtime=False,
        otp_callback=lambda: "",
    )
    runtime = _Runtime()

    result = worker._session_result("user@example.com", "pass", runtime)

    assert runtime.urls == ["https://chatgpt.com/api/auth/session"]
    assert session.urls == []
    assert result["account_id"] == "acc-browser"
    assert result["session_token"] == "session-browser"
    assert result["cookies"]["__Secure-next-auth.session-token"] == "cookie-1"


def test_protocol_session_result_falls_back_to_curl_when_browser_returns_html():
    class _Cookies:
        def get(self, _key):
            return None

        def get_dict(self):
            return {"__Secure-next-auth.session-token": "cookie-1"}

    class _Runtime:
        def fetch_json(self, _url):
            raise RuntimeError("浏览器上下文返回 HTML 而非 JSON: <html>Just a moment</html>")

    class _Session:
        def __init__(self):
            self.cookies = _Cookies()
            self.urls = []

        def get(self, url, **_kwargs):
            self.urls.append(url)
            return _FakeResponse(
                payload={
                    "accessToken": "header.payload.signature",
                    "sessionToken": "session-curl",
                    "account": {"id": "acc-curl"},
                    "expires": "2026-12-31T00:00:00Z",
                }
            )

    session = _Session()
    logs = []
    worker = ChatGPTProtocolRegister(
        session=session,
        log_fn=logs.append,
        sentinel_runtime=False,
        otp_callback=lambda: "",
    )

    result = worker._session_result("user@example.com", "pass", _Runtime())

    assert session.urls == ["https://chatgpt.com/api/auth/session"]
    assert result["account_id"] == "acc-curl"
    assert result["session_token"] == "session-curl"
    assert any("回退协议请求" in message for message in logs)


def test_create_account_refreshes_about_page_and_retries_invalid_auth_step():
    class _Cookies:
        def get(self, _key):
            return None

    class _Session:
        def __init__(self):
            self.cookies = _Cookies()
            self.gets = []
            self.posts = 0

        def get(self, url, **_kwargs):
            self.gets.append(url)
            return _FakeResponse(payload={})

        def post(self, url, **_kwargs):
            self.posts += 1
            if self.posts == 1:
                return _FakeResponse(
                    payload={
                        "error": "invalid_auth_step: Invalid authorization step."
                    },
                    status_code=400,
                )
            return _FakeResponse(
                payload={
                    "continue_url": "https://chatgpt.com/api/auth/callback/openai?code=ok"
                }
            )

    session = _Session()
    worker = ChatGPTProtocolRegister(
        session=session,
        sentinel_runtime=False,
        otp_callback=lambda: "",
    )
    worker.sentinel = types.SimpleNamespace(
        build_headers=lambda device_id, flow: {"openai-sentinel-token": "token"}
    )
    about_url = "https://auth.openai.com/about-you?auth_page=abc"
    otp_url = "https://auth.openai.com/email-verification?auth_page=abc"

    result = worker._create_account(
        "Test Name",
        "2000-01-01",
        about_url,
        refresh_url=about_url,
        refresh_referer=otp_url,
    )

    assert result["continue_url"].endswith("/api/auth/callback/openai?code=ok")
    assert session.posts == 2
    assert session.gets == [about_url]


def test_sentinel_headers_delegate_to_browser_runtime_official_sdk():
    class _FakeRuntime:
        def __init__(self):
            self.device_ids = []
            self.flows = []

        def set_device_id(self, device_id):
            self.device_ids.append(device_id)

        def token_headers(self, flow):
            self.flows.append(flow)
            return {
                "openai-sentinel-token": json.dumps(
                    {
                        "p": "proof",
                        "t": "turnstile-proof",
                        "c": "challenge",
                        "id": "device-1",
                        "flow": flow,
                    },
                    separators=(",", ":"),
                ),
                "openai-sentinel-so-token": json.dumps(
                    {
                        "so": "observer-proof",
                        "c": "challenge",
                        "id": "device-1",
                        "flow": flow,
                    },
                    separators=(",", ":"),
                ),
            }

    client = OpenAISentinelClient(
        session=object(),
        user_agent="test-agent",
        use_browser_runtime=True,
    )
    runtime = _FakeRuntime()
    client._browser_runtime = runtime

    headers = client.build_headers("device-1", "oauth_create_account")

    assert runtime.device_ids == ["device-1"]
    assert runtime.flows == ["oauth_create_account"]
    assert set(headers) == {
        "openai-sentinel-token",
        "openai-sentinel-so-token",
    }
    token = json.loads(headers["openai-sentinel-token"])
    so_token = json.loads(headers["openai-sentinel-so-token"])
    assert token["t"] == "turnstile-proof"
    assert so_token["so"] == "observer-proof"


def test_sentinel_runtime_uses_camoufox_and_seeds_device_cookie(monkeypatch):
    events = []
    seeded = []

    class _Context:
        def add_cookies(self, cookies):
            seeded.extend(cookies)

    class _Page:
        url = "about:blank"

        def __init__(self):
            self.context = _Context()

    class _Browser:
        def new_page(self):
            return _Page()

    class _Camoufox:
        options = None

        def __init__(self, **options):
            type(self).options = options

        def __enter__(self):
            events.append("enter")
            return _Browser()

        def __exit__(self, *_args):
            events.append("exit")

    monkeypatch.setitem(
        sys.modules,
        "camoufox.sync_api",
        types.SimpleNamespace(Camoufox=_Camoufox),
    )

    runtime = _SentinelBrowserRuntime.create(
        object(),
        user_agent="unused-by-camoufox",
        proxy="http://name:pass@127.0.0.1:8080",
        device_id="device-xyz",
    )
    assert _Camoufox.options["headless"] is True
    assert _Camoufox.options["block_webrtc"] is True
    assert _Camoufox.options["geoip"] is True
    assert _Camoufox.options["firefox_user_prefs"]["media.gmp-manager.updateEnabled"] is False
    assert _Camoufox.options["firefox_user_prefs"]["browser.safebrowsing.update.enabled"] is False
    assert _Camoufox.options["proxy"] == {
        "server": "http://127.0.0.1:8080",
        "username": "name",
        "password": "pass",
    }
    assert {
        "name": "oai-did",
        "value": "device-xyz",
        "domain": "auth.openai.com",
        "path": "/",
    } in seeded

    observed = []

    def fake_browser_headers(page, flow, log):
        observed.append((page, flow))
        return {"openai-sentinel-token": "official-token"}

    monkeypatch.setattr(
        "platforms.chatgpt.browser_protocol_register._browser_sentinel_headers",
        fake_browser_headers,
    )
    runtime._page.url = "https://auth.openai.com/email-verification?auth_page=x"
    headers = runtime.token_headers("oauth_create_account")
    assert headers == {"openai-sentinel-token": "official-token"}
    assert observed[0][1] == "oauth_create_account"

    runtime.close()
    runtime.close()
    assert events.count("enter") == 1
    assert events.count("exit") == 1


def test_authorize_signup_retries_cloudflare_challenge_in_same_browser(monkeypatch):
    from platforms.chatgpt import browser_register

    logs = []
    results = [
        ("https://auth.openai.com/oauth/authorize?x=1", "challenge"),
        ("https://auth.openai.com/email-verification?auth_page=tok", "ready"),
    ]
    calls = {"n": 0}

    class _Page:
        url = "https://chatgpt.com/api/auth/csrf"

    runtime = _SentinelBrowserRuntime.__new__(_SentinelBrowserRuntime)
    runtime._page = _Page()
    runtime._log = logs.append

    def fake_wait(_timeout):
        item = results[calls["n"]]
        calls["n"] += 1
        return item

    runtime._wait_leave_authorize = fake_wait
    monkeypatch.setattr(browser_register, "_goto_with_retry", lambda *_a, **_k: None)

    final_url = runtime._authorize_signup("https://auth.openai.com/oauth/authorize?x=1")

    assert final_url == "https://auth.openai.com/email-verification?auth_page=tok"
    assert calls["n"] == 2
    assert any("重新加载授权页" in message for message in logs)


def test_authorize_signup_raises_transient_error_when_cloudflare_stuck(monkeypatch):
    from platforms.chatgpt import browser_register

    class _Page:
        url = "https://auth.openai.com/oauth/authorize?x=1"

    runtime = _SentinelBrowserRuntime.__new__(_SentinelBrowserRuntime)
    runtime._page = _Page()
    runtime._log = lambda _message: None
    runtime._wait_leave_authorize = lambda _timeout: (str(runtime._page.url), "challenge")
    monkeypatch.setattr(browser_register, "_goto_with_retry", lambda *_a, **_k: None)

    with pytest.raises(RuntimeError) as exc_info:
        runtime._authorize_signup("https://auth.openai.com/oauth/authorize?x=1")

    error = exc_info.value
    assert getattr(error, "mailbox_transient", False) is True
    assert "未提交密码/验证码" in str(error)
    assert "Cloudflare" in str(error)


def test_authorize_signup_rejects_bare_email_verification_without_auth_page(monkeypatch):
    from platforms.chatgpt import browser_register

    bare_url = "https://auth.openai.com/email-verification"

    class _Page:
        url = bare_url

    runtime = _SentinelBrowserRuntime.__new__(_SentinelBrowserRuntime)
    runtime._page = _Page()
    runtime._log = lambda _message: None
    runtime._wait_leave_authorize = lambda _timeout: (bare_url, "intermediate")
    monkeypatch.setattr(browser_register, "_goto_with_retry", lambda *_a, **_k: None)

    with pytest.raises(RuntimeError) as exc_info:
        runtime._authorize_signup("https://auth.openai.com/oauth/authorize?x=1")

    error = exc_info.value
    assert getattr(error, "mailbox_transient", False) is True
    assert "auth_page" in str(error)
    assert "未提交密码/验证码" in str(error)


def test_authorize_url_ready_requires_auth_page_or_password_entry():
    assert _SentinelBrowserRuntime._authorize_url_ready(
        "https://auth.openai.com/email-verification?auth_page=abc"
    )
    assert _SentinelBrowserRuntime._authorize_url_ready(
        "https://auth.openai.com/create-account/password?auth_page=abc"
    )
    assert _SentinelBrowserRuntime._authorize_url_ready(
        "https://auth.openai.com/about-you"
    )
    assert not _SentinelBrowserRuntime._authorize_url_ready(
        "https://auth.openai.com/email-verification"
    )
    assert not _SentinelBrowserRuntime._authorize_url_ready(
        "https://auth.openai.com/oauth/authorize?x=1"
    )


def test_sentinel_token_headers_retries_incomplete_token(monkeypatch):
    class _Page:
        url = "https://auth.openai.com/email-verification?auth_page=abc"

    runtime = _SentinelBrowserRuntime.__new__(_SentinelBrowserRuntime)
    runtime._page = _Page()
    runtime._log = lambda _message: None
    runtime._ensure_auth_page = lambda: None
    calls = {"n": 0}

    def fake_browser_headers(page, flow, log):
        calls["n"] += 1
        if calls["n"] < 3:
            raise RuntimeError("Browser Protocol Sentinel token 缺少字段: c")
        return {"openai-sentinel-token": "official-token"}

    monkeypatch.setattr(
        "platforms.chatgpt.browser_protocol_register._browser_sentinel_headers",
        fake_browser_headers,
    )
    monkeypatch.setattr("platforms.chatgpt.protocol_register.time.sleep", lambda _s: None)

    headers = runtime.token_headers("oauth_create_account")

    assert calls["n"] == 3
    assert headers == {"openai-sentinel-token": "official-token"}


def test_is_cloudflare_challenge_detects_just_a_moment_page():
    class _Page:
        url = "https://auth.openai.com/oauth/authorize?x=1"

        def title(self):
            return "Just a moment..."

        def evaluate(self, *_args):
            return "Checking your browser..."

    runtime = _SentinelBrowserRuntime.__new__(_SentinelBrowserRuntime)
    runtime._page = _Page()

    assert runtime._is_cloudflare_challenge() is True


def test_sentinel_runtime_blocks_only_heavy_and_analytics_requests():
    class _Route:
        def __init__(self):
            self.actions = []

        def abort(self):
            self.actions.append("abort")

        def continue_(self):
            self.actions.append("continue")

    class _Request:
        def __init__(self, url, resource_type):
            self.url = url
            self.resource_type = resource_type

    runtime = _SentinelBrowserRuntime.__new__(_SentinelBrowserRuntime)
    cases = [
        (_Request("https://auth-cdn.oaistatic.com/assets/app.js", "script"), "continue"),
        (_Request("https://cdn.oaistatic.com/assets/app.js", "script"), "abort"),
        (_Request("https://ab.chatgpt.com/api/events", "xhr"), "abort"),
        (_Request("https://api.statsig.com/v1/initialize", "xhr"), "abort"),
        (_Request("https://edgedl.me.gvt1.com/edgedl/widevine-cdm/foo.zip", "other"), "abort"),
        (_Request("https://update.googleapis.com/service/update2", "xhr"), "abort"),
        (_Request("https://statsig.com/v1/initialize", "xhr"), "abort"),
        (_Request("https://auth.openai.com/font.woff2", "font"), "abort"),
        (_Request("https://auth.openai.com/logo.png", "image"), "abort"),
        (_Request("https://challenges.cloudflare.com/cdn-cgi/challenge-platform/script.js", "script"), "continue"),
        (_Request("https://sentinel.openai.com/backend-api/sentinel/sdk.js", "script"), "continue"),
    ]
    for request, expected in cases:
        route = _Route()
        runtime._route_request(route, request)
        assert route.actions == [expected], (request.url, route.actions)


def test_sentinel_runtime_exports_browser_cookies_to_curl_session():
    set_calls = []

    class _Cookies:
        def set(self, name, value, domain="", path="/"):
            set_calls.append((name, value, domain, path))

    class _Context:
        def cookies(self):
            return [
                {"name": "__cf_bm", "value": "cf", "domain": ".openai.com", "path": "/"},
                {"name": "_cfuvid", "value": "cf2", "domain": ".openai.com", "path": "/"},
                {"name": "oai-did", "value": "device-1", "domain": "auth.openai.com", "path": "/"},
                {"name": "__Secure-next-auth.state", "value": "state", "domain": ".openai.com", "path": "/"},
            ]

    class _Page:
        def __init__(self):
            self.context = _Context()

    runtime = _SentinelBrowserRuntime.__new__(_SentinelBrowserRuntime)
    runtime._page = _Page()
    runtime._session = types.SimpleNamespace(cookies=_Cookies())

    runtime.export_cookies()

    assert set_calls == [
        ("__cf_bm", "cf", ".openai.com", "/"),
        ("_cfuvid", "cf2", ".openai.com", "/"),
        ("oai-did", "device-1", "auth.openai.com", "/"),
        ("__Secure-next-auth.state", "state", ".openai.com", "/"),
    ]


def test_sentinel_runtime_releases_failed_camoufox_startup(monkeypatch):
    events = []

    class _Camoufox:
        def __init__(self, **_options):
            pass

        def __enter__(self):
            events.append("enter")
            raise RuntimeError("Camoufox startup failed")

        def __exit__(self, *_args):
            events.append("exit")

    monkeypatch.setitem(
        sys.modules,
        "camoufox.sync_api",
        types.SimpleNamespace(Camoufox=_Camoufox),
    )

    try:
        _SentinelBrowserRuntime.create(
            object(), user_agent="unused-by-camoufox", proxy=None
        )
    except RuntimeError as exc:
        assert str(exc) == "Camoufox startup failed"
    else:
        raise AssertionError("expected Camoufox startup error")

    assert events == ["enter", "exit"]


def test_auth_asset_cache_reuses_and_sanitizes_headers(monkeypatch, tmp_path):
    from platforms.chatgpt import protocol_register as pr

    monkeypatch.setenv("CHATGPT_AUTH_ASSET_CACHE_DIR", str(tmp_path))
    url = "https://auth-cdn.oaistatic.com/assets/cache-roundtrip-test.js"
    pr._AUTH_ASSET_MEMORY.pop(url, None)

    class _Response:
        status = 200
        headers = {
            "content-type": "application/javascript",
            "content-encoding": "gzip",
            "content-length": "9",
            "set-cookie": "secret=1",
        }

        def body(self):
            return b"console.log(1);"

    class _Route:
        def __init__(self):
            self.fetch_calls = 0
            self.fulfilled = []

        def fetch(self, **_kwargs):
            self.fetch_calls += 1
            return _Response()

        def fulfill(self, **kwargs):
            self.fulfilled.append(kwargs)

        def continue_(self):
            pass

    runtime = pr._SentinelBrowserRuntime.__new__(pr._SentinelBrowserRuntime)
    route = _Route()
    assert runtime._fetch_cached_asset(route, url) is True
    assert route.fetch_calls == 1
    assert route.fulfilled[-1]["body"] == b"console.log(1);"
    headers = {key.lower() for key in route.fulfilled[-1]["headers"]}
    assert "content-encoding" not in headers
    assert "content-length" not in headers

    route2 = _Route()
    assert runtime._serve_cached_asset(route2, url) is True
    assert route2.fetch_calls == 0
    assert route2.fulfilled[-1]["body"] == b"console.log(1);"


def test_wait_and_validate_otp_resends_and_retries_wrong_code(monkeypatch):
    from platforms.chatgpt import protocol_register as pr

    class _Cookies:
        def get(self, _key):
            return None

    class _Session:
        cookies = _Cookies()

    codes = iter(["111111", "222222"])
    refreshes = []
    resends = []

    def otp_callback():
        return next(codes)

    otp_callback.refresh_before_ids = lambda: refreshes.append(1)

    worker = ChatGPTProtocolRegister(
        session=_Session(),
        sentinel_runtime=False,
        otp_callback=otp_callback,
    )

    calls = []

    def fake_validate(code, referer=""):
        calls.append((code, referer))
        if code == "111111":
            raise RuntimeError(
                "邮箱验证码校验失败: wrong_email_otp_code: Wrong code."
            )
        return {"continue_url": "/about-you"}

    worker._validate_otp = fake_validate
    worker._resend_otp = lambda url="": resends.append(url)
    monkeypatch.setattr(pr.time, "sleep", lambda _seconds: None)

    result = worker._wait_and_validate_otp(
        "https://auth.openai.com/email-verification?auth_page=abc"
    )

    assert result == {"continue_url": "/about-you"}
    assert calls == [
        ("111111", "https://auth.openai.com/email-verification?auth_page=abc"),
        ("222222", "https://auth.openai.com/email-verification?auth_page=abc"),
    ]
    assert refreshes == [1]
    assert resends == ["https://auth.openai.com/email-verification?auth_page=abc"]


def test_run_skips_create_account_when_otp_returns_external_url(monkeypatch):
    class _Cookies:
        def get(self, _key):
            return None

    class _Response:
        def __init__(self, url, payload=None, status_code=200):
            self.url = url
            self.payload = payload or {}
            self.status_code = status_code
            self.text = json.dumps(self.payload)

        def json(self):
            return self.payload

    class _Session:
        def __init__(self):
            self.cookies = _Cookies()
            self.gets = []
            self.posts = []

        def get(self, url, **kwargs):
            self.gets.append(url)
            return _Response(url, {})

        def post(self, url, **kwargs):
            self.posts.append((url, kwargs))
            raise AssertionError("create_account must not be called for external_url")

        def close(self):
            pass

    session = _Session()
    worker = ChatGPTProtocolRegister(
        session=session,
        sentinel_runtime=False,
        otp_callback=lambda: "123456",
    )
    monkeypatch.setattr(
        worker,
        "_initialize_signup",
        lambda email, browser_runtime=None: "https://auth.openai.com/create-account/password?auth_page=abc",
    )
    monkeypatch.setattr(
        worker,
        "_prepare_password_registration",
        lambda email, password, referer: "https://auth.openai.com/email-verification?auth_page=abc",
    )
    monkeypatch.setattr(
        worker,
        "_wait_and_validate_otp",
        lambda otp_page_url: {
            "page": {
                "type": "external_url",
                "payload": {
                    "url": "https://chatgpt.com/api/auth/callback/openai?code=ok"
                },
            }
        },
    )
    monkeypatch.setattr(
        worker,
        "_session_result",
        lambda email, password, browser_runtime=None: {
            "email": email,
            "password": password,
            "access_token": "token-ok",
        },
    )

    result = worker.run(email="new@example.com", password="Password123!")

    assert result["access_token"] == "token-ok"
    assert session.posts == []
    assert any(
        url == "https://chatgpt.com/api/auth/callback/openai?code=ok"
        for url in session.gets
    )


def test_oauth_callback_cookie_parser_and_telemetry_block():
    from platforms.chatgpt import protocol_register as pr

    cookies = pr._parse_set_cookie_header(
        "__Secure-next-auth.session-token=token123; Path=/; HttpOnly; Secure; SameSite=Lax",
        "https://chatgpt.com/api/auth/callback/openai",
    )
    assert cookies == [
        {
            "name": "__Secure-next-auth.session-token",
            "value": "token123",
            "domain": "chatgpt.com",
            "path": "/",
            "secure": True,
            "httpOnly": True,
            "sameSite": "Lax",
        }
    ]
    assert pr._is_telemetry_url("https://auth.openai.com/awe/api/v2/rum?x=1") is True
    assert pr._is_telemetry_url("https://chatgpt.com/ces/v1/rgstr") is True
    assert pr._is_telemetry_url("https://auth.openai.com/api/accounts/authorize/continue") is False
