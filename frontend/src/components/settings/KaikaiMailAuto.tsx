import { useEffect, useRef, useState } from 'react'
import * as Dialog from '@radix-ui/react-dialog'
import { Activity, Clock3, Download, Mail, Mails, Maximize2, Minimize2, Play, RefreshCw, Square, Wallet, X, Zap } from 'lucide-react'
import { Button } from '@/components/ui/button'
import { Toggle } from '@/components/ui/Toggle'
import { apiDownload, apiFetch, parseIntegerInRange, triggerBrowserDownload } from '@/lib/utils'
import { errorMessage } from './kaikaiMail'

const types = [
  { key: 'child', label: '子号', icon: Mail },
  { key: 'mother', label: '母号', icon: Mails },
] as const
const statuses = {
  idle: '未启动', running: '运行中', waiting: '等待网络恢复', stopping: '正在停止', stopped: '已停止', completed: '已完成', error: '异常停止',
}
type Kind = typeof types[number]['key']
type Overview = Record<'balance_cents' | 'available_points_cents' | 'held_points_cents' | 'child' | 'mother' | 'child_cost_cents' | 'mother_cost_cents', number>
type Rule = { batch: number; limit: number; cost_cents: number }
type Plan = { interval: number; split_alias: boolean } & Record<Kind, Rule>
type Run = {
  status: keyof typeof statuses
  plan: Plan | null
  counts: Record<Kind, number>
  stock_checks: number
  last_checked_at: string | null
  out_of_stock: Kind[]
  charged_cents: number
  logs: { time: string; level: string; message: string; export_id?: string }[]
}
type Props = { configured: boolean; poolFile: string }
const storageKey = 'kaikaimail.auto.preferences.v1'
const defaults = {
  refresh: true, seconds: '30', interval: '10', splitAlias: false,
  child: { enabled: true, batch: '1', limit: '1' },
  mother: { enabled: false, batch: '1', limit: '1' },
}
type Preferences = typeof defaults

function readPreferences(): Preferences {
  try {
    const saved = JSON.parse(localStorage.getItem(storageKey) || 'null')
    if (saved && typeof saved.refresh === 'boolean' &&
      typeof saved.seconds === 'string' && typeof saved.interval === 'string' &&
      types.every(({ key }) => typeof saved[key]?.enabled === 'boolean' &&
        typeof saved[key].batch === 'string' && typeof saved[key].limit === 'string')) {
      return { ...saved, splitAlias: saved.splitAlias === true }
    }
  } catch { /* Browser storage may be unavailable. */ }
  return defaults
}

const points = (cents: number) => (cents / 100).toLocaleString('zh-CN', { maximumFractionDigits: 2 })
const seconds = (value: string) => parseIntegerInRange(value, 1, 86400)
const active = (run: Run | null) => run?.status === 'running' || run?.status === 'waiting' || run?.status === 'stopping'

function makePlan(prefs: Preferences, overview: Overview, poolFile: string): Plan | null {
  const interval = seconds(prefs.interval)
  if (!interval || (!prefs.child.enabled && !prefs.mother.enabled)) return null
  const rules = {} as Record<Kind, Rule>
  for (const { key } of types) {
    const rule = prefs[key]
    const batch = rule.enabled ? parseIntegerInRange(rule.batch, 1, 20000) : 1
    const limit = rule.enabled ? parseIntegerInRange(rule.limit, 1, Number.MAX_SAFE_INTEGER) : 0
    if (!batch || limit === null) return null
    rules[key] = { batch, limit, cost_cents: overview[`${key}_cost_cents`] }
  }
  return { interval, split_alias: Boolean(poolFile) && prefs.splitAlias, ...rules }
}

function useOverview(refreshSeconds: number, charged: number) {
  const [data, setData] = useState<Overview | null>(null)
  const [updated, setUpdated] = useState('')
  const [error, setError] = useState('')
  const [loading, setLoading] = useState(true)
  const [version, setVersion] = useState(0)
  useEffect(() => {
    const controller = new AbortController()
    let timer: number
    async function load() {
      setLoading(true)
      try {
        const result = await apiFetch('/kaikaimail/overview', { cache: 'no-store', signal: controller.signal })
        if (controller.signal.aborted) return
        setData(result)
        setError('')
        setUpdated(new Date().toLocaleTimeString('zh-CN', { hour12: false }))
      } catch (err) {
        if (!controller.signal.aborted) setError(errorMessage(err))
      } finally {
        if (!controller.signal.aborted) {
          setLoading(false)
          if (refreshSeconds) timer = window.setTimeout(load, refreshSeconds * 1000)
        }
      }
    }
    timer = window.setTimeout(load, 150)
    return () => { controller.abort(); window.clearTimeout(timer) }
  }, [refreshSeconds, version, charged])
  return { data, updated, error, loading, refresh: () => setVersion(n => n + 1) }
}

function SecondsInput({ label, value, disabled, onChange }: {
  label: string; value: string; disabled?: boolean; onChange: (value: string) => void
}) {
  return (
    <label className="flex items-center gap-2 text-xs text-[var(--text-secondary)]">
      {label}
      <input type="number" min={1} max={86400} step={1} value={value} disabled={disabled}
        className="control-surface control-surface-compact w-20 tabular-nums disabled:opacity-60"
        onChange={event => onChange(event.target.value)} />
      秒
    </label>
  )
}

function OverviewCards({ data }: { data: Overview | null }) {
  return (
    <div className="grid grid-cols-2 gap-3 md:grid-cols-3">
      <div className="col-span-2 rounded-xl border border-[var(--accent-edge)] bg-[var(--accent-soft)] px-4 py-3 md:col-span-1">
        <div className="flex items-center gap-2 text-sm text-[var(--text-accent)]"><Wallet size={16} />可用积分</div>
        <div className="my-1 text-3xl font-semibold tabular-nums">{data ? points(data.available_points_cents) : '—'}</div>
        <div className="text-xs text-[var(--text-secondary)]">总积分 {data ? points(data.balance_cents) : '—'} · 预占 {data ? points(data.held_points_cents) : '—'}</div>
      </div>
      {types.map(({ key, label, icon: Icon }) => (
        <div key={key} className="rounded-xl border border-[var(--border)] px-4 py-3">
          <div className="flex items-center gap-2 text-sm text-[var(--text-secondary)]"><Icon size={16} />{label}库存</div>
          <div className="my-1 text-3xl font-semibold tabular-nums">{data ? data[key].toLocaleString('zh-CN') : '—'}</div>
          <div className="text-xs text-[var(--text-muted)]">{data ? points(data[`${key}_cost_cents`]) : '—'} 积分 / 个</div>
        </div>
      ))}
    </div>
  )
}

function RunLogs({ run, expanded, toggle }: { run: Run | null; expanded: boolean; toggle: () => void }) {
  const [error, setError] = useState('')
  async function download(id: string) {
    setError('')
    try {
      const { blob, filename } = await apiDownload('/kaikaimail/exports/' + id + '/download')
      triggerBrowserDownload(blob, filename)
    } catch (err) { setError(errorMessage(err)) }
  }
  return (
    <section className="flex min-h-40 flex-1 flex-col gap-2">
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
        <h3 className="flex items-center gap-2 font-semibold"><Activity size={16} />运行日志</h3>
        <span className="text-xs tabular-nums text-[var(--text-muted)]">
          {run?.last_checked_at && active(run)
            ? `后台已检查库存 ${run.stock_checks} 次 · 最近检查 ${new Date(run.last_checked_at).toLocaleTimeString('zh-CN', { hour12: false })}`
            : '最近 200 条 · 最新在前'}
        </span>
        <span className="ml-auto text-xs tabular-nums">本轮已用 {points(run?.charged_cents ?? 0)} 积分</span>
        <button type="button" className="table-action-btn gap-1.5" aria-expanded={expanded} onClick={toggle}>
          {expanded ? <Minimize2 size={12} /> : <Maximize2 size={12} />}
          {expanded ? '返回配置' : '展开日志'}
        </button>
      </div>
      {error && <p role="alert" className="text-xs text-red-500">{error}</p>}
      <div className="flex-1 overflow-y-auto rounded-xl border border-[var(--border)] bg-[var(--bg-base)] px-4 py-2 text-xs">
        {run?.logs.length ? run.logs.map(log => (
          <div key={log.time + log.message} className="flex items-baseline gap-3 border-b border-[var(--border-soft)] py-2 last:border-none">
            <time className="shrink-0 tabular-nums text-[var(--text-muted)]">{new Date(log.time).toLocaleTimeString('zh-CN', { hour12: false })}</time>
            <span className={log.level === 'error' ? 'text-red-500' : log.level === 'warning' ? 'text-amber-600 dark:text-amber-400' : log.level === 'success' ? 'font-medium text-[var(--text-accent)]' : ''}>{log.message}</span>
            {log.export_id && <button type="button" className="ml-auto flex shrink-0 items-center gap-1 text-[var(--text-accent)] hover:underline"
              onClick={() => download(log.export_id!)}><Download size={13} />下载 TXT</button>}
          </div>
        )) : (
          <div className="flex h-full flex-col items-center justify-center gap-2 text-[var(--text-muted)]">
            <Activity size={24} />
            <span>开始后，这里会记录库存检查、每批结果和积分扣费。</span>
          </div>
        )}
      </div>
    </section>
  )
}

function AutoPanel({ poolFile, run, busy, error, submit }: {
  poolFile: string; run: Run | null; busy: boolean; error: string; submit: (plan?: Plan) => void
}) {
  const [prefs, setPrefs] = useState(readPreferences)
  const [expanded, setExpanded] = useState(false)
  const [storageError, setStorageError] = useState(false)
  const refreshSeconds = seconds(prefs.seconds)
  const overview = useOverview(prefs.refresh && refreshSeconds ? refreshSeconds : 0, run?.charged_cents ?? 0)
  const running = active(run)
  const locked = busy || running
  const current = running ? run?.plan : null
  const plan = overview.data && makePlan(prefs, overview.data, poolFile)
  const estimate = plan && types.reduce((sum, { key }) => sum + plan[key].limit * plan[key].cost_cents, 0)
  const invalid = !prefs.child.enabled && !prefs.mother.enabled ? '请开启子号或母号。'
    : !seconds(prefs.interval) || (prefs.refresh && !refreshSeconds) ? '间隔须为 1 到 86400 秒的整数。'
    : overview.data && !plan ? '每批填写 1 到 20000 的整数，本轮上限填写正整数。' : ''
  const warning = error || overview.error || (!running && invalid) || (storageError && '无法保存到当前浏览器。')

  function update(next: Partial<Preferences>) {
    const value = { ...prefs, ...next }
    setPrefs(value)
    try {
      localStorage.setItem(storageKey, JSON.stringify(value))
      setStorageError(false)
    } catch { setStorageError(true) }
  }

  return (
    <Dialog.Content className="dialog-panel kaikai-panel flex h-[94dvh] max-w-[1160px] flex-col text-sm">
      <header className="flex shrink-0 items-center gap-3 border-b border-[var(--border)] px-5 py-4 sm:px-6">
        <div className="rounded-lg bg-[var(--accent-soft)] p-2 text-[var(--text-accent)]"><Zap size={19} /></div>
        <Dialog.Title className="text-base font-semibold sm:text-lg">KaikaiMail 自动获取</Dialog.Title>
        <span role="status" className={`rounded-full px-2.5 py-1 text-xs ${running ? 'bg-[var(--accent-soft)] text-[var(--text-accent)]' : 'bg-[var(--chip-bg)] text-[var(--text-secondary)]'}`}>
          {run ? statuses[run.status] : '连接中'}
        </span>
        <Dialog.Close className="ml-auto rounded-md p-1.5 text-[var(--text-muted)] hover:bg-[var(--bg-hover)]" aria-label="关闭"><X size={18} /></Dialog.Close>
      </header>
      <div className="flex min-h-0 flex-1 flex-col gap-5 overflow-y-auto px-4 py-4 sm:px-6">
        <section className={expanded ? 'hidden' : 'shrink-0 space-y-3'}>
          <div className="flex flex-wrap items-center gap-x-3 gap-y-2">
            <h3 className="font-semibold">平台概览</h3>
            <span className="text-xs tabular-nums text-[var(--text-muted)]">
              {overview.updated && `更新于 ${overview.updated} `}
              {overview.loading ? '查询中…' : overview.error ? (overview.data ? '刷新失败，显示上次数据' : '未更新') : ''}
            </span>
            <div className="ml-auto flex flex-wrap items-center gap-2">
              <Toggle label="自动刷新" checked={prefs.refresh} onChange={refresh => update({ refresh })} />
              <SecondsInput label="自动刷新" value={prefs.seconds} disabled={!prefs.refresh} onChange={seconds => update({ seconds })} />
              <Button variant="outline" size="sm" disabled={overview.loading} onClick={overview.refresh}>
                <RefreshCw className={`mr-1.5 h-3.5 w-3.5 ${overview.loading ? 'animate-spin' : ''}`} />立即刷新
              </Button>
            </div>
          </div>
          <OverviewCards data={overview.data} />
        </section>

        <section className={expanded ? 'hidden' : 'shrink-0 space-y-3'}>
          <div className="flex flex-wrap items-center gap-x-5 gap-y-2">
            <h3 className="font-semibold">自动获取配置</h3>
            <div className="flex items-center gap-2">
              <Toggle label="邮箱分裂" checked={current ? current.split_alias : Boolean(poolFile) && prefs.splitAlias}
                disabled={locked || !poolFile} onChange={splitAlias => update({ splitAlias })} />
              <span className="text-sm font-medium">邮箱分裂</span>
              <span className="text-xs text-[var(--text-muted)]">
                {poolFile ? '每个子号或母号额外生成 1 个别名，不计入上限。' : '请先在编辑中设置邮箱池文件路径。'}
              </span>
            </div>
            <div className="ml-auto flex items-center gap-2">
              <Clock3 size={14} className="text-[var(--text-muted)]" />
              <SecondsInput label="每轮请求间隔" value={current ? String(current.interval) : prefs.interval} disabled={locked} onChange={interval => update({ interval })} />
            </div>
          </div>
          <div className="grid gap-3 md:grid-cols-2">
            {types.map(({ key, label }) => {
              const item = prefs[key]
              const enabled = current ? current[key].limit > 0 : item.enabled
              const count = run?.counts[key] ?? 0
              const limit = run?.plan?.[key].limit ?? 0
              const reached = limit > 0 && count >= limit
              const awaitingStock = run?.status === 'running' && run.out_of_stock?.includes(key)
              return (
                <div key={key} className="rounded-xl border border-[var(--border)] p-4">
                  <div className="mb-3 flex flex-wrap items-center gap-2">
                    <Toggle label={`自动获取${label}`} checked={enabled} disabled={locked} onChange={enabled => update({ [key]: { ...item, enabled } })} />
                    <span className="font-medium">{label}</span>
                    {running && enabled && (reached || awaitingStock) && (
                      <span className={`rounded-md px-2 py-0.5 text-xs ${reached
                        ? 'bg-emerald-500/10 text-emerald-700 dark:text-emerald-400'
                        : 'bg-[var(--accent-soft)] text-[var(--text-accent)]'}`}>
                        {reached ? '已达上限' : '等待补货'}
                      </span>
                    )}
                    <span className="ml-auto text-xs tabular-nums text-[var(--text-muted)]">
                      {running || !run?.plan ? '本轮已获取' : '上轮已获取'} {count}{limit ? ` / ${limit}` : ''} 个
                    </span>
                  </div>
                  <div className="grid grid-cols-2 gap-4">
                    {(['batch', 'limit'] as const).map(field => {
                      const title = field === 'batch' ? '每批获取（个）' : '本轮上限（个）'
                      return (
                        <label key={field} className="text-xs text-[var(--text-secondary)]">{title}
                          <input type="number" min={1} max={field === 'batch' ? 20000 : undefined} step={1}
                            aria-label={label + title} className="control-surface mt-1.5 disabled:opacity-60"
                            value={current ? current[key][field] : item[field]} disabled={!enabled || locked}
                            onChange={event => update({ [key]: { ...item, [field]: event.target.value } })} />
                        </label>
                      )
                    })}
                  </div>
                </div>
              )
            })}
          </div>
          <Dialog.Description className="text-xs leading-relaxed text-[var(--text-muted)]">
            子号和母号分别计数，达上限后只停该类型。缺货时持续检查，补货后自动继续。{poolFile ? '获取后自动写入已配置的邮箱池。' : '未配置邮箱池，请在 2 天内从日志或平台提取记录下载文件。'}
          </Dialog.Description>
        </section>
        <RunLogs run={run} expanded={expanded} toggle={() => setExpanded(value => !value)} />
      </div>
      <footer className="shrink-0 space-y-2 border-t border-[var(--border)] px-4 py-3 sm:px-6">
        {warning && <p role="alert" className="text-xs text-red-500">{warning}</p>}
        <div className="flex flex-wrap items-center gap-3">
          <div className="min-w-0 flex-1 text-xs text-[var(--text-secondary)]">
            {running ? run?.status === 'stopping' ? '等待已提交的订单结算，不再下新单。'
              : run?.status === 'waiting' ? '已暂停下单，连接恢复并核对库存后将自动继续。可随时停止。'
              : '关闭面板后仍在后台运行。停止后不再提交新订单。' : (
              <>
                <div className="mb-1">预计最多消耗 <strong className="text-sm text-[var(--text-accent)]">{estimate != null ? points(estimate) : '—'}</strong> 积分
                  {estimate != null && overview.data && estimate > overview.data.available_points_cents && ' · 积分不足时提前停止'}
                </div>
                配置保存在当前浏览器，点击开始后将自动扣费。
              </>
            )}
          </div>
          <Dialog.Close asChild><Button variant="outline">{running ? '收起' : '关闭'}</Button></Dialog.Close>
          {running ? (
            <Button variant="destructive" disabled={busy || run?.status === 'stopping'} onClick={() => submit()}>
              <Square className="mr-2 h-4 w-4" />停止获取
            </Button>
          ) : expanded ? (
            <Button onClick={() => setExpanded(false)}>查看配置</Button>
          ) : (
            <Button disabled={!plan || !run || busy || !!invalid || !!overview.error} onClick={() => plan && submit(plan)}>
              <Play className="mr-2 h-4 w-4" />开始自动获取
            </Button>
          )}
        </div>
      </footer>
    </Dialog.Content>
  )
}

export default function KaikaiMailAuto({ configured, poolFile }: Props) {
  const [open, setOpen] = useState(false)
  const [run, setRun] = useState<Run | null>(null)
  const [busy, setBusy] = useState(false)
  const [statusError, setStatusError] = useState('')
  const [actionError, setActionError] = useState('')
  const request = useRef(0)
  const running = active(run)
  useEffect(() => {
    if (!configured || busy) return
    const controller = new AbortController()
    let timer: number
    const version = request.current
    async function sync() {
      try {
        const next: Run = await apiFetch('/kaikaimail/auto', { signal: controller.signal, cache: 'no-store' })
        if (controller.signal.aborted || version !== request.current) return
        setRun(next)
        setStatusError('')
        if (!open && !active(next)) return
      } catch (err) {
        if (controller.signal.aborted || version !== request.current) return
        setStatusError(errorMessage(err))
        if (!open) return
      }
      timer = window.setTimeout(sync, open ? 2000 : 10000)
    }
    void sync()
    return () => { controller.abort(); window.clearTimeout(timer) }
  }, [configured, open, busy])

  async function submit(plan?: Plan) {
    request.current++
    setActionError('')
    setBusy(true)
    try {
      const next = await apiFetch('/kaikaimail/auto/' + (plan ? 'start' : 'stop'), {
        method: 'POST', body: plan ? JSON.stringify(plan) : undefined,
      })
      setRun(next)
    } catch (err) { setActionError(errorMessage(err)) }
    finally { setBusy(false) }
  }

  return (
    <Dialog.Root open={open} onOpenChange={value => { setOpen(value); setActionError('') }}>
      <Dialog.Trigger type="button" className="table-action-btn" disabled={!configured && !running} title={configured ? '自动获取 KaikaiMail 邮箱' : '请先保存 API 地址和密钥'}>
        <Zap className="mr-1 h-3 w-3" />{running && run ? `自动 · ${statuses[run.status]}` : '自动'}
      </Dialog.Trigger>
      <Dialog.Portal>
        <Dialog.Overlay className="dialog-backdrop">
          <AutoPanel poolFile={poolFile} run={run} busy={busy} error={statusError || actionError} submit={submit} />
        </Dialog.Overlay>
      </Dialog.Portal>
    </Dialog.Root>
  )
}
