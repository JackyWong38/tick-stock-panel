"""Local holdings screenshot OCR. Uncertain cells stay blank for confirmation."""
from __future__ import annotations

import base64
import json
import os
import re
import subprocess
import unicodedata
from collections import Counter
from dataclasses import dataclass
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


def _prepare(data: bytes) -> Image.Image:
    try:
        with Image.open(BytesIO(data)) as raw:
            if raw.format not in _FORMATS:
                raise ValueError("请上传 PNG、JPG、WebP 或 BMP 图片")
            if raw.width * raw.height > _MAX_PIXELS:
                raise ValueError("图片分辨率过高，请裁剪后重试")
            image = ImageOps.exif_transpose(raw).convert("L")
    except (Image.DecompressionBombError, UnidentifiedImageError, OSError) as exc:
        raise ValueError("无法读取图片，请上传清晰的持仓截图") from exc
    image.thumbnail((2400, 2400), Image.Resampling.LANCZOS)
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
    punctuation = {".", "·", ",", "．", "，", "-", "−"}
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


def parse_holdings(words: list[Word], data_dir: Path | None = None) -> dict:
    lines = _read_lines(words)
    text = "\n".join(" ".join(word.text for word in line) for line in lines)
    codes, names = build_instrument_lookups(data_dir) if data_dir else ({}, {})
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
    return {"text": text, "rows": list(result.values())}


def recognize_image(data: bytes, data_dir: Path | None = None) -> dict:
    engine = _local_engine()
    if not engine:
        raise RuntimeError("本机 OCR 不可用，请启用 Windows OCR 语言包或安装 Tesseract 后重启面板")
    image = _prepare(data)
    try:
        return parse_holdings(_words(image, engine), data_dir)
    except (RuntimeError, ValueError, KeyError, TypeError) as exc:
        raise RuntimeError("本机 OCR 识别失败，请裁剪持仓区域后重试或手动录入") from exc
