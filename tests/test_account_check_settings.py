from __future__ import annotations

from sqlmodel import Session

from application.tasks import _run_single_account_check
from core.account_check_settings import INVALID_CHECK_LIMIT, get_account_check_settings
from core.account_graph import patch_account_graph
from core.base_platform import Account
from core.db import AccountModel, AccountStatusModel, engine, save_account


def _account_id() -> int:
    model = save_account(Account(platform="chatgpt", email="validity-settings@test.com", password="secret"))
    return int(model.id or 0)


def test_account_check_settings_are_safe_by_default():
    settings = get_account_check_settings()
    assert settings.enabled is False
    assert settings.concurrency == 2
    assert settings.proxy_mode == "direct"
    assert settings.invalid_check_limit == 2


def test_invalid_attempts_stop_at_two_and_valid_result_resets(monkeypatch):
    account_id = _account_id()

    class FakePlatform:
        def __init__(self, config=None):
            self.config = config

        def check_valid(self, account):
            return False

        def get_last_check_overview(self):
            return {}

    monkeypatch.setattr("application.tasks.get", lambda _platform: FakePlatform)
    for expected in (1, INVALID_CHECK_LIMIT):
        _run_single_account_check(account_id, track_invalid_attempt=True)
        with Session(engine) as session:
            status = session.get(AccountStatusModel, account_id)
            assert status.invalid_check_count == expected

    with Session(engine) as session:
        model = session.get(AccountModel, account_id)
        patch_account_graph(session, model, summary_updates={"valid": True})
        session.commit()
        status = session.get(AccountStatusModel, account_id)
        assert status.invalid_check_count == 0


def test_manual_invalid_check_does_not_consume_automatic_budget(monkeypatch):
    account_id = _account_id()

    class FakePlatform:
        def __init__(self, config=None):
            self.config = config

        def check_valid(self, account):
            return False

        def get_last_check_overview(self):
            return {}

    monkeypatch.setattr("application.tasks.get", lambda _platform: FakePlatform)
    _run_single_account_check(account_id, track_invalid_attempt=False)
    with Session(engine) as session:
        assert session.get(AccountStatusModel, account_id).invalid_check_count == 0


def test_network_error_does_not_mark_account_invalid(monkeypatch):
    account_id = _account_id()

    class FakePlatform:
        def __init__(self, config=None):
            self.config = config

        def check_valid(self, account):
            raise TimeoutError("network timeout")

    monkeypatch.setattr("application.tasks.get", lambda _platform: FakePlatform)
    try:
        _run_single_account_check(account_id, track_invalid_attempt=True)
    except TimeoutError:
        pass
    else:
        raise AssertionError("timeout should propagate as an error")
    with Session(engine) as session:
        status = session.get(AccountStatusModel, account_id)
        assert status.invalid_check_count == 0
        assert status.validity_status == "unknown"


def test_authentication_rejection_is_an_explicit_invalid_result(monkeypatch):
    from core.base_platform import RegisterConfig
    from platforms.chatgpt.plugin import ChatGPTPlatform
    from platforms.chatgpt import subscription

    class Response:
        status_code = 401

    error = RuntimeError("unauthorized")
    error.response = Response()
    monkeypatch.setattr(subscription, "fetch_subscription_status_details", lambda *args, **kwargs: (_ for _ in ()).throw(error))

    plugin = ChatGPTPlatform.__new__(ChatGPTPlatform)
    plugin.config = RegisterConfig(extra={"disable_proxy_pool": True, "raise_check_errors": True})
    plugin.mailbox = None
    account = type("AccountStub", (), {"token": "bad", "region": "", "user_id": "", "extra": {}})()

    assert plugin.check_valid(account) is False
    assert plugin.get_last_check_overview()["check_source"] == "authentication"


def test_token_revoked_is_classified_separately_and_not_counted(monkeypatch):
    from core.base_platform import RegisterConfig
    from platforms.chatgpt.plugin import ChatGPTPlatform
    from platforms.chatgpt import subscription

    class Response:
        status_code = 401

        def json(self):
            return {"code": "token_revoked", "message": "Encountered invalidated oauth token"}

    error = RuntimeError("unauthorized")
    error.response = Response()
    monkeypatch.setattr(
        subscription,
        "fetch_subscription_status_details",
        lambda *args, **kwargs: (_ for _ in ()).throw(error),
    )
    plugin = ChatGPTPlatform.__new__(ChatGPTPlatform)
    plugin.config = RegisterConfig(extra={"disable_proxy_pool": True, "raise_check_errors": True})
    plugin.mailbox = None
    account = type("AccountStub", (), {"token": "bad", "region": "", "user_id": "", "extra": {}})()

    assert plugin.check_valid(account) is False
    overview = plugin.get_last_check_overview()
    assert overview["failure_code"] == "token_revoked"
    assert "重新登录" in overview["check_error"]

    account_id = _account_id()

    class FakePlatform:
        def __init__(self, config=None):
            self.config = config

        def check_valid(self, account):
            return False

        def get_last_check_overview(self):
            return dict(overview)

    monkeypatch.setattr("application.tasks.get", lambda _platform: FakePlatform)
    _run_single_account_check(account_id, track_invalid_attempt=True)
    with Session(engine) as session:
        status = session.get(AccountStatusModel, account_id)
        assert status.validity_status == "invalid"
        assert status.invalid_check_count == 0
        assert "token_revoked" in status.last_error


def test_check_valid_falls_back_to_previous_access_token(monkeypatch):
    from core.base_platform import RegisterConfig
    from platforms.chatgpt.plugin import ChatGPTPlatform
    from platforms.chatgpt import subscription

    class Response:
        status_code = 401

        def json(self):
            return {"code": "token_revoked", "message": "Encountered invalidated oauth token"}

    seen: list[str] = []

    def fake_fetch(account, proxy=None, timeout=20):
        seen.append(account.access_token)
        if account.access_token == "revoked":
            error = RuntimeError("unauthorized")
            error.response = Response()
            raise error
        return {
            "status": "free",
            "source": "backend-api/wham/usage",
            "me": {"email": "backup@example.com"},
            "usage": {"plan_type": "free"},
        }

    monkeypatch.setattr(subscription, "fetch_subscription_status_details", fake_fetch)
    plugin = ChatGPTPlatform.__new__(ChatGPTPlatform)
    plugin.config = RegisterConfig(extra={"disable_proxy_pool": True, "raise_check_errors": True})
    plugin.mailbox = None
    account = type(
        "AccountStub",
        (),
        {
            "token": "revoked",
            "region": "",
            "user_id": "",
            "extra": {"access_token": "revoked", "access_token_previous": "working"},
        },
    )()

    assert plugin.check_valid(account) is True
    assert seen == ["revoked", "working"]
    assert plugin.get_last_recovered_access_token() == "working"


def test_patch_account_graph_preserves_previous_access_token():
    from sqlmodel import select

    from core.db import AccountAuthCredentialModel

    model = save_account(
        Account(
            platform="chatgpt",
            email="backup-token@test.com",
            password="Secret123!",
            token="old-token",
            extra={"access_token": "old-token"},
        )
    )
    account_id = int(model.id or 0)
    with Session(engine) as session:
        model = session.get(AccountModel, account_id)
        patch_account_graph(
            session,
            model,
            credential_updates={"access_token": "new-token"},
            replace_credential_keys={"access_token", "accessToken"},
        )
        session.commit()
        credentials = {
            row.key: row.value
            for row in session.exec(
                select(AccountAuthCredentialModel).where(
                    AccountAuthCredentialModel.account_id == account_id
                )
            ).all()
        }
    assert credentials["access_token"] == "new-token"
    assert credentials["access_token_previous"] == "old-token"
