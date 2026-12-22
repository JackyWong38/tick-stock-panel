"""虚拟账户(模拟盘)域模块 — 虚拟资金 + 真实行情价格的模拟撮合, 不接券商不做实盘。

设计文档: docs/paper-trading-plan.md。与回测互补: 回测重放历史, 模拟盘实时向前。

账务正确性原则: fills.jsonl 成交台账是唯一事实源 (append-only), 持仓/现金/净值
全部可由台账重放推导; 修复一律以追加记录表达 (除权 corp_action / 冲正), 不改历史行。

价格口径: 全程不复权 raw 价 (与真实交易一致)。费用参数与回测引擎
(app/backtest/engine.py) 同名同默认值: commission_pct 双边佣金 / stamp_tax_pct
卖出印花税 / slippage_bps 滑点。

多账户 (V2): 数据目录 data/paper/accounts/{account_id}/, 账户间完全隔离
(订单/台账/持仓/净值/自动规则均按账户存放)。所有域函数带 account_id 参数
(默认 "default", 即迁移前的单账户)。旧版 data/paper/ 单账户布局首次访问时
自动迁移到 accounts/default/, 一次性且幂等。

撮合规则:
  - 即时单: 盘中由行情轮询钩子按最新快照价成交 (evaluate_intraday);
  - next_open / close 单: 盘后管道 settle_day 按当日 raw_open / raw_close 成交;
  - T+1: 当日买入次一交易日方可卖 (lots 按 buy_date 记账, available = date < today);
  - 涨跌停: 触及涨停的买单 / 跌停的卖单默认拒单 (expired 留痕); 账户开启
    queue_limit_orders 后转「排队次日重试」(转 next_open, 计顺延, 超限过期);
  - 停牌/缺行情: 顺延, 连续顺延超过 max_postpone 日自动过期;
  - 除权: 按 ex_factor 调整持仓数量(乘 factor)与成本(除以 factor), 台账记 corp_action;
    现金分红金额不在因子数据中, 不处理。
"""
from __future__ import annotations

import json
import logging
import math
import re
import shutil
import threading
import uuid
from copy import deepcopy
from datetime import date as _date
from datetime import datetime, timedelta
from datetime import time as _time
from functools import lru_cache
from pathlib import Path

import polars as pl

from app.market_time import CN_TZ, cn_now, cn_today, in_continuous_session
from app.parquet import parquet_glob, scan_daily_parquet
from app.services.fs_utils import atomic_write_text

logger = logging.getLogger(__name__)

# 单进程内全部写操作互斥 (API 下单 / 行情钩子撮合 / 盘后结算共用一把锁)
PAPER_LOCK = threading.RLock()

# 费用默认值 — 与回测 engine.py 一致
DEFAULT_COMMISSION_PCT = 0.00025   # 双边佣金 万2.5
MIN_COMMISSION = 5.0               # 佣金最低 5 元
DEFAULT_STAMP_TAX_PCT = 0.001      # 印花税, 仅卖出
DEFAULT_SLIPPAGE_BPS = 5.0         # 滑点 (bps, 万分之5)

MAX_POSTPONE_DAYS = 3             # 顺延上限: 连续 N 个交易日无法成交自动过期
# 结算价格的打印时刻 (北京墙钟): 开盘价 09:30 / 收盘价 15:00。下单晚于该时刻的单
# 不能按当日这个价成交 (下单时价格已知), 留到下一交易日结算
_SESSION_OPEN = _time(9, 30)
_SESSION_CLOSE = _time(15, 0)
LOT_SIZE = 100                     # 一手 100 股 (股票/ETF 同)
MAX_POSITION_SYMBOLS = 50          # 持仓标的数上限 (防误操作)
DEFAULT_ACCOUNT_ID = "default"
STRATEGY_EXECUTION_SOURCE_PREFIX = "strategy-exec:"
_ACCOUNT_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,32}$")

_MIGRATION_DONE = False


# ── 路径与账户目录 ──────────────────────────────────────
def validate_account_id(account_id: str) -> str:
    """账户 ID 只允许字母/数字/下划线/短横线 (防路径穿越), 非法抛 ValueError。"""
    if not isinstance(account_id, str) or not _ACCOUNT_ID_RE.match(account_id or ""):
        raise ValueError(f"账户 ID 非法 (仅限字母数字下划线短横线, ≤32 字符): {account_id!r}")
    return account_id


def accounts_base(data_dir: Path) -> Path:
    return Path(data_dir) / "paper" / "accounts"


def _migrate_legacy(data_dir: Path) -> None:
    """旧单账户布局 data/paper/* → data/paper/accounts/default/* (一次性, 幂等)。

    仅当旧 account.json 存在且 accounts/ 尚不存在时迁移; 移动失败只留痕不阻断
    (下次访问重试), 避免迁移异常导致模拟盘整体不可用。
    """
    legacy = Path(data_dir) / "paper"
    base = accounts_base(data_dir)
    if not (legacy / "account.json").exists() or base.exists():
        return
    dest = base / DEFAULT_ACCOUNT_ID
    try:
        dest.mkdir(parents=True, exist_ok=True)
        for name in ("account.json", "orders", "fills.jsonl", "positions.json", "nav", "auto_rules"):
            src = legacy / name
            if src.exists():
                shutil.move(str(src), str(dest / name))
        logger.info("paper: 旧单账户数据已迁移到 %s", dest)
    except Exception as e:
        logger.warning("paper 旧数据迁移失败 (下次重试): %s", e)
        # 迁移半途而废时目标目录已建立, 会跳过后续重试 — 清掉半成品目录保证可重试
        try:
            if dest.exists() and not (dest / "account.json").exists():
                shutil.rmtree(dest, ignore_errors=True)
                if not any(base.iterdir()):
                    base.rmdir()
        except Exception:
            pass


def _root(data_dir: Path, account_id: str = DEFAULT_ACCOUNT_ID) -> Path:
    global _MIGRATION_DONE
    if not _MIGRATION_DONE:
        _migrate_legacy(data_dir)
        _MIGRATION_DONE = True
    d = accounts_base(data_dir) / validate_account_id(account_id)
    d.mkdir(parents=True, exist_ok=True)
    return d


def _orders_dir(data_dir: Path, account_id: str = DEFAULT_ACCOUNT_ID) -> Path:
    d = _root(data_dir, account_id) / "orders"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _nav_dir(data_dir: Path, account_id: str = DEFAULT_ACCOUNT_ID) -> Path:
    d = _root(data_dir, account_id) / "nav"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _now_iso() -> str:
    return cn_now().isoformat()


def _new_id(prefix: str) -> str:
    return f"{prefix}_{datetime.now().strftime('%Y%m%d%H%M%S')}_{uuid.uuid4().hex[:6]}"


_STRATEGY_REASON_LABELS = {
    "signal": "策略信号",
    "max_hold": "达到最大持有天数",
    "stop_loss": "触发止损",
    "take_profit": "触发止盈",
    "trailing_stop": "触发移动止损",
    "trailing_take_profit": "触发移动止盈",
}


def _legacy_trade_reason(order: dict) -> dict | None:
    """只从订单自身稳定的 source 回填可证明的旧单理由, 不读当前策略配置。"""
    source = str(order.get("source") or "")
    if source == "manual":
        return {"code": "manual_order", "label": "手动下单"}
    if source.startswith("auto:"):
        return {
            "code": "auto_trigger_unknown",
            "label": "自动跟单",
            "detail": "触发条件未记录",
            "auto_rule_id": source.removeprefix("auto:") or None,
        }
    if source.startswith(STRATEGY_EXECUTION_SOURCE_PREFIX):
        code = source.rsplit(":", 1)[-1]
        return {
            "code": f"strategy_{code}" if code == "signal" else code,
            "label": (
                f"策略{'买入' if order.get('side') == 'buy' else '卖出'}信号"
                if code == "signal"
                else _STRATEGY_REASON_LABELS.get(code, "策略执行")
            ),
        }
    return None


def trade_reason_for_order(order: dict | None) -> dict | None:
    """返回订单买卖理由; reason 字段仍只表示撤单、拒单或排队状态原因。"""
    if not order:
        return None
    reason = order.get("trade_reason")
    if isinstance(reason, dict) and isinstance(reason.get("code"), str) and isinstance(reason.get("label"), str):
        return deepcopy(reason)
    return _legacy_trade_reason(order)


def _iso_beijing(value: datetime | str | int | float | None) -> str | None:
    """将报价毫秒戳/日期时间转为带北京时区的 ISO 时间。"""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        try:
            stamp = float(value)
            if abs(stamp) > 100_000_000_000:
                stamp /= 1000
            return datetime.fromtimestamp(stamp, tz=CN_TZ).isoformat()
        except (OverflowError, OSError, ValueError):
            return None
    try:
        parsed = value if isinstance(value, datetime) else datetime.fromisoformat(str(value))
        parsed = parsed.replace(tzinfo=CN_TZ) if parsed.tzinfo is None else parsed.astimezone(CN_TZ)
        return parsed.isoformat()
    except (TypeError, ValueError):
        return None


def _parse_beijing_datetime(value: datetime | str | None) -> datetime | None:
    """Parse an ISO timestamp as Beijing wall time, treating legacy naive values as local."""
    try:
        parsed = value if isinstance(value, datetime) else datetime.fromisoformat(str(value))
        return parsed.replace(tzinfo=CN_TZ) if parsed.tzinfo is None else parsed.astimezone(CN_TZ)
    except (TypeError, ValueError):
        return None


def _leader_limit_constraints(
    side: str, ref_price: float | None, constraints: dict | None,
) -> tuple[datetime, datetime, float, float] | None:
    """Validate the immutable price/time envelope carried by a leader-limit order."""
    if side not in ("buy", "sell") or not isinstance(constraints, dict):
        return None
    created = _parse_beijing_datetime(constraints.get("leader_created_at"))
    expires = _parse_beijing_datetime(constraints.get("leader_expires_at"))
    try:
        up = float(constraints["leader_limit_up"])
        down = float(constraints["leader_limit_down"])
        reference = float(ref_price)
    except (KeyError, TypeError, ValueError, OverflowError):
        return None
    if (
        created is None or expires is None
        or not all(math.isfinite(v) and v > 0 for v in (up, down, reference))
        or down >= up
        or created.date() != expires.date()
        or expires < created
        or not math.isclose(reference, up if side == "buy" else down, rel_tol=0.0, abs_tol=1e-6)
    ):
        return None
    return created, expires, up, down


def _representative_execution(order: dict | None, fill: dict) -> tuple[str | None, str, bool]:
    """回填可由原撮合规则证明的历史开/收盘代表时刻; 即时单不猜时间。"""
    if not order:
        return None, "unknown", False
    kind = {"next_open": "open", "close": "close"}.get(order.get("order_type"))
    if kind is None:
        return None, "unknown", False
    day = str(fill.get("date") or "")
    try:
        trade_day = _date.fromisoformat(day)
    except ValueError:
        return None, "unknown", False
    clock = _time(9, 30) if kind == "open" else _time(15, 0)
    return datetime.combine(trade_day, clock, tzinfo=CN_TZ).isoformat(), kind, True


def enrich_fill(data_dir: Path, fill: dict, orders_by_id: dict[str, dict] | None = None, account_id: str = DEFAULT_ACCOUNT_ID) -> dict:
    """API/回合展示用视图, 不改 append-only 历史台账。"""
    if orders_by_id is None:
        orders_by_id = {o["id"]: o for o in load_orders(data_dir, account_id)}
    order = orders_by_id.get(str(fill.get("order_id") or ""))
    result = dict(fill)
    result.setdefault("booked_at", fill.get("ts"))
    result.setdefault("execution_date", fill.get("date"))
    execution_at = _iso_beijing(fill.get("execution_at"))
    execution_kind = fill.get("execution_time_kind")
    representative = bool(fill.get("execution_time_is_representative", False))
    if not execution_at or execution_kind not in {"intraday", "open", "close"}:
        execution_at, inferred_kind, inferred_representative = _representative_execution(order, fill)
        execution_kind = inferred_kind
        representative = inferred_representative
    result["execution_at"] = execution_at
    result["execution_time_kind"] = execution_kind or "unknown"
    result["execution_time_is_representative"] = representative
    result["trade_reason"] = deepcopy(fill.get("trade_reason")) or trade_reason_for_order(order)
    return result


def enrich_order(data_dir: Path, order: dict, fills_by_order: dict[str, dict] | None = None, account_id: str = DEFAULT_ACCOUNT_ID) -> dict:
    """订单列表视图: 用已成交台账补齐新字段, 保持历史文件原样。"""
    result = dict(order)
    result["trade_reason"] = trade_reason_for_order(order)
    fill = (fills_by_order or {}).get(str(order.get("id") or ""))
    if fill:
        detail = enrich_fill(data_dir, fill, {order["id"]: order}, account_id)
        for key in ("execution_date", "execution_at", "execution_time_kind", "execution_time_is_representative"):
            result[key] = detail[key]
    else:
        result.setdefault("execution_date", None)
        result.setdefault("execution_at", None)
        result.setdefault("execution_time_kind", "unknown")
        result.setdefault("execution_time_is_representative", False)
    return result


def _order_sort_key(order: dict) -> tuple:
    """撮合顺序: created_at 先到先得; 同刻则按 id (内含毫秒戳+随机后缀, 稳定)。"""
    return (order.get("created_at", ""), order.get("id", ""))


# ── 账户 ────────────────────────────────────────────────
def get_account(data_dir: Path, account_id: str = DEFAULT_ACCOUNT_ID) -> dict | None:
    p = _root(data_dir, account_id) / "account.json"
    if not p.exists():
        return None
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception as e:
        logger.warning("paper account load failed: %s", e)
        return None


def create_account(
    data_dir: Path,
    initial_cash: float,
    *,
    account_id: str = DEFAULT_ACCOUNT_ID,
    name: str | None = None,
    commission_pct: float = DEFAULT_COMMISSION_PCT,
    stamp_tax_pct: float = DEFAULT_STAMP_TAX_PCT,
    slippage_bps: float = DEFAULT_SLIPPAGE_BPS,
    queue_limit_orders: bool = False,
) -> dict:
    """创建账户 (同 id 已存在则原样返回, 不覆盖 — 幂等)。"""
    validate_account_id(account_id)
    with PAPER_LOCK:
        existing = get_account(data_dir, account_id)
        if existing is not None:
            return existing
        if isinstance(initial_cash, bool) or not isinstance(initial_cash, (int, float)) or initial_cash <= 0:
            raise ValueError("初始资金必须是正数")
        acc = {
            "id": account_id,
            "name": (name or "").strip() or account_id,
            "initial_cash": float(initial_cash),
            "cash": float(initial_cash),
            "commission_pct": float(commission_pct),
            "stamp_tax_pct": float(stamp_tax_pct),
            "slippage_bps": float(slippage_bps),
            "queue_limit_orders": bool(queue_limit_orders),
            "status": "active",  # active / frozen
            "created_at": _now_iso(),
        }
        atomic_write_text(_root(data_dir, account_id) / "account.json", json.dumps(acc, ensure_ascii=False, indent=2))
        return acc


def save_account(data_dir: Path, acc: dict, account_id: str = DEFAULT_ACCOUNT_ID) -> None:
    atomic_write_text(
        _root(data_dir, account_id) / "account.json",
        json.dumps(acc, ensure_ascii=False, indent=2),
    )


def list_account_ids(data_dir: Path) -> list[str]:
    """全部账户 id (按创建时间; 供钩子/结算遍历)。"""
    base = accounts_base(data_dir)
    if not base.exists():
        return []
    out: list[tuple[str, str]] = []
    for p in base.glob("*/account.json"):
        try:
            acc = json.loads(p.read_text(encoding="utf-8"))
            out.append((acc.get("created_at", ""), acc.get("id", p.parent.name)))
        except Exception:
            continue
    return [aid for _, aid in sorted(out)]


def list_accounts(data_dir: Path) -> list[dict]:
    """账户列表 (带最新净值摘要, 供切换器展示)。"""
    out: list[dict] = []
    for aid in list_account_ids(data_dir):
        acc = get_account(data_dir, aid)
        if acc is None:
            continue
        nav = load_nav(data_dir, aid)
        out.append({
            "id": acc["id"],
            "name": acc.get("name", acc["id"]),
            "status": acc.get("status", "active"),
            "initial_cash": acc.get("initial_cash"),
            "cash": acc.get("cash"),
            "latest_nav": nav[-1]["nav"] if nav else acc.get("cash"),
            "created_at": acc.get("created_at"),
        })
    return out


def update_settings(data_dir: Path, account_id: str = DEFAULT_ACCOUNT_ID, **fields) -> dict:
    """更新账户设置 (涨跌停排队 / 费用三参数); 未知字段忽略。返回更新后账户。

    费用只影响之后的新成交 (与回测费用模型同口径), 已有台账不重算。
    """
    with PAPER_LOCK:
        acc = get_account(data_dir, account_id)
        if acc is None:
            raise ValueError("尚未创建模拟账户")
        if "queue_limit_orders" in fields and fields["queue_limit_orders"] is not None:
            acc["queue_limit_orders"] = bool(fields["queue_limit_orders"])
        for key, lo, hi in (
            ("commission_pct", 0.0, 0.01),    # 佣金率 ≤1% (100‱)
            ("stamp_tax_pct", 0.0, 0.05),     # 印花税 ≤5% (仅卖出)
            ("slippage_bps", 0.0, 200.0),     # 滑点 ≤200bps
        ):
            v = fields.get(key)
            if v is None:
                continue
            v = float(v)
            if not (lo <= v <= hi):
                raise ValueError(f"{key} 超出合理范围 ({lo}~{hi})")
            acc[key] = v
        save_account(data_dir, acc, account_id)
        return acc


def delete_account(data_dir: Path, account_id: str = DEFAULT_ACCOUNT_ID, *, force: bool = False) -> tuple[dict | None, str | None]:
    """删除账户及其全部数据 (台账/持仓/净值/规则, 不可恢复)。

    fail-closed: 账户仍有持仓标的或待成交订单时拒绝删除, 调用方显式 force=True
    才强删。目录删除限定在 accounts/{account_id} (id 校验只允许字母数字下划线
    短横线, 无路径穿越面)。返回 (统计, None) 或 (None, 拒绝原因)。
    """
    with PAPER_LOCK:
        acc = get_account(data_dir, account_id)
        if acc is None:
            return None, "账户不存在"
        positions = load_positions(data_dir, account_id)
        holdings = sum(1 for p in positions.values() if p["qty"] > 0)
        pending = sum(1 for o in load_orders(data_dir, account_id) if o["status"] == "pending")
        if (holdings or pending) and not force:
            detail = " 与 ".join(
                s for s in (
                    f"{holdings} 个持仓标的" if holdings else "",
                    f"{pending} 张待成交订单" if pending else "",
                ) if s
            )
            return None, f"账户仍有 {detail}, 确认删除需 force=true"
        root = accounts_base(data_dir) / validate_account_id(account_id)
        if root.exists():
            shutil.rmtree(root)
        return {"holdings": holdings, "pending_orders": pending}, None


# ── 费用 (纯函数) ───────────────────────────────────────
def apply_slippage(price: float, side: str, slippage_bps: float) -> float:
    """买入向上滑、卖出向下滑 (对成交价不利方向)。"""
    adj = price * (1 + slippage_bps / 10000.0) if side == "buy" else price * (1 - slippage_bps / 10000.0)
    return round(max(adj, 0.01), 4)


def buy_fee(qty: int, price: float, commission_pct: float) -> float:
    return round(max(qty * price * commission_pct, MIN_COMMISSION), 2)


def sell_fee(qty: int, price: float, commission_pct: float, stamp_tax_pct: float) -> float:
    return round(max(qty * price * commission_pct, MIN_COMMISSION) + qty * price * stamp_tax_pct, 2)


# ── 涨跌停 (纯函数, 金融口径须测试) ─────────────────────
def limit_pct(symbol: str, asset_type: str) -> float:
    """涨跌停幅度。V1 简化: ST 未识别 (无名称数据), 基金统一 10%。

    股票: 创业板 300/301/302 与科创板 688/689 → 20%; 北交所 43/83/87/92 开头 → 30%; 其余 10%。
    """
    if asset_type == "etf":
        return 0.10
    code = symbol.split(".")[0]
    if code.startswith(("300", "301", "302", "688", "689")):
        return 0.20
    if code.startswith(("43", "83", "87", "92")):
        return 0.30
    return 0.10


def limit_prices(prev_close: float, symbol: str, asset_type: str) -> tuple[float, float]:
    """(涨停价, 跌停价)。股票 2 位小数, 基金 3 位小数。"""
    pct = limit_pct(symbol, asset_type)
    digits = 3 if asset_type == "etf" else 2
    return round(prev_close * (1 + pct), digits), round(prev_close * (1 - pct), digits)


# ── 数量 (纯函数) ───────────────────────────────────────
def normalize_qty(qty: int) -> int:
    """下取整到百股整数倍。"""
    return int(qty // LOT_SIZE) * LOT_SIZE


def qty_from_amount(amount: float, ref_price: float) -> int:
    """按金额估算数量: 金额 / 参考价 向下取整到百股 (未计费用, 手续费从现金扣)。"""
    if ref_price <= 0:
        return 0
    return normalize_qty(int(amount / ref_price))


# ── 订单 ────────────────────────────────────────────────
def load_orders(data_dir: Path, account_id: str = DEFAULT_ACCOUNT_ID) -> list[dict]:
    out: list[dict] = []
    for f in sorted(_orders_dir(data_dir, account_id).glob("order_*.json")):
        try:
            out.append(json.loads(f.read_text(encoding="utf-8")))
        except Exception as e:
            logger.warning("paper order load failed %s: %s", f.name, e)
    return out


def save_order(data_dir: Path, order: dict, account_id: str = DEFAULT_ACCOUNT_ID) -> None:
    p = _orders_dir(data_dir, account_id) / f"{order['id']}.json"
    atomic_write_text(p, json.dumps(order, ensure_ascii=False, indent=2))


def get_order(data_dir: Path, order_id: str, account_id: str = DEFAULT_ACCOUNT_ID) -> dict | None:
    p = _orders_dir(data_dir, account_id) / f"{order_id}.json"
    if not p.exists():
        return None
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return None


def _valid_wj_order_window(side: str, order_type: str, source: str, constraints) -> bool:
    if not isinstance(constraints, dict):
        return True
    keys = [key for key in ("wj_next_open_date", "wj_close_date", "wj_market_session") if key in constraints]
    if not keys:
        return True
    if len(keys) != 1 or not source.startswith(STRATEGY_EXECUTION_SOURCE_PREFIX):
        return False
    now = cn_now()
    try:
        if _date.fromisoformat(constraints[keys[0]]) != now.date():
            return False
        if keys[0] == "wj_next_open_date":
            signal = _date.fromisoformat(constraints["wj_signal_date"])
            return (side == "buy" and order_type == "next_open" and next_trading_session(signal) == now.date()
                    and _time(9, 25) <= now.time() < _SESSION_OPEN)
        if keys[0] == "wj_close_date":
            return side == "sell" and order_type == "close" and _time(14, 55) <= now.time() < _SESSION_CLOSE
        expires = datetime.fromisoformat(constraints["wj_expires_at"])
        return (order_type == "market" and in_continuous_session(now) and expires.tzinfo is not None
                and now < expires <= now + timedelta(minutes=1))
    except (KeyError, TypeError, ValueError, OverflowError):
        return False


def create_order(
    data_dir: Path,
    symbol: str,
    side: str,
    *,
    account_id: str = DEFAULT_ACCOUNT_ID,
    qty: int | None = None,
    amount: float | None = None,
    order_type: str = "market",
    asset_type: str | None = None,
    ref_price: float | None = None,
    source: str = "manual",
    trade_reason: dict | None = None,
    execution_constraints: dict | None = None,
) -> tuple[dict | None, str | None]:
    """创建订单并校验。qty 与 amount 二选一 (amount 按参考价折算百股)。

    order_type: market(即时, 盘中钩子撮合) / next_open / close / leader_limit(打板专用显式撮合)。
    ETF 即时单自动转 next_open (盘中钩子只喂股票快照)。
    返回 (order, None) 或 (None, 错误信息)。
    """
    with PAPER_LOCK:
        acc = get_account(data_dir, account_id)
        if acc is None:
            raise ValueError("尚未创建模拟账户")
        if acc.get("status") != "active":
            return None, "账户已冻结, 拒绝新订单"
        if side not in ("buy", "sell"):
            return None, f"side 非法: {side!r}"
        if order_type == "leader_limit" and not str(source).startswith(STRATEGY_EXECUTION_SOURCE_PREFIX):
            return None, "leader_limit 仅允许策略执行服务创建"
        if order_type not in ("market", "next_open", "close", "leader_limit"):
            return None, f"order_type 非法: {order_type!r}"
        if not _valid_wj_order_window(side, order_type, str(source), execution_constraints):
            return None, "乌江望月委托缺少有效策略来源或已错过指定成交时段"
        if order_type == "leader_limit" and _leader_limit_constraints(side, ref_price, execution_constraints) is None:
            return None, "打板限价单缺少有效的限价与当日有效时间约束"
        symbol = (symbol or "").strip()
        if not symbol:
            return None, "symbol 不能为空"
        if asset_type is None:
            asset_type = "etf" if symbol.endswith((".SH", ".SZ")) and symbol.split(".")[0].startswith(("51", "56", "58", "15")) else "stock"
        if order_type == "leader_limit" and asset_type != "stock":
            return None, "leader_limit 仅支持股票"

        # ETF 即时单 → 次日开盘 (盘中钩子只喂股票快照)
        if order_type == "market" and asset_type == "etf":
            order_type = "next_open"

        if qty is None and amount is None:
            return None, "qty 与 amount 必须提供一个"
        if qty is None:
            if ref_price is None or ref_price <= 0:
                return None, "amount 模式需要参考价 ref_price"
            qty = qty_from_amount(float(amount), ref_price)
            if qty <= 0:
                return None, f"金额不足以买一手 (参考价 {ref_price})"
        qty = int(qty)
        if qty <= 0 or qty % LOT_SIZE != 0:
            return None, f"数量必须是 {LOT_SIZE} 的整数倍"

        acc_cash = float(acc["cash"])
        if side == "buy":
            # 买入资金预检 (按参考价上界估算, 撮合时二次校验)
            est_price = float(ref_price) if ref_price else 0.0
            slippage = 0.0 if order_type == "leader_limit" else acc["slippage_bps"] / 10000
            if est_price > 0 and qty * est_price * (1 + slippage) + buy_fee(qty, est_price, acc["commission_pct"]) > acc_cash:
                return None, f"可用资金不足 (需约 {qty * est_price:.0f}, 可用 {acc_cash:.0f})"
        else:
            held = sell_capacity(data_dir, symbol, account_id)
            if held is None:
                return None, f"无 {symbol} 持仓, 不能卖出"
            available, pending_sell = held
            if qty > available:
                return None, f"可卖数量不足 (T+1): 可卖 {available}, 请求数量 {qty}"
            if pending_sell + qty > available:
                return None, (
                    f"可卖数量不足 (T+1): 可卖 {available}, "
                    f"已有待成交卖出 {pending_sell}, 请求数量 {qty}"
                )

        # 持仓标的数上限 (仅新开仓的买入; 加仓已有持仓不受限)
        positions = load_positions(data_dir, account_id)
        if (
            side == "buy"
            and symbol not in positions
            and len([p for p in positions.values() if p["qty"] > 0]) >= MAX_POSITION_SYMBOLS
        ):
            return None, f"持仓标的数已达上限 {MAX_POSITION_SYMBOLS}, 不能再开新仓"

        order = {
            "id": _new_id("order"),
            "symbol": symbol,
            "asset_type": asset_type,
            "side": side,
            "qty": qty,
            "order_type": order_type,
            "status": "pending",   # pending / filled / cancelled / expired
            "ref_price": float(ref_price) if ref_price else None,
            "postponed": 0,        # 顺延交易日计数 (停牌顺延 / 涨跌停排队共用)
            "source": source,      # manual / auto:{rule_id}
            "created_at": _now_iso(),
            "filled_at": None,
            "fill_price": None,
            "fees": None,
            "reason": None,
            "trade_reason": deepcopy(trade_reason) if trade_reason is not None else {
                "code": "manual_order", "label": "手动下单",
            } if source == "manual" else None,
            "execution_date": None,
            "execution_at": None,
            "execution_time_kind": "unknown",
            "execution_time_is_representative": False,
        }
        if execution_constraints is not None:
            order["execution_constraints"] = deepcopy(execution_constraints)
        save_order(data_dir, order, account_id)
        return order, None


def cancel_order(data_dir: Path, order_id: str, account_id: str = DEFAULT_ACCOUNT_ID) -> tuple[dict | None, str | None]:
    """撤销 pending 订单; 已成交/已过期不可撤。"""
    with PAPER_LOCK:
        order = get_order(data_dir, order_id, account_id)
        if order is None:
            return None, f"订单不存在: {order_id}"
        if order["status"] != "pending":
            return None, f"订单状态为 {order['status']}, 不可撤销"
        order["status"] = "cancelled"
        order["reason"] = "manual cancel"
        save_order(data_dir, order, account_id)
        return order, None


# ── 成交台账与持仓 ──────────────────────────────────────
def _fills_path(data_dir: Path, account_id: str = DEFAULT_ACCOUNT_ID) -> Path:
    return _root(data_dir, account_id) / "fills.jsonl"


def load_fills(data_dir: Path, account_id: str = DEFAULT_ACCOUNT_ID) -> list[dict]:
    p = _fills_path(data_dir, account_id)
    if not p.exists():
        return []
    out: list[dict] = []
    for line in p.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            out.append(json.loads(line))
        except Exception as e:
            logger.warning("paper fill line skipped: %s", e)
    return out


def load_positions(data_dir: Path, account_id: str = DEFAULT_ACCOUNT_ID) -> dict[str, dict]:
    """读物化持仓 (无文件时从台账重建)。"""
    p = _root(data_dir, account_id) / "positions.json"
    if p.exists():
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            return data.get("positions", {})
        except Exception as e:
            logger.warning("paper positions load failed, rebuilding: %s", e)
    return replay_positions(data_dir, account_id=account_id)[0]


def replay_positions(
    data_dir: Path,
    fills: list[dict] | None = None,
    account_id: str = DEFAULT_ACCOUNT_ID,
) -> tuple[dict[str, dict], float]:
    """由台账重放推导 (持仓, 现金)。纯函数 — 重建与校验的唯一权威实现。

    持仓结构: {symbol: {asset_type, qty, avg_cost, available_qty,
                        lots: [{date: 'YYYY-MM-DD', qty}]}}
    corp_action 行: 数量乘 factor、成本除以 factor、日期归属保持原 buy_date。
    """
    acc = get_account(data_dir, account_id)
    cash = float(acc["initial_cash"]) if acc else 0.0
    positions: dict[str, dict] = {}
    for f in fills if fills is not None else load_fills(data_dir, account_id):
        kind = f.get("kind", "fill")
        symbol = f["symbol"]
        if kind == "corp_action":
            pos = positions.get(symbol)
            if pos is None:
                continue
            factor = float(f["factor"])
            for lot in pos["lots"]:
                lot["qty"] = round(lot["qty"] * factor, 6)
            pos["qty"] = round(pos["qty"] * factor, 6)
            pos["avg_cost"] = round(pos["avg_cost"] / factor, 6) if factor else 0.0
            for lot in pos["lots"]:
                if lot.get("unit_cost") is not None:
                    lot["unit_cost"] = round(lot["unit_cost"] / factor, 6) if factor else 0.0
            pos["available_qty"] = round(sum(lot["qty"] for lot in pos["lots"]), 6)
            continue
        side, qty, price, fee = f["side"], int(f["qty"]), float(f["price"]), float(f.get("fee", 0))
        if side == "buy":
            cash -= qty * price + fee
            pos = positions.setdefault(symbol, {
                "asset_type": f.get("asset_type", "stock"),
                "qty": 0, "avg_cost": 0.0, "available_qty": 0, "lots": [],
            })
            total_cost = pos["avg_cost"] * pos["qty"] + qty * price + fee
            pos["qty"] += qty
            pos["avg_cost"] = round(total_cost / pos["qty"], 6) if pos["qty"] else 0.0
            pos["lots"].append({
                "date": f.get("date", ""), "qty": qty,
                # 当日持仓盈亏需要按本次成交成本核算，不能使用跨批次混合均价。
                "unit_cost": round(price + fee / qty, 6) if qty else 0.0,
            })
        else:
            cash += qty * price - fee
            pos = positions.get(symbol)
            if pos is None:
                logger.warning("replay: sell without position %s (台账异常)", symbol)
                pos = positions.setdefault(symbol, {
                    "asset_type": f.get("asset_type", "stock"),
                    "qty": 0, "avg_cost": 0.0, "available_qty": 0, "lots": [],
                })
            remain = qty
            # FIFO 消耗批次; 台账正常时不会透支, 防御性 clamp
            for lot in pos["lots"]:
                if remain <= 0:
                    break
                take = min(lot["qty"], remain)
                lot["qty"] -= take
                remain -= take
            pos["lots"] = [lot for lot in pos["lots"] if lot["qty"] > 1e-9]
            pos["qty"] = max(0, pos["qty"] - qty)
            if pos["qty"] == 0:
                pos["avg_cost"] = 0.0
        pos["available_qty"] = _available_of(pos)
    return positions, round(cash, 2)


def sell_capacity(
    data_dir: Path, symbol: str, account_id: str = DEFAULT_ACCOUNT_ID,
) -> tuple[int, int] | None:
    """(T+1 可卖数量, 同 symbol 已挂 pending 卖出合计); 无持仓返回 None。

    可卖数量按当前交易日现算 (与 _fill_order / overview 同口径): 物化文件里的
    available_qty 是上次重建时的 T+1 口径, 跨日后不会更新, 次日仍会是 0。
    pending 卖出单占用可卖额度, 否则多张单各自通过校验、成交时逐张扣减会超额。
    """
    pos = load_positions(data_dir, account_id).get(symbol)
    if pos is None or pos["qty"] <= 0:
        return None
    available = _available_of(pos, cn_today().isoformat())
    pending_sell = sum(
        int(o["qty"]) for o in load_orders(data_dir, account_id)
        if o["status"] == "pending" and o["side"] == "sell" and o["symbol"] == symbol
    )
    return available, pending_sell


def _available_of(pos: dict, today: str | None = None) -> int:
    """T+1 可卖数量: buy_date < today 的批次之和。today 为空则全部可卖 (重建口径)。"""
    if today is None:
        return int(sum(lot["qty"] for lot in pos["lots"]))
    return int(sum(lot["qty"] for lot in pos["lots"] if lot["date"] < today))


def _append_fill(data_dir: Path, fill: dict, account_id: str = DEFAULT_ACCOUNT_ID) -> None:
    p = _fills_path(data_dir, account_id)
    with PAPER_LOCK, p.open("a", encoding="utf-8") as f:
        f.write(json.dumps(fill, ensure_ascii=False) + "\n")


def _materialize(data_dir: Path, account_id: str = DEFAULT_ACCOUNT_ID) -> None:
    """由台账重建 positions.json (每次成交后调用, 保持物化缓存与台账一致)。"""
    positions, _cash = replay_positions(data_dir, account_id=account_id)
    acc = get_account(data_dir, account_id)
    if acc is not None:
        today = cn_today().isoformat()
        for pos in positions.values():
            pos["available_qty"] = _available_of(pos, today)
    atomic_write_text(
        _root(data_dir, account_id) / "positions.json",
        json.dumps({"updated_at": _now_iso(), "positions": positions}, ensure_ascii=False, indent=2),
    )


def rebuild_positions(data_dir: Path, account_id: str = DEFAULT_ACCOUNT_ID) -> dict[str, dict]:
    """修复兜底: 强制由台账重建物化持仓。"""
    with PAPER_LOCK:
        positions, cash = replay_positions(data_dir, account_id=account_id)
        acc = get_account(data_dir, account_id)
        if acc is not None:
            acc["cash"] = cash
            save_account(data_dir, acc, account_id)
        today = cn_today().isoformat()
        for pos in positions.values():
            pos["available_qty"] = _available_of(pos, today)
        atomic_write_text(
            _root(data_dir, account_id) / "positions.json",
            json.dumps({"updated_at": _now_iso(), "positions": positions}, ensure_ascii=False, indent=2),
        )
        return positions


# ── 撮合 ────────────────────────────────────────────────
def _fill_order(
    data_dir: Path,
    order: dict,
    raw_price: float,
    day: str,
    account_id: str = DEFAULT_ACCOUNT_ID,
    *,
    execution_at: str | None = None,
    execution_time_kind: str = "unknown",
    execution_time_is_representative: bool = False,
    apply_execution_slippage: bool = True,
    enforce_daily_price_limits: bool = True,
    execution_evidence: dict | None = None,
) -> dict | None:
    """按指定 raw 价成交一笔订单 (费用/滑点/资金与持仓校验), 返回 fill 或 None。

    调用方持锁。涨跌停按账户 queue_limit_orders 开关: 关 → expired 留痕;
    开 → 转 next_open 排队次日重试 (计顺延, 超限过期)。资金/可卖不足直接过期。
    """
    acc = get_account(data_dir, account_id)
    symbol, side, qty = order["symbol"], order["side"], int(order["qty"])
    asset_type = order.get("asset_type", "stock")
    price = (
        apply_slippage(raw_price, side, float(acc["slippage_bps"]))
        if apply_execution_slippage else float(raw_price)
    )

    # 涨跌停检查 (基于上一交易日 raw close; 无上日收盘则跳过检查 — 新股/数据缺失)
    if enforce_daily_price_limits:
        prev = _prev_close(data_dir, symbol, asset_type, day)
        if prev is not None:
            up, down = limit_prices(prev, symbol, asset_type)
            if side == "buy" and price >= up:
                _queue_or_expire(data_dir, order, acc, f"触及涨停 {up} 买不进 (模拟)", account_id)
                return None
            if side == "sell" and price <= down:
                _queue_or_expire(data_dir, order, acc, f"触及跌停 {down} 卖不出 (模拟)", account_id)
                return None

    fee = buy_fee(qty, price, acc["commission_pct"]) if side == "buy" else sell_fee(qty, price, acc["commission_pct"], acc["stamp_tax_pct"])
    gross = qty * price
    if side == "buy":
        if gross + fee > float(acc["cash"]) + 1e-6:
            _expire(data_dir, order, f"资金不足 (需 {gross + fee:.2f}, 可用 {acc['cash']:.2f})", account_id)
            return None
        # 资金占用兜底: 只计入 created_at 早于本单的其他 pending 买入 (先到先得,
        # 早单优先成交, 晚单不占早单的额度) — 防止多张 pending 买入各自通过预检、
        # 成交时逐张扣现金而穿透。
        earlier_cash = sum(
            int(o["qty"]) * float(o["ref_price"] or 0)
            for o in load_orders(data_dir, account_id)
            if o["status"] == "pending" and o["side"] == "buy"
            and o["id"] != order["id"]
            and _order_sort_key(o) < _order_sort_key(order)
        )
        if earlier_cash and gross + fee + earlier_cash > float(acc["cash"]) + 1e-6:
            _expire(data_dir, order, f"资金被更早的待成交买入单占用 (约 {earlier_cash:.0f}, 可用 {acc['cash']:.0f})", account_id)
            return None
    if side == "sell":
        pos = load_positions(data_dir, account_id).get(symbol)
        avail = _available_of(pos, day) if pos else 0
        if pos is None or pos["qty"] < qty or avail < qty:
            _expire(data_dir, order, f"可卖数量不足 (T+1): 可卖 {avail}", account_id)
            return None
        # 超卖防护 (撮合侧兜底): 只计入 created_at 早于本单的其他 pending 卖出 —
        # 先到先得, 早单优先成交; 剩余额度不足则本单拒 (而非成交出负持仓)。
        pending_sell = sum(
            int(o["qty"]) for o in load_orders(data_dir, account_id)
            if o["status"] == "pending" and o["side"] == "sell" and o["symbol"] == symbol
            and o["id"] != order["id"]
            and _order_sort_key(o) < _order_sort_key(order)
        )
        if pending_sell + qty > avail:
            _expire(data_dir, order, f"可卖数量被更早的待成交卖出单占用: 可卖 {avail}, 先到 {pending_sell}", account_id)
            return None

    booked_at = _now_iso()
    fill = {
        "seq": int(datetime.now().timestamp() * 1000),
        "ts": booked_at,
        "date": day,
        "order_id": order["id"],
        "symbol": symbol,
        "asset_type": asset_type,
        "side": side,
        "qty": qty,
        "price": price,
        "fee": fee,
        "kind": "fill",
        "execution_date": day,
        "execution_at": (_iso_beijing(execution_at) or booked_at) if execution_time_kind == "intraday" else _iso_beijing(execution_at),
        "execution_time_kind": execution_time_kind,
        "execution_time_is_representative": bool(execution_time_is_representative),
        "trade_reason": trade_reason_for_order(order),
    }
    if execution_evidence is not None:
        fill["leader_fill_evidence"] = deepcopy(execution_evidence)
    _append_fill(data_dir, fill, account_id)

    order["status"] = "filled"
    order["filled_at"] = fill["ts"]
    order["fill_price"] = price
    order["fees"] = fee
    order["execution_date"] = day
    order["execution_at"] = fill["execution_at"]
    order["execution_time_kind"] = execution_time_kind
    order["execution_time_is_representative"] = bool(execution_time_is_representative)
    if execution_evidence is not None:
        order["leader_fill_evidence"] = deepcopy(execution_evidence)
    save_order(data_dir, order, account_id)

    # 现金按台账重放结果定版 (重放是权威, 避免双写不一致)
    _cash = replay_positions(data_dir, account_id=account_id)[1]
    acc["cash"] = _cash
    save_account(data_dir, acc, account_id)
    _materialize(data_dir, account_id)

    # 成交落告警记录 (监控中心触发历史可见; source=paper 走前端通用渲染)
    try:
        label = "模拟盘" if account_id == DEFAULT_ACCOUNT_ID else f"模拟盘[{acc.get('name') or account_id}]"
        from app.services import alert_store
        alert_store.append_many(data_dir, [{
            "ts": int(datetime.now().timestamp() * 1000),
            "source": "paper",
            "type": "paper_fill",
            "rule_id": None,
            "rule_name": "",
            "strategy_id": None,
            "symbol": symbol,
            "name": "",
            "message": f"{label}{'买入' if side == 'buy' else '卖出'} {symbol} {qty}股 @ {price:.3f} (费 {fee:.2f})",
            "price": price,
            "change_pct": 0,
            "signals": [],
            "severity": "info",
            "conditions": [],
            "logic": "and",
        }])
    except Exception as e:
        logger.warning("paper 成交告警落盘失败 (不影响账务): %s", e)

    try:
        from app.services import paper_feishu

        paper_feishu.enqueue_fill(account_id, acc, fill)
    except Exception:  # noqa: BLE001 - optional delivery must not interrupt a booked fill
        logger.warning("模拟盘飞书推送入队失败（不影响账务），账户 %s，订单 %s", account_id, order["id"])

    logger.info("paper filled: %s %s %d x %.3f fee %.2f", side, symbol, qty, price, fee)
    return fill


def _expire(data_dir: Path, order: dict, reason: str, account_id: str = DEFAULT_ACCOUNT_ID) -> None:
    """拒单置 expired 并立即落盘 (撮合拒绝必须留痕, 不允许静默丢弃)。"""
    order["status"] = "expired"
    order["reason"] = reason
    save_order(data_dir, order, account_id)


def _queue_or_expire(data_dir: Path, order: dict, acc: dict, reason: str, account_id: str = DEFAULT_ACCOUNT_ID) -> None:
    """涨跌停拒单处理: 排队开启 → 转 next_open 次日重试 (计顺延, 超限过期); 关 → 过期。"""
    constraints = order.get("execution_constraints")
    if isinstance(constraints, dict) and any(
        constraints.get(key) is not None for key in ("wj_next_open_date", "wj_close_date", "wj_market_session")
    ):
        _expire(data_dir, order, f"{reason}; 乌江望月执行委托仅限指定交易时段", account_id)
        return
    if isinstance(constraints, dict) and constraints.get("paper_open_gap_bounds") is not None:
        _expire(data_dir, order, f"{reason}; 收盘确认买单只允许首个次日开盘, 不排队重试", account_id)
        return
    postponed = int(order.get("postponed", 0))
    if acc.get("queue_limit_orders"):
        if postponed < MAX_POSTPONE_DAYS:
            order["order_type"] = "next_open"
            order["postponed"] = postponed + 1
            order["reason"] = f"{reason}; 排队次日重试 ({postponed + 1}/{MAX_POSTPONE_DAYS})"
            # 排队时刻: 盘中排队的单不能按当日 (排队之前已打印的) 开盘价成交
            order["queued_at"] = _now_iso()
            save_order(data_dir, order, account_id)
            return
        reason = f"{reason}; 排队 {MAX_POSTPONE_DAYS} 日未成交, 过期"
    _expire(data_dir, order, reason, account_id)


def day_fill_events(data_dir: Path, day: str, account_id: str = DEFAULT_ACCOUNT_ID) -> list[dict]:
    """指定交易日的全部成交 → 推送事件。

    盘后结算路径 (daily_pipeline paper_settle) 用它把结算成交留痕到告警中心;
    盘中即时成交走 evaluate_intraday 返回值, 不经过本函数。
    """
    return [
        _fill_event(f, account_id)
        for f in load_fills(data_dir, account_id)
        if f.get("date") == day and f.get("kind") == "fill"
    ]


def _fill_event(fill: dict, account_id: str) -> dict:
    """成交台账行 → 推送事件。字段对齐监控告警 (AlertEvent), 供 SSE toast /
    语音播报 / 系统通知 / alert_store 留痕 / Webhook 复用, 前端无需新管道。
    ts 用 fill.seq (毫秒), 与 alert_store 的 ts 口径一致; 文案用中文可读措辞。
    """
    side_label = "买入" if fill["side"] == "buy" else "卖出"
    return {
        "source": "paper",
        "type": "fill",
        "severity": "info",
        "ts": int(fill["seq"]),
        "symbol": fill["symbol"],
        "side": fill["side"],
        "qty": fill["qty"],
        "price": fill["price"],
        "account_id": account_id,
        "message": f"模拟盘{side_label}成交 {fill['qty']}股 @ {fill['price']:.2f}",
    }


def evaluate_intraday(
    data_dir: Path,
    snapshot: dict[str, float],
    account_id: str = DEFAULT_ACCOUNT_ID,
    *,
    fresh_strategy_snapshot: dict[str, float] | None = None,
) -> list[dict]:
    """盘中钩子: 用最新快照价撮合 pending 即时单。返回本次成交事件列表。

    snapshot: {symbol: raw 最新价} (来自 enriched raw_close)。仅处理 market 单;
    调用方 (quote_service) 已保证交易时段。ETF 不在快照内自然顺延。
    盘中执行时间记录实际撮合墙钟, 不用可能早于委托创建时刻的行情快照时间代替。
    事件由调用方广播 (SSE/语音/系统通知等)，飞书订阅由新成交入账时独立提交。
    """
    events: list[dict] = []
    with PAPER_LOCK:
        today = cn_today().isoformat()
        pending_orders = sorted(
            (o for o in load_orders(data_dir, account_id) if o["status"] == "pending" and o["order_type"] == "market"),
            key=_order_sort_key,
        )
        for order in pending_orders:
            constraints = order.get("execution_constraints")
            if isinstance(constraints, dict) and constraints.get("wj_market_session") is not None:
                try:
                    expires = datetime.fromisoformat(constraints["wj_expires_at"])
                    if expires.tzinfo is None or expires.astimezone(CN_TZ) <= cn_now() or constraints["wj_market_session"] != today:
                        raise ValueError
                except (KeyError, ValueError, TypeError):
                    _expire(data_dir, order, "WJ 盘中委托已超出有效窗口", account_id)
                    continue
            prices = snapshot
            if fresh_strategy_snapshot is not None and str(order.get("source", "")).startswith(STRATEGY_EXECUTION_SOURCE_PREFIX):
                prices = fresh_strategy_snapshot
            price = prices.get(order["symbol"])
            if price is None or price <= 0:
                continue  # 无快照顺延
            fill = _fill_order(
                data_dir,
                order,
                float(price),
                today,
                account_id,
                execution_time_kind="intraday",
            )
            if fill is not None:
                events.append(_fill_event(fill, account_id))
    return events


def match_leader_limit(
    data_dir: Path,
    order_id: str,
    price: float,
    now: datetime,
    account_id: str = DEFAULT_ACCOUNT_ID,
    *,
    evidence: dict | None = None,
) -> dict | None:
    """Explicitly fill one same-day leader-limit order at a verified visible-book price.

    The service must validate the live order book and available position before calling.
    This function rechecks the stored time/price envelope and all normal paper-account
    constraints. ``evidence`` is copied into the append-only fill row for audit.
    Repeated calls after a partially completed write repair the materialized account from
    the existing fill instead of appending a second fill for the order.
    """
    with PAPER_LOCK:
        order = get_order(data_dir, order_id, account_id)
        if order is None:
            raise ValueError(f"订单不存在: {order_id}")
        if order.get("order_type") != "leader_limit":
            raise ValueError("显式打板撮合只接受 leader_limit 订单")
        previous_fills = [
            f for f in load_fills(data_dir, account_id)
            if f.get("kind", "fill") == "fill" and f.get("order_id") == order_id
        ]
        if len(previous_fills) > 1:
            raise ValueError("订单已有多笔成交台账，拒绝再次撮合")
        if previous_fills:
            fill = previous_fills[0]
            if (
                fill.get("symbol") != order.get("symbol")
                or fill.get("side") != order.get("side")
                or int(fill.get("qty", -1)) != int(order.get("qty", -2))
            ):
                raise ValueError("已有成交台账与订单内容不一致，拒绝自动修复")
            order.update({
                "status": "filled",
                "filled_at": fill.get("ts"),
                "fill_price": fill.get("price"),
                "fees": fill.get("fee"),
                "execution_date": fill.get("date"),
                "execution_at": fill.get("execution_at"),
                "execution_time_kind": fill.get("execution_time_kind", "intraday"),
                "execution_time_is_representative": bool(fill.get("execution_time_is_representative")),
            })
            if isinstance(fill.get("leader_fill_evidence"), dict):
                order["leader_fill_evidence"] = deepcopy(fill["leader_fill_evidence"])
            save_order(data_dir, order, account_id)
            rebuild_positions(data_dir, account_id)
            return fill

        if order.get("status") != "pending":
            raise ValueError(f"订单状态为 {order.get('status')}, 不可撮合")
        acc = get_account(data_dir, account_id)
        if acc is None:
            raise ValueError("模拟账户不存在")
        if acc.get("status") != "active":
            raise ValueError("账户已冻结，拒绝撮合")

        limits = _leader_limit_constraints(
            order.get("side"), order.get("ref_price"), order.get("execution_constraints"),
        )
        if limits is None:
            raise ValueError("打板限价订单的时间或价格约束无效")
        created, expires, limit_up, limit_down = limits
        order_created = _parse_beijing_datetime(order.get("created_at"))
        current = _parse_beijing_datetime(now)
        if order_created is None or current is None:
            raise ValueError("订单或撮合时刻缺少有效的北京时区时间")
        if order_created.date() != created.date() or current.date() != created.date():
            raise ValueError("打板限价订单仅可在创建日撮合")
        if current < created or current > expires:
            raise ValueError("打板限价订单尚未生效或已过期")
        if not in_continuous_session(current):
            raise ValueError("打板限价订单仅可在连续竞价时段撮合")
        if isinstance(price, bool):
            raise ValueError("盘口成交价无效")
        try:
            execution_price = float(price)
        except (TypeError, ValueError, OverflowError):
            raise ValueError("盘口成交价无效") from None
        if not math.isfinite(execution_price) or execution_price <= 0:
            raise ValueError("盘口成交价必须为正数")
        reference = float(order["ref_price"])
        if order["side"] == "buy" and execution_price > reference:
            raise ValueError("买入盘口成交价高于涨停限价")
        if order["side"] == "sell" and execution_price < reference:
            raise ValueError("卖出盘口成交价低于最低接受价")
        if not limit_down <= execution_price <= limit_up:
            raise ValueError("盘口成交价超出当日涨跌停范围")
        if evidence is not None and not isinstance(evidence, dict):
            raise ValueError("盘口成交证据必须为对象")

        return _fill_order(
            data_dir,
            order,
            execution_price,
            current.date().isoformat(),
            account_id,
            execution_at=current.isoformat(),
            execution_time_kind="intraday",
            apply_execution_slippage=False,
            enforce_daily_price_limits=False,
            execution_evidence=evidence,
        )


def expire_leader_limit(
    data_dir: Path,
    order_id: str,
    reason: str,
    account_id: str = DEFAULT_ACCOUNT_ID,
) -> tuple[dict | None, str | None]:
    """Expire a pending leader-limit order with an auditable reason; repeated expiry is safe."""
    with PAPER_LOCK:
        order = get_order(data_dir, order_id, account_id)
        if order is None:
            return None, f"订单不存在: {order_id}"
        if order.get("order_type") != "leader_limit":
            return None, "仅可过期 leader_limit 订单"
        if order.get("status") == "expired":
            return order, None
        if order.get("status") != "pending":
            return None, f"订单状态为 {order.get('status')}, 不可过期"
        detail = str(reason or "").strip()
        if not detail:
            return None, "过期原因不能为空"
        _expire(data_dir, order, detail, account_id)
        return order, None


# ── 行情读取 (结算用, 与账户无关) ───────────────────────
def _daily_path(data_dir: Path, asset_type: str) -> Path:
    sub = "kline_etf_daily" if asset_type == "etf" else "kline_daily"
    return data_dir / sub


def read_daily_bar(data_dir: Path, symbol: str, asset_type: str, day: str) -> dict | None:
    """读某标的某日 raw OHLC (不复权); 无数据返回 None。"""
    base = _daily_path(data_dir, asset_type)
    if not base.exists():
        return None
    try:
        df = (
            scan_daily_parquet(parquet_glob(base))
            .filter((pl.col("symbol") == symbol) & (pl.col("date") == _date.fromisoformat(day)))
            .select(["open", "close"])
            .collect()
        )
    except Exception as e:
        logger.warning("paper read_daily_bar failed %s %s: %s", symbol, day, e)
        return None
    if df.is_empty():
        return None
    return {"open": float(df["open"][0]), "close": float(df["close"][0])}


def _prev_close(data_dir: Path, symbol: str, asset_type: str, day: str) -> float | None:
    """day 之前最近一个有数据的交易日 raw close (严格 < day, 按日期排序取最后)。"""
    base = _daily_path(data_dir, asset_type)
    if not base.exists():
        return None
    try:
        df = (
            scan_daily_parquet(parquet_glob(base))
            .filter((pl.col("symbol") == symbol) & (pl.col("date") < _date.fromisoformat(day)))
            .sort("date")
            .select(pl.col("close").last())
            .collect()
        )
    except Exception as e:
        logger.warning("paper prev_close failed %s: %s", symbol, e)
        return None
    if df.is_empty() or df["close"][0] is None:
        return None
    return float(df["close"][0])


def _index_close(data_dir: Path, day: str) -> float | None:
    """沪深300 当日 raw close (基准对比); 指数日K缺失返回 None。"""
    base = data_dir / "kline_index_daily"
    if not base.exists():
        return None
    try:
        df = (
            scan_daily_parquet(parquet_glob(base))
            .filter((pl.col("symbol") == "000300.SH") & (pl.col("date") == _date.fromisoformat(day)))
            .select("close")
            .collect()
        )
    except Exception as e:
        logger.warning("paper index close read failed: %s", e)
        return None
    if df.is_empty() or df["close"][0] is None:
        return None
    return float(df["close"][0])


def _factor_on(data_dir: Path, symbol: str, asset_type: str, day: str) -> float | None:
    """symbol 在 day 的除权因子 (无因子文件/无当日事件返回 None)。"""
    sub = "adj_factor_etf" if asset_type == "etf" else "adj_factor"
    p = data_dir / sub / "all.parquet"
    if not p.exists():
        return None
    try:
        df = (
            pl.scan_parquet(p.as_posix(), glob=False)
            .filter((pl.col("symbol") == symbol) & (pl.col("trade_date") == _date.fromisoformat(day)))
            .select("ex_factor")
            .collect()
        )
    except Exception as e:
        logger.warning("paper factor read failed %s: %s", symbol, e)
        return None
    if df.is_empty() or df["ex_factor"][0] is None:
        return None
    f = float(df["ex_factor"][0])
    return f if f > 0 else None


# ── 盘后结算 ────────────────────────────────────────────
def _placed_after_price_time(order: dict, day: str) -> bool:
    """订单 (盘中排队的按排队时刻) 是否晚于 day 结算价格的打印时刻。

    next_open 用当日 09:30 开盘价, close / market 兜底用当日 15:00 收盘价。下单或
    排队发生在同一交易日该时刻之后, 说明这个价格在下单时已经打印过, 按它成交等于
    拿已知价格回填 (次日开盘单的口径是次一交易日 raw_open), 应留到下一交易日结算。
    更早日期的订单不受影响; 时间戳缺失或无法解析时不拦截 (沿用原行为)。
    """
    stamp = order.get("queued_at") or order.get("created_at")
    try:
        ts = datetime.fromisoformat(str(stamp))
    except (TypeError, ValueError):
        return False
    if ts.tzinfo is not None:
        ts = ts.astimezone(CN_TZ)
    if ts.date().isoformat() != day:
        return False
    price_time = _SESSION_OPEN if order.get("order_type") == "next_open" else _SESSION_CLOSE
    return ts.time() >= price_time


@lru_cache(maxsize=256)
def next_trading_session(signal_date: _date) -> _date | None:
    """Return the next exchange session known at the signal-day close."""
    try:
        from tivelo_market_cn.calendar import CNCalendar
        from tivelo_market_cn.presets import compile_calendar, installed_calendar_presets

        first = signal_date + timedelta(days=1)
        last = min(first + timedelta(days=14), _date(first.year, 12, 31))
        known_at = datetime.combine(signal_date, _time(15), tzinfo=CN_TZ)
        for preset in installed_calendar_presets():
            try:
                version = compile_calendar(preset, venue_id="XSHG", start=first, end=last)
                days = CNCalendar(version).trading_days(first, last, as_of=known_at)
                if days:
                    return days[0].trading_date
            except Exception:  # noqa: BLE001 — unknown calendar versions cannot authorize a fill
                continue
    except Exception:  # noqa: BLE001 — without an authoritative calendar, fail closed
        return None
    return None


def _close_open_gap_rejection(
    data_dir: Path, order: dict, raw_open: float, day: str, account_id: str
) -> str | None:
    """Check a close-confirmed entry against its one permitted raw next open."""
    constraints = order.get("execution_constraints")
    if not isinstance(constraints, dict) or constraints.get("paper_open_gap_bounds") is None:
        return None
    if order.get("side") != "buy" or order.get("order_type") != "next_open":
        return "收盘确认入场约束仅适用于次日开盘买单"
    try:
        signal_date = _date.fromisoformat(str(constraints["paper_signal_date"]))
        next_open_date = _date.fromisoformat(str(constraints["paper_next_open_date"]))
        signal_close = float(constraints["paper_signal_close"])
        bounds = constraints["paper_open_gap_bounds"]
        if (
            not isinstance(bounds, (list, tuple))
            or len(bounds) != 2
            or isinstance(bounds[0], bool)
            or isinstance(bounds[1], bool)
        ):
            raise ValueError
        low, high = float(bounds[0]), float(bounds[1])
        raw_open = float(raw_open)
    except (KeyError, TypeError, ValueError, OverflowError):
        return "收盘确认开盘约束无效，已取消委托"
    if (
        not math.isfinite(signal_close)
        or signal_close <= 0
        or not math.isfinite(raw_open)
        or raw_open <= 0
        or not math.isfinite(low)
        or not math.isfinite(high)
        or low < 0
        or high > 1
        or low > high
    ):
        return "收盘确认开盘约束无效，已取消委托"
    if _date.fromisoformat(day) <= signal_date:
        return "收盘确认买单不能按信号日或更早开盘成交"
    if _date.fromisoformat(day) != next_open_date:
        return "委托不在信号日后的首个交易日开盘，已取消"
    attempts = constraints.get("paper_open_attempts", 0)
    if isinstance(attempts, bool) or not isinstance(attempts, int) or attempts != 0:
        return "收盘确认买单已用完首个次日开盘机会，已取消委托"
    constraints["paper_open_attempts"] = 1
    save_order(data_dir, order, account_id)
    gap = raw_open / signal_close - 1.0
    if gap < low and not math.isclose(gap, low, rel_tol=0.0, abs_tol=1e-9):
        return f"次日开盘涨幅 {gap * 100:.3f}% 低于允许下限 {low * 100:g}%，已取消委托"
    if gap > high and not math.isclose(gap, high, rel_tol=0.0, abs_tol=1e-9):
        return f"次日开盘涨幅 {gap * 100:.3f}% 高于允许上限 {high * 100:g}%，已取消委托"
    return None


def settle_day(data_dir: Path, day: str, account_id: str = DEFAULT_ACCOUNT_ID) -> dict:
    """盘后管道阶段: 撮合顺延单 → 除权调整 → 定版净值。幂等 (重跑同日安全)。

    撮合顺序: close 单用 raw_close; next_open 单用 raw_open; 仍 pending 的
    market 单 (当日无快照) 也按 raw_close 兜底成交 — 避免停牌外无限顺延。
    当日开盘后才下 / 排队的 next_open 单, 以及收盘后才下的 close / market 单,
    当日不成交也不计顺延, 留到下一交易日 (见 _placed_after_price_time)。
    """
    summary = {"filled": 0, "expired": 0, "corp_actions": 0, "nav": None, "account": account_id}
    with PAPER_LOCK:
        acc = get_account(data_dir, account_id)
        if acc is None:
            return summary
        pending_orders = sorted(
            (o for o in load_orders(data_dir, account_id) if o["status"] == "pending"),
            key=_order_sort_key,
        )
        for order in pending_orders:
            if order.get("order_type") == "leader_limit":
                limits = _leader_limit_constraints(
                    order.get("side"), order.get("ref_price"), order.get("execution_constraints"),
                )
                if limits is None:
                    _expire(data_dir, order, "打板限价订单约束无效，结算时安全过期", account_id)
                    summary["expired"] += 1
                    continue
                created, expires, _limit_up, _limit_down = limits
                settle_date = _date.fromisoformat(day)
                if settle_date < created.date():
                    continue
                reason = (
                    "打板限价订单当日盘口撮合窗口已结束，订单过期"
                    if settle_date >= expires.date()
                    else "打板限价订单已到创建日结算，订单过期"
                )
                _expire(data_dir, order, reason, account_id)
                summary["expired"] += 1
                continue
            constraints = order.get("execution_constraints")
            wj_exact = False
            if isinstance(constraints, dict):
                open_day = constraints.get("wj_next_open_date")
                close_day = constraints.get("wj_close_date")
                market_day = constraints.get("wj_market_session")
                if any(value is not None for value in (open_day, close_day, market_day)):
                    try:
                        if open_day is not None:
                            authorized = _date.fromisoformat(open_day)
                            signal_day = _date.fromisoformat(constraints["wj_signal_date"])
                            if order["side"] != "buy" or order["order_type"] != "next_open" or next_trading_session(signal_day) != authorized:
                                raise ValueError
                        elif close_day is not None:
                            authorized = _date.fromisoformat(close_day)
                            if order["side"] != "sell" or order["order_type"] != "close":
                                raise ValueError
                        else:
                            authorized = _date.fromisoformat(market_day)
                        actual_day = _date.fromisoformat(day)
                    except (KeyError, TypeError, ValueError):
                        _expire(data_dir, order, "WJ 交易日或订单类型约束无效", account_id)
                        summary["expired"] += 1
                        continue
                    if actual_day < authorized:
                        continue
                    if actual_day > authorized or market_day is not None or _placed_after_price_time(order, day):
                        _expire(data_dir, order, "WJ 委托已错过指定成交时段", account_id)
                        summary["expired"] += 1
                        continue
                    wj_exact = True
            has_gap_bounds = (
                isinstance(constraints, dict)
                and constraints.get("paper_open_gap_bounds") is not None
            )
            if has_gap_bounds:
                try:
                    signal_day = _date.fromisoformat(str(constraints["paper_signal_date"]))
                    next_open_date = _date.fromisoformat(str(constraints["paper_next_open_date"]))
                except (KeyError, TypeError, ValueError):
                    _expire(data_dir, order, "无法确认收盘信号后的首个交易日，已取消委托", account_id)
                    summary["expired"] += 1
                    continue
                settle_date = _date.fromisoformat(day)
                if next_open_date <= signal_day:
                    _expire(data_dir, order, "收盘确认交易日历无效，已取消委托", account_id)
                    summary["expired"] += 1
                    continue
                if settle_date < next_open_date:
                    continue
                if settle_date > next_open_date:
                    _expire(data_dir, order, "已错过信号日后的首个交易日开盘，已取消委托", account_id)
                    summary["expired"] += 1
                    continue
            bar = read_daily_bar(data_dir, order["symbol"], order.get("asset_type", "stock"), day)
            if bar is None:
                if has_gap_bounds or wj_exact:
                    _expire(data_dir, order, "首个次日开盘缺少原始日线，已取消委托", account_id)
                    summary["expired"] += 1
                    continue
                order["postponed"] = int(order.get("postponed", 0)) + 1
                if order["postponed"] > MAX_POSTPONE_DAYS:
                    order["status"] = "expired"
                    order["reason"] = f"连续 {MAX_POSTPONE_DAYS} 个交易日无行情, 自动过期"
                    save_order(data_dir, order, account_id)
                    summary["expired"] += 1
                else:
                    save_order(data_dir, order, account_id)
                continue
            if _placed_after_price_time(order, day):
                continue  # 下单/排队时该价已打印, 留到下一交易日 (不计顺延)
            # next_open 用开盘价; close 与 market 兜底用收盘价
            is_open = order["order_type"] == "next_open"
            raw = bar["open"] if is_open else bar["close"]
            if has_gap_bounds:
                rejection = _close_open_gap_rejection(data_dir, order, raw, day, account_id)
                if rejection:
                    _expire(data_dir, order, rejection, account_id)
                    summary["expired"] += 1
                    continue
            representative_time = _time(9, 30) if is_open else _time(15, 0)
            execution_at = datetime.combine(
                _date.fromisoformat(day), representative_time, tzinfo=CN_TZ
            ).isoformat()
            before = order["status"]
            if _fill_order(
                data_dir,
                order,
                raw,
                day,
                account_id,
                execution_at=execution_at,
                execution_time_kind="open" if is_open else "close",
                execution_time_is_representative=True,
            ) is not None:
                summary["filled"] += 1
            elif before == "pending" and order["status"] == "expired":
                summary["expired"] += 1

        # 除权调整 (仅持仓标的; 幂等: 同一 symbol 同日只应用一次 — 重跑结算不二次乘因子)
        positions = load_positions(data_dir, account_id)
        applied = {
            (f["symbol"], f["date"])
            for f in load_fills(data_dir, account_id)
            if f.get("kind") == "corp_action"
        }
        for symbol, pos in positions.items():
            if pos["qty"] <= 0:
                continue
            factor = _factor_on(data_dir, symbol, pos.get("asset_type", "stock"), day)
            if factor is None or factor == 1.0 or (symbol, day) in applied:
                continue
            before_qty, before_cost = pos["qty"], pos["avg_cost"]
            _append_fill(data_dir, {
                "seq": int(datetime.now().timestamp() * 1000),
                "ts": _now_iso(),
                "date": day,
                "order_id": None,
                "symbol": symbol,
                "asset_type": pos.get("asset_type", "stock"),
                "side": "corp_action",
                "kind": "corp_action",
                "factor": factor,
                "qty_before": before_qty,
                "cost_before": before_cost,
            }, account_id)
            summary["corp_actions"] += 1
        if summary["corp_actions"]:
            _materialize(data_dir, account_id)

        # 定版净值 (幂等: 重写当日行); 顺带记录沪深300 收盘作基准对比
        nav = daily_nav(data_dir, day, account_id=account_id)
        if nav is not None:
            benchmark = _index_close(data_dir, day)
            if benchmark is not None:
                nav["benchmark_close"] = benchmark
            _write_nav_line(data_dir, day, nav, account_id)
            summary["nav"] = nav
    return summary


# ── 净值与总览 ──────────────────────────────────────────
def latest_close_prices(
    data_dir: Path,
    symbols: list[tuple[str, str]] | dict[str, str],
) -> dict[str, float]:
    """批量读取各标的最近一日 raw close (定版口径估值用)。

    每类资产仅扫一次日K目录; 缺行情或收盘价非正的标的不入表 (调用方按成本价保守兜底)。
    """
    pairs = list(symbols.items()) if isinstance(symbols, dict) else list(symbols)
    by_asset: dict[str, list[str]] = {}
    for sym, asset_type in pairs:
        if not sym:
            continue
        by_asset.setdefault(asset_type or "stock", []).append(sym)
    out: dict[str, float] = {}
    for asset_type, syms in by_asset.items():
        base = _daily_path(data_dir, asset_type)
        if not base.exists():
            continue
        uniq = sorted(set(syms))
        try:
            df = (
                scan_daily_parquet(parquet_glob(base))
                .filter(pl.col("symbol").is_in(uniq))
                .select(["symbol", "date", "close"])
                .sort(["symbol", "date"])
                .group_by("symbol")
                .agg(pl.col("close").drop_nulls().last().alias("close"))
                .collect()
            )
        except (OSError, pl.exceptions.PolarsError, ValueError) as e:
            logger.warning("paper latest_close_prices failed (%s): %s", asset_type, e)
            continue
        for row in df.iter_rows(named=True):
            close = row.get("close")
            if close is not None and float(close) > 0:
                out[str(row["symbol"])] = float(close)
    return out


def daily_close_prices(
    data_dir: Path,
    symbols: dict[str, str],
    day: str,
    *,
    before: bool = False,
) -> dict[str, float]:
    """批量读取指定交易日收盘价，或指定日期之前最近一个收盘价。"""
    by_asset: dict[str, list[str]] = {}
    for symbol, asset_type in symbols.items():
        if symbol:
            by_asset.setdefault(asset_type or "stock", []).append(symbol)
    out: dict[str, float] = {}
    target_day = _date.fromisoformat(day)
    for asset_type, asset_symbols in by_asset.items():
        base = _daily_path(data_dir, asset_type)
        if not base.exists():
            continue
        try:
            dates = pl.col("date") < target_day if before else pl.col("date") == target_day
            df = (
                scan_daily_parquet(parquet_glob(base))
                .filter(pl.col("symbol").is_in(sorted(set(asset_symbols))) & dates)
                .select(["symbol", "date", "close"])
                .sort(["symbol", "date"])
                .group_by("symbol")
                .agg(pl.col("close").drop_nulls().last().alias("close"))
                .collect()
            )
        except (OSError, pl.exceptions.PolarsError, ValueError) as e:
            logger.warning("paper daily_close_prices failed (%s, before=%s): %s", asset_type, before, e)
            continue
        for row in df.iter_rows(named=True):
            close = row.get("close")
            if close is not None and math.isfinite(float(close)) and float(close) > 0:
                out[str(row["symbol"])] = float(close)
    return out


def holding_day_pnl(
    data_dir: Path,
    positions: dict[str, dict],
    live_quotes: dict[str, tuple[float, int]],
    day: str,
    account_id: str = DEFAULT_ACCOUNT_ID,
) -> dict[str, tuple[float | None, float | None]]:
    """按当前仍持有的 FIFO 批次返回当日盈亏；价格依据不全时返回空值。"""
    held = {s: p for s, p in positions.items() if p.get("qty", 0) > 0}
    if not held:
        return {}

    lots_by_symbol = {s: p.get("lots", []) for s, p in held.items()}
    # 旧版 positions.json 没有逐批次成本时，从成交台账重放还原今买成本。
    if any(
        lot.get("date") == day and lot.get("unit_cost") is None
        for lots in lots_by_symbol.values() for lot in lots
    ):
        replayed, _ = replay_positions(data_dir, account_id=account_id)
        lots_by_symbol = {s: replayed.get(s, {}).get("lots", []) for s in held}

    previous_close = daily_close_prices(
        data_dir,
        {s: p.get("asset_type", "stock") for s, p in held.items()
         if any(lot.get("date", "") < day for lot in lots_by_symbol.get(s, []))},
        day,
        before=True,
    )
    today_close = daily_close_prices(
        data_dir, {s: p.get("asset_type", "stock") for s, p in held.items() if s not in live_quotes}, day,
    )

    out: dict[str, tuple[float | None, float | None]] = {}
    for symbol in held:
        lots = lots_by_symbol.get(symbol, [])
        if not lots or any(lot.get("date", "") > day for lot in lots):
            out[symbol] = (None, None)
            continue
        mark = live_quotes.get(symbol)
        current = float(mark[0]) if mark is not None else today_close.get(symbol)
        if current is None or not math.isfinite(current) or current <= 0:
            out[symbol] = (None, None)
            continue
        amount = basis_value = 0.0
        valid = True
        for lot in lots:
            qty = float(lot.get("qty", 0))
            if qty <= 0:
                continue
            if lot.get("date", "") < day:
                basis = previous_close.get(symbol)
            else:
                basis = lot.get("unit_cost")
            if basis is None or not math.isfinite(float(basis)) or float(basis) <= 0:
                valid = False
                break
            basis = float(basis)
            basis_value += qty * basis
            amount += qty * (current - basis)
        if not valid or basis_value <= 0:
            out[symbol] = (None, None)
            continue
        out[symbol] = (round(amount, 2), round(amount / basis_value * 100, 2))
    return out


def latest_prices_from_daily(data_dir: Path, day: str, account_id: str = DEFAULT_ACCOUNT_ID) -> dict[str, float]:
    """day 收盘后各持仓标的 raw_close (定版用)。"""
    out: dict[str, float] = {}
    for symbol, pos in load_positions(data_dir, account_id).items():
        if pos["qty"] <= 0:
            continue
        bar = read_daily_bar(data_dir, symbol, pos.get("asset_type", "stock"), day)
        if bar is not None:
            out[symbol] = bar["close"]
    return out


def daily_nav(
    data_dir: Path,
    day: str,
    price_map: dict[str, float] | None = None,
    account_id: str = DEFAULT_ACCOUNT_ID,
) -> dict | None:
    """某日定版净值 {date, cash, mv, nav}; 缺行情的持仓按成本计 (保守, 留痕调用方)。"""
    acc = get_account(data_dir, account_id)
    if acc is None:
        return None
    positions = load_positions(data_dir, account_id)
    prices = price_map if price_map is not None else latest_prices_from_daily(data_dir, day, account_id)
    missing = [s for s, p in positions.items() if p["qty"] > 0 and s not in prices]
    if missing:
        logger.warning("paper nav %s: 缺行情按成本计: %s", day, missing)
    mv = 0.0
    for symbol, pos in positions.items():
        if pos["qty"] <= 0:
            continue
        price = prices.get(symbol, pos["avg_cost"])
        mv += pos["qty"] * price
    return {"date": day, "cash": round(float(acc["cash"]), 2), "mv": round(mv, 2), "nav": round(float(acc["cash"]) + mv, 2)}


def _write_nav_line(data_dir: Path, day: str, nav: dict, account_id: str = DEFAULT_ACCOUNT_ID) -> None:
    p = _nav_dir(data_dir, account_id) / "daily.jsonl"
    lines: list[str] = []
    if p.exists():
        for line in p.read_text(encoding="utf-8").splitlines():
            try:
                if json.loads(line).get("date") != day:
                    lines.append(line)
            except Exception:
                continue
    lines.append(json.dumps(nav, ensure_ascii=False))
    lines.sort(key=lambda s: json.loads(s)["date"])
    atomic_write_text(p, "\n".join(lines) + "\n")


def load_nav(data_dir: Path, account_id: str = DEFAULT_ACCOUNT_ID) -> list[dict]:
    p = _nav_dir(data_dir, account_id) / "daily.jsonl"
    if not p.exists():
        return []
    out: list[dict] = []
    for line in p.read_text(encoding="utf-8").splitlines():
        try:
            out.append(json.loads(line))
        except Exception:
            continue
    return out


def recent_nav(data_dir: Path, account_id: str) -> list[dict]:
    """Read only the tail of the date-sorted settlement file for intraday requests."""
    path = _nav_dir(data_dir, account_id) / "daily.jsonl"
    try:
        with path.open("rb") as source:
            size = source.seek(0, 2)
            start = max(0, size - 4096)
            source.seek(start)
            if start:
                source.readline()
            lines = source.read().splitlines()
    except FileNotFoundError:
        return []
    rows = []
    for line in reversed(lines):
        try:
            row = json.loads(line)
            if isinstance(row, dict) and isinstance(row.get("date"), str):
                rows.append(row)
                if len(rows) == 2:
                    break
        except (ValueError, UnicodeError):
            continue
    return list(reversed(rows))


def day_pnl(acc: dict, nav_rows: list[dict], day: str, current_equity: float | None = None) -> dict | None:
    """Mark against the last earlier settlement, with initial cash on the opening day."""
    settled = [row for row in nav_rows if row["date"] <= day]
    source = "estimate"
    if current_equity is None:
        if not settled:
            return None
        last = settled.pop()
        day, current_equity = last["date"], last.get("nav")
        source = "settled"

    previous = next((row for row in reversed(settled) if row["date"] < day), None)
    if previous is None and day != str(acc.get("created_at") or "")[:10]:
        return None
    baseline = previous.get("nav") if previous else acc["initial_cash"]
    try:
        opening, equity = float(baseline), float(current_equity)
    except (TypeError, ValueError):
        return None
    if not (math.isfinite(opening) and opening > 0 and math.isfinite(equity)):
        return None
    change = equity - opening
    return {
        "as_of": day,
        "baseline_date": previous["date"] if previous else None,
        "amount": round(change, 2),
        "pct": round(change / opening * 100, 2) or 0.0,
        "source": source,
    }


def valuation_session(now: datetime) -> bool:
    """Keep the morning mark visible during the A-share lunch break."""
    return in_continuous_session(now) or (now.weekday() < 5 and _time(11, 30) <= now.time() < _time(13))


def intraday_quote_marks(quote_service, holdings: dict[str, str]) -> dict[str, tuple[float, int]]:
    """Read a recent unadjusted quote per held symbol from the shared quote cache."""
    now = cn_now()
    if quote_service is None or not holdings or not valuation_session(now):
        return {}
    by_asset: dict[str, list[str]] = {}
    for symbol, asset in holdings.items():
        by_asset.setdefault(asset, []).append(symbol)
    now_ms = int(now.timestamp() * 1000)
    if in_continuous_session(now):
        earliest = now_ms - 90_000
    else:
        earliest = int(datetime.combine(now.date(), _time(11, 25), tzinfo=CN_TZ).timestamp() * 1000)
    marks: dict[str, tuple[float, int]] = {}
    for asset, symbols in by_asset.items():
        try:
            display = getattr(quote_service, "get_display_enriched", None)
            if callable(display):
                frame, trade_date = display(asset, refresh=False)
            elif asset == "stock":
                frame, trade_date = quote_service.get_enriched_today()
            else:
                continue
            if trade_date != now.date() or not {"symbol", "raw_close", "quote_ts"}.issubset(frame.columns):
                continue
            fresh = (
                frame.select("symbol", pl.col("raw_close").cast(pl.Float64, strict=False),
                             pl.col("quote_ts").cast(pl.Int64, strict=False))
                .filter(
                    pl.col("symbol").is_in(symbols)
                    & pl.col("raw_close").is_finite()
                    & (pl.col("raw_close") > 0)
                    & pl.col("quote_ts").is_between(earliest, now_ms)
                )
                .sort("quote_ts")
            )
            marks.update({symbol: (price, stamp) for symbol, price, stamp in fresh.iter_rows()})
        except (AttributeError, OSError, RuntimeError, ValueError, pl.exceptions.PolarsError) as exc:
            logger.debug("paper realtime cache unavailable for %s: %s", asset, exc)
    return marks


def overview(
    data_dir: Path,
    price_map: dict[str, float] | None = None,
    account_id: str = DEFAULT_ACCOUNT_ID,
    *,
    estimating: bool | None = None,
) -> dict:
    """总览: 现金 + 持仓市值 + 估算/定版净值。"""
    acc = get_account(data_dir, account_id)
    if acc is None:
        return {"initialized": False}
    positions = load_positions(data_dir, account_id)
    return portfolio_view(account_id, acc, positions, price_map, estimating=estimating)


def portfolio_view(
    account_id: str,
    acc: dict,
    positions: dict[str, dict],
    price_map: dict[str, float] | None = None,
    *,
    estimating: bool | None = None,
    live_quotes: dict[str, tuple[float, int]] | None = None,
) -> dict:
    """Value one loaded portfolio using live marks and per-symbol fallback prices."""
    today = cn_today().isoformat()
    holdings = []
    mv = 0.0
    last_quote_at = None
    for symbol, pos in sorted(positions.items()):
        if pos["qty"] <= 0:
            continue
        price = (price_map or {}).get(symbol)
        mark = (live_quotes or {}).get(symbol) if acc.get("status") == "active" else None
        if mark is not None:
            price, stamp = mark
            last_quote_at = max(last_quote_at or stamp, stamp)
        last = price if price is not None else pos["avg_cost"]
        mv += pos["qty"] * last
        holdings.append({
            "symbol": symbol,
            "asset_type": pos.get("asset_type", "stock"),
            "qty": pos["qty"],
            "avg_cost": pos["avg_cost"],
            "last_price": round(last, 4),
            "market_value": round(pos["qty"] * last, 2),
            "pnl": round(pos["qty"] * (last - pos["avg_cost"]), 2),
            "pnl_pct": round((last / pos["avg_cost"] - 1) * 100, 2) if pos["avg_cost"] else 0.0,
            "available_qty": _available_of(pos, today),
            **({"quote_at_ms": mark[1]} if mark is not None else {}),
        })
    return {
        "initialized": True,
        "account_id": account_id,
        "account_name": acc.get("name", account_id),
        "status": acc["status"],
        "queue_limit_orders": bool(acc.get("queue_limit_orders")),
        "cash": round(float(acc["cash"]), 2),
        "market_value": round(mv, 2),
        "total": round(float(acc["cash"]) + mv, 2),
        "total_pnl": round(float(acc["cash"]) + mv - float(acc["initial_cash"]), 2),
        "initial_cash": float(acc["initial_cash"]),
        "estimating": last_quote_at is not None if live_quotes is not None else (
            (price_map is not None) if estimating is None else bool(estimating)
        ),
        **({"live_quote_at_ms": last_quote_at} if last_quote_at is not None else {}),
        "holdings": holdings,
    }


# ── 回合统计 (FIFO) ─────────────────────────────────────
def round_trips(
    data_dir: Path,
    account_id: str = DEFAULT_ACCOUNT_ID,
    *,
    include_details: bool = False,
) -> list[dict]:
    """FIFO 配对的开→平回合: 入场价含买入费, 出场净额扣卖出费。

    统计路径缺省只读成交台账; 只有请求流水详情时才读取订单补理由和撮合时间。
    """
    raw_fills = [f for f in load_fills(data_dir, account_id) if f.get("kind", "fill") == "fill"]
    if include_details:
        orders = {o["id"]: o for o in load_orders(data_dir, account_id)}
        fills = [enrich_fill(data_dir, f, orders, account_id) for f in raw_fills]
    else:
        fills = raw_fills
    lots: dict[str, list[dict]] = {}
    rounds: list[dict] = []
    for f in fills:
        symbol = f["symbol"]
        if f["side"] == "buy":
            lot = {
                "date": f["date"], "qty": int(f["qty"]),
                "cost": float(f["price"]) * int(f["qty"]) + float(f.get("fee", 0)),
            }
            if include_details:
                lot.update({
                    "order_id": f.get("order_id"),
                    "price": float(f["price"]),
                    "execution_at": f.get("execution_at"),
                    "execution_time_kind": f.get("execution_time_kind", "unknown"),
                    "execution_time_is_representative": bool(f.get("execution_time_is_representative")),
                    "trade_reason": deepcopy(f.get("trade_reason")),
                })
            lots.setdefault(symbol, []).append(lot)
            continue
        remain = int(f["qty"])
        proceeds_unit = float(f["price"]) - float(f.get("fee", 0)) / max(int(f["qty"]), 1)
        pool = lots.get(symbol, [])
        while remain > 0 and pool:
            lot = pool[0]
            take = min(lot["qty"], remain)
            cost_part = lot["cost"] * take / lot["qty"]
            pnl = proceeds_unit * take - cost_part
            round_trip = {
                "symbol": symbol,
                "open_date": lot["date"],
                "close_date": f["date"],
                "qty": take,
                "pnl": round(pnl, 2),
                "pnl_pct": round(pnl / cost_part * 100, 2) if cost_part else 0.0,
                "holding_days": _days_between(lot["date"], f["date"]),
            }
            if include_details:
                round_trip.update({
                    "entry_order_id": lot.get("order_id"),
                    "exit_order_id": f.get("order_id"),
                    "entry_price": lot.get("price"),
                    "exit_price": float(f["price"]),
                    "entry_execution_at": lot.get("execution_at"),
                    "exit_execution_at": f.get("execution_at"),
                    "entry_execution_time_kind": lot.get("execution_time_kind", "unknown"),
                    "exit_execution_time_kind": f.get("execution_time_kind", "unknown"),
                    "entry_execution_time_is_representative": bool(lot.get("execution_time_is_representative")),
                    "exit_execution_time_is_representative": bool(f.get("execution_time_is_representative")),
                    "entry_trade_reason": deepcopy(lot.get("trade_reason")),
                    "exit_trade_reason": deepcopy(f.get("trade_reason")),
                })
            rounds.append(round_trip)
            lot["qty"] -= take
            lot["cost"] -= cost_part
            if lot["qty"] <= 0:
                pool.pop(0)
            remain -= take
    return rounds


def max_drawdown(nav_values: list[float]) -> float | None:
    """定版净值序列的最大回撤 (0~1 小数; 空序列返回 None, 单点为 0)。"""
    peak: float | None = None
    mdd: float | None = None
    for v in nav_values:
        if v <= 0:
            continue
        peak = v if peak is None else max(peak, v)
        dd = (peak - v) / peak
        mdd = dd if mdd is None else max(mdd, dd)
    return mdd


def stats(data_dir: Path, account_id: str = DEFAULT_ACCOUNT_ID) -> dict:
    """回合汇总: 胜率/盈亏比/平均持有天数/已实现盈亏/最大回撤(定版净值)。"""
    rounds = round_trips(data_dir, account_id)
    wins = [r for r in rounds if r["pnl"] > 0]
    losses = [r for r in rounds if r["pnl"] <= 0]
    avg_win = sum(r["pnl"] for r in wins) / len(wins) if wins else 0.0
    avg_loss = abs(sum(r["pnl"] for r in losses) / len(losses)) if losses else 0.0
    mdd = max_drawdown([n["nav"] for n in load_nav(data_dir, account_id)])
    return {
        "rounds": len(rounds),
        "win_rate": round(len(wins) / len(rounds) * 100, 2) if rounds else 0.0,
        "profit_loss_ratio": round(avg_win / avg_loss, 2) if avg_loss else None,
        "avg_holding_days": round(sum(r["holding_days"] for r in rounds) / len(rounds), 1) if rounds else 0.0,
        "realized_pnl": round(sum(r["pnl"] for r in rounds), 2),
        "max_drawdown": round(mdd * 100, 2) if mdd is not None else None,
    }


def _days_between(d1: str, d2: str) -> int:
    try:
        return (_date.fromisoformat(d2) - _date.fromisoformat(d1)).days
    except Exception:
        return 0
