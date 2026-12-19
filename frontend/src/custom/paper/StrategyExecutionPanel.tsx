import { useEffect, useRef, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { FileInput, Pause, Play, SlidersHorizontal, X } from 'lucide-react'
import { api } from '@/lib/api'
import { QK } from '@/lib/queryKeys'
import { StrategyOptions } from '@/components/StrategyOptions'
import { useBacktestTask } from '@/lib/backtestTask'
import { Modal } from '@/components/Modal'
import { executionApi, executionKey, executionListKey, executionStatusLabel, sourceFromReport, type ExecutionBinding, type ExecutionPreview, type ExecutionSource, type PositionSizingConfig, type PositionSizingMode } from './executionClient'
import { defaultSizingConfig, PositionSizingFields, sizingModeLabel } from './PositionSizingFields'

const input = 'mt-1 w-full rounded-btn border border-border bg-base px-3 py-2 text-xs outline-none focus:border-accent/50'
const button = 'rounded-btn border border-border px-3 py-1.5 text-xs hover:bg-elevated disabled:opacity-40'
const reasonLabels: Record<string, string> = { signal: '策略买卖点', stop_loss: '止损', take_profit: '止盈', trailing_stop: '移动止损', trailing_take_profit: '移动止盈', max_hold: '持仓到期' }
const stockSymbolPattern = /^\d{6}\.(SH|SZ|BJ)$/
const genericRiskFields = new Set(['stop_loss', 'take_profit', 'trailing_stop', 'trailing_take_profit_activate', 'trailing_take_profit_drawdown', 'max_hold_days'])
const WJ_DAILY_IDS = new Set([
  'book_sentiment_wj01_strongest_core', 'book_sentiment_wj02_panic_reversal',
  'book_sentiment_wj03_ipo_effect', 'book_sentiment_wj04_fold_reversal',
])
const WJ_MINUTE_ID = 'book_sentiment_wj05_intraday_breakout'
const LEADER_IDS = new Set(['leader_board_1_to_2', 'leader_board_2_to_3', 'leader_board_1_to_2_flow', 'leader_board_2_to_3_flow'])

export function supportedExecutionStrategies(
  strategies: readonly import('@/lib/api').StrategyDetail[],
  mode: 'close' | 'intraday',
) {
  return strategies.filter(strategy => {
    if (!(strategy.asset_types ?? ['stock']).includes('stock')) return false
    if (mode === 'close') return WJ_DAILY_IDS.has(strategy.id) || (
      !strategy.research_only && !strategy.screener_only && strategy.execution_backend !== 'minute_filter'
      && strategy.execution_backend !== 'composite' && (strategy.timeframes ?? ['1d']).includes('1d')
    )
    return strategy.id === WJ_MINUTE_ID || LEADER_IDS.has(strategy.id) || (
      !strategy.research_only && !strategy.screener_only && (
        strategy.execution_backend === 'minute_filter'
          ? strategy.timeframes?.includes('1m')
          : strategy.timeframes?.includes('1d') && strategy.execution_backend !== 'composite'
      )
    )
  })
}
function leaderBoardCount(snapshot: ExecutionPreview['snapshot']): 1 | 2 | null {
  const value = (snapshot as ExecutionPreview['snapshot'] & { paper_leader_board?: number }).paper_leader_board
  return value === 1 || value === 2 ? value : null
}

function wujiangId(snapshot: ExecutionPreview['snapshot']): string | null {
  const value = (snapshot as ExecutionPreview['snapshot'] & { paper_wj_strategy?: string }).paper_wj_strategy
  return typeof value === 'string' ? value : null
}

function parseSymbolPool(value: string) {
  return value.split(/[,，;；\s]+/).map(symbol => symbol.trim()).filter(Boolean)
}

function snapshotSizingMode(snapshot: ExecutionPreview['snapshot']): PositionSizingMode {
  if (snapshot.sizing_mode) return snapshot.sizing_mode
  return snapshot.position_sizing === 'score_weight' ? 'score_weight' : 'fixed'
}

function SnapshotDetails({ preview }: { preview: ExecutionPreview }) {
  const s = preview.snapshot
  const intraday = s.execution_mode === 'intraday'
  const minuteIntraday = intraday && s.timeframe === '1m'
  const boards = leaderBoardCount(s)
  const leaderBoard = boards !== null
  const wj = wujiangId(s)
  const sizingMode = snapshotSizingMode(s)
  const shownOverrides = leaderBoard || wj
    ? Object.fromEntries(Object.entries(s.overrides).filter(([key]) => !genericRiskFields.has(key)))
    : s.overrides
  const timing = leaderBoard
    ? '当日分钟信号确认 → 打板策略限价委托'
    : wj === WJ_MINUTE_ID ? '分钟突破信号 → 下一交易分钟新鲜行情评估委托'
      : wj ? 'T 日收盘选股 → T+1 竞价确认 → 开盘模拟买入'
    : minuteIntraday ? '当日分钟信号确认 → 新鲜报价市价委托' : intraday ? '盘中信号确认 → 新鲜快照市价委托' : '收盘确认 → 次日开盘'
  return <div className="space-y-3 rounded-card border border-border bg-base/40 p-3 text-xs">
    <div className="flex flex-wrap items-center gap-2"><strong>{s.name}</strong><span className="text-muted">{s.source}</span><code className="text-[10px] text-muted">快照 {preview.revision.slice(0, 10)}</code></div>
    <dl className="grid grid-cols-2 gap-x-4 gap-y-2">
      <div><dt className="text-muted">买卖时序</dt><dd>{timing}</dd></div>
      <div><dt className="text-muted">策略周期</dt><dd>{s.timeframe === '1m' ? '1 分钟' : '日线'}</dd></div>
      <div><dt className="text-muted">仓位</dt><dd>最多 {s.max_positions} 仓 · 敞口 {(s.max_exposure_pct * 100).toFixed(2)}%</dd></div>
      <div><dt className="text-muted">买入仓位模式</dt><dd>{sizingModeLabel(sizingMode)}</dd></div>
      {leaderBoard && <>
        <div><dt className="text-muted">打板档位</dt><dd>{boards === 1 ? '一进二' : '二进三'}</dd></div>
        <div className="col-span-2"><dt className="text-muted">打板仓位约束</dt><dd>单笔最多权益的 {boards === 1 ? '2%' : '1%'} · 账户敞口最多 5% · 每日新开最多 2 只、同题材最多 1 只</dd></div>
      </>}
      {wj && <div className="col-span-2"><dt className="text-muted">WJ 执行约束</dt><dd>{s.max_positions} 仓 · 单票 ≤{(s.paper_max_position_pct! * 100).toFixed(0)}% · 总敞口 ≤{(s.max_exposure_pct * 100).toFixed(0)}%</dd></div>}
      {intraday && <>
        <div><dt className="text-muted">每笔仓位</dt><dd>{s.entry_pct_equity == null ? '—' : `下单时权益的 ${s.entry_pct_equity.toFixed(2)}%`}</dd></div>
        <div><dt className="text-muted">买入冷却</dt><dd>{s.cooldown_days} 个自然日</dd></div>
      </>}
      <div><dt className="text-muted">初始资金</dt><dd>{s.initial_capital.toLocaleString('zh-CN')} 元</dd></div>
      <div><dt className="text-muted">股票池</dt><dd>{s.symbols ? `${s.symbols.length} 只` : '全市场 A 股'}</dd></div>
      <div className="col-span-2 break-words"><dt className="text-muted">买点 / 卖点</dt><dd>{s.overrides.entry_signals.join('、') || '策略候选入场'} / {s.overrides.exit_signals.join('、') || (leaderBoard ? '按打板策略出场保护判定' : '无显式卖点，按风控退出')}</dd></div>
      <div className="col-span-2"><dt className="text-muted">费用</dt><dd>佣金万 {(s.fees.commission_pct * 10000).toFixed(2)} · 印花税千 {(s.fees.stamp_tax_pct * 1000).toFixed(2)} · 滑点 {s.fees.slippage_bps} bps</dd></div>
    </dl>
    {(leaderBoard || wj) && <p className="text-[11px] leading-relaxed text-muted">{leaderBoard
      ? '出场保护复用打板策略专属判定；本绑定不启用通用模拟盘止盈止损。'
      : wj === WJ_MINUTE_ID
        ? 'WJ05 仅对当日分钟信号使用下一交易分钟的新鲜行情评估委托，应用保护参考与 T+1 规则。手动加仓、打板和做 T overlays 不会自动执行。'
        : 'WJ 日线策略按专属规则确认买点并管理持仓退出。手动 overlay 不会自动执行，策略仍属未回测研究规格。'}</p>}
    <details><summary className="cursor-pointer text-accent">{leaderBoard ? '完整策略参数、过滤与评分' : '完整参数、过滤、评分与风控'}</summary><pre className="mt-2 max-h-56 overflow-auto whitespace-pre-wrap break-all text-[10px] text-secondary">{JSON.stringify({ params: s.params, overrides: shownOverrides }, null, 2)}</pre></details>
    <details><summary className="cursor-pointer text-muted">与历史回测的差异</summary><ul className="mt-2 list-disc space-y-1 pl-4 text-[11px] leading-relaxed text-muted">{preview.differences.map(d => <li key={d}>{d}</li>)}</ul></details>
  </div>
}

function BindingDialog({ account, binding, onClose }: { account: string; binding: ExecutionBinding | null; onClose: () => void }) {
  const qc = useQueryClient()
  const task = useBacktestTask()
  const strategies = useQuery({ queryKey: [...QK.screenerStrategies('all'), 'all'], queryFn: () => api.screenerStrategies(undefined, 'all'), staleTime: 60_000 })
  const candidates = useQuery({ queryKey: QK.backtestCandidates, queryFn: api.backtestCandidates })
  const [kind, setKind] = useState<'strategy' | 'candidate' | 'report'>('candidate')
  const [executionMode, setExecutionMode] = useState<'close' | 'intraday'>('close')
  const [entryPctEquity, setEntryPctEquity] = useState(50)
  const [sizingMode, setSizingMode] = useState<PositionSizingMode | 'inherit'>('inherit')
  const [sizingConfig, setSizingConfig] = useState<PositionSizingConfig>(() => defaultSizingConfig())
  const [maxPositions, setMaxPositions] = useState(5)
  const [cooldownDays, setCooldownDays] = useState(5)
  const [symbolsText, setSymbolsText] = useState('')
  const [id, setId] = useState('')
  const [report, setReport] = useState<ExecutionSource | null>(null)
  const [preview, setPreview] = useState<{ source: ExecutionSource; value: ExecutionPreview } | null>(null)
  const [error, setError] = useState('')
  const [disableLegacy, setDisableLegacy] = useState(false)
  const previewM = useMutation({ mutationFn: async (source: ExecutionSource) => ({ source, value: await executionApi.preview(account, source) }), onSuccess: value => { setPreview(value); setError('') }, onError: e => setError(e.message) })
  const bindM = useMutation({ mutationFn: () => executionApi.bind(account, preview!.source, preview!.value.revision, disableLegacy), onSuccess: async result => {
    qc.setQueryData(executionKey(account), result)
    await Promise.all([qc.invalidateQueries({ queryKey: QK.paperAll }), qc.invalidateQueries({ queryKey: executionListKey })])
    onClose()
  }, onError: e => setError(e.message) })
  const busy = bindM.isPending || previewM.isPending
  const reset = () => { setPreview(null); setError('') }
  const validIntradayInput = Number.isFinite(entryPctEquity) && entryPctEquity > 0 && entryPctEquity <= 100
    && Number.isInteger(maxPositions) && maxPositions >= 1 && maxPositions <= 50
    && Number.isInteger(cooldownDays) && cooldownDays >= 0
  const selectedStrategy = strategies.data?.presets.find(strategy => strategy.id === id)
  const minuteStrategy = executionMode === 'intraday' && selectedStrategy?.execution_backend === 'minute_filter'
  const symbolPool = parseSymbolPool(symbolsText)
  const symbolPoolError = minuteStrategy && symbolPool.length > 0
    ? symbolPool.length > 20 ? '分钟实时股票池最多 20 只。'
      : symbolPool.some(symbol => !stockSymbolPattern.test(symbol)) ? '请输入六位 A 股代码并带 .SH、.SZ 或 .BJ 后缀。'
        : new Set(symbolPool).size !== symbolPool.length ? '股票池中有重复代码。' : ''
    : ''
  const sizingOptions = sizingMode === 'inherit' ? {} : { sizing_mode: sizingMode, sizing_config: sizingConfig }
  const source = executionMode === 'intraday'
    ? id && validIntradayInput && !symbolPoolError ? { strategy_id: id, execution_mode: executionMode, entry_pct_equity: entryPctEquity, max_positions: maxPositions, cooldown_days: cooldownDays, ...sizingOptions, ...(minuteStrategy && symbolPool.length ? { symbols: symbolPool } : {}) } : null
    : kind === 'report' ? report ? { ...report, ...sizingOptions } : null : id ? { ...(kind === 'strategy' ? { strategy_id: id } : { candidate_id: id }), ...sizingOptions } : null
  return <Modal onClose={() => { if (!busy) onClose() }} closeOnBackdrop={!busy} ariaLabel="绑定策略参数快照" panelClassName="flex max-h-[88vh] w-[94vw] max-w-2xl flex-col overflow-hidden rounded-card border border-border bg-surface shadow-xl">
    <div className="min-h-0 space-y-4 overflow-y-auto p-5">
      <div className="flex items-center justify-between gap-3"><h3 className="text-sm font-semibold">{binding ? '重新绑定策略快照' : '绑定策略参数快照'}</h3><button className={button} onClick={onClose} disabled={busy} aria-label="关闭"><X className="h-4 w-4" /></button></div>
      <p className="text-[11px] leading-relaxed text-muted">买卖点从策略逐股执行结果读取；绑定后冻结策略参数，仓位设置可以单独调整并只影响之后的新买入。</p>
      <label className="block text-xs text-muted">执行模式<select aria-label="执行模式" className={input} value={executionMode} disabled={busy} onChange={e => {
        const mode = e.target.value as typeof executionMode
        setExecutionMode(mode)
        setKind(mode === 'intraday' ? 'strategy' : 'candidate')
        setSizingMode(mode === 'intraday' ? 'fixed' : 'inherit')
        setId('')
        setReport(null)
        reset()
      }}><option value="close">日线收盘确认</option><option value="intraday">盘中按策略跟单</option></select></label>
      {executionMode === 'intraday' && <div className="grid grid-cols-1 gap-3 rounded-card border border-border bg-base/40 p-3 sm:grid-cols-3">
        <label className="text-xs text-muted">每笔权益比例 (%)<input aria-label="每笔权益比例" className={input} type="number" min="0.01" max="100" step="0.1" value={entryPctEquity} disabled={busy} onChange={e => setEntryPctEquity(Number(e.target.value))} /></label>
        <label className="text-xs text-muted">最大持仓数<input aria-label="最大持仓数" className={input} type="number" min="1" max="50" step="1" value={maxPositions} disabled={busy} onChange={e => setMaxPositions(Number(e.target.value))} /></label>
        <label className="text-xs text-muted">买入冷却 (自然日)<input aria-label="买入冷却" className={input} type="number" min="0" step="1" value={cooldownDays} disabled={busy} onChange={e => setCooldownDays(Number(e.target.value))} /></label>
        <p className="text-[11px] leading-relaxed text-muted sm:col-span-3">日线策略按当日新鲜行情评估；分钟策略只读当日新鲜分钟K和报价，数据缺失或过期时等待，不回放历史信号。委托按新鲜行情提交市价模拟单。买入冷却按自然日计算；持仓止盈止损仍按快照风控执行。</p>
      </div>}
      <PositionSizingFields value={sizingMode} config={sizingConfig} allowInherit={executionMode === 'close' && kind !== 'strategy'} onChange={(mode, config) => { setSizingMode(mode); setSizingConfig(config); reset() }} disabled={busy} />
      <label className="block text-xs text-muted">参数来源<select aria-label="参数来源" className={input} value={kind} disabled={busy || executionMode === 'intraday'} onChange={e => { const nextKind = e.target.value as typeof kind; setKind(nextKind); setSizingMode(nextKind === 'strategy' ? 'fixed' : 'inherit'); setId(''); reset() }}>
        <option value="candidate">已保存的回测候选</option><option value="strategy">当前策略配置</option><option value="report">回测结果 / 配置 JSON</option>
      </select></label>
      {kind === 'candidate' && <label className="block text-xs text-muted">回测候选<select aria-label="回测候选" className={input} value={id} disabled={busy || candidates.isPending} onChange={e => { setId(e.target.value); reset() }}><option value="">{candidates.isPending ? '加载中…' : '请选择回测候选'}</option>{candidates.data?.items.filter(c => c.kind === 'strategy').map(c => <option value={c.id} key={c.id}>{c.name}</option>)}</select>{!candidates.isPending && !candidates.isError && !candidates.data?.items.some(c => c.kind === 'strategy') && <span className="mt-1 block">暂无候选，可在回测完成后保存候选，或选择其他来源。</span>}{candidates.isError && <span role="alert" className="text-danger">{candidates.error.message}</span>}</label>}
      {kind === 'strategy' && <label className="block text-xs text-muted">策略<select aria-label="策略" className={input} value={id} disabled={busy || strategies.isPending} onChange={e => { setId(e.target.value); reset() }}><option value="">{executionMode === 'intraday' ? '请选择 A 股盘中策略（日线或分钟）' : '请选择日线策略'}</option><StrategyOptions strategies={supportedExecutionStrategies(strategies.data?.presets ?? [], executionMode)} selected={[id]} /></select>{strategies.isError && <span role="alert" className="text-danger">{strategies.error.message}</span>}{executionMode === 'close' && <span className="mt-1 block">冻结已保存调参，仓位默认最多 10 仓、敞口 100%；精确复用回测请选回测候选或结果。</span>}</label>}
      {minuteStrategy && <label className="block text-xs text-muted">分钟实时股票池（可选，最多 20 只）
        <input aria-label="分钟实时股票池" className={input} value={symbolsText} disabled={busy} placeholder="例如：600000.SH, 000001.SZ" onChange={event => { setSymbolsText(event.target.value); reset() }} />
        <span className="mt-1 block text-[11px] leading-relaxed">留空使用全量分钟分区；若该数据源有延迟，状态会说明原因。填写代码时用已配置的普通分钟源拉取当日行情，适合有限标的池。</span>
        {symbolPoolError && <span role="alert" className="mt-1 block text-danger">{symbolPoolError}</span>}
      </label>}
      {kind === 'report' && <div className="space-y-2 text-xs"><label className="block text-muted">读取回测 JSON<input aria-label="读取回测 JSON" type="file" accept=".json,application/json" className={input} disabled={busy} onChange={async e => {
        const file = e.target.files?.[0]
        reset(); setReport(null)
        if (!file) return
        try { if (file.size > 16 * 1024 * 1024) throw new Error('文件超过 16 MB，请只保留 config 和 strategy_info'); setReport(sourceFromReport(JSON.parse(await file.text()))) } catch (e) { setError((e as Error).message) }
      }} /></label>{task?.result && !task.result.error && <button className={button} disabled={busy} onClick={() => { reset(); setReport(sourceFromReport(task.result)) }}>使用最近完成的回测结果</button>}{report && <div className="text-accent">已读取 {String(report.config?.strategy_id)}</div>}</div>}
      <button className={`${button} flex items-center gap-1 text-accent`} disabled={!source || busy} onClick={() => { if (source) { setPreview(null); previewM.mutate(source) } }}><FileInput className="h-3.5 w-3.5" />{previewM.isPending ? '核对中…' : '预览并核对参数'}</button>
      {preview && <SnapshotDetails preview={preview.value} />}
      {preview && <><label className="flex items-start gap-2 text-[11px] leading-relaxed text-muted"><input type="checkbox" className="mt-0.5" checked={disableLegacy} disabled={busy} onChange={e => setDisableLegacy(e.target.checked)} />绑定时停用本账户的旧事件跟单规则，避免两套来源重复下单。</label><p className="text-[11px] text-muted">{leaderBoardCount(preview.value.snapshot) ? '打板退出保护复用策略专属判定；本绑定不启用通用模拟盘止盈止损。' : '实际仓位始终受策略上限、账户敞口、可用资金和持仓数约束。'}</p></>}
    </div>
    {(preview || error) && <div className="shrink-0 space-y-2 border-t border-border bg-surface px-5 py-3">
      {error && <div role="alert" className="rounded-btn bg-danger/10 p-2 text-xs text-danger">{error}</div>}
      {preview && <button className="w-full rounded-btn bg-accent px-3 py-2 text-xs font-medium text-white disabled:opacity-40" disabled={busy} onClick={() => bindM.mutate()}>{bindM.isPending ? '绑定中…' : '确认参数并启用跟单'}</button>}
    </div>}
  </Modal>
}

export function StrategyExecutionPanel({ account }: { account: string }) {
  const qc = useQueryClient()
  const query = useQuery({ queryKey: executionKey(account), queryFn: () => executionApi.state(account), refetchInterval: 15_000, retry: false })
  const [open, setOpen] = useState(false)
  const binding = query.data?.binding
  const toggle = useMutation({ mutationFn: () => executionApi.enabled(account, !binding?.enabled), onSuccess: data => {
    qc.setQueryData(executionKey(account), data)
    void qc.invalidateQueries({ queryKey: executionListKey })
  } })
  const [sizingOpen, setSizingOpen] = useState(false)
  const sizing = useMutation({
    mutationFn: ({ mode, config, revision }: { mode: PositionSizingMode; config: PositionSizingConfig; revision: string }) => executionApi.sizing(account, mode, config, revision),
    onSuccess: async data => {
      qc.setQueryData(executionKey(account), data)
      await qc.invalidateQueries({ queryKey: executionListKey })
      setSizingOpen(false)
    },
  })
  const lastOrder = binding?.events.find(e => e.order_id)?.order_id
  const executionStamp = `${binding?.last_bar ?? ''}|${lastOrder ?? ''}`
  const observedOrder = useRef<string | undefined>()
  useEffect(() => {
    if (executionStamp !== '|' && executionStamp !== observedOrder.current) {
      observedOrder.current = executionStamp
      void qc.invalidateQueries({ queryKey: QK.paperOrders(account) })
      void qc.invalidateQueries({ queryKey: QK.paperOverview(account) })
      void qc.invalidateQueries({ queryKey: QK.paperCompare })
    }
  }, [executionStamp, account, qc])
  return <section className="space-y-3 rounded-card border border-accent/25 bg-surface p-4" aria-label="策略买卖点跟单">
    <div className="flex flex-wrap items-center justify-between gap-2"><h3 className="flex items-center gap-1.5 text-sm font-medium"><SlidersHorizontal className="h-4 w-4 text-accent" />策略买卖点跟单</h3><button className={button} disabled={query.isPending || query.isError} onClick={() => setOpen(true)}>{binding ? '重新绑定' : '绑定参数快照'}</button></div>
    {query.isPending && <p className="text-xs text-muted">读取跟单状态…</p>}
    {query.isError && <div role="alert" className="text-xs text-danger">{query.error.message}<button className={`${button} ml-2`} onClick={() => query.refetch()}>重试</button></div>}
    {!query.isPending && !query.isError && !binding && <p className="text-[11px] leading-relaxed text-muted">绑定回测配置，按策略买点开仓、卖点平仓。直接读取逐股信号，支持多标的同时触发，运行不依赖页面保持打开。</p>}
    {binding && <>
      <div className="flex items-start justify-between gap-2"><div className="min-w-0"><div className="truncate text-xs font-medium">{binding.snapshot.name} · {executionStatusLabel(binding)}</div><p className="mt-1 text-[11px] leading-relaxed text-muted">{binding.message}</p>{!leaderBoardCount(binding.snapshot) && binding.risk_message && <p className="mt-1 text-[11px] text-muted">{binding.risk_message}</p>}</div><button className={`${button} flex shrink-0 items-center gap-1`} disabled={toggle.isPending} onClick={() => toggle.mutate()}>{binding.enabled ? <Pause className="h-3 w-3" /> : <Play className="h-3 w-3" />}{binding.enabled ? '暂停' : '恢复'}</button></div>
      <div className="text-[10px] text-muted">最近处理信号日：{binding.last_bar || '尚未处理'} · 快照 {binding.revision.slice(0, 10)}</div>
      <details open={sizingOpen} onToggle={event => setSizingOpen((event.currentTarget as HTMLDetailsElement).open)}>
        <summary className="cursor-pointer text-xs text-accent">调整买入仓位</summary>
        <ExistingSizingEditor binding={binding} busy={sizing.isPending} onSave={value => sizing.mutate({ ...value, revision: binding.revision })} />
        {sizing.isError && <p role="alert" className="mt-2 text-xs text-danger">{sizing.error.message}</p>}
      </details>
      <details><summary className="cursor-pointer text-xs text-accent">参数与差异</summary><div className="mt-2"><SnapshotDetails preview={binding} /></div></details>
      <p className="text-[10px] leading-relaxed text-muted">请勿在本账户手动下单或启用旧规则；检测到其他来源委托会暂停跟单。暂停不撤销已有委托，请在订单列表处理。</p>
      <details><summary className="cursor-pointer text-xs text-muted">最近执行记录 ({binding.events.length})</summary><div className="mt-2 max-h-44 space-y-2 overflow-y-auto text-[10px] text-muted">{!binding.events.length && <div>暂无委托决策</div>}{binding.events.map((e, i) => <div key={`${e.at}-${i}`} className="break-words">{e.at.slice(5, 19).replace('T', ' ')} · {e.symbol} · {e.side === 'buy' ? '买入' : '卖出'} · {reasonLabels[e.reason] || e.reason} · {e.message}</div>)}</div></details>
    </>}
    {toggle.isError && <p role="alert" className="text-xs text-danger">{toggle.error.message}</p>}
    {open && <BindingDialog key={account} account={account} binding={binding ?? null} onClose={() => setOpen(false)} />}
  </section>
}

function ExistingSizingEditor({ binding, busy, onSave }: {
  binding: ExecutionBinding
  busy: boolean
  onSave: (value: { mode: PositionSizingMode; config: PositionSizingConfig }) => void
}) {
  const [mode, setMode] = useState<PositionSizingMode>(() => snapshotSizingMode(binding.snapshot))
  const [config, setConfig] = useState<PositionSizingConfig>(() => binding.snapshot.sizing_config ?? defaultSizingConfig())
  const [dirty, setDirty] = useState(false)
  return <div className="mt-3 space-y-3">
    <PositionSizingFields value={mode} config={config} disabled={busy} compact onChange={(nextMode, nextConfig) => { if (nextMode !== 'inherit') setMode(nextMode); setConfig(nextConfig); setDirty(true) }} />
    <button type="button" className={`${button} text-accent`} disabled={busy || !dirty} onClick={() => onSave({ mode, config })}>
      {busy ? '保存中…' : '保存仓位设置'}
    </button>
    <p className="text-[10px] leading-relaxed text-muted">调整只应用于后续买入，不改变现有持仓、委托和出场规则。旧绑定按原固定比例处理。</p>
  </div>
}
