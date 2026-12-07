/**
 * 看板布局持久化 hook — 后端偏好加载 + 本地改动防抖落盘。
 *
 * 返回 { items, setItems }:
 * - items: 本地有改动取本地, 否则取后端保存布局(规范化), 再退内置默认。
 * - setItems: 本地改动入口; 800ms 防抖保存到 PUT /preferences/dashboard-layout,
 *   与内置默认布局完全一致时存 null(清除), 让代码内置默认可随版本演进。
 */
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import { api, type Preferences } from '@/lib/api'
import { QK } from '@/lib/queryKeys'
import { usePreferences } from '@/lib/useSharedQueries'
import { DEFAULT_LAYOUT } from './registry'
import { normalizeDashboardLayout } from './DashboardGrid'
import { toBlob, type DashboardItem } from './layout'

const SAVE_DEBOUNCE_MS = 800

export function useDashboardLayout(): {
  items: DashboardItem[]
  setItems: (next: DashboardItem[]) => void
} {
  const qc = useQueryClient()
  const { data: prefs } = usePreferences()
  const saved = useMemo(
    () => normalizeDashboardLayout(prefs?.dashboard_layout ?? undefined),
    [prefs?.dashboard_layout],
  )
  const [local, setLocal] = useState<DashboardItem[] | null>(null)
  // 最后一次本地布局 (卸载兜底落盘用)
  const latest = useRef<DashboardItem[] | null>(null)
  // 已成功落盘的内容签名 + 请求序号: 卸载时不重复 PUT, 迟到响应不覆盖新缓存
  const persistedSignature = useRef<string | null>(null)
  const persistSeq = useRef(0)

  const persist = useCallback((items: DashboardItem[]) => {
    const blob = toBlob(items)
    const isDefault = JSON.stringify(blob.items) === JSON.stringify(DEFAULT_LAYOUT)
    const signature = JSON.stringify(blob)
    if (signature === persistedSignature.current) return
    const seq = ++persistSeq.current
    api.saveDashboardLayout(isDefault ? null : blob)
      .then(res => {
        persistedSignature.current = signature
        // 只有最新一次保存的响应能回写缓存, 防止快速连续保存乱序覆盖。
        if (seq !== persistSeq.current) return
        // 同步偏好查询缓存: 保存后立刻离开/返回看板时读到新布局, 而不是 30s
        // staleTime 内的旧缓存 (视觉上像保存失败)。
        qc.setQueryData<Preferences>(QK.preferences, prev =>
          prev ? { ...prev, dashboard_layout: res.dashboard_layout } : prev)
      })
      .catch(() => { /* 保存失败静默: 布局仍在本会话生效, 下次刷新回退上次保存 */ })
  }, [qc])

  useEffect(() => {
    latest.current = local
    if (local === null) return
    const timer = window.setTimeout(() => persist(local), SAVE_DEBOUNCE_MS)
    return () => window.clearTimeout(timer)
  }, [local, persist])

  useEffect(() => () => {
    // 防抖窗口内离开页面 (路由切换/关标签): 立即落盘最后一次布局, 不丢改动。
    if (latest.current) persist(latest.current)
  }, [persist])

  return { items: local ?? saved, setItems: setLocal }
}
