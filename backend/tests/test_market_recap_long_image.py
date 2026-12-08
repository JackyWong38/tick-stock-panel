"""Regression checks for the structured market recap PNG renderer."""
from __future__ import annotations

from io import BytesIO

import pytest
from PIL import Image

from app.services import market_recap_long_image as recap_image


def test_render_report_returns_readable_chinese_png() -> None:
    report = {
        "as_of": "2026-12-08",
        "summary": "指数震荡整理，成交额较前一日回升，市场宽度保持分化。",
        "ai_status": "generated",
        "metrics": [
            {"label": "沪深成交额", "value": "1.42 万亿元", "detail": "较前日增加 860 亿元"},
            {"label": "上涨家数", "value": "2,746 家", "detail": "多数行业收红", "tone": "up"},
            {"label": "下跌家数", "value": "1,981 家", "detail": "跌幅集中在部分周期板块", "tone": "down"},
        ],
        "sections": [
            {
                "title": "资金与宽度",
                "paragraphs": ["市场成交额回升，个股涨跌家数差距收窄，资金活跃度较上一交易日改善。"],
                "column_titles": ["观察项", "当日表现", "说明"],
                "rows": [
                    ["成交额", "+860 亿元", "连续两日回升"],
                    ["行业分布", "红盘 21 个", "涨幅主要来自制造与科技方向"],
                ],
                "note": "数据日期以报告的 as_of 字段为准。",
            }
        ],
    }

    png = recap_image.render_report(report)

    assert png.startswith(b"\x89PNG\r\n\x1a\n")
    with Image.open(BytesIO(png)) as image:
        assert image.format == "PNG"
        assert image.size[0] == 1160
        assert 500 < image.size[1] < recap_image._MAX_HEIGHT
        left = image.getpixel((0, 20))
        right = image.getpixel((image.width - 1, 20))
        assert left != right


def test_render_report_handles_missing_fields_and_incomplete_tables() -> None:
    png = recap_image.render_report({
        "ai_status": "unavailable",
        "sections": [{"title": "数据缺项", "column_titles": ["项目", "数值"]}],
    })

    with Image.open(BytesIO(png)) as image:
        assert image.width == 1160
        assert image.height < 3_000


def test_table_color_mapping_keeps_mixed_direction_neutral() -> None:
    assert recap_image._content_color("+1.2%") == recap_image._UP
    assert recap_image._content_color("-0.8%") == recap_image._DOWN
    assert recap_image._content_color("涨跌互现，成交回升") == recap_image._INK
    assert recap_image._content_color("量能回升，但市场仍有分化") == recap_image._INK


def test_render_report_bounds_extreme_input_size() -> None:
    huge_cell = "成交与板块结构需要继续观察。" * 200
    report = {
        "summary": "盘面摘要。" * 10_000,
        "metrics": [{"label": "指标", "value": "—", "detail": "说明"}] * 100,
        "sections": [
            {
                "title": "极端输入",
                "column_titles": ["名称", "说明", "补充"],
                "rows": [[huge_cell, huge_cell, huge_cell] for _ in range(1_000)],
            }
            for _ in range(100)
        ],
    }

    png = recap_image.render_report(report)

    with Image.open(BytesIO(png)) as image:
        assert image.width == 1160
        assert image.height <= recap_image._MAX_HEIGHT
    assert len(png) < 2_000_000


def test_render_report_explains_missing_chinese_font(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(recap_image, "_load_font", lambda *args: None)

    with pytest.raises(RuntimeError, match="未找到可用的中文字体"):
        recap_image.render_report({})
