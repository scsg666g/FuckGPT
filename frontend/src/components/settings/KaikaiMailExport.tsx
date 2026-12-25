import { useEffect, useState, type FormEvent } from 'react'
import * as Dialog from '@radix-ui/react-dialog'
import { Download, RefreshCw, X } from 'lucide-react'
import { Button } from '@/components/ui/button'
import { apiDownload, apiFetch, triggerBrowserDownload } from '@/lib/utils'

type AccountType = 'child' | 'mother'
type Inventory = Record<AccountType, number>
type ExportResult = { id: string; status: string; actual_count: number; charged_cents: number }
type Attempt = { request_id: string; account_type: AccountType; count: number; split_alias?: boolean; result?: ExportResult }

const accountTypes = [
  { value: 'child', label: '子号' },
  { value: 'mother', label: '母号' },
] as const
const path = '/kaikaimail/exports'
const storageKey = 'kaikaimail.manual-export'
const statuses: Record<string, string> = {
  queued: '排队中', running: '提取中', writing: '生成文件中',
  completed: '提取完成', failed: '提取失败', reversed: '已冲正',
}

function isPending(status: string) {
  return ['queued', 'running', 'writing'].includes(status)
}

function newRequestId() {
  const bytes = new Uint8Array(16)
  try {
    crypto.getRandomValues(bytes)
  } catch {
    throw new Error('无法生成订单编号，请刷新页面后重试。')
  }
  return Array.from(bytes, byte => byte.toString(16).padStart(2, '0')).join('')
}

function errorMessage(error: unknown) {
  if (!(error instanceof Error)) return '操作失败'
  try {
    const { detail } = JSON.parse(error.message)
    return typeof detail === 'string' ? detail : '请求参数有误'
  } catch {
    return error.message
  }
}

function restoreAttempt(): Attempt | null {
  try {
    return JSON.parse(sessionStorage.getItem(storageKey) || 'null')
  } catch {
    return null
  }
}

function AccountTypePicker({ selected, onChange, disabled }: {
  selected: AccountType
  onChange: (value: AccountType) => void
  disabled: boolean
}) {
  const [inventory, setInventory] = useState<Inventory | null>(null)
  const [error, setError] = useState('')
  const [refresh, setRefresh] = useState(0)
  const loading = !inventory && !error

  useEffect(() => {
    const controller = new AbortController()
    apiFetch('/kaikaimail/inventory', { signal: controller.signal, cache: 'no-store' })
      .then(counts => {
        if (!controller.signal.aborted) setInventory(counts)
      })
      .catch(err => {
        if (!controller.signal.aborted) setError(errorMessage(err))
      })
    return () => controller.abort()
  }, [refresh])

  function refreshInventory() {
    setInventory(null)
    setError('')
    setRefresh(value => value + 1)
  }

  return (
    <fieldset className="min-w-0 text-sm">
      <legend className="w-full">
        <span className="flex flex-wrap items-center justify-between gap-2">
          邮箱类型
          <button type="button" className="table-action-btn" disabled={loading} onClick={refreshInventory}>
            <RefreshCw className={`mr-1 h-3 w-3 ${loading ? 'animate-spin' : ''}`} />
            刷新库存
          </button>
        </span>
      </legend>
      <div className="mt-1.5 grid grid-cols-2 gap-2" aria-live="polite">
        {accountTypes.map(({ value, label }) => (
          <label key={value} className={`flex flex-wrap items-center gap-x-2 gap-y-1 rounded-lg border px-3 py-2 has-disabled:opacity-60 ${selected === value
            ? 'border-[var(--accent-edge)] bg-[var(--accent-soft)]'
            : 'border-[var(--border)]'}`}>
            <input
              type="radio"
              name="kaikaimail-account-type"
              disabled={disabled}
              value={value}
              checked={selected === value}
              onChange={() => onChange(value)}
              className="accent-[var(--accent)]"
            />
            {label}
            <span className="text-xs tabular-nums text-[var(--text-secondary)] sm:ml-5">
              {inventory ? `可用 ${inventory[value].toLocaleString('zh-CN')} 个` : error ? '暂不可用' : '查询中…'}
            </span>
          </label>
        ))}
      </div>
      {error && <p role="alert" className="mt-1.5 text-xs text-red-500">库存查询失败，{error}</p>}
    </fieldset>
  )
}

export default function KaikaiMailExport({ configured, poolFile }: { configured: boolean; poolFile: string }) {
  const [open, setOpen] = useState(false)
  const [attempt, setAttempt] = useState(restoreAttempt)
  const [accountType, setAccountType] = useState<AccountType>(attempt?.account_type ?? 'child')
  const [count, setCount] = useState(String(attempt?.count ?? 1))
  const [splitAlias, setSplitAlias] = useState(attempt?.split_alias ?? false)
  const [working, setWorking] = useState(false)
  const [error, setError] = useState('')
  const [poolSave, setPoolSave] = useState<{ message: string; failed: boolean } | null>(null)
  const [saveRetry, setSaveRetry] = useState(0)
  const result = attempt?.result
  const pendingExportId = result && isPending(result.status) ? result.id : ''
  const completedExportId = result?.status === 'completed' ? result.id : ''
  const splitRequested = attempt?.split_alias ?? false

  useEffect(() => {
    try {
      if (attempt) sessionStorage.setItem(storageKey, JSON.stringify(attempt))
      else sessionStorage.removeItem(storageKey)
    } catch {
      // Keep the current order available even if browser storage is disabled.
    }
  }, [attempt])

  useEffect(() => {
    if (!pendingExportId) return
    const controller = new AbortController()
    let timer: number
    async function poll() {
      try {
        const update: ExportResult = await apiFetch(path + '/' + pendingExportId, { signal: controller.signal })
        if (controller.signal.aborted) return
        setAttempt(current => current && { ...current, result: update })
        setError('')
        if (!isPending(update.status)) return
      } catch (err) {
        if (controller.signal.aborted) return
        setError(errorMessage(err))
      }
      timer = window.setTimeout(poll, 2000)
    }
    timer = window.setTimeout(poll, 2000)
    return () => {
      controller.abort()
      window.clearTimeout(timer)
    }
  }, [pendingExportId])

  useEffect(() => {
    if (!completedExportId || !poolFile) return
    setPoolSave(null)
    const controller = new AbortController()
    apiFetch(path + '/' + completedExportId + '/save', {
      method: 'POST',
      signal: controller.signal,
      body: JSON.stringify({ split_alias: splitRequested }),
    })
      .then(({ added, aliases_added }) => {
        if (!controller.signal.aborted) {
          const aliases = aliases_added > 0 ? `，含 ${aliases_added} 个别名` : ''
          setPoolSave({
            message: added > 0 ? `已追加 ${added} 个邮箱到邮箱池${aliases}` : '本批邮箱已在池中',
            failed: false,
          })
        }
      })
      .catch(err => {
        if (!controller.signal.aborted) setPoolSave({ message: errorMessage(err), failed: true })
      })
    return () => controller.abort()
  }, [completedExportId, poolFile, saveRetry, splitRequested])

  async function submit(event: FormEvent) {
    event.preventDefault()
    if (working || !configured || result) return
    const quantity = Number(count)
    if (!Number.isInteger(quantity) || quantity < 1 || quantity > 20000) return
    setWorking(true)
    setError('')
    try {
      const order = attempt ?? {
        request_id: newRequestId(),
        account_type: accountType,
        count: quantity,
        split_alias: Boolean(poolFile) && splitAlias,
      }
      setAttempt(order)
      const update = await apiFetch(path, { method: 'POST', body: JSON.stringify(order) })
      setAttempt({ ...order, result: update })
    } catch (err) {
      setError(errorMessage(err))
    } finally {
      setWorking(false)
    }
  }

  async function download() {
    if (!result || working) return
    setWorking(true)
    setError('')
    try {
      const { blob, filename } = await apiDownload(path + '/' + result.id + '/download')
      triggerBrowserDownload(blob, filename)
    } catch (err) {
      setError(errorMessage(err))
    } finally {
      setWorking(false)
    }
  }

  return (
    <Dialog.Root open={open} onOpenChange={value => { if (!working) setOpen(value) }}>
      <Dialog.Trigger type="button" className="table-action-btn" disabled={!configured} title={configured ? undefined : '请先保存 API 地址和密钥'}>
        <Download className="mr-1 h-3 w-3" /> 手动获取
      </Dialog.Trigger>
      <Dialog.Portal>
        <Dialog.Overlay className="dialog-backdrop">
          <Dialog.Content asChild>
            <form onSubmit={submit} className="dialog-panel dialog-panel-sm flex flex-col">
              <div className="flex items-center justify-between border-b border-[var(--border)] px-5 py-4">
                <Dialog.Title className="text-base font-semibold">手动获取 KaikaiMail 邮箱</Dialog.Title>
                <Dialog.Close aria-label="关闭" type="button" disabled={working} className="text-[var(--text-muted)]"><X className="h-4 w-4" /></Dialog.Close>
              </div>
              <div className="space-y-4 overflow-y-auto px-5 py-4">
                <Dialog.Description className="text-sm text-[var(--text-muted)]">子号每个 1 积分，母号每个 2 积分。</Dialog.Description>
                <AccountTypePicker key={completedExportId} selected={accountType} onChange={setAccountType} disabled={Boolean(attempt)} />
                <label className="block text-sm">
                  提取数量
                  <input className="control-surface mt-1.5" type="number" required min="1" max="20000" step="1" value={count}
                    disabled={Boolean(attempt)} onChange={event => setCount(event.target.value)} />
                </label>
                <div>
                  <label className="flex items-center gap-2 text-sm has-disabled:opacity-60">
                    <input
                      type="checkbox"
                      className="accent-[var(--accent)]"
                      checked={attempt ? splitRequested : splitAlias && Boolean(poolFile)}
                      disabled={Boolean(attempt) || !poolFile}
                      onChange={event => setSplitAlias(event.target.checked)}
                    />
                    邮箱分裂
                  </label>
                  <p className="mt-1 text-xs text-[var(--text-muted)]">
                    {!poolFile
                      ? '请先在编辑中设置邮箱池文件路径。'
                      : '每个子号或母号生成一个 +6 位随机字符的别名，并追加到邮箱池。'}
                  </p>
                </div>
                {result && (
                  <p role="status" className="text-sm">
                    {statuses[result.status] || result.status}
                    {result.status === 'completed' && `，共 ${result.actual_count} 个邮箱，已扣 ${result.charged_cents / 100} 积分`}
                  </p>
                )}
                {completedExportId && poolFile && (
                  <p role={poolSave?.failed ? 'alert' : 'status'} className={poolSave?.failed ? 'text-sm text-red-500' : 'text-sm text-[var(--text-muted)]'}>
                    {poolSave?.message || '正在保存到邮箱池…'}
                  </p>
                )}
                {error && <p role="alert" className="text-sm text-red-500">{error}</p>}
              </div>
              <div className="flex gap-2 border-t border-[var(--border)] px-5 py-3">
                {!result && <Button type="submit" disabled={working}>{working ? '提交中…' : attempt ? '重试提交' : '开始提取'}</Button>}
                {result?.status === 'completed' && <Button type="button" disabled={working} onClick={download}>下载 TXT</Button>}
                {completedExportId && poolFile && poolSave?.failed && (
                  <Button type="button" variant="outline" onClick={() => setSaveRetry(value => value + 1)}>重试保存</Button>
                )}
                {attempt && !pendingExportId && !working && (
                  <Button type="button" variant="outline" disabled={Boolean(completedExportId && poolFile && !poolSave)} onClick={() => { setAttempt(null); setPoolSave(null); setError('') }}>
                    {result ? '新建提取' : '重新填写'}
                  </Button>
                )}
                <Dialog.Close asChild><Button type="button" variant="outline" disabled={working}>关闭</Button></Dialog.Close>
              </div>
            </form>
          </Dialog.Content>
        </Dialog.Overlay>
      </Dialog.Portal>
    </Dialog.Root>
  )
}
