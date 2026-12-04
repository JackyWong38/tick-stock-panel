import { useState, type KeyboardEvent } from 'react'
import { Activity, Compass, Search, Wallet } from 'lucide-react'
import { useSearchParams } from 'react-router-dom'
import { PageHeader } from '@/components/PageHeader'
import { cn } from '@/lib/cn'
import { BehaviorReview } from './BehaviorReview'
import { BOOKS, CATALOG, type BookId } from './catalog'
import { TacticsScan } from './TacticsScan'
import { WealthPlan } from './WealthPlan'

const BOOK_ICONS = { tactics: Activity, index: Wallet, behavior: Compass }

function RuleCatalog({ book }: { book: BookId }) {
  const [query, setQuery] = useState('')
  const keyword = query.trim().toLocaleLowerCase()
  const sections = CATALOG[book].map(([title, rules]) => ({
    title,
    rules: rules.filter(rule => `${title} ${rule.join(' ')}`.toLocaleLowerCase().includes(keyword)),
  })).filter(section => section.rules.length)
  return (
    <section aria-labelledby="book-rule-title" className="rounded-card border border-border bg-surface p-4 sm:p-5">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <h2 id="book-rule-title" className="font-semibold text-foreground">规则目录</h2>
        <label className="flex min-w-0 items-center gap-2 rounded-btn border border-border bg-base px-2.5 py-1.5 text-muted">
          <Search className="h-3.5 w-3.5 shrink-0" aria-hidden />
          <input aria-label="筛选当前规则" type="search" value={query} onChange={event => setQuery(event.target.value)}
            placeholder="搜索编号、名称或规则" className="w-48 max-w-full bg-transparent text-sm text-foreground outline-none" />
        </label>
      </div>
      <div className="mt-3 grid gap-3 xl:grid-cols-2">
        {sections.map(section => <div key={section.title} className="min-w-0 rounded-btn border border-border p-3">
          <h3 className="text-sm font-medium text-foreground">{section.title}</h3>
          <dl className="mt-1 divide-y divide-border">
            {section.rules.map(([id, title, action]) => <div key={id} className="grid grid-cols-[2.2rem_1fr] gap-x-2 py-2">
              <dt className="font-mono text-xs leading-5 text-accent">{id}</dt>
              <dd className="text-xs leading-5 text-secondary"><span className="mr-2 font-medium text-foreground">{title}</span>{action}</dd>
            </div>)}
          </dl>
        </div>)}
      </div>
      {sections.length === 0 && <p role="status" className="mt-3 text-sm text-muted">当前标签没有匹配的规则。</p>}
    </section>
  )
}

export function BookStrategiesPage() {
  const [params, setParams] = useSearchParams()
  const book = BOOKS.find(item => item.id === params.get('tab')) ?? BOOKS[0]
  function select(id: BookId) {
    setParams(previous => {
      const next = new URLSearchParams(previous)
      next.set('tab', id)
      return next
    })
  }

  function handleTabKey(event: KeyboardEvent<HTMLButtonElement>, index: number) {
    const offset = event.key === 'ArrowRight' ? 1 : event.key === 'ArrowLeft' ? -1 : 0
    if (!offset && event.key !== 'Home' && event.key !== 'End') return
    event.preventDefault()
    const count = BOOKS.length
    const target = BOOKS[event.key === 'Home' ? 0 : event.key === 'End' ? count - 1 : (index + offset + count) % count]
    select(target.id)
    event.currentTarget.parentElement?.querySelector<HTMLButtonElement>(`#book-tab-${target.id}`)?.focus()
  }

  return (
    <div className="flex min-h-0 flex-1 flex-col bg-base">
      <PageHeader title="书籍策略" />
      <main className="min-h-0 flex-1 overflow-y-auto p-4 md:p-5">
        <div className="mx-auto max-w-7xl space-y-3">
          <div role="tablist" aria-label="书籍策略组" className="grid grid-cols-3 gap-1 rounded-card border border-border bg-surface p-1">
            {BOOKS.map((item, index) => {
              const Icon = BOOK_ICONS[item.id]
              return <button key={item.id} id={`book-tab-${item.id}`} type="button" role="tab"
                aria-selected={book.id === item.id} aria-controls={`book-panel-${item.id}`}
                tabIndex={book.id === item.id ? 0 : -1}
                onClick={() => select(item.id)} onKeyDown={event => handleTabKey(event, index)}
                className={cn('flex min-w-0 items-center justify-center gap-2 rounded-btn px-2 py-2 text-xs font-medium sm:text-sm',
                  book.id === item.id ? 'bg-accent/10 text-accent' : 'text-secondary hover:bg-elevated')}>
                <Icon className="hidden h-4 w-4 shrink-0 sm:block" aria-hidden />{item.title}
              </button>
            })}
          </div>
          {BOOKS.map(item => <section key={item.id} id={`book-panel-${item.id}`} role="tabpanel"
            aria-labelledby={`book-tab-${item.id}`} tabIndex={0} hidden={item.id !== book.id} className="space-y-3">
            {item.id === book.id && <>
              <header className="px-1 py-1">
                <p className="text-sm text-secondary">《{item.book}》 · {item.author} · {item.scope}</p>
              </header>
              {item.id === 'tactics' ? <TacticsScan /> : item.id === 'index' ? <WealthPlan /> : <BehaviorReview />}
              <RuleCatalog book={item.id} />
            </>}
          </section>)}
        </div>
      </main>
    </div>
  )
}
