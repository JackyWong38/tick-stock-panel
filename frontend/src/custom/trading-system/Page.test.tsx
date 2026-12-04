// @vitest-environment jsdom
import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, expect, it } from 'vitest'
import extension from './extension'
import { TradingSystemPage } from './Page'

let host: HTMLDivElement
let root: Root

beforeEach(() => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true })
  const values = new Map<string, string>()
  Object.defineProperty(window, 'localStorage', { configurable: true, value: {
    getItem: (key: string) => values.get(key) ?? null,
    setItem: (key: string, value: string) => { values.set(key, String(value)) },
    clear: () => values.clear(),
  } as unknown as Storage })
  window.localStorage.clear()
  host = document.createElement('div')
  document.body.append(host)
  root = createRoot(host)
})

afterEach(async () => {
  await act(async () => root.unmount())
  host.remove()
  window.localStorage.clear()
})

async function render() {
  await act(async () => root.render(<TradingSystemPage />))
}

async function setValue(label: string, value: string, kind: 'input' | 'textarea' = 'textarea') {
  await act(async () => {
    const selector = kind === 'input' ? 'input' : 'textarea'
    const element = host.querySelector(`${selector}[aria-label="${label}"]`) as HTMLInputElement | HTMLTextAreaElement
    const prototype = kind === 'input' ? HTMLInputElement.prototype : HTMLTextAreaElement.prototype
    Object.getOwnPropertyDescriptor(prototype, 'value')!.set!.call(element, value)
    element.dispatchEvent(new Event('input', { bubbles: true }))
  })
}

it('registers the standalone trading-system route and navigation item', () => {
  expect(extension.routes?.[0]?.path).toBe('/trading-system')
  expect(extension.navigation?.[0]?.routeId).toBe(extension.routes?.[0]?.id)
  expect(extension.navigation?.[0]?.label).toBe('交易体系')
})

it('persists editable rules and dated review records in this browser', async () => {
  await render()
  expect(host.textContent).toContain('不是投资建议或交易指令')
  expect(host.textContent).toContain('风险预算与仓位上限分别生效')
  expect(JSON.parse(window.localStorage.getItem('tsp.trading-system.v1')!).version).toBe(1)

  await setValue('单只股票仓位上限示例', '30', 'input')
  await setValue('盈利来源或机会来源', '强势板块趋势回踩，按确认信号入场')
  await setValue('下一项改进（一次只改一项）', '弱势环境降低总仓位')
  await setValue('标题 / 标的 / 策略', '本周复盘')
  await act(async () => host.querySelector<HTMLButtonElement>('button[type="submit"]')!.click())

  const stored = JSON.parse(window.localStorage.getItem('tsp.trading-system.v1')!)
  expect(stored.guide.maxPositionPct).toBe('30')
  expect(stored.records).toHaveLength(1)
  expect(stored.records[0].title).toBe('本周复盘')
  expect(stored.records[0].profitSource).toContain('趋势回踩')
  expect(stored.records[0].nextChange).toContain('降低总仓位')
  expect(host.textContent).toContain('本周复盘')
})

it('adds editable boundaries to existing browser data and calculates grouped closed-trade results', async () => {
  const common = { kind: '交易记录', title: '旧记录', profitSource: '', lossSource: '', compliance: '', stableMode: '', risks: '', nextChange: '', updatedAt: '2026-12-03' }
  window.localStorage.setItem('tsp.trading-system.v1', JSON.stringify({ version: 1, guide: { coreEdge: '用户已保存的规则' }, records: [
    { ...common, id: 't4', date: '2026-12-03', sample: { group: '短线', netReturnPct: '50' } },
    { ...common, id: 't3', date: '2026-12-03', sample: { group: '波段', netReturnPct: '6' } },
    { ...common, id: 't2', date: '2026-12-02', sample: { group: '波段', netReturnPct: '-1' } },
    { ...common, id: 't1', date: '2026-12-01', sample: { group: '波段', netReturnPct: '-3' } },
    { ...common, id: 'legacy', date: '2026-11-30' },
  ] }))
  await render()
  expect(host.querySelector<HTMLTextAreaElement>('[aria-label="唯一核心模式"]')?.value).toBe('用户已保存的规则')
  await setValue('只做清单', '记录量价与板块证据')
  await act(async () => {
    const select = host.querySelector<HTMLSelectElement>('[aria-label="样本组筛选"]')!
    select.value = '波段'
    select.dispatchEvent(new Event('change', { bubbles: true }))
  })
  expect(Array.from(host.querySelectorAll('dl dd')).slice(0, 4).map(node => node.textContent)).toEqual(['3 笔', '0.67%', '2 笔', '3.00'])

  await act(async () => {
    const select = host.querySelector<HTMLSelectElement>('[aria-label="记录类型"]')!
    select.value = '交易记录'
    select.dispatchEvent(new Event('change', { bubbles: true }))
  })
  await setValue('样本组', '波段', 'input')
  await setValue('平仓净收益率 (%)', '2', 'input')
  await act(async () => host.querySelector<HTMLButtonElement>('button[type="submit"]')!.click())
  expect(Array.from(host.querySelectorAll('dl dd')).slice(0, 4).map(node => node.textContent)).toEqual(['4 笔', '1.00%', '2 笔', '2.00'])
  const saved = JSON.parse(window.localStorage.getItem('tsp.trading-system.v1')!)
  expect(saved.records).toHaveLength(6)
  expect(saved.guide.onlyDo).toBe('记录量价与板块证据')
})
