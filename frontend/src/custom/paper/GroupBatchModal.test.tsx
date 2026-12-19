// @vitest-environment jsdom
import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { GroupBatchModal } from './GroupBatchModal'
import { executionApi, type GroupBatchOptions, type GroupBatchPreview } from './executionClient'
import { useStrategyPool } from '@/lib/useStrategyPool'
import { defaultSizingConfig } from './PositionSizingFields'

vi.mock('@/lib/useStrategyPool', () => ({ useStrategyPool: vi.fn() }))
vi.mock('./executionClient', async importOriginal => ({ ...await importOriginal<typeof import('./executionClient')>(), executionApi: {
  groupPreview: vi.fn(), groupCreate: vi.fn(),
} }))

const defaults = { cash: '250000', commissionWan: '2.5', stampQian: '1', slippageBps: '4' }
const preview: GroupBatchPreview = {
  group_id: 'group-a', group_name: '趋势策略', revision: 'review-1', rows: [
    { strategy_id: 'alpha', name: '策略甲', account_name: '趋势策略 · 策略甲', status: 'ready' },
    { strategy_id: 'beta', name: '策略乙', account_name: '趋势策略 · 策略乙', status: 'unsupported', reason: '该策略暂不支持盘中执行' },
    { strategy_id: 'gamma', name: '策略丙', account_name: '趋势策略 · 策略丙', status: 'existing', reason: '已存在同策略账户' },
  ],
}
const options: GroupBatchOptions = {
  group_id: 'group-a', initial_cash: 250000, commission_pct: 0.00025,
  stamp_tax_pct: 0.001, slippage_bps: 4, execution_mode: 'intraday',
  sizing_mode: 'fixed', sizing_config: defaultSizingConfig(),
  max_positions: 5, entry_pct_equity: 50, cooldown_days: 5,
}

let host: HTMLDivElement
let root: Root
let qc: QueryClient
let onClose: ReturnType<typeof vi.fn>
let onCreated: ReturnType<typeof vi.fn>
beforeEach(() => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true })
  vi.mocked(useStrategyPool).mockReturnValue({
    groups: [{ id: 'group-a', name: '趋势策略' }],
    archivedIds: ['archived'],
    metaMap: new Map([
      ['alpha', { group: 'group-a', archived: false, archived_at: null, added_at: null }],
      ['beta', { group: 'group-a', archived: false, archived_at: null, added_at: null }],
      ['gamma', { group: 'group-a', archived: false, archived_at: null, added_at: null }],
      ['archived', { group: 'group-a', archived: true, archived_at: null, added_at: null }],
    ]),
    isLoading: false, isError: false,
  } as ReturnType<typeof useStrategyPool>)
  vi.mocked(executionApi.groupPreview).mockResolvedValue(preview)
  vi.mocked(executionApi.groupCreate).mockResolvedValue({ created: [{ account: 'acct-a', name: '趋势策略 · 策略甲', strategy_id: 'alpha' }] })
  onClose = vi.fn()
  onCreated = vi.fn()
  host = document.createElement('div'); document.body.append(host)
  root = createRoot(host)
  qc = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })
})
afterEach(async () => { await act(async () => root.unmount()); qc.clear(); host.remove(); vi.clearAllMocks() })
async function flush() { await act(async () => { await new Promise(resolve => setTimeout(resolve, 20)) }) }
async function render() {
  await act(async () => root.render(<QueryClientProvider client={qc}><GroupBatchModal defaults={defaults} onClose={onClose} onCreated={onCreated} /></QueryClientProvider>))
  await flush()
}
function button(text: string) { return [...document.querySelectorAll('button')].find(item => item.textContent === text)! }
async function click(text: string) { await act(async () => button(text).click()); await flush() }
async function select(label: string, value: string) {
  const element = document.querySelector(`select[aria-label="${label}"]`) as HTMLSelectElement
  await act(async () => { element.value = value; element.dispatchEvent(new Event('change', { bubbles: true })) })
  await flush()
}

it('previews every strategy status and creates only from the reviewed revision', async () => {
  await render()
  expect(document.body.textContent).toContain('分钟策略仅使用当日新鲜分钟K与报价')
  await select('策略分组', 'group-a')
  await select('买入仓位模式', 'score_tier')
  expect(document.body.textContent).toContain('4 个组内策略记录')
  await click('预览批量创建')
  expect(executionApi.groupPreview).toHaveBeenCalledWith({ ...options, sizing_mode: 'score_tier' })
  expect(document.body.textContent).toContain('可创建 1')
  expect(document.body.textContent).toContain('不支持 1')
  expect(document.body.textContent).toContain('已有账户 1')
  expect(document.body.textContent).toContain('该策略暂不支持盘中执行')
  await click('确认创建 1 个模拟账户')
  expect(executionApi.groupCreate).toHaveBeenCalledWith({ ...options, sizing_mode: 'score_tier' }, 'review-1')
  expect(onCreated).toHaveBeenCalledWith(1)
})

it('invalidates the reviewed batch when any input changes', async () => {
  await render()
  await select('策略分组', 'group-a')
  await click('预览批量创建')
  const cash = document.querySelector('input[aria-label="初始资金"]') as HTMLInputElement
  await act(async () => {
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')!.set!.call(cash, '300000')
    cash.dispatchEvent(new Event('input', { bubbles: true }))
  })
  await flush()
  expect(button('确认创建 1 个模拟账户')).toBeUndefined()
})

it('omits intraday-only settings for close mode and reports preview failures', async () => {
  await render()
  await select('策略分组', 'group-a')
  vi.mocked(executionApi.groupPreview).mockRejectedValueOnce(new Error('预览服务暂不可用'))
  await click('预览批量创建')
  expect(document.querySelector('[role="alert"]')?.textContent).toContain('预览服务暂不可用')

  await select('执行模式', 'close')
  await click('预览批量创建')
  expect(executionApi.groupPreview).toHaveBeenLastCalledWith({
    group_id: 'group-a', initial_cash: 250000, name_prefix: undefined,
    commission_pct: 0.00025, stamp_tax_pct: 0.001, slippage_bps: 4, execution_mode: 'close',
    sizing_mode: 'fixed', sizing_config: defaultSizingConfig(),
  })
})

it('does not submit twice while batch creation is pending', async () => {
  await render()
  await select('策略分组', 'group-a')
  await click('预览批量创建')
  let finish!: (value: { created: Array<{ account: string; name: string; strategy_id: string }> }) => void
  vi.mocked(executionApi.groupCreate).mockReturnValueOnce(new Promise(resolve => { finish = resolve }))
  const confirm = button('确认创建 1 个模拟账户')
  await act(async () => { confirm.click(); confirm.click() })
  expect(executionApi.groupCreate).toHaveBeenCalledTimes(1)
  await act(async () => finish({ created: [{ account: 'acct-a', name: '策略甲', strategy_id: 'alpha' }] }))
  await flush()
  expect(onCreated).toHaveBeenCalledTimes(1)
})
