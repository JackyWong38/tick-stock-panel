import { useEffect, useMemo, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import {
  AlertCircle, ArrowLeft, CalendarClock, Check, Clock3, Download, FileImage,
  LoaderCircle, RefreshCw, Send, Settings2, Sparkles,
} from 'lucide-react'
import { api, type LongFormReviewSettings, type LongFormReviewState } from '@/lib/api'
import { QK } from '@/lib/queryKeys'
import { cn } from '@/lib/cn'
import { PageHeader } from '@/components/PageHeader'

interface Props {
  onBack: () => void
}

const card = 'rounded-card border border-border bg-surface/85'
const control = 'rounded-btn border border-border bg-base px-2.5 py-2 text-xs text-foreground outline-none focus:border-accent/60'
const button = 'inline-flex items-center justify-center gap-1.5 rounded-btn border border-border bg-elevated px-3 py-2 text-xs text-secondary transition-colors hover:text-foreground disabled:cursor-not-allowed disabled:opacity-50'
const primaryButton = 'inline-flex items-center justify-center gap-1.5 rounded-btn bg-accent px-3.5 py-2 text-xs font-medium text-white transition-colors hover:bg-accent/90 disabled:cursor-not-allowed disabled:opacity-50'

function dateLabel(value?: string) {
  if (!value) return '—'
  return value
}

function statusLabel(status?: string) {
  if (status === 'sent') return '已发送'
  if (status === 'failed') return '发送失败'
  return '未推送'
}

function deliveryTone(status?: string) {
  if (status === 'sent') return 'text-bull'
  if (status === 'failed') return 'text-danger'
  return 'text-muted'
}

function Metric({ label, value, detail, tone }: { label: string; value: string; detail: string; tone?: string }) {
  return (
    <div className="min-w-0 px-3 py-2.5 sm:px-4">
      <dt className="text-[10px] text-white/65">{label}</dt>
      <dd className={cn('mt-1 truncate text-sm font-semibold text-white sm:text-base', tone)}>{value}</dd>
      <dd className="mt-0.5 truncate text-[10px] text-white/55">{detail}</dd>
    </div>
  )
}

export function LongReview({ onBack }: Props) {
  const qc = useQueryClient()
  const [selectedDate, setSelectedDate] = useState('')
  const [asOfDraft, setAsOfDraft] = useState('')
  const [settingsDraft, setSettingsDraft] = useState<LongFormReviewSettings | null>(null)
  const [settingsDirty, setSettingsDirty] = useState(false)
  const [feishuAppId, setFeishuAppId] = useState('')
  const [feishuAppDirty, setFeishuAppDirty] = useState(false)
  const [feishuAppSecret, setFeishuAppSecret] = useState('')
  const [imageFailedFor, setImageFailedFor] = useState<string | null>(null)
  const query = useQuery({
    queryKey: QK.longFormReview,
    queryFn: api.longFormReview,
    staleTime: 5_000,
    refetchInterval: current => {
      const status = current.state.data?.generation.status
      return status === 'running' ? 2_000 : status === 'waiting' ? 10_000 : false
    },
  })
  const state = query.data

  useEffect(() => {
    if (state && !selectedDate && state.reports.length) setSelectedDate(state.reports[0].as_of)
  }, [state, selectedDate])
  useEffect(() => {
    if (state && !settingsDirty) setSettingsDraft(state.settings)
  }, [state?.settings, settingsDirty])
  useEffect(() => {
    if (state && !feishuAppDirty) setFeishuAppId(state.feishu_app.app_id)
  }, [state?.feishu_app.app_id, feishuAppDirty])

  const reports = state?.reports ?? []
  const selected = reports.find(report => report.as_of === selectedDate) ?? reports[0]
  const channelNames = useMemo(() => new Map<string, string>((state?.channels ?? []).map(channel => [channel.id, channel.label] as const)), [state?.channels])
  const selectedDeliveries = selected?.deliveries ?? {}
  const deliveryValues = Object.values(selectedDeliveries)
  const sentCount = deliveryValues.filter(delivery => delivery.status === 'sent').length
  const selectedChannels = settingsDraft?.channels ?? []
  const availableSelectedCount = (state?.channels ?? []).filter(channel => channel.available && selectedChannels.includes(channel.id)).length
  const unavailableSelectedCount = (state?.channels ?? []).filter(channel => !channel.available && selectedChannels.includes(channel.id)).length
  const scheduleText = settingsDraft?.enabled
    ? `交易日 ${String(settingsDraft.hour).padStart(2, '0')}:${String(settingsDraft.minute).padStart(2, '0')}`
    : '已关闭'
  const generationStatus = state?.generation.status
  const generationActive = generationStatus === 'running' || generationStatus === 'waiting'

  const generationMutation = useMutation({
    mutationFn: () => api.generateLongFormReview(asOfDraft || undefined),
    onSuccess: result => {
      if (result.as_of) setSelectedDate(result.as_of)
      setImageFailedFor(null)
      void qc.invalidateQueries({ queryKey: QK.longFormReview })
    },
  })
  const settingsMutation = useMutation({
    mutationFn: (settings: LongFormReviewSettings) => api.updateLongFormReviewSettings(settings),
    onSuccess: updated => {
      setSettingsDraft(updated)
      setSettingsDirty(false)
      qc.setQueryData<LongFormReviewState>(QK.longFormReview, current => current ? { ...current, settings: updated } : current)
    },
  })
  const feishuAppMutation = useMutation({
    mutationFn: ({ app_id, app_secret }: { app_id: string; app_secret: string }) =>
      api.updateLongFormReviewFeishuApp(app_id, app_secret || undefined),
    onSuccess: result => {
      setFeishuAppId(result.feishu_app.app_id)
      setFeishuAppDirty(false)
      setFeishuAppSecret('')
      qc.setQueryData<LongFormReviewState>(QK.longFormReview, current => current ? { ...current, feishu_app: result.feishu_app } : current)
      void qc.invalidateQueries({ queryKey: QK.longFormReview })
    },
  })
  const pushMutation = useMutation({
    mutationFn: (asOf: string) => api.pushLongFormReview(asOf),
    onSuccess: result => {
      setSelectedDate(result.report.as_of)
      qc.setQueryData<LongFormReviewState>(QK.longFormReview, current => current ? {
        ...current,
        reports: current.reports.some(report => report.as_of === result.report.as_of)
          ? current.reports.map(report => report.as_of === result.report.as_of ? result.report : report)
          : [result.report, ...current.reports],
      } : current)
    },
  })

  const mutateSettings = (update: (current: LongFormReviewSettings) => LongFormReviewSettings) => {
    setSettingsDirty(true)
    setSettingsDraft(current => current ? update(current) : current)
  }
  const scheduleTime = settingsDraft
    ? `${String(settingsDraft.hour).padStart(2, '0')}:${String(settingsDraft.minute).padStart(2, '0')}`
    : '15:10'
  const generationBusy = generationMutation.isPending || generationActive
  const generationError = generationMutation.error instanceof Error
    ? generationMutation.error.message
    : state?.generation.status === 'failed' ? state.generation.error : ''
  const actionError = settingsMutation.error instanceof Error
    ? settingsMutation.error.message
    : feishuAppMutation.error instanceof Error ? feishuAppMutation.error.message
      : pushMutation.error instanceof Error ? pushMutation.error.message : ''

  return (
    <>
      <PageHeader
        title="长图复盘"
        titleExtra={<FileImage className="h-4 w-4 text-accent" />}
        subtitle="独立定时生成 · PNG 原图预览 · 手动分发"
        right={<div className="flex items-center gap-1.5">
          <button type="button" className={button} onClick={() => void query.refetch()} disabled={query.isFetching}>
            <RefreshCw className={cn('h-3.5 w-3.5', query.isFetching && 'animate-spin')} />刷新
          </button>
          <button type="button" className={button} onClick={onBack}><ArrowLeft className="h-3.5 w-3.5" />AI 复盘</button>
        </div>}
      />

      <main className="min-h-full bg-[radial-gradient(circle_at_80%_0%,rgba(30,58,138,0.12),transparent_32%),radial-gradient(circle_at_8%_0%,rgba(127,29,29,0.1),transparent_28%)] px-3 py-3 sm:px-5 sm:py-4">
        <div className="mx-auto max-w-[1180px] space-y-3.5">
          <section className="overflow-hidden rounded-card border border-[#3a2a3f] bg-gradient-to-br from-[#751d2a] via-[#4b2438] to-[#101d45] shadow-lg shadow-black/10" aria-label="长图复盘概况">
            <div className="border-b border-white/10 px-4 py-3 sm:px-5">
              <div className="flex flex-wrap items-center gap-x-2 gap-y-1 text-white/60">
                <span className="text-[9px] font-semibold uppercase tracking-[0.24em]">MARKET RECAP / LONG FORM</span>
                {selected?.created_at && <span className="text-[10px]">生成于 {selected.created_at.replace('T', ' ').slice(0, 16)}</span>}
              </div>
              <h2 className="mt-1 text-lg font-semibold tracking-wide text-white sm:text-xl">盘后市场长图复盘</h2>
              <p className="mt-1 text-[11px] leading-5 text-white/65">以服务端生成的 PNG 为准，报告摘要与推送回执随所选交易日切换。</p>
            </div>
            <dl className="grid grid-cols-2 divide-x divide-y divide-white/10 sm:grid-cols-4 sm:divide-y-0">
              <Metric label="复盘日期" value={dateLabel(selected?.as_of ?? state?.generation.as_of)} detail={selected ? '历史报告' : '尚无长图报告'} />
              <Metric label="AI 分析" value={generationStatus === 'waiting' ? '等待中' : generationStatus === 'running' ? '生成中' : selected?.ai_status === 'generated' ? '已生成' : selected ? 'AI 不可用' : '待生成'} detail={generationStatus === 'waiting' ? state?.generation.error || '任务等待中' : selected?.ai_status === 'unavailable' ? '可查看数据版报告' : '报告状态'} tone={generationStatus === 'waiting' || selected?.ai_status === 'unavailable' ? 'text-amber-200' : undefined} />
              <Metric label="渠道回执" value={deliveryValues.length ? `${sentCount}/${deliveryValues.length} 已发送` : '暂无推送'} detail={deliveryValues.length ? '按渠道记录发送结果' : '手动推送后显示结果'} />
              <Metric label="独立定时" value={scheduleText} detail={settingsDraft?.auto_push ? '到时自动推送' : '到时仅生成报告'} />
            </dl>
          </section>

          <section className={`${card} p-3.5 sm:p-4`} aria-label="报告选择与生成">
            <div className="flex flex-col gap-3 sm:flex-row sm:items-end sm:justify-between">
              <div className="min-w-0 flex-1">
                <label htmlFor="long-review-history" className="mb-1.5 block text-[11px] font-medium text-secondary">历史报告</label>
                <select id="long-review-history" className={`${control} w-full sm:max-w-[320px]`} value={selected?.as_of ?? ''} onChange={event => { setSelectedDate(event.target.value); setImageFailedFor(null) }} disabled={!reports.length}>
                  {reports.length ? reports.map(report => <option key={report.as_of} value={report.as_of}>{report.as_of} · {report.ai_status === 'generated' ? 'AI 完整' : '数据版'}</option>) : <option value="">暂无历史报告</option>}
                </select>
              </div>
              <div className="flex flex-wrap items-end gap-2">
                <div>
                  <label htmlFor="long-review-date" className="mb-1.5 block text-[11px] font-medium text-secondary">指定日期（可留空）</label>
                  <input id="long-review-date" type="date" className={control} value={asOfDraft} onChange={event => setAsOfDraft(event.target.value)} />
                </div>
                <button type="button" className={primaryButton} onClick={() => generationMutation.mutate()} disabled={generationBusy || query.isLoading}>
                  {generationStatus === 'waiting' ? <Clock3 className="h-3.5 w-3.5" /> : generationBusy ? <LoaderCircle className="h-3.5 w-3.5 animate-spin" /> : <Sparkles className="h-3.5 w-3.5" />}
                  {generationStatus === 'waiting' ? '等待中…' : generationBusy ? '生成中…' : '手动生成'}
                </button>
                {selected && <button type="button" className={button} onClick={() => pushMutation.mutate(selected.as_of)} disabled={pushMutation.isPending || settingsDirty || availableSelectedCount === 0 || unavailableSelectedCount > 0}>
                  {pushMutation.isPending ? <LoaderCircle className="h-3.5 w-3.5 animate-spin" /> : <Send className="h-3.5 w-3.5" />}手动推送
                </button>}
              </div>
            </div>
            {generationError && <p role="alert" className="mt-3 flex items-start gap-1.5 text-xs text-danger"><AlertCircle className="mt-0.5 h-3.5 w-3.5 shrink-0" />{generationError}</p>}
            {generationStatus === 'waiting' && <p role="status" className="mt-2 flex items-start gap-1.5 text-[11px] text-warning"><Clock3 className="mt-0.5 h-3 w-3 shrink-0" />后台等待中{state?.generation.as_of ? `（${state.generation.as_of}）` : ''}：{state?.generation.error || '等待数据就绪或稍后重试'}，页面每 10 秒刷新任务状态。</p>}
            {generationStatus === 'running' && <p role="status" className="mt-2 flex items-center gap-1.5 text-[11px] text-accent"><LoaderCircle className="h-3 w-3 animate-spin" />后台正在生成，页面每 2 秒刷新任务状态。</p>}
          </section>

          <div className="grid min-w-0 gap-3.5 lg:grid-cols-[minmax(0,1fr)_300px]">
            <section className={`${card} min-w-0 overflow-hidden`} aria-label="长图 PNG 预览">
              <div className="flex items-center justify-between gap-2 border-b border-border/70 px-3.5 py-3 sm:px-4">
                <div className="flex min-w-0 items-center gap-2">
                  <FileImage className="h-4 w-4 shrink-0 text-accent" />
                  <div className="min-w-0"><h3 className="truncate text-xs font-semibold text-foreground">复盘长图 · 原始 PNG</h3><p className="mt-0.5 text-[10px] text-muted">{selected?.as_of ?? '选择一份历史报告查看'}</p></div>
                </div>
                {selected && <a className={button} href={api.longFormReviewImageUrl(selected.as_of)} download={`市场复盘_${selected.as_of}.png`}>
                  <Download className="h-3.5 w-3.5" />下载 PNG
                </a>}
              </div>
              {selected ? imageFailedFor === selected.as_of ? (
                <div className="grid min-h-60 place-items-center px-5 py-12 text-center text-xs text-muted"><div><AlertCircle className="mx-auto mb-2 h-5 w-5 text-warning" />图片暂时无法读取，请刷新报告列表后重试。</div></div>
              ) : (
                <div className="bg-[#0d1220] p-2 sm:p-4">
                  <img
                    key={selected.created_at}
                    src={api.longFormReviewImageUrl(selected.as_of)}
                    alt={`${selected.as_of} 市场复盘长图`}
                    className="mx-auto h-auto w-full max-w-[900px] rounded-sm shadow-xl"
                    onError={() => setImageFailedFor(selected.as_of)}
                  />
                </div>
              ) : (
                <div className="grid min-h-60 place-items-center px-5 py-12 text-center text-xs text-muted">
                  <div><FileImage className="mx-auto mb-2 h-6 w-6 opacity-50" />生成后，服务端 PNG 原图会在这里展示。</div>
                </div>
              )}
            </section>

            <aside className="space-y-3.5">
              <section className={`${card} p-3.5`} aria-label="长图复盘定时设置">
                <div className="flex items-center gap-2"><CalendarClock className="h-4 w-4 text-accent" /><h3 className="text-xs font-semibold text-foreground">独立定时</h3></div>
                <p className="mt-1.5 text-[10px] leading-4 text-muted">与原 AI 复盘的定时和推送设置分开保存。</p>
                {state && !state.scheduler_ready && <p role="status" className="mt-2 rounded-btn border border-warning/25 bg-warning/5 px-2.5 py-2 text-[10px] leading-4 text-warning">后台调度器未就绪，自动生成当前不会运行。可以保存关闭定时；服务恢复后再启用。</p>}
                {settingsDraft ? <>
                  <label className="mt-3 flex cursor-pointer items-center justify-between gap-3 rounded-btn border border-border/70 px-2.5 py-2 text-xs text-secondary">
                    <span className="inline-flex items-center gap-2"><Clock3 className="h-3.5 w-3.5" />交易日自动生成</span>
                    <input type="checkbox" checked={settingsDraft.enabled} disabled={!settingsDraft.enabled && state?.scheduler_ready === false} onChange={event => mutateSettings(current => ({ ...current, enabled: event.target.checked }))} className="accent-accent" />
                  </label>
                  <label className="mt-2 block text-[10px] text-muted">生成时间
                    <input type="time" value={scheduleTime} onChange={event => {
                      const [hour, minute] = event.target.value.split(':').map(Number)
                      if (Number.isFinite(hour) && Number.isFinite(minute)) mutateSettings(current => ({ ...current, hour, minute }))
                    }} className={`${control} mt-1 w-full`} />
                  </label>
                  <label className="mt-2.5 flex cursor-pointer items-center justify-between gap-3 rounded-btn border border-border/70 px-2.5 py-2 text-xs text-secondary">
                    <span className="inline-flex items-center gap-2"><Send className="h-3.5 w-3.5" />定时完成后自动推送</span>
                    <input type="checkbox" checked={settingsDraft.auto_push} disabled={!settingsDraft.auto_push && unavailableSelectedCount > 0} onChange={event => mutateSettings(current => ({ ...current, auto_push: event.target.checked }))} className="accent-accent" />
                  </label>
                  <div className="mt-3 border-t border-border/70 pt-3">
                    <div className="mb-1.5 flex items-center gap-1.5 text-[10px] font-medium text-secondary"><Settings2 className="h-3.5 w-3.5" />自动 / 手动推送渠道</div>
                    <div className="space-y-1.5">
                      {(state?.channels ?? []).map(channel => {
                        const checked = settingsDraft.channels.includes(channel.id)
                        const availabilityHelp = channel.available
                          ? '已配置'
                          : channel.id === 'feishu'
                            ? '未配置：请配置群机器人 Webhook 和下方飞书应用凭据。'
                            : '未配置：请前往「设置 → 监控」配置 Webhook。'
                        return <label key={channel.id} className="flex cursor-pointer items-start justify-between gap-2 rounded-btn border border-border/70 px-2.5 py-2">
                          <span className="min-w-0"><span className="block text-xs text-foreground">{channel.label}<span className="ml-1.5 text-[9px] text-muted">图片</span></span><span className="mt-0.5 block text-[9px] leading-4 text-muted">{channel.description} · {availabilityHelp}</span></span>
                          <input type="checkbox" checked={checked} onChange={event => mutateSettings(current => {
                            const channels = event.target.checked ? [...new Set([...current.channels, channel.id])] : current.channels.filter(id => id !== channel.id)
                            const hasUnavailable = (state?.channels ?? []).some(item => !item.available && channels.includes(item.id))
                            return { ...current, channels, auto_push: hasUnavailable ? false : current.auto_push }
                          })} className="mt-0.5 shrink-0 accent-accent" />
                        </label>
                      })}
                    </div>
                    {!availableSelectedCount && <p className="mt-2 text-[10px] leading-4 text-warning">尚未选择已配置的渠道；配置完成后才可手动推送图片。</p>}
                    {unavailableSelectedCount > 0 && <p className="mt-2 text-[10px] leading-4 text-warning">已选渠道中有 {unavailableSelectedCount} 个尚未配置，手动推送和自动推送暂不可用。</p>}
                  </div>
                  <button type="button" className={`${button} mt-3 w-full`} onClick={() => settingsMutation.mutate(settingsDraft)} disabled={settingsMutation.isPending}>
                    {settingsMutation.isPending ? <LoaderCircle className="h-3.5 w-3.5 animate-spin" /> : <Check className="h-3.5 w-3.5" />}保存定时与渠道
                  </button>
                  {actionError && <p role="alert" className="mt-2 flex items-start gap-1.5 text-[10px] leading-4 text-danger"><AlertCircle className="mt-0.5 h-3 w-3 shrink-0" />{actionError}</p>}
                  <details className="mt-3 rounded-btn border border-border/70">
                    <summary className="cursor-pointer px-2.5 py-2 text-[11px] font-medium text-secondary">飞书图片上传 · {state?.feishu_app.secret_configured ? '已配置' : '未配置'}</summary>
                    <div className="space-y-2 border-t border-border/70 px-2.5 py-2.5">
                      <p className="text-[9px] leading-4 text-muted">请使用与群机器人相同租户的飞书自建应用，并授予 <code className="text-secondary">im:resource</code> 权限。群机器人 Webhook 仍在「设置 → 监控」配置。</p>
                      <label className="block text-[10px] text-muted">App ID
                        <input type="text" autoComplete="off" value={feishuAppId} onChange={event => { setFeishuAppDirty(true); setFeishuAppId(event.target.value) }} className={`${control} mt-1 w-full`} placeholder="飞书自建应用 App ID" />
                      </label>
                      <label className="block text-[10px] text-muted">App Secret
                        <input type="password" autoComplete="new-password" value={feishuAppSecret} onChange={event => setFeishuAppSecret(event.target.value)} className={`${control} mt-1 w-full`} placeholder={state?.feishu_app.secret_configured ? '已配置；留空则保留现有密钥' : '输入飞书自建应用 App Secret'} />
                      </label>
                      <button type="button" className={`${button} w-full`} onClick={() => feishuAppMutation.mutate({ app_id: feishuAppId, app_secret: feishuAppSecret })} disabled={feishuAppMutation.isPending}>
                        {feishuAppMutation.isPending ? <LoaderCircle className="h-3.5 w-3.5 animate-spin" /> : <Check className="h-3.5 w-3.5" />}保存飞书应用配置
                      </button>
                    </div>
                  </details>
                </> : <p className="mt-3 text-xs text-muted">{query.isLoading ? '正在读取设置…' : '设置暂不可用，请刷新重试。'}</p>}
              </section>

              <section className={`${card} p-3.5`} aria-label="推送结果">
                <div className="flex items-center gap-2"><Send className="h-4 w-4 text-accent" /><h3 className="text-xs font-semibold text-foreground">本期推送结果</h3></div>
                {selected ? Object.keys(selectedDeliveries).length ? <ul className="mt-2.5 space-y-2">
                  {Object.entries(selectedDeliveries).map(([id, delivery]) => <li key={id} className="rounded-btn border border-border/70 px-2.5 py-2">
                    <div className="flex items-center justify-between gap-2"><span className="text-xs text-foreground">{channelNames.get(id) ?? id}</span><span className={cn('text-[10px]', deliveryTone(delivery.status))}>{statusLabel(delivery.status)}</span></div>
                    {delivery.message && <p className="mt-1 break-words text-[10px] leading-4 text-muted">{delivery.message}</p>}
                  </li>)}
                </ul> : <p className="mt-2.5 text-[10px] leading-4 text-muted">这份报告还没有推送记录。选择可用渠道后可手动推送。</p> : <p className="mt-2.5 text-[10px] leading-4 text-muted">选择历史报告后查看逐渠道发送状态。</p>}
                {pushMutation.error instanceof Error && <p role="alert" className="mt-2 text-[10px] text-danger">{pushMutation.error.message}</p>}
              </section>
            </aside>
          </div>

          {selected?.summary && <section className={`${card} p-3.5 sm:p-4`} aria-label="报告摘要">
            <div className="flex items-center gap-2"><Sparkles className="h-4 w-4 text-accent" /><h3 className="text-xs font-semibold text-foreground">报告摘要</h3></div>
            <p className="mt-2 whitespace-pre-wrap break-words text-xs leading-6 text-secondary">{selected.summary}</p>
          </section>}
          {query.isError && <p role="alert" className="rounded-btn border border-danger/30 bg-danger/5 px-3 py-2 text-xs text-danger">读取长图复盘失败。可点击刷新重试。</p>}
        </div>
      </main>
    </>
  )
}
