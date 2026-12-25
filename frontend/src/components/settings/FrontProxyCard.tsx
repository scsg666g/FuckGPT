import { useEffect, useState } from 'react'
import { Save } from 'lucide-react'
import { Button } from '@/components/ui/button'
import { apiFetch } from '@/lib/utils'
import { getConfig, invalidateConfigCache } from '@/lib/app-data'

export default function FrontProxyCard() {
  const [value, setValue] = useState('')
  const [loaded, setLoaded] = useState(false)
  const [saving, setSaving] = useState(false)
  const [message, setMessage] = useState('')
  const [error, setError] = useState('')

  useEffect(() => {
    getConfig({ force: true })
      .then((cfg) => {
        setValue(String(cfg.front_proxy_url || ''))
        setLoaded(true)
      })
      .catch(() => {
        setError('无法读取前置代理配置，请刷新页面重试')
        setLoaded(true)
      })
  }, [])

  const save = async () => {
    setSaving(true)
    setMessage('')
    setError('')
    try {
      const trimmed = value.trim()
      await apiFetch('/config', {
        method: 'PUT',
        body: JSON.stringify({ data: { front_proxy_url: trimmed } }),
      })
      invalidateConfigCache()
      setValue(trimmed)
      setMessage(trimmed ? '前置代理配置已保存' : '前置代理已关闭')
    } catch (err) {
      let text = err instanceof Error ? err.message : '保存失败'
      try {
        const detail = JSON.parse(text).detail
        text = typeof detail === 'string' ? detail : '请检查前置代理地址格式'
      } catch {
        /* plain text error */
      }
      setError(text)
    } finally {
      setSaving(false)
    }
  }

  return (
    <section aria-label="前置代理" className="rounded-lg border border-[var(--border)] bg-[var(--bg-card)] px-4 py-3">
      <div className="flex flex-col gap-3 sm:flex-row sm:items-end">
        <div className="min-w-0 flex-1">
          <h3 className="text-sm font-medium text-[var(--text-primary)]">前置代理</h3>
          <p className="mt-0.5 text-xs leading-5 text-[var(--text-muted)]">
            填写后：代理服务商 API 请求经此前置代理发出；注册浏览器/协议流量按“前置代理 → 上游代理”链式转发。留空关闭，支持 http / https / socks5。
          </p>
          <input
            className="control-surface mt-2 w-full font-mono text-xs"
            aria-label="前置代理地址"
            placeholder="http://127.0.0.1:7890 或 socks5://user:pass@host:1080"
            value={value}
            spellCheck={false}
            onChange={(event) => {
              setValue(event.target.value)
              setMessage('')
              setError('')
            }}
          />
        </div>
        <Button type="button" onClick={save} disabled={!loaded || saving}>
          <Save className="mr-2 h-4 w-4" />
          {saving ? '保存中...' : '保存'}
        </Button>
      </div>
      {message && <p role="status" className="mt-2 text-xs text-[var(--text-muted)]">{message}</p>}
      {error && <p role="alert" className="mt-2 text-xs text-red-500">{error}</p>}
    </section>
  )
}
