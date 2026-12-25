import { useEffect, useState } from 'react'
import { ExternalLink, Eye, EyeOff, FlaskConical, Pencil, Save, X } from 'lucide-react'
import { Button } from '@/components/ui/button'
import { Toggle } from '@/components/ui/Toggle'
import { apiFetch } from '@/lib/utils'

type Connection = { address: string; timeout: number; has_key: boolean; enabled: boolean }

export default function Changpt2apiCard() {
  const [connection, setConnection] = useState<Connection | null>(null)
  const [editing, setEditing] = useState(false)
  const [address, setAddress] = useState('')
  const [timeout, setTimeoutValue] = useState('30')
  const [key, setKey] = useState('')
  const [visible, setVisible] = useState(false)
  const [busy, setBusy] = useState(false)
  const [message, setMessage] = useState('')

  useEffect(() => {
    apiFetch('/changpt2api').then(setConnection).catch(() => setMessage('无法读取服务配置，请刷新页面重试'))
  }, [])

  function edit() {
    if (!connection) return
    setAddress(connection.address)
    setTimeoutValue(String(connection.timeout))
    setKey('')
    setVisible(false)
    setMessage('')
    setEditing(true)
  }

  function close() {
    setEditing(false)
    setKey('')
    setMessage('')
  }

  async function run(action: 'save' | 'test' | 'toggle') {
    if (!connection || busy) return
    setBusy(true)
    setMessage('')
    try {
      const form = { address, timeout: Number(timeout), admin_key: key.trim() || null }
      if (editing && (!Number.isInteger(form.timeout) || form.timeout < 1 || form.timeout > 120)) {
        setMessage('请求超时需填写 1 至 120 的整数')
        return
      }
      if (action === 'test') {
        const result = await apiFetch('/changpt2api/test', {
          method: 'POST', body: JSON.stringify(editing ? form : null),
        })
        setMessage(result.message)
      } else if (action === 'toggle') {
        setConnection(await apiFetch('/changpt2api/enabled', {
          method: 'PUT', body: JSON.stringify({ enabled: !connection.enabled }),
        }))
      } else {
        setConnection(await apiFetch('/changpt2api', { method: 'PUT', body: JSON.stringify(form) }))
        close()
        setMessage('配置已保存')
      }
    } catch (error) {
      let text = error instanceof Error ? error.message : '请求失败'
      try { const detail = JSON.parse(text).detail; text = typeof detail === 'string' ? detail : '请检查配置字段' } catch { /* plain text error */ }
      setMessage(text)
    } finally {
      setBusy(false)
    }
  }

  return <section aria-label="changpt2api">
    <div className="flex flex-col items-stretch gap-3 rounded-lg border border-[var(--border)] bg-[var(--bg-card)] px-4 py-3 sm:flex-row sm:items-center">
      <div className="min-w-0 flex-1">
        <h3 className="text-sm font-medium text-[var(--text-primary)]">changpt2api</h3>
        <p className="mt-0.5 text-xs text-[var(--text-muted)]">管理后台{connection && ' · ' + connection.address}</p>
      </div>
      <div className="flex flex-wrap items-center justify-end gap-1.5 sm:gap-2">
        <button className="table-action-btn" disabled={!connection || busy} onClick={edit}><Pencil className="mr-1 h-3 w-3" />编辑</button>
        <button className="table-action-btn" disabled={!connection?.has_key || busy} onClick={() => run('test')}><FlaskConical className="mr-1 h-3 w-3" />测试</button>
        {connection?.enabled
          ? <a className="table-action-btn" href={connection.address} target="_blank" rel="noopener noreferrer"><ExternalLink className="mr-1 h-3 w-3" />打开后台</a>
          : <button className="table-action-btn opacity-40" disabled><ExternalLink className="mr-1 h-3 w-3" />打开后台</button>}
        <Toggle checked={!!connection?.enabled} disabled={!connection || busy} onChange={() => run('toggle')} label="启用 changpt2api 管理连接" />
      </div>
    </div>
    {!editing && message && <p role="status" className="mt-2 text-xs">{message}</p>}
    {editing && <div className="dialog-backdrop" onClick={() => !busy && close()} onKeyDown={e => e.key === 'Escape' && !busy && close()}>
      <form role="dialog" aria-modal="true" aria-label="changpt2api 配置" className="dialog-panel dialog-panel-sm flex flex-col"
        onClick={e => e.stopPropagation()} onSubmit={e => { e.preventDefault(); void run('save') }}>
        <div className="flex items-center justify-between border-b border-[var(--border)] px-5 py-4">
          <div><h2 className="text-base font-semibold">changpt2api</h2><p className="mt-0.5 text-xs text-[var(--text-muted)]">配置管理服务连接</p></div>
          <button type="button" disabled={busy} onClick={close} aria-label="关闭"><X className="h-4 w-4" /></button>
        </div>
        <div className="flex-1 space-y-4 overflow-y-auto px-5 py-4">
          <label className="block text-sm">服务地址<input autoFocus required type="url" className="control-surface mt-1.5" value={address} onChange={e => setAddress(e.target.value)} /></label>
          <div><label className="text-sm" htmlFor="changpt-key">管理 API 密钥</label>
            <div className="relative mt-1.5"><input id="changpt-key" type={visible ? 'text' : 'password'} autoComplete="new-password" className="control-surface pr-9"
              placeholder={connection?.has_key && address === connection.address ? '已配置，留空保留当前密钥' : '输入此服务的管理员密钥'} value={key} onChange={e => setKey(e.target.value)} />
              <button className="absolute right-2.5 top-1/2 -translate-y-1/2" type="button" aria-label={visible ? '隐藏密钥' : '显示密钥'} onClick={() => setVisible(!visible)}>
                {visible ? <EyeOff className="h-3.5 w-3.5" /> : <Eye className="h-3.5 w-3.5" />}
              </button></div>
          </div>
          <label className="block text-sm">请求超时（秒）<input className="control-surface mt-1.5" type="number" required min="1" max="120" value={timeout} onChange={e => setTimeoutValue(e.target.value)} /></label>
          {message && <p role="status" className="text-xs">{message}</p>}
        </div>
        <div className="flex gap-2 border-t border-[var(--border)] px-5 py-3">
          <Button type="submit" disabled={busy} className="flex-1"><Save className="mr-1 h-3.5 w-3.5" />保存</Button>
          <Button type="button" disabled={busy} variant="outline" className="flex-1" onClick={() => run('test')}><FlaskConical className="mr-1 h-3.5 w-3.5" />测试连接</Button>
          <Button type="button" disabled={busy} variant="outline" onClick={close}>取消</Button>
        </div>
      </form>
    </div>}
  </section>
}
