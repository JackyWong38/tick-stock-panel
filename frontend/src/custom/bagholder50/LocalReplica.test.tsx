// @vitest-environment jsdom
import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { api, type Bagholder50LocalBuildDetail, type Bagholder50LocalStatus } from '@/lib/api'
import { Bagholder50LocalReplica } from './LocalReplica'

vi.mock('./HistoryChart', () => ({ Bagholder50HistoryChart: () => <div data-testid="local-chart" /> }))
vi.mock('@/custom/tivelo/viewModel', () => ({ downloadFile: vi.fn() }))

const names = ['daily', 'adj_factor', 'daily_basic', 'stk_limit', 'moneyflow', 'top_list', 'stock_basic', 'namechange', 'trade_cal'] as const
const build = { id: 'a'.repeat(32), created_at: '2026-12-16T12:00:00Z', start: '2016-01-04', end: '2016-01-07' }
const status: Bagholder50LocalStatus = {
  tables: names.map(name => ({ name, format: null, partitions: 0 })),
  token_configured: false,
  external_data_configured: false,
  job: null,
  builds: [],
  fetch_manifest: null,
}
const buildDetail: Bagholder50LocalBuildDetail = {
  build,
  dates: ['2016-01-04', '2016-01-05', '2016-01-06', '2016-01-07'],
  points: [{ date: '2016-01-07', open: 1000, close: 1010, cum_return: 0.01, drawdown: 0 }],
  daily_returns: [{ signal_date: '2016-01-05', entry_date: '2016-01-06', exit_date: '2016-01-07', long_return: 0.01, turnover: 0.5 }],
  metadata: {}, manifest: {}, files: ['selection.csv', 'manifest.json'],
}
let host: HTMLDivElement
let root: Root
let queryClient: QueryClient

beforeEach(() => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true })
  host = document.createElement('div')
  document.body.append(host)
  root = createRoot(host)
  queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  vi.spyOn(api, 'bagholder50LocalStatus').mockResolvedValue(status)
  vi.spyOn(api, 'bagholder50LocalDownload').mockResolvedValue({
    id: 'job-1', kind: 'download', status: 'running', started_at: '2026-12-16T12:00:00Z', finished_at: null, message: '下载已启动', build_id: null,
  })
  vi.spyOn(api, 'bagholder50LocalImport').mockResolvedValue({ table: 'daily', rows: 1 })
  vi.spyOn(api, 'bagholder50LocalBuild').mockResolvedValue({
    id: 'build-job', kind: 'build', status: 'running', started_at: '2026-12-16T12:00:00Z', finished_at: null, message: '构建已启动', build_id: null,
  })
  vi.spyOn(api, 'bagholder50LocalBuildDetail').mockResolvedValue(buildDetail)
  vi.spyOn(api, 'bagholder50LocalSelection').mockResolvedValue({
    signal_date: '2016-01-07',
    items: [{ ts_code: '000001.SZ', rank: 1, score: 0.99, price_chase_20: 0.9, turn_spike: 0.8, toplist_cnt_20: 0.7, elg_net_20: 0.6 }],
  })
  vi.spyOn(api, 'bagholder50LocalScores').mockResolvedValue({
    signal_date: '2016-01-07', total: 1, items: [{ ts_code: '000001.SZ', name: '平安银行', rank: 1, score: 0.99 }],
  })
})

afterEach(async () => {
  await act(async () => root.unmount())
  queryClient.clear()
  host.remove()
  vi.restoreAllMocks()
})

async function renderReplica() {
  await act(async () => {
    root.render(<QueryClientProvider client={queryClient}><Bagholder50LocalReplica /></QueryClientProvider>)
  })
  await act(async () => { await new Promise(resolve => setTimeout(resolve, 20)) })
}

it('submits an all-table Tushare download with the entered token', async () => {
  await renderReplica()
  const tokenInput = host.querySelector('input[type="password"]') as HTMLInputElement
  await act(async () => {
    const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')?.set
    setter?.call(tokenInput, 'secret-token')
    tokenInput.dispatchEvent(new Event('input', { bubbles: true }))
  })
  const downloadButton = Array.from(host.querySelectorAll('button')).find(button => button.textContent?.includes('下载数据'))
  await act(async () => (downloadButton as HTMLButtonElement).click())
  expect(api.bagholder50LocalDownload).toHaveBeenCalledWith(expect.objectContaining({
    start: '2015-05-01', tables: [], force: false, token: 'secret-token',
  }))
})

it('opens a prior build and renders its factor and full-universe results', async () => {
  vi.mocked(api.bagholder50LocalStatus).mockResolvedValue({ ...status, builds: [build] })
  await renderReplica()
  await act(async () => { await new Promise(resolve => setTimeout(resolve, 120)) })
  expect(api.bagholder50LocalBuildDetail).toHaveBeenCalledWith(build.id)
  expect(api.bagholder50LocalSelection).toHaveBeenCalledWith(build.id, '2016-01-07')
  expect(api.bagholder50LocalScores).toHaveBeenCalledWith(build.id, '', 0)
  expect(host.textContent).toContain('Top50 名单')
  expect(host.textContent).toContain('构建区间末日全市场排序')
  expect(host.textContent).toContain('信号日')
})
