import { useEffect, useMemo, useRef, useState, type FormEvent } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { ArrowDownToLine, Check, CircleAlert, Database, FileUp, Play, RefreshCw, Search, ShieldCheck } from 'lucide-react'
import { ErrorState } from '@/components/ErrorState'
import { downloadFile } from '@/custom/tivelo/viewModel'
import { api, type Bagholder50DownloadRequest, type Bagholder50InputTable, type Bagholder50LocalBuild, type Bagholder50LocalJob } from '@/lib/api'
import { QK } from '@/lib/queryKeys'
import { Bagholder50HistoryChart } from './HistoryChart'

const TABLES: Array<{ name: Bagholder50InputTable; label: string; fields: string; note?: string }> = [
  { name: 'daily', label: '日线行情', fields: 'ts_code, trade_date, open, high, close, pre_close, pct_chg, amount', note: '成交额为 Tushare 千元单位' },
  { name: 'adj_factor', label: '复权因子', fields: 'ts_code, trade_date, adj_factor' },
  { name: 'daily_basic', label: '换手率', fields: 'ts_code, trade_date, turnover_rate', note: '换手率为百分比' },
  { name: 'stk_limit', label: '涨停价格', fields: 'ts_code, trade_date, up_limit' },
  { name: 'moneyflow', label: '资金流向', fields: 'ts_code, trade_date, buy_sm_amount, sell_sm_amount, buy_md_amount, sell_md_amount, buy_lg_amount, sell_lg_amount, buy_elg_amount, sell_elg_amount', note: '金额为 Tushare 万元单位' },
  { name: 'top_list', label: '龙虎榜', fields: 'ts_code, trade_date', note: '需要保留空交易日分区，区分无人上榜和未下载' },
  { name: 'stock_basic', label: '证券信息', fields: 'ts_code, name, list_date, delist_date, list_status, market' },
  { name: 'namechange', label: '名称历史', fields: 'ts_code, name, start_date, end_date', note: '用于历史 ST / 退市过滤' },
  { name: 'trade_cal', label: '交易日历', fields: 'cal_date, is_open' },
]
const BUILD_TABLES = TABLES.filter(table => table.name !== 'trade_cal')
const PARTITION_TABLES: Bagholder50InputTable[] = ['daily', 'adj_factor', 'daily_basic', 'stk_limit', 'moneyflow', 'top_list']

function todayBeijing() {
  return new Intl.DateTimeFormat('en-CA', { timeZone: 'Asia/Shanghai', year: 'numeric', month: '2-digit', day: '2-digit' }).format(new Date())
}

function percent(value: number | null | undefined) {
  return value == null || !Number.isFinite(value) ? '—' : (value * 100).toFixed(2) + '%'
}

function localTime(value: string | null | undefined) {
  if (!value) return '—'
  const date = new Date(value)
  return Number.isNaN(date.getTime()) ? value : new Intl.DateTimeFormat('zh-CN', {
    timeZone: 'Asia/Shanghai', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hourCycle: 'h23',
  }).format(date) + ' 北京时间'
}

function Panel({ title, icon, children, aside }: { title: string; icon: React.ReactNode; children: React.ReactNode; aside?: React.ReactNode }) {
  return <section className="overflow-hidden rounded-2xl border border-border bg-surface/60">
    <div className="flex flex-wrap items-center justify-between gap-3 border-b border-border px-4 py-3 sm:px-5">
      <h2 className="flex items-center gap-2 text-sm font-semibold text-foreground">{icon}{title}</h2>{aside}
    </div>
    <div className="p-4 sm:p-5">{children}</div>
  </section>
}

function JobNotice({ job }: { job: Bagholder50LocalJob }) {
  const running = job.status === 'running'
  const failed = job.status === 'failed'
  return <div role={running ? 'status' : failed ? 'alert' : 'status'} className={'flex items-start gap-2 rounded-xl border px-3 py-2.5 text-xs ' + (failed ? 'border-danger/30 bg-danger/5 text-secondary' : running ? 'border-accent/30 bg-accent/5 text-secondary' : 'border-emerald-500/25 bg-emerald-500/5 text-secondary')}>
    {running ? <RefreshCw className="mt-0.5 h-3.5 w-3.5 shrink-0 animate-spin text-accent" /> : failed ? <CircleAlert className="mt-0.5 h-3.5 w-3.5 shrink-0 text-danger" /> : <Check className="mt-0.5 h-3.5 w-3.5 shrink-0 text-emerald-500" />}
    <span className="min-w-0 flex-1">{job.message || (running ? '任务进行中…' : failed ? '任务失败' : '任务完成')}</span>
    <span className="shrink-0 text-[10px] text-muted">{localTime(job.finished_at || job.started_at)}</span>
  </div>
}

export function Bagholder50LocalReplica() {
  const cache = useQueryClient()
  const [start, setStart] = useState('2015-05-01')
  const [end, setEnd] = useState(todayBeijing)
  const [downloadAll, setDownloadAll] = useState(true)
  const [selectedTables, setSelectedTables] = useState<Bagholder50InputTable[]>(TABLES.map(row => row.name))
  const [force, setForce] = useState(false)
  const [token, setToken] = useState('')
  const [importTable, setImportTable] = useState<Bagholder50InputTable>('daily')
  const [importDate, setImportDate] = useState('')
  const [file, setFile] = useState<File | null>(null)
  const fileInput = useRef<HTMLInputElement>(null)
  const [buildEnd, setBuildEnd] = useState(todayBeijing)
  const [buildSource, setBuildSource] = useState<'managed' | 'external'>('managed')
  const [buildId, setBuildId] = useState('')
  const [signalDate, setSignalDate] = useState('')
  const [scoreInput, setScoreInput] = useState('')
  const [scoreQuery, setScoreQuery] = useState('')
  const [scoreOffset, setScoreOffset] = useState(0)
  const [busy, setBusy] = useState(false)
  const [message, setMessage] = useState('')
  const [error, setError] = useState('')

  const status = useQuery({
    queryKey: QK.bagholder50LocalStatus,
    queryFn: api.bagholder50LocalStatus,
    staleTime: 0,
    refetchInterval: query => query.state.data?.job?.status === 'running' ? 2_000 : 15_000,
  })
  const build = useMemo(() => status.data?.builds.find(row => row.id === buildId) ?? null, [status.data?.builds, buildId])
  const result = useQuery({
    queryKey: QK.bagholder50LocalBuild(buildId),
    queryFn: () => api.bagholder50LocalBuildDetail(buildId),
    enabled: Boolean(buildId),
    staleTime: 60_000,
  })
  const selectedDate = signalDate || result.data?.dates.at(-1) || ''
  const selection = useQuery({
    queryKey: QK.bagholder50LocalSelection(buildId, selectedDate),
    queryFn: () => api.bagholder50LocalSelection(buildId, selectedDate),
    enabled: Boolean(buildId && selectedDate),
  })
  const scores = useQuery({
    queryKey: QK.bagholder50LocalScores(buildId, result.data?.dates.at(-1) || '', scoreQuery, scoreOffset),
    queryFn: () => api.bagholder50LocalScores(buildId, scoreQuery, scoreOffset),
    enabled: Boolean(buildId && selectedDate),
  })
  const running = status.data?.job?.status === 'running'
  const canStart = !running && !busy

  useEffect(() => {
    const completedBuildId = status.data?.job?.status === 'succeeded' ? status.data.job.build_id : null
    if (completedBuildId && completedBuildId !== buildId) {
      setBuildId(completedBuildId)
      setSignalDate('')
    } else if (!buildId && status.data?.builds.length) {
      setBuildId(status.data.builds[0].id)
    }
  }, [status.data, buildId])

  useEffect(() => {
    if (result.data?.dates.length && !result.data.dates.includes(signalDate)) {
      setSignalDate(result.data.dates[result.data.dates.length - 1])
    }
  }, [result.data, signalDate])

  useEffect(() => { setScoreOffset(0) }, [buildId, selectedDate, scoreQuery])

  async function afterAction(text: string) {
    setMessage(text)
    setError('')
    await cache.invalidateQueries({ queryKey: QK.bagholder50LocalStatus })
  }

  async function submit(action: () => Promise<Bagholder50LocalJob>, success: string) {
    setBusy(true)
    setMessage('')
    setError('')
    try { await action(); await afterAction(success) }
    catch (reason) { setError(reason instanceof Error ? reason.message : '请求失败，请检查输入后重试。') }
    finally { setBusy(false) }
  }

  async function submitDownload(event: FormEvent) {
    event.preventDefault()
    const payload: Bagholder50DownloadRequest = {
      start, end, tables: downloadAll ? [] : selectedTables, force,
      ...(token.trim() ? { token: token.trim() } : {}),
    }
    await submit(() => api.bagholder50LocalDownload(payload), '数据下载任务已提交。')
    setToken('')
  }

  async function submitImport(event: FormEvent) {
    event.preventDefault()
    if (!file) { setError('请选择 CSV 或 Parquet 文件。'); return }
    setBusy(true); setMessage(''); setError('')
    try {
      const imported = await api.bagholder50LocalImport(importTable, file, importDate || undefined)
      await afterAction(imported.table + ' 已导入 ' + imported.rows.toLocaleString() + ' 行。')
      setFile(null)
      if (fileInput.current) fileInput.current.value = ''
    } catch (reason) { setError(reason instanceof Error ? reason.message : '文件导入失败，请检查格式与字段。') }
    finally { setBusy(false) }
  }

  async function downloadOutput(id: string, name: string) {
    try {
      const blob = await api.bagholder50LocalFile(id, name)
      downloadFile(blob, 'bagholder50-' + id.slice(0, 12) + '-' + (name.split(/[\\/]/).pop() || 'output'))
    } catch (reason) { setError(reason instanceof Error ? reason.message : '结果文件下载失败。') }
  }

  async function downloadFetchManifest() {
    try {
      const manifest = await api.bagholder50LocalFetchManifest()
      downloadFile(new Blob([JSON.stringify(manifest, null, 2)], { type: 'application/json' }), 'bagholder50-fetch-manifest.json')
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : '无法读取数据采集清单。')
    }
  }

  function toggleTable(name: Bagholder50InputTable) {
    setSelectedTables(current => current.includes(name) ? current.filter(item => item !== name) : [...current, name])
  }

  if (status.isPending) return <div className="grid min-h-64 place-items-center text-xs text-muted" role="status">正在读取本地复现工作区…</div>
  if (status.isError || !status.data) return <ErrorState hint={status.error instanceof Error ? status.error.message : '本地复现服务暂时不可用'} onRetry={() => void status.refetch()} />

  const tablesByName = new Map(status.data.tables.map(table => [table.name, table]))
  const hasBuildInputs = BUILD_TABLES.every(table => tablesByName.get(table.name)?.format)

  return <div className="space-y-4">
    <section className="rounded-2xl border border-border bg-gradient-to-br from-indigo-500/[0.08] via-surface/70 to-base p-4 sm:p-5">
      <div className="flex items-start gap-3">
        <div className="grid h-9 w-9 shrink-0 place-items-center rounded-xl border border-accent/20 bg-accent/10 text-accent"><Database className="h-4 w-4" /></div>
        <div>
          <h2 className="text-sm font-semibold text-foreground">本地研究与复现</h2>
          <p className="mt-1 max-w-4xl text-xs leading-5 text-secondary">下载或导入历史输入数据，按官方固定方法生成指数、检查结果、浏览每日名单，并导出复现文件。</p>
          <p className="mt-2 text-[10px] leading-5 text-muted">固定基准日为 2016-01-04，基点 1000。滚动窗口需要更早的预热数据，推荐起始日 2015-05-01。历史曲线为理论开盘到开盘毛收益。</p>
        </div>
      </div>
    </section>

    {status.data.job && <JobNotice job={status.data.job} />}
    {message && <div className="rounded-xl border border-emerald-500/25 bg-emerald-500/5 px-3 py-2 text-xs text-secondary" role="status">{message}</div>}
    {error && <div className="rounded-xl border border-danger/30 bg-danger/5 px-3 py-2 text-xs text-secondary" role="alert">{error}</div>}

    <div className="grid gap-4 xl:grid-cols-2">
      <Panel title="官方数据下载" icon={<ArrowDownToLine className="h-4 w-4 text-accent" />}>
        <form className="space-y-3" onSubmit={submitDownload}>
          <div className="grid gap-3 sm:grid-cols-2">
            <label className="space-y-1 text-[10px] text-muted">起始日期<input type="date" value={start} onChange={event => setStart(event.target.value)} className="block w-full rounded-lg border border-border bg-base px-3 py-2 text-xs text-foreground" required /></label>
            <label className="space-y-1 text-[10px] text-muted">结束日期<input type="date" value={end} onChange={event => setEnd(event.target.value)} className="block w-full rounded-lg border border-border bg-base px-3 py-2 text-xs text-foreground" required /></label>
          </div>
          <label className="flex items-start gap-2 text-xs text-secondary">
            <input type="checkbox" checked={downloadAll} onChange={event => setDownloadAll(event.target.checked)} className="mt-0.5 accent-current" />
            <span><b className="font-medium text-foreground">下载全部必要数据表</b><span className="block text-[10px] leading-5 text-muted">包括行情、复权、换手、涨停、资金流、龙虎榜、证券信息、名称历史和交易日历。完整日期范围可能耗时较长。</span></span>
          </label>
          {!downloadAll && <div className="grid gap-2 rounded-xl border border-border bg-base/50 p-3 sm:grid-cols-2">{TABLES.map(row =>
            <label key={row.name} className="flex items-center gap-2 text-[10px] text-secondary"><input type="checkbox" checked={selectedTables.includes(row.name)} onChange={() => toggleTable(row.name)} className="accent-current" />{row.label}<code className="text-muted">{row.name}</code></label>
          )}</div>}
          {!status.data.token_configured ? <label className="block space-y-1 text-[10px] text-muted">Tushare Pro Token <span className="text-secondary">· 仅提交给本机 TSP</span>
            <input type="password" autoComplete="new-password" value={token} onChange={event => setToken(event.target.value)} className="block w-full rounded-lg border border-border bg-base px-3 py-2 font-mono text-xs text-foreground" placeholder="输入 Token（也可在服务端预先配置）" />
          </label> : <p className="text-[10px] text-emerald-500">服务端已配置 Tushare Token。</p>}
          <label className="flex items-center gap-2 text-[10px] text-secondary"><input type="checkbox" checked={force} onChange={event => setForce(event.target.checked)} className="accent-current" />覆盖已有日期分区</label>
          <button type="submit" disabled={!canStart || end < start || (!downloadAll && selectedTables.length === 0)} className="inline-flex items-center gap-2 rounded-lg bg-accent px-3 py-2 text-xs font-medium text-on-accent disabled:opacity-50">
            {busy ? <RefreshCw className="h-3.5 w-3.5 animate-spin" /> : <ArrowDownToLine className="h-3.5 w-3.5" />}下载数据
          </button>
        </form>
      </Panel>

      <Panel title="导入已有文件" icon={<FileUp className="h-4 w-4 text-accent" />}>
        <form className="space-y-3" onSubmit={submitImport}>
          <div className="grid gap-3 sm:grid-cols-2">
            <label className="space-y-1 text-[10px] text-muted">数据表
              <select value={importTable} onChange={event => {
                const next = event.target.value as Bagholder50InputTable
                setImportTable(next)
                if (!PARTITION_TABLES.includes(next)) setImportDate('')
              }} className="block w-full rounded-lg border border-border bg-base px-3 py-2 text-xs text-foreground">{TABLES.map(row => <option key={row.name} value={row.name}>{row.label} · {row.name}</option>)}</select>
            </label>
            <label className="space-y-1 text-[10px] text-muted">交易日期 <span className="text-secondary">· 行情类日分区可填</span>
              <input type="date" value={importDate} disabled={!PARTITION_TABLES.includes(importTable)} onChange={event => setImportDate(event.target.value)} className="block w-full rounded-lg border border-border bg-base px-3 py-2 text-xs text-foreground disabled:opacity-40" />
            </label>
          </div>
          <label className="block space-y-1 text-[10px] text-muted">CSV / Parquet
            <input ref={fileInput} type="file" accept=".csv,.parquet,.pq" onChange={event => setFile(event.target.files?.[0] ?? null)} className="block w-full rounded-lg border border-border bg-base px-3 py-2 text-xs text-secondary file:mr-3 file:rounded file:border-0 file:bg-elevated file:px-2 file:py-1 file:text-[10px]" />
          </label>
          <button type="submit" disabled={!canStart || !file} className="inline-flex items-center gap-2 rounded-lg border border-border bg-base px-3 py-2 text-xs text-foreground disabled:opacity-50">
            {busy ? <RefreshCw className="h-3.5 w-3.5 animate-spin" /> : <FileUp className="h-3.5 w-3.5" />}导入文件
          </button>
        </form>
      </Panel>
    </div>

    <Panel title="输入数据覆盖" icon={<Database className="h-4 w-4 text-accent" />} aside={<span className="text-[10px] text-muted">{BUILD_TABLES.filter(table => tablesByName.get(table.name)?.format).length} / {BUILD_TABLES.length} 张构建表 · 日历用于下载</span>}>
      <div className="grid gap-2 sm:grid-cols-2 xl:grid-cols-3">
        {TABLES.map(schema => {
          const table = tablesByName.get(schema.name)
          return <details key={schema.name} className={'rounded-xl border px-3 py-2.5 ' + (table?.format ? 'border-emerald-500/20 bg-emerald-500/[0.035]' : 'border-border bg-base/40')}>
            <summary className="flex cursor-pointer list-none items-center gap-2 text-xs text-foreground">
              {table?.format ? <Check className="h-3.5 w-3.5 text-emerald-500" /> : <CircleAlert className="h-3.5 w-3.5 text-muted" />}
              <span className="min-w-0 flex-1 truncate">{schema.label}</span><code className="text-[9px] text-muted">{schema.name}</code>
            </summary>
            <p className="mt-2 break-words font-mono text-[9px] leading-4 text-muted">{schema.fields}</p>
            {schema.note && <p className="mt-1 text-[9px] leading-4 text-muted">{schema.note}</p>}
            <p className="mt-1 text-[9px] text-muted">{table?.format ? table.format + ' · ' + table.partitions.toLocaleString() + ' 个分区' : '尚无可识别数据'}</p>
          </details>
        })}
      </div>
    </Panel>

    <Panel title="构建与校验" icon={<ShieldCheck className="h-4 w-4 text-accent" />} aside={status.data.builds.length ? <span className="text-[10px] text-muted">{status.data.builds.length} 个版本</span> : undefined}>
      <div className="grid gap-4 xl:grid-cols-[minmax(280px,0.85fr)_minmax(0,1.15fr)]">
        <div className="space-y-3">
          <div className="grid gap-3 sm:grid-cols-2">
            <label className="space-y-1 text-[10px] text-muted">指数结束日
              <input type="date" value={buildEnd} onChange={event => setBuildEnd(event.target.value)} min="2016-01-04" className="block w-full rounded-lg border border-border bg-base px-3 py-2 text-xs text-foreground" />
            </label>
            {status.data.external_data_configured && <label className="space-y-1 text-[10px] text-muted">输入数据位置
              <select value={buildSource} onChange={event => setBuildSource(event.target.value as 'managed' | 'external')} className="block w-full rounded-lg border border-border bg-base px-3 py-2 text-xs text-foreground">
                <option value="managed">面板管理的数据</option><option value="external">服务器已有数据目录</option>
              </select>
            </label>}
          </div>
          {status.data.external_data_configured && <p className="text-[10px] text-muted">服务器通过 BAGHOLDER50_DATA_ROOT 指定只读输入目录。</p>}
          <p className="text-[10px] leading-5 text-muted">开始日固定为 2016-01-04。数据不足或字段不完整时，任务会报告原因。</p>
          <button type="button" disabled={!canStart || (buildSource === 'managed' && !hasBuildInputs) || buildEnd < '2016-01-04'} onClick={() => void submit(() => api.bagholder50LocalBuild(buildEnd, buildSource), '指数构建任务已提交。')}
            className="inline-flex items-center gap-2 rounded-lg bg-accent px-3 py-2 text-xs font-medium text-on-accent disabled:opacity-50">
            {busy ? <RefreshCw className="h-3.5 w-3.5 animate-spin" /> : <Play className="h-3.5 w-3.5" />}构建指数
          </button>
          {build && <div className="flex flex-wrap items-center gap-3 border-t border-border pt-3 text-[10px]">
            <span className="mr-auto text-muted">当前版本 {build.start} — {build.end}</span>
            <button type="button" disabled={!canStart} onClick={() => void submit(() => api.bagholder50LocalVerify(build.id), '输出校验任务已提交。')} className="inline-flex items-center gap-1.5 rounded-lg border border-border bg-base px-3 py-2 text-foreground disabled:opacity-50"><ShieldCheck className="h-3.5 w-3.5" />校验输出</button>
          </div>}
        </div>
        {status.data.fetch_manifest && <div className="mt-3 flex flex-wrap items-center gap-3 border-t border-border pt-3">
          <span className="min-w-0 flex-1 text-[10px] text-muted">最近一次 Tushare 数据采集记录。</span>
          <button type="button" onClick={() => void downloadFetchManifest()} className="inline-flex items-center gap-1.5 rounded-lg border border-border bg-base px-3 py-2 text-[10px] text-foreground"><ArrowDownToLine className="h-3.5 w-3.5" />下载采集清单</button>
        </div>}
        <div className="space-y-2 xl:border-l xl:border-border xl:pl-4">
          <div className="text-[10px] text-muted">本地历史版本</div>
          {status.data.builds.length ? status.data.builds.map((row: Bagholder50LocalBuild) =>
            <button key={row.id} type="button" onClick={() => { setBuildId(row.id); setSignalDate('') }} className={'flex w-full items-center gap-3 rounded-xl border px-3 py-2.5 text-left ' + (row.id === buildId ? 'border-accent/40 bg-accent/5' : 'border-border bg-base/40 hover:bg-elevated/50')}>
              <span className="min-w-0 flex-1"><span className="block truncate font-mono text-[10px] text-foreground">{row.start} — {row.end}</span><span className="mt-0.5 block truncate text-[9px] text-muted">{row.id} · {localTime(row.created_at)}</span></span>
              {row.id === buildId && <span className="text-[9px] text-accent">当前</span>}
            </button>
          ) : <div className="rounded-xl border border-dashed border-border px-3 py-5 text-center text-xs text-muted">尚无本地构建结果。</div>}
        </div>
      </div>
      {result.isError && <p className="mt-4 text-xs text-danger" role="alert">{result.error.message}</p>}
      {result.isPending && buildId && <p className="mt-4 text-xs text-muted" role="status">正在读取结果…</p>}
      {result.data && <div className="mt-5 space-y-4 border-t border-border pt-4">
        <div className="flex flex-wrap items-end justify-between gap-3">
          <div><h3 className="text-xs font-semibold text-foreground">构建输出 · {result.data.build.start} 至 {result.data.build.end}</h3><p className="mt-1 text-[10px] text-muted">理论曲线、日收益、回撤和当日因子排序。</p></div>
          <label className="space-y-1 text-[10px] text-muted">信号日
            <select value={selectedDate} onChange={event => setSignalDate(event.target.value)} className="block min-w-40 rounded-lg border border-border bg-base px-3 py-2 text-xs text-foreground">{result.data.dates.map(date => <option key={date} value={date}>{date}</option>)}</select>
          </label>
        </div>
        <Bagholder50HistoryChart points={result.data.points.map(point => ({ date: point.date, close: point.close }))} />
        <div className="overflow-x-auto rounded-xl border border-border">
          <table className="w-full min-w-[650px] text-left text-[10px]"><thead className="bg-base/60 text-muted"><tr>{['日期','开盘','收盘点位','累计收益','最大回撤'].map(label => <th key={label} className="px-3 py-2 font-medium">{label}</th>)}</tr></thead>
            <tbody className="divide-y divide-border/60">{result.data.points.slice(-20).reverse().map(point => <tr key={point.date} className="text-secondary"><td className="px-3 py-2">{point.date}</td><td className="px-3 py-2 font-mono">{point.open.toFixed(4)}</td><td className="px-3 py-2 font-mono">{point.close.toFixed(4)}</td><td className="px-3 py-2 font-mono">{percent(point.cum_return)}</td><td className="px-3 py-2 font-mono text-bear">{percent(point.drawdown)}</td></tr>)}</tbody>
          </table>
        </div>
        <div className="overflow-x-auto rounded-xl border border-border">
          <table className="w-full min-w-[640px] text-left text-[10px]">
            <thead className="bg-base/60 text-muted"><tr>{['信号日','进入日','退出日','理论收益','换手'].map(label => <th key={label} className="px-3 py-2 font-medium">{label}</th>)}</tr></thead>
            <tbody className="divide-y divide-border/60">
              {result.data.daily_returns.slice(-20).reverse().map(row => <tr key={row.signal_date} className="text-secondary">
                <td className="px-3 py-2">{row.signal_date}</td><td className="px-3 py-2">{row.entry_date}</td><td className="px-3 py-2">{row.exit_date}</td><td className="px-3 py-2 font-mono">{percent(row.long_return)}</td><td className="px-3 py-2 font-mono">{row.turnover == null ? '—' : row.turnover.toFixed(4)}</td>
              </tr>)}
              {!result.data.daily_returns.length && <tr><td colSpan={5} className="px-3 py-4 text-center text-muted">该版本没有可结算的日收益区间。</td></tr>}
            </tbody>
          </table>
        </div>
        {result.data.files.length > 0 && <div className="flex flex-wrap gap-2">{result.data.files.map(name => <button key={name} type="button" disabled={busy} onClick={() => void downloadOutput(buildId, name)} className="inline-flex max-w-full items-center gap-1.5 rounded-lg border border-border bg-base px-2.5 py-1.5 text-[10px] text-secondary hover:text-foreground disabled:opacity-50"><ArrowDownToLine className="h-3 w-3" /><span className="truncate">{name}</span></button>)}</div>}
      </div>}
    </Panel>

    {result.data && selectedDate && <div className="grid gap-4 xl:grid-cols-2">
      <Panel title="当日 Top50 名单" icon={<Search className="h-4 w-4 text-accent" />} aside={<span className="text-[10px] text-muted">信号日 {selectedDate}</span>}>
        {selection.isError ? <p className="text-xs text-danger" role="alert">{selection.error.message}</p> : selection.isPending ? <p className="text-xs text-muted" role="status">正在读取名单…</p> : selection.data?.items.length ? <div className="max-h-[500px] overflow-auto rounded-xl border border-border"><table className="w-full min-w-[560px] text-left text-[10px]"><thead className="sticky top-0 bg-base text-muted"><tr>{['排名','代码','综合分','追涨热度','换手放大','龙虎榜','特大单流量'].map(label => <th key={label} className="px-2.5 py-2 font-medium">{label}</th>)}</tr></thead><tbody className="divide-y divide-border/60">{selection.data.items.map(row => <tr key={row.ts_code} className="text-secondary"><td className="px-2.5 py-2">#{row.rank}</td><td className="px-2.5 py-2 font-mono text-foreground">{row.ts_code}</td><td className="px-2.5 py-2 font-mono">{(row.score * 100).toFixed(2)}</td>{[row.price_chase_20, row.turn_spike, row.toplist_cnt_20, row.elg_net_20].map((value, index) => <td key={index} className="px-2.5 py-2 font-mono">{value == null ? '—' : (value * 100).toFixed(1)}</td>)}</tr>)}</tbody></table></div> : <p className="text-xs text-muted">该信号日没有可用名单。</p>}
        <p className="mt-2 text-[9px] text-muted">公开因子按横截面百分位计入综合分。每项分量以 0–100 显示，龙虎榜次数按原始数值显示。</p>
      </Panel>
        <Panel title="构建区间末日全市场排序" icon={<Search className="h-4 w-4 text-accent" />} aside={scores.data && <span className="text-[10px] text-muted">{scores.data.signal_date} · {scores.data.total.toLocaleString()} 只</span>}>
        <form className="mb-3 flex gap-2" onSubmit={(event: FormEvent) => { event.preventDefault(); setScoreQuery(scoreInput.trim()); setScoreOffset(0) }}>
          <input value={scoreInput} onChange={event => setScoreInput(event.target.value)} placeholder="搜索代码或名称" aria-label="搜索全市场拥挤度排序" className="min-w-0 flex-1 rounded-lg border border-border bg-base px-3 py-2 text-xs text-foreground" />
          <button type="submit" className="inline-flex items-center gap-1 rounded-lg border border-border bg-base px-3 py-2 text-xs text-foreground"><Search className="h-3.5 w-3.5" />搜索</button>
        </form>
        {scores.isError ? <p className="text-xs text-danger" role="alert">{scores.error.message}</p> : scores.isPending ? <p className="text-xs text-muted" role="status">正在读取全市场排序…</p> : scores.data?.items.length ? <>
          <div className="max-h-[480px] overflow-auto rounded-xl border border-border"><table className="w-full text-left text-[10px]"><thead className="sticky top-0 bg-base text-muted"><tr>{['排名','代码','名称','拥挤度分'].map(label => <th key={label} className="px-2.5 py-2 font-medium">{label}</th>)}</tr></thead><tbody className="divide-y divide-border/60">{scores.data.items.map(row => <tr key={row.ts_code} className="text-secondary"><td className="px-2.5 py-2">#{row.rank}</td><td className="px-2.5 py-2 font-mono text-foreground">{row.ts_code}</td><td className="px-2.5 py-2">{row.name || '—'}</td><td className="px-2.5 py-2 font-mono">{(row.score * 100).toFixed(2)}</td></tr>)}</tbody></table></div>
          <div className="mt-2 flex items-center justify-between text-[10px] text-muted"><span>{scoreOffset + 1}–{scoreOffset + scores.data.items.length} / {scores.data.total}</span><div className="flex gap-2"><button type="button" disabled={!scoreOffset} onClick={() => setScoreOffset(Math.max(0, scoreOffset - 100))} className="rounded border border-border px-2 py-1 disabled:opacity-40">上一页</button><button type="button" disabled={scoreOffset + scores.data.items.length >= scores.data.total} onClick={() => setScoreOffset(scoreOffset + 100)} className="rounded border border-border px-2 py-1 disabled:opacity-40">下一页</button></div></div>
        </> : <p className="text-xs text-muted">该页没有匹配的股票。</p>}
      <p className="mt-2 text-[9px] text-muted">展示本构建结束日的全市场横截面。分数越高，表示拥挤度越高，不构成买卖信号。</p>
      </Panel>
    </div>}
  </div>
}
