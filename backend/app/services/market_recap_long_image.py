"""Render a structured market recap as a compact, Chinese-friendly PNG."""
from __future__ import annotations

import re
from io import BytesIO
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageFont

_WIDTH = 1160
_MAX_HEIGHT = 20_000
_MAX_TEXT_CHARS = 24_000
_MAX_METRICS = 12
_MAX_SECTIONS = 20
_MAX_ROWS = 160
_MAX_COLUMNS = 8

_BG = "#FFFFFF"
_INK = "#202F40"
_MUTED = "#718096"
_BLUE = "#356C9B"
_UP = "#C7444B"
_DOWN = "#16835E"
_TABLE_HEAD = "#EAF0F5"

_REGULAR_FONTS = (
    "C:/Windows/Fonts/msyh.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
    "/usr/share/fonts/truetype/arphic/ukai.ttc",
    "/System/Library/Fonts/PingFang.ttc",
)
_BOLD_FONTS = (
    "C:/Windows/Fonts/msyhbd.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc",
    "/usr/share/fonts/truetype/noto/NotoSansCJK-Bold.ttc",
    "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
)


def _load_font(size: int, candidates: tuple[str, ...]) -> ImageFont.FreeTypeFont | None:
    for path in candidates:
        if not Path(path).is_file():
            continue
        try:
            return ImageFont.truetype(path, size=size)
        except OSError:
            continue
    return None


def _load_fonts() -> dict[str, ImageFont.FreeTypeFont]:
    regular_sizes = {16, 17, 19, 21, 25, 29, 40}
    regular = {
        size: _load_font(size, _REGULAR_FONTS)
        for size in regular_sizes
    }
    if any(font is None for font in regular.values()):
        raise RuntimeError(
            "无法生成中文复盘图片：未找到可用的中文字体。请安装 Microsoft YaHei、"
            "Noto Sans CJK 或文泉驿正黑字体后重试。"
        )
    bold_candidates = _BOLD_FONTS + _REGULAR_FONTS
    bold = {size: _load_font(size, bold_candidates) for size in (17, 19, 25, 29, 40)}
    return {
        **{f"r{size}": font for size, font in regular.items() if font is not None},
        **{f"b{size}": font for size, font in bold.items() if font is not None},
    }


class _TextBudget:
    def __init__(self) -> None:
        self.remaining = _MAX_TEXT_CHARS
        self.truncated = False

    def take(self, value: Any, limit: int, fallback: str = "") -> str:
        if not isinstance(value, (str, int, float)):
            return fallback
        text = str(value).replace("\r\n", "\n").replace("\r", "\n")
        text = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", " ", text).strip()
        if not text:
            return fallback
        allowed = min(limit, self.remaining)
        if allowed <= 0:
            self.truncated = True
            return ""
        if len(text) > allowed:
            text = text[: max(0, allowed - 1)] + "…"
            self.truncated = True
        self.remaining -= len(text)
        return text


def _normalize_report(report: dict) -> tuple[dict, bool]:
    data = report if isinstance(report, dict) else {}
    budget = _TextBudget()
    normalized: dict[str, Any] = {
        "as_of": budget.take(data.get("as_of"), 100, "日期未提供"),
        "summary": budget.take(data.get("summary"), 1_500, "暂无摘要内容"),
        "ai_status": data.get("ai_status") if data.get("ai_status") in ("generated", "unavailable")
        else "unavailable",
        "metrics": [],
        "sections": [],
    }

    metrics = data.get("metrics")
    if isinstance(metrics, list):
        for item in metrics[:_MAX_METRICS]:
            if not isinstance(item, dict):
                continue
            tone = item.get("tone")
            normalized["metrics"].append({
                "label": budget.take(item.get("label"), 100, "未命名指标"),
                "value": budget.take(item.get("value"), 180, "—"),
                "detail": budget.take(item.get("detail"), 240),
                "tone": tone if tone in ("up", "down", "neutral") else "neutral",
            })

    rows_left = _MAX_ROWS
    sections = data.get("sections")
    if isinstance(sections, list):
        for index, item in enumerate(sections[:_MAX_SECTIONS], 1):
            if not isinstance(item, dict):
                continue
            section: dict[str, Any] = {
                "title": budget.take(item.get("title"), 120, f"复盘要点 {index}"),
                "paragraphs": [],
                "column_titles": [],
                "rows": [],
                "note": budget.take(item.get("note"), 800),
            }
            paragraphs = item.get("paragraphs")
            if isinstance(paragraphs, list):
                for paragraph in paragraphs[:16]:
                    text = budget.take(paragraph, 1_500)
                    if text:
                        section["paragraphs"].append(text)

            titles = item.get("column_titles")
            if isinstance(titles, list):
                section["column_titles"] = [
                    budget.take(title, 100, f"字段 {column + 1}")
                    for column, title in enumerate(titles[:_MAX_COLUMNS])
                ]

            raw_rows = item.get("rows")
            if isinstance(raw_rows, list):
                for row in raw_rows[:rows_left]:
                    if not isinstance(row, (list, tuple)):
                        continue
                    section["rows"].append([
                        budget.take(cell, 240, "—")
                        for cell in row[:_MAX_COLUMNS]
                    ])
                    rows_left -= 1
                    if rows_left <= 0:
                        budget.truncated = True
                        break
            normalized["sections"].append(section)
            if rows_left <= 0 or budget.remaining <= 0:
                break
    return normalized, budget.truncated


def _wrap_text(
    draw: ImageDraw.ImageDraw,
    text: str,
    font: ImageFont.FreeTypeFont,
    max_width: int,
    max_lines: int | None = None,
) -> tuple[list[str], bool]:
    lines: list[str] = []
    for paragraph in text.split("\n") or [""]:
        if not paragraph:
            lines.append("")
            continue
        line = ""
        for token in re.findall(r"[+−-]?\d+(?:[.,]\d+)*(?:%|x)?|.", paragraph):
            candidate = line + token
            if line and draw.textlength(candidate, font=font) > max_width:
                lines.append(line.rstrip())
                line = token.lstrip()
            else:
                line = candidate
        lines.append(line.rstrip())

    clipped = max_lines is not None and len(lines) > max_lines
    if clipped:
        lines = lines[:max_lines]
        lines[-1] = lines[-1].rstrip("…") + "…"
    return lines, clipped


def _draw_wrapped(
    draw: ImageDraw.ImageDraw,
    text: str,
    xy: tuple[int, int],
    font: ImageFont.FreeTypeFont,
    fill: str,
    width: int,
    line_height: int,
    max_lines: int | None = None,
) -> tuple[int, bool]:
    x, y = xy
    lines, clipped = _wrap_text(draw, text, font, width, max_lines)
    for line in lines:
        draw.text((x, y), line, font=font, fill=fill)
        y += line_height
    return y, clipped


def _content_color(text: str) -> str:
    up = bool(
        re.search(r"(?:^|\s)[+＋]\s*\d", text)
        or re.search(r"上涨|走强|流入|回升|涨幅|收红|改善|增强|红盘", text)
    )
    down = bool(
        re.search(r"(?:^|\s)[-−]\s*\d", text)
        or re.search(r"下跌|走弱|流出|回落|跌幅|收绿|减弱|转弱|绿盘", text)
    )
    if re.search(r"涨跌互现|分化", text):
        up = down = True
    if up != down:
        return _UP if up else _DOWN
    return _INK


def _gradient_header(draw: ImageDraw.ImageDraw, height: int) -> None:
    start = (63, 24, 43)
    end = (20, 42, 65)
    for x in range(_WIDTH):
        ratio = x / max(1, _WIDTH - 1)
        color = tuple(
            round(left + (right - left) * ratio)
            for left, right in zip(start, end, strict=True)
        )
        draw.line((x, 0, x, height), fill=color)
    draw.line((0, height, _WIDTH, height), fill="#C5D0DA", width=1)


def _draw_table(
    draw: ImageDraw.ImageDraw,
    section: dict,
    y: int,
    fonts: dict[str, ImageFont.FreeTypeFont],
) -> tuple[int, bool]:
    rows = section["rows"]
    headers = list(section["column_titles"])
    column_count = min(
        _MAX_COLUMNS,
        max([len(headers), *(len(row) for row in rows)], default=0),
    )
    if column_count == 0:
        return y, False
    if not headers:
        headers = [f"字段 {column + 1}" for column in range(column_count)]
    headers.extend(f"字段 {column + 1}" for column in range(len(headers), column_count))
    if not rows:
        rows = [["暂无数据"] + ["—"] * (column_count - 1)]

    left, width = 48, _WIDTH - 96
    weights = []
    for column, title in enumerate(headers):
        sample = [title] + [row[column] for row in rows[:4] if column < len(row)]
        longest = max((draw.textlength(text, font=fonts["r17"]) for text in sample), default=80)
        weights.append(max(0.65, min(2.6, longest / 130)))
    widths = [int(width * weight / sum(weights)) for weight in weights]
    widths[-1] += width - sum(widths)

    header_cells = [
        _wrap_text(draw, title, fonts["b17"], max(24, widths[column] - 22), max_lines=4)
        for column, title in enumerate(headers)
    ]
    header_height = 16 + max((len(lines) for lines, _ in header_cells), default=1) * 21
    draw.rounded_rectangle((left, y, left + width, y + header_height), radius=7, fill=_TABLE_HEAD)
    x = left
    for column, (lines, _) in enumerate(header_cells):
        for line_index, line in enumerate(lines):
            draw.text((x + 11, y + 8 + line_index * 21), line, font=fonts["b17"], fill="#52677B")
        x += widths[column]
    y += header_height

    clipped = any(was_clipped for _, was_clipped in header_cells)
    line_height = 21
    for row_index, row in enumerate(rows):
        cells = list(row[:column_count]) + ["—"] * max(0, column_count - len(row))
        wrapped: list[list[str]] = []
        row_clipped = False
        for column, cell in enumerate(cells):
            lines, was_clipped = _wrap_text(
                draw, cell, fonts["r16"], max(24, widths[column] - 22), max_lines=8
            )
            wrapped.append(lines)
            row_clipped |= was_clipped
        clipped |= row_clipped
        row_height = max(34, max(map(len, wrapped), default=1) * line_height + 13)
        if row_index % 2 == 1:
            draw.rectangle((left, y, left + width, y + row_height), fill="#FAFBFC")
        x = left
        for column, lines in enumerate(wrapped):
            fill = _content_color(cells[column])
            for line_index, line in enumerate(lines):
                draw.text(
                    (x + 11, y + 8 + line_index * line_height),
                    line,
                    font=fonts["r16"],
                    fill=fill,
                )
            x += widths[column]
        y += row_height
        draw.line((left, y, left + width, y), fill="#E6EBF0", width=1)
    return y, clipped


def render_report(report: dict) -> bytes:
    """Render ``report`` into a PNG byte string suitable for webhook delivery."""
    data, input_truncated = _normalize_report(report)
    fonts = _load_fonts()
    metrics = data["metrics"]
    sections = data["sections"]
    row_count = sum(len(section["rows"]) for section in sections)
    text_count = len(data["summary"]) + sum(
        len(value)
        for section in sections
        for value in [section["title"], section["note"], *section["paragraphs"],
                      *section["column_titles"], *(cell for row in section["rows"] for cell in row)]
    )
    metric_rows = (len(metrics) + 3) // 4
    estimated_height = 2_800 + text_count + row_count * 50 + len(sections) * 140
    estimated_height += metric_rows * 200
    height = max(2_200, min(_MAX_HEIGHT, int(estimated_height)))
    image = Image.new("RGB", (_WIDTH, height), _BG)
    draw = ImageDraw.Draw(image)
    header_height = 196
    _gradient_header(draw, header_height)

    draw.text((48, 37), "盘后资金复盘与次日观察", font=fonts["b40"], fill="#FFFFFF")
    draw.text((50, 100), f"数据日期  {data['as_of']}", font=fonts["r19"], fill="#E2E8EF")
    status = "AI 复盘生成" if data["ai_status"] == "generated" else "AI 内容暂不可用"
    badge_width = int(draw.textlength(status, font=fonts["r17"])) + 32
    badge_x = _WIDTH - 48 - badge_width
    draw.rounded_rectangle((badge_x, 43, badge_x + badge_width, 79), radius=18, fill="#FFFFFF")
    draw.text((badge_x + 16, 52), status, font=fonts["r17"], fill="#30465B")
    draw.text((50, 157), "MARKET RECAP  ·  结构化盘面摘要", font=fonts["r16"], fill="#C8D2DE")

    left = 48
    content_width = _WIDTH - left * 2
    y = 224
    summary_lines, summary_clipped = _wrap_text(
        draw, data["summary"], fonts["r21"], content_width - 44, max_lines=8
    )
    summary_height = max(116, 67 + len(summary_lines) * 32)
    draw.rounded_rectangle(
        (left, y, _WIDTH - left, y + summary_height),
        radius=14,
        fill="#F5F8FB",
        outline="#E2E9F0",
        width=1,
    )
    draw.text((left + 22, y + 16), "市场摘要", font=fonts["b19"], fill=_BLUE)
    line_y = y + 50
    for line in summary_lines:
        draw.text((left + 22, line_y), line, font=fonts["r21"], fill=_INK)
        line_y += 32
    y += summary_height + 22

    truncated = input_truncated or summary_clipped
    if metrics:
        gap = 12
        card_width = (content_width - gap * 3) // 4
        for start in range(0, len(metrics), 4):
            cards = metrics[start:start + 4]
            prepared = []
            row_height = 150
            for metric in cards:
                label, clipped_label = _wrap_text(
                    draw, metric["label"], fonts["r16"], card_width - 28, max_lines=2
                )
                value, clipped_value = _wrap_text(
                    draw, metric["value"], fonts["b25"], card_width - 28, max_lines=2
                )
                detail, clipped_detail = _wrap_text(
                    draw, metric["detail"], fonts["r16"], card_width - 28, max_lines=3
                )
                row_height = max(row_height, 25 + len(label) * 22 + len(value) * 31 + len(detail) * 22 + 30)
                prepared.append((label, value, detail, metric["tone"], clipped_label or clipped_value or clipped_detail))
            column_offset = (4 - len(prepared)) // 2
            for column, (label, value, detail, tone, card_clipped) in enumerate(prepared):
                truncated |= card_clipped
                x = left + (column + column_offset) * (card_width + gap)
                draw.rounded_rectangle(
                    (x, y, x + card_width, y + row_height),
                    radius=12,
                    fill="#FFFFFF",
                    outline="#E2E9F0",
                    width=1,
                )
                text_y = y + 14
                for line in label:
                    draw.text((x + 14, text_y), line, font=fonts["r16"], fill=_MUTED)
                    text_y += 22
                tone_color = _UP if tone == "up" else _DOWN if tone == "down" else _INK
                for line in value:
                    draw.text((x + 14, text_y), line, font=fonts["b25"], fill=tone_color)
                    text_y += 31
                for line in detail:
                    draw.text((x + 14, text_y), line, font=fonts["r16"], fill="#718096")
                    text_y += 22
            y += row_height + 18
    else:
        draw.text((left, y + 4), "未提供摘要指标", font=fonts["r17"], fill=_MUTED)
        y += 38

    for index, section in enumerate(sections, 1):
        title = section["title"] or f"复盘要点 {index}"
        featured = index == 1 and title == "今日核心结论"
        draw.rounded_rectangle((left, y + 3, left + 7, y + 33), radius=3, fill=_UP if featured else _BLUE)
        draw.text((left + 20, y), title, font=fonts["b29"], fill="#263B50")
        y += 42
        if not section["paragraphs"] and not section["rows"] and not section["note"]:
            draw.text((left + 30, y), "本节未提供内容", font=fonts["r19"], fill=_MUTED)
            y += 36
        if featured and section["paragraphs"]:
            lines = [
                _wrap_text(draw, paragraph, fonts["r19"], content_width - 60, max_lines=8)
                for paragraph in section["paragraphs"]
            ]
            height_needed = 26 + sum(len(wrapped) * 26 + 9 for wrapped, _ in lines)
            draw.rounded_rectangle((left, y, left + content_width, y + height_needed), radius=10,
                                   fill="#FCF3F4", outline="#E9D3D6", width=1)
            y += 13
            for wrapped, clipped in lines:
                for line in wrapped:
                    draw.text((left + 24, y), line, font=fonts["r19"], fill=_INK)
                    y += 26
                truncated |= clipped
                y += 9
            y += 13
        for paragraph in ([] if featured else section["paragraphs"]):
            y, paragraph_clipped = _draw_wrapped(
                draw,
                paragraph,
                (left + 30, y),
                fonts["r19"],
                _INK,
                content_width - 38,
                26,
                max_lines=24,
            )
            truncated |= paragraph_clipped
            y += 8
        if section["rows"] or section["column_titles"]:
            y, table_clipped = _draw_table(draw, section, y + 4, fonts)
            truncated |= table_clipped
            y += 13
        if section["note"]:
            note_lines, note_clipped = _wrap_text(
                draw, section["note"], fonts["r16"], content_width - 72, max_lines=8
            )
            truncated |= note_clipped
            note_height = len(note_lines) * 21 + 17
            draw.rounded_rectangle(
                (left + 20, y, _WIDTH - left - 20, y + note_height),
                radius=8,
                fill="#F1F5F8",
            )
            draw.rounded_rectangle((left + 20, y, left + 24, y + note_height), radius=2, fill="#8BA2B6")
            text_y = y + 9
            for line in note_lines:
                draw.text((left + 36, text_y), line, font=fonts["r16"], fill="#66798B")
                text_y += 21
            y += note_height + 14
        y += 18

    if truncated:
        footer_note = "部分内容已省略，以控制长图尺寸。"
    else:
        footer_note = "字段缺失时以“未提供”或“—”标示。"
    footer_y = y + 8
    draw.line((left, footer_y, _WIDTH - left, footer_y), fill="#E3E9EF", width=1)
    draw.text((left, footer_y + 14), footer_note, font=fonts["r16"], fill="#8493A2")
    footer_end = footer_y + 48
    final_height = min(_MAX_HEIGHT, max(header_height + 20, footer_end))
    if final_height > image.height:
        final_height = image.height
    image = image.crop((0, 0, _WIDTH, final_height))

    output = BytesIO()
    image.save(output, format="PNG", optimize=True, compress_level=9)
    return output.getvalue()
