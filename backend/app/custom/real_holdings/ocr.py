"""Local holdings screenshot OCR. Uncertain cells stay blank for confirmation."""
from __future__ import annotations

import base64
import json
import os
import re
import subprocess
import unicodedata
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, replace
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal
from functools import lru_cache
from io import BytesIO
from pathlib import Path

from PIL import Image, ImageEnhance, ImageOps, UnidentifiedImageError

from app.services.watchlist_ocr.pipeline import build_instrument_lookups, extract_codes
from app.services.watchlist_ocr.provider import get_ocr_provider

_MAX_PIXELS = 12_000_000
_FORMATS = {"PNG", "JPEG", "WEBP", "BMP"}
_CODE = re.compile(r"(?<![\d.,])([0-9]{6})(?:\s*[.．]\s*(SH|SZ|BJ))?(?![\d.,])", re.IGNORECASE)
_NUMBER = re.compile(r"-?(?:[0-9]+|[0-9]{1,3}(?:,[0-9]{3})+)(?:\.[0-9]+)?")
_MONEY = r"[+-]?(?:\d{1,3}(?:,\d{3})+|\d+)\.\d{2}"
_DISPLAYED_RATE = r"[+-]?\d+\.\d{1,3}%"
_ACCOUNT_AMOUNT = re.compile(r"[+-]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?")
_ACCOUNT_PERCENT = re.compile(r"[+-]?(?:\d+(?:\.\d+)?|\.\d+)%")
_OVERVIEW_LABELS = {
    "market_value": ("总市值", "持仓市值", "证券市值"),
    "position_pct": ("仓位",),
    "floating_pnl": ("浮动盈亏",),
    "available_cash": ("可用资金", "可用金额", "可用"),
    "withdrawable_cash": ("可取资金", "可取金额", "可取"),
}
_OVERVIEW_BOUNDARIES = ("总资产", "当日参考盈亏", "当日盈亏")
_HEADINGS = {
    "symbol": {"证券代码", "股票代码", "代码", "证券名称/代码", "名称代码"},
    "quantity": {"持仓数量", "持有数量", "股票余额", "股份余额", "证券余额", "证券数量", "持仓股数", "当前持仓", "总数量", "持仓"},
    "cost_price": {"摊薄成本价", "摊薄成本", "参考成本", "参考成本价", "成本价格", "持仓成本价", "成本价", "成本"},
    "market_price": {"最新价", "当前价", "现价", "市价"},
}

_WINDOWS_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$null = [Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType=WindowsRuntime]
$languages = [Windows.Media.Ocr.OcrEngine]::AvailableRecognizerLanguages
$language = @($languages | Where-Object { $_.LanguageTag -like 'zh-Hans*' } | Select-Object -First 1)[0]
if (!$language) { $language = @($languages | Select-Object -First 1)[0] }
if (!$language) { throw 'No installed Windows OCR language' }
if ($env:TSP_HOLDINGS_OCR_PROBE -eq '1') { [Console]::WriteLine($language.LanguageTag); exit 0 }
$null = [Windows.Storage.Streams.InMemoryRandomAccessStream, Windows.Storage.Streams, ContentType=WindowsRuntime]
$null = [Windows.Storage.Streams.DataWriter, Windows.Storage.Streams, ContentType=WindowsRuntime]
$null = [Windows.Graphics.Imaging.BitmapDecoder, Windows.Graphics.Imaging, ContentType=WindowsRuntime]
$null = [Windows.Graphics.Imaging.SoftwareBitmap, Windows.Graphics.Imaging, ContentType=WindowsRuntime]
$taskMethod = [System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and $_.IsGenericMethod -and $_.GetParameters().Count -eq 1 -and
    $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
} | Select-Object -First 1
function Receive-WinRt($op, [Type] $type) {
    $task = $taskMethod.MakeGenericMethod($type).Invoke($null, @($op))
    return $task.GetAwaiter().GetResult()
}
$imageBytes = [Convert]::FromBase64String([Console]::In.ReadToEnd())
$stream = [Windows.Storage.Streams.InMemoryRandomAccessStream]::new()
$writer = [Windows.Storage.Streams.DataWriter]::new($stream)
$writer.WriteBytes($imageBytes)
$null = Receive-WinRt ($writer.StoreAsync()) ([uint32])
$null = $writer.DetachStream()
$stream.Seek(0)
$decoder = Receive-WinRt ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
$bitmap = Receive-WinRt ($decoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
$engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromLanguage($language)
$result = Receive-WinRt ($engine.RecognizeAsync($bitmap)) ([Windows.Media.Ocr.OcrResult, Windows.Foundation, ContentType=WindowsRuntime])
$words = @(foreach ($line in $result.Lines) {
    foreach ($word in $line.Words) {
        $rect = $word.BoundingRect
        @{ text = $word.Text; x = $rect.X; y = $rect.Y; w = $rect.Width; h = $rect.Height }
    }
})
[Console]::WriteLine((ConvertTo-Json -Compress -Depth 4 -InputObject $words))
"""


@dataclass(frozen=True)
class Word:
    text: str
    x: float
    y: float
    w: float
    h: float

    @property
    def center_x(self) -> float:
        return self.x + self.w / 2

    @property
    def center_y(self) -> float:
        return self.y + self.h / 2


def _windows_command(data: bytes | None) -> str:
    env = {**os.environ, "TSP_HOLDINGS_OCR_PROBE": "1" if data is None else "0"}
    command = base64.b64encode(_WINDOWS_SCRIPT.encode("utf-16-le")).decode("ascii")
    windows = Path(os.environ.get("SYSTEMROOT", r"C:\Windows"))
    powershell = windows / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
    try:
        result = subprocess.run(
            [str(powershell), "-NoProfile", "-NonInteractive", "-EncodedCommand", command],
            input=base64.b64encode(data or b""), capture_output=True, env=env,
            timeout=25 if data is not None else 8, check=True,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise RuntimeError("Windows 本机 OCR 未就绪，请检查系统 OCR 语言包") from exc
    return result.stdout.decode("utf-8").strip()


@lru_cache(maxsize=1)
def _local_engine() -> str:
    if os.name == "nt":
        try:
            if _windows_command(None):
                return "windows_ocr"
        except RuntimeError:
            pass
    return "tesseract" if get_ocr_provider().available() else ""


def ocr_status() -> dict:
    provider = _local_engine()
    return {"provider": provider, "available": bool(provider)}


def _prepare(data: bytes, max_edge: int | None = 2400) -> Image.Image:
    try:
        with Image.open(BytesIO(data)) as raw:
            if raw.format not in _FORMATS:
                raise ValueError("请上传 PNG、JPG、WebP 或 BMP 图片")
            if raw.width * raw.height > _MAX_PIXELS:
                raise ValueError("图片分辨率过高，请裁剪后重试")
            image = ImageOps.exif_transpose(raw).convert("L")
    except (Image.DecompressionBombError, UnidentifiedImageError, OSError) as exc:
        raise ValueError("无法读取图片，请上传清晰的持仓截图") from exc
    if max_edge is not None:
        image.thumbnail((max_edge, max_edge), Image.Resampling.LANCZOS)
    if sum(image.resize((16, 16)).getdata()) < 100 * 256:
        image = ImageOps.invert(image)
    return ImageEnhance.Contrast(image).enhance(1.25)


def _words(image: Image.Image, engine: str) -> list[Word]:
    if engine == "windows_ocr":
        buffer = BytesIO()
        image.save(buffer, "PNG")
        return [Word(**row) for row in json.loads(_windows_command(buffer.getvalue()))]

    import pytesseract

    languages = set(pytesseract.get_languages(config=""))
    lang = "+".join(item for item in ("chi_sim", "eng") if item in languages)
    if not lang:
        raise RuntimeError("Tesseract 缺少中文或英文 OCR 语言包")
    result = pytesseract.image_to_data(image, lang=lang, config="--psm 11", output_type=pytesseract.Output.DICT, timeout=25)
    return [Word(text.strip(), x, y, w, h) for text, x, y, w, h in zip(
        result["text"], result["left"], result["top"], result["width"], result["height"], strict=True,
    ) if text.strip()]


def _read_lines(words: list[Word]) -> list[list[Word]]:
    lines: list[list[Word]] = []
    punctuation = {".", "·", ",", "．", "，", "-", "−", "—", "–"}
    for word in sorted((item for item in words if item.text not in punctuation), key=lambda item: item.center_y):
        if not lines or abs(word.center_y - lines[-1][0].center_y) > max(3.0, min(word.h, lines[-1][0].h) * 0.55):
            lines.append([])
        lines[-1].append(word)
    for word in (item for item in words if item.text in punctuation):
        line = min(lines, key=lambda group: abs(group[0].center_y - word.center_y), default=None)
        if line and abs(word.center_y - line[0].center_y) < line[0].h * 0.65:
            line.append(word)
    return [sorted(line, key=lambda item: item.x) for line in lines]


def _header(line: list[Word]) -> dict[float, str]:
    # Include unrecognized headers as column boundaries, so 可用 or 市值 cannot fill 持仓数量.
    groups: list[list[Word]] = []
    for word in line:
        if not groups or word.x - (groups[-1][-1].x + groups[-1][-1].w) > max(9, word.h * 0.6):
            groups.append([])
        groups[-1].append(word)
    columns: dict[float, str] = {}
    for group in groups:
        text = unicodedata.normalize("NFKC", "".join(item.text for item in group)).replace(" ", "")
        field = next((key for key, aliases in _HEADINGS.items() if text in aliases), "")
        columns[(group[0].x + group[-1].x + group[-1].w) / 2] = field
    return columns if "quantity" in columns.values() else {}


def _value(text: str, integer: bool = False) -> int | float | None:
    text = unicodedata.normalize("NFKC", text).replace(" ", "").replace("·", ".").replace("−", "-")
    if not _NUMBER.fullmatch(text):
        return None
    text = text.replace(",", "")
    if integer:
        return int(text) if text.isdigit() and len(text) <= 12 else None
    # Local OCR can omit decimal points even when all digits were read correctly.
    return float(text) if "." in text and len(text) <= 18 else None


def _compact(line: list[Word]) -> str:
    return unicodedata.normalize("NFKC", "".join(word.text for word in line)).replace(" ", "")


def _mobile_numeric(words: list[Word]) -> str:
    return _compact(sorted(words, key=lambda word: word.x)).translate(str.maketrans("一−—–·", "----."))


def _mobile_daily_rate(words: list[Word]) -> float | None:
    text = _mobile_numeric(words)
    return _value(text[:-1].removeprefix("+")) if re.fullmatch(_DISPLAYED_RATE, text) else None


def _label_x(line: list[Word], label: str) -> float | None:
    start = _compact(line).find(label)
    if start < 0:
        return None
    for word in line:
        start -= len(_compact([word]))
        if start < 0:
            return word.x
    return None


def _text_span(line: list[Word], start: int, end: int) -> tuple[float, float] | None:
    offset = 0
    selected = []
    for word in line:
        word_text = _compact([word])
        word_end = offset + len(word_text)
        if offset < end and word_end > start:
            # OCR may emit adjacent THS labels as one token. Its bounding box spans
            # the whole token, so apportion a substring's box by its character span.
            # These overview labels are CJK text, whose glyph widths are close enough
            # for column separation; ambiguous spans are still constrained by neighbors.
            local_start = max(start, offset) - offset
            local_end = min(end, word_end) - offset
            char_count = max(1, len(word_text))
            selected.append((
                word.x + word.w * local_start / char_count,
                word.x + word.w * local_end / char_count,
            ))
        offset = word_end
    if not selected:
        return None
    return min(left for left, _ in selected), max(right for _, right in selected)


def _overview_occurrences(line: list[Word]) -> list[tuple[str | None, float, float]]:
    text = _compact(line)
    matches: list[tuple[int, int, str | None]] = []
    for field, aliases in _OVERVIEW_LABELS.items():
        for alias in aliases:
            start = 0
            while (start := text.find(alias, start)) >= 0:
                matches.append((start, len(alias), field))
                start += 1
    for alias in _OVERVIEW_BOUNDARIES:
        start = 0
        while (start := text.find(alias, start)) >= 0:
            matches.append((start, len(alias), None))
            start += 1

    occurrences: list[tuple[str | None, float, float]] = []
    occupied: list[tuple[int, int]] = []
    for start, length, field in sorted(matches, key=lambda item: (item[0], -item[1])):
        end = start + length
        if any(start < right and end > left for left, right in occupied):
            continue
        span = _text_span(line, start, end)
        if span is None:
            continue
        occupied.append((start, end))
        occurrences.append((field, *span))
    return occurrences


def _number_groups(line: list[Word]) -> list[list[Word]]:
    groups: list[list[Word]] = []
    for word in sorted(line, key=lambda item: item.x):
        if not groups or word.x - (groups[-1][-1].x + groups[-1][-1].w) > max(9, word.h * 0.6):
            groups.append([])
        groups[-1].append(word)
    return groups


def _overview_number(words: list[Word], field: str) -> float | None:
    text = _mobile_numeric(words).replace("￥", "").replace("¥", "").removesuffix("元")
    if field == "position_pct":
        if not _ACCOUNT_PERCENT.fullmatch(text):
            return None
        text = text[:-1]
    elif not _ACCOUNT_AMOUNT.fullmatch(text):
        return None
    text = text.replace(",", "")
    return float(text) if len(text) <= 20 else None


OverviewReader = Callable[[str, float, float, float, float], float | None]


def _read_overview_fields(
    words: list[Word], read_cell: OverviewReader | None = None,
) -> dict[str, float]:
    """Read labeled account cards without looking below the holdings table header."""
    lines = _read_lines(words)
    occurrences_by_line = [_overview_occurrences(line) for line in lines]
    result: dict[str, float] = {}
    for index, labels in enumerate(occurrences_by_line):
        fields = [label for label in labels if label[0] is not None]
        if not fields:
            continue
        anchors = sorted((left + right) / 2 for _, left, right in labels)
        height = max(word.h for word in lines[index])
        top = min(word.y for word in lines[index])
        bottom = max(word.y + word.h for word in lines[index])
        for field, left, right in fields:
            if field in result:
                continue
            cash_field = field in {"available_cash", "withdrawable_cash"}
            anchor = (left + right) / 2
            siblings = [value for value in anchors if abs(value - anchor) > 0.5]
            x_min = (
                max((value + anchor) / 2 for value in siblings if value < anchor)
                if any(value < anchor for value in siblings)
                else float("-inf")
            )
            x_max = (
                min((value + anchor) / 2 for value in siblings if value > anchor)
                if any(value > anchor for value in siblings)
                else float("inf")
            )

            if read_cell and not cash_field:
                width = right - left
                reread = None
                if field == "position_pct":
                    # The compact position badge puts the percentage just to the right of its label.
                    reread = read_cell(field, left + width * 0.57, max(0, top - height * 0.67),
                                       right + width * 1.86, bottom + height * 0.5)
                elif field == "floating_pnl":
                    # Read signs and thousands digits together within the label's column.
                    reread = read_cell(field, max(x_min, left - width * 0.15), bottom + height * 0.4,
                                       min(x_max, right + width * 0.8), bottom + height * 3.1)
                if reread is not None:
                    result[field] = reread
                    continue

            for row_index in range(index, min(len(lines), index + 4)):
                if (cash_field or field in {"position_pct", "floating_pnl"}) and row_index > index and occurrences_by_line[row_index]:
                    break
                candidates = []
                for group in _number_groups(lines[row_index]):
                    center_x = sum(word.center_x for word in group) / len(group)
                    center_y = sum(word.center_y for word in group) / len(group)
                    if not x_min <= center_x <= x_max:
                        continue
                    if row_index == index:
                        # Same-line amounts must follow the label, never overlap it.
                        if center_x <= right:
                            continue
                    elif not bottom < center_y <= bottom + max(height * 10, 240):
                        continue
                    value = _overview_number(group, field)
                    if value is not None:
                        candidates.append((abs(center_x - anchor), center_y, value))
                if candidates:
                    result[field] = min(candidates, key=lambda item: (item[0], item[1]))[2]
                    break
            if cash_field and field not in result and read_cell:
                # Mobile cash amounts can be much wider than their two-character labels.
                # Prefer the complete amount from the original row before trying a crop.
                width = right - left
                reread = read_cell(field, max(x_min, left - width * 0.15), bottom + height * 0.4,
                                   min(x_max, right + width * 2), bottom + height * 3.1)
                if reread is not None:
                    result[field] = reread
    return result


def _read_account_totals(words: list[Word]) -> dict[str, float]:
    for line in _read_lines(words):
        daily_x = _label_x(line, "当日参考盈亏")
        if daily_x is None:
            continue
        floating_x = _label_x(line, "浮动盈亏")
        equity_x = _label_x(line, "总资产")
        height = max(word.h for word in line)
        bottom = max(word.y + word.h for word in line)
        # Amount and percentage have different font sizes and baselines in the app.
        # Read around their common row without discarding decimal points or minus signs.
        amount_words = [word for word in words if bottom < word.center_y < bottom + height * 2.4]
        right = _mobile_numeric([word for word in amount_words if word.center_x >= daily_x - height / 4])
        daily = re.fullmatch(rf"(?P<amount>{_MONEY})(?P<rate>{_DISPLAYED_RATE})?", right)
        totals: dict[str, float] = {}
        if daily:
            totals["daily_pnl"] = float(daily["amount"].replace(",", ""))
            if daily["rate"]:
                totals["daily_return_pct"] = float(daily["rate"][:-1])
        elif re.fullmatch(_DISPLAYED_RATE, right):
            totals["daily_return_pct"] = float(right[:-1])
        if floating_x is not None and floating_x < daily_x and (equity_x is not None or line[0].x < floating_x):
            left = _mobile_numeric([word for word in amount_words if word.center_x < floating_x - height / 4])
            if re.fullmatch(_MONEY, left):
                equity = float(left.replace(",", ""))
                if equity >= 0:
                    totals["equity"] = equity
        return totals
    return {}


def _mobile_columns(lines: list[list[Word]]) -> tuple[int, float, float] | None:
    for index, line in enumerate(lines):
        text = _compact(line)
        if not re.search(r"市值.*当日盈亏.*成本[/／]?现价", text):
            continue
        # Header order and a margin keep amount/percent cells out of the price column.
        before_daily = text.index("当日盈亏")
        before_cost = text.index("成本")
        offset = 0
        starts = []
        for word in line:
            end = offset + len(_compact([word]))
            if offset <= before_daily < end or offset <= before_cost < end:
                starts.append(word.x)
            offset = end
        if len(starts) == 2:
            height = max(word.h for word in line)
            return index, starts[0] - height, starts[1] - height
    return None


def _mobile_symbol(name: str, names: dict[str, str]) -> str:
    exact = {symbol for symbol, candidate in names.items() if name == candidate}
    if not exact and re.match(r"^[NC](?=[\u3400-\u9fff])", name):
        exact = {symbol for symbol, candidate in names.items() if name[1:] == candidate}
    if exact:
        return exact.pop() if len(exact) == 1 else ""
    # Some mobile fund abbreviations omit characters before ETF. Only use a unique local hit.
    if not re.fullmatch(r"[\u3400-\u9fff]{4,}", name):
        return ""
    pattern = re.compile(".*".join(map(re.escape, name)))
    funds = {symbol for symbol, candidate in names.items() if "ETF" in candidate.upper()
             and candidate.startswith(name[:2]) and pattern.match(candidate.upper().split("ETF", 1)[0])}
    if not funds:
        # Mobile sometimes places the fund company before the abbreviated benchmark.
        sponsor, product = name[:2], re.compile(".*".join(map(re.escape, name[2:])))
        funds = {symbol for symbol, candidate in names.items() if "ETF" in candidate.upper()
                 and candidate.upper().split("ETF", 1)[1] == sponsor
                 and product.match(candidate.upper().split("ETF", 1)[0])}
    return funds.pop() if len(funds) == 1 else ""


def _quantity_from_value(value: float | None, price: float | None) -> int | None:
    if value is None or value <= 0 or price is None or price <= 0:
        return None
    marked_value = Decimal(str(value))
    marked_price = Decimal(str(price))
    half_cent = Decimal("0.005")
    lower = ((marked_value - half_cent) / marked_price).to_integral_value(rounding=ROUND_CEILING)
    upper = ((marked_value + half_cent) / marked_price).to_integral_value(rounding=ROUND_FLOOR)
    return int(lower) if lower == upper and 0 < lower <= 1_000_000_000 else None


@dataclass(frozen=True)
class _MobileRow:
    name: str
    top: float
    cost: float | None
    daily_pnl: float | None
    bottom: float | None = None
    price: float | None = None
    value: float | None = None
    daily_return_pct: float | None = None


def _mobile_holdings(
    lines: list[list[Word]], header: tuple[int, float, float], names: dict[str, str],
    read_band: Callable[[float, float, float], list[Word]] | None,
) -> dict:
    index, left, right = header
    middle = (left + right) / 2
    pairs: list[_MobileRow] = []
    table_lines = [lines[index]]
    previous = None
    for line in lines[index + 1:]:
        text = _compact(line)
        if "清仓股票" in text or "持仓管理" in text:
            break
        table_lines.append(line)
        left_cell = _compact([word for word in line if word.center_x < left])
        price = _value(_compact([word for word in line if word.center_x > right]))
        daily_cell = [word for word in line if left < word.center_x < middle]
        if re.fullmatch(r"[A-Za-z0-9*\u3400-\u9fff]{2,30}", left_cell) and re.search(r"[\u3400-\u9fff]", left_cell):
            if previous:
                pairs.append(previous)
            daily_pnl = _value(_mobile_numeric(daily_cell).removeprefix("+"))
            previous = _MobileRow(left_cell, line[0].center_y, price, daily_pnl)
        elif previous and left_cell:
            if 0 < line[0].center_y - previous.top <= 2.8 * max(word.h for word in line):
                previous = replace(previous, bottom=line[0].center_y, price=price, value=_value(left_cell),
                                   daily_return_pct=_mobile_daily_rate(daily_cell))
            pairs.append(previous)
            previous = None
    if previous:
        pairs.append(previous)

    extra_prices: list[tuple[float, float]] = []
    if read_band and any(row.value not in (0, None) and (row.cost is None or row.price is None) for row in pairs):
        band_height = max(word.h for word in lines[index])
        band = read_band(right + band_height, pairs[0].top - band_height, (pairs[-1].bottom or pairs[-1].top) + band_height)
        for line in _read_lines(band):
            price = _value(_compact(line))
            if price is not None:
                extra_prices.append((line[0].center_y, price))

    def price_at(y: float) -> float | None:
        closest = min(extra_prices, key=lambda item: abs(item[0] - y), default=None)
        return closest[1] if closest and abs(closest[0] - y) <= max(word.h for word in lines[index]) / 2 else None

    rows = []
    closed_candidates = []
    for row in pairs:
        symbol = _mobile_symbol(row.name, names)
        if row.value == 0:
            closed_candidates.append({"symbol": symbol, "name": row.name, "daily_pnl": row.daily_pnl,
                                      "daily_return_pct": row.daily_return_pct})
            continue
        cost = row.cost if row.cost is not None else price_at(row.top)
        price = price_at(row.bottom) if row.price is None and row.bottom is not None else row.price
        rows.append({"symbol": symbol, "name": row.name, "quantity": _quantity_from_value(row.value, price),
                     "cost_price": cost, "market_price": price})
    warnings = []
    if closed_candidates:
        warnings.append(f"发现 {len(closed_candidates)} 行零市值，请核对是否为当日清仓。")
    if any(not row["symbol"] for row in rows + closed_candidates):
        warnings.append("本地证券目录未能唯一匹配部分简称，请补填证券代码。")
    if any(row["quantity"] is None for row in rows):
        warnings.append("部分股数无法从市值与现价唯一推算，请按券商显示补填。")
    return {"rows": rows, "closed_candidates": closed_candidates, "layout": "ths_mobile", "warnings": warnings,
            "text": "\n".join(" ".join(word.text for word in line) for line in table_lines)}


def parse_holdings(
    words: list[Word], data_dir: Path | None = None,
    *, read_band: Callable[[float, float, float], list[Word]] | None = None,
    read_cell: OverviewReader | None = None,
) -> dict:
    lines = _read_lines(words)
    text = "\n".join(" ".join(word.text for word in line) for line in lines)
    codes, names = build_instrument_lookups(data_dir) if data_dir else ({}, {})
    mobile_header = _mobile_columns(lines)
    if mobile_header:
        result = _mobile_holdings(lines, mobile_header, names, read_band)
        overview_limit = lines[mobile_header[0]][0].y
        overview_words = [word for word in words if word.y < overview_limit]
        account_summary = _read_account_totals(overview_words)
        account_summary.update(_read_overview_fields(overview_words, read_cell))
        original_summary_keys = {"equity", "daily_pnl", "daily_return_pct"}
        if read_band and len(original_summary_keys.intersection(account_summary)) < 3:
            for line in lines[:mobile_header[0]]:
                if "当日参考盈亏" not in _compact(line):
                    continue
                height = max(word.h for word in line)
                top = min(word.y for word in line)
                recovered = read_band(0, max(0, top - height), min(overview_limit, top + height * 3.8))
                account_summary = {
                    **_read_account_totals(recovered), **_read_overview_fields(recovered), **account_summary,
                }
                break
        if account_summary:
            result["account_summary"] = account_summary
        return result
    columns: dict[float, str] = {}
    candidates = []
    for line in lines:
        header = _header(line)
        if header:
            columns = header
            continue
        cells: dict[str, list[str]] = {}
        for word in line:
            if columns:
                nearest = min(columns, key=lambda x: abs(word.center_x - x))
                cells.setdefault(columns[nearest], []).append(word.text)
        if "symbol" in cells:
            code_text = "".join(cells["symbol"])
        else:
            quantity_column = next((x for x, field in columns.items() if field == "quantity"), float("inf"))
            code_text = " ".join(item.text for item in line if item.center_x < quantity_column)
        found = list(_CODE.finditer(code_text))
        if len(found) != 1:
            continue
        code, exchange = found[0].groups()
        candidates.append({
            "symbol": f"{code}.{exchange.upper()}" if exchange else codes.get(code, code),
            "name": names.get(codes.get(code, ""), ""),
            "quantity": _value(" ".join(cells.get("quantity", [])), integer=True),
            "cost_price": _value(" ".join(cells.get("cost_price", []))),
            "market_price": _value(" ".join(cells.get("market_price", []))),
        })
    if not candidates and text:
        candidates = [{"symbol": codes.get(code, code), "name": names.get(codes.get(code, ""), ""),
                       "quantity": None, "cost_price": None, "market_price": None} for code in extract_codes(text)]
    counts = Counter(row["symbol"] for row in candidates)
    result = {}
    for row in candidates:
        if counts[row["symbol"]] > 1:
            row.update(quantity=None, cost_price=None, market_price=None)
        result[row["symbol"]] = row
    outcome = {"text": text, "rows": list(result.values())}
    table_index = next((i for i, line in enumerate(lines) if _header(line)), len(lines))
    if table_index < len(lines):
        overview_words = [word for word in words if word.y < lines[table_index][0].y]
        account_summary = _read_account_totals(overview_words)
        account_summary.update(_read_overview_fields(overview_words, read_cell))
        if account_summary:
            outcome["account_summary"] = account_summary
    return outcome


def recognize_image(data: bytes, data_dir: Path | None = None) -> dict:
    engine = _local_engine()
    if not engine:
        raise RuntimeError("本机 OCR 不可用，请启用 Windows OCR 语言包或安装 Tesseract 后重启面板")
    image = _prepare(data)

    @lru_cache(maxsize=1)
    def full_image() -> Image.Image:
        return _prepare(data, max_edge=None)

    def read_band(left: float, top: float, bottom: float) -> list[Word]:
        full = full_image()
        scale = full.height / image.height
        x0, y0, y1 = round(left * scale), max(0, round(top * scale)), min(full.height, round(bottom * scale))
        if x0 >= full.width or y1 <= y0:
            return []
        band = full.crop((x0, y0, full.width, y1))
        band.thumbnail((2400, 2400), Image.Resampling.LANCZOS)
        factor = (y1 - y0) / band.height
        try:
            return [Word(word.text, (x0 + word.x * factor) / scale, (y0 + word.y * factor) / scale,
                         word.w * factor / scale, word.h * factor / scale) for word in _words(band, engine)]
        except (RuntimeError, ValueError, OSError):
            return []

    def read_cell(field: str, left: float, top: float, right: float, bottom: float) -> float | None:
        full = full_image()
        x_scale, y_scale = full.width / image.width, full.height / image.height
        box = (
            max(0, round(left * x_scale)), max(0, round(top * y_scale)),
            min(full.width, round(right * x_scale)), min(full.height, round(bottom * y_scale)),
        )
        if box[2] <= box[0] or box[3] <= box[1]:
            return None
        cell = full.crop(box)
        if field == "position_pct":
            cell = cell.resize((cell.width * 3, cell.height * 3), Image.Resampling.LANCZOS)
        cell.thumbnail((1800, 800), Image.Resampling.LANCZOS)
        cell = ImageOps.expand(cell, border=10, fill=255)
        try:
            recognized = _words(cell, engine)
        except (RuntimeError, ValueError, OSError):
            return None
        if field == "position_pct":
            text = re.sub(r"^[\u3400-\u9fff]+", "", _mobile_numeric(recognized))
            return float(text[:-1]) if _ACCOUNT_PERCENT.fullmatch(text) and len(text) <= 14 else None
        return _overview_number(recognized, field)

    try:
        return parse_holdings(_words(image, engine), data_dir, read_band=read_band, read_cell=read_cell)
    except (RuntimeError, ValueError, KeyError, TypeError) as exc:
        raise RuntimeError("本机 OCR 识别失败，请裁剪持仓区域后重试或手动录入") from exc
