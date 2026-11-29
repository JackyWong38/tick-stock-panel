import { useEffect, useState } from 'react'
import { ExternalLink, RefreshCw } from 'lucide-react'

export function DailyStockAnalysis() {
  const { protocol, hostname, origin } = window.location
  const local = protocol === 'http:' && (hostname === 'localhost' || hostname === '127.0.0.1')
  const workspace = `http://${hostname}:3020`
  const canEmbed = local && origin !== workspace
  const [connection, setConnection] = useState<'checking' | 'ready' | 'offline'>('checking')
  const [attempt, setAttempt] = useState(0)

  useEffect(() => {
    if (!canEmbed) return
    const controller = new AbortController()
    let active = true
    const timeout = window.setTimeout(() => controller.abort(), 4000)
    void fetch(`${workspace}/api/health`, { signal: controller.signal, credentials: 'omit' })
      .then(async response => response.ok && (await response.json()).status === 'ok')
      .then(ready => { if (active) setConnection(ready ? 'ready' : 'offline') })
      .catch(() => { if (active) setConnection('offline') })
      .finally(() => window.clearTimeout(timeout))
    return () => {
      active = false
      window.clearTimeout(timeout)
      controller.abort()
    }
  }, [attempt, canEmbed, workspace])

  return (
    <section className="flex h-[calc(100dvh-6rem)] min-h-[28rem] flex-col overflow-hidden rounded-card border border-border bg-surface">
      <header className="flex shrink-0 flex-wrap items-center justify-between gap-2 border-b border-border px-4 py-2">
        <h1 className="text-sm font-semibold text-foreground">每日股票分析</h1>
        {canEmbed && (
          <div className="flex items-center gap-3 text-xs text-secondary">
            <button
              type="button"
              className="inline-flex items-center gap-1 rounded-btn px-2 py-1 hover:bg-elevated disabled:opacity-50"
              disabled={connection === 'checking'}
              onClick={() => {
                setConnection('checking')
                setAttempt(value => value + 1)
              }}
            >
              <RefreshCw className="h-3.5 w-3.5" />重新连接
            </button>
            <a className="inline-flex items-center gap-1" href={workspace} target="_blank" rel="noopener noreferrer">
              <ExternalLink className="h-3.5 w-3.5" />新窗口打开
            </a>
          </div>
        )}
      </header>
      {canEmbed && connection === 'ready' ? (
        <iframe
          title="Daily Stock Analysis 工作台"
          src={workspace}
          referrerPolicy="no-referrer"
          sandbox="allow-scripts allow-same-origin allow-forms allow-downloads allow-popups allow-popups-to-escape-sandbox"
          allow="clipboard-write"
          className="min-h-0 w-full flex-1 border-0"
        />
      ) : (
        <div className="grid flex-1 place-items-center p-6 text-center text-sm text-secondary" role="status">
          {!canEmbed ? '请通过本机 HTTP 地址打开 Panel，再进入每日股票分析。' : connection === 'checking' ? '正在连接分析服务…' : (
            <span>分析服务暂未连接。运行项目根目录的 <code>start-dsa.bat</code> 后，点击「重新连接」。</span>
          )}
        </div>
      )}
    </section>
  )
}
