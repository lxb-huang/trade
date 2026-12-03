"""把 Rust 多空信号接入 ETHUSDT 逐仓永续合约回测和模拟交易。"""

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


PAIR = "ETH/USDT:USDT"
LEVERAGE = 200.0
DAILY_TARGET = 200.0
DAILY_LOSS_LIMIT = 40.0
SHANGHAI = timezone(timedelta(hours=8))
ENTRY_OFFSET = 0.0006
ENTRY_TICK_TOLERANCE = 0.00001
ENTRY_MAX_AGE = timedelta(seconds=59)
BAR_LENGTH = timedelta(minutes=5)
TRAIL_ACTIVATION_ROI = 0.50
TRAIL_PRICE_DISTANCE = 0.0015
MAX_HOLD = timedelta(hours=2)
logger = logging.getLogger(__name__)


class _FuturesSignal(ctypes.Structure):
    # 字段顺序对应 Rust 的 RawFuturesSignal。
    _fields_ = [(name, ctypes.c_uint8) for name in (
        "enter_long", "exit_long", "enter_short", "exit_short",
    )]


class RustEthPerpetual(IStrategy):
    INTERFACE_VERSION = 3
    timeframe = "5m"
    startup_candle_count = 120
    process_only_new_candles = True
    can_short = True
    minimal_roi = {}
    # Freqtrade 的止损按杠杆后的仓位收益率定义。200 倍下，0.24 对应约 0.12% 价格变动。
    stoploss = -0.24
    trailing_stop = False
    use_custom_stoploss = True
    use_exit_signal = True
    exit_profit_only = False
    position_adjustment_enable = False
    ignore_buying_expired_candle_after = 59
    order_types = {
        "entry": "limit", "exit": "limit", "stoploss": "limit", "stoploss_on_exchange": False,
    }
    order_time_in_force = {"entry": "GTC", "exit": "IOC"}

    def __init__(self, config: Config) -> None:
        if config.get("runmode") == RunMode.LIVE or config.get("dry_run") is not True:
            raise OperationalException("RustEthPerpetual requires backtesting or dry run.")
        super().__init__(config)

    @property
    def protections(self) -> list[dict]:
        return [{"method": "CooldownPeriod", "stop_duration_candles": 6}]

    def version(self) -> str:
        return "pullback-2.0"

    @cached_property
    def _engine(self) -> _SignalEngine:
        return _SignalEngine("rust_quant_futures_signals", _FuturesSignal)

    def bot_start(self, **kwargs) -> None:
        exchange = self.config["exchange"]
        if (
            self.config.get("trading_mode") != TradingMode.FUTURES
            or self.config.get("margin_mode") != MarginMode.ISOLATED
            or self.config.get("stake_currency") != "USDT"
            or self.config.get("max_open_trades") != 1
            or self.position_adjustment_enable
            or self.timeframe != "5m"
            or exchange.get("name") != "gate"
            or exchange.get("pair_whitelist") != [PAIR]
        ):
            raise OperationalException(f"Expected one isolated Gate {PAIR} 5m futures position.")
        stake = self.config.get("stake_amount")
        if not isinstance(stake, (int, float)) or not math.isfinite(stake) or stake <= 0:
            raise OperationalException("RustEthPerpetual requires a fixed positive margin per trade.")

        market = self.dp.market(PAIR) if self.dp else None
        if not market or not market.get("swap") or not market.get("linear") or market.get("settle") != "USDT":
            raise OperationalException(f"{PAIR} is not an available USDT-settled perpetual contract.")
        # DataProvider 没有公开档位方法。读取 2026.11 执行订单时使用的同一 Exchange 对象。
        limit = self.dp._exchange.get_max_leverage(PAIR, stake)
        if not math.isfinite(limit) or limit < LEVERAGE:
            raise OperationalException(f"{PAIR} allows {limit:g}x for margin {stake:g}, requires {LEVERAGE:g}x.")
        _ = self._engine
        logger.info("Gate leverage tier checked for %s: %.0fx at %.2f USDT margin", PAIR, LEVERAGE, stake)

    def leverage(
        self, pair, current_time, current_rate, proposed_leverage, max_leverage, entry_tag, side, **kwargs
    ) -> float:
        return LEVERAGE

    @staticmethod
    def _execution_bar(current_time: datetime) -> datetime:
        return current_time.replace(minute=current_time.minute // 5 * 5, second=0, microsecond=0)

    def _last_closed_candle(self, pair: str, current_time: datetime):
        if not self.dp:
            return None
        frame, _ = self.dp.get_analyzed_dataframe(pair, self.timeframe)
        if frame.empty:
            return None
        expected = self._execution_bar(current_time) - BAR_LENGTH
        # 回测细节周期和实时回调都只读取预期的前一根完整蜡烛。
        position = frame["date"].searchsorted(expected, side="left")
        if position == len(frame) or frame["date"].iat[position] != expected:
            return None
        return frame.iloc[position]

    def _entry_limit(self, pair: str, side: str, current_time: datetime) -> float | None:
        if pair != PAIR or side not in ("long", "short"):
            return None
        if current_time - self._execution_bar(current_time) > ENTRY_MAX_AGE:
            return None
        candle = self._last_closed_candle(pair, current_time)
        if candle is None or candle[f"rust_enter_{side}"] != 1:
            return None
        direction = 1 if side == "long" else -1
        return float(candle["close"]) * (1 - direction * ENTRY_OFFSET)

    def custom_entry_price(self, pair, trade, current_time, proposed_rate, entry_tag, side, **kwargs):
        limit = self._entry_limit(pair, side, current_time)
        if limit is None:
            return proposed_rate
        # 实时 proposed_rate 来自同侧盘口。取盘口与信号锚点之间更有利的价格。
        return min(limit, proposed_rate) if side == "long" else max(limit, proposed_rate)

    def custom_stake_amount(
        self, pair, current_time, current_rate, proposed_stake, min_stake, max_stake,
        leverage, entry_tag, side, **kwargs,
    ) -> float:
        # 此处取得的是 Freqtrade 截断后的实际杠杆，返回 0 会取消开仓。
        margin = self.config["stake_amount"]
        if pair != PAIR or leverage != LEVERAGE or not (0 < margin <= max_stake):
            return 0.0
        if min_stake is not None and margin < min_stake:
            return 0.0
        return margin

    def confirm_trade_entry(
        self, pair, order_type, amount, rate, time_in_force, current_time, entry_tag, side, **kwargs,
    ) -> bool:
        try:
            limit = self._entry_limit(pair, side, current_time)
            if limit is None or not math.isfinite(rate) or rate <= 0:
                return False
            # 框架可能裁剪自定义挂价。仅允许报价精度范围内的偏差及更优价格。
            if side == "long" and rate > limit * (1 + ENTRY_TICK_TOLERANCE):
                return False
            if side == "short" and rate < limit * (1 - ENTRY_TICK_TOLERANCE):
                return False
            midnight = current_time.astimezone(SHANGHAI).replace(hour=0, minute=0, second=0, microsecond=0)
            # 查询条件是严格大于，退一微秒保留恰在本地零点平仓的成交。
            trades = Trade.get_trades_proxy(
                pair=pair, is_open=False, close_date=midnight.astimezone(UTC) - timedelta(microseconds=1),
            )
            pnl = math.fsum(trade.close_profit_abs for trade in trades if trade.close_date_utc <= current_time)
            return -DAILY_LOSS_LIMIT < pnl < DAILY_TARGET
        except Exception:
            # 框架的 confirm_trade_entry 默认回退为 True，读取失败时在这里显式拒绝。
            logger.exception("Unable to evaluate entry limits for %s", pair)
            return False

    def custom_exit(self, pair, trade, current_time, current_rate, current_profit, **kwargs):
        fill = trade.date_entry_fill_utc
        return "max_hold_2h" if fill and current_time - fill >= MAX_HOLD else None

    def custom_stoploss(
        self, pair, trade, current_time, current_rate, current_profit, after_fill=False, **kwargs,
    ) -> float | None:
        filled_at = trade.date_entry_fill_utc
        if after_fill or not filled_at or current_rate <= 0:
            return None
        candle = self._last_closed_candle(pair, current_time)
        if candle is None or candle["date"] + BAR_LENGTH <= filled_at:
            return None
        close = float(candle["close"])
        if trade.calc_profit_ratio(close) < TRAIL_ACTIVATION_ROI:
            return None

        # 用已经收盘的价格计算净浮盈和跟踪止损。Freqtrade 只收紧原有止损。
        direction = -1 if trade.is_short else 1
        stop = close * (1 - direction * TRAIL_PRICE_DISTANCE)
        if direction * (current_rate - stop) <= 0:
            return None
        return stoploss_from_absolute(stop, current_rate, is_short=trade.is_short, leverage=trade.leverage)

    def populate_indicators(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        pair = metadata["pair"]
        if pair != PAIR:
            raise OperationalException(f"Unexpected futures pair {pair}.")
        _validate_candle_dates(dataframe, pair)
        signals = self._engine.evaluate(dataframe, pair)
        for index, (field, _) in enumerate(_FuturesSignal._fields_):
            dataframe[f"rust_{field}"] = signals[:, index]
        return dataframe

    def populate_entry_trend(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        dataframe["enter_long"] = dataframe["rust_enter_long"]
        dataframe["enter_short"] = dataframe["rust_enter_short"]
        dataframe.loc[dataframe["enter_long"] == 1, "enter_tag"] = "pullback_long"
        dataframe.loc[dataframe["enter_short"] == 1, "enter_tag"] = "pullback_short"
        return dataframe

    def populate_exit_trend(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        dataframe["exit_long"] = dataframe["rust_exit_long"]
        dataframe["exit_short"] = dataframe["rust_exit_short"]
        dataframe.loc[dataframe["exit_long"] == 1, "exit_tag"] = "pullback_long_invalidated"
        dataframe.loc[dataframe["exit_short"] == 1, "exit_tag"] = "pullback_short_invalidated"
        return dataframe
