"""多币种波动率定仓海龟组合策略（P5）：纯海龟 330/60 通道、独立三仓、2N 等风险定仓与净值复利。"""

import logging
import math
from datetime import datetime
from functools import cached_property

from freqtrade.constants import Config
from freqtrade.enums import MarginMode, RunMode, TradingMode
from freqtrade.exceptions import OperationalException
from freqtrade.persistence import Trade

if __package__:
    from .RustTurtlePerpetual import (
        TIMEFRAME,
        RustTurtlePerpetual,
        _TurtleSignalEngine,
        _before_liquidation,
        _round_stop_price,
        _stop_price,
    )
else:
    from RustTurtlePerpetual import (
        TIMEFRAME,
        RustTurtlePerpetual,
        _TurtleSignalEngine,
        _before_liquidation,
        _round_stop_price,
        _stop_price,
    )


PORTFOLIO_PAIRS = ("BTC/USDT:USDT", "ETH/USDT:USDT", "SOL/USDT:USDT")
P5_SETTINGS = {
    "channel_entry_period",
    "channel_exit_period",
    "portfolio_cap",
    "risk_fraction",
    "max_notional_fraction",
    "max_total_notional_fraction",
    "research_leverage",
    "compound_wallet",
}
MAX_RISK_FRACTION = 0.10
MIN_EQUITY_FLOOR = 100.0
logger = logging.getLogger(__name__)


class RustTurtlePortfolioP5(RustTurtlePerpetual):
    """Gate BTC/ETH/SOL 逐仓 4h 纯海龟多币种组合（P5）。

    相比旧版蜡烛海龟策略的核心升级：
    1. 关闭负贡献的蜡烛图过滤，直接使用 Rust 原生 330/60 唐奇安突破与 20 周期 Wilder ATR；
    2. 取消“全仓强突破”并发锁，三个币种各自独立占用一个仓位槽（每币种最多 1 笔）；
    3. 改用海龟波动率等风险定仓（每笔 2N 止损风险 = 当前净值 × risk_fraction），
       并受单笔名义上限、组合总名义上限与交易所合约精度约束；
    4. 放宽对合法部分成交的数量校验，避免模拟/实盘 IOC 部分成交被误平仓。
    """

    allowed_pairs = PORTFOLIO_PAIRS
    framework_slot_limit = 3
    startup_candle_count = 360
    channel_entry_period = 330
    channel_exit_period = 60
    portfolio_cap = 3
    risk_fraction = 0.03
    max_notional_fraction = 1.20
    max_total_notional_fraction = 3.00
    research_leverage = 5.0
    compound_wallet = True

    def __init__(self, config: Config) -> None:
        super().__init__(config)
        if type(self) is RustTurtlePortfolioP5:
            settings = config.get("turtle_p5", {})
            if not isinstance(settings, dict) or not set(settings).issubset(P5_SETTINGS):
                raise OperationalException("Unknown Turtle P5 parameter.")
            for name, value in settings.items():
                if name == "compound_wallet":
                    if type(value) is not bool:
                        raise OperationalException("Turtle P5 compound_wallet must be a boolean.")
                elif type(value) not in (int, float) or not math.isfinite(value):
                    raise OperationalException(f"Turtle P5 parameter {name} must be a finite number.")
                setattr(self, name, value)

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
            raise OperationalException(
                "Expected isolated Gate 4h markets and the Turtle P5 pair and position limits."
            )
        if (
            type(self.channel_entry_period) is not int
            or type(self.channel_exit_period) is not int
            or not 1 <= self.channel_exit_period <= self.channel_entry_period < self.startup_candle_count
            or type(self.portfolio_cap) is not int
            or not 1 <= self.portfolio_cap <= self.framework_slot_limit
            or type(self.compound_wallet) is not bool
            or not 0 < self.risk_fraction <= MAX_RISK_FRACTION
            or not 0 < self.max_notional_fraction <= self.max_total_notional_fraction
            or not math.isfinite(self.research_leverage)
            or self.research_leverage < 1.0
        ):
            raise OperationalException("Invalid Turtle P5 channel, risk, notional cap, or leverage.")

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
            raise OperationalException("Turtle P5 requires positive wallet, tradable ratio, and liquidation buffer.")

        self._initial_wallet = float(wallet)
        self._tradable_ratio = float(tradable_ratio)
        self._equity_floor = min(MIN_EQUITY_FLOOR, self._initial_wallet)

        dp = getattr(self, "dp", None)
        if not dp:
            raise OperationalException("Turtle P5 strategy requires a Freqtrade data provider.")
        self._gate = dp._exchange
        initial_max_margin = self._initial_wallet * self.max_notional_fraction / self.research_leverage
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

    def _target_entry_size(self, pair: str, rate: float, atr: float) -> tuple[float, float] | None:
        stop_dist = 2.0 * atr
        if not math.isfinite(stop_dist) or stop_dist <= 0 or not math.isfinite(rate) or rate <= 0:
            return None
        ref_equity = self._reference_equity()
        target_notional = min(
            ref_equity * self.risk_fraction * (rate / stop_dist),
            ref_equity * self.max_notional_fraction,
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
            anchor = self._parse_signal_anchor(entry_tag, side)
            if anchor is None:
                return 0.0
            sized = self._target_entry_size(pair, current_rate, anchor[1])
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
            logger.exception("Unable to size Turtle P5 entry for %s", pair)
            return 0.0

    def confirm_trade_entry(
        self, pair, order_type, amount, rate, time_in_force, current_time, entry_tag, side, **kwargs,
    ) -> bool:
        try:
            reserved = Trade.get_trades_proxy(is_open=True)
            occupied_pairs = {trade.pair for trade in reserved}
            if (
                len(reserved) >= self.portfolio_cap
                or len(occupied_pairs) != len(reserved)
                or pair in occupied_pairs
                or pair not in self.allowed_pairs
                or not occupied_pairs.issubset(self.allowed_pairs)
            ):
                return False

            anchor = self._parse_signal_anchor(entry_tag, side)
            if anchor is None or not math.isfinite(rate) or rate <= 0 or not math.isfinite(amount) or amount <= 0:
                return False
            if not self._entry_is_fresh(anchor[0], current_time):
                return False

            sized = self._target_entry_size(pair, rate, anchor[1])
            if sized is None:
                return False
            _, max_allowed_amount = sized
            # 允许因可用保证金约束向下截断，禁止超过目标波动率仓位上限。
            if amount > max_allowed_amount * (1.0 + 1e-9):
                return False

            margin = amount * rate / self.research_leverage
            stop = _stop_price(rate, anchor[1], side)
            liquidation = self._gate.get_liquidation_price(
                pair, rate, side == "short", amount, margin, self.research_leverage, wallet_balance=margin,
            )
            return _before_liquidation(rate, stop, liquidation, side)
        except Exception:
            logger.exception("Unable to verify Turtle P5 entry risk for %s", pair)
            return False

    def custom_exit(
        self, pair: str, trade: Trade, current_time: datetime, current_rate: float, current_profit: float, **kwargs,
    ) -> str | None:
        if not trade.has_open_position:
            return None
        side = "short" if trade.is_short else "long"
        anchor = self._parse_signal_anchor(trade.enter_tag, side)
        if anchor is None or not math.isclose(trade.leverage, self.research_leverage, rel_tol=1e-9):
            return "turtle_unprotected"
        if (
            self.config.get("runmode") == RunMode.DRY_RUN
            and not self._entry_is_fresh(anchor[0], trade.date_entry_fill_utc)
        ):
            return "turtle_stale_fill"
        stop = _round_stop_price(trade, _stop_price(trade.open_rate, anchor[1], side))
        if not _before_liquidation(trade.open_rate, stop, trade.liquidation_price, side):
            return "turtle_unprotected"
        realized_margin = trade.amount * trade.open_rate / trade.leverage
        # 允许模拟/实盘部分成交，但要求实际保证金与成交数量严格对账，且止损精确落位在 2N。
        if (
            not math.isfinite(realized_margin)
            or realized_margin <= 0
            or not math.isclose(trade.stake_amount, realized_margin, rel_tol=1e-9, abs_tol=1e-9)
        ):
            return "turtle_margin_mismatch"
        installed = trade.stop_loss
        if installed is None or not math.isclose(installed, stop, rel_tol=1e-12, abs_tol=1e-12):
            return "turtle_unprotected"
        return None
