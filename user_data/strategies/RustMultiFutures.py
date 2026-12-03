"""多币种横截面趋势轮动永续合约策略。
把 Rust 多空信号引擎接入 Gate 逐仓永续合约，支持多币种轮动、动态 10%~15% 保证金及 15x 稳健杠杆。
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
STAKE_RATIO = 0.12  # 单笔保证金占账户总净值的 12% (符合 10%~15% 指示)
DAILY_LOSS_LIMIT = 100.0  # 单日最大亏损硬熔断 (10% 本金防线)
SHANGHAI = timezone(timedelta(hours=8))
ENTRY_OFFSET = 0.0006
ENTRY_TICK_TOLERANCE = 0.00002
ENTRY_MAX_AGE = timedelta(seconds=59)
BAR_LENGTH = timedelta(minutes=5)
TRAIL_ACTIVATION_ROI = 0.12  # 15x 杠杆下，顺势 0.8% 触发追踪止盈 (+12% ROI)
TRAIL_PRICE_DISTANCE = 0.0035  # 追踪间距 0.35%
MAX_HOLD = timedelta(hours=4)
logger = logging.getLogger(__name__)


class _FuturesSignal(ctypes.Structure):
    # 字段顺序对应 Rust 的 RawFuturesSignal。
    _fields_ = [(name, ctypes.c_uint8) for name in (
        "enter_long", "exit_long", "enter_short", "exit_short",
    )]


class RustMultiFutures(IStrategy):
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
    # 15x 杠杆下，-0.20 止损对应价格逆行 1.33%，完全规避 5m 正常噪音
    stoploss = -0.20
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
            raise OperationalException("RustMultiFutures requires backtesting or dry run.")
        super().__init__(config)

    @property
    def protections(self) -> list[dict]:
        return [{"method": "CooldownPeriod", "stop_duration_candles": 4}]

    def version(self) -> str:
        return "multifutures-1.0"

    @cached_property
    def _engine(self) -> _SignalEngine:
        return _SignalEngine("rust_quant_futures_signals", _FuturesSignal)

    def bot_start(self, **kwargs) -> None:
        exchange = self.config["exchange"]
        if (
            self.config.get("trading_mode") != TradingMode.FUTURES
            or self.config.get("margin_mode") != MarginMode.ISOLATED
            or self.config.get("stake_currency") != "USDT"
            or self.position_adjustment_enable
            or self.timeframe != "5m"
            or exchange.get("name") != "gate"
        ):
            raise OperationalException("Expected isolated Gate 5m futures trading mode.")

        whitelist = exchange.get("pair_whitelist", [])
        if not whitelist:
            raise OperationalException("RustMultiFutures requires at least one pair in whitelist.")

        for pair in whitelist:
            market = self.dp.market(pair) if self.dp else None
            if not market or not market.get("swap") or not market.get("linear") or market.get("settle") != "USDT":
                raise OperationalException(f"{pair} is not an available USDT-settled perpetual contract.")
            limit = self.dp._exchange.get_max_leverage(pair, 200.0)
            if not math.isfinite(limit) or limit < LEVERAGE:
                raise OperationalException(f"{pair} allows {limit:g}x, requires {LEVERAGE:g}x.")

        _ = self._engine
        logger.info("RustMultiFutures initialized with %d pairs at %.0fx leverage", len(whitelist), LEVERAGE)

    def leverage(
        self, pair: str, current_time: datetime, current_rate: float,
        proposed_leverage: float, max_leverage: float, entry_tag: str | None,
        side: str, **kwargs,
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
        position = frame["date"].searchsorted(expected, side="left")
        if position == len(frame) or frame["date"].iat[position] != expected:
            return None
        return frame.iloc[position]

    def _entry_limit(self, pair: str, side: str, current_time: datetime) -> float | None:
        if side not in ("long", "short"):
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
        return min(limit, proposed_rate) if side == "long" else max(limit, proposed_rate)

    def custom_stake_amount(
        self, pair: str, current_time: datetime, current_rate: float,
        proposed_stake: float, min_stake: float | None, max_stake: float,
        leverage: float, entry_tag: str | None, side: str, **kwargs,
    ) -> float:
        # 获取账户总资产并按 12% 分配单笔保证金
        if self.wallets:
            total_equity = self.wallets.get_total_stake_amount()
        else:
            total_equity = float(self.config.get("dry_run_wallet", 1000.0))

        margin = total_equity * STAKE_RATIO
        if max_stake is not None and margin > max_stake:
            margin = max_stake
        if min_stake is not None and margin < min_stake:
            return 0.0
        return margin

    def confirm_trade_entry(
        self, pair: str, order_type: str, amount: float, rate: float,
        time_in_force: str, current_time: datetime, entry_tag: str | None,
        side: str, **kwargs,
    ) -> bool:
        try:
            limit = self._entry_limit(pair, side, current_time)
            if limit is None or not math.isfinite(rate) or rate <= 0:
                return False
            if side == "long" and rate > limit * (1 + ENTRY_TICK_TOLERANCE):
                return False
            if side == "short" and rate < limit * (1 - ENTRY_TICK_TOLERANCE):
                return False

            # 全局日内最大亏损熔断保护
            midnight = current_time.astimezone(SHANGHAI).replace(hour=0, minute=0, second=0, microsecond=0)
            trades = Trade.get_trades_proxy(
                is_open=False, close_date=midnight.astimezone(UTC) - timedelta(microseconds=1),
            )
            daily_pnl = math.fsum(trade.close_profit_abs for trade in trades if trade.close_date_utc <= current_time)
            if daily_pnl <= -DAILY_LOSS_LIMIT:
                logger.warning("Daily loss limit hit (%.2f USDT <= -%.2f USDT), refusing entry for %s", daily_pnl, DAILY_LOSS_LIMIT, pair)
                return False

            return True
        except Exception:
            logger.exception("Unable to evaluate entry limits for %s", pair)
            return False

    def custom_exit(self, pair, trade, current_time, current_rate, current_profit, **kwargs):
        fill = trade.date_entry_fill_utc
        return "max_hold_4h" if fill and current_time - fill >= MAX_HOLD else None

    def custom_stoploss(
        self, pair: str, trade, current_time: datetime, current_rate: float,
        current_profit: float, after_fill: bool = False, **kwargs,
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

        # 顺风达标后启动跟踪止损
        direction = -1 if trade.is_short else 1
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
        dataframe.loc[dataframe["enter_long"] == 1, "enter_tag"] = "pullback_long"
        dataframe.loc[dataframe["enter_short"] == 1, "enter_tag"] = "pullback_short"
        return dataframe

    def populate_exit_trend(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        dataframe["exit_long"] = dataframe["rust_exit_long"]
        dataframe["exit_short"] = dataframe["rust_exit_short"]
        dataframe.loc[dataframe["exit_long"] == 1, "exit_tag"] = "pullback_long_invalidated"
        dataframe.loc[dataframe["exit_short"] == 1, "exit_tag"] = "pullback_short_invalidated"
        return dataframe
