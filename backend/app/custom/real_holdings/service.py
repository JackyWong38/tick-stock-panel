"""Storage and fact-based review for user-confirmed broker holdings snapshots."""
from __future__ import annotations

import json
import logging
import math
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
_SUMMARY_LABELS = {
    "equity": "总资产",
    "daily_pnl": "账户当日总盈亏",
    "daily_return_pct": "账户当日收益率",
    "market_value": "总持仓市值",
    "position_pct": "仓位比例",
    "floating_pnl": "浮动盈亏",
    "available_cash": "可用资金",
    "withdrawable_cash": "可取资金",
}
_NON_NEGATIVE_FIELDS = {"equity", "market_value", "position_pct", "available_cash", "withdrawable_cash"}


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
                closed_positions_json TEXT NOT NULL DEFAULT '[]',
                account_summary_json TEXT,
                notification_state TEXT NOT NULL,
                notification_payload TEXT,
                PRIMARY KEY (account_id, snapshot_date)
            )"""
        )
        columns = {row["name"] for row in db.execute("PRAGMA table_info(snapshots)")}
        if {"closed_positions_json", "account_summary_json"} - columns:
            db.execute("BEGIN IMMEDIATE")
            try:
                columns = {row["name"] for row in db.execute("PRAGMA table_info(snapshots)")}
                if "closed_positions_json" not in columns:
                    db.execute(
                        "ALTER TABLE snapshots ADD COLUMN closed_positions_json TEXT NOT NULL DEFAULT '[]'"
                    )
                if "account_summary_json" not in columns:
                    db.execute("ALTER TABLE snapshots ADD COLUMN account_summary_json TEXT")
                db.commit()
            except BaseException:
                db.rollback()
                db.close()
                raise
        return db

    @staticmethod
    def _decode_row(row: sqlite3.Row) -> dict[str, Any]:
        positions = json.loads(row["positions_json"])
        summary_json = row["account_summary_json"]
        account_summary = json.loads(summary_json) if summary_json else None
        if account_summary is not None:
            account_summary = HoldingsStore._summary_with_return_source(account_summary, positions)
        return {
            "account_id": row["account_id"],
            "snapshot_date": row["snapshot_date"],
            "confirmed_at": row["confirmed_at"],
            "updated_at": row["updated_at"],
            "confirmation_note": row["confirmation_note"],
            "positions": positions,
            "closed_positions": json.loads(row["closed_positions_json"] or "[]"),
            "account_summary": account_summary,
        }

    def accounts(self) -> list[str]:
        with closing(self._connect()) as db:
            rows = db.execute(
                "SELECT DISTINCT account_id FROM snapshots ORDER BY account_id"
            ).fetchall()
        return [row[0] for row in rows]

    def latest_accounts(self) -> list[dict[str, Any]]:
        """One confirmed snapshot per account, without private notes or OCR data."""
        if not self.database.is_file():
            return []
        with closing(self._connect()) as db:
            rows = db.execute(
                """SELECT s.account_id, s.snapshot_date, s.positions_json, s.account_summary_json
                   FROM snapshots AS s
                   JOIN (
                       SELECT account_id, MAX(snapshot_date) AS latest_date
                       FROM snapshots WHERE snapshot_date <= ? GROUP BY account_id
                   ) AS latest
                   ON s.account_id = latest.account_id AND s.snapshot_date = latest.latest_date
                   ORDER BY s.snapshot_date DESC, s.account_id""",
                (cn_today().isoformat(),),
            ).fetchall()
        accounts = []
        for row in rows:
            positions = json.loads(row["positions_json"])
            supplied = json.loads(row["account_summary_json"]) if row["account_summary_json"] else {}
            accounts.append({
                "account_id": row["account_id"],
                "snapshot_date": row["snapshot_date"],
                "account_summary": self._summary_with_return_source(supplied, positions),
                "position_count": len(positions),
                "positions": positions,
            })
        return accounts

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
        closed_positions: list[dict[str, Any]] | None = None,
        account_summary: dict[str, Any] | None = None,
        closed_positions_provided: bool = True,
        account_summary_provided: bool = True,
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
                if existing is not None and not closed_positions_provided:
                    normalized_closed = json.loads(existing["closed_positions_json"] or "[]")
                else:
                    normalized_closed = self._normalize_closed_positions(closed_positions or [])
                previous_summary = (
                    json.loads(existing["account_summary_json"])
                    if existing is not None and existing["account_summary_json"] else None
                )
                if not account_summary_provided:
                    normalized_summary = previous_summary
                elif isinstance(account_summary, dict):
                    normalized_summary = self._normalize_account_summary({**(previous_summary or {}), **account_summary})
                else:
                    normalized_summary = self._normalize_account_summary(account_summary)
                active_symbols = {item["symbol"] for item in normalized}
                closed_symbols = {item["symbol"] for item in normalized_closed}
                if active_symbols & closed_symbols:
                    symbol = sorted(active_symbols & closed_symbols)[0]
                    raise ValueError(f"证券不能同时是持仓和已确认清仓：{symbol}")
                closed_positions_json = json.dumps(
                    normalized_closed, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
                )
                account_summary_json = (
                    json.dumps(
                        normalized_summary, ensure_ascii=False, sort_keys=True,
                        separators=(",", ":"), allow_nan=False,
                    )
                    if normalized_summary is not None else None
                )
                corrected = False
                idempotent = False
                if created:
                    state = "pending" if feishu_configured else "not_configured"
                    db.execute(
                        """INSERT INTO snapshots
                           (account_id, snapshot_date, confirmed_at, updated_at,
                            confirmation_note, positions_json, closed_positions_json,
                            account_summary_json, notification_state)
                           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                        (
                            account_id, date_text, now, now, confirmation_note,
                            positions_json, closed_positions_json, account_summary_json, state,
                        ),
                    )
                elif (
                    existing["positions_json"] == positions_json
                    and existing["closed_positions_json"] == closed_positions_json
                    and existing["account_summary_json"] == account_summary_json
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
                           confirmation_note=?, positions_json=?, closed_positions_json=?,
                           account_summary_json=?
                           WHERE account_id=? AND snapshot_date=?""",
                        (
                            now, updated_note,
                            positions_json, closed_positions_json, account_summary_json,
                            account_id, date_text,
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
    def _finite_number(value: Any, label: str, symbol: str | None = None) -> float | None:
        if value is None:
            return None
        prefix = f"{symbol} 的" if symbol else ""
        if isinstance(value, bool):
            raise ValueError(f"{prefix}{label}须为有限数字")
        try:
            number = float(value)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"{prefix}{label}格式无效") from exc
        if not math.isfinite(number):
            raise ValueError(f"{prefix}{label}须为有限数字")
        return number

    @classmethod
    def _normalize_closed_positions(cls, positions: list[dict[str, Any]]) -> list[dict[str, Any]]:
        if not isinstance(positions, list):
            raise ValueError("已确认清仓列表格式无效")
        by_symbol: dict[str, dict[str, Any]] = {}
        for source in positions:
            if not isinstance(source, dict):
                raise ValueError("已确认清仓列表格式无效")
            symbol = str(source.get("symbol") or "").strip().upper()
            if not _SYMBOL.fullmatch(symbol):
                raise ValueError("确认清仓时证券代码须包含市场后缀，例如 600000.SH")
            if symbol in by_symbol:
                raise ValueError(f"同一快照不能重复包含已确认清仓证券：{symbol}")
            by_symbol[symbol] = {
                "symbol": symbol,
                "name": str(source.get("name") or "").strip()[:80] or None,
                "daily_pnl": cls._finite_number(source.get("daily_pnl"), "当日盈亏", symbol),
                "daily_return_pct": cls._finite_number(
                    source.get("daily_return_pct"), "当日收益率", symbol
                ),
            }
        return [by_symbol[symbol] for symbol in sorted(by_symbol)]

    @classmethod
    def _normalize_account_summary(cls, summary: dict[str, Any] | None) -> dict[str, float | None] | None:
        if summary is None:
            return None
        if not isinstance(summary, dict):
            raise ValueError("账户盈亏摘要格式无效")
        result = {}
        for key, label in _SUMMARY_LABELS.items():
            if key in summary:
                value = cls._finite_number(summary[key], label)
                if key in _NON_NEGATIVE_FIELDS and value is not None and value < 0:
                    raise ValueError(f"{label}不能为负数")
                result[key] = value
        return result or None

    @staticmethod
    def _summary_with_return_source(summary: dict[str, Any], positions: list[dict[str, Any]]) -> dict[str, Any]:
        result = {
            "equity": summary.get("equity"),
            "daily_pnl": summary.get("daily_pnl"),
            "daily_return_pct": summary.get("daily_return_pct"),
            "return_source": None,
        }
        result.update({key: summary[key] for key in _SUMMARY_LABELS if key in summary})
        market_value = result.get("market_value")
        if market_value is not None:
            result["market_value_source"] = "broker"
        elif all(position.get("market_price") is not None for position in positions):
            total = sum(position["quantity"] * position["market_price"] for position in positions)
            result["market_value"] = market_value = round(total, 2)
            result["market_value_source"] = "positions"
        if result.get("position_pct") is not None:
            result["position_source"] = "broker"
        elif market_value is not None and result["equity"] is not None and result["equity"] > 0:
            position_pct = (market_value / result["equity"]) * 100
            if math.isfinite(position_pct):
                result["position_pct"] = position_pct
                result["position_source"] = "derived"
        if result["daily_return_pct"] is not None:
            result["return_source"] = "broker"
        elif result["equity"] is not None and result["daily_pnl"] is not None:
            previous_equity = result["equity"] - result["daily_pnl"]
            if previous_equity > 0:
                estimated = 100 * result["daily_pnl"] / previous_equity
                if math.isfinite(estimated):
                    result["daily_return_pct"] = estimated
                    result["return_source"] = "estimated"
        return result

    @classmethod
    def sanitize_ocr_closed_candidates(cls, candidates: Any) -> list[dict[str, Any]] | None:
        if not isinstance(candidates, list):
            return None
        result = []
        for source in candidates:
            if not isinstance(source, dict):
                continue
            symbol = str(source.get("symbol") or "").strip().upper()
            item: dict[str, Any] = {
                "symbol": symbol if _SYMBOL.fullmatch(symbol) else "",
                "name": str(source.get("name") or "").strip()[:80] or None,
            }
            for key, label in (("daily_pnl", "当日盈亏"), ("daily_return_pct", "当日收益率")):
                try:
                    item[key] = cls._finite_number(source.get(key), label)
                except ValueError:
                    item[key] = None
            result.append(item)
        return result

    @classmethod
    def sanitize_ocr_account_summary(cls, summary: Any) -> dict[str, float | None] | None:
        if not isinstance(summary, dict):
            return None
        result = {}
        for key, label in _SUMMARY_LABELS.items():
            if key not in summary:
                continue
            try:
                value = cls._finite_number(summary[key], label)
            except ValueError:
                continue
            if key in _NON_NEGATIVE_FIELDS and value is not None and value < 0:
                continue
            result[key] = value
        return result or None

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
            snapshot["positions"], prior, changes, snapshot["snapshot_date"],
            snapshot["account_summary"], snapshot["closed_positions"],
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
        account_summary: dict[str, Any] | None = None,
        closed_positions: list[dict[str, Any]] | None = None,
    ) -> dict[str, list[str]]:
        strengths: list[str] = []
        weaknesses: list[str] = []
        notes: list[str] = []
        closed_positions = closed_positions or []
        valued = [item for item in positions if item.get("market_price") is not None]
        compared = [
            item for item in positions
            if item.get("market_price") is not None and item.get("cost_price") is not None
        ]

        strengths.append(f"已确认 {len(positions)} 个持仓标的。")
        if account_summary:
            if account_summary.get("daily_pnl") is not None:
                notes.append(f"账户当日总盈亏：{account_summary['daily_pnl']:+.2f} 元。")
            if account_summary.get("daily_return_pct") is not None:
                source = "估算" if account_summary.get("return_source") == "estimated" else "券商显示"
                notes.append(
                    f"账户当日收益率：{account_summary['daily_return_pct']:+.2f}%（{source}）。"
                )
                if source == "估算":
                    notes.append("账户当日收益率为净盈亏推算，未计入外部资金流。")
        if closed_positions:
            closed_summary = "，".join(
                f"{item.get('name') or item['symbol']} ({item['symbol']})"
                for item in closed_positions[:5]
            )
            if len(closed_positions) > 5:
                closed_summary += f"，另有 {len(closed_positions) - 5} 只"
            notes.append(f"已人工确认当日清仓 {len(closed_positions)} 只：{closed_summary}。")
            for item in closed_positions[:5]:
                facts = []
                if item.get("daily_pnl") is not None:
                    facts.append(f"当日盈亏 {item['daily_pnl']:+.2f} 元")
                if item.get("daily_return_pct") is not None:
                    facts.append(f"当日收益率 {item['daily_return_pct']:+.2f}%")
                if facts:
                    notes.append(f"{item.get('name') or item['symbol']}：{'，'.join(facts)}。")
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
        ]
        summary = snapshot.get("account_summary")
        if summary:
            if summary.get("daily_pnl") is not None:
                lines.append(f"账户当日总盈亏：{summary['daily_pnl']:+.2f} 元")
            if summary.get("daily_return_pct") is not None:
                source = "估算" if summary.get("return_source") == "estimated" else "券商显示"
                lines.append(f"账户当日收益率：{summary['daily_return_pct']:+.2f}%（{source}）")
                if source == "估算":
                    lines.append("收益率为净盈亏推算，未计入外部资金流。")
        closed_positions = snapshot.get("closed_positions", [])
        if closed_positions:
            closed_summary = []
            for item in closed_positions[:5]:
                name = item.get("name") or item["symbol"]
                facts = []
                if item.get("daily_pnl") is not None:
                    facts.append(f"当日盈亏 {item['daily_pnl']:+.2f} 元")
                if item.get("daily_return_pct") is not None:
                    facts.append(f"当日收益率 {item['daily_return_pct']:+.2f}%")
                suffix = f"（{'，'.join(facts)}）" if facts else ""
                closed_summary.append(f"{name} ({item['symbol']}){suffix}")
            if len(closed_positions) > 5:
                closed_summary.append(f"另有 {len(closed_positions) - 5} 只")
            lines.append(
                f"已人工确认当日清仓 {len(closed_positions)} 只：" + "，".join(closed_summary)
            )
        lines.append(f"确认标的：{len(snapshot['positions'])} 只")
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
