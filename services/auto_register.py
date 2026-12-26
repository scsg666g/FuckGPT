"""Background auto-registration service driven by available mailboxes."""
from __future__ import annotations

from collections import deque
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import threading
import time
import uuid
from typing import Any
from urllib.parse import urlsplit

from application.tasks import (
    TERMINAL_TASK_STATUSES,
    create_register_task,
    get_task,
)
from core.auto_register_settings import get_auto_register_config
from core.api_mailbox import ApiMailboxPool, ApiMailboxPoolEmptyError
from core.api_mailbox import ApiMailboxEntry
from core.mailbox_lifecycle import MailboxAllocationLifecycle, alias_group_key
from core.proxy_chain import get_front_proxy_url
from core.worker_proxy import WorkerProxyManager, WorkerProxyPolicy
from infrastructure.provider_settings_repository import ProviderSettingsRepository
from services.mailbox_recovery import (
    allow_manual_recovery,
    delete_pending_recovery_resource,
    get_recoverable_resource,
    list_pending_recoverable_resources,
    record_recovery_failure,
    recover_pending_mailbox,
)
from services.task_runtime import task_runtime

PROJECT_ROOT = Path(__file__).resolve().parents[1]
STATE_PATH = PROJECT_ROOT / "data" / "auto_register_state.json"


def _utcnow_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def mask_proxy(value: str) -> str:
    text = str(value or "").strip()
    if not text:
        return "直连"
    try:
        parsed = urlsplit(text)
        if not parsed.hostname:
            return text
        auth = ""
        if parsed.username:
            auth = f"{parsed.username}:***@"
        port = f":{parsed.port}" if parsed.port else ""
        return f"{parsed.scheme}://{auth}{parsed.hostname}{port}"
    except Exception:
        return text


class AutoRegisterService:
    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._status = "stopped"
        self._last_error = ""
        self._logs: deque[dict[str, Any]] = deque(maxlen=500)
        self._log_seq = 0
        self._active: dict[str, dict[str, Any]] = {}
        self._states: dict[str, dict[str, Any]] = {}
        self._states_loaded = False
        self._stats: dict[str, Any] = {
            "launched": 0,
            "succeeded": 0,
            "failed": 0,
            "retry_waiting": 0,
            "exhausted": 0,
            "recovered": 0,
            "recovery_failed": 0,
        }
        self._recovery_active: dict[int, dict[str, Any]] = {}
        self._recovery_queue: deque[int] = deque()
        self._recovery_items: dict[int, dict[str, Any]] = {}
        self._recovery_running: dict[int, threading.Thread] = {}
        self._recovery_wakeup = threading.Event()
        self._recovery_dispatcher: threading.Thread | None = None
        self._idle_signature = ""
        self._last_idle_log_at = 0.0

    # ------------------------------------------------------------------
    # logging / state persistence
    # ------------------------------------------------------------------
    def _log(self, message: str, level: str = "info", **detail: Any) -> None:
        with self._lock:
            self._log_seq += 1
            entry = {
                "id": self._log_seq,
                "time": _utcnow_iso(),
                "level": str(level or "info"),
                "message": str(message or ""),
            }
            if detail:
                entry["detail"] = detail
            self._logs.append(entry)

    def _load_states(self) -> None:
        if self._states_loaded:
            return
        self._states_loaded = True
        try:
            text = STATE_PATH.read_text(encoding="utf-8")
            payload = json.loads(text)
            if isinstance(payload, dict):
                states = payload.get("emails")
                if isinstance(states, dict):
                    self._states = {
                        str(email).strip().lower(): dict(value)
                        for email, value in states.items()
                        if isinstance(value, dict) and str(email).strip()
                    }
                stats = payload.get("stats")
                if isinstance(stats, dict):
                    for key in self._stats:
                        try:
                            self._stats[key] = int(stats.get(key) or 0)
                        except (TypeError, ValueError):
                            pass
        except FileNotFoundError:
            pass
        except Exception as exc:
            self._log(f"读取自动注册状态文件失败，将重新开始: {exc}", "warning")

    def _save_states(self) -> None:
        try:
            STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
            temp = STATE_PATH.with_name(STATE_PATH.name + f".{os.getpid()}.tmp")
            temp.write_text(
                json.dumps(
                    {"emails": self._states, "stats": self._stats},
                    ensure_ascii=False,
                    indent=2,
                ),
                encoding="utf-8",
            )
            os.replace(temp, STATE_PATH)
        except Exception as exc:
            self._log(f"保存自动注册状态失败: {exc}", "warning")

    # ------------------------------------------------------------------
    # lifecycle
    # ------------------------------------------------------------------
    def start(self) -> dict[str, Any]:
        with self._lock:
            self._load_states()
            if self._thread is not None and self._thread.is_alive():
                return self.snapshot()
            self._stop_event.clear()
            self._status = "running"
            self._last_error = ""
            self._thread = threading.Thread(
                target=self._run,
                name="auto-register",
                daemon=True,
            )
            self._thread.start()
        return self.snapshot()

    def stop(self) -> dict[str, Any]:
        with self._lock:
            self._stop_event.set()
            if self._status in {"running", "waiting"}:
                self._status = "stopping"
            thread = self._thread
        if thread is not None and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=3.0)
        with self._lock:
            if self._thread is None or not self._thread.is_alive():
                self._status = "stopped"
                self._thread = None
        return self.snapshot()

    def _resolve_recovery_proxy(
        self,
        cfg: dict[str, Any],
    ) -> tuple[str | None, Any, str]:
        mode = str(cfg.get("auto_register_recovery_proxy_mode") or "follow_platform").strip().lower()
        value = str(cfg.get("auto_register_recovery_proxy_value") or "").strip()
        if mode == "follow_platform":
            mode = str(cfg.get("auto_register_proxy_mode") or "direct").strip().lower()
            value = str(cfg.get("auto_register_proxy_value") or "").strip()
        if mode == "front_proxy":
            front = str(get_front_proxy_url() or "").strip()
            if not front:
                raise RuntimeError("恢复代理选择前置代理，但系统设置中未配置前置代理")
            return front, None, f"前置代理 {mask_proxy(front)}"
        if mode == "proxy_service":
            lease = WorkerProxyManager().acquire(
                scope_id=f"auto-recovery-{uuid.uuid4().hex}",
                log_fn=self._log,
                policy=WorkerProxyPolicy.load(),
            )
            return lease.url, lease, f"代理服务 {mask_proxy(lease.url)}"
        if mode == "manual":
            if not value:
                raise RuntimeError("恢复代理选择手动代理，但未填写代理地址")
            return value, None, f"手动代理 {mask_proxy(value)}"
        return None, None, "直连"

    def start_recovery(self, resource_id: int, *, manual: bool = False) -> dict[str, Any]:
        rid = int(resource_id)
        if manual:
            allow_manual_recovery(rid)
        item = get_recoverable_resource(rid)
        dispatcher = None
        with self._lock:
            if rid in self._recovery_active:
                return {
                    "ok": True,
                    "started": False,
                    "message": "该邮箱的登录恢复已经在运行中",
                    "resource": item,
                }
            self._recovery_active[rid] = {
                "resource_id": rid,
                "email": item.get("email") or "",
                "started_at": time.time(),
                "manual": bool(manual),
                "status": "queued",
            }
            self._recovery_queue.append(rid)
            self._recovery_items[rid] = item
            if self._recovery_dispatcher is None or not self._recovery_dispatcher.is_alive():
                self._recovery_dispatcher = threading.Thread(
                    target=self._recovery_dispatch_loop,
                    name="mailbox-recovery-dispatch",
                    daemon=True,
                )
                dispatcher = self._recovery_dispatcher
            self._recovery_wakeup.set()
        if dispatcher is not None:
            dispatcher.start()
        source = "手动" if manual else "自动"
        self._log(
            f"启动{source}待复核邮箱登录恢复: {item.get('email')}（resource #{rid}，"
            f"尝试 #{int(item.get('recovery_attempts') or 0) + 1}）",
            "info",
            resource_id=rid,
            email=item.get("email"),
        )
        return {
            "ok": True,
            "started": True,
            "message": "登录恢复任务已加入队列",
            "resource": item,
        }

    def _recovery_dispatch_loop(self) -> None:
        while True:
            to_start: list[tuple[int, dict[str, Any], threading.Thread]] = []
            with self._lock:
                for rid, thread in list(self._recovery_running.items()):
                    if not thread.is_alive():
                        self._recovery_running.pop(rid, None)
                cfg = get_auto_register_config()
                limit = max(
                    1,
                    min(10, int(cfg.get("auto_register_recovery_concurrency") or 1)),
                )
                while len(self._recovery_running) < limit and self._recovery_queue:
                    rid = self._recovery_queue.popleft()
                    item = self._recovery_items.pop(rid, None)
                    entry = self._recovery_active.get(rid)
                    if entry is None or item is None:
                        continue
                    entry["status"] = "running"
                    entry["started_at"] = time.time()
                    thread = threading.Thread(
                        target=self._recovery_thread_entry,
                        args=(rid, item, cfg),
                        name=f"mailbox-recovery-{rid}",
                        daemon=True,
                    )
                    self._recovery_running[rid] = thread
                    to_start.append((rid, item, thread))
                if not self._recovery_running and not self._recovery_queue:
                    self._recovery_dispatcher = None
                    self._recovery_wakeup.clear()
                    return
            for _rid, _item, thread in to_start:
                thread.start()
            self._recovery_wakeup.wait(0.5)
            self._recovery_wakeup.clear()

    def _recovery_thread_entry(
        self,
        resource_id: int,
        item: dict[str, Any],
        cfg: dict[str, Any],
    ) -> None:
        try:
            self._recovery_worker(resource_id, item, cfg)
        except Exception as exc:
            with self._lock:
                self._recovery_active.pop(resource_id, None)
            self._log(
                f"待复核恢复调度异常: resource #{resource_id}：{str(exc)[:200]}",
                "error",
                resource_id=resource_id,
            )
        finally:
            self._recovery_wakeup.set()

    def start_recoveries(
        self,
        resource_ids: list[int],
        *,
        manual: bool = True,
    ) -> dict[str, Any]:
        started: list[int] = []
        skipped: list[dict[str, Any]] = []
        seen: set[int] = set()
        for raw in resource_ids or []:
            try:
                rid = int(raw)
            except (TypeError, ValueError):
                skipped.append({"resource_id": raw, "reason": "无效的资源编号"})
                continue
            if rid <= 0 or rid in seen:
                continue
            seen.add(rid)
            try:
                result = self.start_recovery(rid, manual=manual)
            except Exception as exc:
                skipped.append({"resource_id": rid, "reason": str(exc)[:200]})
                continue
            if result.get("started"):
                started.append(rid)
            else:
                skipped.append(
                    {"resource_id": rid, "reason": str(result.get("message") or "未启动")}
                )
        limit = max(
            1,
            min(
                10,
                int(get_auto_register_config().get("auto_register_recovery_concurrency") or 1),
            ),
        )
        if started:
            self._log(
                f"批量提交待复核邮箱登录恢复: {len(started)} 个任务（并发上限 {limit}）",
                "info",
            )
        if started:
            message = f"已提交 {len(started)} 个登录恢复任务（并发上限 {limit}）"
            if skipped:
                message += f"；跳过 {len(skipped)} 个"
        elif skipped:
            message = f"未启动恢复任务：{skipped[0].get('reason') or '无可用记录'}"
        else:
            message = "未选择有效的待复核邮箱"
        return {
            "ok": bool(started),
            "started": started,
            "skipped": skipped,
            "message": message,
        }

    def delete_recoveries(self, resource_ids: list[int]) -> dict[str, Any]:
        deleted: list[int] = []
        skipped: list[dict[str, Any]] = []
        seen: set[int] = set()
        for raw in resource_ids or []:
            try:
                rid = int(raw)
            except (TypeError, ValueError):
                skipped.append({"resource_id": raw, "reason": "无效的资源编号"})
                continue
            if rid <= 0 or rid in seen:
                continue
            seen.add(rid)
            with self._lock:
                active = rid in self._recovery_active
            if active:
                skipped.append({"resource_id": rid, "reason": "该邮箱正在恢复中，暂不能删除"})
                continue
            try:
                removed = delete_pending_recovery_resource(rid)
            except Exception as exc:
                skipped.append({"resource_id": rid, "reason": str(exc)[:200]})
                continue
            if removed:
                deleted.append(rid)
            else:
                skipped.append({"resource_id": rid, "reason": "记录不存在或已不在待复核列表"})
        if deleted:
            self._log(
                f"已从待复核恢复列表删除 {len(deleted)} 条记录（邮箱资源已归档）",
                "info",
            )
        if deleted:
            message = f"已删除 {len(deleted)} 条待复核记录（已归档）"
            if skipped:
                message += f"；跳过 {len(skipped)} 条"
        else:
            message = f"未删除任何记录：{skipped[0].get('reason') if skipped else '未选择有效记录'}"
        return {
            "ok": bool(deleted),
            "deleted": deleted,
            "skipped": skipped,
            "message": message,
        }

    def _recovery_worker(self, resource_id: int, item: dict[str, Any], cfg: dict[str, Any]) -> None:
        email = str(item.get("email") or "")
        with self._lock:
            if resource_id in self._recovery_active:
                self._recovery_active[resource_id]["status"] = "running"
        lease = None
        result: dict[str, Any] = {"ok": False, "error": "恢复流程未完成"}
        try:
            proxy, lease, proxy_label = self._resolve_recovery_proxy(cfg)
            self._log(
                f"待复核恢复 {email}：使用代理={proxy_label}，OTP 超时="
                f"{cfg.get('auto_register_recovery_otp_timeout_seconds')}s，"
                f"2FA={'开启' if cfg.get('auto_register_recovery_enable_2fa') else '关闭'}",
                "info",
                resource_id=resource_id,
                email=email,
            )
            result = recover_pending_mailbox(
                resource_id,
                proxy=proxy,
                otp_timeout=int(cfg.get("auto_register_recovery_otp_timeout_seconds") or 180),
                enable_2fa=bool(cfg.get("auto_register_recovery_enable_2fa")),
                log_fn=lambda message: self._log(
                    f"[恢复 {email}] {message}",
                    "warning" if ("失败" in str(message) or "跳过" in str(message)) else "info",
                    resource_id=resource_id,
                    email=email,
                ),
            )
            if result.get("ok"):
                with self._lock:
                    self._stats["recovered"] = int(self._stats.get("recovered") or 0) + 1
                self._log(
                    f"待复核恢复成功: {email} → 账号 #{result.get('account_id')}"
                    f"（新密码{'已保存' if result.get('password_saved') else '未设置'}，"
                    f"2FA={'已开启' if result.get('totp_enabled') else '未开启'}）",
                    "success",
                    resource_id=resource_id,
                    email=email,
                )
            else:
                error = str(result.get("error") or "登录恢复失败")
                with self._lock:
                    self._stats["recovery_failed"] = int(self._stats.get("recovery_failed") or 0) + 1
                try:
                    record_recovery_failure(
                        resource_id,
                        error,
                        max_attempts=int(cfg.get("auto_register_recovery_max_attempts") or 2),
                        cooldown_seconds=int(cfg.get("auto_register_recovery_cooldown_seconds") or 600),
                    )
                except Exception:
                    pass
                self._log(
                    f"待复核恢复失败: {email}：{error[:300]}",
                    "error",
                    resource_id=resource_id,
                    email=email,
                )
        except Exception as exc:
            error = str(exc)[:300]
            with self._lock:
                self._stats["recovery_failed"] = int(self._stats.get("recovery_failed") or 0) + 1
            try:
                record_recovery_failure(
                    resource_id,
                    error,
                    max_attempts=int(cfg.get("auto_register_recovery_max_attempts") or 2),
                    cooldown_seconds=int(cfg.get("auto_register_recovery_cooldown_seconds") or 600),
                )
            except Exception:
                pass
            self._log(
                f"待复核恢复异常: {email}：{error}",
                "error",
                resource_id=resource_id,
                email=email,
            )
        finally:
            if lease is not None:
                try:
                    lease.release()
                except Exception:
                    pass
            with self._lock:
                self._recovery_active.pop(resource_id, None)

    def _maybe_auto_recovery(self, cfg: dict[str, Any]) -> None:
        if not cfg.get("auto_register_recovery_enabled"):
            return
        limit = max(
            1,
            min(10, int(cfg.get("auto_register_recovery_concurrency") or 1)),
        )
        with self._lock:
            active_ids = set(self._recovery_active)
            slots = max(limit - len(active_ids), 0)
        if slots <= 0:
            return
        max_attempts = int(cfg.get("auto_register_recovery_max_attempts") or 2)
        now = time.time()
        try:
            pending = list_pending_recoverable_resources()
        except Exception as exc:
            self._log(f"读取待复核邮箱列表失败: {str(exc)[:200]}", "warning")
            return
        started = 0
        for item in pending:
            rid = int(item.get("resource_id") or 0)
            if rid <= 0 or rid in active_ids:
                continue
            if item.get("recovery_exhausted"):
                continue
            if int(item.get("recovery_attempts") or 0) >= max_attempts:
                continue
            if float(item.get("recovery_next_at") or 0) > now:
                continue
            try:
                self._log(
                    f"检测到可登录恢复的待复核邮箱: {item.get('email')}"
                    f"（失败码 {item.get('failure_code') or '-'}，上次错误 "
                    f"{str(item.get('recovery_last_error') or item.get('last_failure_reason') or '-')[:120]}）",
                    "info",
                    resource_id=rid,
                    email=item.get("email"),
                )
                result = self.start_recovery(rid, manual=False)
                if result.get("started"):
                    active_ids.add(rid)
                    started += 1
                if started >= slots:
                    return
            except Exception as exc:
                self._log(f"自动启动恢复失败: {str(exc)[:200]}", "warning")

    def reset_retry_states(self, email: str = "") -> dict[str, Any]:
        with self._lock:
            self._load_states()
            target = str(email or "").strip().lower()
            if target:
                removed = 1 if self._states.pop(target, None) is not None else 0
            else:
                removed = 0
                for key in list(self._states.keys()):
                    if str(self._states[key].get("status") or "") != "success":
                        self._states.pop(key, None)
                        removed += 1
            self._stats["retry_waiting"] = 0
            self._stats["exhausted"] = 0
            self._save_states()
        self._log(f"已重置 {removed} 个邮箱的重试状态", "info")
        return self.snapshot()

    # ------------------------------------------------------------------
    # mailbox inspection / queue selection
    # ------------------------------------------------------------------
    def _resolve_provider(self, cfg: dict[str, Any]) -> str:
        configured = str(cfg.get("auto_register_mail_provider") or "").strip()
        if configured:
            return configured
        try:
            default = str(
                ProviderSettingsRepository().get_default_provider_key("mailbox") or ""
            ).strip()
            if default:
                return default
        except Exception:
            pass
        return "api_mailbox"

    def _api_mailbox_snapshot(self, provider: str) -> dict[str, Any]:
        if provider != "api_mailbox":
            return {
                "provider": provider,
                "supported": False,
                "error": "自动注册队列目前仅支持 api_mailbox（API 邮箱池）",
                "total": 0,
                "available": 0,
                "fresh": [],
                "retryable": [],
                "available_emails": [],
            }
        try:
            config = ProviderSettingsRepository().resolve_runtime_settings("mailbox", "api_mailbox")
            pool = ApiMailboxPool.from_config(config)
            entries: list[ApiMailboxEntry] = pool._entries()
            unavailable = MailboxAllocationLifecycle().unavailable_identifiers(provider_name="api_mailbox")
            allocated_groups = {
                alias_group_key(identifier)
                for identifier in MailboxAllocationLifecycle().allocated_identifiers(provider_name="api_mailbox")
                if "@" in str(identifier or "")
            }
            emails: list[str] = []
            for entry in entries:
                if entry.key in unavailable:
                    continue
                if allocated_groups and alias_group_key(entry.key) in allocated_groups:
                    continue
                email = str(entry.email or entry.key or "").strip()
                if email:
                    emails.append(email)
            return {
                "provider": provider,
                "supported": True,
                "error": "",
                "total": len(entries),
                "available": len(emails),
                "available_emails": emails,
            }
        except ApiMailboxPoolEmptyError as exc:
            return {
                "provider": provider,
                "supported": True,
                "error": str(exc),
                "total": 0,
                "available": 0,
                "available_emails": [],
            }
        except Exception as exc:
            return {
                "provider": provider,
                "supported": True,
                "error": str(exc),
                "total": 0,
                "available": 0,
                "available_emails": [],
            }

    def _select_queue(
        self,
        available_emails: list[str],
        cfg: dict[str, Any],
        *,
        active_emails: set[str],
    ) -> tuple[list[str], list[str], list[str]]:
        now = time.time()
        max_retries = int(cfg.get("auto_register_failure_max_retries") or 3)
        queue_mode = str(cfg.get("auto_register_failure_queue_mode") or "tail")
        fresh: list[str] = []
        retryable: list[tuple[float, str]] = []
        for email in available_emails:
            key = email.strip().lower()
            if not key or key in active_emails:
                continue
            state = self._states.get(key) or {}
            if str(state.get("status") or "") == "success":
                continue
            attempts = int(state.get("attempts") or 0)
            failures = int(state.get("failures") or 0)
            if attempts <= 0:
                fresh.append(email)
                continue
            if failures >= max_retries:
                continue
            next_retry = float(state.get("next_retry_at") or 0.0)
            if now >= next_retry:
                retryable.append((next_retry, email))
        retryable.sort(key=lambda item: (item[0], item[1]))
        retry_emails = [item[1] for item in retryable]
        if queue_mode == "fallback":
            candidates = fresh if fresh else retry_emails
        else:
            candidates = fresh + retry_emails
        return candidates, fresh, retry_emails

    # ------------------------------------------------------------------
    # task launch / reap
    # ------------------------------------------------------------------
    def _resolve_task_proxy(self, cfg: dict[str, Any]) -> tuple[str, str, str]:
        mode = str(cfg.get("auto_register_proxy_mode") or "direct").strip().lower()
        value = str(cfg.get("auto_register_proxy_value") or "").strip()
        if mode == "front_proxy":
            front = str(get_front_proxy_url() or "").strip()
            if not front:
                raise RuntimeError("已选择前置代理，但系统设置中未配置前置代理")
            return "manual", front, f"前置代理 {mask_proxy(front)}"
        if mode == "manual":
            if not value:
                raise RuntimeError("已选择手动代理，但未填写代理地址")
            return "manual", value, f"手动代理 {mask_proxy(value)}"
        if mode == "proxy_service":
            return "proxy_service", "", "代理服务"
        return "direct", "", "直连"

    def _launch_task(self, email: str, attempt: int, cfg: dict[str, Any], provider: str) -> dict[str, Any]:
        proxy_mode, proxy_value, proxy_label = self._resolve_task_proxy(cfg)
        executor = str(cfg.get("auto_register_executor") or "protocol")
        max_retries = int(cfg.get("auto_register_failure_max_retries") or 3)
        cooldown = int(cfg.get("auto_register_failure_cooldown_seconds") or 0)
        extra = {
            "identity_provider": "mailbox",
            "mail_provider": provider,
            "api_mailbox_selected_email": email,
            "enable_2fa_after_register": "true" if cfg.get("auto_register_enable_2fa") else "false",
            "enable_2fa_proxy_mode": str(cfg.get("auto_register_2fa_proxy_mode") or "follow_platform"),
            "auto_codex_oauth_after_register": "true" if cfg.get("auto_register_codex_oauth") else "false",
            "_auto_register_single_attempt": True,
            "_auto_register_release_retry_limit": max_retries,
            "_auto_register_failure_cooldown_seconds": cooldown,
            "_auto_register_attempt": attempt,
            "_auto_register_email": email,
        }
        payload = {
            "count": 1,
            "concurrency": 1,
            "platform": "chatgpt",
            "platform_proxy_mode": proxy_mode,
            "platform_proxy_value": proxy_value,
            "executor_type": executor,
            "captcha_solver": "auto",
            "extra": extra,
        }
        task = create_register_task(payload)
        task_runtime.wake_up()
        task_id = str(task.get("task_id") or task.get("id") or "")
        two_fa_text = (
            f"2FA 开启({cfg.get('auto_register_2fa_proxy_mode') or 'follow_platform'})"
            if cfg.get("auto_register_enable_2fa")
            else "2FA 关闭"
        )
        self._log(
            f"选择邮箱 {email}（第 {attempt}/{max_retries} 次）→ 创建任务 {task_id}；"
            f"代理: {proxy_label}；方式: {executor}；{two_fa_text}",
            "info",
            task_id=task_id,
            email=email,
            attempt=attempt,
        )
        with self._lock:
            self._active[task_id] = {
                "task_id": task_id,
                "email": email,
                "attempt": attempt,
                "started_at": time.time(),
                "provider": provider,
                "executor": executor,
                "proxy_label": proxy_label,
            }
            self._stats["launched"] = int(self._stats.get("launched") or 0) + 1
        return task

    def _reap_active(self, cfg: dict[str, Any]) -> None:
        with self._lock:
            active_items = list(self._active.items())
        max_retries = int(cfg.get("auto_register_failure_max_retries") or 3)
        cooldown = int(cfg.get("auto_register_failure_cooldown_seconds") or 0)
        for task_id, info in active_items:
            task = get_task(task_id)
            if task is not None and task.get("status") not in TERMINAL_TASK_STATUSES:
                continue
            email = str(info.get("email") or "").strip()
            key = email.lower()
            started_at = float(info.get("started_at") or time.time())
            duration = max(time.time() - started_at, 0.0)
            with self._lock:
                removed = self._active.pop(task_id, None)
                if removed is None:
                    continue
            result = (task or {}).get("result") if isinstance((task or {}).get("result"), dict) else {}
            success_count = int(result.get("success") or (task or {}).get("success") or 0)
            succeeded = bool(task and (task.get("status") == "succeeded" or success_count > 0))
            errors = list((task or {}).get("errors") or [])
            error_text = (
                str(errors[0])
                if errors
                else str(
                    (task or {}).get("error")
                    or (task or {}).get("status")
                    or "任务记录不存在"
                )
            )
            now = time.time()
            with self._lock:
                state = dict(self._states.get(key) or {})
                attempts = int(state.get("attempts") or 0) + 1
                if succeeded:
                    account_ids = list(result.get("account_ids") or [])
                    self._states[key] = {
                        "attempts": attempts,
                        "failures": 0,
                        "status": "success",
                        "last_success_at": now,
                        "next_retry_at": 0.0,
                        "last_error": "",
                        "last_task_id": task_id,
                        "updated_at": now,
                    }
                    self._stats["succeeded"] = int(self._stats.get("succeeded") or 0) + 1
                    self._log(
                        f"任务 {task_id} 完成：{email} 注册成功"
                        + (f"（账号 ID {account_ids[0]}）" if account_ids else "")
                        + f"，耗时 {duration:.1f} 秒",
                        "success",
                        task_id=task_id,
                        email=email,
                    )
                else:
                    failures = int(state.get("failures") or 0) + 1
                    exhausted = failures >= max_retries
                    next_retry_at = 0.0 if exhausted else now + cooldown
                    self._states[key] = {
                        "attempts": attempts,
                        "failures": failures,
                        "status": "exhausted" if exhausted else "retry_wait",
                        "last_attempt_at": now,
                        "last_error": error_text[:500],
                        "next_retry_at": next_retry_at,
                        "last_task_id": task_id,
                        "updated_at": now,
                    }
                    self._stats["failed"] = int(self._stats.get("failed") or 0) + 1
                    if exhausted:
                        self._stats["exhausted"] = int(self._stats.get("exhausted") or 0) + 1
                        self._log(
                            f"任务 {task_id} 失败：{email} 第 {failures}/{max_retries} 次失败，"
                            f"达到最大重试次数，不再自动尝试（原因: {error_text[:240]}）",
                            "error",
                            task_id=task_id,
                            email=email,
                        )
                    else:
                        self._stats["retry_waiting"] = int(self._stats.get("retry_waiting") or 0) + 1
                        queue_text = (
                            "放回队列末尾"
                            if str(cfg.get("auto_register_failure_queue_mode") or "tail") == "tail"
                            else "仅在无可用新邮箱时使用"
                        )
                        self._log(
                            f"任务 {task_id} 失败：{email}（第 {failures}/{max_retries} 次），"
                            f"冷却 {cooldown} 秒后{queue_text}（原因: {error_text[:240]}）",
                            "warning",
                            task_id=task_id,
                            email=email,
                        )
                self._save_states()

    # ------------------------------------------------------------------
    # main loop
    # ------------------------------------------------------------------
    def _run(self) -> None:
        self._log("自动注册服务已启动", "success")
        final_status = "stopped"
        try:
            while not self._stop_event.is_set():
                cfg = get_auto_register_config()
                if not cfg.get("auto_register_enabled"):
                    self._log("自动注册开关已关闭，服务停止", "info")
                    final_status = "stopped"
                    return
                self._reap_active(cfg)
                provider = self._resolve_provider(cfg)
                pool_info = self._api_mailbox_snapshot(provider)
                if not pool_info.get("supported"):
                    self._status = "waiting"
                    message = str(pool_info.get("error") or "邮箱服务商不支持自动注册队列")
                    if message != self._idle_signature:
                        self._idle_signature = message
                        self._log(message, "error")
                    self._stop_event.wait(max(int(cfg.get("auto_register_poll_seconds") or 15), 2))
                    continue
                available_emails = list(pool_info.get("available_emails") or [])
                with self._lock:
                    active_emails = {
                        str(info.get("email") or "").strip().lower()
                        for info in self._active.values()
                    }
                slots = max(int(cfg.get("auto_register_concurrency") or 1) - len(active_emails), 0)
                candidates, fresh, retryable = self._select_queue(
                    available_emails,
                    cfg,
                    active_emails=active_emails,
                )
                if slots > 0 and candidates:
                    self._status = "running"
                    self._idle_signature = ""
                    self._last_idle_log_at = 0.0
                    for email in candidates[:slots]:
                        if self._stop_event.is_set():
                            break
                        key = email.strip().lower()
                        attempts = int((self._states.get(key) or {}).get("attempts") or 0)
                        try:
                            self._launch_task(email, attempts + 1, cfg, provider)
                        except Exception as exc:
                            self._log(
                                f"启动邮箱 {email} 的注册任务失败: {str(exc)[:300]}",
                                "error",
                                email=email,
                            )
                else:
                    self._status = "waiting"
                    now = time.time()
                    signature = (
                        f"available={len(available_emails)};fresh={len(fresh)};"
                        f"retry={len(retryable)};active={len(active_emails)};"
                        f"error={pool_info.get('error') or ''}"
                    )
                    if signature != self._idle_signature or now - self._last_idle_log_at >= 60:
                        self._idle_signature = signature
                        self._last_idle_log_at = now
                        if pool_info.get("error"):
                            self._log(
                                f"邮箱池暂不可用: {pool_info.get('error')}，"
                                f"等待 {cfg.get('auto_register_poll_seconds')} 秒后重试",
                                "warning",
                            )
                        elif active_emails:
                            self._log(
                                f"正在等待运行中的任务（{len(active_emails)} 个）；"
                                f"当前可分配邮箱 {len(available_emails)} 个",
                                "info",
                            )
                        else:
                            self._log(
                                f"暂无可分配邮箱（可用 {len(available_emails)} / "
                                f"重试冷却中 {len(retryable)}），继续检测；"
                                f"检查间隔 {cfg.get('auto_register_poll_seconds')} 秒",
                                "info",
                            )
                self._maybe_auto_recovery(cfg)
                if self._stop_event.wait(max(int(cfg.get("auto_register_poll_seconds") or 15), 2)):
                    break
        except Exception as exc:
            self._status = "error"
            final_status = "error"
            self._last_error = str(exc)
            self._log(f"自动注册服务异常停止: {str(exc)[:300]}", "error")
        finally:
            with self._lock:
                if self._status != "error":
                    self._status = final_status if final_status else "stopped"
                if self._thread is threading.current_thread():
                    self._thread = None
            if self._status != "error":
                self._log("自动注册服务已停止", "info")

    # ------------------------------------------------------------------
    # API snapshot
    # ------------------------------------------------------------------
    def snapshot(self) -> dict[str, Any]:
        cfg = get_auto_register_config()
        self._reap_active(cfg)
        provider = self._resolve_provider(cfg)
        pool_info = self._api_mailbox_snapshot(provider)
        available_emails = list(pool_info.get("available_emails") or [])
        with self._lock:
            active_emails = {
                str(info.get("email") or "").strip().lower()
                for info in self._active.values()
            }
        candidates, fresh, retryable = self._select_queue(
            available_emails,
            cfg,
            active_emails=active_emails,
        )
        with self._lock:
            try:
                pending_recovery = list_pending_recoverable_resources()
            except Exception:
                pending_recovery = []
            active_recovery = [dict(item) for item in self._recovery_active.values()]
            active_tasks = []
            for task_id, info in self._active.items():
                task = get_task(task_id) or {}
                active_tasks.append(
                    {
                        **info,
                        "status": task.get("status") or "unknown",
                        "progress": task.get("progress") or "",
                        "error": task.get("error") or "",
                    }
                )
            states = {
                email: dict(value)
                for email, value in self._states.items()
                if str(value.get("status") or "") != "success"
            }
            exhausted = [
                email for email, value in self._states.items()
                if int(value.get("failures") or 0)
                >= int(cfg.get("auto_register_failure_max_retries") or 3)
            ]
            return {
                "status": self._status,
                "running": bool(self._thread and self._thread.is_alive()),
                "last_error": self._last_error,
                "config": cfg,
                "stats": dict(self._stats),
                "recovery": {
                    "enabled": bool(cfg.get("auto_register_recovery_enabled")),
                    "concurrency": int(cfg.get("auto_register_recovery_concurrency") or 1),
                    "pending": pending_recovery,
                    "active": active_recovery,
                    "pending_count": len(pending_recovery),
                },
                "mailbox": {
                    "provider": provider,
                    "supported": bool(pool_info.get("supported")),
                    "total": int(pool_info.get("total") or 0),
                    "available": int(pool_info.get("available") or 0),
                    "fresh": len(fresh),
                    "retryable": len(retryable),
                    "active_emails": len(active_emails),
                    "exhausted": len(exhausted),
                    "selectable": len(candidates),
                    "error": str(pool_info.get("error") or ""),
                },
                "active_tasks": active_tasks,
                "email_states": states,
                "logs": list(self._logs),
                "state_file": str(STATE_PATH),
                "updated_at": _utcnow_iso(),
            }


auto_register_service = AutoRegisterService()
