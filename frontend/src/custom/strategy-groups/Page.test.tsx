// @vitest-environment jsdom
import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, expect, it } from 'vitest'
import { StrategyGroupsPage } from './Page'

let host: HTMLDivElement
let root: Root | undefined

/** jsdom 在部分 Vitest 配置下不提供 localStorage；页面 hook 已容错，测试也按可选处理。 */
function clearLocalStorage() {
  try { globalThis.localStorage?.clear() } catch { /* ignore */ }
}

beforeEach(() => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true })
  clearLocalStorage()
  host = document.createElement('div')
  document.body.appendChild(host)
  root = createRoot(host)
})

afterEach(() => {
  if (root) act(() => root?.unmount())
  host?.remove()
  clearLocalStorage()
})

const tab = (label: string) => {
  const match = [...host.querySelectorAll<HTMLButtonElement>('[role="tab"]')]
    .find(item => item.textContent?.includes(label))
  expect(match, `tab ${label}`).toBeTruthy()
  return match!
}

it('默认显示总览，并可切换到三套策略组', async () => {
  await act(async () => {
    root!.render(<StrategyGroupsPage />)
  })
  expect(host.textContent).toContain('同一个问题，三套体系怎么回答')
  expect(host.textContent).toContain('资金分层')

  await act(async () => { tab('策略组一').click() })
  expect(host.textContent).toContain('3–5 线下跌')
  expect(host.textContent).toContain('仓位 / 止损计算器')
  expect(host.textContent).toContain('交易执行流程')

  await act(async () => { tab('策略组二').click() })
  expect(host.textContent).toContain('财务自由测算')
  expect(host.textContent).toContain('资产配置参考')

  await act(async () => { tab('策略组三').click() })
  expect(host.textContent).toContain('定义“足够”')
  expect(host.textContent).toContain('30% 下跌测试')
  expect(host.textContent).toContain('金钱自传')
})
