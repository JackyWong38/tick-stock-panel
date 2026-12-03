"""Storage and fact-based review for user-confirmed broker holdings snapshots."""
from __future__ import annotations

import json
import logging
import re
import sqlite3
from contextlib import closing
from datetime import date
from pathlib import Path
from typing import Any

from app.market_time import cn_now, cn_today

logger = logging.getLogger(__name__)

_ACCOUNT_ID = re.compile(r"^[A-Za-z0-9_-]{1,40}$")
_SYMBOL = re.compile(r"^\d{6}\.(?:SH|SZ|BJ)$")
_NOTIFICATION_STATES = {"pending", "sending", "sent", "failed", "not_configured"}


def validate_account_id(account_id: str) -> str:
    value = str(account_id or "").strip()
    if not _ACCOUNT_ID.fullmatch(value):
        raise ValueError("账户标识只能使用 1 到 40 位字母、数字、下划线或连字符")
    return value


class HoldingsStore:
    """A small SQLite store with one confirmed snapshot per account and date."""

    def __init__(self, data_dir: Path):
        self.root = Path(data_dir) / "user_data" / "extensions" / "real_holdings"
        self.database = self.root / "holdings.sqlite3"

    def _connect(self) -> sqlite3.Connection:
        self.root.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(self.database, timeout=10, isolation_level=None)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA busy_timeout = 10000")
        db.execute(
            """CREATE TABLE IF NOT EXISTS snapshots (
                account_id TEXT NOT NULL,
                snapshot_date TEXT NOT NULL,
                confirmed_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                confirmation_note TEXT,
                positions_json TEXT NOT NULL,
                notification_state TEXT NOT NULL,
                notification_payload TEXT,
                PRIMARY KEY (account_id, snapshot_date)
            )"""
        )
        return db

    @staticmethod
    def _decode_row(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "account_id": row["account_id"],
            "snapshot_date": row["snapshot_date"],
            "confirmed_at": row["confirmed_at"],
            "updated_at": row["updated_at"],
            "confirmation_note": row["confirmation_note"],
            "positions": json.loads(row["positions_json"]),
        }

    def accounts(self) -> list[str]:
        with closing(self._connect()) as db:
            rows = db.execute(
                "SELECT DISTINCT account_id FROM snapshots ORDER BY account_id"
            ).fetchall()
        return [row[0] for row in rows]

    def list_snapshots(self, account_id: str | None = None) -> list[dict[str, Any]]:
        if account_id is not None:
            account_id = validate_account_id(account_id)
        with closing(self._connect()) as db:
            if account_id is None:
                rows = db.execute(
                    "SELECT * FROM snapshots ORDER BY snapshot_date DESC, account_id"
                ).fetchall()
            else:
                rows = db.execute(
                    "SELECT * FROM snapshots WHERE account_id=? ORDER BY snapshot_date DESC",
                    (account_id,),
                ).fetchall()
        return [
            {
                "account_id": row["account_id"],
                "snapshot_date": row["snapshot_date"],
                "confirmed_at": row["confirmed_at"],
                "updated_at": row["updated_at"],
                "position_count": len(json.loads(row["positions_json"])),
                "notification_status": self._public_notification_state(row["notification_state"]),
            }
            for row in rows
        ]

    def get_snapshot(self, account_id: str, snapshot_date: date | str) -> dict[str, Any] | None:
        account_id = validate_account_id(account_id)
        date_text = snapshot_date.isoformat() if isinstance(snapshot_date, date) else str(snapshot_date)
        with closing(self._connect()) as db:
            row = db.execute(
                "SELECT * FROM snapshots WHERE account_id=? AND snapshot_date=?",
                (account_id, date_text),
            ).fetchone()
            if row is None:
                return None
            return self._detail(db, row)

    def confirm_snapshot(
        self,
        account_id: str,
        snapshot_date: date,
        positions: list[dict[str, Any]],
        confirmation_note: str | None,
        *,
        feishu_configured: bool,
    ) -> dict[str, Any]:
        account_id = validate_account_id(account_id)
        if snapshot_date > cn_today():
            raise ValueError("持仓日期不能晚于今天")
        date_text = snapshot_date.isoformat()
        normalized = self._normalize_positions(positions)
        positions_json = json.dumps(
            normalized, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
        )
        now = cn_now().isoformat(timespec="microseconds")

        with closing(self._connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                existing = db.execute(
                    "SELECT * FROM snapshots WHERE account_id=? AND snapshot_date=?",
                    (account_id, date_text),
                ).fetchone()
                created = existing is None
                corrected = False
                idempotent = False
                if created:
                    state = "pending" if feishu_configured else "not_configured"
                    db.execute(
                        """INSERT INTO snapshots
                           (account_id, snapshot_date, confirmed_at, updated_at,
                            confirmation_note, positions_json, notification_state)
                           VALUES (?, ?, ?, ?, ?, ?, ?)""",
                        (
                            account_id, date_text, now, now, confirmation_note,
                            positions_json, state,
                        ),
                    )
                elif (
                    existing["positions_json"] == positions_json
                    and existing["confirmation_note"]
                    == (confirmation_note if confirmation_note is not None else existing["confirmation_note"])
                ):
                    idempotent = True
                else:
                    corrected = True
                    state = existing["notification_state"]
                    updated_note = (
                        confirmation_note
                        if confirmation_note is not None
                        else existing["confirmation_note"]
                    )
                    db.execute(
                        """UPDATE snapshots SET updated_at=?,
                           confirmation_note=?, positions_json=?
                           WHERE account_id=? AND snapshot_date=?""",
                        (
                            now, updated_note,
                            positions_json, account_id, date_text,
                        ),
                    )

                row = db.execute(
                    "SELECT * FROM snapshots WHERE account_id=? AND snapshot_date=?",
                    (account_id, date_text),
                ).fetchone()
                detail = self._detail(db, row)
                state = row["notification_state"]
                if state == "pending":
                    db.execute(
                        "UPDATE snapshots SET notification_payload=? WHERE account_id=? AND snapshot_date=?",
                        (json.dumps(self._notification_payload(detail), ensure_ascii=False), account_id, date_text),
                    )
                db.commit()
            except BaseException:
                db.rollback()
                raise

        if corrected and state != "pending":
            status = "suppressed_replacement"
        else:
            status = self._public_notification_state(state)
        return {
            **detail,
            "created": created,
            "corrected": corrected,
            "idempotent": idempotent,
            "notification": {
                "status": status,
                "policy": "first_confirmation_per_account_date_only",
            },
            "should_dispatch": state == "pending",
        }

    def claim_notification(self, account_id: str, snapshot_date: date | str) -> dict[str, Any] | None:
        """Atomically claim a single push; retries and corrections cannot send twice."""
        date_text = snapshot_date.isoformat() if isinstance(snapshot_date, date) else str(snapshot_date)
        with closing(self._connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                changed = db.execute(
                    """UPDATE snapshots SET notification_state='sending'
                       WHERE account_id=? AND snapshot_date=? AND notification_state='pending'""",
                    (account_id, date_text),
                ).rowcount
                if not changed:
                    db.commit()
                    return None
                row = db.execute(
                    "SELECT notification_payload FROM snapshots WHERE account_id=? AND snapshot_date=?",
                    (account_id, date_text),
                ).fetchone()
                db.commit()
                if row is None or not row[0]:
                    return None
                return json.loads(row[0])
            except BaseException:
                db.rollback()
                raise

    def set_notification_state(self, account_id: str, snapshot_date: date | str, state: str) -> None:
        if state not in _NOTIFICATION_STATES:
            raise ValueError("invalid notification state")
        date_text = snapshot_date.isoformat() if isinstance(snapshot_date, date) else str(snapshot_date)
        with closing(self._connect()) as db:
            db.execute(
                "UPDATE snapshots SET notification_state=? WHERE account_id=? AND snapshot_date=?",
                (state, account_id, date_text),
            )

    def notification_state(self, account_id: str, snapshot_date: date | str) -> str | None:
        date_text = snapshot_date.isoformat() if isinstance(snapshot_date, date) else str(snapshot_date)
        with closing(self._connect()) as db:
            row = db.execute(
                "SELECT notification_state FROM snapshots WHERE account_id=? AND snapshot_date=?",
                (account_id, date_text),
            ).fetchone()
        return row[0] if row else None

    @staticmethod
    def _normalize_positions(positions: list[dict[str, Any]]) -> list[dict[str, Any]]:
        by_symbol: dict[str, dict[str, Any]] = {}
        for source in positions:
            symbol = str(source.get("symbol") or "").strip().upper()
            if not _SYMBOL.fullmatch(symbol):
                raise ValueError("确认持仓时证券代码须包含市场后缀，例如 600000.SH")
            if symbol in by_symbol:
                raise ValueError(f"同一快照不能重复包含证券：{symbol}")
            quantity = source.get("quantity")
            if isinstance(quantity, bool) or not isinstance(quantity, int) or quantity <= 0:
                raise ValueError(f"{symbol} 的持仓数量须为正整数")
            item: dict[str, Any] = {
                "symbol": symbol,
                "name": str(source.get("name") or "").strip()[:80] or None,
                "quantity": quantity,
                "cost_price": source.get("cost_price"),
                "market_price": source.get("market_price"),
            }
            for key in ("cost_price", "market_price"):
                value = item[key]
                if value is not None:
                    try:
                        number = float(value)
                    except (TypeError, ValueError) as exc:
                        raise ValueError(f"{symbol} 的价格格式无效") from exc
                    if number != number or abs(number) == float("inf"):
                        raise ValueError(f"{symbol} 的价格须为有限数字")
                    if key == "market_price" and number <= 0:
                        raise ValueError(f"{symbol} 的现价须为正数")
                    item[key] = number
            by_symbol[symbol] = item
        return [by_symbol[symbol] for symbol in sorted(by_symbol)]

    @staticmethod
    def _public_notification_state(state: str) -> str:
        return "queued" if state == "pending" else state

    @classmethod
    def _detail(cls, db: sqlite3.Connection, row: sqlite3.Row) -> dict[str, Any]:
        snapshot = cls._decode_row(row)
        prior_row = db.execute(
            """SELECT * FROM snapshots WHERE account_id=? AND snapshot_date < ?
               ORDER BY snapshot_date DESC LIMIT 1""",
            (snapshot["account_id"], snapshot["snapshot_date"]),
        ).fetchone()
        prior = cls._decode_row(prior_row) if prior_row else None
        changes = cls._changes(prior, snapshot)
        review = cls._review(
            snapshot["positions"], prior, changes, snapshot["snapshot_date"]
        )
        return {
            "snapshot": snapshot,
            "comparison": {
                "is_baseline": prior is None,
                "prior_date": prior["snapshot_date"] if prior else None,
                "changes": changes,
            },
            "review": review,
        }

    @staticmethod
    def _changes(prior: dict[str, Any] | None, current: dict[str, Any]) -> list[dict[str, Any]]:
        if prior is None:
            return []
        before = {item["symbol"]: item for item in prior["positions"]}
        after = {item["symbol"]: item for item in current["positions"]}
        changes = []
        for symbol in sorted(before.keys() | after.keys()):
            old = before.get(symbol)
            new = after.get(symbol)
            old_qty = int(old["quantity"]) if old else 0
            new_qty = int(new["quantity"]) if new else 0
            delta = new_qty - old_qty
            if delta == 0:
                continue
            changes.append({
                "symbol": symbol,
                "name": (new or old).get("name") or symbol,
                "prior_quantity": old_qty,
                "current_quantity": new_qty,
                "quantity_delta": delta,
                "change": "增加" if delta > 0 else "减少",
            })
        return changes

    @staticmethod
    def _review(
        positions: list[dict[str, Any]], prior: dict[str, Any] | None,
        changes: list[dict[str, Any]], current_date: str,
    ) -> dict[str, list[str]]:
        strengths: list[str] = []
        weaknesses: list[str] = []
        notes: list[str] = []
        valued = [item for item in positions if item.get("market_price") is not None]
        compared = [
            item for item in positions
            if item.get("market_price") is not None and item.get("cost_price") is not None
        ]

        strengths.append(f"已确认 {len(positions)} 个持仓标的。")
        if compared:
            above = sum(item["market_price"] >= item["cost_price"] for item in compared)
            below = len(compared) - above
            strengths.append(f"已提供成本和现价的标的中，{above}/{len(compared)} 个现价不低于成本。")
            if below:
                weaknesses.append(f"已提供成本和现价的标的中，{below}/{len(compared)} 个现价低于成本。")
        else:
            notes.append("缺少可比较的成本价和现价，未评估浮动盈亏。")

        if positions and len(valued) == len(positions):
            values = [(item, item["quantity"] * item["market_price"]) for item in valued]
            total_value = sum(value for _, value in values)
            if total_value > 0:
                largest, largest_value = max(values, key=lambda pair: pair[1])
                ratio = largest_value / total_value
                notes.append(f"按已确认股数和现价估算的持仓市值合计 {total_value:.2f} 元。")
                if len(positions) > 1:
                    weaknesses.append(
                        f"最大单一持仓 {largest.get('name') or largest['symbol']}，"
                        f"占已提供持仓市值 {ratio:.1%}。"
                    )
        elif positions:
            notes.append(f"{len(valued)}/{len(positions)} 个标的提供了现价，未计算完整持仓市值和集中度。")
        else:
            weaknesses.append("当前为空仓快照，无法评估持仓分布或盈亏。")

        if prior is None:
            weaknesses.append("这是该账户的首个快照，没有更早数据可供比较。")
        else:
            days = (date.fromisoformat(current_date) - date.fromisoformat(prior["snapshot_date"])).days
            notes.append(
                f"比较区间为 {prior['snapshot_date']} 至 {current_date}（{days} 个自然日），"
                f"有 {len(changes)} 个标的出现持仓股数净变化。"
            )
            notes.append("没有成交记录，不能计算换手率或评价执行质量。")
        notes.append("股数差额仅表示两个快照间的净持仓变化，不能据此推断成交、价格或发生时间。")
        return {"strengths": strengths, "weaknesses": weaknesses, "notes": notes}

    @staticmethod
    def _notification_payload(detail: dict[str, Any]) -> dict[str, str]:
        snapshot = detail["snapshot"]
        review = detail["review"]
        comparison = detail["comparison"]
        lines = [
            f"账户：{snapshot['account_id']}",
            f"持仓日期：{snapshot['snapshot_date']}",
            f"确认标的：{len(snapshot['positions'])} 只",
        ]
        if comparison["is_baseline"]:
            lines.append("首个基准快照，尚无更早快照可供比较。")
        else:
            prior_date = comparison["prior_date"]
            lines.append(f"比较区间：{prior_date} 至 {snapshot['snapshot_date']}；以下为推断净变化：")
            changes = comparison["changes"]
            if changes:
                change_summary = "，".join(
                    f"{item['symbol']} {item['quantity_delta']:+d}股"
                    for item in changes[:5]
                )
                if len(changes) > 5:
                    change_summary += f"，另有 {len(changes) - 5} 项"
                lines.append(change_summary)
            else:
                lines.append("持仓股数未见净变化。")
        if review["strengths"]:
            lines.append("正向事实：" + review["strengths"][0])
        if review["weaknesses"]:
            lines.append("需关注：" + review["weaknesses"][0])
        lines.append("快照差额不代表成交、成交价或发生时间；无成交记录，不能评价执行质量。")
        return {"title": f"真实持仓快照 · {snapshot['snapshot_date']}", "body": "\n".join(lines)}


def deliver_feishu_notification(data_dir: Path, account_id: str, snapshot_date: date | str) -> None:
    """Claim and send outside the snapshot transaction; a date is pushed at most once."""
    store = HoldingsStore(data_dir)
    try:
        payload = store.claim_notification(account_id, snapshot_date)
        if payload is None:
            return
        from app.services import preferences, webhook_adapter

        prefs = preferences.load()
        url = prefs.get("feishu_webhook_url", "")
        if not webhook_adapter.is_valid_feishu_url(url):
            store.set_notification_state(account_id, snapshot_date, "not_configured")
            return
        sent = webhook_adapter.send_feishu(
            url, payload["title"], payload["body"], prefs.get("feishu_webhook_secret", "")
        )
        store.set_notification_state(account_id, snapshot_date, "sent" if sent else "failed")
    except Exception:
        logger.exception("real holdings Feishu delivery failed for account %s", account_id)
        try:
            store.set_notification_state(account_id, snapshot_date, "failed")
        except (OSError, sqlite3.Error, ValueError):
            logger.exception("could not persist real holdings notification status")
