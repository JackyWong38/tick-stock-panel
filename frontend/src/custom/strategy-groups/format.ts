const formatter = new Intl.NumberFormat('zh-CN', { maximumFractionDigits: 2 })
const integerFormatter = new Intl.NumberFormat('zh-CN', { maximumFractionDigits: 0 })

export function num(value: string): number {
  const parsed = Number.parseFloat(value)
  return Number.isFinite(parsed) ? parsed : 0
}

export function fmt(value: number | null | undefined, digits = 2): string {
  if (value == null || !Number.isFinite(value)) return '—'
  return digits === 0 ? integerFormatter.format(value) : formatter.format(value)
}

export function wan(value: number | null | undefined): string {
  return value == null ? '—' : `${fmt(value)} 万`
}

export function pct(value: number | null | undefined): string {
  return value == null ? '—' : `${fmt(value)}%`
}

export function yearsText(years: number | null): string {
  if (years == null) return '120 年内未达成'
  if (years === 0) return '已达成'
  return `${years} 年`
}

export function monthsText(months: number | null): string {
  if (months == null) return '—'
  return `${integerFormatter.format(months)} 个月`
}
