/** 扩展专用端点和查询键；原模拟仓继续复用 lib/api 与 QK.paper*。 */
import { ApiError } from '@/lib/api'
export type PositionSizingMode = 'fixed' | 'score_tier' | 'score_weight' | 'risk_adjusted'
export interface PositionSizingTier { min_score: number; multiplier: number }
export interface PositionSizingConfig {
  tiers?: PositionSizingTier[]
  missing_score?: 'fixed' | 'skip'
  risk_budget_pct?: number
  max_position_pct?: number | null
}
export interface ExecutionSource {
  strategy_id?: string
  candidate_id?: string
  config?: Record<string, unknown>
  strategy_info?: Record<string, unknown>
  label?: string
  execution_mode?: 'close' | 'intraday'
  max_positions?: number
  entry_pct_equity?: number
  sizing_mode?: PositionSizingMode
  sizing_config?: PositionSizingConfig
  cooldown_days?: number
  symbols?: string[]
}

export interface GroupBatchOptions {
  group_id: string
  initial_cash: number
  name_prefix?: string
  commission_pct?: number
  stamp_tax_pct?: number
  slippage_bps?: number
  execution_mode?: 'intraday' | 'close'
  max_positions?: number
  entry_pct_equity?: number
  sizing_mode?: PositionSizingMode
  sizing_config?: PositionSizingConfig
  cooldown_days?: number
  symbols?: string[]
}

export interface GroupBatchPreview {
  group_id: string
  group_name: string
  revision: string
  rows: Array<{
    strategy_id: string
    name: string
    account_name: string
    status: 'ready' | 'unsupported' | 'existing'
    reason?: string
  }>
}

export interface ExecutionSnapshot {
  strategy_id: string
  name: string
  source: string
  params: Record<string, unknown>
  overrides: Record<string, unknown> & { entry_signals: string[]; exit_signals: string[] }
  symbols: string[] | null
  timeframe?: '1d' | '1m'
  max_positions: number
  max_exposure_pct: number
  position_sizing: string
  sizing_mode?: PositionSizingMode
  sizing_config?: PositionSizingConfig
  initial_capital: number
  fees: { commission_pct: number; stamp_tax_pct: number; slippage_bps: number }
  execution_mode?: 'close' | 'intraday'
  entry_fill?: string
  exit_fill?: string
  paper_max_position_pct?: number | null
  paper_wj_strategy?: string
  entry_pct_equity?: number | null
  cooldown_days?: number | null
}

export interface ExecutionPreview {
  snapshot: ExecutionSnapshot
  revision: string
  differences: string[]
}

export interface ExecutionBinding extends ExecutionPreview {
  enabled: boolean
  status: 'waiting' | 'running' | 'paused' | 'blocked'
  message: string
  last_bar: string | null
  checked_at?: string
  risk_message?: string
  events: Array<{ at: string; symbol: string; side: string; reason: string; message: string; order_id?: string }>
}

export function executionStatusLabel({ enabled, status }: Pick<ExecutionBinding, 'enabled' | 'status'>): string {
  if (status === 'blocked') return '已阻止执行'
  if (!enabled) return '已暂停'
  return status === 'waiting' ? '等待评估' : '已启用'
}

export const executionListKey = ['custom', 'paper-execution', 'bindings'] as const

export const executionKey = (account: string) => ['custom', 'paper-execution', 'state', account] as const

async function request<T>(account: string | null, endpoint: string, method = 'GET', body?: unknown): Promise<T> {
  const controller = new AbortController()
  const timeout = window.setTimeout(() => controller.abort(), 30_000)
  try {
    const query = account === null ? '' : `?account=${encodeURIComponent(account)}`
    const response = await fetch(`/api/custom/paper-execution/${endpoint}${query}`, {
      method, headers: body === undefined ? undefined : { 'Content-Type': 'application/json' },
      body: body === undefined ? undefined : JSON.stringify(body), signal: controller.signal,
    })
    const payload = await response.json().catch(() => null)
    if (!response.ok) {
      const detail = payload?.detail
      const message = typeof detail === 'string' ? detail : Array.isArray(detail) ? detail.map(v => v.msg).join('；') : `策略跟单请求失败 (${response.status})`
      throw new ApiError(response.status === 401 ? `未登录 (401)：${message}` : message, response.status)
    }
    return payload as T
  } catch (error) {
    if (controller.signal.aborted) throw new Error('策略跟单请求超时，请稍后刷新状态核对结果')
    throw error
  } finally {
    window.clearTimeout(timeout)
  }
}

export const executionApi = {
  list: () => request<{ bindings: Array<{ account: string; name: string } & Pick<ExecutionBinding, 'enabled' | 'status' | 'message'>> }>('default', 'bindings'),
  state: (account: string) => request<{ binding: ExecutionBinding | null }>(account, 'state'),
  preview: (account: string, source: ExecutionSource) => request<ExecutionPreview>(account, 'preview', 'POST', source),
  bind: (account: string, source: ExecutionSource, revision: string, disableLegacy: boolean) =>
    request<{ binding: ExecutionBinding }>(account, 'binding', 'PUT', { source, revision, disable_legacy: disableLegacy }),
  enabled: (account: string, enabled: boolean) => request<{ binding: ExecutionBinding }>(account, 'enabled', 'POST', { enabled }),
  sizing: (account: string, sizing_mode: PositionSizingMode, sizing_config: PositionSizingConfig, revision: string) =>
    request<{ binding: ExecutionBinding }>(account, 'binding-sizing', 'PATCH', { sizing_mode, sizing_config, revision }),
  groupPreview: (body: GroupBatchOptions) => request<GroupBatchPreview>(null, 'group-preview', 'POST', body),
  groupCreate: (body: GroupBatchOptions, revision: string) =>
    request<{ created: Array<{ account: string; name: string; strategy_id: string }> }>(null, 'group-create', 'POST', { ...body, revision }),
}

/** 接受完整回测结果或配置；大体量交易记录不发给后端。 */
export function sourceFromReport(value: unknown): ExecutionSource {
  if (!value || typeof value !== 'object' || Array.isArray(value)) throw new Error('请选择有效的策略回测 JSON')
  const report = value as Record<string, unknown>
  if (report.error) throw new Error('失败的回测结果不能用于跟单')
  const config = (report.config ?? report) as Record<string, unknown>
  if (!config || typeof config !== 'object' || Array.isArray(config) || typeof config.strategy_id !== 'string') throw new Error('回测配置缺少策略 ID')
  return { config, strategy_info: report.strategy_info as Record<string, unknown> | undefined, label: '导入的回测配置' }
}
