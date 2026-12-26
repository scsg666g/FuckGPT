from __future__ import annotations

import pytest

from core.totp import (
    generate_secret,
    normalize_secret,
    provisioning_uri,
    remaining_seconds,
    totp_code,
)
from platforms.chatgpt.mfa import TotpSetupError, setup_totp


def test_totp_matches_rfc6238_sha1_vector():
    secret = "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ"
    assert totp_code(secret, at=59) == "287082"
    assert totp_code(secret, at=1111111109) == "081804"
    assert remaining_seconds(at=59) == 1
    generated = generate_secret()
    assert len(generated) == 32
    assert normalize_secret(generated.lower()) == generated
    uri = provisioning_uri(generated, "user@example.com")
    assert uri.startswith("otpauth://totp/")
    assert generated in uri
    with pytest.raises(ValueError):
        totp_code("")


def test_setup_totp_enrolls_activates_and_verifies():
    calls: list[tuple[str, str, dict | None]] = []
    state = {"enabled": False}

    def request(method, url, headers, payload):
        calls.append((method, url, payload))
        assert headers["authorization"] == "Bearer access-token"
        if url.endswith("/mfa_info"):
            return 200, {
                "mfa_enabled": state["enabled"],
                "factors": {"totp": {"id": "factor-1"}} if state["enabled"] else None,
            }, ""
        if url.endswith("/mfa/enroll"):
            return 200, {
                "secret": "JBSWY3DPEHPK3PXP",
                "session_id": "session-1",
                "factor": {"id": "factor-1"},
            }, ""
        if url.endswith("/activate_enrollment"):
            assert payload["session_id"] == "session-1"
            assert len(str(payload["code"])) == 6
            state["enabled"] = True
            return 200, {"success": True}, ""
        raise AssertionError(url)

    result = setup_totp(
        request,
        access_token="access-token",
        device_id="device-1",
        log=lambda _message: None,
    )
    assert result["totp_secret"] == "JBSWY3DPEHPK3PXP"
    assert result["totp_enabled"] is True
    assert result["mfa_enabled"] is True
    assert result["totp_pending_enrollment"] is None
    assert sum(1 for _m, url, _p in calls if url.endswith("/mfa/enroll")) == 1


def test_setup_totp_recovers_matching_pending_enrollment_without_reenroll():
    calls = []

    def request(method, url, headers, payload):
        calls.append(url)
        if url.endswith("/mfa_info"):
            return 200, {"mfa_enabled": True, "factors": {"totp": {"id": "factor-9"}}}, ""
        raise AssertionError(f"should not call {url}")

    result = setup_totp(
        request,
        access_token="token",
        device_id="device",
        pending={"secret": "JBSWY3DPEHPK3PXP", "session_id": "s1", "factor_id": "factor-9"},
    )
    assert result["totp_secret"] == "JBSWY3DPEHPK3PXP"
    assert not any(url.endswith("/mfa/enroll") for url in calls)


def test_setup_totp_refuses_when_already_enabled_without_matching_pending():
    def request(method, url, headers, payload):
        return 200, {"mfa_enabled": True, "factors": {"totp": {"id": "other-factor"}}}, ""

    with pytest.raises(RuntimeError, match="已启用 TOTP"):
        setup_totp(request, access_token="token", device_id="device")


def test_setup_totp_confirms_activation_when_response_lost_and_preserves_pending_on_failure():
    state = {"enabled": False, "activations": 0}

    def request(method, url, headers, payload):
        if url.endswith("/mfa_info"):
            return 200, {
                "mfa_enabled": state["enabled"],
                "factors": {"totp": {"id": "factor-1"}} if state["enabled"] else None,
            }, ""
        if url.endswith("/mfa/enroll"):
            return 200, {
                "secret": "JBSWY3DPEHPK3PXP", "session_id": "session-1", "factor": {"id": "factor-1"},
            }, ""
        if url.endswith("/activate_enrollment"):
            state["activations"] += 1
            state["enabled"] = True
            raise TimeoutError("response lost")
        raise AssertionError(url)

    result = setup_totp(request, access_token="token", device_id="device")
    assert result["totp_enabled"] is True
    assert result["totp_secret"] == "JBSWY3DPEHPK3PXP"

    def failing_request(method, url, headers, payload):
        if url.endswith("/mfa_info"):
            return 200, {"mfa_enabled": False}, ""
        if url.endswith("/mfa/enroll"):
            return 200, {
                "secret": "JBSWY3DPEHPK3PXP", "session_id": "session-1", "factor": {"id": "factor-1"},
            }, ""
        if url.endswith("/activate_enrollment"):
            return 500, {"error": {"code": "boom", "message": "failed"}}, "failed"
        raise AssertionError(url)

    with pytest.raises(TotpSetupError) as caught:
        setup_totp(failing_request, access_token="token", device_id="device")
    assert caught.value.pending == {
        "secret": "JBSWY3DPEHPK3PXP",
        "session_id": "session-1",
        "factor_id": "factor-1",
    }


def test_protocol_registration_does_not_bind_totp_on_signup_session(monkeypatch):
    from platforms.chatgpt.protocol_register import ChatGPTProtocolRegister

    worker = ChatGPTProtocolRegister(
        otp_callback=lambda: "123456",
        sentinel_runtime=False,
        enable_2fa=True,
    )

    class _Response:
        status_code = 200
        text = ""

    class _Session:
        def get(self, *args, **kwargs):
            return _Response()

        def request(self, *args, **kwargs):
            return _Response()

    worker.session = _Session()
    monkeypatch.setattr(worker, "_browser_runtime", lambda: None)
    monkeypatch.setattr(worker, "_initialize_signup", lambda email, browser_runtime=None: "https://auth.openai.com/email-verification")
    monkeypatch.setattr(worker, "_prepare_password_registration", lambda email, password, url: url)
    monkeypatch.setattr(worker, "_validate_otp", lambda code, url: {"continue_url": "/about-you"})
    monkeypatch.setattr(worker, "_create_account", lambda *args, **kwargs: {"continue_url": ""})
    monkeypatch.setattr(
        worker,
        "_session_result",
        lambda email, password, runtime=None: {
            "email": email,
            "password": password,
            "access_token": "signup-token",
            "account_id": "acct-1",
        },
    )
    result = worker.run(email="inline@example.com", password="Secret123!")
    assert result["access_token"] == "signup-token"
    assert "totp_secret" not in result
