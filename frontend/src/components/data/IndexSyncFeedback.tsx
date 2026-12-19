import type { IndexDailySyncResult } from '@/lib/api'

export function IndexSyncFeedback({ result, error }: { result?: IndexDailySyncResult; error?: Error | null }) {
  if (error) return <p role="alert" className="text-xs text-danger">指数日K同步失败，{error.message}</p>
  if (!result) return null
  const { coverage } = result
  const partial = result.status === 'partial' || coverage?.status === 'partial'
  const empty = result.status === 'empty' || coverage?.status === 'empty'
  const unknown = coverage?.status === 'unknown'
  return <div role="status" className={`space-y-1 rounded-btn border border-border bg-base/40 p-2 text-xs ${partial || empty || unknown ? 'text-amber-400' : 'text-secondary'}`}>
    <div>{partial ? '部分指数日K仍有缺口' : empty ? '数据源未返回指数日K' : unknown ? '指数日K覆盖待核实' : '指数日K同步完成'} · 写入 {result.rows_written.toLocaleString()} 行</div>
    {coverage?.requested != null && coverage.received != null && <div>返回标的 {coverage.received} / {coverage.requested}</div>}
    {partial && <>
      {coverage?.missing_symbol_days != null && <div>缺失 {coverage.missing_symbol_days.toLocaleString()} 个标的交易日</div>}
      {coverage?.earliest_gap && <div>最早缺口 {coverage.earliest_gap}</div>}
      {!!coverage?.missing_examples?.length && <div className="break-all">缺失示例 {coverage.missing_examples.join('、')}</div>}
    </>}
  </div>
}
