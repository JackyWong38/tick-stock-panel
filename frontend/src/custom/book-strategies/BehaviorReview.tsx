import { useId, useState } from 'react'
import {
  loadBehaviorReview, saveBehaviorReview,
  type BehaviorPlan, type BehaviorReviewRecord, type ReviewPeriod,
} from './behaviorStorage'

const panel = 'rounded-card border border-border bg-surface p-4'
const input = 'mt-1.5 w-full rounded-btn border border-border bg-base px-3 py-2 text-sm text-foreground placeholder:text-muted focus:border-accent/60 focus:outline-none'
const button = 'inline-flex items-center justify-center rounded-btn border border-border px-3 py-1.5 text-xs text-secondary hover:bg-elevated hover:text-foreground focus-visible:outline focus-visible:outline-2 focus-visible:outline-accent disabled:cursor-not-allowed disabled:opacity-50'
const primaryButton = 'inline-flex items-center justify-center rounded-btn bg-accent px-3 py-1.5 text-xs font-medium text-white hover:brightness-110 focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-accent disabled:cursor-not-allowed disabled:opacity-50'

const periods: { value: ReviewPeriod; label: string }[] = [
  { value: 'monthly', label: '每月自检' },
  { value: 'annual', label: '每年复盘' },
  { value: 'decision', label: '重大决策前' },
]

const checklist: Record<ReviewPeriod, string[]> = {
  monthly: [
    '储蓄安排是否按自己的计划完成？',
    '我是否因新闻或短期波动而想改变长期计划？',
    '现金缓冲是否仍高于我设定的最低线？',
    '债务负担相较上次是否增加？',
    '本月哪笔支出越过了自己的边界？',
  ],
  annual: [
    '重读足够线与无价清单：它们是否需要调整？',
    '重读自己的目标、期限与“我拥有什么，为什么”。',
    '复盘整体安排，而非只看单个结果。',
    '对重要决定分开评价过程与结果。',
    '检查计划是否留有应对意外的余地。',
    '生活方式是否随收入同步上升？',
    '比较对象是否悄悄改变？',
    '当前目标是否仍适合现在的自己？',
  ],
  decision: [
    '睡眠检查：这个选择是否符合我能承受的压力？',
    '底线检查：如果结果很差，我还能维持基本安排吗？',
    '足够检查：我是否在拿需要的东西换并不需要的东西？',
    '目标检查：这个决定服务于我自己的什么目标？',
    '波动检查：我愿意承受哪些不确定与后悔？',
    '故事检查：我有多希望这个判断是真的？',
    '重新开始检查：不考虑过去投入，我今天还会选它吗？',
    '时间检查：它会怎样影响我对日程的掌控？',
    '所有权检查：我拥有什么，为什么？',
    '预期检查：我依据的是当前信息还是旧有印象？',
    '失败预算检查：可能的损失是否在我预先接受的范围内？',
  ],
}

const planFields: { key: keyof BehaviorPlan; label: string; hint: string; rows?: number }[] = [
  { key: 'horizon', label: '资金用途与期限', hint: '哪些资金可能在何时需要使用？哪些目标可以等待？' },
  { key: 'enoughLine', label: '我的“足够线”', hint: '什么状态足以支持我想要的生活？达到后，我希望停止用重要事物换取更多。' },
  { key: 'minimumBoundary', label: '最低底线', hint: '写下必须优先保障的生活支出、家庭责任或其他底线。' },
  { key: 'protectedValues', label: '不可交换项', hint: '例如健康、自由、关系、声誉或睡眠；按自己的价值排序。' },
  { key: 'ownGame', label: '我自己的目标', hint: '这笔钱服务于什么目标？用自己的期限和约束描述。' },
  { key: 'pressureSignals', label: '压力信号', hint: '哪些情景或感受会让我想仓促改变计划？' },
  { key: 'pressureResponse', label: '压力出现时的预案', hint: '我准备先做什么、核对什么，何时寻求可信赖的帮助？', rows: 3 },
  { key: 'cooldownRule', label: '冷静与复核规则', hint: '重大变更前，我希望留出怎样的冷静时间或复核步骤？' },
]

interface Draft {
  date: string
  title: string
  notes: string
  checks: string[]
}

const blankDraft = (): Draft => ({ date: '', title: '', notes: '', checks: [] })
const periodLabel = (period: ReviewPeriod) => periods.find(item => item.value === period)?.label ?? '复盘'

function sameDraft(left: Draft, right: Draft) {
  return left.date === right.date && left.title === right.title && left.notes === right.notes
    && left.checks.length === right.checks.length && left.checks.every((item, index) => item === right.checks[index])
}

function createId() {
  return globalThis.crypto?.randomUUID?.() ?? `${Date.now()}-${Math.random().toString(36).slice(2)}`
}

export function BehaviorReview() {
  const [state, setState] = useState(loadBehaviorReview)
  const [period, setPeriod] = useState<ReviewPeriod>('monthly')
  const [draft, setDraft] = useState<Draft>(blankDraft)
  const [editingId, setEditingId] = useState<string | null>(null)
  const [editingSnapshot, setEditingSnapshot] = useState<Draft | null>(null)
  const [storageError, setStorageError] = useState(false)
  const id = useId()

  const commit = (next: typeof state) => {
    setState(next)
    setStorageError(!saveBehaviorReview(next))
  }

  const updatePlan = (key: keyof BehaviorPlan, value: string) => {
    commit({ ...state, plan: { ...state.plan, [key]: value } })
  }

  const toggleCheck = (item: string, checked: boolean) => {
    setDraft(current => ({
      ...current,
      checks: checked ? [...current.checks, item] : current.checks.filter(value => value !== item),
    }))
  }

  const resetDraft = () => {
    setDraft(blankDraft())
    setEditingId(null)
    setEditingSnapshot(null)
  }

  const hasDraft = Boolean(draft.date.trim() || draft.title.trim() || draft.notes.trim() || draft.checks.length)
  const hasUnsavedChanges = editingSnapshot ? !sameDraft(draft, editingSnapshot) : hasDraft

  const saveDraft = () => {
    if (!hasDraft) return
    const now = Date.now()
    const existing = state.reviews.find(item => item.id === editingId)
    const record: BehaviorReviewRecord = {
      id: existing?.id ?? createId(), period, date: draft.date.trim(), title: draft.title.trim(),
      notes: draft.notes.trim(), checks: [...draft.checks], createdAt: existing?.createdAt ?? now, updatedAt: now,
    }
    const reviews = existing
      ? state.reviews.map(item => item.id === record.id ? record : item)
      : [record, ...state.reviews]
    commit({ ...state, reviews })
    resetDraft()
  }

  const editRecord = (record: BehaviorReviewRecord) => {
    if (hasUnsavedChanges) return
    const nextDraft = { date: record.date, title: record.title, notes: record.notes, checks: [...record.checks] }
    setPeriod(record.period)
    setDraft(nextDraft)
    setEditingId(record.id)
    setEditingSnapshot(nextDraft)
  }

  const changePeriod = (value: string) => {
    const nextPeriod = value as ReviewPeriod
    setPeriod(nextPeriod)
    setDraft(current => ({
      ...current,
      checks: current.checks.filter(item => checklist[nextPeriod].includes(item)),
    }))
  }

  const deleteRecord = (record: BehaviorReviewRecord) => {
    commit({ ...state, reviews: state.reviews.filter(item => item.id !== record.id) })
    if (editingId === record.id) resetDraft()
  }

  const records = [...state.reviews].sort((left, right) => right.updatedAt - left.updatedAt)

  return (
    <div className="mx-auto max-w-5xl space-y-3">
      <section className="rounded-card border border-accent/20 bg-accent/5 px-4 py-3 text-xs leading-relaxed text-secondary">
        这是个人行为检查与记录工具，不提供具体交易或产品建议。填写内容只保存在此浏览器的本地存储中，不会发送到服务端。
      </section>

      <section className={panel} aria-labelledby={`${id}-plan-title`}>
        <header className="mb-3">
          <h2 id={`${id}-plan-title`} className="text-sm font-semibold text-foreground">先写下自己的资金原则</h2>
          <p className="mt-1 text-xs leading-relaxed text-muted">把用途、期限、底线和个人目标写清楚，方便压力出现时回看。没有统一数值，按自己的情况填写。</p>
        </header>
        <div className="grid gap-3 sm:grid-cols-2">
          {planFields.map(field => {
            const fieldId = `${id}-${field.key}`
            return <label key={field.key} htmlFor={fieldId} className="block text-xs font-medium text-secondary">
              {field.label}
              <span className="mt-1 block font-normal leading-relaxed text-muted">{field.hint}</span>
              <textarea id={fieldId} rows={field.rows ?? 2} value={state.plan[field.key]}
                onChange={event => updatePlan(field.key, event.target.value)} placeholder="按自己的实际情况填写" className={`${input} resize-y`} />
            </label>
          })}
        </div>
      </section>

      <section className={panel} aria-labelledby={`${id}-review-title`}>
        <header className="mb-3">
          <h2 id={`${id}-review-title`} className="text-sm font-semibold text-foreground">周期自检与复盘记录</h2>
          <p className="mt-1 text-xs leading-relaxed text-muted">选一个检查场景，勾选本次已核对的项目并记录观察。留空的字段可以之后再补。</p>
        </header>

        <div className="grid gap-3 sm:grid-cols-[minmax(0,1fr)_minmax(0,2fr)]">
          <label htmlFor={`${id}-period`} className="block text-xs font-medium text-secondary">
            检查场景
            <select id={`${id}-period`} value={period} disabled={Boolean(editingId)} onChange={event => changePeriod(event.target.value)} className={input}>
              {periods.map(item => <option key={item.value} value={item.value}>{item.label}</option>)}
            </select>
          </label>
          <div className="grid gap-3 sm:grid-cols-2">
            <label htmlFor={`${id}-date`} className="block text-xs font-medium text-secondary">
              日期或月份（可选）
              <input id={`${id}-date`} value={draft.date} onChange={event => setDraft(current => ({ ...current, date: event.target.value }))}
                placeholder={period === 'monthly' ? '如 2026-12' : period === 'annual' ? '如 2026' : '如 2026-12-05'} className={input} />
            </label>
            <label htmlFor={`${id}-title`} className="block text-xs font-medium text-secondary">
              {period === 'decision' ? '决策主题（可选）' : '主题（可选）'}
              <input id={`${id}-title`} value={draft.title} onChange={event => setDraft(current => ({ ...current, title: event.target.value }))}
                placeholder={period === 'decision' ? '如：职业或家庭财务决定' : '可简要概括本次复盘'} className={input} />
            </label>
          </div>
        </div>

        {period === 'decision' && <p className="mt-3 rounded-btn bg-elevated px-3 py-2 text-xs leading-relaxed text-secondary">
          若睡眠、底线或“足够”检查有一项未通过，可以先暂停并重新核对；其他问题用于校准自己的判断。
        </p>}

        <fieldset className="mt-4">
          <legend className="text-xs font-medium text-secondary">本次检查项目</legend>
          <div className="mt-2 grid gap-2 sm:grid-cols-2">
            {checklist[period].map((item, index) => {
              const checkId = `${id}-check-${index}`
              return <label key={item} htmlFor={checkId} className="flex cursor-pointer items-start gap-2 rounded-btn bg-elevated/60 p-2.5 text-xs leading-relaxed text-secondary">
                <input id={checkId} type="checkbox" checked={draft.checks.includes(item)} onChange={event => toggleCheck(item, event.target.checked)}
                  className="mt-0.5 h-3.5 w-3.5 shrink-0 accent-accent" />
                <span>{item}</span>
              </label>
            })}
          </div>
        </fieldset>

        <label htmlFor={`${id}-notes`} className="mt-4 block text-xs font-medium text-secondary">
          观察与后续动作（可选）
          <textarea id={`${id}-notes`} rows={3} value={draft.notes} onChange={event => setDraft(current => ({ ...current, notes: event.target.value }))}
            placeholder="哪些做法有效？下次希望留意什么？" className={`${input} resize-y`} />
        </label>

        <div className="mt-3 flex flex-wrap items-center gap-2">
          <button type="button" onClick={saveDraft} disabled={!hasDraft} className={primaryButton}>{editingId ? '保存修改' : '保存复盘'}</button>
          {editingId && <button type="button" onClick={resetDraft} className={button}>取消编辑</button>}
          {!editingId && hasDraft && <button type="button" onClick={resetDraft} className={button}>取消草稿</button>}
          {hasUnsavedChanges && <span role="status" className="text-xs text-muted">先保存或取消当前草稿，再编辑其他记录。</span>}
          {!hasDraft && <span className="text-xs text-muted">填写日期、主题、观察，或至少勾选一项后即可保存。</span>}
        </div>
      </section>

      <section className={panel} aria-labelledby={`${id}-records-title`}>
        <header className="mb-3 flex flex-wrap items-baseline justify-between gap-2">
          <h2 id={`${id}-records-title`} className="text-sm font-semibold text-foreground">已保存记录</h2>
          <span className="text-xs text-muted">{records.length} 条</span>
        </header>
        {records.length === 0 ? <p className="rounded-btn bg-elevated/60 px-3 py-4 text-center text-xs text-muted">还没有复盘记录。完成一次检查后可保存在这里。</p> :
          <ul className="space-y-2">
            {records.map(record => <li key={record.id} className="rounded-btn border border-border/70 bg-base/40 p-3">
              <div className="flex flex-wrap items-start justify-between gap-2">
                <div>
                  <p className="text-xs font-medium text-foreground">{record.title || periodLabel(record.period)}
                    {record.date && <span className="ml-2 font-normal text-muted">{record.date}</span>}
                  </p>
                  <p className="mt-1 text-[11px] text-muted">{periodLabel(record.period)} · 已核对 {record.checks.length} 项</p>
                </div>
                <div className="flex gap-1.5">
                  <button type="button" onClick={() => editRecord(record)} disabled={hasUnsavedChanges} className={button}>编辑</button>
                  <button type="button" onClick={() => deleteRecord(record)} aria-label={`删除复盘记录 ${record.title || record.date || periodLabel(record.period)}`} className={button}>删除</button>
                </div>
              </div>
              {record.checks.length > 0 && <ul className="mt-2 list-disc space-y-0.5 pl-4 text-[11px] leading-relaxed text-secondary">
                {record.checks.map(item => <li key={item}>{item}</li>)}
              </ul>}
              {record.notes && <p className="mt-2 whitespace-pre-wrap text-xs leading-relaxed text-secondary">{record.notes}</p>}
            </li>)}
          </ul>}
      </section>
      {storageError && <p role="alert" className="text-xs text-danger">浏览器未能保存这次修改。请检查本地存储是否可用；当前页面中的内容仍暂时保留。</p>}
    </div>
  )
}
