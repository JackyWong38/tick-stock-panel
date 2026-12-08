// @vitest-environment jsdom
import { act } from 'react'
import { createRoot } from 'react-dom/client'
import { QueryClient, QueryClientProvider, useQuery } from '@tanstack/react-query'
import { expect, it, vi } from 'vitest'
import { QK } from './queryKeys'
import { useQuoteStream } from './useQuoteStream'

vi.mock('./useDataVersions', () => ({ useDataVersions: () => {} }))

it('refreshes visible paper valuations and the open account without polling history on quote events', async () => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true })
  const visibility = vi.spyOn(document, 'visibilityState', 'get').mockReturnValue('visible')
  let events: EventTarget
  class QuoteEvents extends EventTarget {
    constructor() { super(); events = this }
    close() {}
  }
  vi.stubGlobal('EventSource', QuoteEvents)
  vi.useFakeTimers()

  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const root = createRoot(document.createElement('div'))
  const value = vi.fn(async () => ({}))
  const overview = vi.fn(async () => ({}))
  const compare = vi.fn(async () => ({}))
  const fills = vi.fn(async () => ({}))

  function Probe() {
    useQuoteStream(true, undefined)
    useQuery({ queryKey: QK.paperLiveValuations, queryFn: value })
    useQuery({ queryKey: QK.paperOverview('open'), queryFn: overview })
    useQuery({ queryKey: QK.paperCompare, queryFn: compare })
    useQuery({ queryKey: QK.paperTrades('open'), queryFn: fills })
    return null
  }

  async function quote(revision: string) {
    await act(async () => {
      events.dispatchEvent(new MessageEvent('quotes_updated', { data: JSON.stringify({ revision }) }))
      await vi.advanceTimersByTimeAsync(5)
    })
  }

  try {
    await act(async () => root.render(<QueryClientProvider client={client}><Probe /></QueryClientProvider>))
    await quote('1')
    expect(value).toHaveBeenCalledTimes(2)
    expect(overview).toHaveBeenCalledTimes(2)
    expect(compare).toHaveBeenCalledTimes(1)
    expect(fills).toHaveBeenCalledTimes(1)

    await quote('2')
    expect(value).toHaveBeenCalledTimes(2)
    visibility.mockReturnValue('hidden')
    await act(async () => vi.advanceTimersByTimeAsync(6_000))
    expect(value).toHaveBeenCalledTimes(2)
    expect(overview).toHaveBeenCalledTimes(2)
  } finally {
    await act(async () => root.unmount())
    client.clear()
    vi.useRealTimers()
    vi.unstubAllGlobals()
    vi.restoreAllMocks()
  }
})
