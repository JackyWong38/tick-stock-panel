// @vitest-environment jsdom
import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { StrategyExecutionPanel } from './StrategyExecutionPanel'
import { executionApi, type ExecutionPreview } from './executionClient'
import { api, type StrategyDetail } from '@/lib/api'

vi.mock('@/lib/api', () => ({ api: {
  screenerStrategies: vi.fn(async () => ({ presets: [{
    id: 'leader_board_1_to_2', name: '一进二 · 竞价确认打板', asset_types: ['stock'],
    timeframes: ['1m'], research_only: false, execution_backend: 'minute_filter',
  }] })),
  backtestCandidates: vi.fn(async () => ({ items: [] })),
} }))
vi.mock('@/lib/backtestTask', () => ({ useBacktestTask: () => null }))
vi.mock('./executionClient', async importOriginal => ({ ...await importOriginal<typeof import('./executionClient')>(), executionApi: {
  state: vi.fn(), preview: vi.fn(), bind: vi.fn(), enabled: vi.fn(),
} }))

const preview = {
  revision: 'b'.repeat(64),
  differences: ['单笔权益比例取用户设置与策略上限较小值，当前最多 2%；账户总敞口最多 5%。'],
  snapshot: {
    strategy_id: 'leader_board_1_to_2', name: '一进二 · 竞价确认打板', source: '当前策略配置',
    params: {}, overrides: { entry_signals: [], exit_signals: [], stop_loss: 0.04 }, symbols: null,
    timeframe: '1m', max_positions: 5, max_exposure_pct: 0.05, position_sizing: 'equal',
    initial_capital: 100_000, fees: { commission_pct: 0.00025, stamp_tax_pct: 0.001, slippage_bps: 5 },
    execution_mode: 'intraday', entry_fill: 'leader_limit', exit_fill: 'leader_limit',
    entry_pct_equity: 2, cooldown_days: 5, paper_leader_board: 1,
  },
} as unknown as ExecutionPreview

let host: HTMLDivElement
let root: Root
let qc: QueryClient
beforeEach(() => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true })
  vi.mocked(api.screenerStrategies).mockResolvedValue({ presets: [{
    id: 'leader_board_1_to_2', name: '一进二 · 竞价确认打板', asset_types: ['stock'],
    timeframes: ['1m'], research_only: false, execution_backend: 'minute_filter',
  }] as StrategyDetail[], load_errors: [], legacy_migration: undefined })
  vi.mocked(executionApi.state).mockResolvedValue({ binding: null })
  vi.mocked(executionApi.preview).mockResolvedValue(preview)
  host = document.createElement('div'); document.body.append(host)
  root = createRoot(host)
  qc = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })
})
afterEach(async () => { await act(async () => root.unmount()); qc.clear(); host.remove(); vi.clearAllMocks() })
async function flush() { await act(async () => { await new Promise(r => setTimeout(r, 20)) }) }
async function render() {
  await act(async () => root.render(<QueryClientProvider client={qc}><StrategyExecutionPanel account="account-a" /></QueryClientProvider>))
  await flush()
}
function button(text: string) { return [...document.querySelectorAll('button')].find(item => item.textContent === text)! }
async function click(text: string) { await act(async () => button(text).click()); await flush() }
async function select(label: string, value: string) {
  const element = document.querySelector(`select[aria-label="${label}"]`) as HTMLSelectElement
  await act(async () => { element.value = value; element.dispatchEvent(new Event('change', { bubbles: true })) })
  await flush()
}

it('shows leader limit fills, bounded sizing, and strategy exits without generic risk fields', async () => {
  await render()
  await click('绑定参数快照')
  await select('执行模式', 'intraday')
  expect(document.querySelector('select[aria-label="策略"]')?.textContent).toContain('一进二')
  await select('策略', 'leader_board_1_to_2')
  await click('预览并核对参数')

  expect(document.body.textContent).toContain('打板策略限价委托')
  expect(document.body.textContent).toContain('单笔最多权益的 2%')
  expect(document.body.textContent).toContain('账户敞口最多 5%')
  expect(document.body.textContent).toContain('每日新开最多 2 只、同题材最多 1 只')
  expect(document.body.textContent).toContain('出场保护复用打板策略专属判定')
  expect(document.body.textContent).not.toContain('完整参数、过滤、评分与风控')

  const summary = [...document.querySelectorAll('summary')].find(item => item.textContent === '完整策略参数、过滤与评分')!
  await act(async () => summary.click())
  await flush()
  expect(document.body.textContent).not.toContain('"stop_loss"')
})
