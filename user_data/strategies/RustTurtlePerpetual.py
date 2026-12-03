"""将 Rust 海龟通道规则接入 Gate ETHUSDT 逐仓模拟交易。"""

import ctypes
import logging
import math
from datetime import datetime, timedelta
from functools import cached_property

import numpy as np
from pandas import DataFrame

from freqtrade.constants import Config
from freqtrade.enums import MarginMode, RunMode, TradingMode
from freqtrade.exceptions import OperationalException
from freqtrade.exchange import (
    ROUND_DOWN, ROUND_UP, amount_to_contracts, contracts_to_amount, price_to_precision, timeframe_to_prev_date,
)
from freqtrade.persistence import Order, Trade
from freqtrade.strategy import IStrategy, stoploss_from_absolute

if __package__:
    from .RustTrend import _Candle, _SignalEngine, _validate_candle_dates
else:
    from RustTrend import _Candle, _SignalEngine, _validate_candle_dates


PAIR = "ETH/USDT:USDT"
TIMEFRAME = "4h"
BAR_LENGTH = timedelta(hours=4)
ENTRY_MAX_AGE = timedelta(seconds=60)
SIGNAL_FIELDS = ("enter_long", "exit_long", "enter_short", "exit_short")
MIN_MARGIN_FRACTION = 0.10
MAX_MARGIN_FRACTION = 0.15
logger = logging.getLogger(__name__)


class _TurtleSignal(ctypes.Structure):
    # ctypes 与 Rust repr(C) 使用同一自然对齐，ATR 前的填充由 ABI 决定。
    _fields_ = [(field, ctypes.c_uint8) for field in SIGNAL_FIELDS] + [("atr", ctypes.c_double)]


class _TurtleSignalEngine(_SignalEngine):
    def __init__(
        self, entry_period: int, exit_period: int, *, export: str = "rust_quant_turtle_signals",
        signal_type: type[ctypes.Structure] = _TurtleSignal, confirmation_mode: int | None = None,
    ) -> None:
        super().__init__(export, signal_type)
        native_evaluate = self._evaluate
        arguments = [ctypes.POINTER(_Candle), ctypes.c_size_t, ctypes.c_size_t, ctypes.c_size_t]
        options = (entry_period, exit_period)
        if confirmation_mode is not None:
            arguments.append(ctypes.c_uint8)
            options += (confirmation_mode,)
        native_evaluate.argtypes = [*arguments, ctypes.POINTER(signal_type)]

        def evaluate_with_periods(candles, length, output):
            return native_evaluate(candles, length, *options, output)

        self._evaluate = evaluate_with_periods


def _signal_anchor(tag: str | None, side: str) -> tuple[int, float] | None:
    if not isinstance(tag, str) or side not in ("long", "short"):
        return None
    try:
        label, timestamp, atr = tag.split(":")
        anchor = int(timestamp), float(atr)
    except ValueError:
        return None
    if label != f"turtle_{side}" or anchor[0] <= 0 or not math.isfinite(anchor[1]) or anchor[1] <= 0:
        return None
    return anchor


def _stop_price(rate: float, atr: float, side: str) -> float:
    return rate + (2.0 * atr if side == "short" else -2.0 * atr)


def _round_stop_price(trade: Trade, price: float) -> float:
    return price_to_precision(
        price, trade.price_precision, trade.precision_mode_price,
        rounding_mode=ROUND_DOWN if trade.is_short else ROUND_UP,
    )


def _before_liquidation(rate: float, stop: float, liquidation: float | None, side: str) -> bool:
    if liquidation is None or not all(map(math.isfinite, (rate, stop, liquidation))):
        return False
    if side == "short":
        return 0 < rate < stop < liquidation
    return 0 <= liquidation < stop < rate


class RustTurtlePerpetual(IStrategy):
    INTERFACE_VERSION = 3
    timeframe = TIMEFRAME
    startup_candle_count = 160
    process_only_new_candles = True
    can_short = True
    channel_entry_period = 20
    channel_exit_period = 10
    margin_fraction = 0.125
    research_leverage = 3.0
    allowed_pairs = (PAIR,)
    framework_slot_limit = 1
    _signal_type = _TurtleSignal
    _parse_signal_anchor = staticmethod(_signal_anchor)

    minimal_roi = {}
    # 成交后立即改为固定 2N。框架初始化阶段的兜底止损不得充当策略止损。
    stoploss = -0.99
    trailing_stop = False
    use_custom_stoploss = True
    use_exit_signal = True
    exit_profit_only = False
    position_adjustment_enable = False
    ignore_buying_expired_candle_after = int(ENTRY_MAX_AGE.total_seconds())
    order_types = {
        "entry": "limit", "exit": "limit", "stoploss": "limit", "stoploss_on_exchange": False,
    }
    order_time_in_force = {"entry": "IOC", "exit": "IOC"}

    def __init__(self, config: Config) -> None:
        if config.get("runmode") == RunMode.LIVE or config.get("dry_run") is not True:
            raise OperationalException("RustTurtlePerpetual requires backtesting or dry run.")
        super().__init__(config)

    @cached_property
    def _engine(self) -> _TurtleSignalEngine:
        return _TurtleSignalEngine(self.channel_entry_period, self.channel_exit_period)

    def bot_start(self, **kwargs) -> None:
        exchange = self.config["exchange"]
        if (
            self.timeframe != TIMEFRAME
            or self.config.get("trading_mode") != TradingMode.FUTURES
            or self.config.get("margin_mode") != MarginMode.ISOLATED
            or self.config.get("stake_currency") != "USDT"
            or self.config.get("max_open_trades") != self.framework_slot_limit
            or self.position_adjustment_enable
            or not self.use_custom_stoploss
            or not self.use_exit_signal
            or self.exit_profit_only
            or self.minimal_roi
            or self.trailing_stop
            or self.config.get("position_stacking", False)
            or exchange.get("name") != "gate"
            or exchange.get("pair_whitelist") != list(self.allowed_pairs)
        ):
            raise OperationalException("Expected isolated Gate 4h markets and the Turtle pair and position limits.")
        if (
            not isinstance(self.channel_entry_period, int)
            or not isinstance(self.channel_exit_period, int)
            or not 1 <= self.channel_exit_period <= self.channel_entry_period < self.startup_candle_count
            or not MIN_MARGIN_FRACTION <= self.margin_fraction <= MAX_MARGIN_FRACTION
            or not math.isfinite(self.research_leverage)
            or self.research_leverage < 1.0
        ):
            raise OperationalException("Invalid Turtle channel, fixed margin fraction, or leverage.")
        wallet = self.config.get("dry_run_wallet")
        stake = self.config.get("stake_amount")
        if (
            not isinstance(wallet, (int, float)) or isinstance(wallet, bool)
            or not math.isfinite(wallet) or wallet <= 0
            or not isinstance(stake, (int, float)) or isinstance(stake, bool)
            or not math.isfinite(stake) or stake <= 0
            or (self.config.get("runmode") == RunMode.DRY_RUN
                and not math.isclose(stake, wallet * self.margin_fraction, rel_tol=1e-12))
            or not 0 < self.config.get("liquidation_buffer", 0.05) < 1
        ):
            raise OperationalException("Turtle requires a fixed initial-wallet stake and positive liquidation buffer.")
        self._fixed_margin = wallet * self.margin_fraction
        self._min_margin = wallet * MIN_MARGIN_FRACTION
        self._max_margin = wallet * MAX_MARGIN_FRACTION

        dp = getattr(self, "dp", None)
        if not dp:
            raise OperationalException("Turtle strategy requires a Freqtrade data provider.")
        # 复用 Freqtrade 2026.11 的交易所精度与真实维护保证金档位。
        self._gate = dp._exchange
        for pair in self.allowed_pairs:
            market = dp.market(pair)
            if not market or not market.get("swap") or not market.get("linear") or market.get("settle") != "USDT":
                raise OperationalException(f"{pair} is not an available USDT-settled perpetual contract.")
            limit = self._gate.get_max_leverage(pair, self._fixed_margin)
            if not math.isfinite(limit) or limit < self.research_leverage:
                raise OperationalException(f"{pair} allows {limit:g}x for margin {self._fixed_margin:g}.")
            self._gate.get_maintenance_ratio_and_amt(pair, self._fixed_margin * self.research_leverage)
        _ = self._engine

    def leverage(
        self, pair, current_time, current_rate, proposed_leverage, max_leverage, entry_tag, side, **kwargs,
    ) -> float:
        return self.research_leverage

    def custom_stake_amount(
        self, pair, current_time, current_rate, proposed_stake, min_stake, max_stake,
        leverage, entry_tag, side, **kwargs,
    ) -> float:
        # Freqtrade 已对实际杠杆截断。保证金来自初始余额及 Gate 数量精度，余额不足则跳过。
        if pair not in self.allowed_pairs or leverage != self.research_leverage:
            return 0.0
        try:
            sizing = self._entry_size(pair, current_rate)
            if sizing is None:
                return 0.0
            offered, amount = sizing
            realized = amount * current_rate / leverage
            if not 0 < offered <= max_stake or (min_stake is not None and not min_stake <= realized):
                return 0.0
            return offered
        except Exception:
            logger.exception("Unable to size Turtle entry for %s", pair)
            return 0.0

    def _entry_size(self, pair: str, rate: float) -> tuple[float, float] | None:
        if not math.isfinite(rate) or rate <= 0:
            return None
        leverage = self.research_leverage
        offered = self._fixed_margin
        requested = offered / rate * leverage
        amount = self._gate.amount_to_contract_precision(pair, requested)
        if amount * rate / leverage < self._min_margin - self._min_margin * 1e-12:
            # 仅当向下截断会越过 10% 下限，取下一档有效数量。微小余量抵消报价反算误差。
            contract_size = self._gate.get_contract_size(pair)
            amount_precision = self._gate.get_precision_amount(pair)
            precision_mode = self._gate.precisionMode
            if not contract_size or amount_precision is None or precision_mode is None:
                return None
            contracts = price_to_precision(
                amount_to_contracts(requested, contract_size), amount_precision, precision_mode,
                rounding_mode=ROUND_UP,
            )
            amount = contracts_to_amount(contracts, contract_size)
            offered = (amount * rate / leverage) * (1 + 1e-12)
            if self._gate.amount_to_contract_precision(pair, offered / rate * leverage) != amount:
                return None
        margin = amount * rate / leverage
        if not self._within_margin_limits(margin):
            return None
        return offered, amount

    def _within_margin_limits(self, margin: float) -> bool:
        return self._min_margin * (1 - 1e-12) <= margin <= self._max_margin * (1 + 1e-12)

    def _entry_is_fresh(self, signal_time: int, when: datetime | None) -> bool:
        if when is None:
            return False
        execution_open = timeframe_to_prev_date(self.timeframe, when)
        anchor_time = int((execution_open - BAR_LENGTH).timestamp())
        max_age = ENTRY_MAX_AGE if self.config.get("runmode") == RunMode.DRY_RUN else timedelta(0)
        return signal_time == anchor_time and timedelta(0) <= when - execution_open <= max_age

    def confirm_trade_entry(
        self, pair, order_type, amount, rate, time_in_force, current_time, entry_tag, side, **kwargs,
    ) -> bool:
        try:
            anchor = self._parse_signal_anchor(entry_tag, side)
            if pair not in self.allowed_pairs or anchor is None or not math.isfinite(rate) or rate <= 0:
                return False
            if not self._entry_is_fresh(anchor[0], current_time):
                return False

            # 回测传入已完成精度处理的数量，模拟交易在确认后才由交易所接口截断。
            sizing = self._entry_size(pair, rate)
            if sizing is None:
                return False
            offered, rounded = sizing
            accepted_amounts = (rounded,)
            if self.config.get("runmode") == RunMode.DRY_RUN:
                accepted_amounts += (offered / rate * self.research_leverage,)
            if not any(
                math.isclose(amount, candidate, rel_tol=1e-12, abs_tol=1e-12)
                for candidate in accepted_amounts
            ):
                return False
            margin = rounded * rate / self.research_leverage
            stop = _stop_price(rate, anchor[1], side)
            liquidation = self._gate.get_liquidation_price(
                pair, rate, side == "short", rounded, margin, self.research_leverage, wallet_balance=margin,
            )
            return _before_liquidation(rate, stop, liquidation, side)
        except Exception:
            # 确认回调出现异常时，Freqtrade 默认允许开仓。这里显式拒绝。
            logger.exception("Unable to verify Turtle entry risk for %s", pair)
            return False

    def check_entry_timeout(
        self, pair: str, trade: Trade, order: Order, current_time: datetime, **kwargs,
    ) -> bool:
        if self.config.get("runmode") != RunMode.DRY_RUN:
            return False
        # 模拟撮合器会保留未立即成交的 IOC，按信号的起算时点检查失效。
        anchor = self._parse_signal_anchor(trade.enter_tag, trade.trade_direction)
        return anchor is None or not self._entry_is_fresh(anchor[0], current_time)

    def custom_stoploss(
        self, pair: str, trade: Trade, current_time: datetime, current_rate: float,
        current_profit: float, after_fill: bool, **kwargs,
    ) -> float | None:
        if (not after_fill or not math.isfinite(current_rate) or current_rate <= 0
            or trade.leverage != self.research_leverage):
            return None
        side = "short" if trade.is_short else "long"
        anchor = self._parse_signal_anchor(trade.enter_tag, side)
        if anchor is None:
            return None
        stop = _round_stop_price(trade, _stop_price(trade.open_rate, anchor[1], side))
        if not _before_liquidation(trade.open_rate, stop, trade.liquidation_price, side):
            return None
        # 此处使用实际成交价设定绝对止损。普通行情循环不移动该止损。
        risk = stoploss_from_absolute(stop, current_rate, is_short=trade.is_short, leverage=trade.leverage)
        if risk <= 0:
            return None
        direction = 1 if trade.is_short else -1
        # 框架从收益率反算止损时，浮点偏差可能跨一个报价档。校验其最终会保存的价格。
        for candidate in (risk, risk + 2 * math.ulp(stop / current_rate) * trade.leverage):
            roundtrip = current_rate * (1 + direction * (candidate / trade.leverage))
            if math.isclose(_round_stop_price(trade, roundtrip), stop, rel_tol=1e-14, abs_tol=1e-14):
                return candidate
        return None

    def custom_exit(self, pair, trade, current_time, current_rate, current_profit, **kwargs):
        if not trade.has_open_position:
            return None
        side = "short" if trade.is_short else "long"
        anchor = self._parse_signal_anchor(trade.enter_tag, side)
        if anchor is None or trade.leverage != self.research_leverage:
            return "turtle_unprotected"
        # Freqtrade 先查询模拟成交，再检查委托超时。已经迟到成交的仓位应退出。
        if (self.config.get("runmode") == RunMode.DRY_RUN
            and not self._entry_is_fresh(anchor[0], trade.date_entry_fill_utc)):
            return "turtle_stale_fill"
        stop = _round_stop_price(trade, _stop_price(trade.open_rate, anchor[1], side))
        if not _before_liquidation(trade.open_rate, stop, trade.liquidation_price, side):
            return "turtle_unprotected"
        try:
            # 数量按提交价核对，保证金按实际成交价核对，允许额度内的成交价改善。
            order_rate = trade.open_rate_requested if trade.open_rate_requested is not None else trade.open_rate
            sizing = self._entry_size(pair, order_rate)
            if sizing is None:
                return "turtle_margin_mismatch"
            _, rounded = sizing
            realized_margin = trade.amount * trade.open_rate / trade.leverage
            if (
                not math.isclose(trade.amount, rounded, rel_tol=1e-12, abs_tol=1e-12)
                or not self._within_margin_limits(realized_margin)
                or not math.isclose(trade.stake_amount, realized_margin, rel_tol=1e-12, abs_tol=1e-12)
            ):
                return "turtle_margin_mismatch"
        except Exception:
            logger.exception("Unable to verify filled Turtle margin for %s", pair)
            return "turtle_margin_mismatch"
        # 异常未安装固定 2N 或价格被改写时请求退出，不把兜底止损当作策略止损。
        installed = trade.stop_loss
        if installed is None or not math.isclose(installed, stop, rel_tol=1e-14, abs_tol=1e-14):
            return "turtle_unprotected"
        return None

    def populate_indicators(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        pair = metadata["pair"]
        if pair not in self.allowed_pairs:
            raise OperationalException(f"Unexpected Turtle pair {pair}.")
        _validate_candle_dates(dataframe, pair)
        raw = self._engine.evaluate(dataframe, pair)
        signals = raw.view(np.dtype(self._signal_type)).reshape(-1)
        for field, _ in self._signal_type._fields_:
            dataframe[f"rust_{field}"] = signals[field]
        return dataframe

    def populate_entry_trend(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        for side in ("long", "short"):
            column = f"enter_{side}"
            dataframe[column] = dataframe[f"rust_{column}"]
            entered = dataframe[column].eq(1)
            if entered.any():
                # 标签随订单及交易记录持久化，重启后仍使用信号 K 线的 N，避免读取未来波动。
                anchors = dataframe.loc[entered, ["date", "rust_atr"]].itertuples(index=False, name=None)
                dataframe.loc[entered, "enter_tag"] = [
                    f"turtle_{side}:{int(date.timestamp())}:{float(atr):.17g}" for date, atr in anchors
                ]
        return dataframe

    def populate_exit_trend(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        for side in ("long", "short"):
            column = f"exit_{side}"
            dataframe[column] = dataframe[f"rust_{column}"]
            dataframe.loc[dataframe[column].eq(1), "exit_tag"] = f"turtle_{side}_channel_exit"
        return dataframe
