// @vitest-environment jsdom
import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { BEHAVIOR_REVIEW_STORAGE_KEY, loadBehaviorReview } from './behaviorStorage'
import { BehaviorReview } from './BehaviorReview'

let host: HTMLElement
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
  localStorage.clear()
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
  await act(async () => root.render(<BehaviorReview />))
}

function field(labelText: string, selector = 'textarea,input,select') {
  const label = Array.from(host.querySelectorAll('label')).find(item => item.textContent?.includes(labelText))
  const element = label?.querySelector<HTMLElement>(selector)
  if (!element) throw new Error(`找不到字段：${labelText}`)
  return element as HTMLInputElement | HTMLTextAreaElement | HTMLSelectElement
}

function recordButton(title: string, action: string) {
  const record = Array.from(host.querySelectorAll('li')).find(item => item.textContent?.includes(title))
  const button = Array.from(record?.querySelectorAll('button') ?? []).find(item => item.textContent?.trim() === action)
  if (!button) throw new Error(`找不到记录「${title}」的按钮：${action}`)
  return button
}

async function changeValue(element: HTMLInputElement | HTMLTextAreaElement | HTMLSelectElement, value: string) {
  await act(async () => {
    const descriptor = Object.getOwnPropertyDescriptor(Object.getPrototypeOf(element), 'value')
    descriptor?.set?.call(element, value)
    element.dispatchEvent(new Event(element instanceof HTMLSelectElement ? 'change' : 'input', { bubbles: true }))
  })
}

async function clickButton(label: string) {
  const button = Array.from(host.querySelectorAll('button')).find(item => item.textContent?.trim() === label)
  if (!button) throw new Error(`找不到按钮：${label}`)
  await act(async () => button.click())
}

it('stores principles and review records locally, then restores them after remount', async () => {
  localStorage.setItem('unrelated.setting', 'keep')
  await render()

  expect((field('我的“足够线”') as HTMLTextAreaElement).value).toBe('')
  expect(Array.from(host.querySelectorAll('button')).find(item => item.textContent?.trim() === '保存复盘')?.disabled).toBe(true)
  expect(localStorage.getItem(BEHAVIOR_REVIEW_STORAGE_KEY)).toBeNull()
  await changeValue(field('我的“足够线”') as HTMLTextAreaElement, '覆盖基本生活后就足够')
  await changeValue(field('资金用途与期限') as HTMLTextAreaElement, '未来几年可能使用的资金')

  const firstCheck = host.querySelector<HTMLInputElement>('input[type="checkbox"]')!
  await act(async () => firstCheck.click())
  await changeValue(field('日期或月份') as HTMLInputElement, '2026-12')
  await changeValue(field('观察与后续动作') as HTMLTextAreaElement, '下次继续检查目标线。')
  await clickButton('保存复盘')

  const saved = JSON.parse(localStorage.getItem(BEHAVIOR_REVIEW_STORAGE_KEY)!)
  expect(saved.plan.enoughLine).toBe('覆盖基本生活后就足够')
  expect(saved.plan.horizon).toBe('未来几年可能使用的资金')
  expect(saved.reviews).toHaveLength(1)
  expect(saved.reviews[0].date).toBe('2026-12')
  expect(saved.reviews[0].checks).toHaveLength(1)
  expect(saved.reviews[0].notes).toBe('下次继续检查目标线。')
  expect(localStorage.getItem('unrelated.setting')).toBe('keep')

  await act(async () => root.unmount())
  root = createRoot(host)
  await render()
  expect(host.textContent).toContain('下次继续检查目标线。')
  expect((field('我的“足够线”') as HTMLTextAreaElement).value).toBe('覆盖基本生活后就足够')
})

it('supports decision checks and editing or deleting one saved record', async () => {
  await render()
  await changeValue(field('检查场景', 'select'), 'annual')
  expect(host.textContent).toContain('重读足够线与无价清单')
  await changeValue(field('检查场景', 'select'), 'decision')
  expect(host.textContent).toContain('重大决策前')
  expect(host.textContent).toContain('睡眠检查')

  await changeValue(field('决策主题') as HTMLInputElement, '工作安排')
  await clickButton('保存复盘')
  expect(host.textContent).toContain('工作安排')

  await clickButton('编辑')
  expect((field('决策主题') as HTMLInputElement).value).toBe('工作安排')
  await changeValue(field('决策主题') as HTMLInputElement, '调整后的工作安排')
  await clickButton('保存修改')
  expect(host.textContent).toContain('调整后的工作安排')
  expect(JSON.parse(localStorage.getItem(BEHAVIOR_REVIEW_STORAGE_KEY)!).reviews).toHaveLength(1)

  const deleteButton = host.querySelector<HTMLButtonElement>('[aria-label="删除复盘记录 调整后的工作安排"]')!
  await act(async () => deleteButton.click())
  expect(host.textContent).toContain('还没有复盘记录')
  expect(JSON.parse(localStorage.getItem(BEHAVIOR_REVIEW_STORAGE_KEY)!).reviews).toHaveLength(0)
})

it('handles invalid stored JSON without clearing it until the user changes a field', async () => {
  localStorage.setItem(BEHAVIOR_REVIEW_STORAGE_KEY, '{bad json')
  expect(loadBehaviorReview().reviews).toEqual([])
  await render()
  expect((field('资金用途与期限') as HTMLTextAreaElement).value).toBe('')
  expect(localStorage.getItem(BEHAVIOR_REVIEW_STORAGE_KEY)).toBe('{bad json')

  await changeValue(field('我自己的目标') as HTMLTextAreaElement, '为了更灵活的时间安排')
  expect(JSON.parse(localStorage.getItem(BEHAVIOR_REVIEW_STORAGE_KEY)!).plan.ownGame).toBe('为了更灵活的时间安排')
})

it('reports when browser storage rejects a change while keeping the draft visible', async () => {
  await render()
  vi.spyOn(MemoryStorage.prototype, 'setItem').mockImplementation(() => { throw new Error('storage unavailable') })
  await changeValue(field('压力出现时的预案') as HTMLTextAreaElement, '先核对自己的底线')
  expect(host.querySelector('[role="alert"]')?.textContent).toContain('未能保存')
  expect((field('压力出现时的预案') as HTMLTextAreaElement).value).toBe('先核对自己的底线')
})

it('drops checks that are hidden when the review period changes', async () => {
  await render()
  const monthlyCheck = host.querySelector<HTMLInputElement>('input[type="checkbox"]')!
  await act(async () => monthlyCheck.click())

  await changeValue(field('检查场景', 'select'), 'annual')
  const annualChecks = Array.from(host.querySelectorAll<HTMLInputElement>('input[type="checkbox"]'))
  expect(annualChecks.every(item => !item.checked)).toBe(true)

  await act(async () => annualChecks[0].click())
  await changeValue(field('主题') as HTMLInputElement, '年度自检')
  await clickButton('保存复盘')

  const saved = JSON.parse(localStorage.getItem(BEHAVIOR_REVIEW_STORAGE_KEY)!)
  expect(saved.reviews[0].checks).toEqual(['重读足够线与无价清单：它们是否需要调整？'])
})

it('requires saving or cancelling a changed draft before editing another record', async () => {
  const emptyPlan = {
    horizon: '', enoughLine: '', minimumBoundary: '', protectedValues: '', ownGame: '',
    pressureSignals: '', pressureResponse: '', cooldownRule: '',
  }
  localStorage.setItem(BEHAVIOR_REVIEW_STORAGE_KEY, JSON.stringify({
    version: 1,
    plan: emptyPlan,
    reviews: [
      { id: 'first', period: 'annual', date: '2026', title: '第一条', notes: '', checks: [], createdAt: 1, updatedAt: 2 },
      { id: 'second', period: 'annual', date: '2025', title: '第二条', notes: '', checks: [], createdAt: 1, updatedAt: 1 },
    ],
  }))
  await render()

  await act(async () => recordButton('第一条', '编辑').click())
  await changeValue(field('主题') as HTMLInputElement, '第一条的未保存修改')
  expect(recordButton('第二条', '编辑').disabled).toBe(true)
  expect(host.textContent).toContain('先保存或取消当前草稿，再编辑其他记录。')

  await clickButton('取消编辑')
  expect(recordButton('第二条', '编辑').disabled).toBe(false)
  await act(async () => recordButton('第二条', '编辑').click())
  expect((field('主题') as HTMLInputElement).value).toBe('第二条')
})
