// @vitest-environment jsdom
import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { api } from '@/lib/api'
import { FeishuPushModal } from './FeishuPushModal'

vi.mock('@/lib/api', () => ({ api: {
  paperAccounts: vi.fn(), paperFeishuPush: vi.fn(), savePaperFeishuPush: vi.fn(),
} }))

let root: Root
let host: HTMLElement
let queryClient: QueryClient
const onClose = vi.fn()

beforeEach(() => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true })
  host = document.createElement('div')
  document.body.append(host)
  root = createRoot(host)
  queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  vi.mocked(api.paperAccounts).mockResolvedValue({ accounts: [
    { id: 'alpha', name: '账户甲', status: 'active' },
    { id: 'beta', name: '账户乙', status: 'frozen' },
  ] })
  vi.mocked(api.paperFeishuPush).mockResolvedValue({ account_ids: ['beta'], webhook_configured: true })
})

afterEach(async () => {
  await act(async () => root.unmount())
  queryClient.clear()
  host.remove()
  vi.resetAllMocks()
})

async function render() {
  await act(async () => root.render(
    <MemoryRouter><QueryClientProvider client={queryClient}><FeishuPushModal onClose={onClose} /></QueryClientProvider></MemoryRouter>,
  ))
  await flush()
}

async function flush() {
  await act(async () => { await new Promise(resolve => setTimeout(resolve, 20)) })
}

function saveButton() {
  return Array.from(host.querySelectorAll('button')).find(button => button.textContent === '保存订阅')!
}

it('loads the saved selection and submits only the selected account ids', async () => {
  vi.mocked(api.savePaperFeishuPush).mockResolvedValue({ account_ids: ['alpha'], webhook_configured: true })
  await render()
  const [alpha, beta] = host.querySelectorAll<HTMLInputElement>('input[type=checkbox]')
  expect([alpha.checked, beta.checked]).toEqual([false, true])
  expect(saveButton().disabled).toBe(true)
  await act(async () => { alpha.click(); beta.click() })
  expect(saveButton().disabled).toBe(false)
  await act(async () => saveButton().click())
  await flush()
  expect(api.savePaperFeishuPush).toHaveBeenCalledWith(['alpha'], expect.anything())
  expect(onClose).toHaveBeenCalledOnce()
})

it('can clear all accounts and keeps the selection editable after a save failure', async () => {
  vi.mocked(api.paperFeishuPush).mockResolvedValue({ account_ids: ['beta'], webhook_configured: false })
  vi.mocked(api.savePaperFeishuPush).mockRejectedValueOnce(new Error('保存暂时失败'))
  await render()
  expect(host.textContent).toContain('飞书机器人尚未配置')
  expect(host.querySelector('a')?.getAttribute('href')).toBe('/settings?tab=monitoring&highlight=webhooks')
  const [, beta] = host.querySelectorAll<HTMLInputElement>('input[type=checkbox]')
  await act(async () => beta.click())
  await act(async () => saveButton().click())
  await flush()
  expect(api.savePaperFeishuPush).toHaveBeenCalledWith([], expect.anything())
  expect(host.querySelector('[role="alert"]')?.textContent).toContain('保存暂时失败')
  expect(beta.checked).toBe(false)
  expect(saveButton().disabled).toBe(false)
  expect(onClose).not.toHaveBeenCalled()
})
