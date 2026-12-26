from __future__ import annotations

from services import mailbox_recovery as recovery

EMAIL = "recovery-relogin@example.com"


class _FakeSentinel:
    def close(self) -> None:
        pass


class _FakeMailbox:
    pass


class _FakeMailboxStore:
    def resolve_mailbox_for_address(self, **_kwargs):
        return _FakeMailbox(), object(), {}


def _patch_recovery(monkeypatch, roles, login_handler, reset_handler):
    calls: list[tuple[str, str, dict]] = []
    saved: list[dict] = []
    bound: list[dict] = []
    role_iter = iter(roles)

    class _FakeWorker:
        def __init__(self, role: str):
            self.role = role
            self.sentinel = _FakeSentinel()

        def login_existing(self, **kwargs):
            calls.append(("login", self.role, kwargs))
            return login_handler(self.role, kwargs)

        def reset_password_existing(self, **kwargs):
            calls.append(("reset", self.role, kwargs))
            return reset_handler(self.role, kwargs)

    def fake_new_worker(_proxy, _log):
        return _FakeWorker(next(role_iter))

    monkeypatch.setattr(recovery, "get_recoverable_resource", lambda resource_id: {
        "resource_id": int(resource_id),
        "email": EMAIL,
        "provider_name": "api_mailbox",
    })
    monkeypatch.setattr(recovery, "MailboxStore", _FakeMailboxStore)
    monkeypatch.setattr(recovery, "generate_recovery_password", lambda: "NewPass1234#")
    monkeypatch.setattr(recovery, "_new_login_worker", fake_new_worker)
    monkeypatch.setattr(recovery, "_close_worker", lambda _worker: None)
    monkeypatch.setattr(recovery, "_make_otp_callback", lambda *_a, **_k: lambda: "123456")
    monkeypatch.setattr(
        recovery,
        "_save_recovered_account",
        lambda **kwargs: saved.append(kwargs) or (353, True),
    )
    monkeypatch.setattr(
        recovery,
        "_bind_recovered_account",
        lambda resource_id, account_id, email: bound.append(
            {"resource_id": resource_id, "account_id": account_id, "email": email}
        ),
    )
    return calls, saved, bound


def test_recovery_relogins_with_new_password_after_reset(monkeypatch):
    def reset(role, kwargs):
        if role == "a_reset":
            raise RuntimeError("invalid_auth_step: Invalid authorization step.")
        return {"ok": True}

    def login(role, kwargs):
        if role == "b_initial":
            assert kwargs.get("password") == ""
            return {
                "ok": True,
                "email": EMAIL,
                "account_id": "acct-1",
                "access_token": "old-token",
                "registration_auth_mode": "email_otp",
                "totp_secret": "SECRET123",
                "totp_enabled": True,
                "mfa_enabled": True,
                "totp_setup_status": "succeeded",
                "profile": {"id": "acct-1", "email": EMAIL},
            }
        if role == "b_relogin":
            assert kwargs.get("password") == "NewPass1234#"
            assert kwargs.get("totp_secret") == "SECRET123"
            assert kwargs.get("enable_2fa") is False
            return {
                "ok": True,
                "email": EMAIL,
                "account_id": "acct-1",
                "access_token": "new-token",
                "registration_auth_mode": "password_totp",
                "totp_enabled": True,
                "mfa_enabled": True,
                "totp_setup_status": "already_enabled",
                "profile": {"id": "acct-1", "email": EMAIL},
            }
        raise AssertionError(f"unexpected login role: {role}")

    calls, saved, bound = _patch_recovery(
        monkeypatch,
        ["a_reset", "b_initial", "b_reset", "b_relogin"],
        login,
        reset,
    )
    result = recovery.recover_pending_mailbox(999, enable_2fa=True, otp_timeout=30)

    assert result["ok"] is True
    assert result["password_saved"] is True
    assert saved and saved[0]["password"] == "NewPass1234#"
    assert saved[0]["result"]["access_token"] == "new-token"
    assert saved[0]["result"]["totp_secret"] == "SECRET123"
    assert bound == [{"resource_id": 999, "account_id": 353, "email": EMAIL}]
    assert "relogin_after_reset_password:ok" in result["steps"]
    assert any(kind == "login" and role == "b_relogin" for kind, role, _ in calls)


def test_recovery_does_not_save_stale_token_when_relogin_fails(monkeypatch):
    def reset(role, kwargs):
        if role == "a_reset":
            raise RuntimeError("invalid_auth_step")
        return {"ok": True}

    def login(role, kwargs):
        if role == "b_initial":
            return {
                "ok": True,
                "email": EMAIL,
                "account_id": "acct-1",
                "access_token": "old-token",
                "registration_auth_mode": "email_otp",
                "totp_secret": "SECRET123",
                "totp_enabled": True,
                "mfa_enabled": True,
                "totp_setup_status": "succeeded",
            }
        raise RuntimeError("relogin failed")

    calls, saved, bound = _patch_recovery(
        monkeypatch,
        ["a_reset", "b_initial", "b_reset", "b_relogin", "b_relogin_otp"],
        login,
        reset,
    )
    result = recovery.recover_pending_mailbox(999, enable_2fa=True, otp_timeout=30)

    assert result["ok"] is False
    assert result["password_saved"] is True
    assert saved == []
    assert bound == []
    assert "重新登录" in result["error"]
    assert any(kind == "login" and role == "b_relogin_otp" for kind, role, _ in calls)
