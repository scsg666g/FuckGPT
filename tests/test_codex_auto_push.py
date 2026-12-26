from __future__ import annotations

import threading
from datetime import datetime, timedelta, timezone

import pytest
from sqlmodel import Session, select

from application import tasks as tasks_module
from application.account_pushes import AccountPushService
from application.provider_settings import (
    CPA_PUSH_BATCH_DELAY_KEY,
    CPA_PUSH_BATCH_SIZE_KEY,
    CPA_PUSH_INTERVAL_KEY,
    ProviderSettingsService,
)
from core.base_platform import Account
from core.db import (
    AccountPushDeliveryModel,
    AccountSecurityProfileModel,
    TaskModel,
    engine,
    save_account,
)
from core.lifecycle import LifecycleManager
from domain.accounts import AccountExportSelection
from domain.actions import ActionExecutionResult
from infrastructure.account_push_deliveries_repository import AccountPushDeliveriesRepository
from infrastructure.provider_definitions_repository import ProviderDefinitionsRepository
from infrastructure.provider_settings_repository import ProviderSettingsRepository


class _FakeLogger:
    def __init__(self, task_id: str = "oauth-task"):
        self.task_id = task_id
        self.events = []
        self.result_data = None
        self.finished = None
        self.cancel_requested = False

    def log(self, message, **kwargs):
        self.events.append(("log", message, kwargs))

    def record_error(self, error):
        self.events.append(("error", error, {}))

    def record_success(self):
        self.events.append(("success", "", {}))

    def set_result_data(self, data):
        self.result_data = data

    def set_progress(self, current, total):
        self.events.append(("progress", current, {"total": total}))

    def is_cancel_requested(self):
        return self.cancel_requested

    def set_subtask(self, subtask_id, label=""):
        self.events.append(("subtask", subtask_id, {"label": label}))

    def clear_subtask(self):
        self.events.append(("clear_subtask", "", {}))

    def finish(self, status, *, error=""):
        self.finished = (status, error)


def _configure_nvtokens(*, auto_push: bool, enabled: bool = True) -> None:
    ProviderDefinitionsRepository().ensure_seeded()
    ProviderSettingsRepository().save(
        setting_id=None,
        provider_type="push",
        provider_key="nvtokens",
        display_name="NexusVault",
        auth_mode="apikey",
        enabled=enabled,
        is_default=True,
        config={
            "nvtokens_endpoint": "https://nvtokens.test/api/inventory/cards/import",
            "nvtokens_payload_format": "sub2api",
            "nvtokens_auto_push_after_codex_oauth": "true" if auto_push else "false",
        },
        auth={"nvtokens_api_key": "test-key"},
        metadata={},
    )


def _configure_cpa(
    *, auto_push: bool, enabled: bool = True, interval: str = "0", batch_size: str = "0", batch_delay: str = "0",
) -> None:
    ProviderDefinitionsRepository().ensure_seeded()
    ProviderSettingsRepository().save(
        setting_id=None,
        provider_type="push",
        provider_key="cpa",
        display_name="CPA（CLIProxyAPI）",
        auth_mode="bearer",
        enabled=enabled,
        is_default=True,
        config={
            "cpa_api_url": "http://127.0.0.1:8317",
            "cpa_auto_push_after_codex_oauth": "true" if auto_push else "false",
            CPA_PUSH_INTERVAL_KEY: interval,
            CPA_PUSH_BATCH_SIZE_KEY: batch_size,
            CPA_PUSH_BATCH_DELAY_KEY: batch_delay,
        },
        auth={"cpa_api_key": "management-secret"},
        metadata={},
    )


def _create_account(email: str = "oauth@example.com"):
    return save_account(Account(
        platform="chatgpt",
        email=email,
        password="Password123!",
        extra={
            "codex_account_id": "example-account",
            "codex_access_token": "codex-access",
            "codex_refresh_token": "codex-refresh",
        },
    ))


def test_scheduled_cpa_push_uses_existing_delivery_checks_and_stops_at_zero(monkeypatch):
    _configure_cpa(auto_push=False)
    lifecycle = LifecycleManager()
    manual = _create_account("manual@example.com")
    automatic = _create_account("scheduled@example.com")
    other = _create_account("other-target@example.com")
    failed = _create_account("failed@example.com")
    deliveries = AccountPushDeliveriesRepository()
    for account, target in ((other, "nvtokens"), (failed, "cpa")):
        deliveries.mark_pending([account.id], target_key=target, target_label=target, payload_format="codex")
        deliveries.record_results([{"account_id": account.id, "ok": account.id == other.id}], target_key=target)

    uploads = []

    def post(url, *, headers, content, timeout):
        uploads.append(url)
        assert headers["authorization"] == "Bearer management-secret"
        return type("Response", (), {"status_code": 200})()

    monkeypatch.setattr("providers.push.cpa.httpx.post", post)

    def queued():
        with Session(engine) as session:
            return session.exec(select(TaskModel).where(TaskModel.type == tasks_module.TASK_TYPE_ACCOUNT_PUSH)).all()

    lifecycle._schedule_cpa_push(10)
    assert queued() == []
    _configure_cpa(auto_push=False, interval="2")
    lifecycle._schedule_cpa_push(11)
    lifecycle._schedule_cpa_push(12)
    assert queued() == []
    lifecycle._schedule_cpa_push(13)
    lifecycle._schedule_cpa_push(15)
    task, = queued()
    payload = task.get_payload()
    assert payload["account_ids"] == [manual.id, automatic.id]
    assert payload["target_key"] == "cpa"

    AccountPushService().push_accounts(AccountExportSelection(platform="chatgpt", ids=[manual.id]), target_key="cpa")
    logger = _FakeLogger()
    tasks_module._execute_account_push_task(payload, logger)
    assert logger.finished == (tasks_module.TASK_STATUS_SUCCEEDED, "")
    assert [row["account_id"] for row in logger.result_data["results"]] == [automatic.id]
    assert len(uploads) == 2
    with Session(engine) as session:
        pushed = session.exec(select(AccountPushDeliveryModel).where(
            AccountPushDeliveryModel.account_id == automatic.id,
            AccountPushDeliveryModel.target_key == "cpa",
        )).one()
        assert pushed.status == "success"

    _configure_cpa(auto_push=False, interval="0")
    logger = _FakeLogger()
    tasks_module._execute_account_push_task(payload, logger)
    assert logger.result_data["results"] == []
    assert len(uploads) == 2


@pytest.mark.parametrize("key", [CPA_PUSH_INTERVAL_KEY, CPA_PUSH_BATCH_SIZE_KEY, CPA_PUSH_BATCH_DELAY_KEY])
def test_cpa_schedule_fields_reject_fractional_values(key):
    _configure_cpa(auto_push=False)
    with pytest.raises(ValueError, match="非负整数"):
        ProviderSettingsService().save_setting({
            "provider_type": "push", "provider_key": "cpa", "config": {key: "1.5"},
        })


def test_scheduled_cpa_push_waits_for_active_registration_task():
    _configure_cpa(auto_push=False, interval="2")
    register_task = tasks_module.create_register_task(
        {"platform": "chatgpt", "count": 1, "concurrency": 1, "extra": {}}
    )
    register_task_id = str(register_task["id"])
    account = save_account(Account(
        platform="chatgpt",
        email="pending-registration@example.com",
        password="Password123!",
        extra={"security_raw": {"registration_task_id": register_task_id}},
    ))
    lifecycle = LifecycleManager()
    lifecycle._schedule_cpa_push(0)
    lifecycle._schedule_cpa_push(2)
    with Session(engine) as session:
        queued = session.exec(
            select(TaskModel).where(TaskModel.type == tasks_module.TASK_TYPE_ACCOUNT_PUSH)
        ).all()
        assert queued == []

    with Session(engine) as session:
        task = session.get(TaskModel, register_task_id)
        task.status = tasks_module.TASK_STATUS_SUCCEEDED
        task.finished_at = datetime.now(timezone.utc)
        session.add(task)
        session.commit()

    lifecycle._schedule_cpa_push(4)
    with Session(engine) as session:
        task, = session.exec(
            select(TaskModel).where(TaskModel.type == tasks_module.TASK_TYPE_ACCOUNT_PUSH)
        ).all()
        assert task.get_payload()["account_ids"] == [account.id]


def test_registration_task_marker_is_persisted_and_cleared():
    account = save_account(Account(
        platform="chatgpt",
        email="marker-clear@example.com",
        password="Password123!",
        extra={"security_raw": {"registration_task_id": "task_marker"}},
    ))
    with Session(engine) as session:
        profile = session.get(AccountSecurityProfileModel, account.id)
        assert profile.get_raw()["registration_task_id"] == "task_marker"
    tasks_module._clear_account_registration_task(account.id)
    with Session(engine) as session:
        profile = session.get(AccountSecurityProfileModel, account.id)
        assert "registration_task_id" not in profile.get_raw()


@pytest.mark.parametrize("delay", [0, 5])
def test_scheduled_cpa_push_batches_wait_after_completion(monkeypatch, delay):
    _configure_cpa(auto_push=False, interval="60", batch_size="2", batch_delay=str(delay))
    first, second, third = [_create_account(f"batch-{i}@example.com") for i in range(3)]
    lifecycle = LifecycleManager()
    finished_at = datetime(2026, 1, 1, tzinfo=timezone.utc)
    wall_time = finished_at
    monkeypatch.setattr("core.lifecycle._utcnow", lambda: wall_time)

    def queued():
        with Session(engine) as session:
            return session.exec(select(TaskModel).order_by(TaskModel.created_at)).all()

    lifecycle._schedule_cpa_push(0)
    lifecycle._schedule_cpa_push(60)
    lifecycle._schedule_cpa_push(61)
    batch, = queued()
    assert batch.get_payload()["account_ids"] == [first.id, second.id]
    deliveries = AccountPushDeliveriesRepository()
    deliveries.mark_pending([first.id, second.id], target_key="cpa", target_label="CPA", payload_format="codex")
    with Session(engine) as session:
        model = session.get(TaskModel, batch.id)
        model.status = tasks_module.TASK_STATUS_SUCCEEDED
        model.finished_at = finished_at
        session.commit()
    if delay:
        wall_time = finished_at + timedelta(seconds=delay - 1)
        lifecycle._schedule_cpa_push(62 + delay - 1)
        assert len(queued()) == 1
    wall_time = finished_at + timedelta(seconds=delay)
    lifecycle._schedule_cpa_push(62 + delay)
    assert [task.get_payload()["account_ids"] for task in queued()] == [[first.id, second.id], [third.id]]


def test_zero_batch_size_has_no_previous_fifty_account_cap():
    _configure_cpa(auto_push=False, interval="2")
    ids = [_create_account(f"all-{i}@example.com").id for i in range(51)]
    lifecycle = LifecycleManager()
    lifecycle._schedule_cpa_push(0)
    lifecycle._schedule_cpa_push(2)
    with Session(engine) as session:
        task = session.exec(select(TaskModel)).one()
        assert task.get_payload()["account_ids"] == ids


def test_nvtokens_auto_push_toggle_defaults_to_false():
    ProviderDefinitionsRepository().ensure_seeded()
    definition = ProviderDefinitionsRepository().get_by_key("push", "nvtokens")
    field = next(
        item
        for item in definition.get_fields()
        if item.get("key") == "nvtokens_auto_push_after_codex_oauth"
    )
    assert field["type"] == "toggle"
    assert field["default_value"] == "false"


def test_cpa_auto_push_toggle_and_task_payload():
    ProviderDefinitionsRepository().ensure_seeded()
    definition = ProviderDefinitionsRepository().get_by_key("push", "cpa")
    field = next(
        item
        for item in definition.get_fields()
        if item.get("key") == "cpa_auto_push_after_codex_oauth"
    )
    assert field["type"] == "toggle"
    assert field["default_value"] == "false"
    assert tasks_module.enqueue_cpa_push_after_codex_oauth(1)["reason"] == "target_disabled"

    _configure_cpa(auto_push=False)
    assert tasks_module.enqueue_cpa_push_after_codex_oauth(1)["reason"] == "auto_push_disabled"

    _configure_cpa(auto_push=True)
    outcome = tasks_module.enqueue_cpa_push_after_codex_oauth(42)
    assert outcome["enqueued"] is True

    with Session(engine) as session:
        queued = session.exec(select(TaskModel)).one()
        assert queued.type == tasks_module.TASK_TYPE_ACCOUNT_PUSH
        assert queued.get_payload() == {
            "platform": "chatgpt",
            "account_ids": [42],
            "target_key": "cpa",
            "payload_format": "codex",
            "source": "codex_oauth",
        }


def test_codex_auto_push_only_enqueues_when_enabled_and_configured():
    assert tasks_module.enqueue_nvtokens_push_after_codex_oauth(1)["reason"] == "target_disabled"

    _configure_nvtokens(auto_push=False)
    assert tasks_module.enqueue_nvtokens_push_after_codex_oauth(1)["reason"] == "auto_push_disabled"

    _configure_nvtokens(auto_push=True)
    outcome = tasks_module.enqueue_nvtokens_push_after_codex_oauth(42)
    assert outcome["enqueued"] is True

    with Session(engine) as session:
        queued = session.exec(select(TaskModel)).one()
        assert queued.type == tasks_module.TASK_TYPE_ACCOUNT_PUSH
        assert queued.status == tasks_module.TASK_STATUS_PENDING
        assert queued.get_payload() == {
            "platform": "chatgpt",
            "account_ids": [42],
            "target_key": "nvtokens",
            "payload_format": "codex",
            "source": "codex_oauth",
        }
    assert tasks_module._task_account_keys(
        tasks_module.TASK_TYPE_ACCOUNT_PUSH,
        {"account_ids": [42], "source": "codex_oauth"},
    ) == []
    assert tasks_module._task_account_keys(
        tasks_module.TASK_TYPE_ACCOUNT_PUSH,
        {"account_ids": [42], "source": "manual"},
    ) == ["account:42"]


def test_account_push_task_reuses_service_with_strict_codex_format(monkeypatch):
    captured = {}

    class FakePushService:
        def push_accounts(self, selection, *, target_key, payload_format):
            captured.update(
                platform=selection.platform,
                ids=selection.ids,
                target_key=target_key,
                payload_format=payload_format,
            )
            return {
                "ok": True,
                "succeeded": 1,
                "failed": 0,
                "results": [{"account_id": 7, "ok": True, "error": ""}],
            }

    monkeypatch.setattr("application.account_pushes.AccountPushService", FakePushService)
    logger = _FakeLogger()
    tasks_module._execute_account_push_task(
        {
            "platform": "chatgpt",
            "account_ids": [7],
            "target_key": "nvtokens",
            "payload_format": "codex",
            "source": "codex_oauth",
        },
        logger,
    )

    assert captured == {
        "platform": "chatgpt",
        "ids": [7],
        "target_key": "nvtokens",
        "payload_format": "codex",
    }
    assert logger.finished == (tasks_module.TASK_STATUS_SUCCEEDED, "")


def test_account_push_task_does_not_start_after_cancellation(monkeypatch):
    service_created = []

    class FakePushService:
        def __init__(self):
            service_created.append(True)

    monkeypatch.setattr("application.account_pushes.AccountPushService", FakePushService)
    logger = _FakeLogger()
    logger.cancel_requested = True

    tasks_module._execute_account_push_task(
        {
            "platform": "chatgpt",
            "account_ids": [7],
            "target_key": "nvtokens",
            "payload_format": "codex",
        },
        logger,
    )

    assert service_created == []
    assert logger.finished == (tasks_module.TASK_STATUS_CANCELLED, "任务已取消")


def test_account_push_task_stays_cancelled_when_cancelled_during_remote_call(monkeypatch):
    logger = _FakeLogger()

    class FakePushService:
        def push_accounts(self, selection, *, target_key, payload_format):
            logger.cancel_requested = True
            return {
                "ok": True,
                "succeeded": 1,
                "failed": 0,
                "results": [{"account_id": 7, "ok": True, "error": ""}],
            }

    monkeypatch.setattr("application.account_pushes.AccountPushService", FakePushService)

    tasks_module._execute_account_push_task(
        {
            "platform": "chatgpt",
            "account_ids": [7],
            "target_key": "nvtokens",
            "payload_format": "codex",
        },
        logger,
    )

    assert logger.finished == (tasks_module.TASK_STATUS_CANCELLED, "任务已取消")
    assert logger.result_data is None
    assert not any(event[0] == "success" for event in logger.events)


def test_account_push_task_stays_cancelled_when_remote_call_raises_after_cancellation(monkeypatch):
    logger = _FakeLogger()

    class FakePushService:
        def push_accounts(self, selection, *, target_key, payload_format):
            logger.cancel_requested = True
            raise RuntimeError("remote disconnected")

    monkeypatch.setattr("application.account_pushes.AccountPushService", FakePushService)

    tasks_module._execute_account_push_task(
        {
            "platform": "chatgpt",
            "account_ids": [7],
            "target_key": "nvtokens",
            "payload_format": "codex",
        },
        logger,
    )

    assert logger.finished == (tasks_module.TASK_STATUS_CANCELLED, "任务已取消")
    assert not any(event[0] == "error" for event in logger.events)


def test_platform_oauth_stays_successful_when_auto_push_enqueue_fails(monkeypatch):
    _configure_nvtokens(auto_push=True)
    monkeypatch.setattr(
        tasks_module,
        "_execute_runtime_action_with_worker_proxy",
        lambda **kwargs: ActionExecutionResult(ok=True, data={"message": "OAuth 完成"}),
    )
    monkeypatch.setattr(
        tasks_module,
        "create_account_push_task",
        lambda **kwargs: (_ for _ in ()).throw(RuntimeError("queue unavailable")),
    )
    monkeypatch.setattr(
        tasks_module,
        "_refresh_account_after_codex_oauth",
        lambda *args, **kwargs: {"ok": True, "valid": True},
    )
    logger = _FakeLogger()

    tasks_module._execute_platform_action_task(
        {
            "platform": "chatgpt",
            "account_id": 9,
            "action_id": "codex_oauth_authorize",
            "params": {},
        },
        logger,
    )

    assert logger.finished == (tasks_module.TASK_STATUS_SUCCEEDED, "")
    assert any("不影响 Codex OAuth" in str(event[1]) for event in logger.events)


def test_registration_inline_oauth_enqueues_once_after_account_save(monkeypatch):
    calls = []
    refresh_calls = []

    class FakePlatform:
        def register(self, email=None, password=None):
            return Account(
                platform="chatgpt",
                email=email or "registered@example.com",
                password=password or "Password123!",
                extra={
                    "codex_access_token": "codex-access",
                    "codex_refresh_token": "codex-refresh",
                    "post_codex_oauth": {"ok": True},
                },
            )

    monkeypatch.setattr(tasks_module, "get", lambda platform_name: object)
    monkeypatch.setattr(tasks_module, "_build_platform_instance", lambda *args, **kwargs: FakePlatform())
    monkeypatch.setattr("core.base_mailbox.create_mailbox", lambda *args, **kwargs: object())
    monkeypatch.setattr(
        tasks_module,
        "_log_codex_auto_push_enqueue",
        lambda account_id, logger, *, platform: calls.append((account_id, platform)),
    )
    monkeypatch.setattr(
        tasks_module,
        "_refresh_account_after_codex_oauth",
        lambda account_id, logger, **kwargs: refresh_calls.append(account_id) or {"ok": True, "valid": True},
    )
    logger = _FakeLogger()
    tasks_module._execute_register_task(
        {
            "platform": "chatgpt",
            "count": 1,
            "concurrency": 1,
            "email": "registered@example.com",
            "password": "Password123!",
            "extra": {"identity_provider": "mailbox"},
        },
        logger,
    )

    assert logger.finished == (tasks_module.TASK_STATUS_SUCCEEDED, "")
    assert len(calls) == 1
    account_id, platform = calls[0]
    assert account_id > 0
    assert platform == "chatgpt"
    assert refresh_calls == [account_id]


def test_batch_oauth_enqueues_once_per_success(monkeypatch):
    account = _create_account("batch@example.com")
    calls = []
    refresh_calls = []
    monkeypatch.setattr(
        tasks_module,
        "_execute_runtime_action_with_worker_proxy",
        lambda **kwargs: ActionExecutionResult(ok=True, data={"message": "OAuth 完成"}),
    )
    monkeypatch.setattr(
        tasks_module,
        "_log_codex_auto_push_enqueue",
        lambda account_id, logger, *, platform: calls.append((account_id, platform)),
    )
    monkeypatch.setattr(
        tasks_module,
        "_refresh_account_after_codex_oauth",
        lambda account_id, logger, **kwargs: refresh_calls.append(account_id) or {"ok": True, "valid": True},
    )
    logger = _FakeLogger()
    tasks_module._execute_codex_oauth_batch_task(
        {
            "platform": "chatgpt",
            "account_ids": [account.id],
            "params": {},
            "concurrency": 1,
        },
        logger,
    )

    assert logger.finished == (tasks_module.TASK_STATUS_SUCCEEDED, "")
    assert calls == [(account.id, "chatgpt")]
    assert refresh_calls == [account.id]


def test_batch_oauth_refreshes_each_account_immediately_after_its_authorization(monkeypatch):
    first = _create_account("first-immediate@example.com")
    second = _create_account("second-blocked@example.com")
    second_started = threading.Event()
    release_second = threading.Event()
    first_refreshed = threading.Event()
    events = []

    def execute_action(**kwargs):
        account_id = int(kwargs["account_id"])
        events.append(("oauth", account_id))
        if account_id == int(second.id):
            second_started.set()
            release_second.wait(timeout=10)
        return ActionExecutionResult(ok=True, data={"message": "OAuth done"})

    def refresh(account_id, logger, **kwargs):
        events.append(("refresh", int(account_id)))
        if int(account_id) == int(first.id):
            first_refreshed.set()
        return {"ok": True, "valid": True}

    monkeypatch.setattr(tasks_module, "_execute_runtime_action_with_worker_proxy", execute_action)
    monkeypatch.setattr(tasks_module, "_refresh_account_after_codex_oauth", refresh)
    monkeypatch.setattr(tasks_module, "_log_codex_auto_push_enqueue", lambda *args, **kwargs: None)
    logger = _FakeLogger()
    runner = threading.Thread(
        target=tasks_module._execute_codex_oauth_batch_task,
        args=(
            {
                "platform": "chatgpt",
                "account_ids": [first.id, second.id],
                "params": {},
                "concurrency": 2,
            },
            logger,
        ),
    )

    runner.start()
    assert second_started.wait(timeout=3)
    assert first_refreshed.wait(timeout=3)
    assert runner.is_alive()
    assert ("refresh", int(first.id)) in events
    assert ("refresh", int(second.id)) not in events

    release_second.set()
    runner.join(timeout=5)

    assert not runner.is_alive()
    assert ("refresh", int(second.id)) in events
    assert logger.finished == (tasks_module.TASK_STATUS_SUCCEEDED, "")
