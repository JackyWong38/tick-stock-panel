import { useEffect, useRef, useState, type ReactNode } from 'react'
import { AlertTriangle, Check, ChevronDown, Info, Quote, RotateCcw } from 'lucide-react'
import { cn } from '@/lib/cn'
import type { ChecklistSectionData, RuleCardData } from './data'
import { usePersistedState } from './usePersistedState'

export function SectionCard({
  title,
  subtitle,
  right,
  children,
  className,
}: {
  title?: ReactNode
  subtitle?: ReactNode
  right?: ReactNode
  children: ReactNode
  className?: string
}) {
  return (
    <section className={cn('min-w-0 rounded-card border border-border bg-surface p-4', className)}>
      {(title || subtitle || right) && (
        <header className="mb-3 flex flex-wrap items-start justify-between gap-2">
          <div className="min-w-0">
            {title && <h2 className="text-sm font-semibold text-foreground">{title}</h2>}
            {subtitle && <p className="mt-1 text-xs leading-relaxed text-muted">{subtitle}</p>}
          </div>
          {right}
        </header>
      )}
      {children}
    </section>
  )
}

export function Callout({
  tone = 'info',
  title,
  children,
  className,
}: {
  tone?: 'info' | 'warn' | 'danger' | 'quote'
  title?: ReactNode
  children: ReactNode
  className?: string
}) {
  const style = {
    info: 'border-accent/30 bg-accent/5 text-secondary',
    warn: 'border-warning/30 bg-warning/5 text-secondary',
    danger: 'border-danger/30 bg-danger/5 text-secondary',
    quote: 'border-border bg-elevated/40 text-secondary',
  }[tone]
  const Icon = tone === 'warn' || tone === 'danger' ? AlertTriangle : tone === 'quote' ? Quote : Info
  return (
    <div className={cn('rounded-card border p-3 text-xs leading-relaxed', style, className)}>
      <div className="flex items-start gap-2">
        <Icon className={cn(
          'mt-0.5 h-3.5 w-3.5 shrink-0',
          tone === 'warn' ? 'text-warning' : tone === 'danger' ? 'text-danger' : 'text-accent',
        )} aria-hidden="true" />
        <div className="min-w-0">
          {title && <div className="mb-1 font-medium text-foreground">{title}</div>}
          {children}
        </div>
      </div>
    </div>
  )
}

export function Tag({ children, tone = 'default' }: { children: ReactNode; tone?: 'default' | 'accent' | 'warn' }) {
  const style = {
    default: 'border-border bg-elevated text-muted',
    accent: 'border-accent/30 bg-accent/10 text-accent',
    warn: 'border-warning/30 bg-warning/10 text-warning',
  }[tone]
  return <span className={cn('inline-flex items-center rounded-btn border px-1.5 py-0.5 text-[10px] leading-none', style)}>{children}</span>
}

export function Field({
  label,
  value,
  onChange,
  unit,
  step,
  min,
  max,
  hint,
}: {
  label: string
  value: string
  onChange: (value: string) => void
  unit?: string
  step?: string
  min?: string
  max?: string
  hint?: string
}) {
  return (
    <label className="block text-xs text-secondary">
      <span className="font-medium">{label}</span>
      <span className="mt-1 flex items-center gap-1.5">
        <input
          type="number"
          inputMode="decimal"
          className="h-9 min-w-0 flex-1 rounded-btn border border-border bg-base px-2.5 font-mono text-sm tabular-nums text-foreground outline-none transition-colors focus:border-accent"
          value={value}
          step={step ?? 'any'}
          min={min}
          max={max}
          onChange={event => onChange(event.target.value)}
        />
        {unit && <span className="w-10 shrink-0 text-[11px] text-muted">{unit}</span>}
      </span>
      {hint && <span className="mt-1 block text-[10px] leading-relaxed text-muted">{hint}</span>}
    </label>
  )
}

export function Stat({
  label,
  value,
  hint,
  accent,
  danger,
}: {
  label: string
  value: ReactNode
  hint?: ReactNode
  accent?: boolean
  danger?: boolean
}) {
  return (
    <div className="rounded-btn border border-border/70 bg-base/40 px-3 py-2">
      <div className="text-[10px] text-muted">{label}</div>
      <div className={cn(
        'mt-0.5 font-mono text-lg font-semibold tabular-nums',
        danger ? 'text-danger' : accent ? 'text-accent' : 'text-foreground',
      )}>{value}</div>
      {hint && <div className="mt-0.5 text-[10px] leading-relaxed text-muted">{hint}</div>}
    </div>
  )
}

export function RuleCard({ rule }: { rule: RuleCardData }) {
  return (
    <article className="rounded-card border border-border bg-surface p-4">
      <header className="flex flex-wrap items-start justify-between gap-2">
        <div className="min-w-0">
          <div className="flex flex-wrap items-center gap-1.5">
            <span className="font-mono text-[10px] text-muted">{rule.id}</span>
            <h3 className="text-sm font-semibold text-foreground">{rule.title}</h3>
            <Tag>{rule.category}</Tag>
            {rule.badge && <Tag tone={rule.badge === '美国制度专属' ? 'warn' : 'accent'}>{rule.badge}</Tag>}
          </div>
          <p className="mt-1 text-xs leading-relaxed text-secondary">{rule.summary}</p>
        </div>
        <span className="shrink-0 text-[10px] text-muted">{rule.source}</span>
      </header>
      <ul className="mt-3 space-y-1.5">
        {rule.rules.map(item => (
          <li key={item} className="flex items-start gap-1.5 text-xs leading-relaxed text-secondary">
            <Check className="mt-0.5 h-3 w-3 shrink-0 text-accent" aria-hidden="true" />
            <span>{item}</span>
          </li>
        ))}
      </ul>
      {rule.params && rule.params.length > 0 && (
        <dl className="mt-3 grid gap-1.5 border-t border-border/70 pt-2 sm:grid-cols-2">
          {rule.params.map(param => (
            <div key={param.label} className="flex min-w-0 items-baseline justify-between gap-2 text-[11px]">
              <dt className="shrink-0 text-muted">{param.label}</dt>
              <dd className="truncate text-right font-mono text-secondary" title={param.value}>{param.value}</dd>
            </div>
          ))}
        </dl>
      )}
      {rule.risk && (
        <p className="mt-2 border-t border-border/70 pt-2 text-[11px] leading-relaxed text-warning">
          失效 / 禁忌：{rule.risk}
        </p>
      )}
    </article>
  )
}

export function ChecklistSection({ section }: { section: ChecklistSectionData }) {
  const [checked, setChecked] = usePersistedState<Record<string, boolean>>(`checklist:${section.id}`, {})
  const [open, setOpen] = useState(section.id === 'before')
  const done = section.items.filter(item => checked[item.id]).length
  const toggle = (id: string) => setChecked(prev => ({ ...prev, [id]: !prev[id] }))
  const reset = () => setChecked({})
  return (
    <details
      className="group rounded-card border border-border bg-surface p-4"
      open={open}
      onToggle={event => setOpen(event.currentTarget.open)}
    >
      <summary className="flex cursor-pointer list-none flex-wrap items-center justify-between gap-2">
        <span className="flex items-center gap-2 text-sm font-semibold text-foreground">
          <ChevronDown className="h-3.5 w-3.5 text-muted transition-transform group-open:rotate-180" aria-hidden="true" />
          {section.title}
        </span>
        <span className="flex items-center gap-2 text-[10px] text-muted">
          <span className="font-mono tabular-nums">{done}/{section.items.length}</span>
          <button
            type="button"
            onClick={event => { event.preventDefault(); reset() }}
            className="inline-flex items-center gap-1 rounded-btn px-1.5 py-0.5 hover:bg-elevated hover:text-foreground"
            title="清空本组勾选"
          >
            <RotateCcw className="h-3 w-3" aria-hidden="true" />清空
          </button>
        </span>
      </summary>
      {section.hint && <p className="mt-2 text-[11px] leading-relaxed text-muted">{section.hint}</p>}
      <ul className="mt-2 space-y-1.5">
        {section.items.map(item => (
          <li key={item.id}>
            <label className="flex cursor-pointer items-start gap-2 text-xs leading-relaxed text-secondary">
              <input
                type="checkbox"
                className="mt-0.5 h-3.5 w-3.5 shrink-0 accent-accent"
                checked={Boolean(checked[item.id])}
                onChange={() => toggle(item.id)}
              />
              <span className={cn(checked[item.id] && 'text-muted line-through')}>{item.text}</span>
            </label>
          </li>
        ))}
      </ul>
    </details>
  )
}

export interface TableColumn<T> {
  label: string
  render: (row: T) => ReactNode
  className?: string
}

export function DataTable<T>({
  columns,
  rows,
  rowKey,
  rowClassName,
  caption,
}: {
  columns: TableColumn<T>[]
  rows: T[]
  rowKey: (row: T) => string | number
  rowClassName?: (row: T) => string | undefined
  caption?: string
}) {
  return (
    <div className="min-w-0 overflow-x-auto rounded-card border border-border">
      <table className="w-full min-w-[36rem] border-collapse text-left text-xs">
        {caption && <caption className="sr-only">{caption}</caption>}
        <thead className="bg-elevated/60 text-[10px] uppercase tracking-wide text-muted">
          <tr>
            {columns.map(column => (
              <th key={column.label} scope="col" className={cn('whitespace-nowrap px-3 py-2 font-medium', column.className)}>
                {column.label}
              </th>
            ))}
          </tr>
        </thead>
        <tbody className="divide-y divide-border/70">
          {rows.map(row => (
            <tr key={rowKey(row)} className={cn('align-top text-secondary', rowClassName?.(row))}>
              {columns.map((column, index) => (
                index === 0 ? (
                  <th
                    key={column.label}
                    scope="row"
                    className={cn('px-3 py-2 text-left font-normal leading-relaxed', column.className)}
                  >
                    {column.render(row)}
                  </th>
                ) : (
                  <td key={column.label} className={cn('px-3 py-2 leading-relaxed', column.className)}>
                    {column.render(row)}
                  </td>
                )
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}

export interface TabItem<T extends string> {
  id: T
  label: string
  hint?: string
}

export function TabBar<T extends string>({
  items,
  value,
  onChange,
  label,
}: {
  items: TabItem<T>[]
  value: T
  onChange: (id: T) => void
  label: string
}) {
  const listRef = useRef<HTMLDivElement>(null)
  const tabRefs = useRef<Array<HTMLButtonElement | null>>([])

  // 外部程序化切换（总览卡片、刷新恢复 active-tab）时，窄屏下把选中 tab 滚入可视区。
  useEffect(() => {
    const index = items.findIndex(item => item.id === value)
    tabRefs.current[index]?.scrollIntoView?.({ block: 'nearest', inline: 'nearest' })
  }, [items, value])

  const onKeyDown = (event: React.KeyboardEvent<HTMLDivElement>) => {
    if (event.key !== 'ArrowLeft' && event.key !== 'ArrowRight' && event.key !== 'Home' && event.key !== 'End') return
    event.preventDefault()
    const index = items.findIndex(item => item.id === value)
    const next = event.key === 'Home' ? 0
      : event.key === 'End' ? items.length - 1
      : (index + (event.key === 'ArrowRight' ? 1 : items.length - 1)) % items.length
    const target = items[next]
    if (!target) return
    onChange(target.id)
    const buttons = listRef.current?.querySelectorAll<HTMLButtonElement>('[role="tab"]')
    buttons?.[next]?.focus()
  }
  return (
    <div
      ref={listRef}
      role="tablist"
      aria-label={label}
      onKeyDown={onKeyDown}
      className="flex gap-1 overflow-x-auto rounded-card border border-border bg-surface p-1"
    >
      {items.map((item, index) => (
        <button
          key={item.id}
          ref={element => { tabRefs.current[index] = element }}
          id={`strategy-groups-tab-${item.id}`}
          type="button"
          role="tab"
          aria-selected={value === item.id}
          aria-controls="strategy-groups-panel"
          tabIndex={value === item.id ? 0 : -1}
          onClick={() => onChange(item.id)}
          className={cn(
            'min-w-[8.5rem] flex-1 whitespace-nowrap rounded-btn border-b-2 px-3 py-2 text-left transition-colors',
            value === item.id
              ? 'border-accent bg-accent/15 text-accent'
              : 'border-transparent text-secondary hover:bg-elevated hover:text-foreground',
          )}
        >
          <span className="block text-xs font-semibold">{item.label}</span>
          {item.hint && <span className="mt-0.5 block text-[10px] font-normal text-muted">{item.hint}</span>}
        </button>
      ))}
    </div>
  )
}
