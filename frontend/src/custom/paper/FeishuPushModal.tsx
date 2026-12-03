import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Link } from 'react-router-dom'
import { Modal } from '@/components/Modal'
import { toast } from '@/components/Toast'
import { api } from '@/lib/api'
import { QK } from '@/lib/queryKeys'

export function FeishuPushModal({ onClose }: { onClose: () => void }) {
  const qc = useQueryClient()
  const accountsQ = useQuery({ queryKey: QK.paperAccounts, queryFn: api.paperAccounts })
  const pushQ = useQuery({ queryKey: QK.paperFeishuPush, queryFn: api.paperFeishuPush })
  const [draft, setDraft] = useState<Set<string>>()
  const saved = new Set(pushQ.data?.account_ids)
  const selected = draft ?? saved
  const accounts = accountsQ.data?.accounts ?? []
  const selectedIds = accounts.filter(account => selected.has(account.id)).map(account => account.id)
  const dirty = selectedIds.length !== saved.size || selectedIds.some(id => !saved.has(id))
  const unavailable = accountsQ.isError || pushQ.isError
  const loading = accountsQ.isPending || pushQ.isPending

  const save = useMutation({
    mutationFn: api.savePaperFeishuPush,
    onSuccess: result => {
      qc.setQueryData(QK.paperFeishuPush, result)
      toast(result.account_ids.length ? `已保存 ${result.account_ids.length} 个账户的飞书订阅` : '已关闭模拟盘飞书推送', 'success')
      onClose()
    },
  })
  const close = () => { if (!save.isPending) onClose() }

  return (
    <Modal onClose={close} labelledBy="paper-feishu-title">
      <div className="space-y-4 p-5">
        <header>
          <h2 id="paper-feishu-title" className="text-sm font-semibold text-foreground">飞书成交推送</h2>
          <p className="mt-1 text-xs leading-relaxed text-muted">勾选要订阅的账户。手动或策略买卖成交后，将把标的、价格、数量、时间和原因发送到已配置的飞书群。</p>
        </header>

        {pushQ.data && (
          <div className="flex flex-wrap items-center justify-between gap-2 rounded-btn bg-elevated px-3 py-2 text-xs">
            <span className={pushQ.data.webhook_configured ? 'text-secondary' : 'text-warning'}>
              {pushQ.data.webhook_configured ? '飞书机器人已配置' : '飞书机器人尚未配置，配置后开始推送'}
            </span>
            <Link to="/settings?tab=monitoring&highlight=webhooks" className="text-accent hover:underline">查看推送设置</Link>
          </div>
        )}

        {unavailable ? (
          <div role="alert" className="space-y-2 text-xs text-danger">
            <p>{(pushQ.error ?? accountsQ.error)?.message || '飞书推送设置读取失败'}</p>
            <button type="button" className="text-accent hover:underline" onClick={() => { void accountsQ.refetch(); void pushQ.refetch() }}>重试</button>
          </div>
        ) : loading ? (
          <p className="py-3 text-xs text-muted">正在读取账户与订阅设置…</p>
        ) : accounts.length ? (
          <fieldset disabled={save.isPending} className="max-h-[min(45vh,24rem)] overflow-y-auto rounded-btn border border-border">
            <legend className="sr-only">订阅账户</legend>
            {accounts.map(account => (
              <label key={account.id} className="flex cursor-pointer items-center gap-3 border-b border-border/50 px-3 py-2.5 last:border-0 hover:bg-elevated">
                <input type="checkbox" className="accent-accent" checked={selected.has(account.id)} onChange={event => {
                  const checked = event.target.checked
                  setDraft(previous => {
                    const next = new Set(previous ?? saved)
                    if (checked) next.add(account.id)
                    else next.delete(account.id)
                    return next
                  })
                }} />
                <span className="min-w-0 flex-1 text-xs text-foreground">{account.name}<span className="ml-2 break-all font-mono text-[10px] text-muted">{account.id}</span></span>
                {account.status === 'frozen' && <span className="shrink-0 text-[10px] text-muted">冻结</span>}
              </label>
            ))}
          </fieldset>
        ) : <p className="py-3 text-xs text-muted">暂无模拟账户。</p>}

        {save.error && <p role="alert" className="text-xs text-danger">{save.error.message}</p>}
        <footer className="flex items-center gap-2 border-t border-border pt-3">
          <span className="flex-1 text-xs text-muted">{!loading && !unavailable && `已选 ${selectedIds.length} 个账户`}</span>
          <button type="button" onClick={close} disabled={save.isPending} className="rounded-btn border border-border px-3 py-1.5 text-xs text-secondary disabled:opacity-50">取消</button>
          <button type="button" disabled={!dirty || loading || unavailable || save.isPending} onClick={() => save.mutate(selectedIds)} className="rounded-btn bg-accent px-3 py-1.5 text-xs font-medium text-white disabled:opacity-50">
            {save.isPending ? '保存中…' : '保存订阅'}
          </button>
        </footer>
      </div>
    </Modal>
  )
}
