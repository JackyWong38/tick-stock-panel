"""Local announcement and news archive with point-in-time event outcomes."""
from __future__ import annotations

import hashlib
import html
import json
import logging
import re
import sqlite3
import threading
import unicodedata
from bisect import bisect_right
from collections import defaultdict
from contextlib import closing, contextmanager
from datetime import date, datetime, timedelta
from pathlib import Path
from urllib.parse import urlparse

import httpx
from tivelo_contracts.errors import TiveloError
from tivelo_data.legacy.repository_files import date_partition_files

from app.market_time import CN_TZ, cn_now, cn_today
from app.services.shared_work import SharedWork, WorkBusyError

logger = logging.getLogger(__name__)
NOTICE_URL = "https://np-anotice-stock.eastmoney.com/api/security/ann"
NEWS_URL = "https://zhibo.sina.com.cn/api/zhibo/feed"
CNINFO_URL = "https://www.cninfo.com.cn/new/hisAnnouncement/query"
THS_NEWS_URL = "https://news.10jqka.com.cn/tapp/news/push/stock/"
SOURCE_NAMES = {"eastmoney": "东方财富公告", "sina": "新浪财经快讯", "cninfo": "巨潮资讯公告",
                "ths": "同花顺财经快讯", "manual": "手动记录"}
MIN_SAMPLES = 30
LOOKBACK_DAYS = 60
SYNC_INTERVAL = timedelta(hours=2)
_sync_lock = threading.Lock()
_outcome_work = SharedWork("market-event-outcomes", max_entries=2, max_pending=2)
_RULES = (
    ("negative", "业绩预亏", r"业绩预亏|业绩预减"),
    ("negative", "监管立案", r"(?:收到|收悉).{0,40}立案告知书|被立案调查"),
    ("negative", "股东减持计划", r"减持(?:股份)?计划(?:的)?(?:预披露|公告)|拟减持(?:公司)?股份.{0,12}预披露"),
    ("positive", "业绩预增", r"业绩预增|业绩扭亏"),
    ("positive", "股东增持计划", r"增持(?:公司)?股份计划(?:的)?公告|增持计划(?:的)?公告|计划增持(?:公司)?股份"),
    ("positive", "股份回购方案", r"回购(?:公司)?股份(?:的)?方案"),
    ("neutral", "股东大会通知", r"关于召开.{0,50}股东(?:大)?会(?:的)?通知"),
    ("neutral", "投资者调研记录", r"投资者关系活动记录表"),
)
_CONTEXT = re.compile(r"进展|期限届满|完成|实施结果|终止|取消|回购注销|补充|更正|未减持|未增持|关注公告|再次披露")
_A_SHARE_CODE = re.compile(r"(?:00|30|60|68|92|8[3-9]|4[3-9])[0-9]{4}")


def classify(title: str) -> tuple[str, str]:
    text = title.split(":", 1)[-1]
    matches = [(direction, event_type) for direction, event_type, pattern in _RULES if re.search(pattern, text)]
    if _CONTEXT.search(text) or len(matches) != 1:
        return "neutral", ""
    return matches[0]


@contextmanager
def _db(data_dir: Path):
    folder = Path(data_dir) / "user_data"
    folder.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(folder / "market_events.sqlite3", timeout=8)) as db, db:
        db.row_factory = sqlite3.Row
        db.execute("""CREATE TABLE IF NOT EXISTS items (
            id TEXT NOT NULL, symbol TEXT NOT NULL, name TEXT NOT NULL, title TEXT NOT NULL,
            published TEXT NOT NULL, kind TEXT NOT NULL, direction TEXT NOT NULL,
            event_type TEXT NOT NULL, source_url TEXT NOT NULL,
            source TEXT NOT NULL, group_id TEXT NOT NULL, PRIMARY KEY (id, symbol))""")
        db.execute("CREATE INDEX IF NOT EXISTS items_published ON items(published DESC)")
        db.execute("CREATE TABLE IF NOT EXISTS state (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
        if "group_id" not in {row["name"] for row in db.execute("PRAGMA table_info(items)")}:
            _upgrade_archive(db)
        db.execute("CREATE INDEX IF NOT EXISTS items_group ON items(group_id)")
        yield db


def _source(item_id: str) -> str:
    if item_id.startswith("AN"):
        return "eastmoney"
    prefix = item_id.partition("-")[0]
    return prefix if prefix in {"cninfo", "sina", "ths"} else "manual"


def _group_key(row: tuple, primary_symbol: str) -> str:
    item_id, _, name, title, published, kind = row[:6]
    normalized = unicodedata.normalize("NFKC", title)
    if kind == "notice" and name:
        issuer = unicodedata.normalize("NFKC", name)
        for _ in range(2):
            if normalized.startswith(issuer):
                normalized = normalized[len(issuer):].lstrip(" :")
    normalized = "".join(c for c in normalized.lower() if c.isalnum())
    if kind == "manual" or len(normalized) < 8 or (kind == "notice" and not primary_symbol):
        return item_id
    day = row[9] if len(row) > 9 else published[:10]
    identity = f"{kind}|{day}|{primary_symbol if kind == 'notice' else ''}|{normalized}"
    return hashlib.sha256(identity.encode()).hexdigest()[:32]


def _archive_rows(rows):
    by_id = defaultdict(list)
    for row in rows:
        by_id[row[0]].append(row)
    for item_id, entries in by_id.items():
        primary = min(entries, key=lambda row: row[1])
        key = _group_key(primary, primary[1])
        for row in entries:
            yield (*row[:9], _source(item_id), key)


def _upgrade_archive(db):
    db.execute("BEGIN IMMEDIATE")
    if "group_id" not in {row["name"] for row in db.execute("PRAGMA table_info(items)")}:
        old = [tuple(row) for row in db.execute("SELECT * FROM items")]
        db.execute("ALTER TABLE items ADD COLUMN source TEXT NOT NULL DEFAULT ''")
        db.execute("ALTER TABLE items ADD COLUMN group_id TEXT NOT NULL DEFAULT ''")
        _save(db, old)
    db.commit()


def _timestamp(value: str) -> str:
    return datetime.fromisoformat(value[:19]).isoformat(timespec="seconds")


def _symbol(code: str, market: str = "") -> str:
    if not re.fullmatch(r"[0-9]{6}", code):
        return ""
    if code.startswith(("92", "8", "4")):
        return f"{code}.BJ"
    if market == "1" or code.startswith("6"):
        return f"{code}.SH"
    return f"{code}.SZ"


def _notice_rows(item: dict):
    item_id = str(item.get("art_code", ""))
    title = str(item.get("title_ch") or item.get("title") or "").strip()
    if not re.fullmatch(r"AN[0-9]+", item_id) or not title:
        return
    published = _timestamp(item.get("display_time") or item["notice_date"])
    disclosure_date = _timestamp(item.get("notice_date") or published)[:10]
    direction, event_type = classify(title)
    for code_data in item.get("codes") or []:
        code = str(code_data.get("stock_code", ""))
        symbol = _symbol(code, str(code_data.get("market_code", "")))
        if symbol:
            yield (item_id, symbol, str(code_data.get("short_name") or ""), title, published, "notice",
                   direction, event_type, f"https://data.eastmoney.com/notices/detail/{code}/{item_id}.html", disclosure_date)


def _read_notices(client, today: date, node: int, days: int, page_limit: int):
    rows = []
    for page in range(1, page_limit + 1):
        response = client.get(NOTICE_URL, params={
            "sr": -1, "ann_type": "A", "client_source": "web", "f_node": node, "s_node": 0,
            "page_size": 100, "page_index": page, "begin_time": str(today - timedelta(days=days - 1)),
            "end_time": str(today),
        })
        response.raise_for_status()
        payload = response.json()["data"]
        items = payload["list"] or []
        rows.extend(row for item in items for row in _notice_rows(item))
        if page * 100 >= int(payload["total_hits"]) or len(items) < 100:
            return rows, False
    return rows, True


def _plain(value) -> str:
    return re.sub(r"<[^>]*>", "", html.unescape(str(value or ""))).strip()


def _original(value, domain: str, fallback: str) -> str:
    link = str(value or "")
    parsed = urlparse(link)
    return link if parsed.scheme == "https" and parsed.hostname == domain else fallback


def _tagged_stock(code: str, name: str) -> tuple[str, str] | None:
    if _A_SHARE_CODE.fullmatch(code):
        return _symbol(code), str(name or "")
    return None


def _news_rows(item_id: str, title: str, published: str, link: str, stocks):
    for symbol, name in (list(dict.fromkeys(stock for stock in stocks if stock)) or [("", "")]):
        yield (item_id, symbol, name, title, published, "news", "neutral", "", link)


def _read_sina(client):
    response = client.get(NEWS_URL, params={"zhibo_id": 152, "page": 1, "page_size": 60, "tag_id": 0, "type": 0})
    response.raise_for_status()
    rows = []
    for item in response.json()["result"]["data"]["feed"]["list"]:
        plain = _plain(item["rich_text"])
        if not plain:
            continue
        heading = re.match(r"【([^】]+)】", plain)
        title = heading.group(1) if heading else plain[:100]
        ext = json.loads(item.get("ext") or "{}")
        link = _original(ext.get("docurl"), "finance.sina.com.cn", "https://finance.sina.com.cn/7x24/")
        stocks = (
            _tagged_stock(str(info.get("symbol", ""))[2:], info.get("key"))
            for info in ext.get("stocks") or [] if info.get("market") == "cn"
        )
        rows.extend(_news_rows(f"sina-{item['id']}", title, _timestamp(item["create_time"]), link, stocks))
    return rows


def _read_ths(client):
    rows = []
    for page in (1, 2, 3):
        response = client.get(THS_NEWS_URL, params={"page": page})
        response.raise_for_status()
        for item in response.json()["data"]["list"]:
            title = _plain(item.get("title")) or _plain(item.get("digest"))[:100]
            if not title:
                continue
            stamp = datetime.fromtimestamp(int(item["ctime"]), CN_TZ).strftime("%Y-%m-%dT%H:%M:%S")
            link = _original(item.get("url"), "news.10jqka.com.cn", "https://news.10jqka.com.cn/realtimenews.html")
            stocks = (_tagged_stock(str(stock.get("stockCode", "")), stock.get("name")) for stock in item.get("stock") or [])
            rows.extend(_news_rows(f"ths-{item['id']}", title, stamp, link, stocks))
    return rows


def _cninfo_rows(item: dict):
    stock = _tagged_stock(str(item.get("secCode", "")), _plain(item.get("secName")))
    item_id = str(item.get("announcementId", ""))
    title = _plain(item.get("announcementTitle"))
    if not stock or not item_id.isdigit() or not title:
        return
    stamp = datetime.fromtimestamp(int(item["announcementTime"]) / 1000, CN_TZ).strftime("%Y-%m-%dT%H:%M:%S")
    direction, event_type = classify(title)
    path = str(item.get("adjunctUrl", ""))
    if re.fullmatch(r"finalpage/[0-9-]+/[0-9]+\.pdf", path, re.IGNORECASE):
        link = f"https://static.cninfo.com.cn/{path}"
    else:
        link = f"https://www.cninfo.com.cn/new/disclosure/detail?stockCode={stock[0][:6]}&announcementId={item_id}"
    yield (f"cninfo-{item_id}", *stock, title, stamp, "notice", direction, event_type, link)


def _read_cninfo(client, today: date, plate: str, page_limit: int):
    rows = []
    for page in range(1, page_limit + 1):
        response = client.post(CNINFO_URL, data={
            "pageNum": page, "pageSize": 60, "column": "szse", "tabName": "fulltext", "plate": plate,
            "seDate": f"{today - timedelta(days=4)}~{today}", "sortName": "time", "sortType": "desc", "isHLtitle": "false",
        }, headers={"Referer": "https://www.cninfo.com.cn/new/disclosure"})
        response.raise_for_status()
        data = response.json()
        rows.extend(row for item in data["announcements"] or [] for row in _cninfo_rows(item))
        if not data["hasMore"]:
            return rows, False
    return rows, True


def _save(db, rows):
    rows = list(_archive_rows(rows))
    db.executemany("DELETE FROM items WHERE id=?", ((item_id,) for item_id in {row[0] for row in rows}))
    db.executemany("INSERT OR REPLACE INTO items VALUES (?,?,?,?,?,?,?,?,?,?,?)", rows)


def sync(data_dir: Path, *, history: bool = False) -> dict:
    if not _sync_lock.acquire(blocking=False):
        raise WorkBusyError("已有事件同步正在运行")
    totals = {"notice": 0, "news": 0}
    source_ids = defaultdict(set)
    failed = []
    limited = False
    try:
        today = cn_today()
        with httpx.Client(timeout=6, headers={"User-Agent": "Mozilla/5.0"}) as client:
            feeders = [
                ("eastmoney", lambda: _read_notices(client, today, 0, 5, 12)),
                ("cninfo", lambda: _read_cninfo(client, today, "", 8)),
                ("cninfo", lambda: _read_cninfo(client, today, "bj", 4)),
                ("sina", lambda: (_read_sina(client), False)),
                ("ths", lambda: (_read_ths(client), False)),
            ]
            if history:
                feeders.extend(("eastmoney", lambda node=node: _read_notices(client, today, node, 30, 46))
                               for node in (3, 5, 7))
            for source, fetch in feeders:
                try:
                    rows, capped = fetch()
                    with _db(data_dir) as db:
                        _save(db, rows)
                    for row in rows:
                        totals[row[5]] += 1
                        source_ids[source].add(row[0])
                    limited |= capped
                except (httpx.HTTPError, KeyError, TypeError, ValueError):
                    failed.append(SOURCE_NAMES[source])
                    logger.warning("%s 同步失败", SOURCE_NAMES[source])
        with _db(data_dir) as db:
            db.execute("INSERT OR REPLACE INTO state VALUES (?, ?)", ("last_sync", cn_now().isoformat()))
        _outcome_work.clear()
        return {"counts": totals, "failed": sorted(set(failed)), "limited": limited,
                "sources": {key: len(ids) for key, ids in source_ids.items()}}
    finally:
        _sync_lock.release()


def next_sync_at(data_dir: Path) -> datetime:
    """Resume the two-hour schedule from the most recent saved sync."""
    now = cn_now()
    try:
        with _db(data_dir) as db:
            stored = db.execute("SELECT value FROM state WHERE key='last_sync'").fetchone()
        if stored:
            latest = datetime.fromisoformat(stored[0])
            if latest.tzinfo is None:
                latest = latest.replace(tzinfo=CN_TZ)
            if latest <= now:
                return max(now, latest + SYNC_INTERVAL)
    except (OSError, sqlite3.Error, ValueError):
        logger.warning("无法读取事件最近同步时间，将在启动后重试", exc_info=True)
    return now


def scheduled_sync(data_dir: Path) -> None:
    try:
        result = sync(data_dir)
    except WorkBusyError:
        logger.info("已有事件同步正在运行，跳过本轮定时同步")
        return
    logger.info("事件与消息定时同步完成，读取 %d 条公告关联和 %d 条快讯",
                result["counts"]["notice"], result["counts"]["news"])


def add_manual(data_dir: Path, row: tuple) -> None:
    with _db(data_dir) as db:
        _save(db, [row])


def _collect_outcomes(repo, today: date):
    start = today - timedelta(days=LOOKBACK_DAYS)
    end = today - timedelta(days=1)
    with _db(repo.store.data_dir) as db:
        samples = [tuple(row) for row in db.execute(
            """SELECT DISTINCT event_type, symbol, substr(published, 1, 10)
               FROM (
                 SELECT event_type, symbol, min(published) AS published
                 FROM items WHERE kind='notice' AND event_type != '' AND published >= ? AND published < ?
                 GROUP BY group_id, event_type, symbol
               )""",
            (str(start), str(today)),
        )]
    if not samples:
        return {}
    start = min(date.fromisoformat(sample[2]) for sample in samples)
    try:
        files = date_partition_files(Path(repo.store.data_dir) / "kline_daily", start, end)
        days = sorted({date.fromisoformat(file.parent.name[5:]) for file in files})
        if not days:
            return {}
        prices = repo.get_backtest_raw_daily(sorted({row[1] for row in samples}), start, end)
    except (OSError, ValueError, TiveloError):
        logger.debug("事件统计暂无可用原始日线")
        return {}
    if prices.is_empty():
        return {}
    outcomes = {(s, d): 0 if abs(c - o) < 0.0001 else 1 if c > o else -1
                for s, d, o, c in prices.select("symbol", "date", "raw_open", "raw_close").iter_rows()
                if o is not None and c is not None and o > 0 and c > 0}
    result = defaultdict(list)
    for event_type, symbol, stamp in samples:
        i = bisect_right(days, date.fromisoformat(stamp))
        if i < len(days) and (symbol, days[i]) in outcomes:
            result[event_type].append((days[i], outcomes[symbol, days[i]]))
    return dict(result)


def probabilities(history, event_type: str, cutoff: date) -> dict:
    outcomes = [outcome for day, outcome in history.get(event_type, []) if day < cutoff]
    size = len(outcomes)
    rates = None
    if size >= MIN_SAMPLES:
        rates = dict(zip(("up", "down", "flat"), (outcomes.count(i) / size for i in (1, -1, 0)), strict=True))
    return {"sample_size": size, "rates": rates}


def _card(rows: list[dict]) -> dict:
    first = rows[0]
    preferred = next((row for row in rows if row["source"] == "cninfo"), first)
    classified = next((row for row in rows if row["event_type"]), preferred)
    stocks = {}
    sources = {}
    for row in sorted(rows, key=lambda row: row is not preferred):
        if row["symbol"]:
            stocks.setdefault(row["symbol"], {"symbol": row["symbol"], "name": row["name"]})
        sources.setdefault(row["source"], {"source": row["source"], "url": row["source_url"]})
    return {**preferred, "id": first["group_id"], "published": first["published"],
            "event_type": classified["event_type"], "direction": classified["direction"],
            "stocks": list(stocks.values()), "sources": list(sources.values())}


def recap_headlines(data_dir: Path, day: date) -> list[dict]:
    """Read up to three archived A-share headlines per trading hour for a dated recap."""
    archive = (data_dir / "user_data" / "market_events.sqlite3").resolve()
    day_text = day.isoformat()
    with closing(sqlite3.connect(f"{archive.as_uri()}?mode=ro", uri=True, timeout=3)) as db:
        db.row_factory = sqlite3.Row
        rows = db.execute(
            """WITH news AS (
                   SELECT min(published) AS published, min(title) AS title, source,
                          max(CASE WHEN symbol != '' THEN 1 ELSE 0 END) AS tagged
                   FROM items
                   WHERE kind = 'news' AND source IN ('sina', 'ths')
                     AND published >= ? AND published < ?
                   GROUP BY group_id, source
               )
               SELECT published, title, source, tagged FROM news ORDER BY published""",
            (f"{day_text}T09:30", f"{day_text}T15:01"),
        ).fetchall()
    picked = []
    seen = set()
    for start, end in (("09:30", "10:30"), ("10:30", "11:31"), ("13:00", "14:00"), ("14:00", "15:01")):
        window = sorted(
            (row for row in rows if start <= row["published"][11:16] < end),
            key=lambda row: (not row["tagged"], row["published"]),
        )
        size = 0
        for row in window:
            title = row["title"].strip()
            key = unicodedata.normalize("NFKC", title).strip("【】 ")
            if not key or key in seen:
                continue
            seen.add(key)
            picked.append({"published": row["published"], "title": title, "source": row["source"]})
            size += 1
            if size == 3:
                break
    return sorted(picked, key=lambda row: row["published"])


def browse(repo, *, kind: str, direction: str, search: str, page: int, source: str = "") -> dict:
    conditions, params = [], []
    for field, value in (("kind", kind), ("direction", direction), ("source", source)):
        if value:
            conditions.append(f"{field}=?")
            params.append(value)
    if search:
        conditions.append("(instr(title, ?) > 0 OR instr(symbol, upper(?)) > 0 OR instr(name, ?) > 0)")
        params.extend([search] * 3)
    where = " WHERE " + " AND ".join(conditions) if conditions else ""
    with _db(repo.store.data_dir) as db:
        total = db.execute("SELECT count(DISTINCT group_id) FROM items" + where, params).fetchone()[0]
        ids = [row[0] for row in db.execute(
            "SELECT group_id FROM items" + where
            + " GROUP BY group_id ORDER BY min(published) DESC, group_id DESC LIMIT 30 OFFSET ?",
            [*params, (page - 1) * 30],
        )]
        by_key = defaultdict(list)
        if ids:
            placeholders = ",".join("?" for _ in ids)
            for row in db.execute(f"SELECT * FROM items WHERE group_id IN ({placeholders}) ORDER BY published, id, symbol", ids):
                by_key[row["group_id"]].append(dict(row))
        rows = [_card(by_key[key]) for key in ids]
        last_sync = db.execute("SELECT value FROM state WHERE key='last_sync'").fetchone()
    today = cn_today()
    if any(row["event_type"] for row in rows):
        try:
            history = _outcome_work.run((Path(repo.store.data_dir), today), lambda: _collect_outcomes(repo, today), ttl_s=300)
        except WorkBusyError:
            history = {}
        for row in rows:
            if row["event_type"]:
                row.update(probabilities(history, row["event_type"], date.fromisoformat(row["published"][:10])))
    return {"rows": rows, "total": total, "last_sync": last_sync[0] if last_sync else None, "min_samples": MIN_SAMPLES}
