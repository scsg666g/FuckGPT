import { useEffect, useMemo, useRef, useState } from "react";
import { useSearchParams } from "react-router-dom";
import {
  Activity,
  Bot,
  CheckCircle2,
  ChevronLeft,
  ChevronRight,
  Clock,
  ListChecks,
  Mail,
  Play,
  RefreshCw,
  RotateCcw,
  Save,
  Square,
  Trash2,
  TriangleAlert,
} from "lucide-react";
import { apiFetch } from "@/lib/utils";
import { getConfigOptions } from "@/lib/app-data";
import type { ConfigOptionsResponse } from "@/lib/config-options";
import { Button } from "@/components/ui/button";

type AutoLog = {
  id: number;
  time: string;
  level: string;
  message: string;
};

type ActiveAutoTask = {
  task_id: string;
  email: string;
  attempt: number;
  started_at?: number;
  provider?: string;
  executor?: string;
  proxy_label?: string;
  status?: string;
  progress?: string;
  error?: string;
};

type AutoMailboxSummary = {
  provider?: string;
  supported?: boolean;
  total?: number;
  available?: number;
  fresh?: number;
  retryable?: number;
  active_emails?: number;
  exhausted?: number;
  selectable?: number;
  error?: string;
};

type AutoRegisterStats = {
  launched?: number;
  succeeded?: number;
  failed?: number;
  retry_waiting?: number;
  exhausted?: number;
  recovered?: number;
  recovery_failed?: number;
};

type PendingRecoveryItem = {
  resource_id: number;
  email: string;
  provider_name?: string;
  review_category?: string;
  failure_code?: string;
  recovery_attempts?: number;
  recovery_next_at?: number;
  recovery_last_error?: string;
  recovery_exhausted?: boolean;
  last_failure_reason?: string;
};

type ActiveRecoveryItem = {
  resource_id: number;
  email: string;
  started_at?: number;
  manual?: boolean;
  status?: string;
};

type AutoRecoveryStatus = {
  enabled?: boolean;
  concurrency?: number;
  pending?: PendingRecoveryItem[];
  active?: ActiveRecoveryItem[];
  pending_count?: number;
};

type AutoRegisterStatus = {
  status?: string;
  running?: boolean;
  last_error?: string;
  config?: Record<string, unknown>;
  stats?: AutoRegisterStats;
  mailbox?: AutoMailboxSummary;
  active_tasks?: ActiveAutoTask[];
  recovery?: AutoRecoveryStatus;
  logs?: AutoLog[];
};

function asRecord(value: unknown): Record<string, unknown> {
  return value && typeof value === "object" && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : {};
}

function asText(value: unknown, fallback = ""): string {
  return typeof value === "string" ? value : value == null ? fallback : String(value);
}

function asNumber(value: unknown, fallback = 0): number {
  const parsed = Number(value);
  return Number.isFinite(parsed) ? parsed : fallback;
}

function asBoolean(value: unknown): boolean {
  if (typeof value === "boolean") return value;
  const text = asText(value).trim().toLowerCase();
  return ["1", "true", "yes", "on"].includes(text);
}

function parseAutoRegisterStatus(raw: unknown): AutoRegisterStatus {
  const data = asRecord(raw);
  const mailboxRaw = asRecord(data.mailbox);
  const statsRaw = asRecord(data.stats);
  const recoveryRaw = asRecord(data.recovery);
  const activeRaw = Array.isArray(data.active_tasks) ? data.active_tasks : [];
  const logsRaw = Array.isArray(data.logs) ? data.logs : [];
  return {
    status: asText(data.status, "stopped"),
    running: asBoolean(data.running),
    last_error: asText(data.last_error),
    config: asRecord(data.config),
    stats: {
      launched: asNumber(statsRaw.launched),
      succeeded: asNumber(statsRaw.succeeded),
      failed: asNumber(statsRaw.failed),
      retry_waiting: asNumber(statsRaw.retry_waiting),
      exhausted: asNumber(statsRaw.exhausted),
      recovered: asNumber(statsRaw.recovered),
      recovery_failed: asNumber(statsRaw.recovery_failed),
    },
    recovery: {
      enabled: asBoolean(recoveryRaw.enabled),
      pending_count: asNumber(recoveryRaw.pending_count),
      pending: (Array.isArray(recoveryRaw.pending) ? recoveryRaw.pending : []).map((item) => {
        const row = asRecord(item);
        return {
          resource_id: asNumber(row.resource_id),
          email: asText(row.email),
          provider_name: asText(row.provider_name),
          review_category: asText(row.review_category),
          failure_code: asText(row.failure_code),
          recovery_attempts: asNumber(row.recovery_attempts),
          recovery_next_at: asNumber(row.recovery_next_at),
          recovery_last_error: asText(row.recovery_last_error),
          recovery_exhausted: asBoolean(row.recovery_exhausted),
          last_failure_reason: asText(row.last_failure_reason),
        };
      }),
      active: (Array.isArray(recoveryRaw.active) ? recoveryRaw.active : []).map((item) => {
        const row = asRecord(item);
        return {
          resource_id: asNumber(row.resource_id),
          email: asText(row.email),
          started_at: asNumber(row.started_at),
          manual: asBoolean(row.manual),
          status: asText(row.status),
        };
      }),
    },
    mailbox: {
      provider: asText(mailboxRaw.provider),
      supported: mailboxRaw.supported === undefined ? true : asBoolean(mailboxRaw.supported),
      total: asNumber(mailboxRaw.total),
      available: asNumber(mailboxRaw.available),
      fresh: asNumber(mailboxRaw.fresh),
      retryable: asNumber(mailboxRaw.retryable),
      active_emails: asNumber(mailboxRaw.active_emails),
      exhausted: asNumber(mailboxRaw.exhausted),
      selectable: asNumber(mailboxRaw.selectable),
      error: asText(mailboxRaw.error),
    },
    active_tasks: activeRaw.map((item) => {
      const task = asRecord(item);
      return {
        task_id: asText(task.task_id),
        email: asText(task.email),
        attempt: asNumber(task.attempt, 1),
        started_at: asNumber(task.started_at),
        provider: asText(task.provider),
        executor: asText(task.executor),
        proxy_label: asText(task.proxy_label),
        status: asText(task.status),
        progress: asText(task.progress),
        error: asText(task.error),
      };
    }),
    logs: logsRaw.map((item, index) => {
      const log = asRecord(item);
      return {
        id: asNumber(log.id, index + 1),
        time: asText(log.time),
        level: asText(log.level, "info"),
        message: asText(log.message),
      };
    }),
  };
}

type AutoRegisterForm = {
  auto_register_enabled: boolean;
  auto_register_executor: string;
  auto_register_proxy_mode: string;
  auto_register_proxy_value: string;
  auto_register_mail_provider: string;
  auto_register_concurrency: number;
  auto_register_poll_seconds: number;
  auto_register_enable_2fa: boolean;
  auto_register_2fa_proxy_mode: string;
  auto_register_codex_oauth: boolean;
  auto_register_failure_queue_mode: string;
  auto_register_failure_cooldown_seconds: number;
  auto_register_failure_max_retries: number;
  auto_register_recovery_enabled: boolean;
  auto_register_recovery_proxy_mode: string;
  auto_register_recovery_proxy_value: string;
  auto_register_recovery_otp_timeout_seconds: number;
  auto_register_recovery_enable_2fa: boolean;
  auto_register_recovery_concurrency: number;
  auto_register_recovery_max_attempts: number;
  auto_register_recovery_cooldown_seconds: number;
};

const DEFAULT_FORM: AutoRegisterForm = {
  auto_register_enabled: false,
  auto_register_executor: "protocol",
  auto_register_proxy_mode: "direct",
  auto_register_proxy_value: "",
  auto_register_mail_provider: "api_mailbox",
  auto_register_concurrency: 1,
  auto_register_poll_seconds: 15,
  auto_register_enable_2fa: true,
  auto_register_2fa_proxy_mode: "follow_platform",
  auto_register_codex_oauth: false,
  auto_register_failure_queue_mode: "tail",
  auto_register_failure_cooldown_seconds: 300,
  auto_register_failure_max_retries: 3,
  auto_register_recovery_enabled: false,
  auto_register_recovery_proxy_mode: "follow_platform",
  auto_register_recovery_proxy_value: "",
  auto_register_recovery_otp_timeout_seconds: 180,
  auto_register_recovery_enable_2fa: true,
  auto_register_recovery_concurrency: 2,
  auto_register_recovery_max_attempts: 2,
  auto_register_recovery_cooldown_seconds: 600,
};

function normalizeForm(config: unknown): AutoRegisterForm {
  const data = asRecord(config);
  return {
    auto_register_enabled: asBoolean(data.auto_register_enabled),
    auto_register_executor: asText(data.auto_register_executor, "protocol") || "protocol",
    auto_register_proxy_mode: asText(data.auto_register_proxy_mode, "direct") || "direct",
    auto_register_proxy_value: asText(data.auto_register_proxy_value),
    auto_register_mail_provider: asText(data.auto_register_mail_provider, "api_mailbox") || "api_mailbox",
    auto_register_concurrency: asNumber(data.auto_register_concurrency, 1),
    auto_register_poll_seconds: asNumber(data.auto_register_poll_seconds, 15),
    auto_register_enable_2fa: asBoolean(data.auto_register_enable_2fa),
    auto_register_2fa_proxy_mode: asText(data.auto_register_2fa_proxy_mode, "follow_platform") || "follow_platform",
    auto_register_codex_oauth: asBoolean(data.auto_register_codex_oauth),
    auto_register_failure_queue_mode: asText(data.auto_register_failure_queue_mode, "tail") || "tail",
    auto_register_failure_cooldown_seconds: asNumber(data.auto_register_failure_cooldown_seconds, 300),
    auto_register_failure_max_retries: asNumber(data.auto_register_failure_max_retries, 3),
    auto_register_recovery_enabled: asBoolean(data.auto_register_recovery_enabled),
    auto_register_recovery_proxy_mode: asText(data.auto_register_recovery_proxy_mode, "follow_platform") || "follow_platform",
    auto_register_recovery_proxy_value: asText(data.auto_register_recovery_proxy_value),
    auto_register_recovery_otp_timeout_seconds: asNumber(data.auto_register_recovery_otp_timeout_seconds, 180),
    auto_register_recovery_enable_2fa: asBoolean(data.auto_register_recovery_enable_2fa),
    auto_register_recovery_concurrency: asNumber(data.auto_register_recovery_concurrency, 2),
    auto_register_recovery_max_attempts: asNumber(data.auto_register_recovery_max_attempts, 2),
    auto_register_recovery_cooldown_seconds: asNumber(data.auto_register_recovery_cooldown_seconds, 600),
  };
}

function statusLabel(status: string) {
  const labels: Record<string, string> = {
    running: "运行中",
    waiting: "等待可用邮箱",
    stopped: "已停止",
    stopping: "停止中",
    error: "运行异常",
  };
  return labels[status] || status || "未知";
}

function statusClass(status: string) {
  if (status === "running") return "border-emerald-500/30 bg-emerald-500/10 text-emerald-500";
  if (status === "waiting") return "border-amber-500/30 bg-amber-500/10 text-amber-500";
  if (status === "error") return "border-red-500/30 bg-red-500/10 text-red-400";
  return "border-[var(--border)] bg-[var(--chip-bg)] text-[var(--text-muted)]";
}

function logLevelClass(level: string) {
  if (level === "success") return "text-emerald-500";
  if (level === "warning") return "text-amber-500";
  if (level === "error") return "text-red-400";
  return "text-[var(--text-secondary)]";
}

function formatTime(value: string) {
  if (!value) return "-";
  try {
    return new Date(value).toLocaleTimeString();
  } catch {
    return value;
  }
}

const PENDING_RECOVERY_PAGE_SIZE = 10;

export default function AutoRegisterPage() {
  const [searchParams] = useSearchParams();
  const activeTab = searchParams.get("tab") === "recovery" ? "recovery" : "config";
  const [status, setStatus] = useState<AutoRegisterStatus | null>(null);
  const [selectedRecoveryIds, setSelectedRecoveryIds] = useState<number[]>([]);
  const [recoveryPage, setRecoveryPage] = useState(1);
  const [form, setForm] = useState<AutoRegisterForm>(DEFAULT_FORM);
  const [formDirty, setFormDirty] = useState(false);
  const formDirtyRef = useRef(false);
  const [options, setOptions] = useState<ConfigOptionsResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");
  const [error, setError] = useState("");
  const logBoxRef = useRef<HTMLDivElement | null>(null);

  const applyStatus = (next: unknown, syncForm: boolean) => {
    const parsed = parseAutoRegisterStatus(next);
    setStatus(parsed);
    if (syncForm && !formDirtyRef.current) {
      setForm(normalizeForm(parsed.config));
    }
  };

  useEffect(() => {
    let mounted = true;
    Promise.all([
      apiFetch("/auto-register/status"),
      getConfigOptions().catch(() => null),
    ]).then(([nextStatus, nextOptions]) => {
      if (!mounted) return;
      setOptions(nextOptions as ConfigOptionsResponse | null);
      const parsed = parseAutoRegisterStatus(nextStatus);
      setStatus(parsed);
      setForm(normalizeForm(parsed.config));
      setLoading(false);
    }).catch((exc) => {
      if (!mounted) return;
      setError(exc instanceof Error ? exc.message : "加载自动注册配置失败");
      setLoading(false);
    });
    const timer = window.setInterval(() => {
      apiFetch("/auto-register/status")
        .then((next) => { if (mounted) applyStatus(next, true); })
        .catch(() => {});
    }, 2000);
    return () => {
      mounted = false;
      window.clearInterval(timer);
    };
  }, []);

  useEffect(() => {
    const box = logBoxRef.current;
    if (box) box.scrollTop = box.scrollHeight;
  }, [status?.logs?.length]);

  useEffect(() => {
    const pendingRows = status?.recovery?.pending || [];
    const activeIds = new Set((status?.recovery?.active || []).map((item) => item.resource_id));
    const allowedIds = new Set(
      pendingRows
        .filter((item) => !activeIds.has(item.resource_id))
        .map((item) => item.resource_id),
    );
    setSelectedRecoveryIds((prev) => {
      const next = prev.filter((id) => allowedIds.has(id));
      return next.length === prev.length ? prev : next;
    });
  }, [status?.recovery?.pending, status?.recovery?.active]);

  useEffect(() => {
    const total = (status?.recovery?.pending || []).length;
    const maxPage = Math.max(1, Math.ceil(total / PENDING_RECOVERY_PAGE_SIZE));
    setRecoveryPage((prev) => Math.min(prev, maxPage));
  }, [status?.recovery?.pending?.length]);

  const update = <K extends keyof AutoRegisterForm>(key: K, value: AutoRegisterForm[K]) => {
    setForm((prev) => ({ ...prev, [key]: value }));
    formDirtyRef.current = true;
    setFormDirty(true);
    setMessage("");
    setError("");
  };

  const saveConfig = async () => {
    setBusy(true);
    setError("");
    setMessage("");
    try {
      const payload = { ...form };
      if (form.auto_register_enabled
        && (form.auto_register_proxy_mode === "manual" && !form.auto_register_proxy_value.trim())) {
        throw new Error("手动代理模式需要填写代理地址");
      }
      const res = await apiFetch("/auto-register/config", {
        method: "PUT",
        body: JSON.stringify(payload),
      });
      const response = asRecord(res);
      applyStatus(response.status, false);
      setForm(normalizeForm(response.config || payload));
      formDirtyRef.current = false;
      setFormDirty(false);
      setMessage("配置已保存（未启动服务，启动请点击“启动自动注册”）");
    } catch (exc) {
      setError(exc instanceof Error ? exc.message : "保存配置失败");
    } finally {
      setBusy(false);
    }
  };

  const startService = async () => {
    setBusy(true);
    setError("");
    setMessage("");
    try {
      if (form.auto_register_proxy_mode === "manual" && !form.auto_register_proxy_value.trim()) {
        throw new Error("手动代理模式需要填写代理地址");
      }
      const startPayload = { ...form, auto_register_enabled: true };
      const saveRes = await apiFetch("/auto-register/config", {
        method: "PUT",
        body: JSON.stringify(startPayload),
      });
      const saveResponse = asRecord(saveRes);
      const startRes = await apiFetch("/auto-register/start", { method: "POST" });
      const startResponse = asRecord(startRes);
      applyStatus(startResponse.status || saveResponse.status, false);
      setForm(normalizeForm(startResponse.config || saveResponse.config || startPayload));
      formDirtyRef.current = false;
      setFormDirty(false);
      setMessage("自动注册已启动");
    } catch (exc) {
      setError(exc instanceof Error ? exc.message : "启动失败");
    } finally {
      setBusy(false);
    }
  };

  const stopService = async () => {
    setBusy(true);
    setError("");
    setMessage("");
    try {
      const res = await apiFetch("/auto-register/stop", { method: "POST" });
      const response = asRecord(res);
      applyStatus(response.status || response, false);
      setForm((prev) => ({ ...prev, auto_register_enabled: false }));
      formDirtyRef.current = false;
      setFormDirty(false);
      setMessage("自动注册已停止");
    } catch (exc) {
      setError(exc instanceof Error ? exc.message : "停止失败");
    } finally {
      setBusy(false);
    }
  };

  const toggleRecoverySelection = (resourceId: number) => {
    setSelectedRecoveryIds((prev) =>
      prev.includes(resourceId)
        ? prev.filter((id) => id !== resourceId)
        : [...prev, resourceId],
    );
  };

  const toggleRecoveryPageSelection = () => {
    const pendingRows = status?.recovery?.pending || [];
    const activeIds = new Set((status?.recovery?.active || []).map((item) => item.resource_id));
    const pageCount = Math.max(1, Math.ceil(pendingRows.length / PENDING_RECOVERY_PAGE_SIZE));
    const page = Math.min(Math.max(recoveryPage, 1), pageCount);
    const pageIds = pendingRows
      .slice((page - 1) * PENDING_RECOVERY_PAGE_SIZE, page * PENDING_RECOVERY_PAGE_SIZE)
      .filter((item) => !activeIds.has(item.resource_id))
      .map((item) => item.resource_id);
    if (pageIds.length === 0) return;
    setSelectedRecoveryIds((prev) => {
      const allSelected = pageIds.every((id) => prev.includes(id));
      if (allSelected) return prev.filter((id) => !pageIds.includes(id));
      return Array.from(new Set([...prev, ...pageIds]));
    });
  };

  const triggerBatchRecovery = async () => {
    const pendingRows = status?.recovery?.pending || [];
    const activeIds = new Set((status?.recovery?.active || []).map((item) => item.resource_id));
    const ids = selectedRecoveryIds.filter(
      (id) => pendingRows.some((item) => item.resource_id === id) && !activeIds.has(id),
    );
    if (ids.length === 0) {
      setError("没有可恢复的已选邮箱");
      return;
    }
    if (!window.confirm(`对选中的 ${ids.length} 个待复核邮箱执行登录恢复？\n\n批量恢复将按配置的恢复并发数执行，可与正常邮箱注册同时运行。`)) return;
    setBusy(true);
    setError("");
    setMessage("");
    try {
      const res = await apiFetch("/auto-register/recover-batch", {
        method: "POST",
        body: JSON.stringify({ resource_ids: ids }),
      });
      const response = asRecord(res);
      applyStatus(response.status, false);
      if (response.ok) {
        setSelectedRecoveryIds([]);
        setMessage(String(response.message || `已提交 ${ids.length} 个登录恢复任务`));
      } else {
        setError(String(response.message || "启动批量恢复失败"));
      }
    } catch (exc) {
      setError(exc instanceof Error ? exc.message : "启动批量恢复失败");
    } finally {
      setBusy(false);
    }
  };

  const deleteRecoveryRecords = async (resourceIds: number[]) => {
    const pendingRows = status?.recovery?.pending || [];
    const activeIds = new Set((status?.recovery?.active || []).map((item) => item.resource_id));
    const targetIds = Array.from(new Set(resourceIds)).filter(
      (id) => pendingRows.some((item) => item.resource_id === id) && !activeIds.has(id),
    );
    if (targetIds.length === 0) {
      setError("没有可删除的待复核记录");
      return;
    }
    if (!window.confirm(`删除选中的 ${targetIds.length} 条待复核记录？\n\n仅从待复核列表删除并归档邮箱资源，不会删除已保存的账号或邮箱账号。`)) return;
    setBusy(true);
    setError("");
    setMessage("");
    try {
      const res = await apiFetch("/auto-register/recovery/delete", {
        method: "POST",
        body: JSON.stringify({ resource_ids: targetIds }),
      });
      const response = asRecord(res);
      applyStatus(response.status, false);
      setSelectedRecoveryIds((prev) => prev.filter((id) => !targetIds.includes(id)));
      if (response.ok) {
        setMessage(String(response.message || `已删除 ${targetIds.length} 条待复核记录`));
      } else {
        setError(String(response.message || "删除待复核记录失败"));
      }
    } catch (exc) {
      setError(exc instanceof Error ? exc.message : "删除待复核记录失败");
    } finally {
      setBusy(false);
    }
  };

  const triggerRecovery = async (resourceId: number, email: string) => {
    if (!window.confirm(`对 ${email} 执行待复核登录恢复？\n\n将尝试：邮箱 OTP 重置密码/验证码登录/补设密码，并自动开启 2FA。`)) return;
    setBusy(true);
    setError("");
    setMessage("");
    try {
      const res = await apiFetch("/auto-register/recover", {
        method: "POST",
        body: JSON.stringify({ resource_id: resourceId }),
      });
      const response = asRecord(res);
      applyStatus(response.status, false);
      const result = asRecord(response);
      setMessage(String(result.message || `已启动 ${email} 的登录恢复，请查看运行日志`));
    } catch (exc) {
      setError(exc instanceof Error ? exc.message : "启动邮箱恢复失败");
    } finally {
      setBusy(false);
    }
  };

  const resetRetries = async () => {
    if (!window.confirm("清空所有失败邮箱的重试计数与冷却状态？已成功账号不受影响。")) return;
    setBusy(true);
    setError("");
    try {
      const next = await apiFetch("/auto-register/reset-retries", {
        method: "POST",
        body: JSON.stringify({ email: "" }),
      });
      applyStatus(next, false);
      setMessage("失败邮箱重试状态已重置");
    } catch (exc) {
      setError(exc instanceof Error ? exc.message : "重置失败");
    } finally {
      setBusy(false);
    }
  };

  const executorOptions = useMemo(() => {
    const fromConfig = options?.executor_options || [];
    if (fromConfig.length > 0) {
      return fromConfig.filter((item) => ["protocol", "browser_protocol", "browser", "headless", "headed"].includes(String(item.value)));
    }
    return [
      { value: "protocol", label: "协议模式" },
      { value: "browser_protocol", label: "浏览器协议模式" },
      { value: "browser", label: "浏览器模式" },
    ];
  }, [options]);

  const mailboxOptions = useMemo(() => {
    const list = options?.mailbox_providers || [];
    if (list.length > 0) {
      return list.map((item) => ({
        value: String(item.value || item.provider_key || ""),
        label: String(item.label || item.value || item.provider_key || ""),
      }));
    }
    return [{ value: "api_mailbox", label: "API 邮箱池" }];
  }, [options]);

  const logs = Array.isArray(status?.logs) ? status.logs : [];
  const activeTasks = Array.isArray(status?.active_tasks) ? status.active_tasks : [];
  const mailbox = status?.mailbox || {};
  const stats = status?.stats || {};
  const recovery = status?.recovery || {};
  const pendingRecovery = recovery.pending || [];
  const activeRecovery = recovery.active || [];
  const recoveryPageCount = Math.max(1, Math.ceil(pendingRecovery.length / PENDING_RECOVERY_PAGE_SIZE));
  const currentRecoveryPage = Math.min(Math.max(recoveryPage, 1), recoveryPageCount);
  const pagedRecovery = pendingRecovery.slice(
    (currentRecoveryPage - 1) * PENDING_RECOVERY_PAGE_SIZE,
    currentRecoveryPage * PENDING_RECOVERY_PAGE_SIZE,
  );
  const activeRecoveryIds = new Set(activeRecovery.map((item) => item.resource_id));
  const pageSelectableIds = pagedRecovery
    .filter((item) => !activeRecoveryIds.has(item.resource_id))
    .map((item) => item.resource_id);
  const allPageRecoverySelected = pageSelectableIds.length > 0 && pageSelectableIds.every((id) => selectedRecoveryIds.includes(id));
  const selectedRecoveryCount = selectedRecoveryIds.length;
  const serviceStatus = String(status?.status || "stopped");
  const running = Boolean(status?.running || serviceStatus === "running" || serviceStatus === "waiting");

  if (loading) {
    return <div className="p-6 text-sm text-[var(--text-muted)]">加载自动注册配置中...</div>;
  }

  return (
    <div className="auto-register-page space-y-5">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <div className="flex items-center gap-2">
            <span className="rounded-xl bg-[var(--accent-soft)] p-2 text-[var(--text-accent)]"><Bot size={20} /></span>
            <div>
              <h1 className="text-lg font-semibold text-[var(--text-primary)]">自动注册</h1>
              <p className="mt-0.5 text-xs text-[var(--text-muted)]">
                {activeTab === "recovery"
                  ? "管理 pending_review 待复核邮箱：单个/批量登录恢复、删除记录与分页查看。"
                  : "检测 API 邮箱池可用邮箱后自动创建注册任务；支持代理、执行方式、2FA、失败冷却与重试队列配置。"}
              </p>
            </div>
          </div>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <span className={`rounded-full border px-2.5 py-1 text-xs font-medium ${statusClass(serviceStatus)}`}>
            {statusLabel(serviceStatus)}
          </span>
          {running ? (
            <Button variant="outline" size="sm" onClick={stopService} disabled={busy}>
              <Square className="mr-1.5 h-3.5 w-3.5" />停止
            </Button>
          ) : (
            <Button size="sm" onClick={startService} disabled={busy}>
              <Play className="mr-1.5 h-3.5 w-3.5" />启动自动注册
            </Button>
          )}
          <Button variant="outline" size="sm" onClick={() => saveConfig()} disabled={busy || !formDirty}>
            <Save className="mr-1.5 h-3.5 w-3.5" />保存配置
          </Button>
        </div>
      </div>

      {message ? <div className="rounded-xl border border-emerald-500/25 bg-emerald-500/10 px-4 py-2 text-sm text-emerald-500">{message}</div> : null}
      {error ? <div className="rounded-xl border border-red-500/25 bg-red-500/10 px-4 py-2 text-sm text-red-400">{error}</div> : null}
      {status?.last_error ? <div className="rounded-xl border border-red-500/25 bg-red-500/10 px-4 py-2 text-sm text-red-400">最近错误: {status.last_error}</div> : null}

      {activeTab === "config" ? (
        <>
      <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
        <div className="rounded-xl border border-[var(--border)] bg-[var(--bg-card)] p-4">
          <div className="flex items-center justify-between text-xs text-[var(--text-muted)]">邮箱池可用<Mail size={15} /></div>
          <div className="mt-2 text-xl font-semibold text-[var(--text-primary)]">{mailbox.available ?? 0}</div>
          <div className="mt-1 text-[11px] text-[var(--text-muted)]">
            新邮箱 {mailbox.fresh ?? 0} · 可重试 {mailbox.retryable ?? 0} · 已耗尽 {mailbox.exhausted ?? 0}
          </div>
        </div>
        <div className="rounded-xl border border-[var(--border)] bg-[var(--bg-card)] p-4">
          <div className="flex items-center justify-between text-xs text-[var(--text-muted)]">运行任务 / 并发<Activity size={15} /></div>
          <div className="mt-2 text-xl font-semibold text-[var(--text-primary)]">{activeTasks.length} / {form.auto_register_concurrency}</div>
          <div className="mt-1 text-[11px] text-[var(--text-muted)]">当前运行中注册 Worker</div>
        </div>
        <div className="rounded-xl border border-[var(--border)] bg-[var(--bg-card)] p-4">
          <div className="flex items-center justify-between text-xs text-[var(--text-muted)]">累计成功<CheckCircle2 size={15} /></div>
          <div className="mt-2 text-xl font-semibold text-emerald-500">{stats.succeeded ?? 0}</div>
          <div className="mt-1 text-[11px] text-[var(--text-muted)]">累计启动 {stats.launched ?? 0} 次</div>
        </div>
        <div className="rounded-xl border border-[var(--border)] bg-[var(--bg-card)] p-4">
          <div className="flex items-center justify-between text-xs text-[var(--text-muted)]">失败 / 重试等待<TriangleAlert size={15} /></div>
          <div className="mt-2 text-xl font-semibold text-amber-500">{stats.failed ?? 0}</div>
          <div className="mt-1 text-[11px] text-[var(--text-muted)]">
            等待重试 {mailbox.retryable ?? 0} · 已耗尽 {mailbox.exhausted ?? 0}
          </div>
        </div>
      </div>

      {mailbox.supported === false ? (
        <div className="rounded-xl border border-amber-500/25 bg-amber-500/10 px-4 py-3 text-sm text-amber-500">
          {mailbox.error || "当前邮箱服务商不支持自动注册队列，请选择 api_mailbox。"}
        </div>
      ) : null}
      {mailbox.error && mailbox.supported !== false ? (
        <div className="rounded-xl border border-amber-500/25 bg-amber-500/10 px-4 py-2 text-xs text-amber-500">
          邮箱池状态: {mailbox.error}
        </div>
      ) : null}
        </>
      ) : null}

      <div className="grid gap-5 xl:grid-cols-[minmax(0,1.15fr)_minmax(360px,0.85fr)]">
        <div className="space-y-5">
          {activeTab === "config" ? (
            <>
          <section className="rounded-xl border border-[var(--border)] bg-[var(--bg-card)] p-5">
            <h2 className="text-sm font-semibold text-[var(--text-primary)]">开关与注册配置</h2>
            <p className="mt-1 text-xs text-[var(--text-muted)]">保存后立即生效；开启开关后服务会持续检测可用邮箱并自动创建注册任务。</p>
            <div className="mt-4 grid gap-4 sm:grid-cols-2">
              <label className="flex items-center justify-between gap-3 rounded-xl border border-[var(--border)] px-3 py-2.5 sm:col-span-2">
                <span>
                  <span className="block text-sm font-medium text-[var(--text-primary)]">启用自动注册</span>
                  <span className="mt-0.5 block text-xs text-[var(--text-muted)]">保存配置只保存参数；服务启停请使用右上角“启动/停止”按钮</span>
                </span>
                <input
                  type="checkbox"
                  checked={form.auto_register_enabled}
                  onChange={(e) => update("auto_register_enabled", e.target.checked)}
                  className="h-5 w-5 accent-[var(--accent)]"
                />
              </label>

              <label className="block text-xs text-[var(--text-muted)]">
                注册方法
                <select
                  value={form.auto_register_executor}
                  onChange={(e) => update("auto_register_executor", e.target.value)}
                  className="control-surface mt-1 w-full"
                >
                  {executorOptions.map((item) => (
                    <option key={item.value} value={item.value}>{item.label}</option>
                  ))}
                </select>
              </label>

              <label className="block text-xs text-[var(--text-muted)]">
                邮箱服务商
                <select
                  value={form.auto_register_mail_provider}
                  onChange={(e) => update("auto_register_mail_provider", e.target.value)}
                  className="control-surface mt-1 w-full"
                >
                  {mailboxOptions.map((item) => (
                    <option key={item.value} value={item.value}>{item.label}</option>
                  ))}
                </select>
              </label>

              <label className="block text-xs text-[var(--text-muted)]">
                注册代理
                <select
                  value={form.auto_register_proxy_mode}
                  onChange={(e) => update("auto_register_proxy_mode", e.target.value)}
                  className="control-surface mt-1 w-full"
                >
                  <option value="direct">直连</option>
                  <option value="proxy_service">代理服务</option>
                  <option value="manual">手动填写代理</option>
                  <option value="front_proxy">前置代理（系统设置）</option>
                </select>
              </label>

              {form.auto_register_proxy_mode === "manual" ? (
                <label className="block text-xs text-[var(--text-muted)]">
                  手动代理地址
                  <input
                    value={form.auto_register_proxy_value}
                    onChange={(e) => update("auto_register_proxy_value", e.target.value)}
                    placeholder="socks5://user:pass@host:port"
                    className="control-surface mt-1 w-full font-mono text-xs"
                  />
                </label>
              ) : null}
              {form.auto_register_proxy_mode === "front_proxy" ? (
                <div className="rounded-xl border border-[var(--border)] px-3 py-2 text-xs text-[var(--text-muted)]">
                  使用系统设置中的前置代理地址；未配置时启动任务会报错。
                </div>
              ) : null}

              <label className="block text-xs text-[var(--text-muted)]">
                并发数（1~10）
                <input
                  type="number"
                  min={1}
                  max={10}
                  value={form.auto_register_concurrency}
                  onChange={(e) => update("auto_register_concurrency", Number(e.target.value || 1))}
                  className="control-surface mt-1 w-full"
                />
              </label>

              <label className="block text-xs text-[var(--text-muted)]">
                检测间隔（秒）
                <input
                  type="number"
                  min={2}
                  max={3600}
                  value={form.auto_register_poll_seconds}
                  onChange={(e) => update("auto_register_poll_seconds", Number(e.target.value || 15))}
                  className="control-surface mt-1 w-full"
                />
              </label>

              <label className="flex items-center justify-between gap-3 rounded-xl border border-[var(--border)] px-3 py-2.5">
                <span>
                  <span className="block text-sm font-medium text-[var(--text-primary)]">注册成功后自动开启 2FA</span>
                  <span className="mt-0.5 block text-xs text-[var(--text-muted)]">使用密码 + TOTP 绑定</span>
                </span>
                <input
                  type="checkbox"
                  checked={form.auto_register_enable_2fa}
                  onChange={(e) => update("auto_register_enable_2fa", e.target.checked)}
                  className="h-5 w-5 accent-[var(--accent)]"
                />
              </label>

              <label className="block text-xs text-[var(--text-muted)]">
                2FA 开启代理
                <select
                  value={form.auto_register_2fa_proxy_mode}
                  onChange={(e) => update("auto_register_2fa_proxy_mode", e.target.value)}
                  disabled={!form.auto_register_enable_2fa}
                  className="control-surface mt-1 w-full disabled:opacity-50"
                >
                  <option value="follow_platform">跟随注册代理</option>
                  <option value="direct">直连</option>
                  <option value="front_proxy">前置代理（系统设置）</option>
                </select>
              </label>

              <label className="flex items-center justify-between gap-3 rounded-xl border border-[var(--border)] px-3 py-2.5">
                <span>
                  <span className="block text-sm font-medium text-[var(--text-primary)]">注册后自动进行 Codex OAuth</span>
                  <span className="mt-0.5 block text-xs text-[var(--text-muted)]">按注册代理完成授权</span>
                </span>
                <input
                  type="checkbox"
                  checked={form.auto_register_codex_oauth}
                  onChange={(e) => update("auto_register_codex_oauth", e.target.checked)}
                  className="h-5 w-5 accent-[var(--accent)]"
                />
              </label>
            </div>
          </section>

          <section className="rounded-xl border border-[var(--border)] bg-[var(--bg-card)] p-5">
            <div className="flex flex-wrap items-start justify-between gap-2">
              <div>
                <h2 className="text-sm font-semibold text-[var(--text-primary)]">失败邮箱重试配置</h2>
                <p className="mt-1 text-xs text-[var(--text-muted)]">
                  某个邮箱注册失败后，按冷却时间和重试次数再次排队；不会无限重试。
                </p>
              </div>
              <Button variant="outline" size="sm" onClick={resetRetries} disabled={busy}>
                <RotateCcw className="mr-1.5 h-3.5 w-3.5" />重置重试状态
              </Button>
            </div>
            <div className="mt-4 grid gap-4 sm:grid-cols-2">
              <label className="block text-xs text-[var(--text-muted)] sm:col-span-2">
                失败邮箱处理方式
                <select
                  value={form.auto_register_failure_queue_mode}
                  onChange={(e) => update("auto_register_failure_queue_mode", e.target.value)}
                  className="control-surface mt-1 w-full"
                >
                  <option value="tail">放回队列末尾（优先尝试其他可用邮箱，再重试失败邮箱）</option>
                  <option value="fallback">仅在无可用新邮箱时使用失败邮箱</option>
                </select>
              </label>
              <label className="block text-xs text-[var(--text-muted)]">
                失败冷却时间（秒）
                <input
                  type="number"
                  min={0}
                  max={86400}
                  value={form.auto_register_failure_cooldown_seconds}
                  onChange={(e) => update("auto_register_failure_cooldown_seconds", Number(e.target.value || 0))}
                  className="control-surface mt-1 w-full"
                />
                <span className="mt-1 block text-[11px] text-[var(--text-muted)]">冷却期间不会再次选择该邮箱</span>
              </label>
              <label className="block text-xs text-[var(--text-muted)]">
                最大重试次数
                <input
                  type="number"
                  min={1}
                  max={20}
                  value={form.auto_register_failure_max_retries}
                  onChange={(e) => update("auto_register_failure_max_retries", Number(e.target.value || 1))}
                  className="control-surface mt-1 w-full"
                />
                <span className="mt-1 block text-[11px] text-[var(--text-muted)]">
                  累计失败达到次数后不再自动重试（1 表示失败一次后不重试）
                </span>
              </label>
            </div>
            <div className="mt-4 flex flex-wrap gap-2">
              <Button size="sm" onClick={() => saveConfig()} disabled={busy || !formDirty}>
                <Save className="mr-1.5 h-3.5 w-3.5" />保存配置
              </Button>
            </div>
          </section>
            </>
          ) : null}

          {activeTab === "recovery" ? (
          <section className="rounded-xl border border-[var(--border)] bg-[var(--bg-card)] p-5">
            <div className="flex flex-wrap items-start justify-between gap-2">
              <div>
                <h2 className="text-sm font-semibold text-[var(--text-primary)]">待复核邮箱登录恢复</h2>
                <p className="mt-1 text-xs leading-5 text-[var(--text-muted)]">
                  针对 pending_review 且可登录恢复的邮箱，绕过新注册流程，直接使用邮箱验证码尝试：重置密码登录 / 免密 OTP 登录 / 补设密码。成功后自动保存账号与 2FA，并把邮箱绑定到新账号。
                </p>
              </div>
              <span className="rounded-full border border-[var(--border)] px-2 py-0.5 text-[11px] text-[var(--text-muted)]">
                待恢复 {recovery.pending_count ?? pendingRecovery.length}
              </span>
            </div>
            <div className="mt-4 grid gap-4 sm:grid-cols-2">
              <label className="flex items-center justify-between gap-3 rounded-xl border border-[var(--border)] px-3 py-2.5 sm:col-span-2">
                <span>
                  <span className="block text-sm font-medium text-[var(--text-primary)]">启用自动登录恢复</span>
                  <span className="mt-0.5 block text-xs text-[var(--text-muted)]">
                    后台独立并发恢复待复核邮箱，不占用可用邮箱池，可与正常注册同时运行
                  </span>
                </span>
                <input
                  type="checkbox"
                  checked={form.auto_register_recovery_enabled}
                  onChange={(e) => update("auto_register_recovery_enabled", e.target.checked)}
                  className="h-5 w-5 accent-[var(--accent)]"
                />
              </label>
              <label className="block text-xs text-[var(--text-muted)]">
                恢复代理
                <select
                  value={form.auto_register_recovery_proxy_mode}
                  onChange={(e) => update("auto_register_recovery_proxy_mode", e.target.value)}
                  className="control-surface mt-1 w-full"
                >
                  <option value="follow_platform">跟随注册代理</option>
                  <option value="direct">直连</option>
                  <option value="front_proxy">前置代理（系统设置）</option>
                  <option value="manual">手动填写代理</option>
                </select>
              </label>
              {form.auto_register_recovery_proxy_mode === "manual" ? (
                <label className="block text-xs text-[var(--text-muted)]">
                  手动恢复代理地址
                  <input
                    value={form.auto_register_recovery_proxy_value}
                    onChange={(e) => update("auto_register_recovery_proxy_value", e.target.value)}
                    placeholder="socks5://user:pass@host:port"
                    className="control-surface mt-1 w-full font-mono text-xs"
                  />
                </label>
              ) : (
                <div className="rounded-xl border border-[var(--border)] px-3 py-2 text-xs text-[var(--text-muted)]">
                  恢复流程会按此处选择的代理执行协议登录与 Sentinel 验证。
                </div>
              )}
              <label className="block text-xs text-[var(--text-muted)]">
                邮箱验证码等待超时（秒）
                <input
                  type="number"
                  min={30}
                  max={1800}
                  value={form.auto_register_recovery_otp_timeout_seconds}
                  onChange={(e) => update("auto_register_recovery_otp_timeout_seconds", Number(e.target.value || 180))}
                  className="control-surface mt-1 w-full"
                />
              </label>
              <label className="flex items-center justify-between gap-3 rounded-xl border border-[var(--border)] px-3 py-2.5">
                <span>
                  <span className="block text-sm font-medium text-[var(--text-primary)]">恢复成功后开启 2FA</span>
                  <span className="mt-0.5 block text-xs text-[var(--text-muted)]">使用 TOTP 绑定并保存密钥</span>
                </span>
                <input
                  type="checkbox"
                  checked={form.auto_register_recovery_enable_2fa}
                  onChange={(e) => update("auto_register_recovery_enable_2fa", e.target.checked)}
                  className="h-5 w-5 accent-[var(--accent)]"
                />
              </label>
              <label className="block text-xs text-[var(--text-muted)]">
                最大恢复尝试次数
                <input
                  type="number"
                  min={1}
                  max={10}
                  value={form.auto_register_recovery_max_attempts}
                  onChange={(e) => update("auto_register_recovery_max_attempts", Number(e.target.value || 1))}
                  className="control-surface mt-1 w-full"
                />
              </label>
              <label className="block text-xs text-[var(--text-muted)]">
                恢复失败冷却（秒）
                <input
                  type="number"
                  min={0}
                  max={86400}
                  value={form.auto_register_recovery_cooldown_seconds}
                  onChange={(e) => update("auto_register_recovery_cooldown_seconds", Number(e.target.value || 0))}
                  className="control-surface mt-1 w-full"
                />
              </label>
              <label className="block text-xs text-[var(--text-muted)]">
                恢复并发数（1~10）
                <input
                  type="number"
                  min={1}
                  max={10}
                  value={form.auto_register_recovery_concurrency}
                  onChange={(e) => update("auto_register_recovery_concurrency", Math.min(10, Math.max(1, Number(e.target.value || 1))))}
                  className="control-surface mt-1 w-full"
                />
              </label>
              <div className="flex items-center rounded-xl border border-[var(--border)] px-3 py-2 text-xs leading-5 text-[var(--text-muted)]">
                恢复任务走独立队列，不占用可用邮箱池，可与正常注册同时运行；并发越高占用代理和内存越多。
              </div>
            </div>

            <div className="mt-4 flex flex-wrap gap-2 text-[11px] text-[var(--text-muted)]">
              <span className="rounded border border-[var(--border)] px-2 py-1">累计恢复成功 {stats.recovered ?? 0}</span>
              <span className="rounded border border-[var(--border)] px-2 py-1">累计恢复失败 {stats.recovery_failed ?? 0}</span>
              <span className="rounded border border-[var(--border)] px-2 py-1">
                当前恢复中 {activeRecovery.filter((item) => item.status !== "queued").length}
              </span>
              {activeRecovery.some((item) => item.status === "queued") ? (
                <span className="rounded border border-[var(--border)] px-2 py-1">
                  排队 {activeRecovery.filter((item) => item.status === "queued").length}
                </span>
              ) : null}
              <span className="rounded border border-[var(--border)] px-2 py-1">
                恢复并发 {form.auto_register_recovery_concurrency}
              </span>
            </div>

            {activeRecovery.length > 0 ? (
              <div className="mt-3 space-y-2">
                {activeRecovery.map((item) => (
                  <div key={item.resource_id} className="flex items-center justify-between gap-2 rounded-lg border border-amber-500/25 bg-amber-500/10 px-3 py-2 text-xs">
                    <span className="truncate text-amber-500">
                      {item.status === "queued" ? "排队等待恢复" : "正在恢复"}: {item.email}
                    </span>
                    <span className="shrink-0 text-[10px] text-[var(--text-muted)]">resource #{item.resource_id}</span>
                  </div>
                ))}
              </div>
            ) : null}

            <div className="mt-4">
              <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
                <div className="flex items-center gap-2">
                  <span className="text-xs font-medium text-[var(--text-primary)]">待复核可恢复邮箱</span>
                  <span className="rounded border border-[var(--border)] px-1.5 py-0.5 text-[10px] text-[var(--text-muted)]">
                    共 {pendingRecovery.length} 条
                  </span>
                </div>
                <span className="text-[11px] text-[var(--text-muted)]">多选恢复按配置并发执行，可与正常注册同时运行；删除仅移出待复核列表并归档邮箱资源</span>
              </div>
              {pendingRecovery.length > 0 ? (
                <div className="mb-2 flex flex-wrap items-center gap-2 rounded-lg border border-[var(--border)] bg-[var(--bg-card)] px-3 py-2 text-xs">
                  <label className="flex items-center gap-1.5 text-[var(--text-secondary)]">
                    <input
                      type="checkbox"
                      checked={allPageRecoverySelected}
                      onChange={toggleRecoveryPageSelection}
                      disabled={busy || pageSelectableIds.length === 0}
                      className="h-4 w-4 accent-[var(--accent)]"
                    />
                    全选当前页
                  </label>
                  <span className="text-[var(--text-muted)]">已选 {selectedRecoveryCount} 条</span>
                  <Button
                    size="sm"
                    variant="outline"
                    disabled={busy || selectedRecoveryCount === 0}
                    onClick={() => void triggerBatchRecovery()}
                  >
                    <Play className="mr-1 h-3.5 w-3.5" />批量恢复{selectedRecoveryCount > 0 ? ` (${selectedRecoveryCount})` : ""}
                  </Button>
                  <Button
                    size="sm"
                    variant="outline"
                    disabled={busy || selectedRecoveryCount === 0}
                    onClick={() => void deleteRecoveryRecords(selectedRecoveryIds)}
                    className="text-red-500 hover:text-red-600"
                  >
                    <Trash2 className="mr-1 h-3.5 w-3.5" />删除选中{selectedRecoveryCount > 0 ? ` (${selectedRecoveryCount})` : ""}
                  </Button>
                  {selectedRecoveryCount > 0 ? (
                    <button
                      type="button"
                      className="text-[11px] text-[var(--text-muted)] underline-offset-2 hover:underline"
                      onClick={() => setSelectedRecoveryIds([])}
                    >
                      清除选择
                    </button>
                  ) : null}
                </div>
              ) : null}
              {pendingRecovery.length === 0 ? (
                <div className="rounded-lg border border-dashed border-[var(--border)] px-3 py-3 text-xs text-[var(--text-muted)]">
                  当前没有待复核可恢复邮箱
                </div>
              ) : (
                <>
                  <div className="space-y-2">
                    {pagedRecovery.map((item) => {
                      const isActive = activeRecoveryIds.has(item.resource_id);
                      const nextAt = Number(item.recovery_next_at || 0);
                      const cooling = nextAt > Date.now() / 1000;
                      return (
                        <div key={item.resource_id} className="flex items-start gap-2 rounded-lg border border-[var(--border)] px-3 py-2 text-xs">
                          <input
                            type="checkbox"
                            checked={selectedRecoveryIds.includes(item.resource_id)}
                            disabled={busy || isActive}
                            onChange={() => toggleRecoverySelection(item.resource_id)}
                            aria-label={`选择 ${item.email}`}
                            className="mt-1 h-4 w-4 shrink-0 accent-[var(--accent)]"
                          />
                          <div className="min-w-0 flex-1">
                            <div className="flex flex-wrap items-center justify-between gap-2">
                              <div className="min-w-0">
                                <div className="truncate font-medium text-[var(--text-primary)]">{item.email}</div>
                                <div className="mt-0.5 text-[10px] text-[var(--text-muted)]">
                                  失败码: {item.failure_code || item.review_category || "-"} · 已尝试 {item.recovery_attempts ?? 0} 次
                                  {isActive ? " · 恢复中" : item.recovery_exhausted ? " · 已耗尽（可手动重试）" : ""}
                                  {cooling ? ` · 冷却至 ${new Date(nextAt * 1000).toLocaleTimeString()}` : ""}
                                </div>
                              </div>
                              <div className="flex shrink-0 items-center gap-1.5">
                                <Button
                                  variant="outline"
                                  size="sm"
                                  disabled={busy || isActive}
                                  onClick={() => void triggerRecovery(item.resource_id, item.email)}
                                >
                                  {isActive ? "恢复中..." : item.recovery_exhausted ? "重新恢复" : "登录恢复"}
                                </Button>
                                <Button
                                  variant="outline"
                                  size="sm"
                                  disabled={busy || isActive}
                                  onClick={() => void deleteRecoveryRecords([item.resource_id])}
                                  className="px-2 text-red-500 hover:text-red-600"
                                  title="删除记录（归档邮箱资源）"
                                >
                                  <Trash2 className="h-3.5 w-3.5" />
                                </Button>
                              </div>
                            </div>
                            {item.recovery_last_error ? (
                              <div className="mt-1 truncate text-[10px] text-[var(--text-muted)]">上次错误: {item.recovery_last_error}</div>
                            ) : null}
                          </div>
                        </div>
                      );
                    })}
                  </div>
                  {pendingRecovery.length > PENDING_RECOVERY_PAGE_SIZE ? (
                    <div className="mt-3 flex flex-wrap items-center justify-between gap-2 text-xs">
                      <span className="text-[var(--text-muted)]">
                        第 {currentRecoveryPage} / {recoveryPageCount} 页 · 每页 {PENDING_RECOVERY_PAGE_SIZE} 条
                      </span>
                      <div className="flex items-center gap-1.5">
                        <Button
                          variant="outline"
                          size="sm"
                          disabled={currentRecoveryPage <= 1}
                          onClick={() => setRecoveryPage((prev) => Math.max(1, prev - 1))}
                        >
                          <ChevronLeft className="mr-1 h-3.5 w-3.5" />上一页
                        </Button>
                        <Button
                          variant="outline"
                          size="sm"
                          disabled={currentRecoveryPage >= recoveryPageCount}
                          onClick={() => setRecoveryPage((prev) => Math.min(recoveryPageCount, prev + 1))}
                        >
                          下一页<ChevronRight className="ml-1 h-3.5 w-3.5" />
                        </Button>
                      </div>
                    </div>
                  ) : null}
                </>
              )}
            </div>
          </section>
          ) : null}
        </div>

        <div className="space-y-5">
          {activeTab === "config" ? (
          <section className="rounded-xl border border-[var(--border)] bg-[var(--bg-card)] p-4">
            <div className="flex items-center justify-between">
              <h2 className="text-sm font-semibold text-[var(--text-primary)]">当前任务</h2>
              <span className="flex items-center gap-1 text-[11px] text-[var(--text-muted)]">
                <RefreshCw className="h-3 w-3" />每 2 秒刷新
              </span>
            </div>
            <div className="mt-3 space-y-2">
              {activeTasks.length === 0 ? (
                <div className="flex items-center gap-2 rounded-lg border border-dashed border-[var(--border)] px-3 py-3 text-xs text-[var(--text-muted)]">
                  <Clock className="h-4 w-4" />当前没有运行中的自动注册任务
                </div>
              ) : activeTasks.map((task) => (
                <div key={task.task_id} className="rounded-lg border border-[var(--border)] px-3 py-2 text-xs">
                  <div className="flex items-center justify-between gap-2">
                    <span className="truncate font-medium text-[var(--text-primary)]">{task.email}</span>
                    <span className="shrink-0 rounded bg-[var(--chip-bg)] px-1.5 py-0.5 text-[10px] text-[var(--text-muted)]">
                      {task.status || "运行中"} {task.progress || ""}
                    </span>
                  </div>
                  <div className="mt-1 truncate text-[11px] text-[var(--text-muted)]">
                    第 {task.attempt} 次 · {task.executor} · {task.proxy_label || "代理"} · {task.task_id}
                  </div>
                  {task.error ? <div className="mt-1 truncate text-[11px] text-red-400">{task.error}</div> : null}
                </div>
              ))}
            </div>
          </section>
          ) : null}

          <section className="rounded-xl border border-[var(--border)] bg-[var(--bg-card)] p-4">
            <div className="flex items-center justify-between">
              <h2 className="flex items-center gap-1.5 text-sm font-semibold text-[var(--text-primary)]">
                <ListChecks className="h-4 w-4" />运行日志
              </h2>
              <span className="text-[11px] text-[var(--text-muted)]">{logs.length} 条</span>
            </div>
            <div ref={logBoxRef} className="mt-3 h-[460px] overflow-auto rounded-lg border border-[var(--border)] bg-[var(--bg-pane)] p-3 font-mono text-[11px] leading-5">
              {logs.length === 0 ? (
                <div className="text-[var(--text-muted)]">暂无日志；启动自动注册后会显示检测邮箱、创建任务、成功/失败及重试信息。</div>
              ) : logs.map((log) => (
                <div key={log.id} className="flex gap-2 border-b border-[var(--border-soft)] py-1 last:border-0">
                  <span className="shrink-0 text-[var(--text-muted)]">{formatTime(String(log.time || ""))}</span>
                  <span className={`shrink-0 uppercase ${logLevelClass(String(log.level || "info"))}`}>
                    {String(log.level || "info").slice(0, 4)}
                  </span>
                  <span className={`min-w-0 whitespace-pre-wrap break-words ${logLevelClass(String(log.level || "info"))}`}>
                    {log.message}
                  </span>
                </div>
              ))}
            </div>
          </section>
        </div>
      </div>
    </div>
  );
}
