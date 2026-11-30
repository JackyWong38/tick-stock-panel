// @vitest-environment jsdom
import { act } from 'react'
import { createRoot } from 'react-dom/client'
import { afterEach, expect, it, vi } from 'vitest'
import { StrategyStoreDialog } from './StrategyStoreDialog'

const mocks = vi.hoisted(() => ({
  list: vi.fn(),
  install: vi.fn(),
}))

vi.mock('@/lib/api', () => ({
  api: {
    strategyTemplates: (...args: unknown[]) => mocks.list(...args),
    importStrategyTemplate: (...args: unknown[]) => mocks.install(...args),
  },
}))

afterEach(() => {
  vi.unstubAllGlobals()
  vi.clearAllMocks()
})

it('lists the optional minute template and imports only after the user selects it', async () => {
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true)
  mocks.list.mockResolvedValue({ templates: [{
    id: 'minute-red-streak', strategy_id: 'minute_red_streak', name: '分钟红7',
    description: '开盘分钟条件', asset_types: ['stock'], timeframes: ['1m'], installed: false,
  }] })
  mocks.install.mockResolvedValue({ ok: true, strategy_id: 'minute_red_streak', source: 'custom' })
  const onImported = vi.fn()
  const host = document.createElement('div')
  document.body.append(host)
  const root = createRoot(host)
  try {
    await act(async () => root.render(<StrategyStoreDialog open onClose={() => {}} onImported={onImported} />))
    expect(host.textContent).toContain('分钟红7')
    expect(mocks.install).not.toHaveBeenCalled()

    const importButton = [...host.querySelectorAll('button')].find(button => button.textContent?.includes('添加到策略库'))
    expect(importButton).toBeDefined()
    await act(async () => importButton?.click())
    expect(mocks.install).toHaveBeenCalledWith('minute-red-streak')
    expect(onImported).toHaveBeenCalledOnce()
    expect(host.textContent).toContain('不会加入当前运行池')
  } finally {
    await act(async () => root.unmount())
    host.remove()
  }
})

it('shows the already-installed state without offering another import', async () => {
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true)
  mocks.list.mockResolvedValue({ templates: [{
    id: 'minute-red-streak', strategy_id: 'minute_red_streak', name: '分钟红7',
    description: '开盘分钟条件', asset_types: ['stock'], timeframes: ['1m'], installed: true,
  }] })
  const host = document.createElement('div')
  document.body.append(host)
  const root = createRoot(host)
  try {
    await act(async () => root.render(<StrategyStoreDialog open onClose={() => {}} />))
    expect([...host.querySelectorAll('button')].some(button => button.textContent?.includes('已在策略库'))).toBe(true)
    expect(mocks.install).not.toHaveBeenCalled()
  } finally {
    await act(async () => root.unmount())
    host.remove()
  }
})
