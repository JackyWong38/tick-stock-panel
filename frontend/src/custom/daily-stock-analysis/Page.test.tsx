// @vitest-environment jsdom
import { act } from 'react'
import { createRoot } from 'react-dom/client'
import { afterEach, expect, it, vi } from 'vitest'
import { DailyStockAnalysis } from './Page'
import extension from './extension'

afterEach(() => vi.unstubAllGlobals())

it('registers a sidebar entry for the analysis workspace', () => {
  expect(extension.routes?.[0]?.path).toBe('/daily-stock-analysis')
  expect(extension.navigation?.[0]?.routeId).toBe(extension.routes?.[0]?.id)
})

it('shows setup guidance while offline and embeds the workspace after reconnecting', async () => {
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true)
  const fetchHealth = vi.fn()
    .mockRejectedValueOnce(new TypeError('Connection refused'))
    .mockResolvedValueOnce(new Response('{"status":"ok"}'))
  vi.stubGlobal('fetch', fetchHealth)
  const host = document.createElement('div')
  document.body.append(host)
  const root = createRoot(host)
  try {
    await act(async () => root.render(<DailyStockAnalysis />))
    expect(host.querySelector('iframe')).toBeNull()
    expect(host.querySelector('[role=status]')?.textContent).toContain('start-dsa.bat')

    await act(async () => host.querySelector('button')?.click())
    const origin = `http://${location.hostname}:3020`
    expect(fetchHealth).toHaveBeenCalledWith(`${origin}/api/health`, expect.objectContaining({ credentials: 'omit' }))
    expect(host.querySelector('iframe')?.getAttribute('src')).toBe(origin)
    expect(host.querySelector('iframe')?.getAttribute('sandbox')).toContain('allow-downloads')
  } finally {
    await act(async () => root.unmount())
    host.remove()
  }
})
