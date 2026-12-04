import { useEffect, useMemo, useState, type FormEvent, type ReactNode } from 'react'
import { BookOpenCheck, Download, FilePlus2, History, ListChecks, Pencil, Save, ShieldAlert } from 'lucide-react'
import type { LucideIcon } from 'lucide-react'
import { PageHeader } from '@/components/PageHeader'
import { cn } from '@/lib/cn'

const STORAGE_KEY = 'tsp.trading-system.v1'

type Guide = {
  trader: string
  horizon: string
  coreEdge: string
  entry: string
  onlyDo: string
  skip: string
  unexpected: string
  exits: string
  addReduce: string
  position: string
  regime: string
  maxPositionPct: string
  riskBudgetPct: string
  strongExposurePct: string
  rangeExposurePct: string
  weakExposurePct: string
  reduceAfterLosses: string
  fixedStopPct: string
  trailingStartPct: string
  trailingDrawdownPct: string
}

const DEFAULT_GUIDE: Guide = {
  trader: '个人交易者；先记录可重复执行的行为，再用样本验证规则。',
  horizon: '1–8 周波段为主；1–5 日短线为辅，短线资金占比低于波段仓。开仓前标记所用模式、计划持有区间和失效条件；分别统计波段与短线样本。',
  coreEdge: '核心模式：主线或相对强势板块中的趋势回踩买入。情绪周期只辅助判断节奏和整体风险，不单独作为买入理由。',
  entry: '过滤：收盘价在 MA60 上方、MA20 向上，所在板块相对市场更强。\n观察：回踩 MA20 或前平台时量能收缩，关键位没有有效跌破。\n确认：重新站回关键位或突破回踩高点后按计划分批；跳空、高位加速时不追。入场前写明失效位。',
  onlyDo: '初始观察范围：板块有持续性，个股趋势清楚且流动性足够，回调至事先标出的支撑。记录缩量、企稳和入场确认各自采用的标准。',
  skip: '回避连续大涨后的追高、缺乏可核实原因的突然拉升、无法验证的消息驱动，以及明显弱于市场的标的。写下自己的例外条件。',
  unexpected: '开仓前分别记录跳空越过入场区、未企稳和跌破失效位时的预案。复盘比较实际处理与预案，并记录需要修订的规则。',
  exits: '固定止损示例：入场价下方 8%（可编辑，需用自己的样本验证）；触发后优先执行。\n趋势退出：收盘有效跌破 MA20、关键低点或板块相对强度转弱时减仓/退出。\n浮盈后按高点回撤规则跟踪；固定止损、趋势失效和移动止损冲突时，先执行更早触发的退出条件，不因主观预期放宽止损。',
  addReduce: '加仓只在原入场逻辑仍成立且出现新的确认信号时分批进行；不对亏损仓摊平。\n分段减仓条件：达到预设目标区、趋势/相对强度转弱、市场环境降级，或价格触发移动退出线。',
  position: '按风险预算计算可承受的止损金额。止损距离比例 = (计划入场价 − 止损价) ÷ 计划入场价。用风险预算金额除以止损距离比例，再和单股市值上限取较低值。复盘时另外记录跳空、滑点、相关持仓和流动性。',
  regime: '环境分类草案：基准指数在 MA20 和 MA60 上且 MA20 上行，记为强势候选；收盘在 MA60 下且 MA20 下行，记为弱势候选；其余记为震荡或待观察。同步记录上涨家数占比、主线板块强弱和情绪阶段（冰点、修复、升温、退潮），用于核对分类和开仓节奏。先核对总仓位，再核对单笔风险。连续亏损触发降仓或暂停后，记录恢复执行的条件。',
  maxPositionPct: '25',
  riskBudgetPct: '2',
  strongExposurePct: '70',
  rangeExposurePct: '50',
  weakExposurePct: '25',
  reduceAfterLosses: '3',
  fixedStopPct: '8',
  trailingStartPct: '10',
  trailingDrawdownPct: '6',
}

type RecordKind = '交易记录' | '周复盘' | '体系改进'
const EMPTY_SAMPLE = { group: '', entryStyle: '', market: '', stockType: '', heldDays: '', netReturnPct: '' }
type Sample = typeof EMPTY_SAMPLE
type RecordDraft = {
  kind: RecordKind
  date: string
  title: string
  profitSource: string
  lossSource: string
  compliance: string
  stableMode: string
  risks: string
  nextChange: string
  sample: Sample
}
type ReviewRecord = RecordDraft & { id: string; updatedAt: string }
type PersistedState = { version: 1; guide: Guide; records: ReviewRecord[] }

const EMPTY_DRAFT = (): RecordDraft => ({
  kind: '周复盘', date: localDate(), title: '', profitSource: '', lossSource: '',
  compliance: '', stableMode: '', risks: '', nextChange: '',
  sample: { ...EMPTY_SAMPLE },
})

function localDate() {
  const date = new Date()
  const local = new Date(date.getTime() - date.getTimezoneOffset() * 60_000)
  return local.toISOString().slice(0, 10)
}

function isObject(value: unknown): value is Record<string, unknown> {
  return !!value && typeof value === 'object' && !Array.isArray(value)
}

function loadState(): PersistedState {
  try {
    const parsed: unknown = JSON.parse(window.localStorage.getItem(STORAGE_KEY) ?? 'null')
    if (!isObject(parsed) || parsed.version !== 1 || !isObject(parsed.guide)) {
      return { version: 1, guide: DEFAULT_GUIDE, records: [] }
    }
    const guide = { ...DEFAULT_GUIDE }
    for (const key of Object.keys(DEFAULT_GUIDE) as (keyof Guide)[]) {
      if (typeof parsed.guide[key] === 'string') guide[key] = parsed.guide[key] as string
    }
    const records = Array.isArray(parsed.records) ? parsed.records.filter(isObject).flatMap(item => {
      const required = ['id', 'date', 'title', 'profitSource', 'lossSource', 'compliance', 'stableMode', 'risks', 'nextChange', 'updatedAt'] as const
      if (!required.every(key => typeof item[key] === 'string')) return []
      if (!['交易记录', '周复盘', '体系改进'].includes(String(item.kind))) return []
      const sample = { ...EMPTY_SAMPLE }
      const savedSample = item.sample
      if (isObject(savedSample)) {
        for (const key of Object.keys(sample) as (keyof Sample)[]) {
          if (typeof savedSample[key] === 'string') sample[key] = savedSample[key] as string
        }
      }
      return [{ ...item, sample } as unknown as ReviewRecord]
    }) : []
    return { version: 1, guide, records }
  } catch {
    return { version: 1, guide: DEFAULT_GUIDE, records: [] }
  }
}

function makeId() {
  return typeof crypto !== 'undefined' && 'randomUUID' in crypto
    ? crypto.randomUUID()
    : `${Date.now()}-${Math.random().toString(36).slice(2)}`
}

function exportState(state: PersistedState) {
  const blob = new Blob([JSON.stringify(state, null, 2)], { type: 'application/json;charset=utf-8' })
  const url = URL.createObjectURL(blob)
  const anchor = document.createElement('a')
  anchor.href = url
  anchor.download = `交易体系-${localDate()}.json`
  anchor.click()
  URL.revokeObjectURL(url)
}

function Section({ icon: Icon, title, children, className }: { icon: LucideIcon; title: string; children: ReactNode; className?: string }) {
  return (
    <section className={cn('rounded-lg border border-border bg-surface p-4 sm:p-5', className)}>
      <h2 className="mb-4 flex items-center gap-2 text-sm font-semibold text-foreground"><Icon aria-hidden className="h-4 w-4 text-accent" />{title}</h2>
      {children}
    </section>
  )
}

function TextField({ label, value, onChange, hint, rows = 4 }: {
  label: string; value: string; onChange: (value: string) => void; hint?: string; rows?: number
}) {
  return (
    <label className="block min-w-0 space-y-1.5 text-xs">
      <span className="font-medium text-secondary">{label}</span>
      <textarea
        aria-label={label}
        rows={rows}
        value={value}
        onChange={event => onChange(event.target.value)}
        className="w-full resize-y rounded-md border border-border bg-base px-3 py-2 text-xs leading-5 text-foreground outline-none transition focus:border-accent/60 focus:ring-2 focus:ring-accent/20"
      />
      {hint && <span className="block text-[10px] leading-4 text-muted">{hint}</span>}
    </label>
  )
}

function ExampleField({ label, value, onChange, suffix = '%' }: { label: string; value: string; onChange: (value: string) => void; suffix?: string }) {
  return (
    <label className="block space-y-1 text-[11px] text-secondary">
      <span>{label}</span>
      <span className="flex items-center gap-1.5">
        <input aria-label={label} type="number" min="0" step="0.5" value={value} onChange={event => onChange(event.target.value)}
          className="h-8 w-full rounded-md border border-border bg-base px-2 font-mono text-xs text-foreground outline-none focus:border-accent/60 focus:ring-2 focus:ring-accent/20" />
        <span className="shrink-0 text-muted">{suffix}</span>
      </span>
    </label>
  )
}

const RECORD_FIELDS: { key: keyof Omit<RecordDraft, 'kind' | 'date' | 'sample'>; label: string }[] = [
  { key: 'title', label: '标题 / 标的 / 策略' },
  { key: 'profitSource', label: '盈利来源或机会来源' },
  { key: 'lossSource', label: '亏损来源或错失原因' },
  { key: 'compliance', label: '规则执行情况（按计划 / 偏离及原因）' },
  { key: 'stableMode', label: '当前较稳定的模式 / 证据' },
  { key: 'risks', label: '风险与待核实问题' },
  { key: 'nextChange', label: '下一项改进（一次只改一项）' },
]

const SAMPLE_FIELDS: { key: keyof Sample; label: string; placeholder: string }[] = [
  { key: 'group', label: '样本组', placeholder: '例如 波段回踩A组' },
  { key: 'entryStyle', label: '买入形态', placeholder: '例如 缩量回踩' },
  { key: 'market', label: '市场环境', placeholder: '例如 震荡' },
  { key: 'stockType', label: '标的类型', placeholder: '例如 趋势股' },
  { key: 'heldDays', label: '实际持有天数', placeholder: '自行统一交易日或自然日口径' },
  { key: 'netReturnPct', label: '平仓净收益率 (%)', placeholder: '扣除费用后填写，例如 -2.5' },
]

function sampleStats(records: ReviewRecord[], group: string) {
  // Read from oldest to newest. For the same date preserve original entry order across edits.
  const trades = [...records].reverse().filter(record => record.kind === '交易记录' && record.sample.group.trim() === group
    && record.sample.netReturnPct.trim() && Number.isFinite(Number(record.sample.netReturnPct)))
    .sort((a, b) => a.date.localeCompare(b.date))
  const returns = trades.map(record => Number(record.sample.netReturnPct))
  const wins = returns.filter(value => value > 0)
  const losses = returns.filter(value => value < 0)
  const mean = (values: number[]) => values.reduce((total, value) => total + value, 0) / values.length
  let streak = 0
  let longest = 0
  for (const value of returns) {
    streak = value < 0 ? streak + 1 : 0
    longest = Math.max(longest, streak)
  }
  return { count: returns.length, mean: mean(returns), longest, ratio: wins.length && losses.length ? -mean(wins) / mean(losses) : null }
}

export function TradingSystemPage() {
  const [state, setState] = useState<PersistedState>(loadState)
  const [saveStatus, setSaveStatus] = useState('自动保存到当前浏览器')
  const [draft, setDraft] = useState<RecordDraft>(EMPTY_DRAFT)
  const [editingId, setEditingId] = useState<string | null>(null)
  const [sampleGroup, setSampleGroup] = useState('')

  useEffect(() => {
    try {
      window.localStorage.setItem(STORAGE_KEY, JSON.stringify(state))
      setSaveStatus('已保存到当前浏览器')
    } catch {
      setSaveStatus('浏览器存储不可用；请导出备份')
    }
  }, [state])

  const records = useMemo(() => [...state.records].sort((a, b) => b.date.localeCompare(a.date) || b.updatedAt.localeCompare(a.updatedAt)), [state.records])
  const sampleGroups = [...new Set(state.records.filter(record => record.kind === '交易记录').map(record => record.sample.group.trim()).filter(Boolean))].sort()
  const activeSampleGroup = sampleGroups.includes(sampleGroup) ? sampleGroup : sampleGroups[0]
  const statistics = activeSampleGroup ? sampleStats(state.records, activeSampleGroup) : null
  const updateGuide = (key: keyof Guide, value: string) => {
    setState(current => ({ ...current, guide: { ...current.guide, [key]: value } }))
  }
  const updateDraft = (key: keyof Omit<RecordDraft, 'sample'>, value: string) => {
    setDraft(current => ({ ...current, [key]: value } as RecordDraft))
  }
  const saveRecord = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault()
    const updatedAt = new Date().toISOString()
    setState(current => {
      if (editingId) {
        return { ...current, records: current.records.map(record => record.id === editingId ? { ...draft, id: record.id, updatedAt } : record) }
      }
      return { ...current, records: [{ ...draft, id: makeId(), updatedAt }, ...current.records] }
    })
    setDraft(EMPTY_DRAFT())
    setEditingId(null)
  }
  const editRecord = (record: ReviewRecord) => {
    const { id, updatedAt: _updatedAt, ...values } = record
    setEditingId(id)
    setDraft(values)
    document.getElementById('trading-record-form')?.scrollIntoView({ behavior: 'smooth', block: 'start' })
  }
  const cancelEdit = () => { setEditingId(null); setDraft(EMPTY_DRAFT()) }

  return (
    <div className="min-h-full bg-base">
      <PageHeader
        title="交易体系"
        subtitle="把可执行规则、复盘证据和改进记录放在一起"
        right={
          <div className="flex flex-wrap items-center justify-end gap-2">
            <span className="text-[10px] text-muted" role="status">{saveStatus}</span>
            <button type="button" onClick={() => exportState(state)} className="inline-flex h-8 items-center gap-1.5 rounded-btn border border-border bg-elevated px-2.5 text-xs text-secondary hover:text-foreground">
              <Download aria-hidden className="h-3.5 w-3.5" />导出 JSON
            </button>
          </div>
        }
      />
      <main className="mx-auto grid max-w-6xl gap-4 px-4 py-5 sm:px-5 lg:px-6">
        <div className="flex gap-3 rounded-lg border border-warning/30 bg-warning/5 px-4 py-3 text-xs leading-5 text-secondary">
          <ShieldAlert aria-hidden className="mt-0.5 h-4 w-4 shrink-0 text-warning" />
          <p>这是可编辑的个人记录模板，不是投资建议或交易指令。百分比和仓位数值均为待验证的参考示例，不保证收益；请结合自身风险承受能力和历史样本调整。数据保存在当前浏览器。</p>
        </div>

        <Section icon={BookOpenCheck} title="交易者与范围">
          <div className="grid gap-4 md:grid-cols-2">
            <TextField label="交易者定位" value={state.guide.trader} onChange={value => updateGuide('trader', value)} rows={3} />
            <TextField label="持仓周期与资金侧重" value={state.guide.horizon} onChange={value => updateGuide('horizon', value)} rows={3} />
          </div>
        </Section>

        <Section icon={BookOpenCheck} title="核心优势与入场规则">
          <div className="grid gap-4 md:grid-cols-2">
            <TextField label="唯一核心模式" value={state.guide.coreEdge} onChange={value => updateGuide('coreEdge', value)} rows={4} hint="先围绕一种主要优势积累样本；情绪周期作为辅助过滤。" />
            <TextField label="可测量的入场条件" value={state.guide.entry} onChange={value => updateGuide('entry', value)} rows={6} hint="写清趋势、回踩、量能、确认条件及不交易情形。" />
          </div>
        </Section>

        <Section icon={ListChecks} title="只做清单与开仓前六问">
          <div className="grid gap-4 md:grid-cols-2">
            <TextField label="只做清单" value={state.guide.onlyDo} onChange={value => updateGuide('onlyDo', value)} rows={3} />
            <TextField label="不做清单" value={state.guide.skip} onChange={value => updateGuide('skip', value)} rows={3} />
          </div>
          <ol className="my-3 grid list-decimal gap-x-6 gap-y-1 pl-5 text-xs leading-5 text-secondary sm:grid-cols-2">
            <li>什么条件成立才买？</li><li>哪些情形不买？</li><li>按计划买多少？</li>
            <li>逻辑失效时在哪里止损？</li><li>达到预期时在哪里止盈或减仓？</li><li>走势偏离预期时怎么处理？</li>
          </ol>
          <TextField label="走势偏离预期的处理预案" value={state.guide.unexpected} onChange={value => updateGuide('unexpected', value)} rows={3} />
        </Section>

        <Section icon={History} title="出场、加减仓与环境规则">
          <div className="grid gap-4 md:grid-cols-2">
            <TextField label="固定止损、趋势退出与跟踪退出" value={state.guide.exits} onChange={value => updateGuide('exits', value)} rows={6} />
            <TextField label="加仓与减仓条件" value={state.guide.addReduce} onChange={value => updateGuide('addReduce', value)} rows={6} />
            <TextField label="仓位计算原则" value={state.guide.position} onChange={value => updateGuide('position', value)} rows={5} hint="风险预算限制止损损失；单股上限限制持仓市值，两者不可混为一项。" />
            <TextField label="市场环境与连续亏损处理" value={state.guide.regime} onChange={value => updateGuide('regime', value)} rows={5} />
          </div>
        </Section>

        <Section icon={ShieldAlert} title="待验证的参考数值">
          <p className="mb-4 text-xs leading-5 text-muted">以下只是可编辑的初始例子，不代表适用阈值。风险预算与仓位上限分别生效；止损触发优先于仓位计划，跳空和滑点可能使实际损失超过预算。</p>
          <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
            <ExampleField label="单只股票仓位上限示例" value={state.guide.maxPositionPct} onChange={value => updateGuide('maxPositionPct', value)} />
            <ExampleField label="单笔风险预算示例" value={state.guide.riskBudgetPct} onChange={value => updateGuide('riskBudgetPct', value)} />
            <ExampleField label="强势环境总仓位示例" value={state.guide.strongExposurePct} onChange={value => updateGuide('strongExposurePct', value)} />
            <ExampleField label="震荡环境总仓位示例" value={state.guide.rangeExposurePct} onChange={value => updateGuide('rangeExposurePct', value)} />
            <ExampleField label="弱势环境总仓位示例" value={state.guide.weakExposurePct} onChange={value => updateGuide('weakExposurePct', value)} />
            <ExampleField label="连续亏损后减仓阈值示例" value={state.guide.reduceAfterLosses} onChange={value => updateGuide('reduceAfterLosses', value)} suffix="笔" />
            <ExampleField label="固定止损示例" value={state.guide.fixedStopPct} onChange={value => updateGuide('fixedStopPct', value)} />
            <ExampleField label="移动止损启动浮盈示例" value={state.guide.trailingStartPct} onChange={value => updateGuide('trailingStartPct', value)} />
            <ExampleField label="高点回撤跟踪退出示例" value={state.guide.trailingDrawdownPct} onChange={value => updateGuide('trailingDrawdownPct', value)} />
          </div>
        </Section>

        <Section icon={FilePlus2} title="交易日志与周复盘">
          <form id="trading-record-form" onSubmit={saveRecord} className="space-y-4">
            <div className="grid gap-3 sm:grid-cols-[1fr_1fr_2fr]">
              <label className="space-y-1 text-[11px] text-secondary">
                <span>记录类型</span>
                <select aria-label="记录类型" value={draft.kind} onChange={event => updateDraft('kind', event.target.value)} className="h-9 w-full rounded-md border border-border bg-base px-2 text-xs text-foreground outline-none focus:border-accent/60">
                  <option>交易记录</option><option>周复盘</option><option>体系改进</option>
                </select>
              </label>
              <label className="space-y-1 text-[11px] text-secondary">
                <span>{draft.kind === '交易记录' ? '日期（统计用平仓日）' : '日期'}</span>
                <input aria-label="记录日期" type="date" required value={draft.date} onChange={event => updateDraft('date', event.target.value)} className="h-9 w-full rounded-md border border-border bg-base px-2 text-xs text-foreground outline-none focus:border-accent/60" />
              </label>
              <TextField label="标题 / 标的 / 策略" value={draft.title} onChange={value => updateDraft('title', value)} rows={2} />
            </div>
            {draft.kind === '交易记录' && (
              <fieldset className="grid gap-3 rounded-md border border-border p-3 sm:grid-cols-2 lg:grid-cols-3">
                <legend className="px-1 text-xs text-secondary">交易样本（选填）</legend>
                {SAMPLE_FIELDS.map(({ key, label, placeholder }) => (
                  <label key={key} className="grid gap-1 text-xs text-secondary">
                    <span>{label}</span>
                    <input aria-label={label} type={key === 'heldDays' || key === 'netReturnPct' ? 'number' : 'text'}
                      min={key === 'heldDays' ? 0 : undefined} step={key === 'netReturnPct' ? 'any' : undefined}
                      placeholder={placeholder} value={draft.sample[key]}
                      onChange={event => setDraft(current => ({ ...current, sample: { ...current.sample, [key]: event.target.value } }))}
                      className="h-8 min-w-0 rounded-md border border-border bg-base px-2 text-xs text-foreground focus:border-accent/60 focus:outline-none" />
                  </label>
                ))}
              </fieldset>
            )}
            <div className="grid gap-4 md:grid-cols-2">
              {RECORD_FIELDS.slice(1).map(field => <TextField key={field.key} label={field.label} value={draft[field.key]} onChange={value => updateDraft(field.key, value)} rows={3} />)}
            </div>
            <div className="flex flex-wrap items-center gap-2">
              <button type="submit" className="inline-flex h-9 items-center gap-1.5 rounded-btn bg-accent px-3 text-xs font-medium text-white hover:brightness-105"><Save aria-hidden className="h-3.5 w-3.5" />{editingId ? '保存修改' : '保存记录'}</button>
              {editingId && <button type="button" onClick={cancelEdit} className="h-9 rounded-btn border border-border px-3 text-xs text-secondary hover:text-foreground">取消编辑</button>}
            </div>
          </form>
        </Section>

        <Section icon={ListChecks} title="同类样本验证">
          <p className="mb-3 text-xs leading-5 text-muted">先连续积累几十笔同类交易。按持仓周期、买入形态和市场环境分组，周复盘时比较表现与偏离原因，每次记录一项待验证的调整。</p>
          {statistics ? <>
            <label className="flex items-center gap-2 text-xs text-secondary">样本组筛选
              <select aria-label="样本组筛选" value={activeSampleGroup} onChange={event => setSampleGroup(event.target.value)}
                className="min-w-0 rounded-md border border-border bg-base px-2 py-1 text-xs text-foreground">
                {sampleGroups.map(group => <option key={group}>{group}</option>)}
              </select>
            </label>
            <dl className="mt-3 grid grid-cols-2 gap-3 text-xs sm:grid-cols-4">
              {[
                ['已平仓样本', `${statistics.count} 笔`],
                ['平均净收益率', statistics.count ? `${statistics.mean.toFixed(2)}%` : '—'],
                ['最大连续亏损', statistics.count ? `${statistics.longest} 笔` : '—'],
                ['盈亏比', statistics.ratio?.toFixed(2) ?? '—'],
              ].map(([label, value]) => <div key={label} className="rounded-md bg-elevated p-2.5"><dt className="text-muted">{label}</dt><dd className="mt-1 font-mono text-foreground">{value}</dd></div>)}
            </dl>
            <p className="mt-2 text-[11px] text-muted">统计使用已填平仓净收益率的记录，连亏按平仓日排序，同日按录入顺序。盈亏比为平均盈利收益率÷平均亏损收益率的绝对值。</p>
          </> : <p className="text-xs text-muted">在「交易记录」填写样本组和扣费后的平仓净收益率，即可开始统计。</p>}
        </Section>

        <Section icon={History} title={`历史记录 · ${records.length}`}>
          {records.length === 0 ? <p className="text-xs text-muted">还没有记录。可从一次交易或本周复盘开始，记录来源、规则执行和下一项调整。</p> :
            <div className="space-y-3">
              {records.map(record => {
                const details = RECORD_FIELDS.slice(1).map(field => ({ label: field.label, value: record[field.key] })).filter(item => item.value.trim())
                if (record.kind === '交易记录') details.push(...SAMPLE_FIELDS.map(field => ({ label: field.label, value: record.sample[field.key] })).filter(item => item.value.trim()))
                return (
                  <article key={record.id} className="rounded-md border border-border/80 bg-base p-3">
                    <div className="flex flex-wrap items-start justify-between gap-2">
                      <div><div className="flex flex-wrap items-center gap-2"><span className="rounded-full bg-elevated px-2 py-0.5 text-[10px] text-secondary">{record.kind}</span><time className="font-mono text-[10px] text-muted">{record.date}</time></div><h3 className="mt-1 text-xs font-semibold text-foreground">{record.title || '未命名记录'}</h3></div>
                      <button type="button" onClick={() => editRecord(record)} className="inline-flex h-7 items-center gap-1 rounded-btn border border-border px-2 text-[10px] text-secondary hover:text-foreground"><Pencil aria-hidden className="h-3 w-3" />编辑</button>
                    </div>
                    {details.length > 0 && <dl className="mt-3 grid gap-x-4 gap-y-2 sm:grid-cols-2">{details.map(item => <div key={item.label} className="text-[10px] leading-4"><dt className="font-medium text-muted">{item.label}</dt><dd className="whitespace-pre-wrap text-secondary">{item.value}</dd></div>)}</dl>}
                  </article>
                )
              })}
            </div>
          }
        </Section>
      </main>
    </div>
  )
}
