import { useEffect, useState } from 'react'

const PREFIX = 'strategy-groups:v1:'

/**
 * 只接受与默认值同形的本地值：
 * - 对象与默认对象合并，旧版本缺字段时补默认值；
 * - null / 数组 / 类型不符 / JSON 损坏时整体回退，避免损坏值让页面渲染报错；
 * - localStorage 本身不可用时只用内存状态。
 */
function readPersisted<T>(raw: string | null, initial: T): T {
  if (raw === null) return initial
  try {
    const parsed: unknown = JSON.parse(raw)
    if (parsed === null) return initial
    const initialIsArray = Array.isArray(initial)
    const parsedIsArray = Array.isArray(parsed)
    if (initialIsArray || parsedIsArray) {
      return initialIsArray && parsedIsArray ? parsed as T : initial
    }
    if (typeof initial === 'object' && typeof parsed === 'object') {
      const merged = { ...(initial as Record<string, unknown>), ...(parsed as Record<string, unknown>) }
      for (const [field, value] of Object.entries(merged)) {
        const expected = (initial as Record<string, unknown>)[field]
        if (expected !== undefined && typeof value !== typeof expected) return initial
      }
      return merged as T
    }
    return typeof parsed === typeof initial ? parsed as T : initial
  } catch {
    return initial
  }
}

/**
 * 页面内的表单与清单只保存在本机浏览器，不写后端、不进入 Git。
 * 读取失败时回退到默认值，写入失败时保持内存状态，不阻断页面。
 */
export function usePersistedState<T>(key: string, initial: T) {
  const storageKey = PREFIX + key
  const [value, setValue] = useState<T>(() => {
    try {
      return readPersisted(localStorage.getItem(storageKey), initial)
    } catch {
      return initial
    }
  })

  useEffect(() => {
    try {
      localStorage.setItem(storageKey, JSON.stringify(value))
    } catch { /* 隐私模式/配额满时忽略 */ }
  }, [storageKey, value])

  return [value, setValue] as const
}
