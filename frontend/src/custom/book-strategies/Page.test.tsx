// @vitest-environment jsdom
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { act } from 'react'
import { createRoot } from 'react-dom/client'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { api } from '@/lib/api'
import { BookStrategiesPage } from './Page'
import { CATALOG } from './catalog'
import extension from './extension'

vi.mock('@/lib/api', () => ({
  api: {
    screenerStrategies: vi.fn(), strategyPoolSnapshot: vi.fn(), screenerRunPreset: vi.fn(),
    monitorRulesList: vi.fn(), monitorRuleSave: vi.fn(),
  },
}))
vi.mock('@/extensions/stockPreview', () => ({ openStockPreview: vi.fn() }))
vi.mock('./BehaviorReview', () => ({ BehaviorReview: () => <p>行为复盘工具</p> }))
vi.mock('./WealthPlan', () => ({ WealthPlan: () => <p>指数配置工具</p> }))

const daily = 'book_tactics_c1_keypoint_daily'
const minute = 'book_tactics_c2_opening_gap_30m'
let host: HTMLDivElement
let root: ReturnType<typeof createRoot>
let query: QueryClient

beforeEach(() => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true })
  host = document.createElement('div')
  document.body.append(host)
  root = createRoot(host)
  query = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const presets = [daily, minute].map(id => ({
    id, name: id, description: '', source: 'custom',
  })) as Awaited<ReturnType<typeof api.screenerStrategies>>['presets']
  vi.mocked(api.screenerStrategies).mockResolvedValue({ presets, load_errors: undefined, legacy_migration: undefined })
  vi.mocked(api.strategyPoolSnapshot).mockResolvedValue({ pool: [], groups: [], meta: {}, revision: 1 })
})

afterEach(async () => {
  await act(async () => root.unmount())
  query.clear()
  host.remove()
  vi.resetAllMocks()
})

async function mount(path = '/book-strategies') {
  await act(async () => root.render(<MemoryRouter initialEntries={[path]}><QueryClientProvider client={query}>
    <BookStrategiesPage />
  </QueryClientProvider></MemoryRouter>))
}

function tab(id: string) {
  return host.querySelector<HTMLButtonElement>(`#book-tab-${id}`)!
}

async function waitFor(predicate: () => boolean) {
  for (let i = 0; i < 20 && !predicate(); i += 1) {
    await act(async () => { await new Promise(resolve => setTimeout(resolve, 10)) })
  }
  expect(predicate()).toBe(true)
}

it('keeps all three catalogs and opens a deep-linked tab without market requests', async () => {
  expect(extension.routes?.[0].path).toBe('/book-strategies')
  expect(Object.values(CATALOG).map(sections => sections.flatMap(([, rules]) => rules).length)).toEqual([38, 35, 30])
  await mount('/book-strategies?tab=index')
  expect(tab('index').getAttribute('aria-selected')).toBe('true')
  expect(host.textContent).toContain('指数配置工具')
  expect(api.screenerStrategies).not.toHaveBeenCalled()
  await act(async () => tab('index').dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowRight', bubbles: true })))
  expect(tab('behavior').getAttribute('aria-selected')).toBe('true')
  expect(host.textContent).toContain('行为复盘工具')
  expect(document.activeElement).toBe(tab('behavior'))
})

it('runs only the selected tactical scan using its own timeframe', async () => {
  vi.mocked(api.screenerRunPreset).mockResolvedValue({
    as_of: '2026-12-04', strategy: minute, total: 1, elapsed_ms: 12, rows: [{ symbol: '600000.SH', name: '样本股票' }],
  })
  await mount()
  const findRun = () => host.querySelector<HTMLButtonElement>('[aria-label="扫描开盘 30 分钟突破"]')
  await waitFor(() => findRun()?.disabled === false)
  expect(api.screenerRunPreset).not.toHaveBeenCalled()
  await act(async () => findRun()!.click())
  await waitFor(() => host.textContent?.includes('样本股票') ?? false)
  expect(api.screenerRunPreset).toHaveBeenCalledExactlyOnceWith(minute, undefined, undefined, undefined, 'stock', '1m')
  expect(host.textContent).toContain('2026-12-04')
  expect(host.textContent).toContain('命中 1 只')
})

it('creates an independent raw-price alert only after explicit confirmation', async () => {
  vi.mocked(api.screenerRunPreset).mockResolvedValue({
    as_of: '2026-12-04', strategy: minute, total: 1, elapsed_ms: 12,
    rows: [{ symbol: '600000.SH', name: '样本股票', protection_price: 10.5172 }],
  })
  vi.mocked(api.monitorRulesList).mockResolvedValue({ rules: [] })
  vi.mocked(api.monitorRuleSave).mockImplementation(async rule => ({ ok: true, rule }))
  await mount()
  const scan = () => host.querySelector<HTMLButtonElement>('[aria-label="扫描开盘 30 分钟突破"]')
  await waitFor(() => scan()?.disabled === false)
  await act(async () => scan()!.click())
  const remind = () => host.querySelector<HTMLButtonElement>('[aria-label="为样本股票添加出场提醒"]')
  await waitFor(() => !!remind())
  await act(async () => remind()!.click())
  const dialog = () => host.querySelector<HTMLElement>('[role="dialog"]')!
  const save = () => [...dialog().querySelectorAll('button')].find(button => button.textContent === '启用提醒')
  await waitFor(() => save()?.disabled === false)
  const price = dialog().querySelector<HTMLInputElement>('input')!
  expect(price.value).toBe('')
  expect(dialog().textContent).toContain('10.5172（前复权）')
  expect(api.monitorRuleSave).not.toHaveBeenCalled()
  await act(async () => save()!.click())
  expect(api.monitorRuleSave).not.toHaveBeenCalled()
  await act(async () => {
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')!.set!.call(price, '10.25')
    price.dispatchEvent(new Event('input', { bubbles: true }))
  })
  await act(async () => save()!.click())
  await waitFor(() => dialog().textContent?.includes('提醒已启用') ?? false)
  expect(api.monitorRuleSave).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({
    id: 'book_exit_600000_sh_stop', symbols: ['600000.SH'], type: 'price',
    conditions: [{ field: 'raw_close', op: '<=', value: 10.25 }],
  }))
  expect(save()).toBeUndefined()
})

it('starts the stop at the strategy raw protection while leaving the profit target blank', async () => {
  vi.mocked(api.screenerRunPreset).mockResolvedValue({
    as_of: '2026-12-04', strategy: minute, total: 1, elapsed_ms: 12,
    rows: [{ symbol: '600000.SH', name: '样本股票', protection_price: 8, raw_protection_price: 10, protection_basis: '本次整理区间' }],
  })
  vi.mocked(api.monitorRulesList).mockResolvedValue({ rules: [] })
  await mount()
  const scan = () => host.querySelector<HTMLButtonElement>('[aria-label="扫描开盘 30 分钟突破"]')
  await waitFor(() => scan()?.disabled === false)
  await act(async () => scan()!.click())
  const remind = () => host.querySelector<HTMLButtonElement>('[aria-label="为样本股票添加出场提醒"]')
  await waitFor(() => !!remind())
  await act(async () => remind()!.click())
  const panel = host.querySelector<HTMLElement>('[role="dialog"]')!
  const input = () => panel.querySelector<HTMLInputElement>('input')!
  expect(input().value).toBe('10')
  expect(panel.textContent).toContain('本次整理区间')
  expect(api.monitorRuleSave).not.toHaveBeenCalled()
  const type = panel.querySelector<HTMLSelectElement>('select')!
  await act(async () => {
    type.value = 'target'
    type.dispatchEvent(new Event('change', { bubbles: true }))
  })
  expect(input().value).toBe('')
})
