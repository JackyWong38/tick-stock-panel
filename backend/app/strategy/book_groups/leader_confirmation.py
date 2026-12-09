"""Standalone resource for the E2 close-confirmed leader entry."""

from __future__ import annotations

from pprint import pformat

STRATEGY_ID = "book_sentiment_e02_close_confirmation"

_DESCRIPTION = (
    "E2 收盘简化确认：主板普通涨停股须经目标日涨停池核验、封单额≥5,000万元、"
    "有换手、所属题材排名第1且涨停≥3只，市场S为56—70且I≥1，并要求当日确认输入就绪。"
    "信号在收盘后产生，模拟盘下一交易日开盘执行；开盘涨幅限2%—5%，单票上限20%。"
    "当前字段不能证明原文题材T≥70/A或B级、龙头L≥80、最先封板排名及封单占自由流通市值比例，"
    "故本策略是收盘简化确认。X1为前一交易日真实封板、当日断板且收跌；另设固定止损5%、持有上限3个交易日。"
)


def render_strategy() -> str:
    """Return one self-contained, ZIP-ready matrix-native strategy source."""
    meta = {
        "id": STRATEGY_ID,
        "name": "E2 · 龙头收盘确认",
        "description": _DESCRIPTION,
        "tags": ["情绪流龙头战法", "E2"],
        "asset_types": ["stock"],
        "timeframes": ["1d"],
        "screener_only": False,
        "basic_filter": {
            "boards": ["沪主板", "深主板"],
            "exclude_st": True,
        },
        "paper_close_confirmed_only": True,
        "paper_open_gap_bounds": [0.02, 0.05],
        "paper_max_position_pct": 0.2,
        "daily_history_bars": 2,
        "order_by": "score",
        "descending": True,
        "limit": 100,
        "params": [],
    }
    return (
        '"""' + _DESCRIPTION + '"""\n'
        "from __future__ import annotations\n\n"
        "import numpy as np\n"
        "from app.backtest.matrix import MarketDataMatrix, make_signal_matrix, valid_shift\n\n"
        f"META = {pformat(meta, sort_dicts=False, width=100)}\n"
        "EXECUTION_BACKEND = 'matrix_native'\n"
        "STOP_LOSS = 0.05\n"
        "MAX_HOLD_DAYS = 3\n\n"
        "_SENTIMENT = 'ext_tsp_book_sentiment_market_score'\n"
        "_INDEX_STATE = 'ext_tsp_book_sentiment_index_state'\n"
        "_THEME_RANK = 'ext_tsp_concept_mainline_leaders_rank'\n"
        "_THEME_BREADTH = 'ext_tsp_concept_mainline_leaders_limit_up_count'\n"
        "_ENTRY_ID = 'signal_book_sentiment_e02_close_confirmation'\n"
        "_EXIT_ID = 'signal_book_sentiment_x1_board_failure'\n\n"
        "def _field(market: MarketDataMatrix, name: str) -> np.ndarray:\n"
        "    value = market.fields.get(name)\n"
        "    if value is None:\n"
        "        return np.full(market.shape, np.nan, dtype=np.float32)\n"
        "    return np.asarray(value, dtype=np.float32)\n\n\n"
        "class E2CloseConfirmation:\n"
        "    def required_fields(self) -> frozenset[str]:\n"
        "        return frozenset({\n"
        "            'raw_open', 'raw_high', 'raw_low', 'raw_close', 'price_limit_pct', 'turnover_rate',\n"
        "            'blc_seal_money', 'blc_seal_ok', 'blc_limit_up_verified', 'blc_inputs_ready',\n"
        "            _SENTIMENT, _INDEX_STATE, _THEME_RANK, _THEME_BREADTH,\n"
        "        })\n\n"
        "    def required_warmup_bars(self, params: dict) -> int:\n"
        "        del params\n"
        "        return 2\n\n"
        "    def compute_signals(self, market: MarketDataMatrix, params: dict):\n"
        "        del params\n"
        "        open_ = _field(market, 'raw_open')\n"
        "        high = _field(market, 'raw_high')\n"
        "        low = _field(market, 'raw_low')\n"
        "        close = _field(market, 'raw_close')\n"
        "        limit_pct = _field(market, 'price_limit_pct')\n"
        "        valid = (\n"
        "            np.isfinite(open_) & np.isfinite(high) & np.isfinite(low) & np.isfinite(close)\n"
        "            & (open_ > 0) & (high > 0) & (low > 0) & (close > 0)\n"
        "            & (high >= low) & (low <= open_) & (open_ <= high)\n"
        "            & (low <= close) & (close <= high)\n"
        "        )\n"
        "        codes = [symbol.split('.', 1)[0] for symbol in market.symbols]\n"
        "        main_board = np.asarray([\n"
        "            code.startswith('60') or code.startswith('00') for code in codes\n"
        "        ], dtype=bool)[None, :]\n"
        "        locked = np.asarray(market.limit_up_locked, dtype=bool)\n"
        "        verified = _field(market, 'blc_limit_up_verified') > 0.5\n"
        "        ready = _field(market, 'blc_inputs_ready') > 0.5\n"
        "        seal_money = _field(market, 'blc_seal_money')\n"
        "        seal_ok = _field(market, 'blc_seal_ok') > 0.5\n"
        "        turnover = _field(market, 'turnover_rate')\n"
        "        score = _field(market, _SENTIMENT)\n"
        "        index_state = _field(market, _INDEX_STATE)\n"
        "        theme_rank = _field(market, _THEME_RANK)\n"
        "        theme_breadth = _field(market, _THEME_BREADTH)\n"
        "        entry = (\n"
        "            valid & main_board & (high > low) & locked & verified & ready\n"
        "            & np.isfinite(limit_pct) & np.isclose(limit_pct, 0.10, rtol=0.0, atol=1e-4)\n"
        "            & np.isfinite(seal_money) & seal_ok\n"
        "            & np.isfinite(turnover) & (turnover > 0)\n"
        "            & np.isfinite(score) & (score >= 56) & (score <= 70)\n"
        "            & np.isfinite(index_state) & (index_state >= 1)\n"
        "            & np.isfinite(theme_rank) & (theme_rank == 1)\n"
        "            & np.isfinite(theme_breadth) & (theme_breadth >= 3)\n"
        "        )\n"
        "        prior_close = valid_shift(close, 1, valid)\n"
        "        prior_locked = valid_shift(locked.astype(np.float32), 1, valid) > 0.5\n"
        "        x1 = valid & prior_locked & ~locked & (close < prior_close)\n"
        "        return make_signal_matrix(\n"
        "            market.shape,\n"
        "            entry=entry.astype(np.uint8),\n"
        "            exit=x1.astype(np.uint8),\n"
        "            score=np.where(entry, np.nan_to_num(seal_money, nan=0.0), 0.0).astype(np.float32),\n"
        "            entry_signal_code=np.where(entry, 0, -1).astype(np.int16),\n"
        "            exit_signal_code=np.where(x1, 0, -1).astype(np.int16),\n"
        "            entry_signal_ids=(_ENTRY_ID,),\n"
        "            exit_signal_ids=(_EXIT_ID,),\n"
        "        )\n\n"
        "MATRIX_STRATEGY = E2CloseConfirmation()\n"
        "ENTRY_SIGNALS = ['signal_book_sentiment_e02_close_confirmation']\n"
        "EXIT_SIGNALS = ['signal_book_sentiment_x1_board_failure']\n"
    )
