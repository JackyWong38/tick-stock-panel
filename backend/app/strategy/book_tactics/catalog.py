"""Stable metadata for the implementable tactics in strategy group one."""

from dataclasses import dataclass

GROUP_NAME = "短线交易大师"


@dataclass(frozen=True)
class Strategy:
    id: str
    name: str
    description: str
    timeframe: str
    entry_signal: str


STRATEGIES = (
    Strategy(
        id="book_tactics_c1_keypoint_daily",
        name="C1 关键点买入（日线）",
        description=(
            "近8个交易日出现相对前一段的新高，随后至少三根连续降低的高点且收盘走低；"
            "当日日线最高价触及前一根高点的可调百分比阈值时产生候选。跳空高开日留给30分钟战术。"
        ),
        timeframe="1d",
        entry_signal="signal_book_tactics_c1_keypoint",
    ),
    Strategy(
        id="book_tactics_c2_opening_gap_30m",
        name="C2 30分钟买入（分钟）",
        description=(
            "以相同前复权口径的昨收和分钟价检查跳空，等满09:31至10:00"
            "的30根实际分钟线；之后首次突破开盘区间高点的可调阈值时产生候选。"
            "缺口比例默认4.0%是A股本地量化阈值，可调。另按本地量化口径："
            "开盘后第10–20分钟最低价回吐开盘缺口达到可调比例（默认60%）时剔除；"
            "触发时日内最低价再减去缓冲比例作为保护参考位。"
        ),
        timeframe="1m",
        entry_signal="signal_book_tactics_c2_opening_gap_30m",
    ),
    Strategy(
        id="book_tactics_c3_tail_breakout",
        name="C3 尾市突破（分钟）",
        description=(
            "仅在14:15至15:00正市最后45分钟；前90个实际交易分钟整理幅度受可调阈值约束，"
            "价格日内上涨且接近当前高点，突破整理区间的可调阈值时产生候选。午休不计入整理时长。"
            "整理区间低点减去缓冲比例作为保护参考位。"
        ),
        timeframe="1m",
        entry_signal="signal_book_tactics_c3_tail_breakout",
    ),
)
