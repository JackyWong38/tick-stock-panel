// @vitest-environment jsdom
import { afterEach, expect, it, vi } from 'vitest'
import { executionApi, executionStatusLabel } from './executionClient'
import { defaultSizingConfig } from './PositionSizingFields'
import { ApiError } from '@/lib/api'

afterEach(() => vi.unstubAllGlobals())

it('distinguishes a system block, a manual pause and an enabled binding waiting for data', () => {
  expect(executionStatusLabel({ enabled: false, status: 'blocked' })).toBe('已阻止执行')
  expect(executionStatusLabel({ enabled: false, status: 'paused' })).toBe('已暂停')
  expect(executionStatusLabel({ enabled: true, status: 'waiting' })).toBe('等待评估')
})

it('uses account-scoped extension requests and preserves authentication status', async () => {
  const fetcher = vi.fn().mockResolvedValue(new Response(JSON.stringify({ detail: '认证失败' }), { status: 401 }))
  vi.stubGlobal('fetch', fetcher)
  await expect(executionApi.state('my-account')).rejects.toBeInstanceOf(ApiError)
  fetcher.mockResolvedValueOnce(new Response(JSON.stringify({ detail: '认证失败' }), { status: 401 }))
  await expect(executionApi.state('my-account')).rejects.toThrow('未登录 (401)')
  expect(fetcher.mock.calls[0][0]).toBe('/api/custom/paper-execution/state?account=my-account')
})
it('keeps backend validation errors readable', async () => {
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response(JSON.stringify({ detail: [{ msg: '不支持分钟成交' }] }), { status: 422 })))
  await expect(executionApi.preview('a', { config: { strategy_id: 'demo', minute_fill: true } })).rejects.toThrow('不支持分钟成交')
})

it('sends the configured group and its preview revision without an account scope', async () => {
  const payload = { group_id: 'leaders', initial_cash: 200_000, execution_mode: 'intraday' as const, entry_pct_equity: 10 }
  const fetcher = vi.fn()
    .mockResolvedValueOnce(new Response(JSON.stringify({ group_id: 'leaders', revision: 'preview-id', rows: [] })))
    .mockResolvedValueOnce(new Response(JSON.stringify({ created: [] })))
  vi.stubGlobal('fetch', fetcher)
  const preview = await executionApi.groupPreview(payload)
  await executionApi.groupCreate(payload, preview.revision)
  expect(fetcher.mock.calls.map(([path]) => path)).toEqual([
    '/api/custom/paper-execution/group-preview', '/api/custom/paper-execution/group-create',
  ])
  expect(fetcher.mock.calls.map(([, request]) => ({ method: request.method, body: JSON.parse(request.body) }))).toEqual([
    { method: 'POST', body: payload },
    { method: 'POST', body: { ...payload, revision: 'preview-id' } },
  ])
})

it('updates sizing on the account-scoped binding endpoint using its current revision', async () => {
  const fetcher = vi.fn().mockResolvedValue(new Response(JSON.stringify({ binding: null })))
  vi.stubGlobal('fetch', fetcher)
  await executionApi.sizing('account / one', 'score_tier', defaultSizingConfig(), 'revision-1')
  expect(fetcher).toHaveBeenCalledWith('/api/custom/paper-execution/binding-sizing?account=account%20%2F%20one', expect.objectContaining({
    method: 'PATCH',
    body: JSON.stringify({ sizing_mode: 'score_tier', sizing_config: defaultSizingConfig(), revision: 'revision-1' }),
  }))
})
