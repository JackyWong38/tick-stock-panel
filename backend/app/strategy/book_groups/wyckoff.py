"""Resource definitions for strategy group five, Wyckoff 2.0."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from pprint import pformat

GROUP_NAME = "威科夫 2.0"


@dataclass(frozen=True)
class Strategy:
    number: int
    name: str
    description: str
    kind: str = "observe"

    @property
    def key(self) -> str:
        return f"w{self.number:02d}"

    @property
    def id(self) -> str:
        return f"book_wyckoff_{self.key}"

    @property
    def entry_signal(self) -> str:
        return f"signal_book_wyckoff_{self.key}_entry"

    @property
    def exit_signal(self) -> str:
        return f"signal_book_wyckoff_{self.key}_exit"


STRATEGIES = (
    Strategy(
        1,
        "W1 背景优先",
        "背景观察：收盘跌破此前区间支撑时提示风险；OHLCV 不足以判定周线阶段或 Composite Man。",
    ),
    Strategy(
        2,
        "W2 区间与阶段映射",
        "用过去20个交易日 OHLC 极值作为水平区间代理，跌破支撑提示风险；不自动判定阶段、斜通道或 LVN。",
    ),
    Strategy(
        3,
        "W3 吸筹/派发清单",
        "高位区间上沿出现放量弱收盘时提示派发风险；这是可扫描的量价线索，不是概率评分。",
    ),
    Strategy(
        4, "W4 结构失败", "此前突破后收盘重新回到结构内时提示失败结构/多头退出；不自动反手做空。"
    ),
    Strategy(
        5, "W5 倾斜结构", "斜结构识别需要人工选线；只扫描下破近期结构低点的风险，不输出趋势线结论。"
    ),
    Strategy(
        6,
        "W6 推动缩短 SOT",
        "以日 K 连续推进和成交量做衰竭代理，标记努力/结果背离风险；不等同人工摆动浪。",
    ),
    Strategy(
        7,
        "W7 Spring 震仓入场",
        "区间下沿被扫后收回，且放量、阳线收在上三分之一，产生多头候选；结构支撑失守提示退出。",
        "entry",
    ),
    Strategy(
        8,
        "W8 Test/BUEC 回踩",
        "突破后第2至4根交易日缩量回踩并收复突破位时产生多头候选；跌破区间支撑提示退出。",
        "entry",
    ),
    Strategy(
        9,
        "W9 SOS/LPS 延续",
        "日 K 放量宽幅向上突破并收在上三分之一时产生多头候选；结构支撑失守提示退出。",
        "entry",
    ),
    Strategy(
        10,
        "W10 失败突破",
        "向上突破后数日内重新收回区间并走弱时提示多头退出；不发出 A 股做空订单。",
    ),
    Strategy(
        11,
        "W11 UT/UTAD 派发退出",
        "区间上沿上冲失败、放量收弱时提示退出多头；A 股融券/做空条件不由策略假定。",
    ),
    Strategy(
        12,
        "W12 SOW/LPSY 派发延续",
        "放量跌破近区间支撑、收在下三分之一时提示退出/降风险；不生成做空入场。",
    ),
    Strategy(
        13, "W13 多头派发退出", "前期上涨后高位放量长上影阴线提示退出风险；阈值是可调实现启发式。"
    ),
    Strategy(
        14,
        "W14 Weis 浪努力/结果",
        "仅用日 K 成交量和价格推进作代理，在上涨后放量但价格停滞时提示风险；不是按摆动段累积的 Weis Wave。",
    ),
    Strategy(
        15,
        "W15 吸筹/派发量能签名",
        "区间上沿放量、宽幅、弱收盘提示派发风险；单独量能不判吸筹或派发。",
    ),
    Strategy(
        16,
        "W16 因果门控",
        "先有窄幅 OHLC 区间，再出现放量接受式突破才给候选；只确认一段，不外推目标。",
        "entry",
    ),
    Strategy(
        17,
        "W17 VPOC/价值区回归",
        "观察策略：OHLCV 不含成交价分布，无法计算 VPOC、VAH、VAL 或真实价值区；不产生虚构信号。",
    ),
    Strategy(
        18,
        "W18 HVN/LVN 节点",
        "观察策略：OHLCV 不含逐价成交量，无法定位 HVN/LVN；节点入场、止损和目标需真实分价数据。",
    ),
    Strategy(
        19,
        "W19 Naked VPOC/DVPOC",
        "观察策略：缺少历史 session 分价 Profile，不能识别未测试 VPOC/DVPOC，也不虚设磁铁目标。",
    ),
    Strategy(
        20,
        "W20 价值迁移",
        "用5日成交量加权典型价作迁移代理并提示反转风险；不是 VPOC/价值区，需分价 Profile 才能确认。",
    ),
    Strategy(
        21,
        "W21 复合 Profile 背景",
        "观察策略：OHLCV 无法构造完成的复合 Profile 或其 HVN/LVN；不输出伪节点。",
    ),
    Strategy(
        22,
        "W22 价值区四原则",
        "观察策略：区间回归、80% 规则与失败反转依赖真实 VAH/VAL/VPOC，当前数据不支持。",
    ),
    Strategy(
        23,
        "W23 Delta 背离",
        "观察策略：没有逐笔买卖方向量，不能计算 ASK−BID Delta；OHLCV 代理不会冒充 Delta。",
    ),
    Strategy(
        24,
        "W24 Footprint 吸收/主动",
        "观察策略：没有逐价 BID/ASK 成交量，不能计算对角失衡、吸收、主动或控制/测试。",
    ),
    Strategy(
        25,
        "W25 订单流从属与反欺骗",
        "观察策略：缺少逐笔方向与可靠委托簿；挂单量不作供需证据，也不生成订单流确认。",
    ),
    Strategy(
        26,
        "W26 VWAP 共振",
        "用20日 OHLCV 加权典型价作 VWAP 代理并提示失守；不是 session/周 VWAP，也没有 VPOC 共振。",
    ),
    Strategy(
        27,
        "W27 四步整合清单",
        "人工观察/风险策略：What/Where/Scenario/Trigger 不能从 OHLCV 完整自动回答；失守此前支撑时提示退出。",
    ),
    Strategy(
        28,
        "W28 仓位与结构风险",
        "收盘跌破此前10交易日结构低点时给结构止损提示；不替代仓位规模、成交与跳空风险控制。",
    ),
    Strategy(
        29,
        "W29 案例综合",
        "观察策略：原案例为外汇/股指且依赖 Profile 与 Footprint；当前 A 股 OHLCV 不足以复现。",
    ),
    Strategy(
        30,
        "W30 不追单流程",
        "不追突破：排除跳空超过可调阈值的日子，仅对放量接受式突破生成候选；错过后等待下一结构。",
        "entry",
    ),
)

_PARAMS = [
    {
        "id": "range_days",
        "label": "结构区间回看（交易日）",
        "type": "int",
        "default": 20,
        "min": 10,
        "max": 60,
        "step": 1,
    },
    {
        "id": "volume_days",
        "label": "成交量均值回看（交易日）",
        "type": "int",
        "default": 20,
        "min": 5,
        "max": 60,
        "step": 1,
    },
    {
        "id": "volume_multiple",
        "label": "相对高量倍数（实现启发值）",
        "type": "float",
        "default": 1.5,
        "min": 1.0,
        "max": 4.0,
        "step": 0.1,
    },
]


def _render_strategy(spec: Strategy) -> str:
    entry = spec.kind == "entry"
    meta = {
        "id": spec.id,
        "name": spec.name,
        "description": spec.description,
        "tags": [GROUP_NAME, spec.key.upper()],
        "asset_types": ["stock"],
        "screener_only": not entry,
        "timeframes": ["1d"],
        "order_by": "score",
        "descending": True,
        "limit": 100,
        "params": [
            *_PARAMS,
            *(
                [
                    {
                        "id": "no_chase_gap_pct",
                        "label": "不追单最大跳空（比例）",
                        "type": "float",
                        "default": 0.02,
                        "min": 0.0,
                        "max": 0.10,
                        "step": 0.005,
                    }
                ]
                if spec.number == 30
                else []
            ),
        ],
    }
    source = (
        "from _book_wyckoff_rules import WyckoffMatrixStrategy\n\n"
        f"META = {pformat(meta, sort_dicts=False, width=100)}\n"
        "EXECUTION_BACKEND = 'matrix_native'\n"
        f"MATRIX_STRATEGY = WyckoffMatrixStrategy({spec.key!r})\n"
    )
    source += f"ENTRY_SIGNALS = [{spec.entry_signal!r}]\n" if entry else "ENTRY_SIGNALS = []\n"
    if spec.number in {1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 20, 26, 27, 28, 30}:
        source += f"EXIT_SIGNALS = [{spec.exit_signal!r}]\n"
    else:
        source += "EXIT_SIGNALS = []\n"
    return source


def resources() -> dict[str, str]:
    """Return UTF-8 strategy resources keyed by filenames for ZIP packaging."""
    helper_path = Path(__file__).with_name("wyckoff_rules.py")
    result = {"_book_wyckoff_rules.py": helper_path.read_text(encoding="utf-8")}
    result.update({f"{spec.id}.py": _render_strategy(spec) for spec in STRATEGIES})
    return result
