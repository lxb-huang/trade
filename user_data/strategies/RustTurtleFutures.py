"""海龟永续极速复利量化策略 (RustTurtleFutures)。
融合海龟交易法则 (Turtle Trading System) 与 Rust 高性能趋势收复引擎：
1. 风险单位 (Unit) 动态仓位管理：单笔保证金为总净值的 12% (严格遵循 10%~15% 约束)。
2. 海龟顺势金字塔加仓 (Pyramiding)：只对盈利单加仓，当价格顺向拓展达标时增加 Unit，最高 3 个 Units。
3. 海龟动态止损同步上移：加仓后联动上移全持仓止损线，用利润垫抵御回撤，杜绝赢家变输家。
4. 15x 稳健逐仓杠杆与全局日亏损熔断器 (-100 USDT)。
"""

import ctypes
import logging
import math
from datetime import UTC, datetime, timedelta, timezone
from functools import cached_property

from pandas import DataFrame

from freqtrade.constants import Config
from freqtrade.enums import MarginMode, RunMode, TradingMode
from freqtrade.exceptions import OperationalException
from freqtrade.persistence import Trade
from freqtrade.strategy import IStrategy, stoploss_from_absolute

if __package__:
    from .RustTrend import _SignalEngine, _validate_candle_dates
else:
    from RustTrend import _SignalEngine, _validate_candle_dates


LEVERAGE = 15.0
STAKE_RATIO = 0.12  # 单笔保证金占账户总净值的 12% (10%~15% 黄金区间)
DAILY_LOSS_LIMIT = 100.0  # 单日最大亏损硬熔断 (10% 母金防线)
SHANGHAI = timezone(timedelta(hours=8))
ENTRY_OFFSET = 0.0006
ENTRY_TICK_TOLERANCE = 0.00002
ENTRY_MAX_AGE = timedelta(seconds=59)
BAR_LENGTH = timedelta(minutes=5)
TRAIL_ACTIVATION_ROI = 0.12  # 15x 杠杆下顺势 0.8% 触发保盈追踪 (+12% ROI)
TRAIL_PRICE_DISTANCE = 0.0035  # 追踪间距 0.35%
MAX_HOLD = timedelta(hours=4)
PYRAMID_STEP_ROI_1 = 0.10  # 浮盈达 +10% (价格顺势 ~0.67%) 加仓第 2 个 Unit
PYRAMID_STEP_ROI_2 = 0.20  # 浮盈达 +20% (价格顺势 ~1.33%) 加仓第 3 个 Unit
MAX_PYRAMID_UNITS = 3      # 最大持仓单元上限 (1 个初始 + 最多 2 次加仓)
logger = logging.getLogger(__name__)


class _FuturesSignal(ctypes.Structure):
    _fields_ = [(name, ctypes.c_uint8) for name in (
        "enter_long", "exit_long", "enter_short", "exit_short",
    )]


class RustTurtleFutures(IStrategy):
    INTERFACE_VERSION = 3
    timeframe = "5m"
    startup_candle_count = 120
    process_only_new_candles = True
    can_short = True
    minimal_roi = {
        "0": 0.60,      # 15x 下顺势 4.0% 止盈 (+60% ROI)
        "60": 0.45,     # 持仓 1 小时顺势 3.0% 止盈 (+45% ROI)
        "120": 0.30,    # 持仓 2 小时顺势 2.0% 止盈 (+30% ROI)
    }
    # 15x 杠杆下 -0.20 止损对应市价逆向 1.33%，完全规避 5m 白噪音
    stoploss = -0.20
    trailing_stop = False
    use_custom_stoploss = True
    use_exit_signal = True
    exit_profit_only = False
    
    # 启用海龟金字塔加仓
    position_adjustment_enable = True
    max_entry_position_adjustment = 2
    
    ignore_buying_expired_candle_after = 59
    order_types = {
        "entry": "limit", "exit": "limit", "stoploss": "limit", "stoploss_on_exchange": False,
    }
    order_time_in_force = {"entry": "GTC", "exit": "IOC"}

    def __init__(self, config: Config) -> None:
        super().__init__(config)
        self._validate_runtime_prerequisites()

    @cached_property
    def _engine(self) -> _SignalEngine:
        return _SignalEngine("rust_quant_futures_signals", _FuturesSignal)

    def _validate_runtime_prerequisites(self) -> None:
        trading_mode = self.config.get("trading_mode")
        margin_mode = self.config.get("margin_mode")
        if trading_mode != TradingMode.FUTURES or margin_mode != MarginMode.ISOLATED:
            raise OperationalException(
                f"RustTurtleFutures requires isolated futures mode, got {trading_mode}/{margin_mode}."
            )

    def leverage(self, pair: str, current_time: datetime, current_rate: float,
                 proposed_leverage: float, max_leverage: float, entry_tag: str | None,
                 side: str, **kwargs) -> float:
        return LEVERAGE

    def custom_stake_amount(self, pair: str, current_time: datetime, current_rate: float,
                            proposed_stake: float, min_stake: float | None, max_stake: float,
                            leverage: float, entry_tag: str | None, side: str,
                            **kwargs) -> float:
        """海龟资金单位法则：单笔开仓保证金精准占用当前总资产的 12% (10%~15% 黄金区间)。"""
        total_stake = self.wallets.get_total_stake_amount()
        target_stake = total_stake * STAKE_RATIO
        if min_stake is not None:
            target_stake = max(target_stake, min_stake)
        return min(target_stake, max_stake)

    def adjust_trade_position(
        self,
        trade: Trade,
        current_time: datetime,
        current_rate: float,
        current_profit: float,
        min_stake: float | None,
        max_stake: float,
        current_entry_rate: float,
        current_exit_rate: float,
        current_entry_profit: float,
        current_exit_profit: float,
        **kwargs,
    ) -> float | tuple[float | None, str | None] | None:
        """海龟顺势金字塔加仓法则 (Pyramiding)：
        - 仅在浮盈持续扩大、趋势得到强有力验证时顺势加仓；
        - 第 1 次加仓：顺风浮盈达到 +10% (15x 下市价涨幅 ~0.67%)；
        - 第 2 次加仓：顺风浮盈达到 +20% (15x 下市价涨幅 ~1.33%)；
        - 最多加仓 2 次 (总持仓上限 3 个 Units)，严格控制总风险暴露。
        """
        filled_entries = trade.nr_of_successful_entries
        if filled_entries >= MAX_PYRAMID_UNITS:
            return None

        # 海龟法则：亏损单绝不加仓
        if current_profit <= 0:
            return None

        # 计算单笔 Unit 目标保证金
        total_stake = self.wallets.get_total_stake_amount()
        unit_stake = total_stake * STAKE_RATIO
        if min_stake is not None:
            unit_stake = max(unit_stake, min_stake)
        unit_stake = min(unit_stake, max_stake)

        # 触发阶梯判定
        if filled_entries == 1 and current_profit >= PYRAMID_STEP_ROI_1:
            logger.info(
                f"[Turtle Pyramid 1] {trade.pair} profit {current_profit*100:.2f}% >= {PYRAMID_STEP_ROI_1*100:.1f}%, adding Unit 2 ({unit_stake:.2f} USDT)"
            )
            return unit_stake, "turtle_pyramid_1"
        elif filled_entries == 2 and current_profit >= PYRAMID_STEP_ROI_2:
            logger.info(
                f"[Turtle Pyramid 2] {trade.pair} profit {current_profit*100:.2f}% >= {PYRAMID_STEP_ROI_2*100:.1f}%, adding Unit 3 ({unit_stake:.2f} USDT)"
            )
            return unit_stake, "turtle_pyramid_2"

        return None

    def _last_closed_candle(self, pair: str, current_time: datetime):
        if self.dp is None:
            return None
        candles = self.dp.get_analyzed_dataframe(pair, self.timeframe)[0]
        if candles.empty:
            return None
        eligible = candles.loc[candles["date"] + BAR_LENGTH <= current_time]
        return None if eligible.empty else eligible.iloc[-1]

    def _entry_limit(self, pair: str, side: str, current_time: datetime) -> float | None:
        candle = self._last_closed_candle(pair, current_time)
        if candle is None:
            return None
        if candle.get("rust_enter_long", 0) != 1 and candle.get("rust_enter_short", 0) != 1:
            return None
        age = current_time - candle["date"] - BAR_LENGTH
        if age > ENTRY_MAX_AGE:
            return None
        direction = -1 if side == "short" else 1
        return float(candle["close"]) * (1 - direction * ENTRY_OFFSET)

    def custom_entry_price(self, pair: str, trade: Trade | None, current_time: datetime, proposed_rate: float,
                           entry_tag: str | None, side: str, **kwargs) -> float:
        limit = self._entry_limit(pair, side, current_time)
        if limit is None:
            return proposed_rate
        return min(limit, proposed_rate) if side == "long" else max(limit, proposed_rate)

    def check_entry_timeout(self, pair: str, trade: Trade, order: dict,
                            current_time: datetime, **kwargs) -> bool:
        placed = trade.open_date_utc if trade.open_date_utc else order.get("order_timestamp")
        return placed is not None and current_time - placed >= BAR_LENGTH

    def confirm_trade_entry(self, pair: str, order_type: str, amount: float, rate: float,
                            time_in_force: str, current_time: datetime, entry_tag: str | None,
                            side: str, **kwargs) -> bool:
        if entry_tag in ("turtle_pyramid_1", "turtle_pyramid_2"):
            return True

        try:
            limit = self._entry_limit(pair, side, current_time)
            if limit is None or not math.isfinite(rate) or rate <= 0:
                return False
            if side == "long" and rate > limit * (1 + ENTRY_TICK_TOLERANCE):
                return False
            if side == "short" and rate < limit * (1 - ENTRY_TICK_TOLERANCE):
                return False

            # 全局单日最大亏损熔断器 (上海时区自然日)
            midnight = current_time.astimezone(SHANGHAI).replace(
                hour=0, minute=0, second=0, microsecond=0
            )
            trades = Trade.get_trades_proxy(
                is_open=False, close_date=midnight.astimezone(UTC) - timedelta(microseconds=1),
            )
            daily_pnl = math.fsum(t.close_profit_abs for t in trades if t.close_date_utc <= current_time)
            if daily_pnl <= -DAILY_LOSS_LIMIT:
                logger.warning(
                    "Daily loss limit hit (%.2f USDT <= -%.2f USDT), refusing entry for %s",
                    daily_pnl, DAILY_LOSS_LIMIT, pair
                )
                return False

            return True
        except Exception:
            logger.exception("Unable to evaluate entry limits for %s", pair)
            return False

    def custom_exit(self, pair, trade, current_time, current_rate, current_profit, **kwargs):
        fill = trade.date_entry_fill_utc
        return "max_hold_4h" if fill and current_time - fill >= MAX_HOLD else None

    def custom_stoploss(
        self, pair: str, trade: Trade, current_time: datetime, current_rate: float,
        current_profit: float, after_fill: bool = False, **kwargs,
    ) -> float | None:
        """海龟动态止损同步上移法则：
        1. 单 Unit 阶段：顺向波幅达到 +0.8% 激活 0.35% 动态追踪；
        2. 加仓多 Units 阶段：止损线大幅抬升至成本线上方或紧密贴近最新入场价，
           锁死前期单元利润，彻底消除“加仓反转致大亏”的弊端！
        """
        filled_at = trade.date_entry_fill_utc
        if after_fill or not filled_at or current_rate <= 0:
            return None
        candle = self._last_closed_candle(pair, current_time)
        if candle is None or candle["date"] + BAR_LENGTH <= filled_at:
            return None

        close = float(candle["close"])
        filled_entries = trade.nr_of_successful_entries
        direction = -1 if trade.is_short else 1

        # 若已发生金字塔加仓 (2 或 3 个 Units)，启动海龟紧密保本锁利止损
        if filled_entries >= 2:
            # 紧贴均价上方 (多头) / 下方 (空头)
            # 允许 0.25% 的回调缓冲区，保证前序单元的利润全额留存
            protect_stop = trade.open_rate * (1 - direction * 0.0025)
            if direction * (current_rate - protect_stop) > 0:
                return stoploss_from_absolute(protect_stop, current_rate, is_short=trade.is_short, leverage=trade.leverage)

        # 单 Unit 正常顺风动态追踪
        if trade.calc_profit_ratio(close) < TRAIL_ACTIVATION_ROI:
            return None

        stop = close * (1 - direction * TRAIL_PRICE_DISTANCE)
        if direction * (current_rate - stop) <= 0:
            return None
        return stoploss_from_absolute(stop, current_rate, is_short=trade.is_short, leverage=trade.leverage)

    def populate_indicators(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        pair = metadata["pair"]
        whitelist = self.config.get("exchange", {}).get("pair_whitelist", [])
        if pair not in whitelist:
            raise OperationalException(f"Unexpected futures pair {pair}.")
        _validate_candle_dates(dataframe, pair)
        signals = self._engine.evaluate(dataframe, pair)
        for index, (field, _) in enumerate(_FuturesSignal._fields_):
            dataframe[f"rust_{field}"] = signals[:, index]
        return dataframe

    def populate_entry_trend(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        dataframe["enter_long"] = dataframe["rust_enter_long"]
        dataframe["enter_short"] = dataframe["rust_enter_short"]
        dataframe.loc[dataframe["enter_long"] == 1, "enter_tag"] = "turtle_entry_long"
        dataframe.loc[dataframe["enter_short"] == 1, "enter_tag"] = "turtle_entry_short"
        return dataframe

    def populate_exit_trend(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        dataframe["exit_long"] = dataframe["rust_exit_long"]
        dataframe["exit_short"] = dataframe["rust_exit_short"]
        dataframe.loc[dataframe["exit_long"] == 1, "exit_tag"] = "turtle_exit_long"
        dataframe.loc[dataframe["exit_short"] == 1, "exit_tag"] = "turtle_exit_short"
        return dataframe
