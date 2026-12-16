"""Opt-in Feishu delivery for newly booked simulated fills."""
from datetime import datetime
from pathlib import Path

from app.services import preferences, webhook_adapter
from app.strategy import paper

_SELECTION_KEY = "paper_feishu_accounts"


def _selection(prefs: dict) -> dict:
    value = prefs.get(_SELECTION_KEY)
    return value if isinstance(value, dict) else {}


def status(data_dir: Path) -> dict:
    with paper.PAPER_LOCK:
        prefs = preferences.load()
        selection = _selection(prefs)
        account_ids = []
        if selection:
            for account_id in paper.list_account_ids(data_dir):
                if account_id not in selection:
                    continue
                account = paper.get_account(data_dir, account_id)
                if account and selection[account_id] == account.get("created_at"):
                    account_ids.append(account_id)
    return {
        "account_ids": account_ids,
        "webhook_configured": webhook_adapter.is_valid_feishu_url(prefs.get("feishu_webhook_url", "")),
    }


def save_selection(data_dir: Path, account_ids: list[str]) -> dict:
    with paper.PAPER_LOCK:
        existing = set(paper.list_account_ids(data_dir)) if account_ids else set()
        selected = {}
        for account_id in dict.fromkeys(account_ids):
            paper.validate_account_id(account_id)
            account = paper.get_account(data_dir, account_id) if account_id in existing else None
            if not account:
                raise ValueError(f"模拟账户不存在：{account_id}")
            # An account recreated under the same ID must opt in again.
            selected[account_id] = account.get("created_at")
        preferences.save({_SELECTION_KEY: selected})
        return status(data_dir)


def enqueue_fill(account_id: str, account: dict, fill: dict) -> None:
    """Submit once from the fill write path, outside all ledger replay paths."""
    prefs = preferences.load()
    selection = _selection(prefs)
    if account_id not in selection or selection[account_id] != account.get("created_at"):
        return
    url = prefs.get("feishu_webhook_url", "")
    if not webhook_adapter.is_valid_feishu_url(url):
        return

    from app.services.quote_service import submit_webhook

    side = "买入" if fill["side"] == "buy" else "卖出"
    reason = fill.get("trade_reason") or {}
    reason_text = " · ".join(str(reason[key]) for key in ("strategy_name", "label", "detail") if reason.get(key))
    signals = reason.get("signal_labels") or reason.get("signals")
    if fill["side"] == "sell" and signals:
        reason_text = " · ".join(filter(None, (reason_text, "命中卖点 " + "、".join(map(str, signals)))))
    execution_time = fill.get("execution_at")
    if execution_time:
        execution_time = datetime.fromisoformat(execution_time).isoformat(sep=" ", timespec="seconds")
    clock_note = "（开收盘撮合时刻）" if fill.get("execution_time_is_representative") else ""
    body = [
        f"账户：{account.get('name') or account_id}（{account_id}）",
        f"标的：{fill['symbol']}",
        f"成交：{fill['qty']} 股 × {fill['price']:.3f} 元，费用 {fill['fee']:.2f} 元",
        f"时间：{execution_time or fill['date']}{clock_note}",
    ]
    if reason_text:
        body.append(f"原因：{reason_text}")
    submit_webhook(webhook_adapter.send_feishu, url, f"模拟盘{side}成交", "\n".join(body),
                   prefs.get("feishu_webhook_secret", ""))
