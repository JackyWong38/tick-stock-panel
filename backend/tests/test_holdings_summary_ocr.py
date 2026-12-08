from __future__ import annotations

import math

from app.custom.real_holdings.ocr import Word, parse_holdings


def _word(text: str, x: int, y: int, width: int = 60, height: int = 18) -> Word:
    return Word(text, x, y, width, height)


def test_mobile_account_overview_keeps_field_semantics_precision_and_zero_sign(
    monkeypatch, tmp_path
):
    monkeypatch.setattr(
        "app.custom.real_holdings.ocr.build_instrument_lookups",
        lambda _: (
            {},
            {
                "600000.SH": "样本甲",
                "000001.SZ": "零市值样本",
            },
        ),
    )
    words = [
        _word("总市值", 20, 10),
        _word("仓位", 220, 10, 40),
        _word("1,234.56", 20, 42, 85),
        _word("71.6%", 220, 42, 50),
        _word("总资产", 20, 80),
        _word("浮动盈亏", 170, 80, 80),
        _word("当日参考盈亏", 300, 80, 110),
        _word("10,000.00", 20, 112, 90),
        _word("一0.00", 170, 112, 65),
        _word("一12.34", 300, 112, 65),
        _word("一0.0%", 370, 112, 55),
        _word("可用资金", 20, 150, 80),
        _word("可取资金", 220, 150, 80),
        _word("234.50", 20, 182),
        _word("123.45", 220, 182),
        _word("市值", 20, 220),
        _word("当日盈亏", 210, 220, 90),
        _word("盈亏", 410, 220),
        _word("成本/现价", 610, 220, 90),
        _word("样本甲", 20, 255, 70),
        _word("10.00", 615, 255),
        _word("1,000.00", 20, 275, 85),
        _word("10.00", 615, 275),
        _word("零市值样本", 20, 310, 85),
        _word("4.00", 615, 310),
        _word("0.00", 20, 330),
        _word("4.00", 615, 330),
        _word("查看已清仓股票", 400, 360, 120),
    ]

    outcome = parse_holdings(words, tmp_path)

    assert outcome["account_summary"] == {
        "equity": 10_000.0,
        "daily_pnl": -12.34,
        "daily_return_pct": -0.0,
        "market_value": 1_234.56,
        "position_pct": 71.6,
        "floating_pnl": -0.0,
        "available_cash": 234.5,
        "withdrawable_cash": 123.45,
    }
    assert math.copysign(1.0, outcome["account_summary"]["daily_return_pct"]) == -1.0
    assert math.copysign(1.0, outcome["account_summary"]["floating_pnl"]) == -1.0
    assert outcome["rows"] == [
        {
            "symbol": "600000.SH",
            "name": "样本甲",
            "quantity": 100,
            "cost_price": 10.0,
            "market_price": 10.0,
        }
    ]
    assert outcome["closed_candidates"] == [
        {
            "symbol": "000001.SZ",
            "name": "零市值样本",
            "daily_pnl": None,
            "daily_return_pct": None,
        }
    ]


def test_standard_table_rows_are_outside_account_summary_region():
    words = [
        _word("总市值", 20, 10),
        _word("1,234.56", 20, 42, 85),
        _word("证券代码", 20, 90, 80),
        _word("持仓数量", 160, 90, 80),
        _word("成本价", 310, 90),
        _word("最新价", 440, 90),
        _word("600000.SH", 20, 125, 90),
        _word("100", 160, 125),
        _word("10.00", 310, 125),
        _word("11.00", 440, 125),
    ]

    outcome = parse_holdings(words)

    assert outcome["account_summary"] == {"market_value": 1_234.56}
    assert outcome["rows"] == [
        {
            "symbol": "600000.SH",
            "name": "",
            "quantity": 100,
            "cost_price": 10.0,
            "market_price": 11.0,
        }
    ]


def test_overview_cell_reread_replaces_ambiguous_full_image_numbers():
    words = [
        _word("仓位", 430, 10, 40),
        _word("76.0%", 480, 10, 55),
        _word("浮动盈亏", 170, 80, 80),
        _word("345.60", 170, 112),
        _word("证券代码", 20, 170, 80),
        _word("持仓数量", 160, 170, 80),
        _word("成本价", 310, 170),
        _word("最新价", 440, 170),
    ]
    seen = []

    def read_cell(field, left, top, right, bottom):
        assert 0 <= left < right and 0 <= top < bottom < 170
        seen.append(field)
        return {"position_pct": 76.6, "floating_pnl": -345.6}[field]

    outcome = parse_holdings(words, read_cell=read_cell)
    assert outcome["account_summary"] == {"position_pct": 76.6, "floating_pnl": -345.6}
    assert seen == ["position_pct", "floating_pnl"]


def test_concatenated_ths_cash_labels_keep_their_columns_during_local_reread():
    words = [
        # Windows OCR can return both adjacent cash labels as one word/bounding box.
        _word("可用资金可取资金", 20, 10, 180),
        _word("100.2S", 20, 42, 60),
        _word("88.1O", 110, 42, 60),
        _word("证券代码", 20, 100, 80),
        _word("持仓数量", 160, 100, 80),
        _word("成本价", 310, 100),
        _word("最新价", 440, 100),
    ]
    seen = []

    def read_cell(field, left, top, right, bottom):
        assert 0 <= left < right and 10 < top < bottom < 100
        seen.append((field, left, right))
        return {"available_cash": -123.45, "withdrawable_cash": 67.89}[field]

    outcome = parse_holdings(words, read_cell=read_cell)

    assert outcome["account_summary"] == {
        "available_cash": -123.45,
        "withdrawable_cash": 67.89,
    }
    assert [field for field, _, _ in seen] == ["available_cash", "withdrawable_cash"]
    assert seen[0][2] <= seen[1][1]


def test_cash_amount_wider_than_its_label_keeps_whole_row_value():
    words = [
        _word("总市值", 45, 690, 108),
        _word("可用", 328, 690, 69),
        _word("逆回购", 424, 690, 86),
        _word("可取", 611, 690, 71),
        _word("转账", 707, 690, 57),
        _word("63", 328, 760, 41),
        _word("，", 372, 760, 6),
        _word("421", 380, 760, 60),
        _word("·", 447, 760, 6),
        _word("13", 460, 760, 37),
        _word("50,438.73", 610, 760, 169),
        _word("证券代码", 20, 850, 80),
        _word("持仓数量", 160, 850, 80),
        _word("成本价", 310, 850),
        _word("最新价", 440, 850),
    ]

    def read_cell(*_args):
        raise AssertionError("complete cash amounts should not be replaced by a narrower crop")

    assert parse_holdings(words, read_cell=read_cell)["account_summary"] == {
        "available_cash": 63_421.13, "withdrawable_cash": 50_438.73,
    }


def test_withdrawable_cash_never_fills_missing_available_cash():
    words = [
        _word("可取资金", 220, 10, 80),
        _word("123.45", 220, 42),
        _word("证券代码", 20, 100, 80),
        _word("持仓数量", 160, 100, 80),
        _word("成本价", 310, 100),
        _word("最新价", 440, 100),
    ]

    outcome = parse_holdings(words)

    assert outcome["account_summary"] == {"withdrawable_cash": 123.45}
