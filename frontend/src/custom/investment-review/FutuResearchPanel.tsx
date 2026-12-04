import { useState, type FormEvent, type ReactNode } from 'react'
import { useMutation } from '@tanstack/react-query'
import { ExternalLink } from 'lucide-react'
import { api } from '@/lib/api'
import type { AnalystConsensus, AnalystRating, FutuSection, MorningstarReport, ResearchStatus } from './futuTypes'

const statusLabels: Record<ResearchStatus, string> = {
  available: '已取得', empty: '暂无覆盖数据', unsupported_market: '市场暂不支持',
  sdk_missing: 'SDK 未就绪', opend_unavailable: 'OpenD 未连接', opend_timeout: 'OpenD 查询超时',
  entitlement_missing: '账号权限不足', provider_error: '来源请求失败',
}
const ratings: Record<number, string> = { 1: '卖出', 2: '跑输大市', 3: '持有', 4: '买入', 5: '强烈买入' }
const queryCode = /^(?:\d{6}\.(?:SH|SZ|BJ)|(?:SH|SZ|BJ)\.\d{6}|HK\.\d{5}|US\.[A-Z][A-Z0-9.\-]{0,14})$/

function officialLink(url: string | null | undefined, label: string) {
  if (!url?.startsWith('https://')) return null
  return <a href={url} target="_blank" rel="noreferrer" className="inline-flex items-center gap-1 text-xs text-accent hover:underline">
    {label}<ExternalLink aria-hidden className="h-3 w-3" />
  </a>
}

function number(value: number | null | undefined) {
  return value == null ? '—' : value.toLocaleString('zh-CN', { maximumFractionDigits: 3 })
}

function fieldList(fields: Array<[string, ReactNode]>) {
  return <dl className="mt-2 grid grid-cols-2 gap-x-4 gap-y-2 text-xs sm:grid-cols-3">
    {fields.map(([label, value]) => <div key={label}>
      <dt className="text-muted">{label}</dt><dd className="mt-0.5 text-secondary">{value ?? '—'}</dd>
    </div>)}
  </dl>
}

function SourceCard<T>({ title, value, children }: { title: string; value: FutuSection<T>; children: (data: T) => ReactNode }) {
  return <article className="rounded-btn border border-border bg-base/40 p-3">
    <header className="flex flex-wrap items-baseline justify-between gap-2">
      <h3 className="text-sm font-medium text-foreground">{title}</h3>
      <span className={`text-xs ${value.status === 'available' ? 'text-emerald-400' : 'text-warning'}`}>{statusLabels[value.status] ?? value.status}</span>
    </header>
    {value.provider_time && <p className="mt-1 text-[11px] text-muted">来源更新 {value.provider_time}</p>}
    {value.status === 'available' && value.data != null ? children(value.data) : value.error && <p className="mt-2 text-xs leading-relaxed text-muted">{value.error}</p>}
    <div className="mt-2">{officialLink(value.documentation_url, '接口说明')}</div>
  </article>
}

function Consensus({ data }: { data: AnalystConsensus }) {
  const distribution = ([['强烈买入', data.strong_buy], ['买入', data.buy], ['持有', data.hold], ['跑输大市', data.underperform], ['卖出', data.sell]] as const)
    .filter(([, value]) => value != null)
  return <>
    {fieldList([
      ['近三个月综合评级', data.rating == null ? null : ratings[data.rating]], ['参与分析师', number(data.total)], ['平均目标价', number(data.average)],
      ['最低目标价', number(data.lowest)], ['最高目标价', number(data.highest)],
    ])}
    {distribution.length > 0 && <div className="mt-3 flex flex-wrap gap-x-3 gap-y-1 text-[11px] text-secondary">
      {distribution.map(([label, value]) => <span key={label}>{label} <span className="font-mono">{number(value)}%</span></span>)}
    </div>}
  </>
}

function RatingList({ data }: { data: AnalystRating[] }) {
  return <div className="mt-2 max-h-72 overflow-auto">
    <table className="w-full min-w-[300px] text-left text-xs">
      <thead className="sticky top-0 bg-surface text-muted"><tr><th className="py-1">机构 / 分析师</th><th>评级</th><th>目标价</th><th>日期</th></tr></thead>
      <tbody>{data.map((row, index) => <tr key={index} className="border-t border-border text-secondary">
        <td className="py-1.5">{[row.institution, row.analyst].filter(Boolean).join(' · ') || '—'} {officialLink(row.rating_url, '来源')}</td>
        <td>{row.rating == null ? '—' : ratings[row.rating] ?? '未知'}</td>
        <td>{number(row.target_price)}</td><td>{row.recommendation_date_str || row.update_time_str || '—'}</td>
      </tr>)}</tbody>
    </table>
  </div>
}

function Morningstar({ data }: { data: MorningstarReport }) {
  return <>
    {fieldList([
      ['晨星星级', data.star_rating == null ? null : `${number(data.star_rating)} / 5`], ['估算公允价值', number(data.fair_value)],
      ['护城河', data.economic_moat_label], ['不确定性', data.uncertainty_label], ['财务健康', data.financial_health_label],
      ['资本配置', data.capital_allocation_label],
    ])}
    {data.analyst_report_by_line?.length ? <p className="mt-2 text-xs text-secondary">{data.analyst_report_by_line.join(' · ')}</p> : null}
    {data.star_update_time_str && data.star_update_time_str !== data.analyst_report_update_time_str && <p className="mt-1 text-[11px] text-muted">晨星星级更新 {data.star_update_time_str}</p>}
    <div className="mt-2">{officialLink(data.pdf_url, '打开研报原文')}</div>
  </>
}

export function FutuResearchPanel({ symbol }: { symbol?: string }) {
  const [input, setInput] = useState(symbol ?? '')
  const lookup = useMutation({ mutationFn: api.futuResearch })
  const normalized = input.trim().toUpperCase()
  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (queryCode.test(normalized) && !lookup.isPending) lookup.mutate(normalized)
  }

  return <section className="rounded-card border border-border bg-surface p-4" aria-labelledby="futu-research">
    <div className="flex flex-wrap items-baseline justify-between gap-2">
      <h2 id="futu-research" className="font-semibold text-foreground">富途研究</h2>
      {officialLink('https://openapi.futunn.com/futu-api-doc/quick/opend-base.html', 'OpenD 登录说明')}
    </div>
    <form onSubmit={submit} className="mt-2 flex flex-wrap items-end gap-2">
      <label htmlFor="futu-research-symbol" className="grid gap-1 text-xs text-muted">证券代码
        <input id="futu-research-symbol" value={input} onChange={event => setInput(event.target.value)} placeholder="600000.SH / HK.00700 / US.AAPL"
          maxLength={20} className="w-[255px] max-w-full rounded-btn border border-border bg-base px-2.5 py-1.5 font-mono text-xs text-foreground focus:border-accent focus:outline-none" />
      </label>
      <button type="submit" disabled={!queryCode.test(normalized) || lookup.isPending} className="rounded-btn bg-accent px-3 py-1.5 text-xs font-medium text-white disabled:opacity-50">
        {lookup.isPending ? '查询中…' : '查询富途'}
      </button>
    </form>
    <p className="mt-2 text-xs leading-relaxed text-muted">从本机 OpenD 查询所选证券。分析师目标价和晨星公允价值按原市场币种展示，覆盖与权限以返回结果为准。</p>
    {lookup.isError && <p role="alert" className="mt-2 text-xs text-danger">{lookup.error.message}</p>}
    {lookup.data && <>
      <p className="mt-3 font-mono text-xs text-secondary">{lookup.data.symbol}</p>
      <div className="mt-2 grid gap-2 lg:grid-cols-2">
        <SourceCard title="分析师共识" value={lookup.data.research.analyst_consensus}>{data => <Consensus data={data} />}</SourceCard>
        <SourceCard title="晨星研报" value={lookup.data.research.morningstar_report}>{data => <Morningstar data={data} />}</SourceCard>
      </div>
      <div className="mt-2"><SourceCard title="分析师评级明细" value={lookup.data.research.analyst_ratings}>{data => <RatingList data={data} />}</SourceCard></div>
    </>}
  </section>
}
