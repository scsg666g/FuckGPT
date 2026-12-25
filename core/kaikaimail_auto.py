"""One explicitly started, bounded KaikaiMail run per server process."""
from collections import deque
from collections.abc import Callable
from datetime import datetime, timezone
from threading import Event, Lock, Thread
from time import monotonic, sleep
from uuid import uuid4

from pydantic import BaseModel, Field, model_validator

from core.kaikaimail import (
    KaikaiMailError, TemporaryQueryError, connection_options, download_export_content,
    export_summary, platform_overview, request_kaikaimail,
)
from core.kaikaimail_pool import append_kaikaimail_pool, kaikaimail_pool_path

LABELS = {"child": "子号", "mother": "母号"}


class Batch(BaseModel):
    batch: int = Field(ge=1, le=20000, strict=True)
    limit: int = Field(ge=0, strict=True)
    cost_cents: int = Field(gt=0, strict=True)


class AutoPlan(BaseModel):
    interval: int = Field(ge=1, le=86400, strict=True)
    child: Batch
    mother: Batch
    split_alias: bool = Field(default=False, strict=True)

    @model_validator(mode="after")
    def check_limits(self):
        if not self.child.limit and not self.mother.limit:
            raise ValueError("请至少开启一种邮箱")
        return self


class AutoRun:
    def __init__(self):
        self.lock = Lock()
        self.stop_requested = Event()
        self.status = "idle"
        self.plan = None
        self.counts = dict.fromkeys(LABELS, 0)
        self.stock_checks = 0
        self.last_checked_at = None
        self.out_of_stock = []
        self.stop_reason = ""
        self.charged = 0
        self.logs = deque(maxlen=200)
        self.run_id = ""

    def snapshot(self):
        with self.lock:
            return {
                "id": self.run_id, "status": self.status, "plan": self.plan,
                "counts": self.counts.copy(), "charged_cents": self.charged, "logs": list(self.logs),
                "stock_checks": self.stock_checks, "last_checked_at": self.last_checked_at,
                "out_of_stock": self.out_of_stock.copy(),
            }

    def _log(self, message, level="info", export_id=None):
        with self.lock:
            self.logs.appendleft({
                "time": datetime.now(timezone.utc).isoformat(), "level": level,
                "message": message, "export_id": export_id,
            })

    def start(self, plan: AutoPlan, read_config: Callable[[], dict]):
        config = read_config()
        if not config.get("kaikaimai_api_key", "").strip():
            raise KaikaiMailError("请先保存 KaikaiMail API Key", 400)
        path = config.get("kaikaimai_pool_file", "").strip()
        if plan.split_alias and not path:
            raise KaikaiMailError("开启邮箱分裂前，请先设置邮箱池文件路径", 400)
        try:
            pool = kaikaimail_pool_path(path) if path else None
        except (ValueError, RuntimeError, OSError) as exc:
            raise KaikaiMailError("请检查邮箱池 JSON 文件路径", 400) from exc
        with self.lock:
            if self.status in {"running", "waiting", "stopping"}:
                raise KaikaiMailError("已有自动获取任务正在运行", 409)
            self.run_id = uuid4().hex
            self.plan = plan
            self.counts = dict.fromkeys(LABELS, 0)
            self.stock_checks = 0
            self.last_checked_at = None
            self.out_of_stock = []
            self.stop_reason = ""
            self.charged = 0
            self.stop_requested.clear()
            self.status = "running"
            worker = Thread(target=self._run, args=(config, pool, read_config), daemon=True, name="kaikaimail-auto")
            try:
                worker.start()
            except RuntimeError as exc:
                self.status = "error"
                raise KaikaiMailError("启动自动获取失败", 503) from exc

    def stop(self, *, shutdown=False):
        with self.lock:
            if self.status in {"running", "waiting"}:
                self.stop_reason = "服务关闭" if shutdown else "收到停止请求"
                self.status = "stopping"
                self.stop_requested.set()

    def _run(self, config, pool, read_config):
        self._log(f"开始新一轮，每 {self.plan.interval} 秒检查库存，子号上限 {self.plan.child.limit}，母号上限 {self.plan.mother.limit}")
        try:
            status = self._cycle(config, pool, read_config)
            self._log("所有已启用类型均已达到本轮上限" if status == "completed" else f"{self.stop_reason}，已停止自动获取")
        except KaikaiMailError as exc:
            status = "error"
            self._log(f"{exc}，本轮已停止", "error")
        except Exception:
            status = "error"
            self._log("运行异常，本轮已停止。请核对平台提取记录后再开始。", "error")
        with self.lock:
            self.status = status

    def _cycle(self, config, pool, read_config):
        # A stockout never removes a type. Only its own settled count can finish it.
        pending = {k: getattr(self.plan, k) for k in LABELS if getattr(self.plan, k).limit}
        recovery_delay = max(30, self.plan.interval, connection_options(config)[3])
        waiting = False
        while not self.stop_requested.is_set():
            if read_config() != config:
                raise KaikaiMailError("邮箱服务配置已更改，请重新确认")
            started = monotonic()
            try:
                data = platform_overview(config, log=self._log, stop=self.stop_requested)
            except TemporaryQueryError as exc:
                with self.lock:
                    if self.stop_requested.is_set():
                        return "stopped"
                    self.status = "waiting"
                self._log(f"{exc}，暂停下单，{recovery_delay} 秒后重新查询", "warning")
                waiting = True
                self.stop_requested.wait(recovery_delay)
                continue
            if waiting:
                with self.lock:
                    if self.stop_requested.is_set():
                        return "stopped"
                    self.status = "running"
                self._log(f"连接已恢复，重新核对余额和库存用时 {monotonic() - started:.1f} 秒", "success")
                waiting = False
            with self.lock:
                if self.stop_requested.is_set():
                    return "stopped"
                self.stock_checks += 1
                self.last_checked_at = datetime.now(timezone.utc).isoformat()
                previously_empty = self.out_of_stock
                self.out_of_stock = [k for k in pending if data[k] == 0]
            available = data["available_points_cents"]
            for kind, rule in list(pending.items()):
                if self.stop_requested.is_set():
                    return "stopped"
                label = LABELS[kind]
                remaining = rule.limit - self.counts[kind]
                if data[f"{kind}_cost_cents"] != rule.cost_cents:
                    raise KaikaiMailError(f"{label}单价变化，请刷新后确认")
                if available < rule.cost_cents:
                    continue
                quantity = min(rule.batch, remaining, data[kind], available // rule.cost_cents)
                if not quantity:
                    if kind not in previously_empty:
                        self._log(f"{label}暂无库存，按 {self.plan.interval} 秒间隔继续检查")
                    continue
                if kind in previously_empty:
                    self._log(f"{label}已补货，继续获取，剩余 {remaining} 个")
                if read_config() != config:
                    raise KaikaiMailError("邮箱服务配置已更改，请重新确认")
                if self.stop_requested.is_set():
                    return "stopped"
                available -= self._order(config, pool, kind, quantity)
                if self.counts[kind] >= rule.limit:
                    del pending[kind]
                    if pending and not self.stop_requested.is_set():
                        others = "、".join(LABELS[k] for k in pending)
                        self._log(f"{label}已达上限 {rule.limit} 个，继续检查{others}库存", "success")

            if self.stop_requested.is_set():
                return "stopped"
            if not pending:
                return "completed"
            if available < min(rule.cost_cents for rule in pending.values()):
                raise KaikaiMailError("剩余可用积分不足")
            self.stop_requested.wait(self.plan.interval)
        return "stopped"

    def _order(self, config, pool, kind, quantity):
        label = LABELS[kind]
        self._log(f"提交{label} {quantity} 个")
        # Never submit another order on an ambiguous response. Finish settling
        # an already submitted batch even when the user requests a stop.
        try:
            order = export_summary(request_kaikaimail(
                config, "POST", "/exports", headers={"Idempotency-Key": uuid4().hex}, log=self._log,
                json={"account_type": kind, "count": quantity},
            ))
            export_id = order["id"]
            deadline = monotonic() + 600
            while order["status"] in {"queued", "running", "writing"}:
                if monotonic() >= deadline:
                    raise KaikaiMailError("订单等待超时")
                sleep(2)
                try:
                    result = request_kaikaimail(config, "GET", f"/exports/{export_id}", log=self._log)
                except TemporaryQueryError as exc:
                    if self.stop_requested.is_set() or monotonic() + 30 >= deadline:
                        raise
                    self._log(f"{exc}，30 秒后继续查询订单 {export_id}", "warning")
                    if self.stop_requested.wait(30):
                        raise
                    continue
                order = export_summary(result)
                if order["id"] != export_id:
                    raise KaikaiMailError("订单编号不一致")
        except KaikaiMailError as exc:
            raise KaikaiMailError(f"{exc}，请核对平台提取记录") from exc
        if order["status"] != "completed":
            raise KaikaiMailError(f"{label}提取失败或已冲正")
        actual, charged = order["actual_count"], order["charged_cents"]
        if type(actual) is not int or not 0 < actual <= quantity or type(charged) is not int or charged < 0:
            raise KaikaiMailError("结算数据异常，请核对平台提取记录")
        with self.lock:
            self.counts[kind] += actual
            self.charged += charged
        self._log(f"{label}已获取 {actual} 个，扣除 {charged / 100:g} 积分", "success", export_id)
        if pool:
            try:
                content = download_export_content(config, export_id, log=self._log)
                added, aliases = append_kaikaimail_pool(pool, content, split_alias=self.plan.split_alias)
            except KaikaiMailError as exc:
                raise KaikaiMailError(f"邮箱已购买，{exc}，请从日志下载文件") from exc
            except (OSError, ValueError) as exc:
                raise KaikaiMailError("邮箱已购买但写入失败，请从日志下载文件") from exc
            summary = f"邮箱池新增 {added - aliases} 个{label}"
            if self.plan.split_alias:
                summary += f"，新增 {aliases} 个别名"
            self._log(summary)
        if charged > actual * getattr(self.plan, kind).cost_cents:
            raise KaikaiMailError("实际费用超出预计，请核对平台提取记录")
        return charged


auto_run = AutoRun()
