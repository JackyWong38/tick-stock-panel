// @vitest-environment jsdom
import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { MemoryRouter } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import type { SettingsState } from '@/lib/api'
import { SettingsAIPanel } from './AI'

const mocks = vi.hoisted(() => ({ settings: { data: {} as Partial<SettingsState> }, profiles: null as any }))
vi.mock('@/lib/useSharedQueries', () => ({ useSettings: () => mocks.settings }))
vi.mock('@/lib/sponsor-discount', async importOriginal => ({
  ...await importOriginal<typeof import('@/lib/sponsor-discount')>(),
  useSponsorModelItems: () => null,
}))

let root: Root
let client: QueryClient
let host: HTMLDivElement

beforeEach(() => {
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true)
  mocks.settings.data = {
    ai_provider: 'codex_cli', ai_configured: true, ai_codex_command: 'codex',
    ai_codex_model: '', ai_codex_reasoning_effort: '',
  }
  mocks.profiles = null
})

afterEach(() => {
  act(() => root?.unmount())
  client?.clear()
  host?.remove()
  vi.unstubAllGlobals()
})

async function setup() {
  host = document.createElement('div')
  document.body.appendChild(host)
  root = createRoot(host)
  client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const saved = mocks.settings.data
  client.setQueryData(['ai-profiles'], mocks.profiles ?? {
    active_id: 'main', primary_id: 'main', profiles: [{
      id: 'main', name: '主配置', provider: saved.ai_provider ?? 'openai_compat',
      base_url: saved.ai_base_url ?? '', model: saved.ai_openai_model ?? saved.ai_model ?? '',
      protocol: saved.ai_protocol ?? 'chat_completions', reasoning_effort: saved.ai_reasoning_effort ?? 'high',
      codex_command: saved.ai_codex_command ?? 'codex', codex_reasoning_effort: saved.ai_codex_reasoning_effort ?? '',
      user_agent: '', max_output_tokens: 16384, context_window: 128000, round_checkpoint: 100,
      has_api_key: !!saved.has_ai_key, api_key_masked: saved.ai_api_key_masked ?? '',
    }],
  })
  await act(async () => root.render(
    <QueryClientProvider client={client}><MemoryRouter><SettingsAIPanel /></MemoryRouter></QueryClientProvider>,
  ))
}

async function click(label: string) {
  const button = [...host.querySelectorAll('button')].find(el => el.textContent?.trim() === label)
  expect(button).toBeTruthy()
  await act(async () => button!.click())
}

it('both test buttons show the complete routing error and clear it after a successful retry', async () => {
  const fetcher = vi.fn()
    .mockResolvedValueOnce(new Response(JSON.stringify({ detail: 'Method Not Allowed' }), { status: 405 }))
    .mockResolvedValueOnce(new Response(JSON.stringify({ ok: true, model: 'codex_cli', response: 'OK' })))
  vi.stubGlobal('fetch', fetcher)
  await setup()
  await click('测试连接')
  expect(host.querySelector('[role=alert]')?.textContent).toContain('前后端版本一致')
  expect(host.querySelector('[role=alert]')?.textContent).toContain('POST /api/settings/ai/test')
  expect(host.querySelector('[role=status]')?.textContent).toContain('测试失败')
  await click('测试')
  expect(host.querySelector('[role=alert]')).toBeNull()
  expect(host.querySelector('[role=status]')?.textContent).toContain('连通成功')
  expect(fetcher).toHaveBeenCalledTimes(2)
  for (const [url, init] of fetcher.mock.calls) {
    expect(url).toBe('/api/settings/ai/test')
    expect(JSON.parse(init.body)).toEqual({ provider: 'codex_cli', model: '', profile_id: 'main' })
  }
})

it('shows the full CLI login guidance without replacing it with a deployment error', async () => {
  const error = 'Codex CLI 调用失败: 401 Unauthorized\n请执行 codex login'
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response(JSON.stringify({ ok: false, error }))))
  await setup()
  await click('测试')
  expect(host.querySelector('[role=alert]')?.textContent).toBe(error)
})

it('edits a saved OpenAI configuration under Custom without an OpenAI preset card', async () => {
  mocks.settings.data = {
    ai_provider: 'openai',
    ai_protocol: 'responses',
    ai_base_url: 'https://api.openai.com/v1',
    ai_model: 'saved-openai-model',
    ai_reasoning_effort: 'xhigh',
    has_ai_key: true,
    ai_configured: true,
  }
  const fetcher = vi.fn().mockResolvedValue(new Response(JSON.stringify({ ok: true })))
  vi.stubGlobal('fetch', fetcher)
  await setup()

  const cards = [...host.querySelectorAll<HTMLButtonElement>('button.rounded-full[aria-pressed]')]
  expect(cards.some(card => card.textContent?.startsWith('OpenAI'))).toBe(false)
  const [custom, modelflare] = cards
  expect(custom.textContent).toContain('自定义')
  expect(custom.getAttribute('aria-pressed')).toBe('true')
  await act(async () => modelflare.click())
  await act(async () => custom.click())

  await click('保存配置')
  expect(fetcher).toHaveBeenCalledTimes(1)
  const [url, init] = fetcher.mock.calls[0]
  expect(url).toBe('/api/settings/ai/profiles/main')
  expect(JSON.parse(init.body)).toMatchObject({
    provider: 'openai', protocol: 'responses', base_url: 'https://api.openai.com/v1',
    model: 'saved-openai-model', reasoning_effort: 'xhigh',
  })
  expect(JSON.parse(init.body)).not.toHaveProperty('api_key')
})

it('places Modelflare after Custom and tests its Chat Completions preset with its own key', async () => {
  mocks.settings.data = {
    ai_provider: 'openai_compat',
    ai_protocol: 'responses',
    ai_base_url: 'https://llm.runninghub.ai/v1',
    ai_model: 'saved-model',
    has_ai_key: true,
    ai_configured: true,
  }
  const fetcher = vi.fn().mockResolvedValue(new Response(JSON.stringify({ ok: true, model: 'gpt-5.6-sol' })))
  vi.stubGlobal('fetch', fetcher)
  await setup()

  const [custom, modelflare, runningHub] = host.querySelectorAll<HTMLButtonElement>('button.rounded-full[aria-pressed]')
  expect(custom.textContent).toContain('自定义')
  expect(modelflare.textContent).toContain('Modelflare')
  expect(modelflare.textContent).toContain('优惠')
  expect(runningHub.textContent).toContain('RunningHub')
  expect(runningHub.getAttribute('aria-pressed')).toBe('true')
  await act(async () => modelflare.click())

  expect(host.textContent).toContain('US$20 解锁 GPT 0.015x')
  expect(host.textContent).toContain('US$50 解锁 Claude 0.1x')
  expect(host.textContent).toContain('65% / 75% / 85%')
  expect(host.querySelector('code')?.textContent).toBe('f1cc942c2f674f568106bb244f0f1ac0')
  expect(host.textContent).toContain('每位用户限用一次')
  expect(host.querySelector('[aria-label="获取模型列表"]')).toBeNull()
  expect(host.querySelector<HTMLInputElement>('input[placeholder^="https://"]')?.value).toBe('https://modelflare.dev/v1')
  expect(host.querySelector<HTMLInputElement>('input[placeholder="gpt-5.6-sol"]')?.value).toBe('gpt-5.6-sol')
  expect([...host.querySelectorAll('button[aria-pressed="true"]')].some(
    button => button.textContent === 'Chat Completions',
  )).toBe(true)
  await click('测试')
  await click('测试连接')
  await click('保存配置')
  expect(fetcher).not.toHaveBeenCalled()

  const keyInput = host.querySelector<HTMLInputElement>('input[type="password"]')!
  await act(async () => {
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')!.set!.call(keyInput, 'test-modelflare-key')
    keyInput.dispatchEvent(new Event('input', { bubbles: true }))
  })
  await click('测试连接')

  expect(fetcher).toHaveBeenCalledTimes(1)
  const [url, init] = fetcher.mock.calls[0]
  expect(url).toBe('/api/settings/ai/test')
  expect(JSON.parse(init.body)).toEqual({
    provider: 'openai_compat', protocol: 'chat_completions', base_url: 'https://modelflare.dev/v1',
    model: 'gpt-5.6-sol', api_key: 'test-modelflare-key',
    profile_id: 'main',
  })
  expect(host.querySelector('[role=status]')?.textContent).toContain('连通成功')

  await act(async () => runningHub.click())
  expect(host.querySelector('[aria-label="获取模型列表"]')).not.toBeNull()
  expect(keyInput.value).toBe('')
  expect([...host.querySelectorAll('button')].find(button => button.textContent === '测试连接')?.disabled).toBe(false)
  expect(fetcher).toHaveBeenCalledTimes(1)
})

it('offers the x6.ai preset and keeps an existing Kimi configuration available under Custom', async () => {
  mocks.settings.data = {
    ai_provider: 'openai_compat',
    ai_protocol: 'responses',
    ai_base_url: 'https://api.moonshot.cn/v1',
    ai_model: 'saved-kimi-model',
    has_ai_key: true,
    ai_configured: true,
  }
  const fetcher = vi.fn().mockResolvedValue(new Response(JSON.stringify({ ok: true })))
  vi.stubGlobal('fetch', fetcher)
  await setup()

  const cards = [...host.querySelectorAll<HTMLButtonElement>('button.rounded-full[aria-pressed]')]
  const x6 = cards.find(card => card.textContent?.startsWith('x6.ai'))
  const baseUrl = host.querySelector<HTMLInputElement>('input[placeholder^="https://"]')!
  expect(cards.some(card => card.textContent?.startsWith('Kimi'))).toBe(false)
  expect(cards[0].textContent).toContain('自定义')
  expect(cards[0].getAttribute('aria-pressed')).toBe('true')
  expect(baseUrl.value).toBe('https://api.moonshot.cn/v1')
  expect(x6).toBeDefined()
  await act(async () => x6!.click())

  expect(baseUrl.value).toBe('https://api.x6.ai/v1')
  expect(host.querySelector('a[href="https://console.x6.ai/register?code=tuSkEebA"]')?.textContent).toContain('8 折、9 折')
  await click('测试连接')
  expect(fetcher).not.toHaveBeenCalled()

  const keyInput = host.querySelector<HTMLInputElement>('input[type="password"]')!
  await act(async () => {
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')!.set!.call(keyInput, 'test-x6-key')
    keyInput.dispatchEvent(new Event('input', { bubbles: true }))
  })
  await click('测试连接')

  expect(fetcher).toHaveBeenCalledTimes(1)
  const [url, init] = fetcher.mock.calls[0]
  expect(url).toBe('/api/settings/ai/test')
  expect(JSON.parse(init.body)).toEqual({
    provider: 'openai_compat', protocol: 'chat_completions', base_url: 'https://api.x6.ai/v1',
    model: 'openai/gpt-6.2-sol-discount', api_key: 'test-x6-key',
    profile_id: 'main',
  })
})

it('offers the OpenDesign Go preset with prefilled Chat Completions endpoint and default model', async () => {
  const fetcher = vi.fn().mockResolvedValue(new Response(JSON.stringify({ ok: true, model: 'deepseek-v4.1-flash' })))
  vi.stubGlobal('fetch', fetcher)
  await setup()
  expect(host.querySelector('h2')?.textContent).toBe('AI 设置')

  const cards = [...host.querySelectorAll<HTMLButtonElement>('button.rounded-full[aria-pressed]')]
  const openDesign = cards.find(card => card.textContent?.startsWith('OpenDesign Go'))
  expect(openDesign).toBeDefined()
  await act(async () => openDesign!.click())

  expect(host.querySelector<HTMLInputElement>('input[placeholder^="https://"]')?.value).toBe('https://amr-link.open-design.ai/v1')
  expect(host.querySelector<HTMLInputElement>('input[placeholder="gpt-5.6-sol"]')?.value).toBe('deepseek-v4.1-flash')
  expect(host.querySelector('a[href="https://go.open-design.ai/"]')?.textContent).toContain('go.open-design.ai')
  expect([...host.querySelectorAll('button[aria-pressed="true"]')].some(
    button => button.textContent === 'Chat Completions',
  )).toBe(true)

  const keyInput = host.querySelector<HTMLInputElement>('input[type="password"]')!
  await act(async () => {
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')!.set!.call(keyInput, 'test-opendesign-key')
    keyInput.dispatchEvent(new Event('input', { bubbles: true }))
  })
  await click('测试连接')

  expect(fetcher).toHaveBeenCalledTimes(1)
  const [url, init] = fetcher.mock.calls[0]
  expect(url).toBe('/api/settings/ai/test')
  expect(JSON.parse(init.body)).toEqual({
    provider: 'openai_compat', protocol: 'chat_completions', base_url: 'https://amr-link.open-design.ai/v1',
    model: 'deepseek-v4.1-flash', api_key: 'test-opendesign-key',
    profile_id: 'main',
  })
})

it('shows the active and primary profiles and explicitly activates a selected backup', async () => {
  const main = {
    id: 'main', name: '主配置', provider: 'openai_compat', base_url: 'https://api.example.com/v1', model: 'main-model',
    protocol: 'chat_completions', reasoning_effort: 'high', codex_command: 'codex', codex_reasoning_effort: '',
    user_agent: '', max_output_tokens: 16000, context_window: 128000, round_checkpoint: 100,
    has_api_key: true, api_key_masked: 'main…key',
  }
  const backup = { ...main, id: 'backup', name: '备用配置', model: 'backup-model', api_key_masked: 'back…key' }
  mocks.profiles = { active_id: 'main', primary_id: 'main', profiles: [main, backup] }
  const fetcher = vi.fn().mockResolvedValue(new Response(JSON.stringify({ active_id: 'backup', primary_id: 'main', profiles: [main, backup] })))
  vi.stubGlobal('fetch', fetcher)
  await setup()

  expect(host.textContent).toContain('当前启用')
  expect(host.textContent).toContain('主配置')
  const backupCard = [...host.querySelectorAll<HTMLButtonElement>('button[aria-pressed]')]
    .find(button => button.textContent?.includes('备用配置'))
  expect(backupCard).toBeTruthy()
  await act(async () => backupCard!.click())
  await click('设为当前启用')
  const activation = fetcher.mock.calls.find(([url]) => url === '/api/settings/ai/profiles/backup/activate')
  expect(activation).toBeDefined()
  expect(host.querySelector('button[aria-pressed="true"]')?.textContent).toContain('备用配置')
})

it('saves a new named profile without activating it and tests it without an inherited key', async () => {
  const fetcher = vi.fn()
    .mockResolvedValueOnce(new Response(JSON.stringify({ ok: true, model: 'qwen-3.6plus' })))
    .mockResolvedValueOnce(new Response(JSON.stringify({
      active_id: 'main', primary_id: 'main', profiles: [
        { id: 'main', name: '主配置', provider: 'codex_cli', base_url: '', model: '', protocol: 'chat_completions', reasoning_effort: 'high', codex_command: 'codex', codex_reasoning_effort: '', user_agent: '', max_output_tokens: 16384, context_window: 128000, round_checkpoint: 100, has_api_key: false, api_key_masked: '' },
        { id: 'backup-2', name: '备用服务', provider: 'openai_compat', base_url: 'https://dashscope.aliyuncs.com/compatible-mode/v1', model: 'qwen-3.6plus', protocol: 'chat_completions', reasoning_effort: 'high', codex_command: 'codex', codex_reasoning_effort: '', user_agent: '', max_output_tokens: 16384, context_window: 128000, round_checkpoint: 100, has_api_key: true, api_key_masked: 'sk-a…xyz' },
      ],
    })))
  vi.stubGlobal('fetch', fetcher)
  await setup()

  await click('新建配置')
  const name = host.querySelector<HTMLInputElement>('input[placeholder="备用模型"]')!
  await act(async () => {
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')!.set!.call(name, '备用服务')
    name.dispatchEvent(new Event('input', { bubbles: true }))
  })
  const preset = [...host.querySelectorAll<HTMLButtonElement>('button.rounded-full[aria-pressed]')]
    .find(button => button.textContent?.includes('通义千问'))!
  await act(async () => preset.click())
  const keyInput = host.querySelector<HTMLInputElement>('input[type="password"]')!
  await act(async () => {
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')!.set!.call(keyInput, 'sk-new-secret')
    keyInput.dispatchEvent(new Event('input', { bubbles: true }))
  })
  await click('测试连接')
  expect(JSON.parse(fetcher.mock.calls[0][1].body)).toMatchObject({ profile_id: '', api_key: 'sk-new-secret' })
  await click('保存配置')
  expect(fetcher.mock.calls[1][0]).toBe('/api/settings/ai/profiles')
  expect(JSON.parse(fetcher.mock.calls[1][1].body)).toMatchObject({ name: '备用服务', api_key: 'sk-new-secret' })
  expect(host.querySelector('button[aria-pressed="true"]')?.textContent).toContain('备用服务')
  expect(host.textContent).toContain('主配置')
})
