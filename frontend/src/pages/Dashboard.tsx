import { useEffect, useState } from 'react'
import { getPlatforms } from '@/lib/app-data'
import { apiFetch } from '@/lib/utils'
import { translateAccountStatus } from '@/lib/i18n'
import { useI18n } from '@/lib/i18n-context'
import { Card, CardHeader, CardTitle, CardContent } from '@/components/ui/card'
import { Badge, type BadgeProps } from '@/components/ui/badge'
import { Users, CheckCircle, Clock, XCircle, RefreshCw } from 'lucide-react'
import { Button } from '@/components/ui/button'

const PALETTE = ['var(--accent-strong)', '#21b89d', '#5797f6', '#e4a446', '#d975a9']

type Counts = Record<string, number>
type Stats = {
  total: number
  by_platform: Counts
  by_plan_state: Counts
  by_display_status: Counts
  by_lifecycle_status: Counts
  by_validity_status: Counts
}
type DesktopState = {
  available?: boolean
  display_name: string
  app_name?: string
  ready?: boolean
  running?: boolean
  configured?: boolean
  installed?: boolean
}

const STATUS_VARIANT: Record<string, BadgeProps['variant']> = {
  registered: 'default',
  trial: 'success',
  subscribed: 'success',
  expired: 'warning',
  invalid: 'danger',
  deactivated: 'danger',
  free: 'secondary',
  eligible: 'secondary',
  unknown: 'secondary',
  valid: 'success',
  unchecked: 'secondary',
}

export default function Dashboard() {
  const { t, language } = useI18n()
  const [stats, setStats] = useState<Stats | null>(null)
  const [desktopStates, setDesktopStates] = useState<Record<string, DesktopState>>({})
  const [loading, setLoading] = useState(false)
  const [failed, setFailed] = useState(false)
  const desktopEntries = Object.entries(desktopStates).filter(([, state]) =>
    state.available !== false && (state.installed || state.configured || state.running || state.ready)
  )

  const load = async () => {
    setLoading(true)
    setFailed(false)
    try {
      const [data, platforms] = await Promise.all([
        apiFetch('/accounts/stats'),
        getPlatforms().catch(() => []),
      ])
      setStats(data)
      const entries = await Promise.all(
        (platforms || [])
          .filter(item => ['cursor', 'kiro', 'chatgpt'].includes(item.name))
          .map(async item => {
            const state = await apiFetch(`/platforms/${item.name}/desktop-state`).catch(() => ({ available: false }))
            return [item.name, { ...state, platform: item.name, display_name: item.display_name }] as const
          }),
      )
      setDesktopStates(Object.fromEntries(entries))
    } catch {
      setFailed(true)
    } finally {
      setLoading(false)
    }
  }

  useEffect(() => { load() }, [])

  const statCards = [
    { label: t('dashboard.totalAccounts'), value: stats?.total ?? '-', icon: Users, color: 'text-[var(--text-accent)]' },
    { label: t('dashboard.trial'), value: stats?.by_plan_state?.trial ?? 0, icon: Clock, color: 'text-amber-400' },
    { label: t('dashboard.subscribed'), value: stats?.by_plan_state?.subscribed ?? 0, icon: CheckCircle, color: 'text-emerald-400' },
    {
      label: t('dashboard.invalid'),
      value: (stats?.by_display_status?.expired ?? 0)
        + (stats?.by_display_status?.invalid ?? 0)
        + (stats?.by_display_status?.deactivated ?? 0),
      icon: XCircle,
      color: 'text-red-400',
    },
  ]
  const platformEntries = Object.entries(stats?.by_platform || {}).sort((a, b) => b[1] - a[1])
  const totalCount = Math.max(Number(stats?.total || 0), 0)

  const platformTotal = platformEntries.reduce((sum, [, count]) => sum + count, 0)
  const slices: string[] = []
  let offset = 0
  if (platformTotal > 0) {
    for (const [index, [, count]] of platformEntries.entries()) {
      const end = offset + count * 100 / platformTotal
      slices.push(`${PALETTE[index % PALETTE.length]} ${offset}% ${end}%`)
      offset = end
    }
  }

  const renderStatusGroup = (title: string, values?: Counts) => (
    <div>
      <h3 className="mb-1 text-[13px] font-medium text-[var(--text-muted)]">{title}</h3>
      {values && Object.keys(values).length ? Object.entries(values).map(([status, count]) => (
        <div key={status} className="flex items-center justify-between border-b border-[var(--border-soft)] py-3 last:border-0">
          <Badge variant={STATUS_VARIANT[status] || 'secondary'}>{translateAccountStatus(status, language)}</Badge>
          <span className="text-sm font-semibold tabular-nums">{count.toLocaleString(language)}</span>
        </div>
      )) : <p className="py-2 text-sm text-[var(--text-muted)]">{t('dashboard.noData')}</p>}
    </div>
  )

  return (
    <div className="space-y-5">
      <div className="flex items-center justify-between">
        <h1 className="font-semibold">{t('nav.dashboard')}</h1>
        <Button variant="outline" size="sm" onClick={load} disabled={loading}>
          <RefreshCw className={`mr-2 h-4 w-4 ${loading ? 'animate-spin' : ''}`} />
          {t('common.refresh')}
        </Button>
      </div>
      {failed && <p role="alert" className="text-sm text-red-500">{t('dashboard.error')}</p>}
      <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
        {statCards.map(({ label, value, icon: Icon, color }) => (
          <Card key={label} className="sm:p-5">
            <div className="flex items-center justify-between gap-1">
              <p className="text-[13px] font-medium text-[var(--text-secondary)]">{label}</p>
              <span className={`rounded-lg bg-current/10 p-2 ${color}`}><Icon size={17} /></span>
            </div>
            <p className="mt-1 text-3xl font-semibold tracking-tight tabular-nums">
              {stats ? Number(value).toLocaleString(language) : '—'}
            </p>
          </Card>
        ))}
      </div>
      {!stats && !failed && <div role="status" className="empty-state-panel">{t('dashboard.loadingStats')}</div>}
      {stats && <>
        <Card className="sm:p-6">
          <CardHeader><CardTitle>{t('dashboard.platformDistribution')}</CardTitle></CardHeader>
          {platformTotal > 0 ? (
            <CardContent className="grid items-center gap-6 py-3 sm:grid-cols-[40%_1fr]">
              <div aria-hidden className="mx-auto grid size-44 place-items-center rounded-full"
                style={{ background: `conic-gradient(${slices.join(',')})` }}>
                <div className="grid size-34 place-content-center rounded-full bg-[var(--bg-card)] text-center">
                  <strong className="text-2xl">{totalCount.toLocaleString(language)}</strong>
                  <span className="text-xs text-[var(--text-muted)]">{t('dashboard.totalAccounts')}</span>
                </div>
              </div>
              <div className="sm:pr-6">
                {platformEntries.map(([platform, count], index) => (
                  <div key={platform} className="flex items-center gap-3 border-b border-[var(--border-soft)] py-3 text-sm tabular-nums last:border-0">
                    <span className="size-2.5 rounded-full" style={{ background: PALETTE[index % PALETTE.length] }} />
                    <span className="min-w-0 flex-1 truncate font-medium">{platform === 'chatgpt' ? 'ChatGPT' : platform}</span>
                    <strong>{count.toLocaleString(language)}</strong>
                    <span className="w-16 text-right text-[var(--text-muted)]">{(count / platformTotal).toLocaleString(language, { style: 'percent', maximumFractionDigits: 1 })}</span>
                  </div>
                ))}
              </div>
            </CardContent>
          ) : <div className="empty-state-panel">{t('dashboard.noPlatformData')}</div>}
        </Card>
        <Card className="sm:p-6">
          <CardHeader><CardTitle>{t('dashboard.statusDistribution')}</CardTitle></CardHeader>
          <CardContent className="grid gap-5 lg:grid-cols-3 lg:gap-10">
            {renderStatusGroup(t('dashboard.plan'), stats.by_plan_state)}
            {renderStatusGroup(t('dashboard.lifecycle'), stats.by_lifecycle_status)}
            {renderStatusGroup(t('dashboard.validity'), stats.by_validity_status)}
          </CardContent>
        </Card>
      </>}
      {desktopEntries.length > 0 && (
        <Card className="sm:p-6">
          <CardHeader><CardTitle>{t('dashboard.desktopStatus')}</CardTitle></CardHeader>
          {desktopEntries.map(([platform, state]) => (
            <div key={platform} className="flex flex-wrap items-center gap-2 py-2">
              <span className="mr-auto text-sm font-medium">{state.app_name || state.display_name || platform}</span>
              <Badge variant={state.configured ? 'success' : 'secondary'}>{t(state.configured ? 'dashboard.configured' : 'dashboard.notConfigured')}</Badge>
              <Badge variant={state.running ? 'success' : 'secondary'}>{t(state.running ? 'dashboard.opened' : 'dashboard.notOpened')}</Badge>
              <Badge variant={state.ready ? 'success' : 'secondary'}>{t(state.ready ? 'common.ready' : 'common.standby')}</Badge>
            </div>
          ))}
        </Card>
      )}
    </div>
  )
}
