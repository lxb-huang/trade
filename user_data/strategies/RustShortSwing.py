"""双层超级趋势非对称短线波段组合策略（Dual-Supertrend Short Swing）。

支持 Gate BTC/ETH/SOL USDT 逐仓永续合约的 5m / 15m / 30m 短线波段交易：
1. Rust 原生引擎（`rust_quant_short_swing_signals`）以严格因果方式计算快/慢双层超级趋势、
   Wilder ATR 与可选 EMA 趋势过滤；
2. 慢速超级趋势界定当前短线波段主潮并在反转时退出，快速超级趋势捕捉顺潮波段启动点并给出紧止损参考带；
3. 采用波动率等风险定仓 + 净值复利 + 三币种独立并发仓位 + 冷却防连击，并强制逐仓强平前硬止损校验。
"""

import ctypes
import logging
import math
from datetime import datetime, timedelta
from functools import cached_property

import numpy as np
import pandas as pd
from pandas import DataFrame

from freqtrade.constants import Config
from freqtrade.enums import MarginMode, RunMode, TradingMode
from freqtrade.exceptions import OperationalException
from freqtrade.exchange import timeframe_to_minutes, timeframe_to_prev_date
from freqtrade.persistence import Order, Trade
from freqtrade.strategy import IStrategy, stoploss_from_absolute

if __package__:
    from .RustTrend import _Candle, _SignalEngine, _validate_candle_dates
    from .RustTurtlePerpetual import _before_liquidation, _round_stop_price
else:
    from RustTrend import _Candle, _SignalEngine, _validate_candle_dates
    from RustTurtlePerpetual import _before_liquidation, _round_stop_price


PORTFOLIO_PAIRS = ("BTC/USDT:USDT", "ETH/USDT:USDT", "SOL/USDT:USDT")
SOL_PAIR = PORTFOLIO_PAIRS[2]
HOURLY_VOL_FAST_WINDOW = 72
HOURLY_VOL_SLOW_WINDOW = 480
ALLOWED_TIMEFRAMES = ("5m", "15m", "30m")
SIGNAL_FIELDS = ("enter_long", "exit_long", "enter_short", "exit_short")
SHORT_SWING_SETTINGS = {
    "atr_period",
    "fast_mult",
    "slow_mult",
    "ema_fast_period",
    "ema_slow_period",
    "atr_long_period",
    "min_vol_ratio",
    "stop_atr_multiplier",
    "min_stop_atr_multiplier",
    "use_band_stop",
    "cooldown_candles",
    "portfolio_cap",
    "risk_fraction",
    "max_notional_fraction",
    "max_total_notional_fraction",
    "research_leverage",
    "compound_wallet",
    "pyramid_arm_atr",
    "pyramid_max_adds",
    "pyramid_size_mult",
    "pyramid_max_pair_notional_mult",
    "pyramid_lock_be_offset",
    "early_stop_arm_atr",
    "max_stop_liq_ratio",
    "consensus_mode",
    "fast_reentry_only",
    "same_dir_risk_decay",
    "btc_long_momentum_hours",
    "sol_trend_lookback_hours",
    "short_vol_ratio_min",
}
INT_SETTINGS = {
    "atr_period",
    "ema_fast_period",
    "ema_slow_period",
    "atr_long_period",
    "cooldown_candles",
    "portfolio_cap",
    "pyramid_max_adds",
    "consensus_mode",
    "btc_long_momentum_hours",
    "sol_trend_lookback_hours",
}
BOOL_SETTINGS = {"use_band_stop", "compound_wallet", "fast_reentry_only"}
MAX_RISK_FRACTION = 0.05
MIN_EQUITY_FLOOR = 100.0
ENTRY_MAX_AGE = timedelta(seconds=60)
logger = logging.getLogger(__name__)


class _ShortSwingSignal(ctypes.Structure):
    # 与 Rust `FfiShortSwingSignal` (repr(C)) 内存布局严格一致：4 × u8 + 4B padding + 2 × f64。
    _fields_ = [(field, ctypes.c_uint8) for field in SIGNAL_FIELDS] + [
        ("atr", ctypes.c_double),
        ("stop_band", ctypes.c_double),
    ]


class _ShortSwingV4Signal(ctypes.Structure):
    # 与 Rust `FfiShortSwingV4Signal` (repr(C)) 内存布局严格一致：4 × u8 + 4B padding + 3 × f64。
    _fields_ = [(field, ctypes.c_uint8) for field in SIGNAL_FIELDS] + [
        ("atr", ctypes.c_double),
        ("stop_band", ctypes.c_double),
        ("signal_strength", ctypes.c_double),
    ]


class _ShortSwingSignalEngine(_SignalEngine):
    def __init__(
        self,
        atr_period: int,
        fast_mult: float,
        slow_mult: float,
        ema_fast_period: int,
        ema_slow_period: int,
        atr_long_period: int,
        min_vol_ratio: float,
    ) -> None:
        super().__init__("rust_quant_short_swing_signals", _ShortSwingSignal)
        native_evaluate = self._evaluate
        native_evaluate.argtypes = [
            ctypes.POINTER(_Candle),
            ctypes.c_size_t,
            ctypes.c_size_t,
            ctypes.c_double,
            ctypes.c_double,
            ctypes.c_size_t,
            ctypes.c_size_t,
            ctypes.c_size_t,
            ctypes.c_double,
            ctypes.POINTER(_ShortSwingSignal),
        ]
        options = (
            atr_period,
            float(fast_mult),
            float(slow_mult),
            ema_fast_period,
            ema_slow_period,
            atr_long_period,
            float(min_vol_ratio),
        )

        def evaluate_with_config(candles, length, output):
            return native_evaluate(candles, length, *options, output)

        self._evaluate = evaluate_with_config


class _ShortSwingV4SignalEngine(_SignalEngine):
    def __init__(
        self,
        atr_period: int,
        fast_mult: float,
        slow_mult: float,
        ema_fast_period: int,
        ema_slow_period: int,
        atr_long_period: int,
        min_vol_ratio: float,
        consensus_mode: int,
        fast_reentry_only: bool,
    ) -> None:
        super().__init__("rust_quant_short_swing_v4_signals", _ShortSwingV4Signal)
        native_evaluate = self._evaluate
        native_evaluate.argtypes = [
            ctypes.POINTER(_Candle),
            ctypes.c_size_t,
            ctypes.c_size_t,
            ctypes.c_double,
            ctypes.c_double,
            ctypes.c_size_t,
            ctypes.c_size_t,
            ctypes.c_size_t,
            ctypes.c_double,
            ctypes.c_uint8,
            ctypes.c_uint8,
            ctypes.POINTER(_ShortSwingV4Signal),
        ]
        options = (
            atr_period,
            float(fast_mult),
            float(slow_mult),
            ema_fast_period,
            ema_slow_period,
            atr_long_period,
            float(min_vol_ratio),
            int(consensus_mode),
            1 if fast_reentry_only else 0,
        )

        def evaluate_with_config(candles, length, output):
            return native_evaluate(candles, length, *options, output)

        self._evaluate = evaluate_with_config


def _stop_safe_before_liquidation(stop: float, liquidation: float | None, side: str) -> bool:
    if liquidation is None or not (math.isfinite(stop) and math.isfinite(liquidation)):
        return False
    if side == "short":
        return 0 < stop < liquidation
    return 0 <= liquidation < stop


def _parse_swing_anchor(tag: str | None, side: str) -> tuple[int, float, float, float] | None:
    if not isinstance(tag, str) or side not in ("long", "short"):
        return None
    parts = tag.split(":")
    if len(parts) not in (4, 5):
        return None
    label, raw_ts, raw_atr, raw_band = parts[:4]
    raw_strength = parts[4] if len(parts) == 5 else "1.0"
    try:
        signal_ts = int(raw_ts)
        atr = float(raw_atr)
        stop_band = float(raw_band)
        strength = float(raw_strength)
    except ValueError:
        return None
    if (
        label != f"swing_{side}"
        or signal_ts <= 0
        or not math.isfinite(atr)
        or atr <= 0
        or not math.isfinite(stop_band)
        or stop_band < 0
        or not math.isfinite(strength)
        or not (0.0 < strength <= 1.0)
    ):
        return None
    return signal_ts, atr, stop_band, strength


class RustShortSwing(IStrategy):
    """Gate BTC/ETH/SOL 逐仓 5m/15m/30m 双层超级趋势短线波段组合策略。"""

    INTERFACE_VERSION = 3
    timeframe = "30m"
    startup_candle_count = 600
    process_only_new_candles = True
    can_short = True
    allowed_pairs = PORTFOLIO_PAIRS
    framework_slot_limit = 3

    # 默认参数（V3 兼容 V2）：30m 双层超级趋势 + EMA(48/192) + ATR 波动率扩张门控 + 可选浮盈金字塔加仓与保本止损锁。
    atr_period = 20
    fast_mult = 4.0
    slow_mult = 8.0
    ema_fast_period = 48
    ema_slow_period = 192
    atr_long_period = 80
    min_vol_ratio = 0.80
    stop_atr_multiplier = 4.6
    min_stop_atr_multiplier = 0.8
    use_band_stop = True
    cooldown_candles = 2
    portfolio_cap = 3
    risk_fraction = 0.025
    max_notional_fraction = 2.00
    max_total_notional_fraction = 5.50
    research_leverage = 6.0
    compound_wallet = True
    pyramid_arm_atr = 0.0
    pyramid_max_adds = 0
    pyramid_size_mult = 1.0
    pyramid_max_pair_notional_mult = 1.75
    pyramid_lock_be_offset = 0.002
    early_stop_arm_atr = 0.0
    max_stop_liq_ratio = 0.0
    consensus_mode = 0
    fast_reentry_only = False
    same_dir_risk_decay = 1.0
    btc_long_momentum_hours = 0
    sol_trend_lookback_hours = 0
    short_vol_ratio_min = 0.0

    minimal_roi = {}
    stoploss = -0.99
    trailing_stop = False
    use_custom_stoploss = True
    use_exit_signal = True
    exit_profit_only = False
    position_adjustment_enable = False
    max_entry_position_adjustment = 0
    ignore_buying_expired_candle_after = int(ENTRY_MAX_AGE.total_seconds())
    order_types = {
        "entry": "limit",
        "exit": "limit",
        "stoploss": "limit",
        "stoploss_on_exchange": False,
    }
    order_time_in_force = {"entry": "IOC", "exit": "IOC"}

    def __init__(self, config: Config) -> None:
        if config.get("runmode") == RunMode.LIVE or config.get("dry_run") is not True:
            raise OperationalException("RustShortSwing requires backtesting or dry run.")
        super().__init__(config)
        settings = config.get("short_swing", {})
        if not isinstance(settings, dict) or not set(settings).issubset(SHORT_SWING_SETTINGS):
            raise OperationalException("Unknown Short Swing parameter.")
        for name, value in settings.items():
            if name in BOOL_SETTINGS:
                if type(value) is not bool:
                    raise OperationalException(f"Short Swing parameter {name} must be a boolean.")
            elif name in INT_SETTINGS:
                if type(value) is not int:
                    raise OperationalException(f"Short Swing parameter {name} must be an integer.")
            elif type(value) not in (int, float) or not math.isfinite(value):
                raise OperationalException(f"Short Swing parameter {name} must be a finite number.")
            setattr(self, name, value)
        if self.pyramid_max_adds > 0 and self.pyramid_arm_atr > 0.0:
            self.position_adjustment_enable = True
            self.max_entry_position_adjustment = self.pyramid_max_adds
        else:
            self.position_adjustment_enable = False
            self.max_entry_position_adjustment = 0

    @property
    def protections(self) -> list[dict]:
        if self.cooldown_candles <= 0:
            return []
        return [{"method": "CooldownPeriod", "stop_duration_candles": self.cooldown_candles}]

    def informative_pairs(self) -> list[tuple[str, str]]:
        return [
            (pair, "1h")
            for pair in self.allowed_pairs
            if self.short_vol_ratio_min > 0 or (pair == SOL_PAIR and self.sol_trend_lookback_hours > 0)
        ]

    def version(self) -> str:
        if self.consensus_mode != 0 or self.fast_reentry_only or self.same_dir_risk_decay < 1.0:
            return "short-swing-4.0"
        return "short-swing-3.0"

    @cached_property
    def _engine(self) -> _ShortSwingSignalEngine | _ShortSwingV4SignalEngine:
        if self.consensus_mode == 0 and not self.fast_reentry_only:
            return _ShortSwingSignalEngine(
                self.atr_period,
                self.fast_mult,
                self.slow_mult,
                self.ema_fast_period,
                self.ema_slow_period,
                self.atr_long_period,
                self.min_vol_ratio,
            )
        return _ShortSwingV4SignalEngine(
            self.atr_period,
            self.fast_mult,
            self.slow_mult,
            self.ema_fast_period,
            self.ema_slow_period,
            self.atr_long_period,
            self.min_vol_ratio,
            self.consensus_mode,
            self.fast_reentry_only,
        )

    def bot_start(self, **kwargs) -> None:
        exchange = self.config["exchange"]
        pyramid_enabled = self.pyramid_max_adds > 0 and self.pyramid_arm_atr > 0.0
        if (
            self.timeframe not in ALLOWED_TIMEFRAMES
            or self.config.get("trading_mode") != TradingMode.FUTURES
            or self.config.get("margin_mode") != MarginMode.ISOLATED
            or self.config.get("stake_currency") != "USDT"
            or self.config.get("max_open_trades") != self.framework_slot_limit
            or self.position_adjustment_enable != pyramid_enabled
            or not self.use_custom_stoploss
            or not self.use_exit_signal
            or self.exit_profit_only
            or self.minimal_roi
            or self.trailing_stop
            or self.config.get("position_stacking", False)
            or exchange.get("name") != "gate"
            or exchange.get("pair_whitelist") != list(self.allowed_pairs)
        ):
            raise OperationalException(
                "Expected isolated Gate 5m/15m/30m markets and the Short Swing pair and position limits."
            )

        ema_ok = (self.ema_fast_period == 0 and self.ema_slow_period == 0) or (
            self.ema_fast_period >= 2 and self.ema_slow_period > self.ema_fast_period
        )
        vol_ok = (self.atr_long_period == 0 and self.min_vol_ratio == 0.0) or (
            self.atr_long_period > self.atr_period
            and math.isfinite(self.min_vol_ratio)
            and self.min_vol_ratio > 0
        )
        pyramid_ok = (
            self.pyramid_max_adds >= 0
            and math.isfinite(self.pyramid_arm_atr)
            and self.pyramid_arm_atr >= 0.0
            and (self.pyramid_max_adds == 0) == (self.pyramid_arm_atr == 0.0)
            and math.isfinite(self.pyramid_size_mult)
            and self.pyramid_size_mult > 0.0
            and math.isfinite(self.pyramid_max_pair_notional_mult)
            and self.pyramid_max_pair_notional_mult >= 1.0
            and math.isfinite(self.pyramid_lock_be_offset)
            and 0.0 <= self.pyramid_lock_be_offset < 0.05
            and math.isfinite(self.max_stop_liq_ratio)
            and 0.0 <= self.max_stop_liq_ratio < 0.90
        )
        consensus_ok = self.consensus_mode in (0, 1) and (
            self.consensus_mode == 0 or self.slow_mult * 0.75 >= self.fast_mult
        )
        decay_ok = math.isfinite(self.same_dir_risk_decay) and 0.2 <= self.same_dir_risk_decay <= 1.0
        btc_momentum_bars = self.btc_long_momentum_hours * 60 // timeframe_to_minutes(self.timeframe)
        warmup_needed = max(self.atr_period + 5, self.ema_slow_period + 1, self.atr_long_period + 2)
        if (
            self.atr_period < 2
            or not (math.isfinite(self.fast_mult) and self.fast_mult > 0)
            or not (math.isfinite(self.slow_mult) and self.slow_mult >= self.fast_mult)
            or not ema_ok
            or not vol_ok
            or not pyramid_ok
            or self.early_stop_arm_atr < 0.0
            or not consensus_ok
            or not decay_ok
            or not 0 <= btc_momentum_bars < self.startup_candle_count
            or warmup_needed >= self.startup_candle_count
            or not (math.isfinite(self.stop_atr_multiplier) and self.stop_atr_multiplier > 0)
            or not (math.isfinite(self.min_stop_atr_multiplier) and 0 < self.min_stop_atr_multiplier <= self.stop_atr_multiplier)
            or self.cooldown_candles < 0
            or not 1 <= self.portfolio_cap <= self.framework_slot_limit
            or not 0 < self.risk_fraction <= MAX_RISK_FRACTION
            or not 0 < self.max_notional_fraction <= self.max_total_notional_fraction
            or not (math.isfinite(self.research_leverage) and self.research_leverage >= 1.0)
        ):
            raise OperationalException("Invalid Short Swing indicator, stop, risk, notional cap, or leverage.")
        if (
            not 0 <= self.sol_trend_lookback_hours < self.startup_candle_count
            or self.short_vol_ratio_min < 0.0
            or (self.short_vol_ratio_min > 0.0 and self.startup_candle_count <= HOURLY_VOL_SLOW_WINDOW)
        ):
            raise OperationalException("Invalid Short Swing hourly entry filter parameters.")

        wallet = self.config.get("dry_run_wallet")
        tradable_ratio = self.config.get("tradable_balance_ratio", 0.99)
        if (
            type(wallet) not in (int, float)
            or not math.isfinite(wallet)
            or wallet <= 0
            or type(tradable_ratio) not in (int, float)
            or not 0 < tradable_ratio <= 1.0
            or not 0 < self.config.get("liquidation_buffer", 0.05) < 1
        ):
            raise OperationalException("Short Swing requires positive wallet, tradable ratio, and liquidation buffer.")

        self._initial_wallet = float(wallet)
        self._tradable_ratio = float(tradable_ratio)
        self._equity_floor = min(MIN_EQUITY_FLOOR, self._initial_wallet)
        self._bar_length = timedelta(minutes=timeframe_to_minutes(self.timeframe))

        dp = getattr(self, "dp", None)
        if not dp:
            raise OperationalException("Short Swing strategy requires a Freqtrade data provider.")
        self._gate = dp._exchange
        pair_mult = self.pyramid_max_pair_notional_mult if pyramid_enabled else 1.0
        initial_max_margin = self._initial_wallet * self.max_notional_fraction * pair_mult / self.research_leverage
        for pair in self.allowed_pairs:
            market = dp.market(pair)
            if not market or not market.get("swap") or not market.get("linear") or market.get("settle") != "USDT":
                raise OperationalException(f"{pair} is not an available USDT-settled perpetual contract.")
            limit = self._gate.get_max_leverage(pair, initial_max_margin)
            if not math.isfinite(limit) or limit < self.research_leverage:
                raise OperationalException(
                    f"{pair} allows {limit:g}x for max margin {initial_max_margin:g}."
                )
            self._gate.get_maintenance_ratio_and_amt(pair, initial_max_margin * self.research_leverage)
        _ = self._engine

    def leverage(
        self, pair, current_time, current_rate, proposed_leverage, max_leverage, entry_tag, side, **kwargs,
    ) -> float:
        return self.research_leverage

    def _reference_equity(self) -> float:
        if not self.compound_wallet or not getattr(self, "wallets", None):
            return self._initial_wallet
        total = self.wallets.get_total_stake_amount() / self._tradable_ratio
        if not math.isfinite(total) or total <= 0:
            return self._equity_floor
        return max(float(total), self._equity_floor)

    def _open_notional(self) -> float:
        reserved = Trade.get_trades_proxy(is_open=True)
        return sum(float(trade.stake_amount) * float(trade.leverage) for trade in reserved)

    def _same_dir_open_count(self, side: str, exclude_pair: str | None = None) -> int:
        is_short = side == "short"
        reserved = Trade.get_trades_proxy(is_open=True)
        return sum(
            1 for trade in reserved
            if bool(trade.is_short) == is_short and (exclude_pair is None or trade.pair != exclude_pair)
        )

    def _corr_scale(self, side: str, exclude_pair: str | None = None) -> float:
        if self.same_dir_risk_decay >= 1.0:
            return 1.0
        return self.same_dir_risk_decay ** self._same_dir_open_count(side, exclude_pair=exclude_pair)

    def _stop_distance(self, rate: float, atr: float, stop_band: float, side: str) -> float:
        max_dist = self.stop_atr_multiplier * atr
        if self.use_band_stop and math.isfinite(stop_band) and stop_band > 0:
            band_dist = (rate - stop_band) if side == "long" else (stop_band - rate)
            if self.min_stop_atr_multiplier * atr < band_dist < max_dist:
                return band_dist
        return max_dist

    def _stop_price(self, rate: float, atr: float, stop_band: float, side: str) -> float:
        dist = self._stop_distance(rate, atr, stop_band, side)
        return rate + dist if side == "short" else rate - dist

    def _pyramid_stop_price(self, avg_rate: float, side: str) -> float:
        if side == "short":
            return avg_rate * (1.0 - self.pyramid_lock_be_offset)
        return avg_rate * (1.0 + self.pyramid_lock_be_offset)

    def _expected_trade_stop(self, trade: Trade, anchor: tuple[int, float, float, float], side: str) -> float:
        entries = getattr(trade, "nr_of_successful_entries", 1)
        if entries > 1 and self.position_adjustment_enable:
            return _round_stop_price(trade, self._pyramid_stop_price(trade.open_rate, side))
        return _round_stop_price(trade, self._stop_price(trade.open_rate, anchor[1], anchor[2], side))

    def _completed_signal_row(self, pair: str, current_time: datetime):
        df, _ = self.dp.get_analyzed_dataframe(pair, self.timeframe)
        if df is None or df.empty:
            return None
        execution_open = timeframe_to_prev_date(self.timeframe, current_time)
        prev_bar = execution_open - self._bar_length
        cache = getattr(self, "_date_index_cache", None)
        if cache is None:
            cache = {}
            self._date_index_cache = cache
        last_ts = int(df["date"].iloc[-1].timestamp())
        entry = cache.get(pair)
        if entry is None or entry[0] != len(df) or entry[1] != last_ts:
            ts_arr = df["date"].dt.as_unit("s").astype("int64").to_numpy()
            cache[pair] = (len(df), last_ts, ts_arr)
        else:
            ts_arr = entry[2]
        target_ts = int(prev_bar.timestamp())
        idx = int(np.searchsorted(ts_arr, target_ts))
        if idx >= len(ts_arr) or int(ts_arr[idx]) != target_ts:
            return None
        return df.iloc[idx]

    def _bar_open_is_fresh(self, when: datetime | None) -> bool:
        if when is None:
            return False
        execution_open = timeframe_to_prev_date(self.timeframe, when)
        max_age = ENTRY_MAX_AGE if self.config.get("runmode") == RunMode.DRY_RUN else timedelta(0)
        return timedelta(0) <= when - execution_open <= max_age

    def _entry_is_fresh(self, signal_time: int, when: datetime | None) -> bool:
        if when is None:
            return False
        execution_open = timeframe_to_prev_date(self.timeframe, when)
        anchor_time = int((execution_open - self._bar_length).timestamp())
        max_age = ENTRY_MAX_AGE if self.config.get("runmode") == RunMode.DRY_RUN else timedelta(0)
        return signal_time == anchor_time and timedelta(0) <= when - execution_open <= max_age

    def _round_stake_for_notional(
        self, pair: str, rate: float, target_notional: float
    ) -> tuple[float, float] | None:
        if not math.isfinite(rate) or rate <= 0 or not math.isfinite(target_notional) or target_notional <= 0:
            return None
        amount = self._gate.amount_to_contract_precision(pair, target_notional / rate)
        if not math.isfinite(amount) or amount <= 0:
            return None
        stake = amount * rate / self.research_leverage
        return stake, amount

    def _target_entry_size(
        self, pair: str, rate: float, atr: float, stop_band: float, side: str, signal_strength: float = 1.0
    ) -> tuple[float, float] | None:
        stop_dist = self._stop_distance(rate, atr, stop_band, side)
        if not math.isfinite(stop_dist) or stop_dist <= 0 or not math.isfinite(rate) or rate <= 0:
            return None
        if not math.isfinite(signal_strength) or not (0.0 < signal_strength <= 1.0):
            return None
        if self.max_stop_liq_ratio > 0.0 and (stop_dist / rate) >= self.max_stop_liq_ratio / self.research_leverage:
            return None
        ref_equity = self._reference_equity()
        corr_mult = self._corr_scale(side)
        eff_risk = self.risk_fraction * corr_mult * signal_strength
        eff_max_notional = self.max_notional_fraction * corr_mult
        target_notional = min(
            ref_equity * eff_risk * (rate / stop_dist),
            ref_equity * eff_max_notional,
        )
        remaining_notional = max(0.0, ref_equity * self.max_total_notional_fraction - self._open_notional())
        return self._round_stake_for_notional(pair, rate, min(target_notional, remaining_notional))

    def custom_stake_amount(
        self, pair, current_time, current_rate, proposed_stake, min_stake, max_stake,
        leverage, entry_tag, side, **kwargs,
    ) -> float:
        if pair not in self.allowed_pairs or not math.isclose(leverage, self.research_leverage, rel_tol=1e-9):
            return 0.0
        try:
            anchor = _parse_swing_anchor(entry_tag, side)
            if anchor is None:
                return 0.0
            sized = self._target_entry_size(pair, current_rate, anchor[1], anchor[2], side, anchor[3])
            if sized is None:
                return 0.0
            stake, _ = sized
            if stake > max_stake:
                sized = self._round_stake_for_notional(pair, current_rate, max_stake * leverage)
                if sized is None:
                    return 0.0
                stake, _ = sized
            if not 0 < stake <= max_stake or (min_stake is not None and stake < min_stake):
                return 0.0
            return stake
        except Exception:
            logger.exception("Unable to size Short Swing entry for %s", pair)
            return 0.0

    def confirm_trade_entry(
        self, pair, order_type, amount, rate, time_in_force, current_time, entry_tag, side, **kwargs,
    ) -> bool:
        try:
            reserved = Trade.get_trades_proxy(is_open=True)
            occupied_pairs = {trade.pair for trade in reserved}
            # 支持干跑模式下浮盈金字塔加仓单的二次校验
            if (
                self.position_adjustment_enable
                and isinstance(entry_tag, str)
                and entry_tag.startswith(f"swing_{side}_pyramid_")
            ):
                if pair not in self.allowed_pairs or pair not in occupied_pairs:
                    return False
                existing = next((t for t in reserved if t.pair == pair), None)
                if (
                    existing is None
                    or ("short" if existing.is_short else "long") != side
                    or existing.nr_of_successful_entries > self.pyramid_max_adds
                    or not math.isfinite(rate)
                    or rate <= 0
                    or not math.isfinite(amount)
                    or amount <= 0
                ):
                    return False
                new_amount = existing.amount + amount
                new_avg = (existing.amount * existing.open_rate + amount * rate) / new_amount
                new_margin = new_amount * new_avg / self.research_leverage
                if self._gate.get_max_leverage(pair, new_margin) < self.research_leverage:
                    return False
                be_stop = self._pyramid_stop_price(new_avg, side)
                new_liq = self._gate.get_liquidation_price(
                    pair, new_avg, side == "short", new_amount, new_margin, self.research_leverage, wallet_balance=new_margin,
                )
                return _stop_safe_before_liquidation(be_stop, new_liq, side)

            if (
                len(reserved) >= self.portfolio_cap
                or len(occupied_pairs) != len(reserved)
                or pair in occupied_pairs
                or pair not in self.allowed_pairs
                or not occupied_pairs.issubset(self.allowed_pairs)
            ):
                return False

            anchor = _parse_swing_anchor(entry_tag, side)
            if anchor is None or not math.isfinite(rate) or rate <= 0 or not math.isfinite(amount) or amount <= 0:
                return False
            if not self._entry_is_fresh(anchor[0], current_time):
                return False

            sized = self._target_entry_size(pair, rate, anchor[1], anchor[2], side, anchor[3])
            if sized is None:
                return False
            _, max_allowed_amount = sized
            if amount > max_allowed_amount * (1.0 + 1e-9):
                return False

            margin = amount * rate / self.research_leverage
            if self._gate.get_max_leverage(pair, margin) < self.research_leverage:
                return False
            stop = self._stop_price(rate, anchor[1], anchor[2], side)
            liquidation = self._gate.get_liquidation_price(
                pair, rate, side == "short", amount, margin, self.research_leverage, wallet_balance=margin,
            )
            return _before_liquidation(rate, stop, liquidation, side)
        except Exception:
            logger.exception("Unable to verify Short Swing entry risk for %s", pair)
            return False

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
        if (
            not self.position_adjustment_enable
            or self.pyramid_max_adds <= 0
            or self.pyramid_arm_atr <= 0.0
            or not trade.has_open_position
            or getattr(trade, "has_open_orders", False)
            or trade.nr_of_successful_entries > self.pyramid_max_adds
            or not math.isfinite(current_rate)
            or current_rate <= 0
            or not math.isclose(trade.leverage, self.research_leverage, rel_tol=1e-9)
        ):
            return None
        try:
            if (
                not self._bar_open_is_fresh(current_time)
                or getattr(trade, "open_date_utc", None) == current_time
            ):
                return None
            side = "short" if trade.is_short else "long"
            anchor = _parse_swing_anchor(trade.enter_tag, side)
            if anchor is None:
                return None
            entry_atr = anchor[1]

            filled_entries = [
                o for o in getattr(trade, "orders", [])
                if o.ft_order_side == trade.entry_side and o.status == "closed" and o.safe_price
            ]
            last_entry_rate = float(filled_entries[-1].safe_price) if filled_entries else float(trade.open_rate)
            gain = (last_entry_rate - current_rate) if trade.is_short else (current_rate - last_entry_rate)
            if gain < self.pyramid_arm_atr * entry_atr:
                return None

            row = self._completed_signal_row(trade.pair, current_time)
            if row is None or float(row["volume"]) <= 0.0 or int(row[f"exit_{side}"]) != 0:
                return None

            cur_atr = max(float(row["rust_atr"]), entry_atr)
            cur_band = float(row["rust_stop_band"])
            stop_dist = self._stop_distance(current_rate, cur_atr, cur_band, side)
            if not math.isfinite(stop_dist) or stop_dist <= 0:
                return None

            ref_equity = self._reference_equity()
            corr_mult = self._corr_scale(side, exclude_pair=trade.pair)
            cur_pair_notional = float(trade.amount) * current_rate
            pair_cap = ref_equity * self.max_notional_fraction * self.pyramid_max_pair_notional_mult
            tgt_add = min(
                ref_equity * self.risk_fraction * corr_mult * self.pyramid_size_mult * (current_rate / stop_dist),
                max(0.0, pair_cap - cur_pair_notional),
            )
            rem_total = max(0.0, ref_equity * self.max_total_notional_fraction - self._open_notional())
            add_notional = min(tgt_add, rem_total, max_stake * trade.leverage)
            if add_notional < 10.0:
                return None
            sized = self._round_stake_for_notional(trade.pair, current_rate, add_notional)
            if sized is None:
                return None
            add_stake, add_amount = sized
            if not 0 < add_stake <= max_stake or (min_stake is not None and add_stake < min_stake):
                return None

            # 预演合并持仓的加权成本、强平价、Gate 风险档位与保本止损锁，不安全则放弃加仓
            new_amount = float(trade.amount) + add_amount
            new_avg = (float(trade.amount) * float(trade.open_rate) + add_amount * current_rate) / new_amount
            new_margin = new_amount * new_avg / trade.leverage
            if self._gate.get_max_leverage(trade.pair, new_margin) < trade.leverage:
                return None
            be_stop = _round_stop_price(trade, self._pyramid_stop_price(new_avg, side))
            cur_sl = trade.stop_loss
            if trade.is_short:
                if not (be_stop > current_rate and (cur_sl is None or be_stop < cur_sl)):
                    return None
            else:
                if not (be_stop < current_rate and (cur_sl is None or be_stop > cur_sl)):
                    return None
            if self.max_stop_liq_ratio > 0.0:
                be_dist = (be_stop - new_avg) if trade.is_short else (new_avg - be_stop)
                if be_dist / new_avg >= self.max_stop_liq_ratio / trade.leverage:
                    return None
            new_liq = self._gate.get_liquidation_price(
                trade.pair, new_avg, trade.is_short, new_amount, new_margin, trade.leverage, wallet_balance=new_margin,
            )
            if not _stop_safe_before_liquidation(be_stop, new_liq, side):
                return None
            return add_stake, f"swing_{side}_pyramid_{trade.nr_of_successful_entries}"
        except Exception:
            logger.exception("Unable to adjust Short Swing position for %s", trade.pair)
            return None

    def check_entry_timeout(
        self, pair: str, trade: Trade, order: Order, current_time: datetime, **kwargs,
    ) -> bool:
        if self.config.get("runmode") != RunMode.DRY_RUN:
            return False
        anchor = _parse_swing_anchor(trade.enter_tag, trade.trade_direction)
        return anchor is None or not self._entry_is_fresh(anchor[0], current_time)

    def custom_stoploss(
        self, pair: str, trade: Trade, current_time: datetime, current_rate: float,
        current_profit: float, after_fill: bool, **kwargs,
    ) -> float | None:
        if not after_fill and (
            self.early_stop_arm_atr <= 0.0 or not self._bar_open_is_fresh(current_time)
        ):
            return None
        if (
            not math.isfinite(current_rate)
            or current_rate <= 0
            or not math.isclose(trade.leverage, self.research_leverage, rel_tol=1e-9)
        ):
            return None
        side = "short" if trade.is_short else "long"
        anchor = _parse_swing_anchor(trade.enter_tag, side)
        if anchor is None:
            return None
        stop = self._expected_trade_stop(trade, anchor, side)
        entries = getattr(trade, "nr_of_successful_entries", 1)
        if not after_fill:
            installed = trade.stop_loss
            fill_time = trade.date_entry_fill_utc
            if (
                entries != 1
                or not trade.has_open_position
                or installed is None
                or not math.isclose(installed, stop, rel_tol=1e-12, abs_tol=1e-12)
                or fill_time is None
                or fill_time >= timeframe_to_prev_date(self.timeframe, current_time)
            ):
                return None
            # Freqtrade 在回测中可能传入尚未收盘的高低点。触发只读取上一根已收盘 K 线。
            row = self._completed_signal_row(pair, current_time)
            if row is None:
                return None
            close = float(row["close"])
            gain = trade.open_rate - close if trade.is_short else close - trade.open_rate
            if not math.isfinite(close) or close <= 0 or gain < self.early_stop_arm_atr * anchor[1]:
                return None
            stop = _round_stop_price(trade, trade.open_rate)
            if not (close < stop < installed if trade.is_short else installed < stop < close):
                return None
        safe = (
            _stop_safe_before_liquidation(stop, trade.liquidation_price, side)
            if not after_fill or (entries > 1 and self.position_adjustment_enable)
            else _before_liquidation(trade.open_rate, stop, trade.liquidation_price, side)
        )
        if not safe:
            return None
        risk = stoploss_from_absolute(stop, current_rate, is_short=trade.is_short, leverage=trade.leverage)
        if risk <= 0:
            return None
        direction = 1 if trade.is_short else -1
        for candidate in (risk, risk + 2 * math.ulp(stop / current_rate) * trade.leverage):
            roundtrip = current_rate * (1 + direction * (candidate / trade.leverage))
            if math.isclose(_round_stop_price(trade, roundtrip), stop, rel_tol=1e-14, abs_tol=1e-14):
                return candidate
        return None

    def custom_exit(
        self, pair: str, trade: Trade, current_time: datetime, current_rate: float, current_profit: float, **kwargs,
    ) -> str | None:
        if not trade.has_open_position:
            return None
        side = "short" if trade.is_short else "long"
        anchor = _parse_swing_anchor(trade.enter_tag, side)
        if anchor is None or not math.isclose(trade.leverage, self.research_leverage, rel_tol=1e-9):
            return "swing_unprotected"
        if (
            self.config.get("runmode") == RunMode.DRY_RUN
            and not self._entry_is_fresh(anchor[0], trade.date_entry_fill_utc)
        ):
            return "swing_stale_fill"
        stop = self._expected_trade_stop(trade, anchor, side)
        entries = getattr(trade, "nr_of_successful_entries", 1)
        installed = trade.stop_loss
        early_stop = False
        if self.early_stop_arm_atr > 0.0 and entries == 1 and installed is not None:
            entry_stop = _round_stop_price(trade, trade.open_rate)
            early_stop = math.isclose(installed, entry_stop, rel_tol=1e-12, abs_tol=1e-12)
            if early_stop:
                stop = entry_stop
        safe = (
            _stop_safe_before_liquidation(stop, trade.liquidation_price, side)
            if early_stop or (entries > 1 and self.position_adjustment_enable)
            else _before_liquidation(trade.open_rate, stop, trade.liquidation_price, side)
        )
        if not safe:
            return "swing_unprotected"
        filled_entries = [
            o for o in getattr(trade, "orders", [])
            if not getattr(o, "ft_is_open", False)
            and getattr(o, "filled", 0)
            and o.ft_order_side == trade.entry_side
            and o.safe_price is not None
        ]
        if entries > 1 and filled_entries:
            realized_margin = sum(float(o.safe_amount_after_fee) * float(o.safe_price) for o in filled_entries) / trade.leverage
        else:
            realized_margin = trade.amount * trade.open_rate / trade.leverage
        tol = 1e-6 if entries > 1 else 1e-9
        if (
            not math.isfinite(realized_margin)
            or realized_margin <= 0
            or not math.isclose(trade.stake_amount, realized_margin, rel_tol=tol, abs_tol=tol)
        ):
            return "swing_margin_mismatch"
        if installed is None or not math.isclose(installed, stop, rel_tol=1e-12, abs_tol=1e-12):
            return "swing_unprotected"
        return None

    def _populate_hourly_entry_filters(self, dataframe: DataFrame, pair: str) -> None:
        use_sol_trend = pair == SOL_PAIR and self.sol_trend_lookback_hours > 0
        use_short_volatility = self.short_vol_ratio_min > 0
        if not use_sol_trend and not use_short_volatility:
            return

        hourly = self.dp.get_pair_dataframe(pair, "1h")
        if hourly.empty:
            if self.config.get("runmode") == RunMode.BACKTEST:
                raise OperationalException(f"Missing 1h futures candles for Short Swing entry filters on {pair}.")
            prices = pd.Series(index=pd.DatetimeIndex([], tz="UTC"), dtype=float)
        else:
            dates = pd.to_datetime(hourly["date"], utc=True)
            if not dates.is_unique or not dates.eq(dates.dt.floor("h")).all():
                raise OperationalException(f"Expected unique hourly candle opens for {pair}.")
            prices = pd.Series(hourly["close"].to_numpy(), index=dates)
            prices = prices.where(np.isfinite(prices) & prices.gt(0))

        # Use only hours that have closed by the time the signal candle closes.
        signal_close = pd.to_datetime(dataframe["date"], utc=True) + timedelta(minutes=timeframe_to_minutes(self.timeframe))
        completed_hour = signal_close.dt.floor("h") - timedelta(hours=1)
        if use_sol_trend:
            latest = completed_hour.map(prices)
            earlier = (completed_hour - timedelta(hours=self.sol_trend_lookback_hours)).map(prices)
            dataframe["sol_long_trend_ok"] = latest.gt(earlier)
            dataframe["sol_short_trend_ok"] = latest.lt(earlier)
        if use_short_volatility:
            returns = np.log(prices.sort_index().asfreq("h")).diff()
            fast_volatility = returns.rolling(HOURLY_VOL_FAST_WINDOW).std()
            slow_volatility = returns.rolling(HOURLY_VOL_SLOW_WINDOW).std()
            ratio = completed_hour.map(fast_volatility / slow_volatility.where(slow_volatility.gt(0)))
            dataframe["short_hourly_volatility_ok"] = np.isfinite(ratio) & ratio.ge(self.short_vol_ratio_min)

    def populate_indicators(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        pair = metadata["pair"]
        if pair not in self.allowed_pairs:
            raise OperationalException(f"Unexpected Short Swing pair {pair}.")
        _validate_candle_dates(dataframe, pair)
        engine = self._engine
        raw = engine.evaluate(dataframe, pair)
        if isinstance(engine, _ShortSwingV4SignalEngine):
            signals = raw.view(np.dtype(_ShortSwingV4Signal)).reshape(-1)
            for field, _ in _ShortSwingV4Signal._fields_:
                dataframe[f"rust_{field}"] = signals[field]
        else:
            signals = raw.view(np.dtype(_ShortSwingSignal)).reshape(-1)
            for field, _ in _ShortSwingSignal._fields_:
                dataframe[f"rust_{field}"] = signals[field]
            dataframe["rust_signal_strength"] = 1.0
        if self.btc_long_momentum_hours:
            btc_pair = PORTFOLIO_PAIRS[0]
            btc = dataframe if pair == btc_pair else self.dp.get_pair_dataframe(btc_pair, self.timeframe)
            if btc.empty:
                dataframe["btc_long_momentum_ok"] = False
            else:
                # 以信号 K 线开盘时间精确匹配 BTC 同周期 K 线。信号收盘后才进入下一根撮合。
                prices = btc.set_index("date")["close"]
                close = dataframe["date"].map(prices)
                earlier_dates = dataframe["date"] - timedelta(hours=self.btc_long_momentum_hours)
                earlier_close = earlier_dates.map(prices)
                dataframe["btc_long_momentum_ok"] = (
                    np.isfinite(close) & np.isfinite(earlier_close) & earlier_close.gt(0) & close.gt(earlier_close)
                )
        self._populate_hourly_entry_filters(dataframe, pair)
        return dataframe

    def populate_entry_trend(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        include_strength = self.consensus_mode != 0
        for side in ("long", "short"):
            column = f"enter_{side}"
            dataframe[column] = dataframe[f"rust_{column}"]
            if side == "long" and self.btc_long_momentum_hours:
                dataframe.loc[~dataframe["btc_long_momentum_ok"], column] = 0
            if self.sol_trend_lookback_hours > 0 and metadata["pair"] == SOL_PAIR:
                dataframe.loc[~dataframe[f"sol_{side}_trend_ok"], column] = 0
            if side == "short" and self.short_vol_ratio_min > 0:
                dataframe.loc[~dataframe["short_hourly_volatility_ok"], column] = 0
            entered = dataframe[column].eq(1)
            if entered.any():
                if include_strength:
                    anchors = dataframe.loc[
                        entered, ["date", "rust_atr", "rust_stop_band", "rust_signal_strength"]
                    ].itertuples(index=False, name=None)
                    dataframe.loc[entered, "enter_tag"] = [
                        f"swing_{side}:{int(date.timestamp())}:{float(atr):.17g}:{float(band):.17g}:{float(strength):.6g}"
                        for date, atr, band, strength in anchors
                    ]
                else:
                    anchors = dataframe.loc[entered, ["date", "rust_atr", "rust_stop_band"]].itertuples(
                        index=False, name=None
                    )
                    dataframe.loc[entered, "enter_tag"] = [
                        f"swing_{side}:{int(date.timestamp())}:{float(atr):.17g}:{float(band):.17g}"
                        for date, atr, band in anchors
                    ]
        return dataframe

    def populate_exit_trend(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        for side in ("long", "short"):
            column = f"exit_{side}"
            dataframe[column] = dataframe[f"rust_{column}"]
            dataframe.loc[dataframe[column].eq(1), "exit_tag"] = f"swing_{side}_supertrend_exit"
        return dataframe
