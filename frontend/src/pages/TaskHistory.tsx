import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Eye, RefreshCw, Square, Trash2, X } from "lucide-react";

import { TaskLogPanel } from "@/components/tasks/TaskLogPanel";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { formatDateTime, type Language } from "@/lib/i18n";
import { useI18n } from "@/lib/i18n-context";
import type { TranslationKey } from "@/lib/i18n";
import {
  getTaskStatusText,
  isCancellableTaskStatus,
  isTerminalTaskStatus,
  TASK_STATUS_VARIANTS,
} from "@/lib/tasks";
import { apiFetch, cn } from "@/lib/utils";

type TaskItem = {
  id: string;
  task_id?: string;
  type: string;
  platform: string;
  status: string;
  progress: string;
  progress_detail?: {
    current: number;
    total: number;
    label: string;
  };
  success: number;
  error_count: number;
  error: string;
  created_at?: string;
  started_at?: string;
  finished_at?: string;
  updated_at?: string;
};

const PAGE_SIZE = 25;

const STATUS_OPTIONS = [
  "",
  "pending",
  "claimed",
  "running",
  "succeeded",
  "failed",
  "interrupted",
  "cancel_requested",
  "cancelled",
];

const TYPE_OPTIONS = [
  "",
  "register",
  "account_check_all",
  "platform_action",
  "codex_oauth_batch",
  "relogin_batch",
  "account_push",
];

function taskTypeLabel(type: string, t: (key: TranslationKey) => string) {
  switch (type) {
    case "register":
      return t("taskHistory.type.register");
    case "account_check_all":
      return t("taskHistory.type.account_check_all");
    case "platform_action":
      return t("taskHistory.type.platform_action");
    case "codex_oauth_batch":
      return t("taskHistory.type.codex_oauth_batch");
    case "relogin_batch":
      return t("taskHistory.type.relogin_batch");
    case "account_push":
      return t("taskHistory.type.account_push");
    default:
      return type || "-";
  }
}

function formatMaybeDate(value: string | undefined, language: Language) {
  if (!value) return "-";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return "-";
  return formatDateTime(date, language, {
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
  });
}

function progressPercent(task: TaskItem) {
  const detail = task.progress_detail;
  if (!detail || !detail.total) return task.status === "succeeded" ? 100 : 0;
  return Math.max(0, Math.min(100, Math.round((detail.current / detail.total) * 100)));
}

export default function TaskHistory() {
  const { t, language } = useI18n();
  const [items, setItems] = useState<TaskItem[]>([]);
  const [total, setTotal] = useState(0);
  const [running, setRunning] = useState(0);
  const [offset, setOffset] = useState(0);
  const [pageInput, setPageInput] = useState("1");
  const tableScroll = useRef<HTMLDivElement>(null);
  const [status, setStatus] = useState("");
  const [platform, setPlatform] = useState("");
  const [type, setType] = useState("");
  const [loading, setLoading] = useState(false);
  const [refreshed, setRefreshed] = useState(false);
  const [terminatingId, setTerminatingId] = useState("");
  const [selectedTaskId, setSelectedTaskId] = useState("");
  const [error, setError] = useState("");
  const latestLoad = useRef<AbortController | null>(null);
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [selecting, setSelecting] = useState(false);
  const [deleting, setDeleting] = useState(false);
  const [notice, setNotice] = useState("");
  const selectionRequest = useRef<AbortController | null>(null);
  const filters = new URLSearchParams({ status, platform, type }).toString();
  useEffect(() => {
    tableScroll.current?.scrollTo(0, 0);
  }, [offset, filters]);

  const busy = loading || selecting || deleting || Boolean(terminatingId);
  const pageIds = items.filter(task => isTerminalTaskStatus(task.status)).map(task => task.id);
  const checked = pageIds.filter(id => selected.has(id)).length;
  const pageSelected = checked > 0 && checked === pageIds.length;

  useEffect(() => {
    setSelected(new Set());
    setNotice("");
    setSelecting(false);
    return () => selectionRequest.current?.abort();
  }, [filters]);

  const toggleIds = (ids: string[], remove: boolean) => {
    setSelected(current => {
      const next = new Set(current);
      for (const id of ids) {
        if (remove) next.delete(id);
        else next.add(id);
      }
      return next;
    });
  };

  const selectAll = async () => {
    const request = new AbortController();
    selectionRequest.current = request;
    setSelecting(true);
    setNotice("");
    setError("");
    try {
      const { ids } = await apiFetch(`/tasks/deletable-ids?${filters}`, { signal: request.signal });
      if (request.signal.aborted) return;
      setSelected(new Set<string>(ids));
      if (!ids.length) setNotice(t("taskHistory.finishedOnly"));
    } catch {
      if (!request.signal.aborted) setError(t("taskHistory.selectFailed"));
    } finally {
      if (!request.signal.aborted) setSelecting(false);
    }
  };

  const load = useCallback(async (manual = false) => {
    latestLoad.current?.abort();
    const request = new AbortController();
    latestLoad.current = request;
    setLoading(true);
    setRefreshed(false);
    setError("");
    try {
      const data = await apiFetch(`/tasks?limit=${PAGE_SIZE}&offset=${offset}&${filters}`, {
        signal: request.signal, cache: manual ? "no-store" : "default",
      });
      if (request.signal.aborted) return;
      const lastOffset = Math.max(0, Math.ceil(data.total / PAGE_SIZE) - 1) * PAGE_SIZE;
      if (offset > lastOffset) {
        setOffset(lastOffset);
        return;
      }
      setItems(data.items || []);
      setTotal(Number(data.total || 0));
      setRunning(Number(data.running || 0));
      setRefreshed(manual);
    } catch (exc: unknown) {
      if (!request.signal.aborted) {
        setError(manual ? t("taskHistory.refreshFailed") : (exc instanceof Error ? exc.message : t("taskHistory.loadFailed")));
      }
    } finally {
      if (!request.signal.aborted) setLoading(false);
    }
  }, [offset, filters, t]);

  useEffect(() => {
    load();
    return () => latestLoad.current?.abort();
  }, [load]);

  const platforms = useMemo(() => {
    const values = new Set(items.map((item) => item.platform).filter(Boolean));
    if (platform) values.add(platform);
    return Array.from(values).sort();
  }, [items, platform]);

  const pages = Math.max(1, Math.ceil(total / PAGE_SIZE));
  const currentPage = Math.floor(offset / PAGE_SIZE) + 1;

  useEffect(() => {
    setPageInput(String(currentPage));
  }, [currentPage]);

  const jumpToPage = () => {
    if (busy) return;
    const requested = Number.parseInt(pageInput, 10);
    if (!Number.isFinite(requested)) {
      setPageInput(String(currentPage));
      return;
    }
    const targetPage = Math.min(pages, Math.max(1, requested));
    setPageInput(String(targetPage));
    setOffset((targetPage - 1) * PAGE_SIZE);
  };

  const deleteRecords = async (ids: string[]) => {
    if (!ids.length || busy) return;
    const target = ids.length === 1 ? ids[0] + "\n" : "";
    if (!confirm(target + t("taskHistory.confirmDelete", { count: ids.length }))) return;
    setDeleting(true);
    setNotice("");
    setError("");
    try {
      const result = await apiFetch("/tasks/batch-delete", {
        method: "POST", body: JSON.stringify({ ids }),
      });
      toggleIds(ids, true);
      setNotice(t("taskHistory.deleted", {
        deleted: result.deleted, protected: result.protected_ids.length, missing: result.missing,
      }));
      await load();
    } catch {
      setError(t("taskHistory.deleteFailed"));
    } finally {
      setDeleting(false);
    }
  };

  const cancelTask = async (taskId: string) => {
    setTerminatingId(taskId);
    try {
      await apiFetch(`/tasks/${taskId}/cancel`, { method: "POST" });
      await load();
    } finally {
      setTerminatingId("");
    }
  };

  const resetFilters = () => {
    setStatus("");
    setPlatform("");
    setType("");
    setOffset(0);
  };

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-xl font-semibold text-[var(--text-primary)]">
            {t("taskHistory.title")}
          </h1>
          <div className="mt-1.5 flex flex-wrap items-center gap-4 text-[13px] text-[var(--text-muted)]">
            <span>{t("taskHistory.metric.total")} <strong className="text-[var(--text-primary)]">{total}</strong></span>
            <span>{t("taskHistory.metric.running")} <strong className="text-[var(--text-accent)]">{running}</strong></span>
          </div>
        </div>
        <div className="flex items-center gap-3">
          <span role="status" className="text-xs text-[var(--text-muted)]">
            {refreshed && t("taskHistory.refreshed")}
          </span>
          <Button variant="outline" size="sm" onClick={() => { setSelected(new Set()); setNotice(""); void load(true); }} disabled={busy} aria-busy={loading}>
            <RefreshCw className={cn("mr-1.5 h-4 w-4", loading && "animate-spin")} />
            {loading ? t("taskHistory.refreshing") : t("common.refresh")}
          </Button>
        </div>
      </div>

      <div className="record-panel rounded-xl border border-[var(--border)] bg-[var(--bg-card)] shadow-[var(--shadow-soft)]">
        <div className="record-tools">
          <select
            className="control-surface control-surface-compact w-auto! min-w-32 max-sm:flex-1"
            aria-label={t("taskHistory.allStatuses")}
            value={status}
            disabled={deleting}
            onChange={(event) => {
              setStatus(event.target.value);
              setOffset(0);
            }}
          >
            {STATUS_OPTIONS.map((value) => (
              <option key={value || "all"} value={value}>
                {value ? getTaskStatusText(value, language) : t("taskHistory.allStatuses")}
              </option>
            ))}
          </select>
          <select
            className="control-surface control-surface-compact w-auto! min-w-32 max-sm:flex-1"
            aria-label={t("taskHistory.allTypes")}
            value={type}
            disabled={deleting}
            onChange={(event) => {
              setType(event.target.value);
              setOffset(0);
            }}
          >
            {TYPE_OPTIONS.map((value) => (
              <option key={value || "all"} value={value}>
                {value ? taskTypeLabel(value, t) : t("taskHistory.allTypes")}
              </option>
            ))}
          </select>
          <select
            className="control-surface control-surface-compact w-auto! min-w-32 max-sm:flex-1"
            aria-label={t("taskHistory.allPlatforms")}
            value={platform}
            disabled={deleting}
            onChange={(event) => {
              setPlatform(event.target.value);
              setOffset(0);
            }}
          >
            <option value="">{t("taskHistory.allPlatforms")}</option>
            {platforms.map((value) => (
              <option key={value} value={value}>
                {value}
              </option>
            ))}
          </select>
          {(status || platform || type) && (
            <Button variant="ghost" size="sm" onClick={resetFilters} disabled={deleting}>
              {t("common.clear")}
            </Button>
          )}
        </div>

        <div className={cn("record-tools", selected.size > 0 && "bg-[var(--accent-soft)]")}>
          <Button variant="outline" size="sm" disabled={busy || !pageIds.length}
            onClick={() => toggleIds(pageIds, pageSelected)}>
            {t(pageSelected ? "records.unselectPage" : "accounts.selectPage")}
          </Button>
          <Button variant="outline" size="sm" disabled={busy || !total || (!!status && !isTerminalTaskStatus(status))}
            onClick={selectAll}>
            {t(selecting ? "accounts.selectingAll" : "records.all")}
          </Button>
          {selected.size > 0 && (
            <Button variant="ghost" size="sm" disabled={busy} onClick={() => setSelected(new Set())}>
              {t("records.clear")}
            </Button>
          )}
          <span className="text-xs text-[var(--text-muted)]">{t("taskHistory.finishedOnly")}</span>
          {selected.size > 0 && <Button variant="outline" size="sm" className="ml-auto text-red-500" disabled={busy}
            onClick={() => deleteRecords([...selected])}>
            <Trash2 className="mr-1.5 h-3.5 w-3.5" />
            {deleting ? t("common.deleting") : t("records.delete", { count: selected.size })}
          </Button>}
        </div>
        {notice && <p role="status" className="px-3 py-2 text-xs text-[var(--text-secondary)]">{notice}</p>}
        {error && (
          <div role="alert" className="border-b border-red-500/20 bg-red-500/10 px-3 py-2 text-sm text-red-400">
            {error}
          </div>
        )}

        <div ref={tableScroll} className="glass-table-wrap">
          <table className="task-table w-full min-w-[900px] text-sm">
            <thead>
              <tr className="border-b border-[var(--border)] text-[var(--text-muted)]">
                <th className="w-10 px-3 py-2 text-left">
                  <input type="checkbox" className="checkbox-accent" aria-label={t("accounts.selectPage")}
                    ref={node => { if (node) node.indeterminate = checked > 0 && !pageSelected; }}
                    checked={pageSelected} disabled={busy || !pageIds.length}
                    onChange={() => toggleIds(pageIds, pageSelected)} />
                </th>
                <th className="px-3 py-2 text-left">{t("taskHistory.taskId")}</th>
                <th className="px-3 py-2 text-left">{t("taskHistory.type")}</th>
                <th className="px-3 py-2 text-left">{t("common.platform")}</th>
                <th className="px-3 py-2 text-left">{t("common.status")}</th>
                <th className="px-3 py-2 text-left">{t("common.progress")}</th>
                <th className="px-3 py-2 text-left">{t("taskHistory.successFailure")}</th>
                <th className="px-3 py-2 text-left">{t("common.date")}</th>
                <th className="px-3 py-2 text-right">{t("common.actions")}</th>
              </tr>
            </thead>
            <tbody>
              {items.map((task) => {
                const percent = progressPercent(task);
                const finished = isTerminalTaskStatus(task.status);
                return (
                  <tr
                    key={task.id}
                    className={cn("border-b border-[var(--border-soft)] hover:bg-[var(--bg-hover)]",
                      selected.has(task.id) && "bg-[var(--accent-soft)]")}
                  >
                    <td className="px-3 py-3 align-middle">
                      <input type="checkbox" className="checkbox-accent" aria-label={task.id}
                        checked={selected.has(task.id)} disabled={busy || !finished}
                        onChange={() => toggleIds([task.id], selected.has(task.id))} />
                    </td>
                    <td className="px-3 py-3 align-middle">
                      <div className="max-w-[220px] truncate font-mono text-xs text-[var(--text-secondary)]">
                        {task.id}
                      </div>
                    </td>
                    <td className="px-3 py-3 align-middle text-[var(--text-secondary)]">
                      {taskTypeLabel(task.type, t)}
                    </td>
                    <td className="px-3 py-3 align-middle text-[var(--text-secondary)]">
                      {task.platform || "-"}
                    </td>
                    <td className="px-3 py-3 align-middle">
                      <Badge variant={TASK_STATUS_VARIANTS[task.status] || "secondary"}>
                        {getTaskStatusText(task.status, language)}
                      </Badge>
                    </td>
                    <td className="px-3 py-3 align-middle">
                      <div className="min-w-32">
                        <div className="flex items-center justify-between gap-2 text-xs text-[var(--text-muted)]">
                          <span>{task.progress_detail?.label || task.progress || "0/0"}</span>
                          <span>{percent}%</span>
                        </div>
                        <div className="progress-track mt-2">
                          <div className="progress-fill" style={{ width: `${percent}%` }} />
                        </div>
                      </div>
                    </td>
                    <td className="px-3 py-3 align-middle text-[var(--text-secondary)]">
                      <span className="mobile-field">{t("taskHistory.successFailure")} </span>{task.success} / {task.error_count}
                    </td>
                    <td className="px-3 py-3 align-middle text-xs text-[var(--text-muted)]">
                      {formatMaybeDate(task.created_at, language)}
                    </td>
                    <td className="px-3 py-3 align-middle">
                      <div className="flex justify-end gap-2">
                        <Button
                          variant="outline"
                          size="sm"
                          disabled={deleting}
                          onClick={() => setSelectedTaskId(task.id)}
                        >
                          <Eye className="mr-1 h-3.5 w-3.5" />
                          {t("taskHistory.viewLogs")}
                        </Button>
                        {finished && (
                          <Button variant="ghost" size="sm" className="text-red-500" disabled={busy}
                            aria-label={`${t("common.delete")} ${task.id}`} title={t("common.delete")}
                            onClick={() => deleteRecords([task.id])}>
                            <Trash2 className="h-3.5 w-3.5" />
                          </Button>
                        )}
                        {isCancellableTaskStatus(task.status) && (
                          <Button
                            variant="outline"
                            size="sm"
                            onClick={() => cancelTask(task.id)}
                            disabled={busy}
                            className="text-amber-500 hover:text-amber-400"
                          >
                            <Square className="mr-1 h-3.5 w-3.5" />
                            {terminatingId === task.id
                              ? t("taskHistory.terminating")
                              : t("taskHistory.terminate")}
                          </Button>
                        )}
                      </div>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>

        {!loading && items.length === 0 && (
          <div className="empty-state-panel m-3">{t("taskHistory.empty")}</div>
        )}
        {loading && items.length === 0 && (
          <div className="empty-state-panel m-3">{t("common.loading")}</div>
        )}

        <div className="flex flex-wrap items-center justify-between gap-3 border-t border-[var(--border)] px-3 py-3 text-xs text-[var(--text-muted)]">
          <span>
            {t("taskHistory.page", { current: currentPage, total: pages })}
          </span>
          <div className="flex flex-wrap items-center justify-end gap-2">
            <Button
              variant="outline"
              size="sm"
              disabled={busy || offset <= 0}
              onClick={() => setOffset(Math.max(0, offset - PAGE_SIZE))}
            >
              {t("taskHistory.prevPage")}
            </Button>
            <form
              className="flex items-center gap-1.5"
              onSubmit={(event) => {
                event.preventDefault();
                if (!busy) jumpToPage();
              }}
            >
              <label htmlFor="task-page-input" className="sr-only">跳转页码</label>
              <input
                id="task-page-input"
                type="number"
                min={1}
                max={pages}
                inputMode="numeric"
                value={pageInput}
                disabled={busy}
                onChange={(event) => setPageInput(event.target.value)}
                onBlur={jumpToPage}
                className="control-surface h-8 w-16 px-2 text-center text-xs tabular-nums"
                aria-label={`页码，共 ${pages} 页`}
              />
              <span className="text-[var(--text-muted)]">/ {pages}</span>
            </form>
            <Button
              variant="outline"
              size="sm"
              disabled={busy || offset + PAGE_SIZE >= total}
              onClick={() => setOffset(offset + PAGE_SIZE)}
            >
              {t("taskHistory.nextPage")}
            </Button>
          </div>
        </div>
      </div>

      {selectedTaskId && (
        <div className="dialog-backdrop" role="dialog" aria-modal="true">
          <div className="dialog-panel dialog-panel-lg">
            <div className="flex items-center justify-between gap-3 border-b border-[var(--border)] px-4 py-3">
              <div>
                <h2 className="text-base font-semibold text-[var(--text-primary)]">
                  {t("taskHistory.logTitle")}
                </h2>
                <p className="mt-0.5 font-mono text-xs text-[var(--text-muted)]">
                  {selectedTaskId}
                </p>
              </div>
              <button
                onClick={() => setSelectedTaskId("")}
                className="rounded-md p-2 text-[var(--text-muted)] transition-colors hover:bg-[var(--bg-hover)] hover:text-[var(--text-primary)]"
                title={t("common.close")}
              >
                <X className="h-4 w-4" />
              </button>
            </div>
            <div className="max-h-[calc(100dvh-150px)] overflow-y-auto p-4">
              <TaskLogPanel
                taskId={selectedTaskId}
                onDone={() => {
                  load();
                }}
              />
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
