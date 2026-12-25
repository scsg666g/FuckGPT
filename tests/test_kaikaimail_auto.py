import json
import re
from contextlib import nullcontext
from threading import Event
from time import monotonic, sleep
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from api import kaikaimail as api
from core import kaikaimail as kai
from core import kaikaimail_auto as auto
from core.api_mailbox import ApiMailboxPool
from core.kaikaimail_pool import append_kaikaimail_pool


@pytest.fixture
def platform(monkeypatch):
    config = {"kaikaimai_base_url": "https://example.invalid", "kaikaimai_api_key": "test-only"}
    balance = {"balance_cents": 1500, "held_points_cents": 150, "available_points_cents": 1350}
    inventory = {"child": 20, "mother": 10, "child_cost_cents": 100, "mother_cost_cents": 200}
    orders = []
    run = auto.AutoRun()

    def fake(method, url, **options):
        path = url.path.removeprefix("/user/api/v1")
        assert options["headers"]["Authorization"] == "Bearer test-only"
        if path == "/balance":
            return httpx.Response(200, json={"ok": True, "balance": balance})
        if path == "/inventory":
            return httpx.Response(200, json={"ok": True, "inventory": inventory})
        if method == "POST" and path == "/exports":
            kind, count = options["json"]["account_type"], options["json"]["count"]
            orders.append((kind, count, options["headers"]["Idempotency-Key"]))
            cost = count * inventory[f"{kind}_cost_cents"]
            balance["available_points_cents"] -= cost
            inventory[kind] -= count
            return httpx.Response(200, json={"ok": True, "export": {
                "id": f"uex_{len(orders)}", "status": "completed", "actual_count": count, "charged_cents": cost,
            }})
        if path.endswith("/download"):
            return httpx.Response(200, text="demo@example.org----https://example.invalid/mail")
        raise AssertionError(path)

    monkeypatch.setattr(api, "_config", lambda: config)
    monkeypatch.setattr(api, "auto_run", run)
    monkeypatch.setattr(kai, "_client", lambda config: nullcontext(SimpleNamespace(request=fake)))
    app = FastAPI()
    app.include_router(api.router)
    with TestClient(app, base_url="http://testserver/kaikaimail/") as client:
        yield client, run, balance, inventory, orders, config
    run.stop()


def plan(child=5, mother=3):
    return {
        "interval": 7,
        "child": {"batch": 3, "limit": child, "cost_cents": 100},
        "mother": {"batch": 2, "limit": mother, "cost_cents": 200},
    }


def settled(run):
    end = monotonic() + 2
    while monotonic() < end:
        result = run.snapshot()
        if result["status"] not in ("running", "waiting", "stopping"):
            return result
        sleep(0.01)
    pytest.fail("Task did not stop")


def test_read_only_overview_and_manual_inventory(platform):
    client, _, balance, inventory, orders, _ = platform
    response = client.get("overview")
    assert response.headers["cache-control"] == "no-store"
    assert response.json() == {**balance, **inventory}
    assert client.get("inventory").json() == {"child": 20, "mother": 10}
    inventory["child"] = True
    assert client.get("overview").status_code == 502
    assert not orders


def test_independent_limits_and_request_interval(platform, monkeypatch):
    client, run, _, _, orders, _ = platform
    waits = []
    monkeypatch.setattr(run.stop_requested, "wait", waits.append)
    assert client.post("auto/start", json=plan()).status_code == 200
    result = settled(run)
    assert result["status"] == "completed"
    assert result["charged_cents"] == 1100
    assert result["counts"] == {"child": 5, "mother": 3}
    assert [(k, n) for k, n, _ in orders] == [("child", 3), ("mother", 2), ("child", 2), ("mother", 1)]
    assert waits == [7] and len({key for _, _, key in orders}) == 4
    assert "test-only" not in client.get("auto").text


@pytest.mark.parametrize("first,delayed", [("mother", "child"), ("child", "mother")])
def test_completed_type_is_skipped_until_other_type_restocks(platform, monkeypatch, first, delayed):
    client, run, balance, stock, orders, _ = platform
    balance["balance_cents"] = balance["available_points_cents"] = 108256
    balance["held_points_cents"] = 0
    stock.update({first: 6, delayed: 0})
    body = plan(1, 1)
    body["interval"] = 2
    body[first]["batch"] = 1
    body[delayed].update(batch=1, limit=100)
    checks = []
    first_logs = []

    def next_check(seconds):
        state = run.snapshot()
        checks.append((seconds, state["status"], state["counts"], state["stock_checks"], state["out_of_stock"]))
        if len(checks) == 1:
            first_logs.extend(log["message"] for log in state["logs"])
        if len(checks) == 4:
            stock[delayed] = 110
        if len(checks) > 104:
            run.stop()
        return False

    monkeypatch.setattr(run.stop_requested, "wait", next_check)
    assert client.post("auto/start", json=body).status_code == 200
    result = settled(run)
    assert checks[:4] == [(2, "running", {first: 1, delayed: 0}, n, [delayed]) for n in range(1, 5)]
    assert any(f"继续检查{auto.LABELS[delayed]}库存" in message for message in first_logs)
    assert result["status"] == "completed"
    assert result["stock_checks"] == 104 and result["last_checked_at"] and not result["out_of_stock"]
    assert result["counts"] == {first: 1, delayed: 100}
    assert [(kind, count) for kind, count, _ in orders] == [(first, 1)] + [(delayed, 1)] * 100


def test_low_balance_and_stock(platform):
    client, run, balance, stock, orders, _ = platform
    balance["available_points_cents"] = 405
    stock["child"] = 2
    client.post("auto/start", json=plan())
    result = settled(run)
    assert result["status"] == "error"
    assert result["counts"] == {"child": 2, "mother": 1}
    assert len(orders) == 2
    assert "积分不足" in result["logs"][0]["message"]


def test_wait_for_stock_stop_and_conflict(platform, monkeypatch):
    client, run, _, stock, orders, _ = platform
    stock["child"] = stock["mother"] = 0
    waiting = Event()
    wait = run.stop_requested.wait

    def wait_for_stock(interval):
        waiting.set()
        return wait(interval)

    monkeypatch.setattr(run.stop_requested, "wait", wait_for_stock)
    client.post("auto/start", json=plan())
    assert waiting.wait(2)
    assert client.post("auto/start", json=plan()).status_code == 409
    client.post("auto/stop")
    result = settled(run)
    assert result["status"] == "stopped" and "收到停止请求" in result["logs"][0]["message"]
    assert not orders


def test_reject_invalid_plan_or_changed_price(platform):
    client, run, _, stock, orders, _ = platform
    for body in [plan(0, 0), plan(-1), plan() | {"interval": 0}, plan() | {"interval": 1.5}]:
        assert client.post("auto/start", json=body).status_code == 422
    stock["child_cost_cents"] += 1
    client.post("auto/start", json=plan())
    assert "单价变化" in settled(run)["logs"][0]["message"]
    assert not orders


def test_split_requires_pool_before_any_purchase(platform):
    client, run, _, _, orders, _ = platform
    response = client.post("auto/start", json=plan(1, 0) | {"split_alias": True})
    assert response.status_code == 400 and "邮箱池" in response.json()["detail"]
    assert not orders and run.snapshot()["status"] == "idle"


@pytest.mark.parametrize("kind", ["child", "mother"])
def test_auto_split_matches_manual_pool_and_deduplicates(platform, tmp_path, kind):
    client, run, _, _, _, config = platform
    path = tmp_path / "pool.json"
    config["kaikaimai_pool_file"] = str(path)
    body = plan(1, 0) if kind == "child" else plan(0, 1)
    price = body[kind]["cost_cents"]
    assert client.post("auto/start", json=body).status_code == 200
    assert settled(run)["status"] == "completed"
    assert path.read_text(encoding="utf-8") == "demo@example.org----https://example.invalid/mail\n"

    body["split_alias"] = True
    assert client.post("auto/start", json=body).status_code == 200
    result = settled(run)
    assert result["status"] == "completed" and result["plan"].split_alias
    assert result["counts"][kind] == 1 and result["charged_cents"] == price
    assert any("新增 1 个别名" in log["message"] for log in result["logs"])
    rows = path.read_text(encoding="utf-8").splitlines()
    assert len(rows) == 2
    assert re.fullmatch(r"demo\+[a-z0-9]{6}@example\.org----https://example\.invalid/mail", rows[1])
    assert len(ApiMailboxPool(pool_file=str(path))._entries()) == 2

    assert client.post("auto/start", json=body).status_code == 200
    assert settled(run)["status"] == "completed"
    assert path.read_text(encoding="utf-8").splitlines() == rows


def test_manual_and_auto_append_one_plain_row_per_mailbox(platform, tmp_path):
    client, run, _, _, _, config = platform
    path = tmp_path / "email.json"
    path.write_bytes(b"  \r\n")
    config["kaikaimai_pool_file"] = str(path)
    response = client.post("exports/uex_test/save", json={"split_alias": False})
    assert response.json() == {"added": 1}
    assert path.read_bytes() == b"demo@example.org----https://example.invalid/mail\r\n"
    assert client.post("auto/start", json=plan(1, 0) | {"split_alias": True}).status_code == 200
    assert settled(run)["status"] == "completed"
    assert path.read_bytes().count(b"\r\n") == 2
    entries = ApiMailboxPool(pool_file=str(path))._entries()
    assert len(entries) == 2 and entries[0].api_url == entries[1].api_url


@pytest.mark.parametrize("payload", [[], {"mailboxes": [], "note": "keep"}])
def test_existing_structured_pool_keeps_json_format(tmp_path, payload):
    path = tmp_path / "email.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    row = "demo@example.org----https://example.invalid/mail"
    assert append_kaikaimail_pool(path, row.encode()) == (1, 0)
    expected = [row] if isinstance(payload, list) else {**payload, "mailboxes": [row]}
    assert json.loads(path.read_text(encoding="utf-8")) == expected


def test_malformed_mixed_pool_is_never_overwritten(tmp_path):
    path = tmp_path / "email.json"
    original = b'[\n  "demo@example.org----https://example.invalid/mail"\n]\n\ndemo+test@example.org----https://example.invalid/mail'
    path.write_bytes(original)
    with pytest.raises(ValueError, match="第 5 行第 1 列"):
        append_kaikaimail_pool(path, b"other@example.org----https://example.invalid/other")
    assert path.read_bytes() == original


def test_stop_settles_pending_batch_and_writes_file(platform, monkeypatch, tmp_path):
    client, run, _, _, _, config = platform
    path = tmp_path / "demo.json"
    config["kaikaimai_pool_file"] = str(path)
    calls = []

    def submit_or_poll(config, method, path, **kwargs):
        calls.append((method, path))
        if method == "POST":
            run.stop()
            result = {"id": "uex_1", "status": "queued"}
        else:
            result = {"id": "uex_1", "status": "completed", "actual_count": 1, "charged_cents": 100}
        return httpx.Response(200, json={"ok": True, "export": result})

    monkeypatch.setattr(auto, "request_kaikaimail", submit_or_poll)
    monkeypatch.setattr(auto, "sleep", lambda _: None)
    client.post("auto/start", json=plan())
    result = settled(run)
    assert result["status"] == "stopped" and result["counts"] == {"child": 1, "mother": 0}
    assert calls == [("POST", "/exports"), ("GET", "/exports/uex_1")]
    assert "demo@example.org" in path.read_text(encoding="utf8")


def test_no_repeat_after_uncertain_order(platform, monkeypatch):
    client, run, _, _, _, _ = platform
    calls = []

    def timeout(*args, **kwargs):
        calls.append(args)
        raise auto.KaikaiMailError("请求超时")

    monkeypatch.setattr(auto, "request_kaikaimail", timeout)
    client.post("auto/start", json=plan())
    assert settled(run)["status"] == "error"
    assert len(calls) == 1


def test_wait_and_recover_keeps_purchase_progress(platform, monkeypatch):
    client, run, _, _, orders, config = platform
    config.update(kaikaimai_retries="1", kaikaimai_retry_seconds="4")
    mock = kai._client(config).__enter__().request
    failures = [True, True]
    waits = []

    def interrupted(method, url, **options):
        if url.path.endswith("/inventory") and len(orders) == 1 and failures:
            failures.pop()
            raise httpx.ConnectError("[SSL: UNEXPECTED_EOF_WHILE_READING]")
        return mock(method, url, **options)

    def wait(delay):
        waits.append((run.snapshot()["status"], delay))
        return False

    monkeypatch.setattr(kai, "_client", lambda cfg: nullcontext(SimpleNamespace(request=interrupted)))
    monkeypatch.setattr(run.stop_requested, "wait", wait)
    client.post("auto/start", json=plan(4, 0))
    result = settled(run)
    assert result["status"] == "completed"
    assert waits == [("running", 7), ("running", 4), ("waiting", 30)]
    assert [n for _, n, _ in orders] == [3, 1]
    assert "TLS 握手" in str(result["logs"]) and "连接已恢复" in str(result["logs"])


def test_can_stop_and_cannot_restart_during_outage(platform, monkeypatch):
    client, run, _, _, orders, config = platform
    config["kaikaimai_retries"] = "0"
    waiting = Event()
    real_wait = run.stop_requested.wait

    def wait(delay):
        waiting.set()
        return real_wait(delay)

    def timeout(*args, **kwargs):
        raise httpx.ConnectTimeout("test-only")

    monkeypatch.setattr(kai, "_client", lambda cfg: nullcontext(SimpleNamespace(request=timeout)))
    monkeypatch.setattr(run.stop_requested, "wait", wait)
    client.post("auto/start", json=plan())
    assert waiting.wait(2)
    assert client.get("auto").json()["status"] == "waiting"
    assert client.post("auto/start", json=plan()).status_code == 409
    client.post("auto/stop")
    assert settled(run)["status"] == "stopped" and not orders


def test_pending_order_recovers_without_resubmit(platform, monkeypatch):
    client, run, _, _, orders, config = platform
    config["kaikaimai_retries"] = "0"
    mock = kai._client(config).__enter__().request
    paths = []

    def submit_or_poll(method, url, **kwargs):
        if "/exports" not in url.path:
            return mock(method, url, **kwargs)
        paths.append((method, url.path))
        if len(paths) == 2:
            raise httpx.ReadTimeout("read failed")
        result = {"id": "uex_1", "status": "queued" if len(paths) == 1 else "completed",
                  "actual_count": 1, "charged_cents": 100}
        return httpx.Response(200, json={"ok": True, "export": result})

    monkeypatch.setattr(kai, "_client", lambda cfg: nullcontext(SimpleNamespace(request=submit_or_poll)))
    monkeypatch.setattr(auto, "sleep", lambda _: None)
    monkeypatch.setattr(run.stop_requested, "wait", lambda _: False)
    client.post("auto/start", json=plan(1, 0))
    assert settled(run)["status"] == "completed"
    assert [method for method, _ in paths] == ["POST", "GET", "GET"]
    assert paths[1][1] == paths[2][1] == "/user/api/v1/exports/uex_1"

