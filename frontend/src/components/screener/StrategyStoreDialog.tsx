import { useEffect, useState } from 'react'
import { AnimatePresence, motion } from 'framer-motion'
import { Check, Clock3, Download, RefreshCw, Store, X } from 'lucide-react'
import { api } from '@/lib/api'
import { toast } from '@/components/Toast'
import { useDialogBackdrop } from '@/lib/useDialogBackdrop'

interface Props {
  open: boolean
  onClose: () => void
  onImported?: () => void
}

type StrategyTemplate = Awaited<ReturnType<typeof api.strategyTemplates>>['templates'][number]

export function StrategyStoreDialog({ open, onClose, onImported }: Props) {
  const backdrop = useDialogBackdrop(onClose)
  const [template, setTemplate] = useState<StrategyTemplate | null>(null)
  const [loading, setLoading] = useState(false)
  const [installing, setInstalling] = useState(false)
  const [loadError, setLoadError] = useState('')

  useEffect(() => {
    if (!open) return
    let current = true
    setLoading(true)
    setLoadError('')
    void api.strategyTemplates()
      .then(result => { if (current) setTemplate(result.templates.find(item => item.id === 'minute-red-streak') ?? null) })
      .catch(error => { if (current) setLoadError(error instanceof Error ? error.message : '策略模板加载失败') })
      .finally(() => { if (current) setLoading(false) })
    return () => { current = false }
  }, [open])

  const importTemplate = async () => {
    if (!template || template.installed || installing) return
    setInstalling(true)
    try {
      await api.importStrategyTemplate(template.id)
      setTemplate({ ...template, installed: true })
      toast(`${template.name} 已添加到策略库。它尚未加入运行中的策略池。`, 'success')
      onImported?.()
    } catch (error) {
      toast(error instanceof Error ? error.message : '策略导入失败')
    } finally {
      setInstalling(false)
    }
  }

  return (
    <AnimatePresence>
      {open && (
        <motion.div
          initial={{ opacity: 0 }} animate={{ opacity: 1 }} exit={{ opacity: 0 }}
          className="fixed inset-0 z-50 flex items-center justify-center bg-black/50 p-4"
          {...backdrop}
        >
          <motion.section
            role="dialog" aria-modal="true" aria-label="获取策略"
            initial={{ opacity: 0, scale: 0.97, y: 8 }} animate={{ opacity: 1, scale: 1, y: 0 }}
            exit={{ opacity: 0, scale: 0.97, y: 8 }} transition={{ duration: 0.14 }}
            className="flex max-h-[78vh] w-full max-w-xl flex-col overflow-hidden rounded-card border border-border bg-surface shadow-xl"
          >
            <header className="flex shrink-0 items-center justify-between border-b border-border px-4 py-3">
              <span className="flex items-center gap-2 text-sm font-medium text-foreground">
                <Store className="h-4 w-4 text-accent" />获取策略
              </span>
              <button type="button" aria-label="关闭" onClick={onClose} className="rounded p-1 text-muted hover:bg-elevated hover:text-foreground">
                <X className="h-4 w-4" />
              </button>
            </header>

            <div className="min-h-0 flex-1 overflow-y-auto p-4">
              {loading ? (
                <div role="status" className="flex items-center gap-2 py-8 text-sm text-muted"><RefreshCw className="h-4 w-4 animate-spin" />正在加载策略模板…</div>
              ) : loadError ? (
                <div role="alert" className="py-8 text-sm text-danger">{loadError}</div>
              ) : template ? (
                <article className="rounded-card border border-border bg-base p-4">
                  <div className="flex items-start justify-between gap-4">
                    <div className="min-w-0">
                      <h2 className="text-sm font-semibold text-foreground">{template.name}</h2>
                      <p className="mt-1 text-xs leading-5 text-secondary">{template.description}</p>
                      <div className="mt-3 flex flex-wrap items-center gap-2 text-[11px] text-muted">
                        <span className="rounded bg-accent/10 px-2 py-1 text-accent">股票</span>
                <span className="rounded bg-elevated px-2 py-1">1 分钟</span>
                        <span className="inline-flex items-center gap-1 rounded bg-elevated px-2 py-1"><Clock3 className="h-3 w-3" />开盘窗口</span>
                      </div>
                    </div>
                    <button
                      type="button" disabled={template.installed || installing}
                      onClick={() => void importTemplate()}
                      className="inline-flex h-8 shrink-0 items-center gap-1.5 rounded-btn border border-accent/30 bg-accent/10 px-3 text-xs font-medium text-accent hover:bg-accent/15 disabled:border-border disabled:bg-elevated disabled:text-muted"
                    >
                      {template.installed ? <Check className="h-3.5 w-3.5" /> : <Download className="h-3.5 w-3.5" />}
                      {template.installed ? '已在策略库' : installing ? '导入中…' : '添加到策略库'}
                    </button>
                  </div>
                  <p className="mt-4 border-t border-border pt-3 text-[11px] leading-5 text-muted">
                    导入后作为未启用的自定义策略加入策略库，保留历史策略 ID 与已有参数引用。它不会加入当前运行池或启动扫描。遇到同 ID 策略时会提示冲突，不覆盖原文件。
                  </p>
                </article>
              ) : (
                <p role="status" className="py-8 text-sm text-muted">暂无可用策略模板。</p>
              )}
            </div>

            <footer className="flex shrink-0 justify-end border-t border-border px-4 py-3">
              <button type="button" onClick={onClose} className="h-8 rounded-btn border border-border px-3 text-xs text-secondary hover:bg-elevated">关闭</button>
            </footer>
          </motion.section>
        </motion.div>
      )}
    </AnimatePresence>
  )
}
