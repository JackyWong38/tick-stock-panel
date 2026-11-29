import React, { useState, useCallback, useMemo, useRef } from 'react'
import { useQuery } from '@tanstack/react-query'
import { useLocation } from 'react-router-dom'
import { motion, AnimatePresence } from 'framer-motion'
import { RefreshCw, ChevronDown, Flame, Settings2, X, Bell, BellOff, AlertCircle } from 'lucide-react'
import { DatePicker } from '@/components/DatePicker'
import { api, type LimitLadderTier, type LimitLadderStock, type MonitorRule, type OverviewMarket } from '@/lib/api'
import { StockPreviewDialog } from '@/components/StockPreviewDialog'
import { toNavItems, type NavItem } from '@/lib/listNav'
import { DimensionMembersDialog, type DimensionKind, type DimensionMembersTarget } from '@/components/DimensionMembersDialog'
import { QK } from '@/lib/queryKeys'
import { storage } from '@/lib/storage'
import { fmtPct, priceColorClass } from '@/lib/format'
import { cnToday } from '@/lib/kline'
import { EmptyState } from '@/components/EmptyState'
import { ErrorState } from '@/components/ErrorState'
import { useTheme } from '@/lib/theme'
import { useCapabilities, usePreferences } from '@/lib/useSharedQueries'
import { SealedBadge } from '@/components/SealedBadge'
import { useDialogBackdrop } from '@/lib/useDialogBackdrop'
import type { ExtColumnDisplayConfig } from '@/lib/watchlist-columns'
import { formatForecastProbability, getLiveForecast, limitForecastKeys, type ForecastRow } from '@/custom/limit-forecast/client'
import './ReviewBoard.css'

// ===== Ext 字段配置 =====

/** 每个字段的完整配置：字段来源 + 渲染方式 */
interface ExtFieldItem {
  /** "config_id.field_name"，空=不显示 */
  field?: string
  /** 渲染配置（分隔符、显示模式、maxTags 等） */
  display?: ExtColumnDisplayConfig
}

interface BrokenFailedConfig {
  /** 炸板：计算N板以上（0=不限，即首板炸板也算） */
  brokenMinBoards?: number
  /** 断板：计算N板以上 */
  failedMinBoards?: number
  /** 是否计算炸板数 */
  brokenCount?: boolean
  /** 是否计算断板数 */
  failedCount?: boolean
  /** 是否显示炸板股票 */
  brokenShow?: boolean
  /** 是否显示断板股票 */
  failedShow?: boolean
}

interface ExtFieldConfig {
  concept?: ExtFieldItem
  industry?: ExtFieldItem
  /** 炸板/断板过滤配置 */
  bf?: BrokenFailedConfig
  /** 显示概念分布统计 */
  showConceptStats?: boolean
  /** 显示行业分布统计 */
  showIndustryStats?: boolean
  /** 显示分组概念分布统计 */
  showConceptGroupStats?: boolean
  /** 显示分组行业分布统计 */
  showIndustryGroupStats?: boolean
}

const DEFAULT_BF: BrokenFailedConfig = {
  brokenMinBoards: 0,
  failedMinBoards: 0,
  brokenCount: true,
  failedCount: true,
  brokenShow: true,
  failedShow: true,
}

function loadExtFields(): ExtFieldConfig {
  const defaults: ExtFieldConfig = {
    concept: { field: 'ext_gn_ths.所属概念', display: { displayMode: 'tag', separator: ';', maxTags: 2 } },
    industry: { field: 'ext_hy_ths.所属同花顺行业', display: { displayMode: 'tag', separator: '-', maxTags: 1 } },
  }
  const raw = storage.limitLadderExtFields.get(defaults) ?? defaults
  // 兼容旧格式 { concept: "id.field", conceptSep: "x" }
  if (typeof raw.concept === 'string') {
    return {
      concept: raw.concept ? { field: raw.concept, display: { displayMode: 'tag', separator: raw.conceptSep } } : undefined,
      industry: raw.industry ? { field: raw.industry, display: { displayMode: 'tag', separator: raw.industrySep } } : undefined,
    }
  }
  return raw
}

/** 根据显示开关过滤 extFields */
function resolveExtFields(fields: ExtFieldConfig, showConcept: boolean, showIndustry: boolean): ExtFieldConfig {
  return {
    concept: showConcept ? fields.concept : undefined,
    industry: showIndustry ? fields.industry : undefined,
    showConceptGroupStats: fields.showConceptGroupStats,
    showIndustryGroupStats: fields.showIndustryGroupStats,
  }
}

export function buildExtColumnsParam(fields: ExtFieldConfig): string | undefined {
  const parts = [...new Set([fields.concept?.field, fields.industry?.field].filter(Boolean))]
  return parts.length > 0 ? parts.join(',') : undefined
}

/** 从 stock row 中取出 ext 字段值，按配置渲染 */
function getExtTags(stock: LimitLadderStock, item?: ExtFieldItem, full = false): string[] {
  if (!item?.field) return []
  const key = item.field.replace('.', '__')
  const v = (stock as unknown as Record<string, unknown>)[key]
  if (v == null) return []
  const str = String(v)
  if (!str) return []

  const cfg = item.display
  if (cfg?.displayMode === 'text') return [str]

  const sep = cfg?.separator?.trim() || null
  const tags = sep
    ? str.split(sep).map(s => s.trim()).filter(Boolean)
    : str.split(/[、,，;；-]/).map(s => s.trim()).filter(Boolean)

  const maxTags = full ? 0 : cfg?.maxTags ?? 0
  const sliced = maxTags > 0 ? tags.slice(0, maxTags) : tags
  const hiddenIndices = maxTags > 0 ? cfg?.hiddenIndices : undefined
  return hiddenIndices?.length
    ? sliced.filter((_, i) => !hiddenIndices.includes(i))
    : sliced
}

// ===== 方向(涨停/跌停) =====

type Direction = 'up' | 'down'

/** 格式化封单量(手/股): 大数转万/亿 */
function fmtSealVol(v: number): string {
  if (v >= 1e8) return (v / 1e8).toFixed(2) + '亿'
  if (v >= 1e4) return (v / 1e4).toFixed(1) + '万'
  return v.toLocaleString()
}

/** 格式化封单额(元): 大数转万/亿 */
function fmtSealAmount(v: number): string {
  if (v >= 1e8) return (v / 1e8).toFixed(2) + '亿'
  if (v >= 1e4) return (v / 1e4).toFixed(0) + '万'
  return v.toFixed(0)
}

// ===== 板块标识 =====

function boardTag(symbol: string): { label: string; cls: string } | null {
  if (/^(300|301)/.test(symbol)) return { label: '创', cls: 'text-[#f97316] bg-[#f97316]/12 border-[#f97316]/25' }
  if (/^688/.test(symbol))       return { label: '科', cls: 'text-cyan-400 bg-cyan-400/12 border-cyan-400/25' }
  if (/\.BJ$/.test(symbol))      return { label: '北', cls: 'text-purple-400 bg-purple-400/12 border-purple-400/25' }
  return null
}

// ===== 状态标识 + 卡片样式 =====

// ===== sealed 降级标识 =====

/** 判定 sealed 是否处于降级状态。
 *  isHistorical 判定基于"用户选的日期是否早于数据最新日", 而非自然日今天
 *  (否则休市日/节假日会把最新交易日误判为历史)。
 */
function useSealedDegrade(asOf: string, latestDate: string | undefined, sealedReady: boolean | undefined, sealedCounts?: { real: number; fake: number; pending: number }) {
  const { data: caps } = useCapabilities()
  const hasDepth = !!caps?.capabilities?.['depth5.batch']
  // 历史判定: 用户主动选了早于最新交易日的日期
  const isHistorical = !!asOf && !!latestDate && asOf < latestDate
  // 降级: 无能力 / 历史日期 / 最新日但 sealed 未就绪
  const degraded = !hasDepth || isHistorical || !sealedReady
  return { degraded, hasDepth, isHistorical, sealedReady, sealedCounts }
}

// ===== 单只股票卡片 =====

const StockCard = React.memo(function StockCard({ stock, forecast, showForecast, extFields, direction, sealMode, monitored, monitorRule, onMonitorChange, hasDepth, onClick, onDimensionClick, active }: {
  stock: LimitLadderStock
  forecast?: ForecastRow
  showForecast?: boolean
  extFields: ExtFieldConfig
  direction: Direction
  sealMode: 'vol' | 'amount'
  monitored: boolean
  monitorRule?: MonitorRule
  onMonitorChange: () => void
  hasDepth: boolean
  onClick: (symbol: string, name?: string) => void
  onDimensionClick: (kind: DimensionKind, value: string, sourceField?: string) => void
  /** 正在 K 线弹窗预览中 → 高亮卡片 */
  active?: boolean
}) {
  const [showMonitorMenu, setShowMonitorMenu] = useState(false)
  const [menuAnchor, setMenuAnchor] = useState<DOMRect | null>(null)
  const code = stock.symbol.replace(/\.BJ$/, '').replace(/\.SZ$/, '').replace(/\.SH$/, '')
  const name = stock.name?.trim() || undefined
  const tag = boardTag(stock.symbol)
  const status = stock.status || (direction === 'down' ? 'limit_down' : 'limit_up')
  const statusLabel = stock.is_one_word ? '一字板' : statusTabs(direction).find(tab => tab.key === status)?.label
  const conceptTags = getExtTags(stock, extFields.concept)
  const industryTags = getExtTags(stock, extFields.industry)
  const isTextConcept = extFields.concept?.display?.displayMode === 'text'
  const isTextIndustry = extFields.industry?.display?.displayMode === 'text'
  const conceptLayout = extFields.concept?.display?.tagLayout ?? 'horizontal'
  const industryLayout = extFields.industry?.display?.tagLayout ?? 'horizontal'

  // 连板数: 按 direction 选字段
  const consecNum = direction === 'down' ? stock.consecutive_limit_downs : stock.consecutive_limit_ups
  const tagCls = 'review-stock-tag'

  const hasTags = conceptTags.length > 0 || industryTags.length > 0

  // 齿轮始终可见: 让免费用户也能看到功能入口, 点开后在菜单内提示权限不足。
  // 有五档盘口能力的用户正常设置; 无能力时保存按钮禁用 + 显示能力提示。
  return (
    <div className="relative group w-full">
      {/* 监控设置按钮 (右上角): 不能嵌在卡片 button 内 */}
      <button
        onClick={e => {
          e.stopPropagation()
          setMenuAnchor(e.currentTarget.getBoundingClientRect())
          setShowMonitorMenu(v => !v)
        }}
        title={monitored ? '封单监控已开启' : '开启封单监控'}
        className={`review-monitor absolute right-1.5 top-1.5 z-20 rounded p-1 transition-colors ${
          monitored ? 'text-amber-500' : 'text-muted'
        }`}
      >
        {monitored ? <Bell className="h-3 w-3" /> : <BellOff className="h-3 w-3" />}
      </button>
      {/* 监控菜单 */}
      {showMonitorMenu && menuAnchor && (
        <MonitorMenu
          stock={stock}
          direction={direction}
          sealMode={sealMode}
          monitorRule={monitorRule}
          anchorRect={menuAnchor}
          hasDepth={hasDepth}
          onClose={() => setShowMonitorMenu(false)}
          onChanged={onMonitorChange}
        />
      )}
      <div
      role="button"
      tabIndex={0}
      onClick={() => onClick(stock.symbol, name)}
      onKeyDown={event => {
        if (event.target !== event.currentTarget || (event.key !== 'Enter' && event.key !== ' ')) return
        event.preventDefault()
        onClick(stock.symbol, name)
      }}
      data-status={status}
      data-active={active || undefined}
      className="review-stock"
    >
      <div className="flex min-h-5 w-full items-center gap-1.5 pr-5">
        {statusLabel && <span className="review-status">{statusLabel}</span>}
        {tag && <span className={`rounded border px-1 py-px text-[9px] leading-none ${tag.cls}`}>{tag.label}</span>}
        {consecNum != null && consecNum > 1 && <span className="review-streak">{tierLabel(consecNum, direction)}</span>}
      </div>
      <div className="flex items-center gap-1.5 w-full min-w-0 pr-4">
        <span className="review-stock-name truncate"
          title={name || '名称数据缺失，请同步标的信息'}>
          {name || '名称待同步'}
        </span>
      </div>
      {/* 代码 + 数字行 */}
      <div className="flex items-center gap-1.5 w-full">
        <span className="review-muted font-mono text-[11px]">{code}</span>
        <span className="ml-auto flex items-center gap-1">
          {stock.sealed_status === 'real' && stock.sealed_vol != null ? (
            /* 已修正真封板: 右侧显示封单(量或额, 替代连板数)。
               sealed_vol 单位是手, 1手=100股, 算金额需 ×100 */
            <span className="text-[10px] font-semibold tabular-nums text-accent/80">
              {sealMode === 'amount' && stock.close
                ? fmtSealAmount(stock.sealed_vol * 100 * stock.close)
                : fmtSealVol(stock.sealed_vol)}
            </span>
          ) : stock.sealed_status === 'pending' ? (
            <span className="text-[9px] text-yellow-500/60 leading-none">待确认</span>
          ) : (
            stock.change_pct != null && (
              <span className={`text-[11px] font-semibold tabular-nums ${priceColorClass(stock.change_pct)}`}>{fmtPct(stock.change_pct)}</span>
            )
          )}
        </span>
      </div>
      {showForecast && <div className="review-stock-forecast" title={forecast ? `历史样本 ${forecast.samples} 个` : '当前未取得足够数据'}>
        <span>下一交易日收盘涨停</span><strong>{formatForecastProbability(forecast?.probability) ?? '—'}</strong>
      </div>}
      {/* 标签行 */}
      {hasTags && (
        <div className="flex flex-col gap-0.5 w-full">
          {industryTags.length > 0 && (
            <div className={`flex gap-1 ${industryLayout === 'vertical' ? 'flex-col items-start' : 'flex-wrap'}`}>
              {industryTags.map((t, i) => (
                <button
                  key={i}
                  type="button"
                  onClick={event => { event.stopPropagation(); onDimensionClick('industry', t, extFields.industry?.field) }}
                  className={`${tagCls} ${isTextIndustry ? 'review-muted' : 'review-industry'}`}
                >
                  {t}
                </button>
              ))}
            </div>
          )}
          {conceptTags.length > 0 && (
            <div className={`flex gap-1 ${conceptLayout === 'vertical' ? 'flex-col items-start' : 'flex-wrap'}`}>
              {conceptTags.map((t, i) => (
                <button
                  key={i}
                  type="button"
                  onClick={event => { event.stopPropagation(); onDimensionClick('concept', t, extFields.concept?.field) }}
                  className={`${tagCls} ${isTextConcept ? 'review-muted' : 'review-concept'}`}
                >
                  {t}
                </button>
              ))}
            </div>
          )}
        </div>
      )}
    </div>
    </div>
  )
})

// ===== 封单监控菜单 =====

function MonitorMenu({ stock, direction, sealMode, monitorRule, anchorRect, hasDepth, onClose, onChanged }: {
  stock: LimitLadderStock
  direction: Direction
  sealMode: 'vol' | 'amount'
  monitorRule?: MonitorRule
  anchorRect: DOMRect
  hasDepth: boolean
  onClose: () => void
  onChanged: () => void
}) {
  const ruleId = `mr_ladder_${stock.symbol.replace(/[^a-zA-Z0-9]/g, '_').toLowerCase()}`
  const existing = monitorRule

  // 推送渠道默认值: 取偏好设置中的全局默认 (已有规则沿用其值)
  const { data: prefs } = usePreferences()
  const webhookDefaultChannels = prefs?.webhook_default_channels ?? []
  const backdrop = useDialogBackdrop(onClose)

  // 单位倍率: 输入值 × 倍率 = 原始单位 (量=手, 额=元)
  const VOL_UNITS = [
    { key: '1', label: '手', mult: 1 },
    { key: '10000', label: '万手', mult: 10000 },
  ]
  const AMT_UNITS = [
    { key: '1', label: '元', mult: 1 },
    { key: '10000', label: '万元', mult: 10000 },
    { key: '100000000', label: '亿元', mult: 100000000 },
  ]

  const [metric, setMetric] = useState<'sealed_vol' | 'sealed_amount'>(
    existing?.metric === 'sealed_amount' || (!existing && sealMode === 'amount') ? 'sealed_amount' : 'sealed_vol'
  )
  const units = metric === 'sealed_amount' ? AMT_UNITS : VOL_UNITS
  // 已有规则: 反算到最大便捷单位 (选能整除的最大倍率); 新建: 额默认亿元, 量默认万手
  const initUnit = (() => {
    if (!existing || !existing.threshold) return metric === 'sealed_amount' ? '100000000' : '10000'
    const thr = existing.threshold
    const matched = [...units].reverse().find(u => thr >= u.mult && thr % u.mult === 0)
    return matched ? matched.key : units[0].key
  })()
  const [unitKey, setUnitKey] = useState(initUnit)
  const [threshold, setThreshold] = useState<string>(() => {
    if (!existing || !existing.threshold) return ''
    const mult = units.find(u => u.key === initUnit)?.mult ?? 1
    return String(existing.threshold / mult)
  })
  // 推送渠道 (多选): 新建取全局默认, 已有规则沿用其 webhook_channels
  const [pushChannels, setPushChannels] = useState<string[]>(
    existing?.webhook_channels ?? webhookDefaultChannels,
  )
  const togglePushChannel = (ch: string) =>
    setPushChannels(cur => cur.includes(ch) ? cur.filter(c => c !== ch) : [...cur, ch])
  const [saving, setSaving] = useState(false)

  const warnLabel = direction === 'down' ? '翘板预警' : '炸板预警'

  // 切 metric 时重置单位 (额默认亿元, 量默认万手) + 清空阈值
  const switchMetric = (m: 'sealed_vol' | 'sealed_amount') => {
    setMetric(m)
    // 额选亿元(key=100000000), 量选万手(key=10000)
    const defaultKey = m === 'sealed_amount' ? '100000000' : '10000'
    setUnitKey(defaultKey)
    setThreshold('')
  }

  const handleSave = async () => {
    const inputValue = Number(threshold)
    if (!threshold || isNaN(inputValue) || inputValue < 0) return
    const mult = units.find(u => u.key === unitKey)?.mult ?? 1
    const thr = Math.round(inputValue * mult)  // 换算回原始单位 (量=手, 额=元)
    setSaving(true)
    try {
      await api.monitorRuleSave({
        id: ruleId,
        name: `封单监控 · ${stock.name ?? stock.symbol}`,
        enabled: true,
        type: 'ladder',
        scope: 'symbols',
        symbols: [stock.symbol],
        direction: direction === 'down' ? 'down' : 'up',
        metric,
        threshold: thr,
        conditions: [],
        logic: 'and',
        cooldown_seconds: existing?.cooldown_seconds ?? 600,
        severity: 'warn',
        message: '',
        webhook_channels: pushChannels,
      } as MonitorRule)
      onChanged()
      onClose()
    } catch { /* toast 已在 api 层处理 */ }
    finally { setSaving(false) }
  }

  const handleRemove = async () => {
    setSaving(true)
    try {
      await api.monitorRuleDelete(ruleId)
      onChanged()
      onClose()
    } catch { /* ignore */ }
    finally { setSaving(false) }
  }

  // 基于齿轮按钮位置算菜单坐标 (fixed 定位, 脱离父级 overflow-hidden 裁剪)
  const MENU_W = 240  // w-60 = 15rem = 240px
  const MENU_H = 370  // 预估高度 (推送渠道可换行)
  const anchorRight = anchorRect.right
  const anchorBottom = anchorRect.bottom
  // 水平: 默认右对齐齿轮; 超出右边则左移
  const left = Math.max(8, Math.min(anchorRight - MENU_W, window.innerWidth - MENU_W - 8))
  // 垂直: 默认在齿轮下方; 超出底部则上方
  const top = anchorBottom + MENU_H > window.innerHeight
    ? Math.max(8, anchorRect.top - MENU_H)
    : anchorBottom + 4

  return (
    <>
      <div className="fixed inset-0 z-40" {...backdrop} />
      <div
        className="fixed z-50 w-60 rounded-lg bg-surface border border-border shadow-xl text-xs overflow-hidden"
        style={{ left, top }}
      >
        {/* 标题栏: 股票名 + 预警类型 */}
        <div className="flex items-center justify-between px-3 py-2 border-b border-border bg-elevated/40">
          <div className="flex items-center gap-1.5 min-w-0">
            <Bell className="h-3.5 w-3.5 text-amber-400 shrink-0" />
            <span className="font-medium text-foreground truncate">{stock.name ?? stock.symbol}</span>
          </div>
          <button onClick={onClose} className="text-muted hover:text-foreground shrink-0"><X className="h-3.5 w-3.5" /></button>
        </div>

        <div className="px-3 py-2.5 space-y-2.5">
          {/* 预警类型徽章 */}
          <div className="flex items-center gap-2">
            <span className="text-[10px] text-muted shrink-0">类型</span>
            <span className={`px-1.5 py-0.5 rounded text-[10px] font-medium ${direction === 'down' ? 'bg-bear/15 text-bear' : 'bg-bull/15 text-bull'}`}>
              {warnLabel}
            </span>
          </div>

          {/* 监控指标: 段控风格 */}
          <div className="flex items-center gap-2">
            <span className="text-[10px] text-muted shrink-0 w-8">指标</span>
            <div className="flex gap-0.5 flex-1 bg-elevated/50 rounded p-0.5">
              <button
                onClick={() => switchMetric('sealed_vol')}
                className={`flex-1 px-2 py-1 rounded text-[11px] transition-colors ${metric === 'sealed_vol' ? 'bg-surface text-foreground shadow-sm' : 'text-muted hover:text-secondary'}`}
              >封单量</button>
              <button
                onClick={() => switchMetric('sealed_amount')}
                className={`flex-1 px-2 py-1 rounded text-[11px] transition-colors ${metric === 'sealed_amount' ? 'bg-surface text-foreground shadow-sm' : 'text-muted hover:text-secondary'}`}
              >封单额</button>
            </div>
          </div>

          {/* 阈值: 输入 + 单位 */}
          <div className="flex items-center gap-2">
            <span className="text-[10px] text-muted shrink-0 w-8">阈值</span>
            <input
              type="number"
              value={threshold}
              onChange={e => setThreshold(e.target.value)}
              placeholder="≤ 报警"
              className="flex-1 min-w-0 h-7 px-2 rounded bg-base border border-border text-foreground text-center tabular-nums placeholder:text-muted/40 focus:outline-none focus:border-accent/50"
            />
            <select
              value={unitKey}
              onChange={e => setUnitKey(e.target.value)}
              className="h-7 px-1.5 rounded bg-base border border-border text-secondary text-[11px] focus:outline-none focus:border-accent/50 cursor-pointer"
            >
              {units.map(u => (
                <option key={u.key} value={u.key}>{u.label}</option>
              ))}
            </select>
          </div>

          {/* 推送渠道: 多选胶囊标签 */}
          <div className="flex items-start gap-2">
            <span className="text-[10px] text-muted shrink-0 w-8">推送</span>
            <div className="flex flex-wrap gap-1">
              {([
                { key: 'feishu', label: '飞书' },
                { key: 'wecom', label: '企微' },
                { key: 'custom', label: '第三方' },
                { key: 'email', label: '邮件' },
              ] as const).map(ch => {
                const on = pushChannels.includes(ch.key)
                return (
                  <button
                    key={ch.key}
                    type="button"
                    onClick={() => togglePushChannel(ch.key)}
                    className={`inline-flex items-center gap-1 px-2 py-1 rounded-full text-[10px] font-medium transition-colors border cursor-pointer ${
                      on
                        ? 'bg-accent/15 text-accent border-accent/40'
                        : 'bg-elevated/40 text-muted border-border hover:text-secondary'
                    }`}
                  >
                    <span className={`w-1.5 h-1.5 rounded-full ${on ? 'bg-accent' : 'bg-muted/50'}`} />
                    {ch.label}
                  </button>
                )
              })}
            </div>
          </div>

          {/* 权限提示 (免费用户) */}
          {!hasDepth && (
            <div className="flex items-start gap-1.5 rounded border border-amber-400/30 bg-amber-400/5 px-2 py-1.5 text-[10px] leading-relaxed text-amber-400/90">
              <AlertCircle className="h-3 w-3 shrink-0 mt-px" />
              <span>当前 Key 权限无法获取五档行情,后续会适配免费数据源</span>
            </div>
          )}
        </div>

        {/* 底部按钮区 */}
        <div className="flex items-center gap-2 px-3 py-2.5 border-t border-border bg-elevated/30">
          {existing && (
            <button
              onClick={handleRemove}
              disabled={saving || !hasDepth}
              className="shrink-0 h-7 px-2.5 rounded text-[11px] text-muted hover:text-danger hover:bg-danger/5 disabled:opacity-40 disabled:cursor-not-allowed cursor-pointer transition-colors"
            >关闭监控</button>
          )}
          <button
            onClick={handleSave}
            disabled={saving || !threshold || !hasDepth}
            title={!hasDepth ? '五档盘口(批量)数据不可用' : ''}
            className="flex-1 h-7 rounded text-[11px] font-medium transition-all cursor-pointer disabled:opacity-40 disabled:cursor-not-allowed bg-accent text-white hover:bg-accent/90 active:scale-[0.98] disabled:active:scale-100"
          >
            {saving ? '保存中…' : !hasDepth ? '五档盘口不可用' : existing ? '更新监控' : '开启监控'}
          </button>
        </div>
      </div>
    </>
  )
}

// ===== 过滤（多选） =====

type FilterKey = 'limit_up' | 'broken' | 'failed' | 'limit_down' | 'recovery' | 'main' | 'chinext' | 'star' | 'bj' | 'st'

const STATUS_TABS_UP: { key: FilterKey; label: string }[] = [
  { key: 'limit_up', label: '涨停' },
  { key: 'broken', label: '炸板' },
  { key: 'failed', label: '断板' },
]

const STATUS_TABS_DOWN: { key: FilterKey; label: string }[] = [
  { key: 'limit_down', label: '跌停' },
  { key: 'recovery', label: '翘板' },
  { key: 'failed', label: '止跌' },
]

function statusTabs(direction: Direction) {
  return direction === 'down' ? STATUS_TABS_DOWN : STATUS_TABS_UP
}

const BOARD_TABS: { key: FilterKey; label: string }[] = [
  { key: 'main', label: 'A主板' },
  { key: 'chinext', label: '创业板' },
  { key: 'star', label: '科创板' },
  { key: 'bj', label: '北交所' },
  { key: 'st', label: 'ST' },
]

function matchFilter(stock: LimitLadderStock, key: FilterKey): boolean {
  const s = stock.symbol
  const n = (stock.name ?? '').toUpperCase()
  switch (key) {
    case 'limit_up':
      return stock.status === 'limit_up' || !stock.status
    case 'limit_down':
      return stock.status === 'limit_down'
    case 'broken':
      return stock.status === 'broken'
    case 'recovery':
      return stock.status === 'recovery'
    case 'failed':
      return stock.status === 'failed'
    case 'main':
      return !/^(300|301|688)/.test(s) && !/\.BJ$/.test(s) && !n.includes('ST')
    case 'chinext':
      return /^(300|301)/.test(s)
    case 'star':
      return /^688/.test(s)
    case 'bj':
      return /\.BJ$/.test(s)
    case 'st':
      return n.includes('ST')
  }
}

function isStatusKey(key: FilterKey): boolean {
  return key === 'limit_up' || key === 'limit_down' || key === 'broken' || key === 'recovery' || key === 'failed'
}

function filterTiers(tiers: LimitLadderTier[], keys: Set<FilterKey>, bf?: BrokenFailedConfig): LimitLadderTier[] {
  const cfg = { ...DEFAULT_BF, ...bf }
  if (keys.size === 0) return tiers

  const statusKeys = [...keys].filter(isStatusKey)
  const boardKeys = [...keys].filter(k => !isStatusKey(k))

  return tiers
    .map(t => ({
      ...t,
      stocks: t.stocks.filter(s => {
        // 炸板/翘板：先按 boards 阈值过滤 (broken 涨停侧, recovery 跌停侧共用 broken 配置)
        const isBrokenLike = s.status === 'broken' || s.status === 'recovery'
        if (isBrokenLike && (cfg.brokenMinBoards ?? 0) > 0 && t.boards < (cfg.brokenMinBoards ?? 0)) return false
        // 断板/止跌：按 boards 阈值过滤 (failed 涨跌停两侧共用)
        if (s.status === 'failed' && (cfg.failedMinBoards ?? 0) > 0 && t.boards < (cfg.failedMinBoards ?? 0)) return false
        // 炸板/翘板：是否显示
        if (isBrokenLike && !cfg.brokenShow) return false
        // 断板/止跌：是否显示
        if (s.status === 'failed' && !cfg.failedShow) return false
        // 状态组 AND 板块组：两组各至少匹配一个
        const statusOk = statusKeys.length === 0 || statusKeys.some(k => matchFilter(s, k))
        if (!statusOk) return false
        const boardOk = boardKeys.length === 0 || boardKeys.some(k => matchFilter(s, k))
        if (!boardOk) return false
        return true
      }),
    }))
    .map(t => ({ ...t, count: t.stocks.length }))
    .filter(t => t.count > 0)
}

// ===== 过滤持久化 =====

function defaultFilterKeys(direction: Direction): Set<FilterKey> {
  return new Set([direction === 'down' ? 'limit_down' : 'limit_up', 'main', 'chinext', 'star', 'bj'])
}

function loadFilterKeys(): Set<FilterKey> {
  const arr = storage.limitLadderBoard.get([])
  const allTabs = [...STATUS_TABS_UP, ...BOARD_TABS]
  const valid = arr.filter((k): k is FilterKey => allTabs.some(t => t.key === k))
  return valid.length > 0 ? new Set(valid) : defaultFilterKeys('up')
}

// ===== 梯队颜色 =====

function tierLabel(n: number, direction: Direction): string {
  if (direction === 'down') return n === 1 ? '首跌' : `${n}连跌`
  return n === 1 ? '首板' : `${n}板`
}

function MarketPulse({ market, counts }: { market?: OverviewMarket; counts?: { up: number; down: number } }) {
  const index = market?.indices.find(quote => quote.symbol === '000001.SH')
  const price = index?.last_price ?? index?.close
  const breadth = market?.breadth
  const limitUp = counts?.up ?? market?.limit?.limit_up
  const limitDown = counts?.down ?? market?.limit?.limit_down
  return (
    <div className="review-pulse" aria-label="市场概况">
      <div className="flex items-baseline justify-between gap-3">
        <span className="review-muted text-xs font-semibold">上证指数</span>
        <div className="flex flex-wrap items-baseline justify-end gap-x-2 tabular-nums">
          <strong className="text-2xl font-black leading-none">{price?.toFixed(2) ?? '—'}</strong>
          {index?.change_pct != null && (
            <span className={`text-xs font-bold ${priceColorClass(index.change_pct)}`}>{fmtPct(index.change_pct / 100)}</span>
          )}
        </div>
      </div>
      {breadth && breadth.total > 0 && (
        <div className="review-breadth">
          <span className="text-bull">涨 <strong>{breadth.up}</strong></span>
          <div className="review-breadth-track" aria-hidden="true">
            <span className="bg-bull" style={{ width: `${breadth.up_pct}%` }} />
            <span className="grow" />
            <span className="bg-bear" style={{ width: `${breadth.down_pct}%` }} />
          </div>
          <span className="text-bear">跌 <strong>{breadth.down}</strong></span>
        </div>
      )}
      <div className="flex flex-wrap gap-x-3 gap-y-1 text-[11px] tabular-nums review-muted">
        {limitUp != null && <span>涨停 <b className="review-accent">{limitUp}</b></span>}
        {limitDown != null && <span>跌停 <b className="review-accent">{limitDown}</b></span>}
        {breadth && <span>平 <b>{breadth.flat}</b></span>}
      </div>
    </div>
  )
}

function TagStats({ title, tiers, extFields, fieldKey, selectedTag, onSelect, onDimensionClick, direction }: {
  title: string
  tiers: LimitLadderTier[]
  extFields: ExtFieldConfig
  fieldKey: 'concept' | 'industry'
  selectedTag: { fieldKey: 'concept' | 'industry'; tag: string } | null
  onSelect: (sel: { fieldKey: 'concept' | 'industry'; tag: string } | null) => void
  onDimensionClick: (kind: DimensionKind, value: string, sourceField?: string) => void
  direction: Direction
}) {
  const [expanded, setExpanded] = useState(false)
  const mainStatus = direction === 'down' ? 'limit_down' : 'limit_up'
  const field = extFields[fieldKey]
  const { stats, total } = useMemo(() => {
    const counts = new Map<string, number>()
    let total = 0
    for (const tier of tiers) {
      for (const stock of tier.stocks) {
        if (stock.status && stock.status !== mainStatus) continue
        total++
        for (const tag of new Set(getExtTags(stock, field, true))) counts.set(tag, (counts.get(tag) ?? 0) + 1)
      }
    }
    return { stats: [...counts.entries()].sort((a, b) => b[1] - a[1]), total }
  }, [tiers, field, mainStatus])
  if (!stats.length) return null
  const selected = selectedTag?.fieldKey === fieldKey ? selectedTag.tag : null
  const shown = expanded ? stats : stats.filter(([name], idx) => idx < 10 || name === selected)

  return (
    <div className="review-topics" role="group" aria-label={title}>
      <span className="review-topic-label">{title}</span>
      <button type="button" className="review-pill" aria-pressed={!selectedTag} onClick={() => onSelect(null)}>
        全部 <span>{total}</span>
      </button>
      {shown.map(([name, count], idx) => (
        <button key={name} type="button" className="review-pill" data-tone={idx % 5}
          aria-pressed={selected === name} onClick={() => onSelect({ fieldKey, tag: name })}>
          {name} <span>{count}</span>
        </button>
      ))}
      {stats.length > 10 && (
        <button type="button" className="review-pill review-more" aria-expanded={expanded} onClick={() => setExpanded(v => !v)}>
          {expanded ? '收起' : `更多 ${stats.length - shown.length}`}
          <ChevronDown className={`size-3 ${expanded ? 'rotate-180' : ''}`} />
        </button>
      )}
      {selected && (
        <button type="button" className="review-pill review-more" onClick={() => onDimensionClick(fieldKey, selected, field?.field)}>
          查看成分股
        </button>
      )}
    </div>
  )
}

// ===== 梯队分组 =====

/** 与 TierGroup 卡片展示一致的过滤+排序 (监控优先 → 状态 → 封单量), 供切股导航列表复用 */
function sortLadderStocks(
  stocks: LimitLadderStock[],
  opts: {
    monitoredSymbols: Set<string>
    sealMode: 'vol' | 'amount'
    selectedTag: { fieldKey: 'concept' | 'industry'; tag: string } | null
    extFields: ExtFieldConfig
  },
): LimitLadderStock[] {
  return [...stocks]
    .filter(s => {
      if (!opts.selectedTag) return true
      const item = opts.extFields[opts.selectedTag.fieldKey]
      if (!item) return true
      const tags = getExtTags(s, item, true)
      return tags.includes(opts.selectedTag.tag)
    })
    .sort((a, b) => {
      // 开启监控的卡片排到分组最前
      const ma = opts.monitoredSymbols.has(a.symbol) ? 0 : 1
      const mb = opts.monitoredSymbols.has(b.symbol) ? 0 : 1
      if (ma !== mb) return ma - mb
      const ord = (s: string) => {
        if (s === 'limit_up' || s === 'limit_down' || !s) return 0
        if (s === 'broken' || s === 'recovery') return 1
        return 2
      }
      const oa = ord(a.status ?? '')
      const ob = ord(b.status ?? '')
      if (oa !== ob) return oa - ob
      // 同状态(主状态=涨停/跌停)内: 按封单从高到低排, 无封单排末尾。
      // 封单额 = sealed_vol(手) × 100 × close, 与展示口径一致。
      if (oa === 0) {
        const sealVal = (s: LimitLadderStock) => {
          if (s.sealed_vol == null) return -1
          return opts.sealMode === 'amount' && s.close
            ? s.sealed_vol * 100 * s.close
            : s.sealed_vol
        }
        return sealVal(b) - sealVal(a)
      }
      return 0
    })
}

function TierGroup({ tier, referenceStocks, forecasts, extFields, bf, onStockClick, selectedTag, onSelectTag, onDimensionClick, direction, sealMode, monitoredSymbols, ladderRules, onMonitorChange, hasDepth, activeSymbol }: {
  tier: LimitLadderTier
  referenceStocks: LimitLadderStock[]
  forecasts?: Map<string, ForecastRow>
  extFields: ExtFieldConfig
  bf?: BrokenFailedConfig
  onStockClick: (symbol: string, name?: string) => void
  selectedTag: { fieldKey: 'concept' | 'industry'; tag: string } | null
  onSelectTag: (sel: { fieldKey: 'concept' | 'industry'; tag: string } | null) => void
  onDimensionClick: (kind: DimensionKind, value: string, sourceField?: string) => void
  direction: Direction
  sealMode: 'vol' | 'amount'
  monitoredSymbols: Set<string>
  ladderRules: Map<string, MonitorRule>
  onMonitorChange: () => void
  hasDepth: boolean
  /** 正在 K 线弹窗预览中 → 高亮对应卡片 */
  activeSymbol?: string | null
}) {
  const isDarkTheme = useTheme() === 'dark'
  const [open, setOpen] = useState(true)
  const cfg = { ...DEFAULT_BF, ...bf }
  const mainStatus = direction === 'down' ? 'limit_down' : 'limit_up'
  const brokenStatus = direction === 'down' ? 'recovery' : 'broken'
  const luCount = referenceStocks.filter(s => s.status === mainStatus || !s.status).length
  const brCount = referenceStocks.filter(s => s.status === brokenStatus).length
  const faCount = referenceStocks.filter(s => s.status === 'failed').length
  const eligible = luCount + brCount + faCount
  const rate = tier.boards > 1 && eligible > 0 ? (luCount / eligible * 100).toFixed(1) : null

  // 分组概念/行业统计
  const groupConceptStats = useMemo(() => {
    if (!extFields.showConceptGroupStats || !extFields.concept?.field) return []
    const counts = new Map<string, number>()
    for (const s of tier.stocks) {
      if (s.status && s.status !== mainStatus) continue
      for (const tag of getExtTags(s, extFields.concept)) {
        counts.set(tag, (counts.get(tag) || 0) + 1)
      }
    }
    return [...counts.entries()].sort((a, b) => b[1] - a[1])
  }, [tier.stocks, extFields, mainStatus])

  const groupIndustryStats = useMemo(() => {
    if (!extFields.showIndustryGroupStats || !extFields.industry?.field) return []
    const counts = new Map<string, number>()
    for (const s of tier.stocks) {
      if (s.status && s.status !== mainStatus) continue
      for (const tag of getExtTags(s, extFields.industry)) {
        counts.set(tag, (counts.get(tag) || 0) + 1)
      }
    }
    return [...counts.entries()].sort((a, b) => b[1] - a[1])
  }, [tier.stocks, extFields, mainStatus])

  const hasGroupStats = groupConceptStats.length > 0 || groupIndustryStats.length > 0

  return (
    <section className="review-tier">
      <button
        type="button"
        onClick={() => setOpen(v => !v)}
        aria-expanded={open}
        aria-controls={`ladder-tier-${tier.boards}`}
        className="review-tier-label"
      >
        <span className="review-tier-number">{tierLabel(tier.boards, direction)}</span>
        <span className="review-tier-stats">
          <span>{luCount}{direction === 'down' ? '跌停' : '封板'}</span>
          {cfg.brokenCount && brCount > 0 && <span>{brCount}{direction === 'down' ? '翘板' : '炸板'}</span>}
          {cfg.failedCount && faCount > 0 && <span>{faCount}{direction === 'down' ? '止跌' : '断板'}</span>}
        </span>
        {rate != null && (
          <span className="review-tier-rate" title="按本档全部触板和晋级候选统计">
            {direction === 'down' ? '续跌率' : '晋级率'} {rate}%
          </span>
        )}
        <ChevronDown className={`review-tier-chevron size-3.5 ${open ? 'rotate-180' : ''}`} aria-hidden="true" />
      </button>
      {open && (
          <div id={`ladder-tier-${tier.boards}`} className="review-tier-content">
            {/* 分组统计 */}
            {hasGroupStats && (
              <div className="px-3 pt-1 pb-2 space-y-1">
                {groupConceptStats.length > 0 && (
                  <div className="flex flex-wrap gap-1 items-center">
                    <span className="text-[9px] tracking-wider text-yellow-700/80 dark:text-yellow-400/70 mr-0.5">概念</span>
                    {groupConceptStats.slice(0, 20).map(([name, count]) => {
                      const isSelected = selectedTag?.fieldKey === 'concept' && selectedTag?.tag === name
                      return (
                        <button
                          key={name}
                          onClick={() => {
                            onSelectTag(isSelected ? null : { fieldKey: 'concept', tag: name })
                            onDimensionClick('concept', name, extFields.concept?.field)
                          }}
                          className="text-[10px] px-1.5 py-0.5 rounded-sm whitespace-nowrap cursor-pointer hover:brightness-110 transition-all"
                          style={{
                            color: isSelected
                              ? (isDarkTheme ? '#fff' : 'rgb(161,98,7)')
                              : (isDarkTheme ? 'rgba(250,204,21,0.8)' : 'rgba(161,98,7,0.9)'),
                            backgroundColor: isSelected
                              ? `rgba(234,179,8,${isDarkTheme ? 0.7 : 0.28})`
                              : `rgba(234,179,8,${isDarkTheme ? 0.12 : 0.1})`,
                            outline: isSelected ? `1px solid rgba(${isDarkTheme ? '250,204,21' : '161,98,7'},0.8)` : 'none',
                            outlineOffset: 1,
                          }}
                        >
                          {name}<span className="ml-0.5" style={{ opacity: isSelected ? 0.8 : 0.6 }}>{count}</span>
                        </button>
                      )
                    })}
                  </div>
                )}
                {groupIndustryStats.length > 0 && (
                  <div className="flex flex-wrap gap-1 items-center">
                    <span className="text-[9px] tracking-wider text-blue-700/80 dark:text-blue-400/70 mr-0.5">行业</span>
                    {groupIndustryStats.slice(0, 20).map(([name, count]) => {
                      const isSelected = selectedTag?.fieldKey === 'industry' && selectedTag?.tag === name
                      return (
                        <button
                          key={name}
                          onClick={() => {
                            onSelectTag(isSelected ? null : { fieldKey: 'industry', tag: name })
                            onDimensionClick('industry', name, extFields.industry?.field)
                          }}
                          className="text-[10px] px-1.5 py-0.5 rounded-sm whitespace-nowrap cursor-pointer hover:brightness-110 transition-all"
                          style={{
                            color: isSelected
                              ? (isDarkTheme ? '#fff' : 'rgb(29,78,216)')
                              : (isDarkTheme ? 'rgba(96,165,250,0.8)' : 'rgba(29,78,216,0.9)'),
                            backgroundColor: isSelected
                              ? `rgba(59,130,246,${isDarkTheme ? 0.7 : 0.22})`
                              : `rgba(59,130,246,${isDarkTheme ? 0.12 : 0.08})`,
                            outline: isSelected ? `1px solid rgba(${isDarkTheme ? '96,165,250' : '29,78,216'},0.8)` : 'none',
                            outlineOffset: 1,
                          }}
                        >
                          {name}<span className="ml-0.5" style={{ opacity: isSelected ? 0.8 : 0.6 }}>{count}</span>
                        </button>
                      )
                    })}
                  </div>
                )}
              </div>
            )}
            <div className="review-stock-grid">
              {tier.stocks.map(s => (
                <StockCard
                  key={`${s.symbol}-${s.status}`}
                  stock={s}
                  forecast={direction === 'up' ? forecasts?.get(s.symbol) : undefined}
                  showForecast={direction === 'up' && Boolean(forecasts)}
                  extFields={extFields}
                  direction={direction}
                  sealMode={sealMode}
                  monitored={monitoredSymbols.has(s.symbol)}
                  monitorRule={ladderRules.get(s.symbol)}
                  onMonitorChange={onMonitorChange}
                  hasDepth={hasDepth}
                  onClick={onStockClick}
                  onDimensionClick={onDimensionClick}
                  active={activeSymbol === s.symbol}
                />
              ))}
            </div>
          </div>
      )}
    </section>
  )
}

// ===== 字段配置弹窗 =====

type SchemaOption = { id: string; label: string; columns: { name: string; label: string }[] }

/** 开关行 */
function Toggle({ label, checked, onChange }: { label: string; checked: boolean; onChange: (v: boolean) => void }) {
  return (
    <label className="flex items-center justify-between gap-2 text-xs cursor-pointer">
      <span className="text-secondary">{label}</span>
      <span
        role="switch"
        aria-checked={checked}
        onClick={() => onChange(!checked)}
        style={{ width: 32, height: 18, position: 'relative', borderRadius: 9, transition: 'background-color 0.15s', cursor: 'pointer' }}
        className={checked ? 'bg-accent/60' : 'bg-border'}
      >
        <span
          style={{
            position: 'absolute', top: 2, left: 0, width: 14, height: 14, borderRadius: '50%', background: '#fff',
            transition: 'transform 0.15s', transform: checked ? 'translateX(16px)' : 'translateX(2px)',
          }}
        />
      </span>
    </label>
  )
}

/** 数字输入行 */
function NumInput({ label, value, onChange, min, max, placeholder }: {
  label: string; value: number | undefined; onChange: (v: number | undefined) => void; min?: number; max?: number; placeholder?: string
}) {
  return (
    <label className="flex items-center justify-between gap-2 text-xs">
      <span className="text-secondary">{label}</span>
      <input
        type="number"
        min={min}
        max={max}
        value={value ?? ''}
        onChange={e => {
          let v = e.target.value ? Number(e.target.value) : undefined
          if (v != null) {
            if (min != null && v < min) v = min
            if (max != null && v > max) v = max
          }
          onChange(v)
        }}
        placeholder={placeholder}
        className="w-16 h-7 bg-elevated border border-border rounded text-xs text-foreground text-center px-1 placeholder:text-muted focus:outline-none focus:border-accent/50"
      />
    </label>
  )
}

/** 字段选择下拉 */
function FieldSelect({ value, onChange, options }: {
  value: string; onChange: (v: string) => void; options: SchemaOption[]
}) {
  return (
    <div className="flex-1 min-w-0 overflow-hidden">
      <select
        value={value}
        onChange={e => onChange(e.target.value)}
        className="w-full h-7 bg-elevated border border-border rounded text-xs text-foreground px-2 focus:outline-none focus:border-accent/50"
      >
      <option value="">不显示</option>
      {options.map(o => (
        <optgroup key={o.id} label={o.label}>
          {o.columns.map(col => (
            <option key={`${o.id}.${col.name}`} value={`${o.id}.${col.name}`}>
              {col.label || col.name}
            </option>
          ))}
        </optgroup>
      ))}
    </select>
    </div>
  )
}

/** 扩展字段配置区（概念/行业） */
function ExtFieldSection({ item, onChange, options }: {
  item: ExtFieldItem | undefined
  onChange: (item: ExtFieldItem | undefined) => void
  options: SchemaOption[]
}) {
  const field = item?.field ?? ''
  const cfg = item?.display
  const displayMode = cfg?.displayMode ?? 'tag'

  const updateDisplay = (patch: Partial<ExtColumnDisplayConfig>) => {
    onChange({ field, display: { displayMode: 'tag', ...cfg, ...patch } })
  }

  return (
    <div className="space-y-2.5">
      <div className="flex items-center gap-2">
        <span className="text-xs text-secondary shrink-0 w-16">选择字段</span>
        <FieldSelect value={field} onChange={v => onChange(v ? { field: v, display: { displayMode: 'tag' } } : undefined)} options={options} />
      </div>
      {!field ? null : (
        <>
          <div className="flex items-center gap-2">
            <span className="text-xs text-secondary shrink-0 w-16">显示模式</span>
            <div className="flex flex-1 min-w-0 rounded overflow-hidden border border-border">
              <button onClick={() => updateDisplay({ displayMode: 'tag' })} className={`flex-1 py-1 text-xs transition-colors ${displayMode === 'tag' ? 'bg-accent/15 text-accent' : 'bg-elevated text-secondary'}`}>标签</button>
              <button onClick={() => updateDisplay({ displayMode: 'text' })} className={`flex-1 py-1 text-xs transition-colors border-l border-border ${displayMode === 'text' ? 'bg-accent/15 text-accent' : 'bg-elevated text-secondary'}`}>文本</button>
            </div>
          </div>
          {displayMode === 'tag' && (
            <div>
              <div className="flex items-center gap-2">
                <span className="text-xs text-secondary shrink-0 w-16">分隔符</span>
                <input
                  type="text"
                  value={cfg?.separator ?? ''}
                  onChange={e => updateDisplay({ separator: e.target.value })}
                  placeholder="留空"
                  className="flex-1 min-w-0 h-7 bg-elevated border border-border rounded text-xs text-foreground px-2 placeholder:text-muted focus:outline-none focus:border-accent/50"
                />
              </div>
              <div className="text-[10px] text-muted mt-1" style={{ paddingLeft: 72 }}>
                留空自动识别：、 , ， ; ； -
              </div>
            </div>
          )}
          {displayMode === 'tag' && (
            <div className="flex items-center gap-2">
              <span className="text-xs text-secondary shrink-0 w-16">显示前N个</span>
              <input
                type="number" min={0}
                value={cfg?.maxTags ?? ''}
                onChange={e => {
                  const v = e.target.value ? Number(e.target.value) : undefined
                  updateDisplay({ maxTags: v, ...(v ? {} : { hiddenIndices: undefined }) })
                }}
                placeholder="不限制"
                className="flex-1 min-w-0 h-7 bg-elevated border border-border rounded text-xs text-foreground px-2 placeholder:text-muted focus:outline-none focus:border-accent/50"
              />
            </div>
          )}
          {displayMode === 'tag' && (cfg?.maxTags ?? 0) > 0 && (
            <div className="flex items-center gap-2">
              <span className="text-xs text-secondary shrink-0 w-16">显示位置</span>
              <div className="flex flex-wrap gap-1">
                {Array.from({ length: cfg!.maxTags! }, (_, i) => {
                  const hidden = cfg?.hiddenIndices?.includes(i)
                  return (
                    <button
                      key={i}
                      onClick={() => {
                        const cur = cfg?.hiddenIndices ?? []
                        const next = hidden ? cur.filter(x => x !== i) : [...cur, i]
                        updateDisplay({ hiddenIndices: next.length ? next : undefined })
                      }}
                      className={`w-6 h-6 rounded text-[10px] font-medium transition-colors ${hidden ? 'bg-elevated text-muted line-through' : 'bg-accent/15 text-accent'}`}
                    >{i + 1}</button>
                  )
                })}
              </div>
            </div>
          )}
          {displayMode === 'tag' && (
            <div className="flex items-center gap-2">
              <span className="text-xs text-secondary shrink-0 w-16">排列方向</span>
              <div className="flex flex-1 min-w-0 rounded overflow-hidden border border-border">
                <button onClick={() => updateDisplay({ tagLayout: 'horizontal' })} className={`flex-1 py-1 text-xs transition-colors ${(cfg?.tagLayout ?? 'horizontal') === 'horizontal' ? 'bg-accent/15 text-accent' : 'bg-elevated text-secondary'}`}>横</button>
                <button onClick={() => updateDisplay({ tagLayout: 'vertical' })} className={`flex-1 py-1 text-xs transition-colors border-l border-border ${cfg?.tagLayout === 'vertical' ? 'bg-accent/15 text-accent' : 'bg-elevated text-secondary'}`}>竖</button>
              </div>
            </div>
          )}
          <div className="flex justify-end">
            <button onClick={() => onChange({ field, display: { displayMode: 'tag' } })} className="text-[10px] text-muted hover:text-foreground">恢复默认</button>
          </div>
        </>
      )}
    </div>
  )
}

/** 炸板/断板配置区 */
function BrokenFailedSection({ bf, onChange }: {
  bf: BrokenFailedConfig
  onChange: (bf: BrokenFailedConfig) => void
}) {
  const update = (patch: Partial<BrokenFailedConfig>) => onChange({ ...bf, ...patch })

  return (
    <div className="space-y-3">
      {/* 炸板 */}
      <div className="space-y-2">
        <span className="text-[10px] font-semibold text-purple-400 uppercase tracking-wider">炸板</span>
        <Toggle label="显示炸板股票" checked={bf.brokenShow ?? true} onChange={v => update({ brokenShow: v })} />
        <Toggle label="计入炸板数量" checked={bf.brokenCount ?? true} onChange={v => update({ brokenCount: v })} />
        <NumInput label="最低板数（含）" value={bf.brokenMinBoards ?? 0} onChange={v => update({ brokenMinBoards: v ?? 0 })} min={0} max={50} placeholder="0=不限" />
        {(bf.brokenMinBoards ?? 0) > 0 && (
          <span className="text-[10px] text-muted pl-1">低于 {bf.brokenMinBoards} 板的炸板不显示也不计数</span>
        )}
      </div>
      <div className="h-px bg-border" />
      {/* 断板 */}
      <div className="space-y-2">
        <span className="text-[10px] font-semibold text-yellow-500 uppercase tracking-wider">断板</span>
        <Toggle label="显示断板股票" checked={bf.failedShow ?? true} onChange={v => update({ failedShow: v })} />
        <Toggle label="计入断板数量" checked={bf.failedCount ?? true} onChange={v => update({ failedCount: v })} />
        <NumInput label="最低板数（含）" value={bf.failedMinBoards ?? 0} onChange={v => update({ failedMinBoards: v ?? 0 })} min={0} max={50} placeholder="0=不限" />
        {(bf.failedMinBoards ?? 0) > 0 && (
          <span className="text-[10px] text-muted pl-1">低于 {bf.failedMinBoards} 板的断板不显示也不计数</span>
        )}
      </div>
    </div>
  )
}

function ExtConfigDialog({ fields, onSave, onClose }: {
  fields: ExtFieldConfig
  onSave: (f: ExtFieldConfig) => void
  onClose: () => void
}) {
  const [draft, setDraft] = useState(fields)
  const backdrop = useDialogBackdrop(onClose)
  const { data: schemaData } = useQuery({
    queryKey: QK.extDataSchemaAll,
    queryFn: api.extDataSchemaAll,
  })

  const options = useMemo((): SchemaOption[] => {
    if (!schemaData?.items) return []
    return schemaData.items.filter(item =>
      item.columns.some(c => c.name !== 'symbol' && c.name !== 'code' && c.name !== 'date')
    ).map(item => ({
      id: item.id,
      label: item.label,
      columns: item.columns.filter(c =>
        c.name !== 'symbol' && c.name !== 'code' && c.name !== 'date'
        && (!c.type || c.type === 'VARCHAR' || c.type === 'STRING' || c.type === 'TEXT' || c.type.toLowerCase().includes('char') || c.type.toLowerCase().includes('string'))
      ),
    })).filter(item => item.columns.length > 0)
  }, [schemaData])

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/50" {...backdrop}>
      <motion.div
        initial={{ opacity: 0, scale: 0.95 }}
        animate={{ opacity: 1, scale: 1 }}
        exit={{ opacity: 0, scale: 0.95 }}
        className="bg-surface border border-border rounded-lg shadow-xl max-w-[95vw] overflow-hidden"
        onClick={e => e.stopPropagation()}
      >
        {/* 头部 */}
        <div className="flex items-center justify-between px-4 pt-3 pb-1">
          <span className="text-sm font-medium">配置</span>
          <button onClick={onClose} className="p-0.5 text-muted hover:text-foreground"><X className="h-4 w-4" /></button>
        </div>
        {/* 三列平铺 */}
        <div className="flex gap-0 border-b border-border px-2 overflow-hidden">
          <div className="flex-1 min-w-0 p-3 border-r border-border" style={{ minWidth: 180 }}>
            <span className="text-[10px] font-semibold text-sky-400 uppercase tracking-wider mb-2 block">概念</span>
            <ExtFieldSection item={draft.concept} onChange={v => setDraft(d => ({ ...d, concept: v }))} options={options} />
            <div className="h-px bg-border my-3" />
            <Toggle label="显示概念分布统计" checked={draft.showConceptStats ?? true} onChange={v => setDraft(d => ({ ...d, showConceptStats: v }))} />
            <div className="h-px bg-border my-2" />
            <Toggle label="显示分组概念统计" checked={draft.showConceptGroupStats ?? false} onChange={v => setDraft(d => ({ ...d, showConceptGroupStats: v }))} />
          </div>
          <div className="flex-1 min-w-0 p-3 border-r border-border" style={{ minWidth: 180 }}>
            <span className="text-[10px] font-semibold text-blue-400 uppercase tracking-wider mb-2 block">行业</span>
            <ExtFieldSection item={draft.industry} onChange={v => setDraft(d => ({ ...d, industry: v }))} options={options} />
            <div className="h-px bg-border my-3" />
            <Toggle label="显示行业分布统计" checked={draft.showIndustryStats ?? true} onChange={v => setDraft(d => ({ ...d, showIndustryStats: v }))} />
            <div className="h-px bg-border my-2" />
            <Toggle label="显示分组行业统计" checked={draft.showIndustryGroupStats ?? false} onChange={v => setDraft(d => ({ ...d, showIndustryGroupStats: v }))} />
          </div>
          <div className="flex-1 min-w-0 p-3" style={{ minWidth: 160 }}>
            <span className="text-[10px] font-semibold text-muted uppercase tracking-wider mb-2 block">炸板/断板</span>
            <BrokenFailedSection bf={{ ...DEFAULT_BF, ...draft.bf }} onChange={v => setDraft(d => ({ ...d, bf: v }))} />
          </div>
        </div>
        {/* 底部按钮 */}
        <div className="flex justify-end gap-2 px-4 py-3">
          <button onClick={onClose} className="px-3 py-1.5 text-xs text-secondary hover:text-foreground">取消</button>
          <button
            onClick={() => { onSave(draft); onClose() }}
            className="px-3 py-1.5 text-xs bg-accent/15 text-accent rounded hover:bg-accent/25"
          >保存</button>
        </div>
      </motion.div>
    </div>
  )
}

// ===== 主页面 =====

export function LimitUpLadder() {
  const { search } = useLocation()
  return <LimitLadderView key={search} search={search} />
}

function LimitLadderView({ search }: { search: string }) {
  const params = new URLSearchParams(search)
  const requestedDate = params.get('date') ?? ''
  const requestedDirection = params.get('direction')
  const entryDirection = requestedDirection === 'up' || requestedDirection === 'down' ? requestedDirection : undefined
  const [asOf, setAsOf] = useState(/^\d{4}-\d{2}-\d{2}$/.test(requestedDate) ? requestedDate : '')
  const [direction, setDirection] = useState<Direction>(() => entryDirection ?? storage.limitLadderDirection.get('up'))
  const [sealMode, setSealMode] = useState<'vol' | 'amount'>(() => storage.limitLadderSealMode.get('vol'))
  const [filterKeys, setFilterKeys] = useState<Set<FilterKey>>(() => entryDirection ? defaultFilterKeys(entryDirection) : loadFilterKeys())
  const [extFields, setExtFields] = useState<ExtFieldConfig>(loadExtFields)
  const [showExtConfig, setShowExtConfig] = useState(false)
  const [showConcept, setShowConcept] = useState(() => storage.limitLadderShowExt.get({ concept: true, industry: true }).concept)
  const [showIndustry, setShowIndustry] = useState(() => storage.limitLadderShowExt.get({ concept: true, industry: true }).industry)

  // 连板梯队封单监控规则 (type=ladder): {symbol → rule} 映射
  const { data: monitorRulesData, refetch: refetchMonitorRules } = useQuery({
    queryKey: QK.monitorRules,
    queryFn: () => api.monitorRulesList(),
    staleTime: 30 * 1000,
  })
  const ladderRules = useMemo(() => {
    const all = monitorRulesData?.rules ?? []
    const m = new Map<string, typeof all[number]>()
    for (const r of all) {
      if (r.type === 'ladder' && r.enabled && r.symbols[0]) {
        m.set(r.symbols[0], r)
      }
    }
    return m
  }, [monitorRulesData])
  const monitoredSymbols = useMemo(() => new Set(ladderRules.keys()), [ladderRules])

  const toggleDirection = useCallback((d: Direction) => {
    setDirection(d)
    storage.limitLadderDirection.set(d)
    // 切换方向时重置状态筛选为该方向默认集(避免涨跌状态键错配)
    const defaults = defaultFilterKeys(d)
    setFilterKeys(defaults)
    storage.limitLadderBoard.set([...defaults])
  }, [])

  const toggleConcept = useCallback(() => {
    setShowConcept(prev => {
      const next = !prev
      storage.limitLadderShowExt.set({ concept: next, industry: showIndustry })
      return next
    })
  }, [showIndustry])
  const toggleIndustry = useCallback(() => {
    setShowIndustry(prev => {
      const next = !prev
      storage.limitLadderShowExt.set({ concept: showConcept, industry: next })
      return next
    })
  }, [showConcept])
  const [previewSymbol, setPreviewSymbol] = useState<string | null>(null)
  const [previewName, setPreviewName] = useState('')
  const [previewNavList, setPreviewNavList] = useState<NavItem[]>([])
  const [selectedTag, setSelectedTag] = useState<{ fieldKey: 'concept' | 'industry'; tag: string } | null>(null)
  const [dimensionTarget, setDimensionTarget] = useState<DimensionMembersTarget | null>(null)
  const handleSelectTag = useCallback((sel: { fieldKey: 'concept' | 'industry'; tag: string } | null) => {
    setSelectedTag(prev => prev?.fieldKey === sel?.fieldKey && prev?.tag === sel?.tag ? null : sel)
  }, [])

  const toggleFilter = useCallback((key: FilterKey) => {
    setFilterKeys(prev => {
      const next = new Set(prev)
      if (next.has(key)) next.delete(key)
      else next.add(key)
      storage.limitLadderBoard.set([...next])
      return next
    })
  }, [])

  const handleSaveExtFields = useCallback((f: ExtFieldConfig) => {
    setExtFields(f)
    storage.limitLadderExtFields.set(f)
  }, [])

  const extColumnsParam = useMemo(() => buildExtColumnsParam(extFields), [extFields])

  const { data, isLoading, isError, refetch, isFetching } = useQuery({
    // key 必须拍平 (spread 展开): key[0] 为字符串 'limit-ladder' 才能被 SSE 前缀失效
    // 命中实现实时刷新, depth_updated 事件 (invalidate ['limit-ladder']) 也才能匹配本查询。
    // 嵌套数组 key 会导致前者靠 String() 侥幸命中、后者永远失配。
    queryKey: [...QK.limitLadder(asOf || undefined), extColumnsParam, direction],
    queryFn: () => api.limitLadder(asOf || undefined, extColumnsParam, direction),
    staleTime: 5 * 60_000,
    // 改扩展列重取期间沿用上一份「同日期同方向」数据不闪空; 涨跌切换不透传反向梯队
    placeholderData: (prev: any, prevQuery: any) => {
      const prevKey = prevQuery?.queryKey as readonly unknown[] | undefined
      return prevKey?.[1] === (asOf || undefined) && prevKey?.[3] === direction ? prev : undefined
    },
  })
  const handleOpenDimension = useCallback((kind: DimensionKind, value: string, sourceField?: string) => {
    if (!sourceField) return
    setDimensionTarget({ kind, value, sourceField, date: (data?.as_of ?? asOf) || undefined })
  }, [asOf, data?.as_of])

  const rawTiers = data?.tiers ?? []
  // filterTiers 每次返回新数组, 不 memo 会破坏 React.memo(StockCard) 且全梯队二次排序
  const tiers = useMemo(() => filterTiers(rawTiers, filterKeys, extFields.bf), [rawTiers, filterKeys, extFields.bf])
  const displayDate = data?.as_of ?? asOf

  // 单源: 梯队按展示同款过滤+排序一次 (监控优先 → 状态 → 封单量),
  // 卡片渲染(TierGroup)与切股导航(ladderNavItems)共用, 避免每 tick 二次排序。
  const resolvedExtFields = useMemo(
    () => resolveExtFields(extFields, showConcept, showIndustry),
    [extFields, showConcept, showIndustry],
  )
  const sortedTiers = useMemo(
    () => tiers.map(t => ({ ...t, stocks: sortLadderStocks(t.stocks, { monitoredSymbols, sealMode, selectedTag, extFields: resolvedExtFields }) })),
    [tiers, monitoredSymbols, sealMode, selectedTag, resolvedExtFields],
  )
  const forecastSymbols = useMemo(
    () => direction === 'up' && (!asOf || asOf === cnToday())
      ? [...new Set(rawTiers.flatMap(tier => tier.stocks.map(stock => stock.symbol)))].sort()
      : [],
    [asOf, direction, rawTiers],
  )
  const forecast = useQuery({
    queryKey: limitForecastKeys.live(forecastSymbols),
    queryFn: () => getLiveForecast(forecastSymbols),
    enabled: forecastSymbols.length > 0,
    staleTime: 10_000,
    refetchInterval: 20_000,
    refetchIntervalInBackground: false,
  })
  const ladderForecasts = useMemo(
    () => forecastSymbols.length > 0
      ? new Map((forecast.data && forecast.data.feature_date === displayDate ? forecast.data.requested : []).map(row => [row.symbol, row]))
      : undefined,
    [displayDate, forecast.data, forecastSymbols.length],
  )

  // 切股导航列表: 由 sortedTiers 展平 (顺序 = 卡片展示顺序)
  const ladderNavItems = useMemo(
    () => toNavItems(sortedTiers.flatMap(t => t.stocks)),
    [sortedTiers],
  )

  // 用 ref 读取导航列表: 回调依赖若含 ladderNavItems, 每个 SSE tick 引用变化会
  // 击穿全部 React.memo(StockCard); ref 读取让回调恒稳定, memo 真正生效
  const ladderNavItemsRef = useRef(ladderNavItems)
  ladderNavItemsRef.current = ladderNavItems
  const handleStockClick = useCallback((symbol: string, name?: string, navList?: NavItem[]) => {
    setPreviewSymbol(symbol)
    setPreviewName(name ?? '')
    setPreviewNavList(navList ?? ladderNavItemsRef.current)
  }, [])

  // sealed 降级判定
  const sealedDegrade = useSealedDegrade(asOf, data?.as_of, data?.sealed_ready, data?.sealed_counts)

  const { data: market } = useQuery({
    queryKey: QK.overviewMarket(asOf || undefined),
    queryFn: () => api.overviewMarket(asOf || undefined),
    enabled: !!data?.as_of,
    staleTime: 15_000,
  })
  const dateValue = displayDate || new Date().toISOString().slice(0, 10)
  const day = new Date(`${dateValue}T12:00:00Z`)
  const dateLabel = Number.isNaN(day.getTime()) ? dateValue : new Intl.DateTimeFormat('zh-CN', {
    month: 'long', day: 'numeric', weekday: 'short', timeZone: 'UTC',
  }).format(day)
  const title = direction === 'down' ? '连跌梯队' : '连板梯队'
  const visibleCount = sortedTiers.reduce((total, tier) => total + tier.stocks.length, 0)
  const summary = market?.as_of === data?.as_of ? market : undefined

  return (
    <div className="review-board">
      <div className="review-sheet">
        <header className="review-header">
          <div className="min-w-0">
            <h1 className="review-title">
              <time dateTime={dateValue}>{dateLabel}</time>
              <span>{title}</span>
            </h1>
            <div className="mt-2 flex flex-wrap items-center gap-2">
              <DatePicker value={dateValue} onChange={setAsOf} />
              <SealedBadge
                degraded={sealedDegrade.degraded}
                hasDepth={sealedDegrade.hasDepth}
                isHistorical={sealedDegrade.isHistorical}
                sealedReady={sealedDegrade.sealedReady}
                sealedCountsUp={data?.sealed_counts_up}
                sealedCountsDown={data?.sealed_counts_down}
                rawUp={data?.counts_raw?.up}
                rawDown={data?.counts_raw?.down}
              />
            </div>
          </div>
          <MarketPulse market={summary} counts={data?.counts} />
        </header>

        <div className="review-controls">
          <div className="review-controls-main">
            <div className="review-control-group" role="group" aria-label="梯队方向">
              {(['up', 'down'] as const).map(side => (
                <button key={side} type="button" className="review-control" aria-pressed={direction === side}
                  onClick={() => side !== direction && toggleDirection(side)}>
                  {side === 'up' ? '涨停梯队' : '跌停梯队'}
                </button>
              ))}
            </div>
            <div className="review-control-group" role="group" aria-label="状态筛选">
              {statusTabs(direction).map(tab => (
                <button key={tab.key} type="button" className="review-control" aria-pressed={filterKeys.has(tab.key)}
                  onClick={() => toggleFilter(tab.key)}>{tab.label}</button>
              ))}
            </div>
            <div className="review-control-group" role="group" aria-label="市场筛选">
              {BOARD_TABS.map(tab => (
                <button key={tab.key} type="button" className="review-control" aria-pressed={filterKeys.has(tab.key)}
                  onClick={() => toggleFilter(tab.key)}>{tab.label}</button>
              ))}
            </div>
          </div>
          <div className="review-controls-extra">
            {data?.sealed_ready && (
              <div className="review-control-group" role="group" aria-label="封单口径">
                {(['vol', 'amount'] as const).map(mode => (
                  <button key={mode} type="button" className="review-control" aria-pressed={mode === sealMode}
                    onClick={() => { setSealMode(mode); storage.limitLadderSealMode.set(mode) }}>
                    {mode === 'vol' ? '封单量' : '封单额'}
                  </button>
                ))}
              </div>
            )}
            <div className="review-control-group" role="group" aria-label="卡片字段">
              <button type="button" className="review-control" aria-pressed={showConcept} onClick={toggleConcept}>概念</button>
              <button type="button" className="review-control" aria-pressed={showIndustry} onClick={toggleIndustry}>行业</button>
            </div>
            <button type="button" className="review-icon" onClick={() => setShowExtConfig(true)} title="配置" aria-label="梯队配置">
              <Settings2 className="size-4" />
            </button>
            <button type="button" className="review-icon" onClick={() => refetch()} disabled={isFetching} title="刷新" aria-label="刷新梯队">
              <RefreshCw className={`size-4 ${isFetching ? 'animate-spin' : ''}`} />
            </button>
          </div>
        </div>

        {(extFields.showConceptStats ?? true) && (
          <TagStats title="概念" tiers={tiers} extFields={resolvedExtFields} fieldKey="concept" selectedTag={selectedTag}
            onSelect={handleSelectTag} onDimensionClick={handleOpenDimension} direction={direction} />
        )}
        {(extFields.showIndustryStats ?? true) && (
          <TagStats title="行业" tiers={tiers} extFields={resolvedExtFields} fieldKey="industry" selectedTag={selectedTag}
            onSelect={handleSelectTag} onDimensionClick={handleOpenDimension} direction={direction} />
        )}

        <section className="review-matrix" aria-label="梯队分布">
          <div className="review-matrix-head">
            <div>{direction === 'down' ? '连跌数' : '连板数'}</div>
            <div><span>{direction === 'down' ? '连跌统计' : '晋级统计'}</span><span className="review-count">{visibleCount} 只</span></div>
          </div>
          {isLoading ? (
            <div className="review-state" role="status"><RefreshCw className="size-4 animate-spin" /> 读取梯队中…</div>
          ) : isError ? (
            <ErrorState title={direction === 'down' ? '连跌数据加载失败' : '连板数据加载失败'}
              hint="行情接口暂时不可用，请重试" retrying={isFetching} onRetry={() => refetch()} />
          ) : visibleCount === 0 ? (
            <EmptyState icon={Flame} title={rawTiers.length ? '当前筛选没有匹配股票' : `暂无${title}数据`}
              hint={rawTiers.length ? '可调整题材、状态或市场筛选' : '可切换交易日查看历史梯队'} />
          ) : sortedTiers.filter(tier => tier.stocks.length > 0).map(tier => (
            <TierGroup
              key={tier.boards}
              tier={tier}
              forecasts={ladderForecasts}
              referenceStocks={rawTiers.find(row => row.boards === tier.boards)?.stocks ?? tier.stocks}
              extFields={resolvedExtFields}
              bf={extFields.bf}
              onStockClick={handleStockClick}
              selectedTag={selectedTag}
              onSelectTag={handleSelectTag}
              onDimensionClick={handleOpenDimension}
              direction={direction}
              sealMode={sealMode}
              monitoredSymbols={monitoredSymbols}
              ladderRules={ladderRules}
              onMonitorChange={refetchMonitorRules}
              hasDepth={sealedDegrade.hasDepth}
              activeSymbol={previewSymbol}
            />
          ))}
        </section>
      </div>

      <DimensionMembersDialog
        target={dimensionTarget}
        onClose={() => setDimensionTarget(null)}
        onStockClick={(symbol, name, navList) => {
          setDimensionTarget(null)
          handleStockClick(symbol, name, navList)
        }}
      />

      {/* 个股K线弹窗 */}
      <StockPreviewDialog
        symbol={previewSymbol}
        name={previewName}
        onClose={() => { setPreviewSymbol(null); setPreviewNavList([]) }}
        navList={previewNavList}
        onNavigate={(sym, n) => { setPreviewSymbol(sym); setPreviewName(n ?? '') }}
      />

      {/* 字段配置弹窗 */}
      <AnimatePresence>
        {showExtConfig && (
          <ExtConfigDialog
            fields={extFields}
            onSave={handleSaveExtFields}
            onClose={() => setShowExtConfig(false)}
          />
        )}
      </AnimatePresence>
    </div>
  )
}
