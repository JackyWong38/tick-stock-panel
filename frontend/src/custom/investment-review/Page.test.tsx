// @vitest-environment jsdom
import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { api } from '@/lib/api'
import { InvestmentReviewPage } from './Page'
import extension from './extension'
import type { InvestmentEvaluation } from './types'

vi.mock('@/lib/api', () => ({ api: {
  investmentFrameworks: vi.fn(), investmentEvaluation: vi.fn(), investmentCommentary: vi.fn(),
  supplementInvestmentEvidence: vi.fn(), futuResearch: vi.fn(),
} }))
vi.mock('@/components/financials/StockFinancialSearch', () => ({
  StockFinancialSearch: ({ onSelect }: { onSelect: (code: string) => void }) => <button type="button" onClick={() => onSelect('600000.SH')}>选择样本</button>,
}))
vi.mock('@/components/financials/MarkdownRenderer', () => ({ MarkdownRenderer: ({ content }: { content: string }) => <p>{content}</p> }))

const evaluation: InvestmentEvaluation = {
  symbol: '600000.SH', name: '样本证券', asset_type: 'stock', evaluated_at: '2026-12-04T10:00:00+08:00',
  as_of: '2026-12-03', financial_as_of: null, price_basis: '本地前复权日线', disclaimer: '研究核对',
  frameworks: [{ id: 'marks', title: '风险与周期', status: 'mixed', summary: '上涨与回撤并存',
    evidence: [{ id: 'drawdown', label: '回撤', value: -12.5, unit: '%', status: 'negative', basis: '近 60 个交易日', as_of: '2026-12-03', detail: '关注回撤' }],
    missing: ['需要行业周期证据'],
  }],
}
let host: HTMLElement
let root: Root
let qc: QueryClient

beforeEach(() => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true })
  host = document.createElement('div')
  document.body.append(host)
  root = createRoot(host)
  qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  vi.mocked(api.investmentFrameworks).mockResolvedValue({ frameworks: [{
    id: 'marks', title: '风险与周期', book: '投资最重要的事', focus: '检查下行风险', source_url: 'https://cup.columbia.edu/', applies_to: { stock: true, etf: true },
  }] })
  vi.mocked(api.investmentEvaluation).mockResolvedValue(evaluation)
})

afterEach(async () => {
  await act(async () => root.unmount())
  qc.clear()
  host.remove()
  vi.resetAllMocks()
})

function button(name: string) {
  return [...host.querySelectorAll('button')].find(node => node.textContent === name)!
}

async function flush() { await act(async () => { await new Promise(resolve => setTimeout(resolve, 20)) }) }

async function render(route: string) {
  await act(async () => root.render(<MemoryRouter initialEntries={[route]}>
    <QueryClientProvider client={qc}><InvestmentReviewPage /></QueryClientProvider>
  </MemoryRouter>))
  await flush()
}

it('reads evidence from a deep link and sends just the ticker on explicit AI request', async () => {
  vi.mocked(api.investmentCommentary).mockResolvedValue({ symbol: evaluation.symbol, commentary: '公开证据点评', as_of: '2026-12-03', evaluated_at: evaluation.evaluated_at })
  await render('/investment-review?symbol=600000.SH')
  expect(extension.routes?.[0].path).toBe('/investment-review')
  expect(api.investmentEvaluation).toHaveBeenCalledWith('600000.SH', expect.any(AbortSignal))
  expect(host.textContent).toContain('需要行业周期证据')
  expect(host.textContent).toContain('-12.5%')
  expect(api.investmentCommentary).not.toHaveBeenCalled()
  expect(api.supplementInvestmentEvidence).not.toHaveBeenCalled()
  await act(async () => button('生成 AI 点评').click())
  await flush()
  expect(vi.mocked(api.investmentCommentary).mock.calls).toEqual([['600000.SH']])
  expect(host.textContent).toContain('公开证据点评')
})

it('starts with book references, then shows a retryable error for an unavailable ticker', async () => {
  vi.mocked(api.investmentEvaluation).mockRejectedValueOnce(new Error('标的暂不可用'))
  await render('/investment-review')
  expect(host.textContent).toContain('参考书目与核对方向')
  expect(api.investmentEvaluation).not.toHaveBeenCalled()
  await act(async () => button('选择样本').click())
  await flush()
  expect(host.querySelector('[role="alert"]')?.textContent).toContain('标的暂不可用')
  await act(async () => button('重试').click())
  await flush()
  expect(host.textContent).toContain('上涨与回撤并存')
})

it('keeps optional data lookup opt-in and includes the supplemented evidence mode in AI requests', async () => {
  vi.mocked(api.supplementInvestmentEvidence).mockResolvedValue({ ...evaluation, financial_as_of: '2026-10-27', financial_source: '已配置财务源（单标的补查）' })
  vi.mocked(api.investmentCommentary).mockResolvedValue({ symbol: evaluation.symbol, commentary: '补查后的点评', as_of: evaluation.as_of, evaluated_at: evaluation.evaluated_at })
  await render('/investment-review?symbol=600000.SH')
  expect(api.supplementInvestmentEvidence).not.toHaveBeenCalled()
  await act(async () => button('补查公开资料').click())
  await flush()
  expect(api.supplementInvestmentEvidence).toHaveBeenCalledWith('600000.SH')
  expect(host.textContent).toContain('单标的补查')
  await act(async () => button('生成 AI 点评').click())
  await flush()
  expect(api.investmentCommentary).toHaveBeenCalledWith('600000.SH', true)
})

it('queries Futu only on demand and renders independent research availability', async () => {
  vi.mocked(api.futuResearch).mockResolvedValue({ symbol: '600000.SH', research: {
    analyst_consensus: { provider: 'futu_opend', status: 'available', provider_time: '2026-12-03', data: { rating: 4, total: 10, average: 19.5, buy: 62.5 } },
    analyst_ratings: { provider: 'futu_opend', status: 'unsupported_market', error: '该接口支持美股正股和 REIT。' },
    morningstar_report: { provider: 'futu_opend', status: 'entitlement_missing', error: '账号暂无此研报权限' },
  } })
  await render('/investment-review?symbol=600000.SH')
  expect(api.futuResearch).not.toHaveBeenCalled()
  await act(async () => button('查询富途').click())
  await flush()
  expect(api.futuResearch).toHaveBeenCalledWith('600000.SH', expect.anything())
  expect(host.textContent).toContain('62.5%')
  expect(host.textContent).toContain('19.5')
  expect(host.textContent).toContain('账号暂无此研报权限')
  expect(host.textContent).toContain('该接口支持美股正股和 REIT')
  expect(api.investmentCommentary).not.toHaveBeenCalled()
})
