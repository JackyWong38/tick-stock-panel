// @vitest-environment jsdom
import { act } from 'react'
import { createRoot } from 'react-dom/client'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { usePersistedState } from './usePersistedState'

function Probe() {
  const [value] = usePersistedState<{ a: string; b: string }>('probe', { a: 'A', b: 'B' })
  return <span>{value.a}|{value.b}</span>
}

let store: Map<string, string>

beforeEach(() => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true })
  store = new Map<string, string>()
  vi.stubGlobal('localStorage', {
    getItem: (key: string) => store.get(key) ?? null,
    setItem: (key: string, value: string) => { store.set(key, value) },
    removeItem: (key: string) => { store.delete(key) },
    clear: () => { store.clear() },
    key: (index: number) => [...store.keys()][index] ?? null,
    get length() { return store.size },
  } satisfies Record<string, unknown>)
})

afterEach(() => {
  vi.unstubAllGlobals()
  store.clear()
})

async function renderWith(raw: string): Promise<string> {
  store.set('strategy-groups:v1:probe', raw)
  const host = document.createElement('div')
  document.body.appendChild(host)
  const root = createRoot(host)
  try {
    await act(async () => { root.render(<Probe />) })
    return host.textContent ?? ''
  } finally {
    act(() => root.unmount())
    host.remove()
  }
}

it('缺省字段由默认值补齐，有效本地值保留', async () => {
  expect(await renderWith('{"b":"X"}')).toBe('A|X')
})

it('null、数组、错误字段类型与损坏 JSON 都回退默认值', async () => {
  expect(await renderWith('null')).toBe('A|B')
  expect(await renderWith('[]')).toBe('A|B')
  expect(await renderWith('{"a":1,"b":"X"}')).toBe('A|B')
  expect(await renderWith('not-json')).toBe('A|B')
})
