import { useMemo, useRef, useState } from 'react'
import { X } from 'lucide-react'
import { Modal } from '@/components/Modal'
import { useStrategyPool } from '@/lib/useStrategyPool'
import { executionApi, type GroupBatchOptions, type GroupBatchPreview } from './executionClient'
import { defaultSizingConfig, PositionSizingFields } from './PositionSizingFields'
import type { PositionSizingConfig, PositionSizingMode } from './executionClient'

const input = 'mt-1 w-full rounded-btn border border-border bg-base px-3 py-2 text-xs outline-none focus:border-accent/50 disabled:opacity-50'
const button = 'rounded-btn border border-border px-3 py-1.5 text-xs hover:bg-elevated disabled:cursor-not-allowed disabled:opacity-40'
const statusLabel = { ready: '可创建', unsupported: '不支持', existing: '已有账户' } as const
const stockSymbolPattern = /^\d{6}\.(SH|SZ|BJ)$/

function parseSymbolPool(value: string) {
  return value.split(/[,，;；\s]+/).map(symbol => symbol.trim()).filter(Boolean)
}

export interface GroupBatchModalProps {
  onClose: () => void
  onCreated: (count: number) => void
  defaults: { cash: string; commissionWan: string; stampQian: string; slippageBps: string }
}

type ReviewedBatch = { options: GroupBatchOptions; result: GroupBatchPreview }

export function GroupBatchModal({ onClose, onCreated, defaults }: GroupBatchModalProps) {
  const pool = useStrategyPool()
  const [groupId, setGroupId] = useState('')
  const [cash, setCash] = useState(defaults.cash)
  const [commissionWan, setCommissionWan] = useState(defaults.commissionWan)
  const [stampQian, setStampQian] = useState(defaults.stampQian)
  const [slippageBps, setSlippageBps] = useState(defaults.slippageBps)
  const [namePrefix, setNamePrefix] = useState('')
  const [executionMode, setExecutionMode] = useState<'intraday' | 'close'>('intraday')
  const [maxPositions, setMaxPositions] = useState('5')
  const [entryPctEquity, setEntryPctEquity] = useState('50')
  const [sizingMode, setSizingMode] = useState<PositionSizingMode>('fixed')
  const [sizingConfig, setSizingConfig] = useState<PositionSizingConfig>(() => defaultSizingConfig())
  const [cooldownDays, setCooldownDays] = useState('5')
  const [symbolsText, setSymbolsText] = useState('')
  const [reviewed, setReviewed] = useState<ReviewedBatch | null>(null)
  const [previewing, setPreviewing] = useState(false)
  const [creating, setCreating] = useState(false)
  const [error, setError] = useState('')
  const operationLock = useRef(false)
  const busy = previewing || creating

  const groupName = pool.groups.find(group => group.id === groupId)?.name
  const groupMemberCount = useMemo(
    () => [...pool.metaMap.values()].filter(meta => meta.group === groupId).length,
    [groupId, pool.metaMap],
  )
  const symbolPool = parseSymbolPool(symbolsText)
  const symbolPoolError = executionMode === 'intraday' && symbolPool.length > 0
    ? symbolPool.length > 20 ? '盘中股票池最多 20 只。'
      : symbolPool.some(symbol => !stockSymbolPattern.test(symbol)) ? '请输入六位 A 股代码并带 .SH、.SZ 或 .BJ 后缀。'
        : new Set(symbolPool).size !== symbolPool.length ? '股票池中有重复代码。' : ''
    : ''

  const validationError = useMemo(() => {
    if (!groupId || !groupName) return '请选择有效的策略分组。'
    const numericInputs = [cash, commissionWan, stampQian, slippageBps]
    if (numericInputs.some(value => value.trim() === '' || !Number.isFinite(Number(value)))) return '资金和费用必须填写有效数字。'
    if (Number(cash) <= 0 || Number(commissionWan) < 0 || Number(stampQian) < 0 || Number(slippageBps) < 0) return '初始资金须大于 0；费用与滑点不能小于 0。'
    if (executionMode === 'intraday') {
      const positions = Number(maxPositions)
      const entryPct = Number(entryPctEquity)
      const cooldown = Number(cooldownDays)
      if ([maxPositions, entryPctEquity, cooldownDays].some(value => value.trim() === '')
        || !Number.isInteger(positions) || positions < 1 || positions > 50
        || !Number.isFinite(entryPct) || entryPct <= 0 || entryPct > 100
        || !Number.isInteger(cooldown) || cooldown < 0) {
        return '盘中参数无效：持仓数为 1–50，每笔权益比例为 0–100%，冷却天数为非负整数。'
      }
    }
    return symbolPoolError
  }, [cash, commissionWan, cooldownDays, entryPctEquity, executionMode, groupId, groupName, maxPositions, slippageBps, stampQian, symbolPoolError])

  const options = (): GroupBatchOptions => ({
    group_id: groupId,
    initial_cash: Number(cash),
    name_prefix: namePrefix.trim() || undefined,
    commission_pct: Number(commissionWan) / 10_000,
    stamp_tax_pct: Number(stampQian) / 1_000,
    slippage_bps: Number(slippageBps),
    execution_mode: executionMode,
    sizing_mode: sizingMode,
    sizing_config: sizingConfig,
    ...(executionMode === 'intraday' ? {
      max_positions: Number(maxPositions),
      entry_pct_equity: Number(entryPctEquity),
      cooldown_days: Number(cooldownDays),
      ...(symbolPool.length ? { symbols: symbolPool } : {}),
    } : {}),
  })

  const change = (setValue: (value: string) => void) => (value: string) => {
    setValue(value)
    setReviewed(null)
    setError('')
  }

  const previewBatch = async () => {
    if (busy || operationLock.current || validationError) return
    const requestOptions = options()
    operationLock.current = true
    setPreviewing(true)
    setError('')
    try {
      const result = await executionApi.groupPreview(requestOptions)
      setReviewed({ options: requestOptions, result })
    } catch (cause) {
      setReviewed(null)
      setError(cause instanceof Error ? cause.message : '预览失败，请重试。')
    } finally {
      operationLock.current = false
      setPreviewing(false)
    }
  }

  const createBatch = async () => {
    if (!reviewed || busy || operationLock.current || !reviewed.result.rows.some(row => row.status === 'ready')) return
    operationLock.current = true
    setCreating(true)
    setError('')
    try {
      const result = await executionApi.groupCreate(reviewed.options, reviewed.result.revision)
      onCreated(result.created.length)
    } catch (cause) {
      setReviewed(null)
      setError(`${cause instanceof Error ? cause.message : '批量创建失败，请重试。'} 请重新预览后再确认。`)
    } finally {
      operationLock.current = false
      setCreating(false)
    }
  }

  const readyCount = reviewed?.result.rows.filter(row => row.status === 'ready').length ?? 0
  const unsupportedCount = reviewed?.result.rows.filter(row => row.status === 'unsupported').length ?? 0
  const existingCount = reviewed?.result.rows.filter(row => row.status === 'existing').length ?? 0
  const close = () => { if (!busy) onClose() }

  return <Modal onClose={close} closeOnBackdrop={!busy} labelledBy="group-batch-title"
    panelClassName="flex max-h-[90vh] w-[94vw] max-w-3xl flex-col overflow-hidden rounded-card border border-border bg-surface shadow-xl">
    <header className="flex shrink-0 items-center justify-between gap-3 border-b border-border px-5 py-3">
      <div>
        <h2 id="group-batch-title" className="text-sm font-semibold">按策略分组批量创建模拟账户</h2>
        <p className="mt-1 text-[11px] text-muted">每个可创建策略建立一个独立账户，并冻结策略定义与专属执行限制。</p>
      </div>
      <button type="button" aria-label="关闭" disabled={busy} onClick={close} className={`${button} p-1.5`}><X className="h-4 w-4" /></button>
    </header>

    <div className="min-h-0 space-y-4 overflow-y-auto p-5">
      {pool.isError && <div role="alert" className="rounded-btn border border-danger/20 bg-danger/5 p-3 text-xs text-danger">
        策略分组读取失败，请刷新后重试。
      </div>}

      <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
        <label className="text-xs text-muted">策略分组
          <select aria-label="策略分组" className={input} value={groupId} disabled={busy || pool.isLoading || pool.isError}
            onChange={event => { setGroupId(event.target.value); setReviewed(null); setError('') }}>
            <option value="">{pool.isLoading ? '加载分组…' : '请选择分组'}</option>
            {pool.groups.map(group => <option key={group.id} value={group.id}>{group.name}</option>)}
          </select>
        </label>
        <div className="flex items-end text-[11px] text-muted">
          {groupId && `${groupMemberCount} 个组内策略记录；预览将逐项检查支持状态。`}
        </div>
        <label className="text-xs text-muted">每个账户的初始资金 (元)
          <input aria-label="初始资金" className={input} type="number" min="1" step="1000" value={cash} disabled={busy} onChange={event => change(setCash)(event.target.value)} />
        </label>
        <label className="text-xs text-muted">账户名称前缀 (可选)
          <input aria-label="账户名称前缀" className={input} value={namePrefix} disabled={busy} placeholder="例如：策略组A" onChange={event => change(setNamePrefix)(event.target.value)} />
        </label>
        <label className="text-xs text-muted">佣金 (万)
          <input aria-label="佣金万" className={input} type="number" min="0" step="0.01" value={commissionWan} disabled={busy} onChange={event => change(setCommissionWan)(event.target.value)} />
        </label>
        <label className="text-xs text-muted">印花税 (千)
          <input aria-label="印花税千" className={input} type="number" min="0" step="0.01" value={stampQian} disabled={busy} onChange={event => change(setStampQian)(event.target.value)} />
        </label>
        <label className="text-xs text-muted">滑点 (bps)
          <input aria-label="滑点bps" className={input} type="number" min="0" step="1" value={slippageBps} disabled={busy} onChange={event => change(setSlippageBps)(event.target.value)} />
        </label>
        <label className="text-xs text-muted">执行模式
          <select aria-label="执行模式" className={input} value={executionMode} disabled={busy}
            onChange={event => { setExecutionMode(event.target.value as typeof executionMode); setReviewed(null); setError('') }}>
            <option value="intraday">盘中按策略跟单</option>
            <option value="close">日线收盘确认</option>
          </select>
        </label>
      </div>

      <PositionSizingFields value={sizingMode} config={sizingConfig} disabled={busy}
        onChange={(mode, config) => { if (mode !== 'inherit') setSizingMode(mode); setSizingConfig(config); setReviewed(null); setError('') }} />

      {groupName === '乌江望月' && <p className="rounded border border-accent/20 bg-accent/5 px-3 py-2 text-[11px] leading-relaxed text-secondary">
        WJ01–WJ04 使用日线收盘执行，WJ05 使用分钟盘中执行。分别按匹配的模式预览和创建，已存在的同策略账户会跳过。WJ 风险规则已接入模拟执行，评分阈值尚未回测。
      </p>}

      {executionMode === 'intraday' && <div className="grid grid-cols-1 gap-3 rounded-card border border-border bg-base/40 p-3 sm:grid-cols-3">
        <label className="text-xs text-muted">最大持仓数
          <input aria-label="最大持仓数" className={input} type="number" min="1" max="50" step="1" value={maxPositions} disabled={busy} onChange={event => change(setMaxPositions)(event.target.value)} />
        </label>
        <label className="text-xs text-muted">每笔权益比例 (%)
          <input aria-label="每笔权益比例" className={input} type="number" min="0.01" max="100" step="0.1" value={entryPctEquity} disabled={busy} onChange={event => change(setEntryPctEquity)(event.target.value)} />
        </label>
        <label className="text-xs text-muted">买入冷却 (自然日)
          <input aria-label="买入冷却" className={input} type="number" min="0" step="1" value={cooldownDays} disabled={busy} onChange={event => change(setCooldownDays)(event.target.value)} />
        </label>
        <p className="text-[11px] leading-relaxed text-muted sm:col-span-3">日线策略按当日新鲜行情评估，分钟策略仅使用当日新鲜分钟K与报价；数据缺失或过期时等待，不回放历史信号。每笔权益比例按百分数填写，例如 10 表示 10%。</p>
      </div>}

      {executionMode === 'intraday' && <label className="block text-xs text-muted">分钟实时股票池（可选，仅应用于本组分钟策略）
        <input aria-label="盘中股票池" className={input} value={symbolsText} disabled={busy} placeholder="例如：600000.SH, 000001.SZ" onChange={event => change(setSymbolsText)(event.target.value)} />
        <span className="mt-1 block text-[11px] leading-relaxed">最多 20 只。分钟策略使用已配置的普通分钟源拉取当日数据；留空则使用全量分钟分区。</span>
        {symbolPoolError && <span role="alert" className="mt-1 block text-danger">{symbolPoolError}</span>}
      </label>}

      <p className="text-[11px] leading-relaxed text-muted">本金与费用对本次所有账户相同。先预览支持状态和账户名称，再确认创建；已有账户与不支持策略不会重复创建。</p>

      {validationError && groupId && <p role="alert" className="text-[11px] text-warning">{validationError}</p>}
      <button type="button" className={`${button} w-full text-accent`} disabled={busy || !!validationError || pool.isLoading || pool.isError}
        onClick={() => void previewBatch()}>{previewing ? '正在预览…' : '预览批量创建'}</button>

      {reviewed && <section aria-label="批量创建预览" className="space-y-3 rounded-card border border-border bg-base/40 p-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="text-xs font-medium">{reviewed.result.group_name} · 共 {reviewed.result.rows.length} 个策略</div>
          <div className="flex flex-wrap gap-2 text-[10px]">
            <span className="text-accent">可创建 {readyCount}</span><span className="text-warning">不支持 {unsupportedCount}</span><span className="text-muted">已有账户 {existingCount}</span>
          </div>
        </div>
        <p className="text-[11px] text-muted">仓位模式：{reviewed.options.sizing_mode === 'fixed' ? '固定比例' : reviewed.options.sizing_mode === 'score_tier' ? '评分分档' : reviewed.options.sizing_mode === 'score_weight' ? '评分加权' : '风险调整'}。确认后将创建标为「可创建」的账户，并启用模拟跟单。</p>
        <ul className="max-h-64 space-y-1 overflow-y-auto" aria-label="预览项目">
          {reviewed.result.rows.map(row => <li key={row.strategy_id} className="flex flex-wrap items-start gap-x-2 gap-y-0.5 rounded border border-border/70 px-2 py-1.5 text-[11px]">
            <span className="min-w-0 flex-1"><strong>{row.name}</strong><span className="ml-2 text-muted">{row.account_name}</span></span>
            <span className={row.status === 'ready' ? 'text-accent' : row.status === 'unsupported' ? 'text-warning' : 'text-muted'}>{statusLabel[row.status]}</span>
            {row.reason && <span className="basis-full break-words text-muted">{row.reason}</span>}
          </li>)}
        </ul>
      </section>}

      {error && <div role="alert" className="rounded-btn border border-danger/20 bg-danger/5 p-2 text-xs text-danger">{error}</div>}
    </div>

    {reviewed && <footer className="shrink-0 border-t border-border bg-surface p-4">
      <button type="button" className="w-full rounded-btn bg-accent px-3 py-2 text-xs font-medium text-white disabled:cursor-not-allowed disabled:opacity-40"
        disabled={busy || readyCount === 0} onClick={() => void createBatch()}>
        {creating ? '正在创建…' : `确认创建 ${readyCount} 个模拟账户`}
      </button>
    </footer>}
  </Modal>
}
