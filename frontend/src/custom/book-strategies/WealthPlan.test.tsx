// @vitest-environment jsdom
import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { WealthPlan } from './WealthPlan'

let host: HTMLDivElement
let root: Root

class MemoryStorage implements Storage {
  private values = new Map<string, string>()
  get length() { return this.values.size }
  clear() { this.values.clear() }
  getItem(key: string) { return this.values.get(key) ?? null }
  key(index: number) { return Array.from(this.values.keys())[index] ?? null }
  removeItem(key: string) { this.values.delete(key) }
  setItem(key: string, value: string) { this.values.set(key, String(value)) }
}

beforeEach(() => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true })
  Object.defineProperty(window, 'localStorage', { configurable: true, value: new MemoryStorage() })
  host = document.createElement('div')
  document.body.append(host)
  root = createRoot(host)
})

afterEach(async () => {
  await act(async () => root.unmount())
  host.remove()
  vi.restoreAllMocks()
})

async function render() {
  await act(async () => root.render(<WealthPlan />))
}

async function changeValue(element: HTMLInputElement, value: string) {
  await act(async () => {
    const descriptor = Object.getOwnPropertyDescriptor(Object.getPrototypeOf(element), 'value')
    descriptor?.set?.call(element, value)
    element.dispatchEvent(new Event('input', { bubbles: true }))
  })
}

it('reports storage failure and restores unsaved settings after the component remounts', async () => {
  await render()
  vi.spyOn(MemoryStorage.prototype, 'setItem').mockImplementation(() => { throw new Error('storage unavailable') })

  await changeValue(host.querySelector<HTMLInputElement>('#wealth-dca-monthly')!, '1234')
  expect(host.querySelector('[role="alert"]')?.textContent).toContain('暂存在此应用会话中')

  await act(async () => root.unmount())
  root = createRoot(host)
  await render()

  expect(host.querySelector<HTMLInputElement>('#wealth-dca-monthly')?.value).toBe('1234')
  expect(host.querySelector('[role="alert"]')?.textContent).toContain('刷新或关闭页面后可能无法恢复')
})
