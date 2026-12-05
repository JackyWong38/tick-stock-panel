import { useId, useState, type FormEvent } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Link } from 'react-router-dom'
import { Modal } from '@/components/Modal'
import { api, type MonitorRule } from '@/lib/api'
import { QK } from '@/lib/queryKeys'

export interface ExitCandidate {
  symbol: string
  name?: string | null
  protection_price?: unknown
  raw_protection_price?: unknown
  protection_basis?: string
}

const KINDS = {
  stop: { label: '止损', op: '<=' },
  target: { label: '止盈', op: '>=' },
} as const
type Kind = keyof typeof KINDS

export const EXIT_SYMBOL = /^\d{6}\.(SH|SZ|BJ)$/

export function ExitReminder({ candidate, onClose }: { candidate: ExitCandidate; onClose: () => void }) {
  const client = useQueryClient()
  const heading = useId()
  const [kind, setKind] = useState<Kind>('stop')
  const raw = candidate.raw_protection_price
  const strategyPrice = typeof raw === 'number' && Number.isFinite(raw) && raw > 0 ? String(raw) : ''
  const [prices, setPrices] = useState({ stop: strategyPrice, target: '' })
  const [error, setError] = useState('')
  const [saved, setSaved] = useState<MonitorRule>()
  const rules = useQuery({ queryKey: QK.monitorRules, queryFn: api.monitorRulesList, retry: false })
  const id = `book_exit_${candidate.symbol.toLowerCase().replace('.', '_')}_${kind}`
  const existing = rules.data?.rules.find(rule => rule.id === id) ?? (saved?.id === id ? saved : undefined)
  const save = useMutation({
    mutationFn: (rule: MonitorRule) => api.monitorRuleSave(rule),
    onSuccess: ({ rule }) => {
      setSaved(rule)
      client.setQueryData<{ rules: MonitorRule[] }>(QK.monitorRules, prior => ({
        rules: [rule, ...(prior?.rules ?? []).filter(previous => previous.id !== rule.id)],
      }))
      void client.invalidateQueries({ queryKey: QK.monitorRules })
    },
  })
  const reference = candidate.protection_price

  function submit(event: FormEvent) {
    event.preventDefault()
    if (existing || rules.isPending || rules.isError || save.isPending || !EXIT_SYMBOL.test(candidate.symbol)) return
    const price = Number(prices[kind])
    if (!Number.isFinite(price) || price <= 0) {
      setError('请输入大于 0 的未复权价格。')
      return
    }
    setError('')
    const config = KINDS[kind]
    save.mutate({
      id,
      name: `短线交易大师 · ${candidate.name || candidate.symbol} · ${config.label}`,
      enabled: true, type: 'price', asset_type: 'stock', scope: 'symbols', symbols: [candidate.symbol],
      direction: 'exit', logic: 'and', cooldown_seconds: 3600, severity: 'warn', message: '',
      webhook_channels: [],
      conditions: [{ field: 'raw_close', op: config.op, value: price }],
    })
  }

  const close = () => { if (!save.isPending) onClose() }
  return <Modal onClose={close} labelledBy={heading}>
    <form onSubmit={submit} noValidate className="space-y-4 p-4 sm:p-5">
      <header>
        <h2 id={heading} className="font-semibold text-foreground">出场提醒</h2>
        <p className="mt-1 text-sm text-secondary">{candidate.name || candidate.symbol}{candidate.name && ` · ${candidate.symbol}`}</p>
      </header>
      <label className="grid gap-1.5 text-sm text-secondary">
        提醒类型
        <select value={kind} disabled={save.isPending} onChange={event => {
          setKind(event.target.value as Kind)
          setError('')
          save.reset()
        }} className="rounded-btn border border-border bg-base px-2.5 py-2 text-foreground">
          <option value="stop">止损 · 现价达到或低于保护价</option>
          <option value="target">止盈 · 现价达到或高于目标价</option>
        </select>
      </label>
      {rules.isPending && <p role="status" className="text-sm text-muted">正在读取已有提醒…</p>}
      {rules.isError && <div role="alert" className="flex flex-wrap gap-2 text-sm text-danger">
        读取提醒失败。<button type="button" className="text-accent" onClick={() => void rules.refetch()}>重试读取</button>
      </div>}
      {existing ? <div role="status" className="rounded-btn bg-elevated p-3 text-sm text-secondary">
        {existing.enabled ? '提醒已启用' : '已有提醒，当前已暂停'}
        {existing.conditions.length === 1 && existing.conditions[0].field === 'raw_close'
          ? ` · ${existing.conditions[0].op} ${existing.conditions[0].value} 元` : ''}
        <Link to="/monitor" className="ml-2 text-accent hover:underline">在监控中心管理</Link>
      </div> : <label className="grid gap-1.5 text-sm text-secondary">
        {kind === 'stop' ? '保护价（未复权）' : '目标价（未复权）'}
        <input type="number" inputMode="decimal" min={0} step="any" value={prices[kind]} disabled={save.isPending}
          onChange={event => {
            setPrices(previous => ({ ...previous, [kind]: event.target.value }))
            setError('')
          }} placeholder="输入券商行情口径的价格"
          className="rounded-btn border border-border bg-base px-2.5 py-2 text-foreground" />
      </label>}
      {kind === 'stop' && strategyPrice && <p className="text-xs leading-relaxed text-muted">
        本次策略保护位 {strategyPrice} 元（未复权）。{candidate.protection_basis ?? '来自本次扫描'}。确认后即可启用。
      </p>}
      {kind === 'stop' && !strategyPrice && typeof reference === 'number' && Number.isFinite(reference) && reference > 0 &&
        <p className="text-xs leading-relaxed text-muted">扫描给出的保护参考价为 {reference.toFixed(4)}（前复权）。缺少同日价格换算依据，请核对未复权保护价。</p>}
      {kind === 'target' && !existing && <p className="text-xs leading-relaxed text-muted">该战术未给出唯一固定的止盈价。可按你的分批退出计划设置目标。</p>}
      {(error || save.isError) && <p role="alert" className="text-sm text-danger">{error || save.error?.message}</p>}
      <p className="text-xs text-muted">交易时段由监控中心按实时行情检查。提醒仅通知。</p>
      <footer className="flex justify-end gap-2">
        <button type="button" disabled={save.isPending} onClick={close} className="rounded-btn border border-border px-3 py-1.5 text-sm text-secondary">{existing ? '关闭' : '取消'}</button>
        {!existing && <button type="submit" disabled={rules.isPending || rules.isError || save.isPending}
          className="rounded-btn bg-accent px-3 py-1.5 text-sm text-white disabled:opacity-50">
          {save.isPending ? '正在保存…' : '启用提醒'}
        </button>}
      </footer>
    </form>
  </Modal>
}
