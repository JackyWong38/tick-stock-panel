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
  StockFinancialSearch: ({ onSelect }: { onSelect: (code: string) => void }) => <>
    <button type="button" onClick={() => onSelect('600000.SH')}>选择样本</button>
    <button type="button" onClick={() => onSelect('000001.SZ')}>选择另一只</button>
  </>,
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
async function waitForText(value: string) {
  for (let attempt = 0; attempt < 20 && !host.textContent?.includes(value); attempt += 1) await flush()
}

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

it('supports manual lookup on older backends and includes supplement mode in AI requests', async () => {
  vi.mocked(api.supplementInvestmentEvidence).mockResolvedValue({ ...evaluation, financial_as_of: '2026-10-27', financial_source: '已配置财务源（单标的补查）', supplement_added: true })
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

it('automatically supplements a flagged stock while keeping the local evaluation visible and uses supplement mode for AI', async () => {
  let resolveSupplement!: (value: InvestmentEvaluation) => void
  const pendingSupplement = new Promise<InvestmentEvaluation>(resolve => { resolveSupplement = resolve })
  vi.mocked(api.investmentEvaluation).mockResolvedValue({ ...evaluation, supplement_available: true })
  vi.mocked(api.supplementInvestmentEvidence).mockReturnValue(pendingSupplement)
  vi.mocked(api.investmentCommentary).mockResolvedValue({ symbol: evaluation.symbol, commentary: '补查模式点评', as_of: evaluation.as_of, evaluated_at: evaluation.evaluated_at })

  await render('/investment-review?symbol=600000.SH')
  expect(api.supplementInvestmentEvidence).toHaveBeenCalledTimes(1)
  expect(api.supplementInvestmentEvidence).toHaveBeenCalledWith('600000.SH')
  expect(host.textContent).toContain('上涨与回撤并存')
  expect(host.textContent).toContain('-12.5%')
  expect(host.textContent).toContain('正在补查…')

  await act(async () => button('生成 AI 点评').click())
  await flush()
  expect(api.investmentCommentary).toHaveBeenCalledWith('600000.SH', true)

  await act(async () => resolveSupplement({ ...evaluation, financial_as_of: '2026-10-27', financial_source: '单标的补查', supplement_added: true }))
  await flush()
  expect(host.textContent).toContain('已补充新的公开证据。')
  expect(host.textContent).toContain('单标的补查')
})

it('shows an explicit empty state when the supplement source adds no evidence', async () => {
  vi.mocked(api.investmentEvaluation).mockResolvedValue({ ...evaluation, supplement_available: true })
  vi.mocked(api.supplementInvestmentEvidence).mockResolvedValue({ ...evaluation, supplement_added: false })
  await render('/investment-review?symbol=600000.SH')
  await waitForText('数据源暂无可用补充')
  expect(api.supplementInvestmentEvidence).toHaveBeenCalledTimes(1)
  expect(host.textContent).toContain('数据源暂无可用补充')
  expect(host.textContent).toContain('上涨与回撤并存')
})

it('shows an automatic supplement error and supports manual retry without refetching on focus', async () => {
  vi.mocked(api.investmentEvaluation).mockResolvedValue({ ...evaluation, supplement_available: true })
  vi.mocked(api.supplementInvestmentEvidence)
    .mockRejectedValueOnce(new Error('财务源暂不可用'))
    .mockResolvedValueOnce({ ...evaluation, financial_as_of: '2026-10-27', supplement_added: true })
  await render('/investment-review?symbol=600000.SH')
  await waitForText('补查失败。财务源暂不可用')
  expect(host.querySelector('[role="alert"]')?.textContent).toContain('补查失败。财务源暂不可用')
  expect(host.textContent).toContain('上涨与回撤并存')
  await act(async () => button('重试补查').click())
  await waitForText('已补充新的公开证据。')
  expect(host.textContent).toContain('已补充新的公开证据。')

  window.dispatchEvent(new Event('focus'))
  await flush()
  expect(api.investmentEvaluation).toHaveBeenCalledTimes(1)
  expect(api.supplementInvestmentEvidence).toHaveBeenCalledTimes(2)
})

it('isolates cached supplement results by ticker and reuses a result when switching back', async () => {
  const evaluationFor = (symbol: string): InvestmentEvaluation => ({ ...evaluation, symbol, name: symbol, supplement_available: true })
  vi.mocked(api.investmentEvaluation).mockImplementation(async symbol => evaluationFor(symbol))
  vi.mocked(api.supplementInvestmentEvidence).mockImplementation(async symbol => ({ ...evaluationFor(symbol), financial_source: `${symbol}补查`, supplement_added: true }))

  await render('/investment-review?symbol=600000.SH')
  await waitForText('600000.SH补查')
  await act(async () => button('选择另一只').click())
  await waitForText('000001.SZ补查')
  expect(host.textContent).not.toContain('600000.SH补查')
  await act(async () => button('选择样本').click())
  await waitForText('600000.SH补查')
  expect(api.supplementInvestmentEvidence).toHaveBeenCalledTimes(2)
  expect(host.textContent).not.toContain('000001.SZ补查')
})

it('renders ETF disclosures and inapplicable company fields while supporting flagged supplement lookup', async () => {
  const etfEvaluation: InvestmentEvaluation = { ...evaluation, asset_type: 'etf', supplement_available: true, financial_as_of: null, frameworks: [
    { ...evaluation.frameworks[0], status: 'insufficient', missing: [] },
    { id: 'fund', title: 'ETF 基金披露', status: 'insufficient', summary: '基金披露数据', missing: [], evidence: [
      { id: 'scale', label: '基金规模', value: 125.6, unit: '亿元', status: 'insufficient', basis: '基金定期报告', as_of: '2026-09-30', detail: '披露规模数据，不作好坏判断' },
    ] },
  ] }
  vi.mocked(api.investmentEvaluation).mockResolvedValue(etfEvaluation)
  vi.mocked(api.supplementInvestmentEvidence).mockResolvedValue({ ...etfEvaluation, supplement_added: false })
  await render('/investment-review?symbol=600000.SH')
  await waitForText('数据源暂无可用补充')
  expect(host.textContent).toContain('公司财务字段')
  expect(host.textContent).toContain('不适用（ETF 是基金产品，没有单一公司的财务口径）')
  expect(host.textContent).toContain('披露资料')
  expect(host.textContent).toContain('不适用')
  expect(host.textContent).toContain('参考数据')
  expect(host.textContent).toContain('2026-09-30')
  expect(host.textContent).toContain('数据源暂无可用补充')
  expect(host.textContent).not.toContain('补查公开资料')
  expect(api.supplementInvestmentEvidence).toHaveBeenCalledWith('600000.SH')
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
