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
