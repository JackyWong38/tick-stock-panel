// @vitest-environment jsdom
import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { api } from '@/lib/api'
import { StrategyObservationDialog } from './StrategyObservationDialog'

vi.mock('@/components/DatePicker', () => ({
  DatePicker: ({ onChange }: { onChange: (date: string) => void }) =>
    <button type="button" onClick={() => onChange('2026-11-27')}>选择交易日</button>,
}))

let host: HTMLDivElement
let root: Root
let client: QueryClient
const onPreview = vi.fn()
const onClose = vi.fn()

beforeEach(() => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true })
  host = document.createElement('div')
  document.body.append(host)
  root = createRoot(host)
  client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  onPreview.mockReset()
  onClose.mockReset()
  vi.spyOn(api, 'strategyObservationStrategies').mockResolvedValue({ strategies: [
    { strategy_id: 'alpha', name: '策略甲' },
  ] })
})

afterEach(async () => {
  await act(async () => root.unmount())
  client.clear()
  host.remove()
  vi.restoreAllMocks()
})

async function renderDialog() {
  await act(async () => root.render(
    <QueryClientProvider client={client}>
      <StrategyObservationDialog onClose={onClose} onPreview={onPreview} />
    </QueryClientProvider>,
  ))
  await act(async () => { await new Promise(resolve => setTimeout(resolve, 0)) })
}

function buttonWithText(text: string) {
  return [...host.querySelectorAll('button')].find(button => button.textContent?.includes(text))!
}

function setValue(element: HTMLInputElement | HTMLSelectElement, value: string, eventType: string) {
  Object.getOwnPropertyDescriptor(Object.getPrototypeOf(element), 'value')?.set?.call(element, value)
  element.dispatchEvent(new Event(eventType, { bubbles: true }))
}

it('只在明确运行后提交日期和单策略，并允许从名单打开共享行情预览', async () => {
  const scan = vi.spyOn(api, 'strategyObservationScan').mockResolvedValue({
    as_of: '2026-11-27',
    strategies: [{ strategy_id: 'alpha', name: '策略甲', count: 1 }],
    rows: [{
      symbol: '600000.SH', name: '浦发银行', strategy_id: 'alpha', strategy_name: '策略甲',
      condition: '涨幅接近 5%', actual: 4.7, threshold: 5, unit: 'percent', comparison: 'gte', close: 10.2,
    }],
  })
  await renderDialog()
  expect(scan).not.toHaveBeenCalled()

  const strategy = host.querySelector('select') as HTMLSelectElement
  await act(async () => {
    buttonWithText('选择交易日').click()
    setValue(strategy, 'alpha', 'change')
  })

  await act(async () => {
    buttonWithText('运行观察').click()
    await new Promise(resolve => setTimeout(resolve, 30))
  })

  expect(scan).toHaveBeenCalledWith('2026-11-27', 'alpha')
  expect(host.textContent).toContain('浦发银行')
  expect(host.textContent).toContain('4.7%')
  await act(async () => (host.querySelector('button[aria-label^="查看"]') as HTMLButtonElement).click())
  expect(onPreview).toHaveBeenCalledWith('600000.SH', '浦发银行')
})

it('扫描失败时在对话框中显示错误状态', async () => {
  vi.spyOn(api, 'strategyObservationScan').mockRejectedValue(new Error('服务暂不可用'))
  await renderDialog()

  await act(async () => {
    buttonWithText('运行观察').click()
    await new Promise(resolve => setTimeout(resolve, 30))
  })

  expect(host.querySelector('[role="alert"]')?.textContent).toContain('服务暂不可用')
})
