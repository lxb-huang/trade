"""将 Rust 蜡烛确认和海龟通道接入 Gate 逐仓组合。"""

import ctypes
import logging
import math
from functools import cached_property

from pandas import DataFrame

from freqtrade.constants import Config
from freqtrade.exceptions import OperationalException
from freqtrade.persistence import Trade

if __package__:
    from .RustTurtlePerpetual import SIGNAL_FIELDS, RustTurtlePerpetual, _TurtleSignalEngine, _signal_anchor
else:
    from RustTurtlePerpetual import SIGNAL_FIELDS, RustTurtlePerpetual, _TurtleSignalEngine, _signal_anchor


PORTFOLIO_PAIRS = ("BTC/USDT:USDT", "ETH/USDT:USDT", "SOL/USDT:USDT")
PORTFOLIO_SETTINGS = {
    "channel_entry_period", "channel_exit_period", "confirmation_mode",
    "portfolio_cap", "margin_fraction", "research_leverage",
}
logger = logging.getLogger(__name__)


class _CandleTurtleSignal(ctypes.Structure):
    _fields_ = [
        (field, ctypes.c_uint8) for field in (*SIGNAL_FIELDS, "strong_long", "strong_short")
    ] + [("atr", ctypes.c_double)]


class RustCandleTurtlePortfolio(RustTurtlePerpetual):
    allowed_pairs = PORTFOLIO_PAIRS
    framework_slot_limit = 3
    startup_candle_count = 360
    # 四小时 K 线每天六根，保留海龟 20 日入场及 10 日离场通道。
    channel_entry_period = 120
    channel_exit_period = 60
    confirmation_mode = 1
    portfolio_cap = 3
    _signal_type = _CandleTurtleSignal

    def __init__(self, config: Config) -> None:
        super().__init__(config)
        # 组合配置用于直接运行。回测搜索子类保留各自已锁定的参数。
        if type(self) is RustCandleTurtlePortfolio:
            settings = config.get("candle_turtle", {})
            if not isinstance(settings, dict) or not set(settings).issubset(PORTFOLIO_SETTINGS):
                raise OperationalException("Unknown Candle Turtle parameter.")
            for name, value in settings.items():
                if type(value) not in (int, float) or not math.isfinite(value):
                    raise OperationalException(f"Candle Turtle parameter {name} must be a finite number.")
                setattr(self, name, value)

    @cached_property
    def _engine(self) -> _TurtleSignalEngine:
        return _TurtleSignalEngine(
            self.channel_entry_period, self.channel_exit_period,
            export="rust_quant_candle_turtle_signals", signal_type=self._signal_type,
            confirmation_mode=self.confirmation_mode,
        )

    def bot_start(self, **kwargs) -> None:
        if type(self.portfolio_cap) is not int or self.portfolio_cap not in (2, 3):
            raise OperationalException("Candle Turtle portfolio cap must be 2 or 3.")
        if type(self.confirmation_mode) is not int or self.confirmation_mode not in (0, 1, 2):
            raise OperationalException("Candle Turtle confirmation mode must be 0, 1 or 2.")
        super().bot_start(**kwargs)

    @staticmethod
    def _parse_signal_anchor(tag: str | None, side: str) -> tuple[int, float] | None:
        if not isinstance(tag, str):
            return None
        anchor, _, strength = tag.rpartition(":")
        return _signal_anchor(anchor, side) if strength in ("strong", "normal") else None

    def _is_strong_entry(self, tag: str | None, side: str) -> bool:
        return isinstance(tag, str) and tag.endswith(":strong") and self._parse_signal_anchor(tag, side) is not None

    def confirm_trade_entry(
        self, pair, order_type, amount, rate, time_in_force, current_time, entry_tag, side, **kwargs,
    ) -> bool:
        try:
            # 官方代理在回测读取 LocalTrade，在模拟交易读取 SQL，未成交的开单也占用槽位。
            reserved = Trade.get_trades_proxy(is_open=True)
            occupied_pairs = {trade.pair for trade in reserved}
            if (len(reserved) >= self.portfolio_cap or len(occupied_pairs) != len(reserved)
                or pair in occupied_pairs or not occupied_pairs.issubset(self.allowed_pairs)):
                return False
            if reserved and not (
                self._is_strong_entry(entry_tag, side)
                and all(self._is_strong_entry(trade.enter_tag, trade.trade_direction) for trade in reserved)
            ):
                return False
            # 第一单仍需通过基础风控，后续每一单都独立复核保证金、杠杆和 2N 风险。
            return super().confirm_trade_entry(
                pair, order_type, amount, rate, time_in_force, current_time, entry_tag, side, **kwargs,
            )
        except Exception:
            logger.exception("Unable to verify Candle Turtle portfolio occupancy for %s", pair)
            return False

    def populate_entry_trend(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        dataframe = super().populate_entry_trend(dataframe, metadata)
        for side in ("long", "short"):
            entered = dataframe[f"enter_{side}"].eq(1)
            if entered.any():
                # 入场时的强度与 ATR 一起写入交易标签，重启后按实际持仓复核。
                strength = dataframe.loc[entered, f"rust_strong_{side}"].eq(1).map(
                    {True: ":strong", False: ":normal"}
                )
                dataframe.loc[entered, "enter_tag"] += strength
        return dataframe
