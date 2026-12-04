from io import BytesIO

import pytest
from PIL import Image

from app.custom.real_holdings.ocr import Word, _prepare, parse_holdings


def test_ocr_never_uses_available_shares_or_guesses_missing_decimal():
    words = [Word(text, x, 10, 50, 20) for text, x in (
        ("证券代码", 20), ("持仓数量", 150), ("可用数量", 280), ("成本价", 410), ("最新价", 540),
    )]
    words.extend(Word(text, x, 80, 40, 20) for text, x in (
        ("600000", 20), ("1,200", 150), ("980", 280), ("1275", 410), ("13", 530), ("82", 563),
    ))
    words.append(Word("·", 558, 97, 4, 4))
    assert parse_holdings(words)["rows"] == [{
        "symbol": "600000", "name": "", "quantity": 1200, "cost_price": None, "market_price": 13.82,
    }]


def test_missing_quantity_column_returns_candidate_for_manual_review():
    words = [Word("600000.SH", 16, 20, 80, 15), Word("100", 180, 20, 24, 15)]
    outcome = parse_holdings(words)
    assert outcome["rows"][0]["symbol"] == "600000.SH"
    assert outcome["rows"][0]["quantity"] is None


def test_image_decode_disallows_animated_format_and_malformed_data():
    encoded = BytesIO()
    Image.new("RGB", (50, 50)).save(encoded, "GIF")
    with pytest.raises(ValueError, match="PNG"):
        _prepare(encoded.getvalue())
    with pytest.raises(ValueError, match="无法读取图片"):
        _prepare(b"not an image")


def test_mobile_broker_pairs_rows_and_only_accepts_unique_share_counts(monkeypatch, tmp_path):
    monkeypatch.setattr("app.custom.real_holdings.ocr.build_instrument_lookups", lambda _: ({}, {
        "159999.SZ": "示例生物科技ETF测试", "600000.SH": "样本甲", "920999.BJ": "样本清",
    }))
    table = {
        10: [(20, "市值"), (210, "当日盈亏"), (410, "盈亏"), (610, "成本/现价")],
        90: [(20, "示例生科"), (615, "1.25")],
        110: [(20, "2,340.00"), (615, "1.30")],
        155: [(20, "样本甲")],
        175: [(20, "1,001.00"), (615, "10.000")],
        220: [(20, "样本清"), (615, "4.10")],
        240: [(20, "0.00"), (615, "4.15")],
        285: [(20, "N新标的"), (615, "11.11")],
        305: [(20, "1,200.00"), (615, "12.00")],
        355: [(400, "查看已清仓股票")],
    }
    words = [Word(text, x, y, 75, 16) for y, cells in table.items() for x, text in cells]
    result = parse_holdings(words, tmp_path, read_prices=lambda *_: [Word("9.750", 615, 155, 60, 16)])
    assert result["layout"] == "ths_mobile"
    assert [(row["symbol"], row["quantity"], row["cost_price"]) for row in result["rows"]] == [
        ("159999.SZ", 1800, 1.25), ("600000.SH", None, 9.75), ("", 100, 11.11),
    ]
    assert len(result["warnings"]) == 3


def test_share_estimate_refuses_ambiguous_penny_rounding():
    from app.custom.real_holdings.ocr import _quantity_from_value

    assert _quantity_from_value(1.0, 0.001) is None
    assert _quantity_from_value(1.0, 0.34) is None
    assert _quantity_from_value(100.01, 0.10001) == 1000
