from __future__ import annotations

import time

from core.api_mailbox import ApiMailboxPool
from core.auto_register_settings import normalize_auto_register_config
from services import auto_register as auto_register_module
from services.auto_register import AutoRegisterService


def test_api_mailbox_honors_preferred_email():
    pool = ApiMailboxPool(
        pool_text=(
            "fresh@icloud.com----http://127.0.0.1:1/code\n"
            "target@icloud.com----http://127.0.0.1:2/code\n"
        ),
        preferred_email="target@icloud.com",
    )
    account = pool.get_email()
    assert account.email == "target@icloud.com"


def test_auto_register_queue_tail_and_fallback_modes():
    service = AutoRegisterService()
    now = time.time()
    service._states = {
        "failed@icloud.com": {
            "attempts": 1,
            "failures": 1,
            "status": "retry_wait",
            "next_retry_at": now - 5,
        },
        "cooling@icloud.com": {
            "attempts": 1,
            "failures": 1,
            "status": "retry_wait",
            "next_retry_at": now + 60,
        },
        "exhausted@icloud.com": {
            "attempts": 3,
            "failures": 3,
            "status": "exhausted",
            "next_retry_at": 0,
        },
    }
    available = [
        "fresh@icloud.com",
        "cooling@icloud.com",
        "failed@icloud.com",
        "exhausted@icloud.com",
    ]
    tail_cfg = normalize_auto_register_config(
        {"auto_register_failure_queue_mode": "tail", "auto_register_failure_max_retries": 3}
    )
    candidates, fresh, retryable = service._select_queue(
        available, tail_cfg, active_emails=set()
    )
    assert fresh == ["fresh@icloud.com"]
    assert retryable == ["failed@icloud.com"]
    assert candidates == ["fresh@icloud.com", "failed@icloud.com"]

    fallback_cfg = normalize_auto_register_config(
        {"auto_register_failure_queue_mode": "fallback", "auto_register_failure_max_retries": 3}
    )
    candidates, _, _ = service._select_queue(
        available, fallback_cfg, active_emails=set()
    )
    assert candidates == ["fresh@icloud.com"]
    only_failed = service._select_queue(
        ["failed@icloud.com", "cooling@icloud.com", "exhausted@icloud.com"],
        fallback_cfg,
        active_emails=set(),
    )[0]
    assert only_failed == ["failed@icloud.com"]


def test_auto_register_launch_and_failure_cooldown(monkeypatch):
    service = AutoRegisterService()
    created: list[dict] = []
    terminal_task: dict = {}

    def fake_create(payload):
        created.append(payload)
        return {"task_id": "task-auto-1", "status": "pending"}

    monkeypatch.setattr(auto_register_module, "create_register_task", fake_create)
    monkeypatch.setattr(auto_register_module.task_runtime, "wake_up", lambda: None)
    monkeypatch.setattr(auto_register_module, "get_task", lambda task_id: terminal_task)

    cfg = normalize_auto_register_config(
        {
            "auto_register_executor": "protocol",
            "auto_register_proxy_mode": "direct",
            "auto_register_mail_provider": "api_mailbox",
            "auto_register_enable_2fa": True,
            "auto_register_2fa_proxy_mode": "front_proxy",
            "auto_register_failure_cooldown_seconds": 120,
            "auto_register_failure_max_retries": 3,
        }
    )
    task = service._launch_task("auto@icloud.com", 1, cfg, "api_mailbox")
    assert task["task_id"] == "task-auto-1"
    payload = created[0]
    assert payload["count"] == 1
    assert payload["concurrency"] == 1
    assert payload["extra"]["api_mailbox_selected_email"] == "auto@icloud.com"
    assert payload["extra"]["_auto_register_single_attempt"] is True
    assert payload["extra"]["_auto_register_release_retry_limit"] == 3
    assert payload["extra"]["_auto_register_failure_cooldown_seconds"] == 120
    assert payload["extra"]["enable_2fa_after_register"] == "true"
    assert payload["extra"]["enable_2fa_proxy_mode"] == "front_proxy"
    assert "task-auto-1" in service._active

    terminal_task = {
        "task_id": "task-auto-1",
        "status": "failed",
        "error": "invalid_auth_step",
        "errors": ["invalid_auth_step"],
        "result": {"success": 0, "errors": ["invalid_auth_step"]},
    }
    service._reap_active(cfg)
    state = service._states["auto@icloud.com"]
    assert state["attempts"] == 1
    assert state["failures"] == 1
    assert state["status"] == "retry_wait"
    assert state["next_retry_at"] >= time.time() + 100
    assert "auto@icloud.com" not in service._active


def test_auto_register_success_clears_retry_state(monkeypatch):
    service = AutoRegisterService()

    def fake_create(payload):
        return {"task_id": "task-auto-2", "status": "pending"}

    monkeypatch.setattr(auto_register_module, "create_register_task", fake_create)
    monkeypatch.setattr(auto_register_module.task_runtime, "wake_up", lambda: None)
    monkeypatch.setattr(
        auto_register_module,
        "get_task",
        lambda task_id: {
            "task_id": task_id,
            "status": "succeeded",
            "result": {"success": 1, "account_ids": [999]},
            "errors": [],
        },
    )
    cfg = normalize_auto_register_config({})
    service._launch_task("ok@icloud.com", 1, cfg, "api_mailbox")
    service._reap_active(cfg)
    state = service._states["ok@icloud.com"]
    assert state["status"] == "success"
    assert state["failures"] == 0
    assert service._stats["succeeded"] == 1
