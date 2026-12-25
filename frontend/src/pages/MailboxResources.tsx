import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { Archive, Copy, RefreshCw, RotateCcw, Search, Trash2, UserPlus, X } from "lucide-react";
import { apiFetch } from "@/lib/utils";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { TaskLogPanel } from "@/components/tasks/TaskLogPanel";

type MailboxAccount = {
  id: string;
  provider: string;
  email: string;
  login_account?: string;
  status?: string;
  credentials?: Record<string, any>;
  capabilities?: Record<string, any>;
  usage?: Record<string, any>;
  metadata?: Record<string, any>;
  updated_at?: string;
};

type MailboxAddress = {
  id: string;
  mailbox_account_id: string;
  address: string;
  address_type?: string;
  status?: string;
  reserved?: boolean;
  reserved_for?: Record<string, any>;
  metadata?: Record<string, any>;
  updated_at?: string;
};

type AccountMailboxLink = {
  id: string;
  platform: string;
  account_id: number;
  account_email?: string;
  mailbox_address_id: string;
  mailbox_account_id: string;
  purpose?: string;
  status?: string;
  created_at?: string;
};

type MailboxResource = {
  id: string;
  mailbox_account_id: string;
  mailbox_address_id: string;
  address: string;
  address_type?: string;
  provider: string;
  parent_email?: string;
  login_account?: string;
  status: string;
  in_api_pool?: boolean;
  mailbox_status?: string;
  reserved?: boolean;
  reserved_for?: Record<string, any>;
  usage?: Record<string, any>;
  chatgpt_account_id?: number | null;
  chatgpt_account_email?: string;
  link_id?: string;
  allocation_id?: string;
  allocation_status?: string;
  allocation_reason?: string;
  review_category?: string;
  failure_code?: string;
  failure_stage?: string;
  recoverable?: boolean;
  recover_action?: string;
  review_reason?: string;
  updated_at?: string;
  created_at?: string;
};

type MailMessage = {
  id?: string;
  subject?: string;
  from?: string;
  to?: string[];
  received_at?: string;
  preview?: string;
  code?: string;
  link?: string;
  folder?: string;
  provider?: string;
};

type MailboxPayload = {
  items: MailboxResource[];
  total: number;
  counts: Record<string, number>;
  providers: string[];
  review_counts?: Record<string, number>;
  paths?: Record<string, string>;
  api_mailbox_pool?: { total: number; allocatable: number } | { error: string };
};

type MailboxDetail = {
  resource: MailboxResource;
  account: MailboxAccount | null;
  address: MailboxAddress | null;
  link: AccountMailboxLink | null;
};

type MailboxRegistrationOptions = {
  executorType: "browser_protocol" | "browser";
  visibleWindow: boolean;
  proxyMode: "direct" | "proxy_service" | "manual";
  proxyValue: string;
};

const MAILBOX_REGISTER_OPTIONS_KEY = "fuckgpt.mailbox-register-options";
const MAILBOX_PAGE_SIZE = 50;
const compactTimeFormat = new Intl.DateTimeFormat(undefined, {
  month: "2-digit",
  day: "2-digit",
  hour: "2-digit",
  minute: "2-digit",
  hour12: false,
});

const statusOptions = [
  { value: "all", label: "全部未归档" },
  { value: "any", label: "全部记录（含归档）" },
  { value: "available", label: "台账可用" },
  { value: "outside_api_pool", label: "未加入当前池" },
  { value: "allocated", label: "已分配" },
  { value: "pending_review", label: "待复核" },
  { value: "bound", label: "已绑定" },
  { value: "expired", label: "已过期" },
  { value: "archived", label: "已归档" },
  { value: "disabled", label: "禁用" },
];

const reviewCategoryOptions = [
  { value: "all", label: "全部分类" },
  { value: "consumed_login", label: "需登录恢复" },
  { value: "dead", label: "已废弃" },
  { value: "manual", label: "其他待复核" },
  { value: "retryable", label: "可重试" },
];

const reviewCategoryLabels: Record<string, string> = {
  consumed_login: "需登录恢复",
  dead: "已废弃",
  manual: "其他待复核",
  retryable: "可重试",
};

function reviewCategoryLabel(category?: string) {
  if (!category) return "";
  return reviewCategoryLabels[category] || category;
}

function isOutsideApiPool(resource: MailboxResource) {
  return resource.status === "available" && resource.in_api_pool === false;
}

function statusLabel(status?: string) {
  const normalized = String(status || "").toLowerCase();
  if (normalized === "bound" || normalized === "registered") return "已绑定";
  if (normalized === "allocated") return "已分配";
  if (normalized === "pending_review") return "待复核";
  if (normalized === "code_timeout") return "验证码超时";
  if (normalized === "available") return "可用";
  if (normalized === "expired") return "已过期";
  if (normalized === "archived") return "已归档";
  if (normalized === "active") return "进行中";
  if (normalized === "succeeded") return "成功";
  if (normalized === "failed") return "失败（已回池）";
  if (normalized === "cancelled") return "已取消（已回池）";
  if (normalized === "interrupted") return "已中断（已回池）";
  if (normalized === "disabled" || normalized === "inactive") return "禁用";
  if (normalized === "error") return "异常";
  return status || "未知";
}

function statusPillClass(status?: string) {
  const normalized = String(status || "").toLowerCase();
  if (normalized === "bound" || normalized === "registered") return "bg-emerald-500/10 text-emerald-500 ring-emerald-500/20";
  if (normalized === "allocated") return "bg-amber-500/10 text-amber-500 ring-amber-500/20";
  if (["disabled", "inactive", "error", "expired"].includes(normalized)) return "bg-red-500/10 text-red-500 ring-red-500/20";
  if (normalized === "archived") return "bg-slate-500/10 text-slate-400 ring-slate-500/20";
  if (normalized === "available") return "bg-blue-500/10 text-blue-500 ring-blue-500/20";
  return "bg-[var(--text-primary)]/5 text-[var(--text-secondary)] ring-[var(--border)]";
}

function statusDotClass(status?: string) {
  const normalized = String(status || "").toLowerCase();
  if (normalized === "bound" || normalized === "registered") return "bg-emerald-500 shadow-[0_0_4px_rgba(16,185,129,0.6)]";
  if (normalized === "allocated") return "bg-amber-500 shadow-[0_0_4px_rgba(245,158,11,0.6)]";
  if (["disabled", "inactive", "error", "expired"].includes(normalized)) return "bg-red-500 shadow-[0_0_4px_rgba(239,68,68,0.6)]";
  if (normalized === "archived") return "bg-slate-400";
  if (normalized === "available") return "bg-blue-500";
  return "bg-gray-400";
}

function providerLabel(provider?: string) {
  if (provider === "local_ms_pool") return "local_ms";
  return provider || "-";
}

function formatTime(value?: string) {
  if (!value) return "-";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  return date.toLocaleString();
}

function formatCompactTime(value?: string) {
  if (!value) return "-";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  return compactTimeFormat.format(date);
}

function jsonBlock(value: unknown) {
  return JSON.stringify(value ?? {}, null, 2);
}

function StatusPill({ status }: { status?: string }) {
  return (
    <span className={`status-badge inline-flex items-center whitespace-nowrap rounded-md px-2 py-0.5 text-xs font-medium ring-1 ring-inset ${statusPillClass(status)}`}>
      <span className={`mr-1 h-1 w-1 rounded-full ${statusDotClass(status)}`} />
      {statusLabel(status)}
    </span>
  );
}

function ActionMenu({
  disabled,
  resource,
  onDetail,
  onAction,
}: {
  resource: MailboxResource;
  onDetail: () => void;
  disabled: boolean;
  onAction: (resource: MailboxResource, action: string) => void;
}) {
  const [open, setOpen] = useState(false);
  const [menuPosition, setMenuPosition] = useState({ top: 0, left: 0, maxHeight: 320 });
  const triggerRef = useRef<HTMLButtonElement | null>(null);
  const menuRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    if (!open) return;
    const update = () => {
      const rect = triggerRef.current?.getBoundingClientRect();
      if (!rect) return;
      const width = 180;
      const gap = 6;
      const desiredHeight = 260;
      const spaceBelow = window.innerHeight - rect.bottom - 16;
      const spaceAbove = rect.top - 16;
      const openUp = spaceBelow < desiredHeight && spaceAbove > spaceBelow;
      const maxHeight = Math.max(160, Math.min(desiredHeight, openUp ? spaceAbove : spaceBelow));
      setMenuPosition({
        top: openUp ? Math.max(8, rect.top - maxHeight - gap) : rect.bottom + gap,
        left: Math.max(8, Math.min(rect.right - width, window.innerWidth - width - 8)),
        maxHeight,
      });
    };
    const close = (event: MouseEvent) => {
      const target = event.target as Node;
      if (triggerRef.current?.contains(target) || menuRef.current?.contains(target)) return;
      setOpen(false);
    };
    update();
    window.addEventListener("resize", update);
    window.addEventListener("scroll", update, true);
    document.addEventListener("mousedown", close);
    return () => {
      window.removeEventListener("resize", update);
      window.removeEventListener("scroll", update, true);
      document.removeEventListener("mousedown", close);
    };
  }, [open]);

  const run = (action: string) => {
    setOpen(false);
    onAction(resource, action);
  };
  const canRegister = resource.status === "available" && !resource.chatgpt_account_id;
  const canValidate = !["bound", "registered", "allocated"].includes(resource.status);

  return (
    <div className="flex items-center justify-end gap-2">
      <button onClick={onDetail} className="table-action-btn">详情</button>
      <button ref={triggerRef} disabled={disabled} onClick={() => setOpen((value) => !value)} className="table-action-btn">更多 ▾</button>
      {open && typeof document !== "undefined" && createPortal(
        <div
          ref={menuRef}
          className="fixed z-[9999] w-[180px] overflow-y-auto rounded-2xl border border-[var(--border)] bg-[var(--bg-card)]/96 py-1.5 shadow-[var(--shadow-soft)]"
          style={{ top: menuPosition.top, left: menuPosition.left, maxHeight: menuPosition.maxHeight }}
        >
          <button onClick={() => run("copy")} className="w-full px-3 py-2 text-left text-xs text-[var(--text-secondary)] transition-colors hover:bg-[var(--bg-hover)] hover:text-[var(--text-primary)]">
            复制邮箱
          </button>
          <button onClick={() => run("messages")} className="w-full px-3 py-2 text-left text-xs text-[var(--text-secondary)] transition-colors hover:bg-[var(--bg-hover)] hover:text-[var(--text-primary)]">
            获取邮件
          </button>
          <button
            onClick={() => run("register")}
            disabled={!canRegister}
            className="w-full px-3 py-2 text-left text-xs text-[var(--text-secondary)] transition-colors hover:bg-[var(--bg-hover)] hover:text-[var(--text-primary)] disabled:opacity-40"
          >
            用此邮箱注册
          </button>
          <button
            onClick={() => run(resource.status === "pending_review" ? "restore" : "release")}
            disabled={resource.status !== "allocated" && resource.status !== "pending_review"}
            className="w-full px-3 py-2 text-left text-xs text-[var(--text-secondary)] transition-colors hover:bg-[var(--bg-hover)] hover:text-[var(--text-primary)] disabled:opacity-40"
          >
            {resource.status === "pending_review" ? "恢复可用" : "释放邮箱"}
          </button>
          <button
            onClick={() => run("validate")}
            disabled={!canValidate}
            className="w-full px-3 py-2 text-left text-xs text-[var(--text-secondary)] transition-colors hover:bg-[var(--bg-hover)] hover:text-[var(--text-primary)] disabled:opacity-40"
          >
            校验失效
          </button>
          <div className="my-1 border-t border-[var(--border)]/70" />
          <button onClick={() => run("archive")} className="w-full px-3 py-2 text-left text-xs text-[#f0b0b0] transition-colors hover:bg-[rgba(239,68,68,0.08)] hover:text-[#ffd5d5]">
            归档记录
          </button>
        </div>,
        document.body,
      )}
    </div>
  );
}

function MailboxRegisterConfigModal({
  resources,
  onStart,
  onClose,
}: {
  resources: MailboxResource[];
  onStart: (options: MailboxRegistrationOptions) => Promise<void>;
  onClose: () => void;
}) {
  const [options, setOptions] = useState<MailboxRegistrationOptions>(() => {
    if (typeof window !== "undefined") {
      try {
        const saved = JSON.parse(window.localStorage.getItem(MAILBOX_REGISTER_OPTIONS_KEY) || "{}");
        return {
          executorType: ["browser_protocol", "browser"].includes(saved.executorType)
            ? saved.executorType
            : "browser",
          visibleWindow: Boolean(saved.visibleWindow) || saved.executorType === "headed",
          proxyMode: ["direct", "proxy_service", "manual"].includes(saved.proxyMode) ? saved.proxyMode : "direct",
          proxyValue: String(saved.proxyValue || ""),
        };
      } catch {
        // Ignore invalid legacy browser storage and fall back to safe defaults.
      }
    }
    return { executorType: "browser", visibleWindow: false, proxyMode: "direct", proxyValue: "" };
  });
  const [starting, setStarting] = useState(false);
  const [error, setError] = useState("");

  const start = async () => {
    const proxyValue = options.proxyValue.trim();
    if (options.proxyMode === "manual" && !proxyValue) {
      setError("手动代理模式需要填写代理 URL");
      return;
    }
    setStarting(true);
    setError("");
    const normalized = { ...options, proxyValue };
    try {
      window.localStorage.setItem(MAILBOX_REGISTER_OPTIONS_KEY, JSON.stringify(normalized));
      await onStart(normalized);
    } catch (exc: any) {
      setError(exc?.message || "创建注册任务失败");
    } finally {
      setStarting(false);
    }
  };

  return (
    <div className="dialog-backdrop" onClick={starting ? undefined : onClose}>
      <div className="dialog-panel dialog-panel-md" onClick={(event) => event.stopPropagation()}>
        <div className="flex items-start justify-between gap-4 border-b border-[var(--border)] px-6 py-5">
          <div className="min-w-0">
            <h2 className="text-lg font-semibold text-[var(--text-primary)]">配置固定邮箱注册</h2>
            <p className="mt-1 text-xs text-[var(--text-muted)]">
              将为 {resources.length} 个空闲邮箱分别创建注册任务
            </p>
          </div>
          <button disabled={starting} onClick={onClose} className="rounded-full border border-[var(--border)] bg-[var(--bg-hover)] p-2 text-[var(--text-muted)] hover:text-[var(--text-primary)] disabled:opacity-40">
            <X className="h-4 w-4" />
          </button>
        </div>
        <div className="space-y-4 px-6 py-5">
          <div>
            <label className="mb-1 block text-xs text-[var(--text-muted)]">执行方式</label>
            <select
              value={options.executorType}
              onChange={(event) => setOptions((current) => ({ ...current, executorType: event.target.value as MailboxRegistrationOptions["executorType"] }))}
              className="control-surface control-surface-compact appearance-none"
            >
              <option value="browser_protocol">浏览器协议模式</option>
              <option value="browser">浏览器模式</option>
            </select>
          </div>
          {(["browser_protocol", "browser"] as const).includes(options.executorType) ? (
            <label className="flex cursor-pointer items-start gap-3 rounded-xl border border-[var(--border)] bg-[var(--bg-pane)]/45 px-4 py-3">
              <input
                type="checkbox"
                checked={options.visibleWindow}
                onChange={(event) => setOptions((current) => ({ ...current, visibleWindow: event.target.checked }))}
                className="mt-0.5 h-4 w-4 accent-[var(--accent)]"
              />
              <span>
                <span className="block text-sm font-medium text-[var(--text-primary)]">显示浏览器窗口</span>
                <span className="mt-1 block text-xs text-[var(--text-muted)]">关闭时后台运行，开启后显示 Camoufox 自动化窗口。</span>
              </span>
            </label>
          ) : null}
          <div>
            <label className="mb-1 block text-xs text-[var(--text-muted)]">ChatGPT/Codex 代理</label>
            <select
              value={options.proxyMode}
              onChange={(event) => setOptions((current) => ({ ...current, proxyMode: event.target.value as MailboxRegistrationOptions["proxyMode"] }))}
              className="control-surface control-surface-compact appearance-none"
            >
              <option value="direct">直连</option>
              <option value="proxy_service">使用代理服务</option>
              <option value="manual">手动填写</option>
            </select>
            {options.proxyMode === "manual" ? (
              <input
                value={options.proxyValue}
                onChange={(event) => setOptions((current) => ({ ...current, proxyValue: event.target.value }))}
                placeholder="http://127.0.0.1:7897"
                spellCheck={false}
                className="control-surface control-surface-compact mt-2 w-full font-mono text-xs"
              />
            ) : null}
          </div>
          <div className="max-h-28 overflow-y-auto rounded-lg border border-[var(--border)] bg-[var(--bg-hover)]/40 px-3 py-2 text-xs text-[var(--text-secondary)]">
            {resources.map((resource) => <div key={resource.id} className="truncate">{resource.address}</div>)}
          </div>
          {error ? <div className="rounded-lg border border-red-500/20 bg-red-500/10 px-3 py-2 text-sm text-red-400">{error}</div> : null}
        </div>
        <div className="flex justify-end gap-2 border-t border-[var(--border)] px-6 py-4">
          <Button variant="outline" onClick={onClose} disabled={starting}>取消</Button>
          <Button onClick={start} disabled={starting}>{starting ? "创建中" : "开始注册"}</Button>
        </div>
      </div>
    </div>
  );
}

function MailboxRegisterTaskModal({
  resource,
  taskId,
  taskStatus,
  onDone,
  onClose,
}: {
  resource: MailboxResource;
  taskId: string;
  taskStatus: string | null;
  onDone: (status: string) => void;
  onClose: () => void;
}) {
  return (
    <div className="dialog-backdrop" onClick={onClose}>
      <div
        className="dialog-panel flex w-[min(960px,calc(100vw-32px))] max-w-none flex-col overflow-hidden"
        style={{ maxHeight: "90vh" }}
        onClick={(event) => event.stopPropagation()}
      >
        <div className="flex items-start justify-between gap-4 border-b border-[var(--border)] px-6 py-5">
          <div className="min-w-0">
            <div className="mb-2 inline-flex items-center gap-1.5 rounded-full border border-[var(--border)] bg-[var(--chip-bg)] px-3 py-1 text-[11px] uppercase tracking-[0.16em] text-[var(--text-muted)]">
              <UserPlus className="h-3.5 w-3.5" />
              Register
            </div>
            <h2 className="truncate text-lg font-semibold text-[var(--text-primary)]">用选中邮箱注册</h2>
            <p className="mt-1 break-all text-xs text-[var(--text-muted)]">{resource.address}</p>
          </div>
          <div className="flex items-center gap-2">
            {taskStatus ? (
              <span className="rounded-full border border-[var(--border)] bg-[var(--bg-hover)] px-2.5 py-1 text-xs text-[var(--text-secondary)]">
                {taskStatus}
              </span>
            ) : null}
            <button onClick={onClose} className="rounded-full border border-[var(--border)] bg-[var(--bg-hover)] p-2 text-[var(--text-muted)] hover:text-[var(--text-primary)]">
              <X className="h-4 w-4" />
            </button>
          </div>
        </div>
        <div className="flex-1 overflow-y-auto px-6 py-5">
          <TaskLogPanel taskId={taskId} onDone={onDone} />
        </div>
        <div className="flex items-center justify-between border-t border-[var(--border)] px-6 py-3 text-xs text-[var(--text-muted)]">
          <span>Task: {taskId}</span>
          <Button variant="outline" size="sm" onClick={onClose}>关闭</Button>
        </div>
      </div>
    </div>
  );
}

function MailMessagesModal({
  resource,
  messages,
  loading,
  error,
  onRefresh,
  onClose,
}: {
  resource: MailboxResource;
  messages: MailMessage[];
  loading: boolean;
  error: string;
  onRefresh: () => void;
  onClose: () => void;
}) {
  return (
    <div className="dialog-backdrop" onClick={onClose}>
      <div className="dialog-panel dialog-panel-lg flex flex-col" style={{ maxHeight: "90vh" }} onClick={(event) => event.stopPropagation()}>
        <div className="flex items-center justify-between border-b border-[var(--border)] px-6 py-4 shrink-0">
          <div>
            <h2 className="text-base font-semibold text-[var(--text-primary)]">邮件列表</h2>
            <p className="mt-0.5 break-all text-xs text-[var(--text-muted)]">{resource.address}</p>
          </div>
          <div className="flex items-center gap-2">
            <Button variant="outline" size="sm" onClick={onRefresh} disabled={loading}>
              {loading ? "获取中" : "重新获取"}
            </Button>
            <button onClick={onClose} className="text-[var(--text-muted)] hover:text-[var(--text-primary)]">
              <X className="h-4 w-4" />
            </button>
          </div>
        </div>
        <div className="min-h-0 flex-1 overflow-y-auto px-6 py-4">
          {error ? (
            <div className="rounded-lg border border-red-500/20 bg-red-500/10 px-3 py-2 text-sm text-red-400">
              {error}
            </div>
          ) : null}
          {!error && loading && messages.length === 0 ? (
            <div className="empty-state-panel">正在获取邮件...</div>
          ) : null}
          {!error && !loading && messages.length === 0 ? (
            <div className="empty-state-panel">没有获取到邮件。</div>
          ) : null}
          {messages.length > 0 ? (
            <div className="space-y-3">
              {messages.map((message, index) => (
                <div key={message.id || index} className="rounded-lg border border-[var(--border)] bg-[var(--bg-hover)] p-3">
                  <div className="flex flex-wrap items-start justify-between gap-3">
                    <div className="min-w-0">
                      <div className="truncate text-sm font-medium text-[var(--text-primary)]" title={message.subject || ""}>
                        {message.subject || "(无主题)"}
                      </div>
                      <div className="mt-1 flex flex-wrap gap-2 text-xs text-[var(--text-muted)]">
                        <span>{message.from || "未知发件人"}</span>
                        <span>{formatTime(message.received_at)}</span>
                        {message.folder ? <span>{message.folder}</span> : null}
                      </div>
                    </div>
                    <div className="flex flex-wrap gap-1">
                      {message.code ? <span className="rounded border border-emerald-500/20 bg-emerald-500/10 px-2 py-0.5 text-xs text-emerald-500">code {message.code}</span> : null}
                      {message.link ? <span className="rounded border border-blue-500/20 bg-blue-500/10 px-2 py-0.5 text-xs text-blue-500">link</span> : null}
                    </div>
                  </div>
                  {message.to?.length ? (
                    <div className="mt-2 truncate text-xs text-[var(--text-muted)]" title={message.to.join(", ")}>
                      To: {message.to.join(", ")}
                    </div>
                  ) : null}
                  <pre className="mt-2 max-h-48 overflow-auto whitespace-pre-wrap rounded-md border border-[var(--border)] bg-[var(--bg-input)] p-2 text-xs text-[var(--text-secondary)]">
                    {message.preview || ""}
                  </pre>
                </div>
              ))}
            </div>
          ) : null}
        </div>
      </div>
    </div>
  );
}

function DetailModal({
  resource,
  account,
  address,
  link,
  onClose,
}: MailboxDetail & {
  onClose: () => void;
}) {
  return (
    <div className="dialog-backdrop" onClick={onClose}>
      <div className="dialog-panel dialog-panel-lg flex flex-col" style={{ maxHeight: "90vh" }} onClick={(event) => event.stopPropagation()}>
        <div className="flex items-center justify-between border-b border-[var(--border)] px-6 py-4 shrink-0">
          <div>
            <h2 className="text-base font-semibold text-[var(--text-primary)]">邮箱详情</h2>
            <p className="mt-0.5 break-all text-xs text-[var(--text-muted)]">{resource.address}</p>
          </div>
          <button onClick={onClose} className="text-[var(--text-muted)] hover:text-[var(--text-primary)]">
            <X className="h-4 w-4" />
          </button>
        </div>
        <div className="min-h-0 flex-1 overflow-y-auto px-6 py-4">
          <div className="grid gap-4 lg:grid-cols-[0.75fr_1.25fr]">
            <div className="space-y-4">
              <div className="rounded-lg border border-[var(--border)] bg-[var(--bg-hover)] p-4">
                <div className="mb-3 flex items-center justify-between gap-3">
                  <StatusPill status={resource.status} />
                  <span className="text-xs text-[var(--text-muted)]">{providerLabel(resource.provider)}</span>
                </div>
                <div className="grid gap-3 text-sm">
                  <div>
                    <div className="text-xs text-[var(--text-muted)]">邮箱号</div>
                    <div className="mt-1 break-all font-mono text-[var(--text-primary)]">{resource.address}</div>
                  </div>
                  <div>
                    <div className="text-xs text-[var(--text-muted)]">来源账号</div>
                    <div className="mt-1 break-all text-[var(--text-primary)]">{resource.parent_email || "-"}</div>
                  </div>
                  <div>
                    <div className="text-xs text-[var(--text-muted)]">登录账号</div>
                    <div className="mt-1 break-all text-[var(--text-primary)]">{resource.login_account || "-"}</div>
                  </div>
                  <div>
                    <div className="text-xs text-[var(--text-muted)]">ChatGPT 账号</div>
                    <div className="mt-1 text-[var(--text-primary)]">
                      {resource.chatgpt_account_id ? `#${resource.chatgpt_account_id}` : "未绑定"}
                    </div>
                    {resource.chatgpt_account_email ? (
                      <div className="mt-1 break-all text-xs text-[var(--text-muted)]">{resource.chatgpt_account_email}</div>
                    ) : null}
                  </div>
                  {resource.review_category ? (
                    <div>
                      <div className="text-xs text-[var(--text-muted)]">复核分类</div>
                      <div className="mt-1 text-[var(--text-primary)]">
                        {reviewCategoryLabel(resource.review_category)}
                        {resource.failure_code ? ` · ${resource.failure_code}` : ""}
                      </div>
                      {resource.failure_stage ? (
                        <div className="mt-1 text-xs text-[var(--text-muted)]">失败阶段：{resource.failure_stage}</div>
                      ) : null}
                      {resource.review_reason ? (
                        <div className="mt-1 break-all text-xs text-[var(--text-muted)]">{resource.review_reason}</div>
                      ) : null}
                    </div>
                  ) : null}
                  <div>
                    <div className="text-xs text-[var(--text-muted)]">最近分配历史</div>
                    <div className="mt-1 text-[var(--text-primary)]">
                      {resource.allocation_status ? statusLabel(resource.allocation_status) : "暂无"}
                    </div>
                    {resource.allocation_reason ? (
                      <div className="mt-1 break-all text-xs text-[var(--text-muted)]">{resource.allocation_reason}</div>
                    ) : null}
                  </div>
                  <div className="grid gap-3 sm:grid-cols-2">
                    <div>
                      <div className="text-xs text-[var(--text-muted)]">地址类型</div>
                      <div className="mt-1 text-[var(--text-primary)]">{resource.address_type || "primary"}</div>
                    </div>
                    <div>
                      <div className="text-xs text-[var(--text-muted)]">更新时间</div>
                      <div className="mt-1 text-[var(--text-primary)]">{formatTime(resource.updated_at || resource.created_at)}</div>
                    </div>
                  </div>
                </div>
              </div>
            </div>
            <details open className="rounded-lg border border-[var(--border)] bg-[var(--bg-card)]">
              <summary className="cursor-pointer px-3 py-2 text-sm font-medium text-[var(--text-primary)]">原始数据</summary>
              <div className="grid gap-3 border-t border-[var(--border)] p-3 md:grid-cols-3">
                <div>
                  <div className="mb-1 text-xs text-[var(--text-muted)]">account</div>
                  <pre className="control-surface control-surface-mono max-h-80 overflow-auto whitespace-pre-wrap">{jsonBlock(account)}</pre>
                </div>
                <div>
                  <div className="mb-1 text-xs text-[var(--text-muted)]">address</div>
                  <pre className="control-surface control-surface-mono max-h-80 overflow-auto whitespace-pre-wrap">{jsonBlock(address)}</pre>
                </div>
                <div>
                  <div className="mb-1 text-xs text-[var(--text-muted)]">link</div>
                  <pre className="control-surface control-surface-mono max-h-80 overflow-auto whitespace-pre-wrap">{jsonBlock(link)}</pre>
                </div>
              </div>
            </details>
          </div>
        </div>
      </div>
    </div>
  );
}

 export default function MailboxResources() {
   const [payload, setPayload] = useState<MailboxPayload>({ items: [], total: 0, counts: {}, providers: [] });
   const [statusFilter, setStatusFilter] = useState("all");
   const [categoryFilter, setCategoryFilter] = useState("all");
   const [providerFilter, setProviderFilter] = useState("all");
  const [search, setSearch] = useState("");
  const [searchDraft, setSearchDraft] = useState("");
  const [selected, setSelected] = useState<Map<string, MailboxResource>>(new Map());
  const [selectingAll, setSelectingAll] = useState(false);
  const selectionRequest = useRef<AbortController | null>(null);
  const [page, setPage] = useState(1);
  const [detail, setDetail] = useState<MailboxDetail | null>(null);
  const [mailDialog, setMailDialog] = useState<{ resource: MailboxResource; messages: MailMessage[]; loading: boolean; error: string } | null>(null);
  const [registerCandidates, setRegisterCandidates] = useState<MailboxResource[]>([]);
  const [registerTask, setRegisterTask] = useState<{ resource: MailboxResource; taskId: string; status: string | null } | null>(null);
  const [loading, setLoading] = useState(true);
  const [bulkAction, setBulkAction] = useState("");
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const loadRequest = useRef<AbortController | null>(null);
  const detailRequest = useRef<AbortController | null>(null);
  const tableScroll = useRef<HTMLDivElement>(null);
  const pool = payload.api_mailbox_pool;
  const deleting = bulkAction === "purge";
  const statusChips = [
    { value: "any", label: "总计", count: Object.values(payload.counts).reduce((sum, n) => sum + n, 0) },
    { value: "bound", label: "已绑定", count: payload.counts.bound ?? 0 },
    { value: "allocated", label: "已分配", count: payload.counts.allocated ?? 0 },
    { value: "available", label: "台账可用", count: payload.counts.available ?? 0 },
    { value: "archived", label: "已归档", count: payload.counts.archived ?? 0 },
  ];

  const { items: pageResources, total, providers } = payload;
  const totalPages = Math.max(1, Math.ceil(total / MAILBOX_PAGE_SIZE));
  const currentPage = Math.min(page, totalPages);
  const pageStart = (currentPage - 1) * MAILBOX_PAGE_SIZE;
  const selectedResources = useMemo(() => [...selected.values()], [selected]);
  const selectedCount = selected.size;
  const checkedOnPage = pageResources.filter(item => selected.has(item.id)).length;
  const allPageSelected = checkedOnPage > 0 && checkedOnPage === pageResources.length;
  const allVisibleSelected = total > 0 && selectedCount === total && allPageSelected;
  const deletable = selectedResources.filter(item => item.status !== "allocated");
  const selectedRegistrableCount = selectedResources.filter((item) => item.status === "available" && !item.chatgpt_account_id).length;
   const selectedRestorableCount = selectedResources.filter((item) => item.status === "pending_review" && item.mailbox_address_id && item.allocation_id).length;
   const selectedValidatableCount = selectedResources.filter((item) => !["bound", "registered", "allocated"].includes(item.status)).length;
   const filters = new URLSearchParams({ status: statusFilter, provider: providerFilter, search, category: categoryFilter }).toString();
  const selectionDisabled = loading || selectingAll || Boolean(bulkAction) || searchDraft.trim() !== search;

  useEffect(() => {
    if (searchDraft.trim() === search) return;
    const timer = window.setTimeout(() => {
      setSearch(searchDraft.trim());
      setPage(1);
    }, 300);
    return () => window.clearTimeout(timer);
  }, [searchDraft, search]);

  useEffect(() => {
    tableScroll.current?.scrollTo(0, 0);
  }, [currentPage, filters]);

  useEffect(() => {
    setSelected(new Map());
    setSelectingAll(false);
    return () => selectionRequest.current?.abort();
  }, [filters]);

  const toggleOne = (resource: MailboxResource) => {
    setSelected((current) => {
      const next = new Map(current);
      if (next.has(resource.id)) next.delete(resource.id);
      else next.set(resource.id, resource);
      return next;
    });
  };

  const togglePage = () => {
    setSelected(current => {
      const next = new Map(current);
      for (const resource of pageResources) {
        if (allPageSelected) next.delete(resource.id);
        else next.set(resource.id, resource);
      }
      return next;
    });
  };

  const toggleVisible = async () => {
    if (allVisibleSelected) {
      setSelected(new Map());
      return;
    }
    const request = new AbortController();
    selectionRequest.current = request;
    setSelectingAll(true);
    setError("");
    try {
      const data: MailboxPayload = await apiFetch(
        `/mailboxes/resources?summary=true&page=1&select_all=true&${filters}`, { signal: request.signal },
      );
      if (request.signal.aborted) return;
      if (data.items.length !== data.total) throw new Error("未能获取完整筛选结果");
      setSelected(new Map(data.items.map(item => [item.id, item])));
    } catch {
      if (!request.signal.aborted) setError("全选筛选结果失败，请重试。");
    } finally {
      if (!request.signal.aborted) setSelectingAll(false);
    }
  };

  const load = useCallback(async () => {
    loadRequest.current?.abort();
    const request = new AbortController();
    loadRequest.current = request;
    setLoading(true);
    setError("");
    try {
      const data: MailboxPayload = await apiFetch(
        `/mailboxes/resources?summary=true&page=${page}&page_size=${MAILBOX_PAGE_SIZE}&${filters}`,
        { signal: request.signal },
      );
      if (request.signal.aborted) return;
      if (data.total == null) {
        setError("请重启后端以启用邮箱分页。");
        return;
      }
      const last = Math.max(1, Math.ceil(data.total / MAILBOX_PAGE_SIZE));
      if (page > last) {
        setPage(last);
        return;
      }
      setPayload(data);
      setSelected(current => {
        if (!current.size) return current;
        const next = new Map(current);
        for (const item of data.items) {
          if (next.has(item.id)) next.set(item.id, item);
        }
        return next;
      });
    } catch {
      if (!request.signal.aborted) {
        setPayload({ items: [], total: 0, counts: {}, providers: [] });
        setError("加载邮箱资源失败，请重试。");
      }
    } finally {
      if (!request.signal.aborted) setLoading(false);
    }
  }, [filters, page]);

  useEffect(() => {
    load();
    return () => {
      loadRequest.current?.abort();
      detailRequest.current?.abort();
    };
  }, [load]);

  const openDetail = async (resource: MailboxResource) => {
    detailRequest.current?.abort();
    const request = new AbortController();
    detailRequest.current = request;
    setError("");
    try {
      const data: MailboxDetail = await apiFetch(`/mailboxes/resources/${encodeURIComponent(resource.id)}`, { signal: request.signal });
      if (!request.signal.aborted) setDetail(data);
    } catch {
      if (!request.signal.aborted) setError("加载邮箱详情失败，请重试。");
    }
  };

  const copyAddress = async (address: string) => {
    if (!address || !navigator?.clipboard) return;
    await navigator.clipboard.writeText(address);
  };

  const releaseAddress = async (resource: MailboxResource) => {
    if (!resource.mailbox_address_id) return;
    if (!confirm(`释放邮箱 ${resource.address}？`)) return;
    await apiFetch(`/mailboxes/addresses/${resource.mailbox_address_id}/release`, { method: "POST" });
    await load();
  };

  const permanentlyDelete = async (items: MailboxResource[]) => {
    if (selectionDisabled || !items.length) return;
    const target = items.length === 1 ? items[0].address : `选中的 ${items.length} 条邮箱资源`;
    if (!confirm(`永久删除 ${target}？\n\n将同时删除本地绑定和分配历史，无法撤销。API 邮箱会同步从配置的邮箱池文件中整行删除。不会删除 ChatGPT 账号或修改手动填写的邮箱列表。正在使用的邮箱会跳过。`)) return;
    setBulkAction("purge");
    setError("");
    setNotice("");
    try {
      const ids = items.map(item => item.id);
      const versions = Object.fromEntries(items.map(item => [item.id, item.updated_at ?? ""]));
      const result = await apiFetch("/mailboxes/resources/batch-delete", {
        method: "POST", body: JSON.stringify({ ids, versions }),
      });
      setSelected(current => {
        const next = new Map(current);
        for (const id of ids) next.delete(id);
        return next;
      });
      if (detail && ids.includes(detail.resource.id)) setDetail(null);
      setNotice(`已永久删除 ${result.deleted} 条，正在使用或已变更跳过 ${result.protected_ids.length} 条，已不存在 ${result.missing} 条。`);
      await load();
    } catch {
      setError("未确认删除结果，请检查邮箱池文件并刷新列表核对记录。");
    } finally {
      setBulkAction("");
    }
  };

  const archiveMailbox = async (resource: MailboxResource) => {
    if (!confirm(`归档邮箱 ${resource.address}？资源会从日常使用中隐藏，但分配和绑定历史会保留。`)) return;
    await apiFetch(`/mailboxes/accounts/${resource.mailbox_account_id}`, { method: "DELETE" });
    if (detail?.resource.id === resource.id) setDetail(null);
    setSelected(current => new Map([...current].filter(([, item]) =>
      item.mailbox_account_id !== resource.mailbox_account_id
    )));
    await load();
  };

  const fetchMessages = async (resource: MailboxResource) => {
    setMailDialog({ resource, messages: [], loading: true, error: "" });
    try {
      const data = await apiFetch(`/mailboxes/addresses/${resource.mailbox_address_id}/messages?limit=10`);
      setMailDialog({ resource, messages: Array.isArray(data?.items) ? data.items : [], loading: false, error: "" });
    } catch (exc: any) {
      setMailDialog({ resource, messages: [], loading: false, error: exc?.message || "获取邮件失败" });
    }
  };

  const registerWithMailbox = async (resource: MailboxResource) => {
    if (!resource.mailbox_address_id) return;
    if (resource.status === "bound" || resource.status === "registered" || resource.chatgpt_account_id) {
      throw new Error("该邮箱已注册或已绑定账号");
    }
    setRegisterCandidates([resource]);
  };

  const createRegisterTask = async (resource: MailboxResource, options: MailboxRegistrationOptions) => {
    return apiFetch("/tasks/register", {
      method: "POST",
      body: JSON.stringify({
        email: resource.address,
        count: 1,
        concurrency: 1,
        executor_type: options.executorType,
        captcha_solver: "auto",
        proxy: options.proxyMode === "manual" ? options.proxyValue : null,
        platform_proxy_mode: options.proxyMode,
        platform_proxy_value: options.proxyValue,
        mailbox_proxy_mode: "direct",
        mailbox_proxy_value: "",
        extra: {
          identity_provider: "mailbox",
          mail_provider: resource.provider,
          mailbox_address_id: resource.mailbox_address_id,
          prefer_password_registration: true,
          browser_visible: options.visibleWindow,
        },
      }),
    });
  };

  const startRegisterTasks = async (options: MailboxRegistrationOptions) => {
    const candidates = [...registerCandidates];
    if (candidates.length === 0) return;
    const results = await Promise.allSettled(candidates.map((item) => createRegisterTask(item, options)));
    const taskIds = results
      .filter((item): item is PromiseFulfilledResult<any> => item.status === "fulfilled")
      .map((item) => String(item.value?.task_id || ""))
      .filter(Boolean);
    const firstTask = taskIds[0];
    if (!firstTask) {
      const firstError = results.find((item): item is PromiseRejectedResult => item.status === "rejected");
      throw firstError?.reason || new Error("注册任务创建失败");
    }
    setRegisterCandidates([]);
    setRegisterTask({ resource: candidates[0], taskId: firstTask, status: null });
    setNotice(`已创建 ${taskIds.length}/${candidates.length} 个注册任务`);
    setSelected(new Map());
  };

  const runBulkAction = async (action: string) => {
    const items = selectedResources;
    if (items.length === 0) return;
    setBulkAction(action);
    setError("");
    setNotice("");
    try {
      if (action === "copy") {
        await navigator.clipboard.writeText(items.map((item) => item.address).join("\n"));
        setNotice(`已复制 ${items.length} 个邮箱`);
        return;
      }
      if (action === "register") {
        const candidates = items.filter((item) => item.status === "available" && !item.chatgpt_account_id);
        if (candidates.length === 0) throw new Error("选中项里没有可注册邮箱");
        setRegisterCandidates(candidates);
        return;
      }
      if (action === "release") {
        const candidates = items.filter((item) => item.status === "allocated");
        if (candidates.length === 0) throw new Error("选中项里没有可释放邮箱");
        if (!confirm(`释放 ${candidates.length} 个选中邮箱？`)) return;
        await Promise.all(candidates.map((item) => apiFetch(`/mailboxes/addresses/${item.mailbox_address_id}/release`, { method: "POST" })));
        setNotice(`已释放 ${candidates.length} 个邮箱`);
      }
      if (action === "restore") {
        const candidates = items.filter((item) => item.status === "pending_review" && item.mailbox_address_id && item.allocation_id);
        if (candidates.length === 0) throw new Error("选中项里没有待复核邮箱");
        const restoredIds = new Set<string>();
        const failures: string[] = [];
        for (const item of candidates) {
          try {
            const query = new URLSearchParams({ allocation_id: item.allocation_id! });
            await apiFetch(`/mailboxes/addresses/${item.mailbox_address_id}/restore?${query}`, { method: "POST" });
            restoredIds.add(item.id);
          } catch (exc: unknown) {
            failures.push(exc instanceof Error ? exc.message : "恢复失败");
          }
        }
        setSelected((current) => new Map([...current].filter(([id]) => !restoredIds.has(id))));
        await load();
        setNotice(`已恢复 ${restoredIds.size} 个邮箱，失败 ${failures.length} 个`);
        if (failures.length) setError(`恢复失败的邮箱保留选中状态。${failures[0]}`);
        return;
      }
      if (action === "validate") {
        const ids = items.map((item) => item.id);
        if (!confirm(`校验 ${ids.length} 个选中邮箱？失效（已撤销）邮箱会自动归档为“已废弃”。`)) return;
        const result: { checked: number; valid: number; archived: number; skipped: number; failed: number; errors?: string[] } =
          await apiFetch("/mailboxes/resources/validate-dead", { method: "POST", body: JSON.stringify({ ids }) });
        setSelected(new Map());
        await load();
        setNotice(`已校验 ${result.checked} 个：正常 ${result.valid} 个，失效归档 ${result.archived} 个，跳过 ${result.skipped} 个，失败 ${result.failed} 个`);
        if (result.errors?.length) setError(result.errors.join("；"));
        return;
      }
      if (action === "archive") {
        const accountIds = Array.from(new Set(items.map((item) => item.mailbox_account_id).filter(Boolean)));
        if (accountIds.length === 0) throw new Error("选中项里没有可归档资源");
        if (!confirm(`归档 ${accountIds.length} 个邮箱资源？分配和绑定历史会保留。`)) return;
        const archived = new Set<string>();
        for (const id of accountIds) {
          try {
            await apiFetch(`/mailboxes/accounts/${id}`, { method: "DELETE" });
            archived.add(id);
          } catch {
            setSelected(current => new Map([...current].filter(([, item]) =>
              !archived.has(item.mailbox_account_id)
            )));
            await load();
            setError(`已归档 ${archived.size} 个，剩余 ${accountIds.length - archived.size} 个未确认，已停止归档。请刷新后核对。`);
            return;
          }
        }
        setNotice(`已归档 ${archived.size} 个邮箱资源`);
      }
      setSelected(new Map());
      await load();
    } catch (exc: any) {
      setError(exc?.message || "批量操作失败");
    } finally {
      setBulkAction("");
    }
  };

  const handleAction = async (resource: MailboxResource, action: string) => {
    setError("");
    setNotice("");
    try {
      if (action === "copy") await copyAddress(resource.address);
      if (action === "messages") await fetchMessages(resource);
      if (action === "register") await registerWithMailbox(resource);
      if (action === "release") await releaseAddress(resource);
      if (action === "restore" && resource.allocation_id) {
        const query = new URLSearchParams({ allocation_id: resource.allocation_id });
        await apiFetch(`/mailboxes/addresses/${resource.mailbox_address_id}/restore?${query}`, { method: "POST" });
        await load();
        setNotice(`已恢复邮箱 ${resource.address}`);
      }
      if (action === "archive") await archiveMailbox(resource);
      if (action === "validate") {
        const result: { checked: number; valid: number; archived: number; skipped: number; failed: number; errors?: string[] } =
          await apiFetch("/mailboxes/resources/validate-dead", { method: "POST", body: JSON.stringify({ ids: [resource.id] }) });
        await load();
        setNotice(`已校验 ${resource.address}：正常 ${result.valid} 个，失效归档 ${result.archived} 个，跳过 ${result.skipped} 个，失败 ${result.failed} 个`);
        if (result.errors?.length) setError(result.errors.join("；"));
      }
    } catch (exc: any) {
      setError(exc?.message || "操作失败");
    }
  };

  return (
    <div className="flex min-w-0 flex-col gap-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="min-w-0">
          <h1 className="text-lg font-semibold text-[var(--text-primary)]">邮箱资源</h1>
          <div className="mt-1 text-[12px] text-[var(--text-muted)]">
            匹配 {total} 条记录
          </div>
        </div>
        <Button variant="outline" size="sm" onClick={() => { setNotice(""); setSelected(new Map()); load(); }} disabled={selectionDisabled}>
          <RefreshCw className="mr-2 h-4 w-4" />
          {loading ? "刷新中" : "刷新列表"}
        </Button>
      </div>

      {error ? (
        <div className="rounded-lg border border-red-500/20 bg-red-500/10 px-3 py-2 text-sm text-red-400">
          {error}
        </div>
      ) : null}
      {notice ? (
        <div className="rounded-lg border border-emerald-500/20 bg-emerald-500/10 px-3 py-2 text-sm text-emerald-400">
          {notice}
        </div>
      ) : null}

      <Card className="record-panel">
        <div className="record-tools">
          <div className="relative w-full min-w-[220px] sm:w-72">
            <Search className="pointer-events-none absolute left-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-[var(--text-muted)]" />
            <input
              value={searchDraft}
              disabled={Boolean(bulkAction)}
              onChange={(event) => setSearchDraft(event.target.value)}
              aria-label="搜索邮箱、来源、账号"
              placeholder="搜索邮箱、来源、账号"
              className="control-surface control-surface-compact pl-8"
            />
          </div>
           <select aria-label="邮箱状态" className="control-surface control-surface-compact w-auto! min-w-28" value={statusFilter} disabled={Boolean(bulkAction)} onChange={(event) => { setStatusFilter(event.target.value); setPage(1); }}>
             {statusOptions.map((option) => (
               <option key={option.value} value={option.value}>{option.label}</option>
             ))}
           </select>
           <select aria-label="复核分类" className="control-surface control-surface-compact w-auto! min-w-32" value={categoryFilter} disabled={Boolean(bulkAction)} onChange={(event) => { setCategoryFilter(event.target.value); setPage(1); }}>
             {reviewCategoryOptions.map((option) => (
               <option key={option.value} value={option.value}>{option.label}</option>
             ))}
           </select>
          <select aria-label="服务商" className="control-surface control-surface-compact w-auto! min-w-32" value={providerFilter} disabled={Boolean(bulkAction)} onChange={(event) => { setProviderFilter(event.target.value); setPage(1); }}>
            <option value="all">全部服务商</option>
            {providers.map((provider) => (
              <option key={provider} value={provider}>{provider}</option>
            ))}
          </select>
          <div className="flex w-full flex-wrap items-center gap-2 text-xs text-[var(--text-muted)]">
            {statusChips.map(chip => (
              <button key={chip.value} type="button" aria-pressed={statusFilter === chip.value}
                disabled={Boolean(bulkAction)}
                title={chip.value === "any" ? "查看全部记录，含已归档" : chip.label}
                className={`filter-stat-chip ${statusFilter === chip.value ? "is-active" : ""}`}
                onClick={() => {
                  if (chip.value === "any") {
                    setSearchDraft("");
                    setSearch("");
                    setProviderFilter("all");
                  }
                  setStatusFilter(statusFilter === chip.value ? "all" : chip.value);
                  setPage(1);
                }}>
                {chip.label} {chip.count}
              </button>
            ))}
            {pool && "allocatable" in pool && (
              <span
                className="rounded border border-[var(--border)] bg-[var(--bg-card)] px-2 py-1"
                title="包含已加入 API 邮箱池、尚未出现在资源台账里的邮箱"
              >
                当前池可分配 {pool.allocatable} / {pool.total}
              </span>
            )}
          </div>
        </div>
        {pool && "error" in pool && (
          <p role="status" className="px-3 pb-3 text-xs text-amber-600 dark:text-amber-400">{pool.error}</p>
        )}
        <div className={`record-tools ${selectedCount ? "bg-[var(--accent-soft)]" : ""}`}>
          <Button variant="outline" size="sm" disabled={!pageResources.length || selectionDisabled} onClick={togglePage}>
            {allPageSelected ? "取消本页" : "全选本页"}
          </Button>
          <Button variant="outline" size="sm" disabled={!total || selectionDisabled} onClick={toggleVisible}
            title="跨页选择当前筛选结果。点总计可包含已归档记录。">
            {selectingAll ? "选择中…" : allVisibleSelected ? "取消全选" : "全选筛选结果"}
          </Button>
          {statusFilter === "all" && !!payload.counts.archived && (
            <span className="text-xs text-[var(--text-muted)]">点“总计”可包含已归档记录</span>
          )}
          {selectedCount > 0 && <>
            <Button variant="ghost" size="sm" onClick={() => setSelected(new Map())} disabled={selectionDisabled}>
              取消选择
            </Button>
            <span className="text-xs text-[var(--text-muted)]">已选 {selectedCount}</span>
          </>}
          {selectedCount > 0 && <Button variant="outline" size="sm" className="ml-auto text-red-500"
            disabled={selectionDisabled || !deletable.length} onClick={() => permanentlyDelete(deletable)}
            title="永久删除所选资源及其绑定和分配历史，跳过已分配的邮箱">
            <Trash2 className="mr-1.5 h-3.5 w-3.5" />
            {deleting ? "删除中…" : `删除已选 (${deletable.length})`}
          </Button>}
        </div>
        {selectedCount > 0 ? (
          <div className="flex flex-wrap items-center gap-2 border-t border-[var(--border)] px-3 py-2">
            <Button variant="outline" size="sm" onClick={() => runBulkAction("copy")} disabled={selectionDisabled} className="h-7 px-2.5 text-xs">
              <Copy className="mr-1.5 h-3.5 w-3.5" />
              复制
            </Button>
            <Button variant="outline" size="sm" onClick={() => runBulkAction("register")} disabled={selectionDisabled || selectedRegistrableCount === 0} className="h-7 px-2.5 text-xs">
              <UserPlus className="mr-1.5 h-3.5 w-3.5" />
              注册可用({selectedRegistrableCount})
            </Button>
            <Button variant="outline" size="sm" onClick={() => runBulkAction("release")} disabled={selectionDisabled} className="h-7 px-2.5 text-xs">
              <RotateCcw className="mr-1.5 h-3.5 w-3.5" />
              释放
            </Button>
             <Button variant="outline" size="sm" onClick={() => runBulkAction("archive")} disabled={selectionDisabled} className="h-7 px-2.5 text-xs">
               <Archive className="mr-1.5 h-3.5 w-3.5" />
               归档资源
             </Button>
             <Button variant="outline" size="sm" onClick={() => runBulkAction("validate")} disabled={selectionDisabled || selectedValidatableCount === 0} className="h-7 px-2.5 text-xs">
               <Search className="mr-1.5 h-3.5 w-3.5" />
               {bulkAction === "validate" ? "校验中…" : `校验失效(${selectedValidatableCount})`}
             </Button>
            <Button variant="outline" size="sm" onClick={() => runBulkAction("restore")} disabled={selectionDisabled || selectedRestorableCount === 0} className="h-7 px-2.5 text-xs">
              <RotateCcw className="mr-1.5 h-3.5 w-3.5" />
              {bulkAction === "restore" ? "恢复中…" : `全部恢复可用(${selectedRestorableCount})`}
            </Button>
          </div>
        ) : null}
        <div ref={tableScroll} className="glass-table-wrap overflow-auto">
          <table className="mail-table table-fixed w-full min-w-[960px] text-sm">
            <colgroup>
              <col className="w-10" />
              <col className="w-[31%]" />
              <col className="w-[11%]" />
              <col className="w-[11%]" />
              <col className="w-[18%]" />
              <col className="w-[10%]" />
              <col className="w-[17%]" />
            </colgroup>
            <thead className="sticky top-0 z-10 bg-[var(--bg-pane)]/80">
              <tr className="border-b border-[var(--border)] text-xs font-medium uppercase tracking-wider text-[var(--text-muted)]">
                <th className="w-10 px-3 py-2 text-left">
                  <input
                    type="checkbox"
                    ref={node => { if (node) node.indeterminate = checkedOnPage > 0 && !allPageSelected; }}
                    checked={allPageSelected}
                    onChange={togglePage}
                    disabled={!pageResources.length || selectionDisabled}
                    aria-label="全选本页"
                    title="全选本页"
                    className="checkbox-accent rounded-[3px] border-[var(--border)] bg-transparent text-[var(--text-primary)] focus:ring-[var(--text-primary)] focus:ring-offset-0"
                  />
                </th>
                <th className="px-3 py-2 text-left">邮箱号</th>
                <th className="px-3 py-2 text-left">状态</th>
                <th className="px-3 py-2 text-left">服务商</th>
                <th className="px-3 py-2 text-left">ChatGPT 账号</th>
                <th className="px-3 py-2 text-left">更新时间</th>
                <th className="px-3 py-2 text-right">操作</th>
              </tr>
            </thead>
            <tbody>
              {total === 0 && (
                <tr>
                  <td colSpan={7} className="px-4 py-24 text-center">
                    <div className="flex flex-col items-center justify-center space-y-3">
                      <div className="flex h-12 w-12 items-center justify-center rounded-full border border-[var(--border)] bg-[var(--bg-pane)] shadow-sm">
                        <span className="text-lg text-[var(--text-muted)]">@</span>
                      </div>
                      <h3 className="text-sm font-medium text-[var(--text-primary)]">
                        {loading ? "正在加载邮箱资源…" : error ? "邮箱资源加载失败" : "暂无匹配的邮箱"}
                      </h3>
                    </div>
                  </td>
                </tr>
              )}
              {pageResources.map((resource) => (
                <tr
                  key={resource.id}
                  className={`group cursor-pointer border-b border-[var(--border)]/30 transition-colors hover:bg-[var(--text-primary)]/[0.02] ${selected.has(resource.id) ? "bg-[var(--accent-soft)]" : ""}`}
                  onClick={() => openDetail(resource)}
                >
                  <td className="px-3 py-2.5 align-top" onClick={(event) => event.stopPropagation()}>
                    <input
                      type="checkbox"
                      aria-label={resource.address}
                      checked={selected.has(resource.id)}
                      onChange={() => toggleOne(resource)}
                      disabled={selectionDisabled}
                      className="checkbox-accent rounded-[3px] border-[var(--border)] bg-transparent text-[var(--text-primary)] focus:ring-[var(--text-primary)] focus:ring-offset-0"
                    />
                  </td>
                  <td className="px-3 py-2.5 align-top font-mono text-sm text-[var(--text-primary)]">
                    <div className="min-w-0">
                      <div className="truncate tracking-tight" title={resource.address}>{resource.address}</div>
                      {resource.address_type && resource.address_type !== "primary" && (
                        <div className="mt-1 truncate text-xs text-[var(--text-muted)]">{resource.address_type}</div>
                      )}
                    </div>
                  </td>
                   <td className="px-3 py-2.5 align-top">
                     <StatusPill status={resource.status} />
                     {resource.review_category ? (
                       <div className="mt-1 text-xs text-[var(--text-muted)]" title={resource.review_reason || resource.failure_code || ""}>
                         {reviewCategoryLabel(resource.review_category)}
                       </div>
                     ) : null}
                     {isOutsideApiPool(resource) && (
                       <div className="mt-1 text-xs text-amber-600 dark:text-amber-400">未加入当前池</div>
                     )}
                   </td>
                  <td className="px-3 py-2.5 align-top text-[var(--text-secondary)]">
                    <div className="truncate" title={resource.provider}>{providerLabel(resource.provider)}</div>
                  </td>
                  <td className="px-3 py-2.5 align-top">
                    {resource.chatgpt_account_id ? (
                      <div className="min-w-0">
                        <div className="font-medium text-[var(--text-primary)]">#{resource.chatgpt_account_id}</div>
                        <div className="mt-1 truncate text-xs text-[var(--text-muted)]" title={resource.chatgpt_account_email || ""}>
                          {resource.chatgpt_account_email || "未记录邮箱"}
                        </div>
                      </div>
                    ) : (
                      <span className="text-xs text-[var(--text-muted)]">未绑定</span>
                    )}
                  </td>
                  <td className="whitespace-nowrap px-3 py-2.5 align-top font-mono text-xs text-[var(--text-muted)]" title={formatTime(resource.updated_at || resource.created_at)}>
                    {formatCompactTime(resource.updated_at || resource.created_at)}
                  </td>
                  <td className="px-3 py-2.5 align-top" onClick={(event) => event.stopPropagation()}>
                    <div className="flex items-center justify-end">
                      <button type="button" disabled={selectionDisabled || resource.status === "allocated"}
                        onClick={() => permanentlyDelete([resource])} aria-label={`永久删除 ${resource.address}`}
                        title={resource.status === "allocated" ? "邮箱正在使用" : "永久删除邮箱资源"}
                        className="mr-1 rounded p-1 text-red-500 hover:bg-red-500/10 disabled:opacity-40">
                        <Trash2 className="h-3.5 w-3.5" />
                      </button>
                      <ActionMenu
                        disabled={Boolean(bulkAction)}
                        resource={resource}
                        onDetail={() => openDetail(resource)}
                        onAction={handleAction}
                      />
                    </div>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        <div className="flex shrink-0 flex-wrap items-center justify-between gap-3 border-t border-[var(--border)] px-4 py-2.5 text-xs text-[var(--text-muted)]">
          <span>{total ? `显示 ${pageStart + 1}–${pageStart + pageResources.length} 条，共 ${total} 条` : "共 0 条"}</span>
          <div className="flex items-center gap-2">
            <Button type="button" variant="outline" size="sm" disabled={selectionDisabled || currentPage === 1} onClick={() => setPage(currentPage - 1)}>上一页</Button>
            <span>第 {currentPage} / {totalPages} 页</span>
            <Button type="button" variant="outline" size="sm" disabled={selectionDisabled || currentPage === totalPages} onClick={() => setPage(currentPage + 1)}>下一页</Button>
          </div>
        </div>
      </Card>

      {detail ? (
        <DetailModal
          {...detail}
          onClose={() => setDetail(null)}
        />
      ) : null}

      {mailDialog ? (
        <MailMessagesModal
          resource={mailDialog.resource}
          messages={mailDialog.messages}
          loading={mailDialog.loading}
          error={mailDialog.error}
          onRefresh={() => fetchMessages(mailDialog.resource)}
          onClose={() => setMailDialog(null)}
        />
      ) : null}

      {registerCandidates.length > 0 ? (
        <MailboxRegisterConfigModal
          resources={registerCandidates}
          onStart={startRegisterTasks}
          onClose={() => setRegisterCandidates([])}
        />
      ) : null}

      {registerTask ? (
        <MailboxRegisterTaskModal
          resource={registerTask.resource}
          taskId={registerTask.taskId}
          taskStatus={registerTask.status}
          onDone={(status) => {
            setRegisterTask((current) => current ? { ...current, status } : current);
            load();
          }}
          onClose={() => {
            setRegisterTask(null);
            load();
          }}
        />
      ) : null}
    </div>
  );
}
