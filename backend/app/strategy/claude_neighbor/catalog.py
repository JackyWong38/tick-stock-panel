"""Source catalog for the optional claude领居大爷 strategy pack."""

from dataclasses import dataclass

from ._claude_neighbor_context import CONTEXT_SIGNALS
from ._claude_neighbor_entries import PATTERNS
from ._claude_neighbor_leaders import VARIANT_METADATA
from ._claude_neighbor_wash import WASH_VARIANTS

GROUP_NAME = "claude领居大爷"


@dataclass(frozen=True)
class Strategy:
    key: str
    name: str
    description: str
    family: str
    factory: str
    variant: str | None = None
    entry: tuple[str, ...] = ()
    exit: tuple[str, ...] = ()
    stop: float | None = None
    hold: int | None = None
    daily_bars: int = 0
    market_cap: float | None = None
    theme_option: bool = False

    @property
    def id(self) -> str:
        return f"claude_neighbor_{self.key}"

    @property
    def dependency(self) -> str:
        return f"_claude_neighbor_{self.family}"


def _context(
    key: str, name: str, description: str, *, stop: float | None = None, hold: int | None = None
) -> Strategy:
    entry, exit_ = CONTEXT_SIGNALS[key]
    return Strategy(
        key,
        name,
        description,
        "context",
        "NeighborContextMatrixStrategy",
        key,
        (entry,) if entry else (),
        (exit_,),
        stop,
        hold,
    )


STRATEGIES = (
    _context(
        "base_breakout",
        "建仓尾段·低位放量突破",
        "近30个交易日窄幅横盘，平台上沿低于近100日高点一半，收盘放量大阳突破。建仓期间只观察。",
        stop=-0.07,
        hold=5,
    ),
    Strategy(
        "trial_reclaim",
        "试盘·尾盘二次拉升",
        "低位震荡后早盘上冲8%至10%，10:10到10:30回落企稳，14:30后再次放量走强。分钟行情候选，次日竞价需确认。",
        "observe",
        "filter_trial_reclaim",
        stop=-0.07,
        hold=3,
        daily_bars=22,
    ),
    Strategy(
        "breakout_entry",
        "突破起涨·低位箱体",
        "低位窄幅成交箱体放量阳线突破，收盘确认。",
        "entries",
        "BreakoutRiseEntryMatrixStrategy",
        entry=("signal_neighbor_breakout_entry",),
        exit=("signal_neighbor_breakout_stop",),
        stop=-0.07,
        hold=5,
    ),
    Strategy(
        "breakout_add",
        "突破起涨·N形回踩",
        "低位放量突破后2至4个交易日内缩量回踩，重新站上前一交易日高点。",
        "entries",
        "NPatternRetestAddMatrixStrategy",
        entry=("signal_neighbor_breakout_add",),
        exit=("signal_neighbor_breakout_stop",),
        stop=-0.07,
        hold=5,
    ),
    Strategy(
        "mainrise_entry",
        "主升浪·颈线首仓",
        "150亿以上、有中期上升趋势的股票，从长期横盘区放量突破颈线。",
        "entries",
        "MainRiseNecklineEntryMatrixStrategy",
        entry=("signal_neighbor_mainrise_entry",),
        exit=("signal_neighbor_mainrise_stop",),
        stop=-0.07,
        hold=10,
        market_cap=15_000_000_000,
    ),
    Strategy(
        "mainrise_add",
        "主升浪·缩量回踩加仓",
        "150亿以上、20日均线在60日线上方，上升波段缩量回踩、守住支撑并重新站上前一交易日高点。",
        "entries",
        "MainRisePullbackAddMatrixStrategy",
        entry=("signal_neighbor_mainrise_add",),
        exit=("signal_neighbor_mainrise_stop",),
        stop=-0.07,
        hold=10,
        market_cap=15_000_000_000,
    ),
    *(
        Strategy(
            f"pattern_{key}",
            name,
            description,
            "entries",
            "NeighborEntryPattern",
            key,
            (f"signal_claude_pattern_{key}",),
            ("signal_neighbor_breakout_stop",),
            -0.07,
            5,
        )
        for key, (name, description) in PATTERNS.items()
    ),
    *(
        Strategy(
            f"wash_{key}",
            item["name"],
            item["description"],
            "wash",
            "NeighborWashMatrixStrategy",
            key,
            (item["entry_signal"],),
            (item["exit_signal"],),
            item["stop_loss"],
            item["max_hold_days"],
        )
        for key, item in WASH_VARIANTS.items()
    ),
    _context(
        "distribution",
        "出货逃顶·持仓退出",
        "纯退出规则，标记高位二次冲顶放量阴包阳、加速后急跌、放量长上影和连续大阴。可在持仓监控查看卖出信号。",
        stop=-0.08,
    ),
    Strategy(
        "limit_down_rebound",
        "跌停翘板·尾盘观察",
        "分钟线先触及跌停，尾盘脱离跌停并守住反弹。按成交和流动性筛选，盘口主动大单与次日高开需确认。",
        "intraday",
        "filter_limit_down_rebound",
        stop=-0.06,
        hold=1,
        daily_bars=8,
        market_cap=10_000_000_000,
    ),
    Strategy(
        "board_reclaim",
        "涨停打板·早盘开板回封",
        "13:30前曾触及涨停，开板后重新封回。由分钟线判断，封单队列和抽单情况需确认。",
        "intraday",
        "filter_board_reclaim",
        stop=-0.06,
        hold=1,
        daily_bars=8,
    ),
    Strategy(
        "three_six_board",
        "涨停打板·三六点火",
        "趋势股先在约3%和6%两段分时盘整，13:30前封板且保持收盘确认形态。",
        "intraday",
        "filter_three_six_board",
        stop=-0.06,
        hold=1,
        daily_bars=8,
    ),
    Strategy(
        "tail_volume",
        "尾盘战法·堆量走强",
        "日线上升趋势，筛选尾盘堆量、盘中横盘后突破、早盘与尾盘两头放量三类候选，日涨幅0%至6%。",
        "intraday",
        "filter_tail_volume",
        stop=-0.05,
        hold=1,
        daily_bars=65,
    ),
    Strategy(
        "intraday_t",
        "做T降成本·五分钟双底观察",
        "适用于有足够可卖底仓的标的。全市场早盘急跌后回升时，筛选活跃上升趋势股的五分钟双底确认。具体持仓和T+1约束需在账户端核对。",
        "observe",
        "filter_intraday_t",
        daily_bars=62,
    ),
    _context(
        "market_risk",
        "大盘主线·系统性风险退出",
        "用沪深300连续弱势和跌破20日均线标记市场风控退出日。纯退出规则，当前指数日线缺失时没有确认信号。",
    ),
    *(
        Strategy(
            f"leader_{key}",
            f"龙头·{item['name']}",
            item["description"],
            "leaders",
            "NeighborLeaderMatrixStrategy",
            key,
            (
                f"signal_neighbor_leader_{key}_candidate",
                f"signal_neighbor_leader_{key}_theme_confirmed",
            ),
            stop=item["stop_loss"],
            hold=item["max_hold_days"],
            theme_option=True,
        )
        for key, item in VARIANT_METADATA.items()
    ),
)
