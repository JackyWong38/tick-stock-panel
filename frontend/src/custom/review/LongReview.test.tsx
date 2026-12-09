// @vitest-environment jsdom
import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import type { LongFormReviewReport, LongFormReviewState } from '@/lib/api'
import { LongReview } from './LongReview'

const mocks = vi.hoisted(() => ({
  longFormReview: vi.fn(),
  generateLongFormReview: vi.fn(),
  updateLongFormReviewSettings: vi.fn(),
  updateLongFormReviewFeishuApp: vi.fn(),
  pushLongFormReview: vi.fn(),
  longFormReviewImageUrl: vi.fn((asOf: string) => `/api/market-recap/long-form/${asOf}/image`),
}))

vi.mock('@/lib/api', () => ({ api: mocks }))

const report: LongFormReviewReport = {
  as_of: '2026-12-07',
  created_at: '2026-12-07T16:30:00+08:00',
  summary: '市场量能回升，主线集中在科技与高端制造。',
  ai_status: 'generated',
  deliveries: {},
}

const initialState: LongFormReviewState = {
  reports: [report],
  settings: { enabled: false, hour: 15, minute: 10, auto_push: false, channels: ['feishu'] },
  scheduler_ready: true,
  feishu_app: { app_id: '', secret_configured: false },
  channels: [
    { id: 'custom', label: '自定义 Webhook', available: false, mode: 'link', description: '可推送报告链接' },
    { id: 'wecom', label: '企业微信', available: false, mode: 'image', description: '发送长图' },
    { id: 'feishu', label: '飞书', available: true, mode: 'image', description: '发送长图' },
  ],
  generation: { status: 'idle' },
}

let host: HTMLDivElement
let root: Root
let qc: QueryClient

async function flush() {
  for (let i = 0; i < 4; i += 1) {
    await act(async () => { await new Promise(resolve => setTimeout(resolve, 10)) })
  }
}

async function render() {
  await act(async () => root.render(<QueryClientProvider client={qc}><LongReview onBack={vi.fn()} /></QueryClientProvider>))
  await flush()
}

function button(text: string) {
  const found = Array.from(host.querySelectorAll('button')).find(item => item.textContent?.includes(text))
  if (!found) throw new Error(`找不到按钮：${text}`)
  return found
}

async function click(text: string) {
  await act(async () => button(text).click())
}

async function setInput(labelText: string, value: string, selector = 'input') {
  const label = Array.from(host.querySelectorAll('label')).find(item => item.textContent?.includes(labelText))
  const element = label?.querySelector<HTMLInputElement>(selector)
    ?? (label?.htmlFor ? host.querySelector<HTMLInputElement>(`#${label.htmlFor}`) : null)
  if (!element) throw new Error(`找不到字段：${labelText}`)
  await act(async () => {
    const descriptor = Object.getOwnPropertyDescriptor(Object.getPrototypeOf(element), 'value')
    descriptor?.set?.call(element, value)
    element.dispatchEvent(new Event('input', { bubbles: true }))
    element.dispatchEvent(new Event('change', { bubbles: true }))
  })
}

beforeEach(() => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true })
  host = document.createElement('div')
  document.body.append(host)
  root = createRoot(host)
  qc = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })
  mocks.longFormReview.mockReset().mockResolvedValue(structuredClone(initialState))
  mocks.generateLongFormReview.mockReset().mockResolvedValue({ as_of: '2026-12-07' })
  mocks.updateLongFormReviewSettings.mockReset().mockImplementation(async settings => settings)
  mocks.updateLongFormReviewFeishuApp.mockReset().mockImplementation(async app_id => ({ feishu_app: { app_id, secret_configured: true } }))
  mocks.pushLongFormReview.mockReset().mockResolvedValue({ report: {
    ...report,
    deliveries: { feishu: { status: 'sent', message: '发送成功' }, wecom: { status: 'failed', message: 'Webhook 未配置' } },
  } })
  mocks.longFormReviewImageUrl.mockClear()
})

afterEach(async () => {
  await act(async () => root.unmount())
  qc.clear()
  host.remove()
  vi.restoreAllMocks()
})

it('显示服务端 PNG、摘要和独立设置，并提交手动生成', async () => {
  await render()

  expect(host.querySelector('img')?.getAttribute('src')).toBe('/api/market-recap/long-form/2026-12-07/image')
  expect(host.textContent).toContain('市场量能回升')
  expect(host.textContent).toContain('独立定时')
  expect(host.textContent).toContain('未配置：请前往「设置 → 监控」配置 Webhook。')

  const enabled = Array.from(host.querySelectorAll('label')).find(item => item.textContent?.includes('交易日自动生成'))?.querySelector<HTMLInputElement>('input')!
  await act(async () => enabled.click())
  await click('保存定时与渠道')
  await flush()
  expect(mocks.updateLongFormReviewSettings).toHaveBeenCalledWith({
    enabled: true, hour: 15, minute: 10, auto_push: false, channels: ['feishu'],
  })

  await setInput('指定日期', '2026-12-05')
  await click('手动生成')
  await flush()
  expect(mocks.generateLongFormReview).toHaveBeenCalledWith('2026-12-05')

  await setInput('App ID', 'cli_demo')
  await setInput('App Secret', 'one-time-secret')
  await click('保存飞书应用配置')
  await flush()
  expect(mocks.updateLongFormReviewFeishuApp).toHaveBeenCalledWith('cli_demo', 'one-time-secret')
  expect(Array.from(host.querySelectorAll<HTMLInputElement>('input[type="password"]'))[0].value).toBe('')
})

it('按所选报告推送并展示逐渠道结果', async () => {
  await render()
  await click('手动推送')
  await flush()

  expect(mocks.pushLongFormReview).toHaveBeenCalledWith('2026-12-07')
  expect(host.textContent).toContain('飞书')
  expect(host.textContent).toContain('已发送')
  expect(host.textContent).toContain('发送成功')
  expect(host.textContent).toContain('企业微信')
  expect(host.textContent).toContain('发送失败')
  expect(host.textContent).toContain('Webhook 未配置')
})

it('允许勾选未配置渠道，但阻止向未配置渠道提交推送', async () => {
  await render()
  const wecom = Array.from(host.querySelectorAll('label')).find(item => item.textContent?.includes('企业微信'))?.querySelector<HTMLInputElement>('input')
  if (!wecom) throw new Error('找不到企业微信渠道开关')
  await act(async () => wecom.click())

  expect(host.textContent).toContain('手动推送和自动推送暂不可用')
  expect(button('手动推送').disabled).toBe(true)
  await click('保存定时与渠道')
  await flush()
  expect(mocks.updateLongFormReviewSettings).toHaveBeenCalledWith({
    enabled: false, hour: 15, minute: 10, auto_push: false, channels: ['feishu', 'wecom'],
  })
  expect(mocks.pushLongFormReview).not.toHaveBeenCalled()
})

it('调度器未就绪时阻止启用自动任务，但允许关闭已开启的任务', async () => {
  mocks.longFormReview.mockResolvedValueOnce({
    ...structuredClone(initialState),
    scheduler_ready: false,
    settings: { ...initialState.settings, enabled: true },
  })
  await render()

  expect(host.textContent).toContain('后台调度器未就绪，自动生成当前不会运行')
  const enabled = Array.from(host.querySelectorAll('label')).find(item => item.textContent?.includes('交易日自动生成'))?.querySelector<HTMLInputElement>('input')
  if (!enabled) throw new Error('找不到交易日自动生成开关')
  expect(enabled.checked).toBe(true)
  expect(enabled.disabled).toBe(false)

  await act(async () => enabled.click())
  await click('保存定时与渠道')
  await flush()
  expect(mocks.updateLongFormReviewSettings).toHaveBeenCalledWith({
    enabled: false, hour: 15, minute: 10, auto_push: false, channels: ['feishu'],
  })

  const disabled = Array.from(host.querySelectorAll('label')).find(item => item.textContent?.includes('交易日自动生成'))?.querySelector<HTMLInputElement>('input')
  expect(disabled?.disabled).toBe(true)
})

it('将 waiting 显示为等待并继续刷新任务状态', async () => {
  mocks.longFormReview.mockResolvedValueOnce({
    ...structuredClone(initialState),
    generation: { status: 'waiting', as_of: '2026-12-09', error: '等待当日日线就绪' },
  })
  await render()

  expect(host.textContent).toContain('后台等待中（2026-12-09）：等待当日日线就绪')
  expect(host.textContent).toContain('页面每 10 秒刷新任务状态')
  expect(host.textContent).not.toContain('生成失败')
  const generateButton = Array.from(host.querySelectorAll('button')).find(item => item.textContent?.includes('等待中'))
  expect(generateButton?.disabled).toBe(true)
})
