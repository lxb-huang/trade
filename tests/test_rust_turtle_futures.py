"""测试 RustTurtleFutures 策略：海龟金字塔加仓、动态止损同步上移、12% 保证金及日损熔断。"""

import json
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pandas as pd

from freqtrade.configuration import validate_config_consistency
from freqtrade.enums import RunMode
from freqtrade.exceptions import OperationalException
from freqtrade.persistence import Trade
from freqtrade.resolvers import StrategyResolver

from user_data.strategies.RustTurtleFutures import (
    LEVERAGE,
    MAX_PYRAMID_UNITS,
    PYRAMID_STEP_ROI_1,
    PYRAMID_STEP_ROI_2,
    STAKE_RATIO,
    RustTurtleFutures,
)


def config():
    userdir = Path(__file__).resolve().parents[1] / "user_data"
    settings = json.loads((userdir / "config.turtle_futures.json").read_text(encoding="utf-8"))
    return dict(settings, user_data_dir=userdir, runmode=RunMode.BACKTEST)


def provider(maximum=200.0):
    return SimpleNamespace(
        market=Mock(return_value={"swap": True, "linear": True, "settle": "USDT"}),
        _exchange=SimpleNamespace(get_max_leverage=Mock(return_value=maximum)),
    )


def sample_candle_frame(short=False):
    closes = [2000 + 0.2 * index for index in range(110)]
    closes[91:98] = [2016.15, 2015.65, 2015.50, 2015.95, 2017.60, 2017.70, 2013.00]
    if short:
        closes = [4000 - close for close in closes]
    opens = [closes[0], *closes[:-1]]
    frame = pd.DataFrame(
        [(o, max(o, c) + 0.4, min(o, c) - 0.4, c, 100.0) for o, c in zip(opens, closes)],
        columns=["open", "high", "low", "close", "volume"],
    )
    frame["date"] = pd.date_range("2026-01-01", periods=len(frame), freq="5min", tz="UTC")
    return frame


class RustTurtleFuturesTest(unittest.TestCase):
    def test_configuration_and_leverage(self):
        settings = config()
        strategy = StrategyResolver.load_strategy(settings)
        validate_config_consistency(settings)

        self.assertEqual(strategy.timeframe, "5m")
        self.assertEqual(strategy.can_short, True)
        self.assertEqual(strategy.position_adjustment_enable, True)
        self.assertEqual(strategy.max_entry_position_adjustment, 2)
        self.assertEqual(strategy.stoploss, -0.20)
        self.assertEqual(strategy.use_exit_signal, True)

        lev = strategy.leverage("ETH/USDT:USDT", datetime.now(UTC), 2500.0, 1.0, 50.0, None, "long")
        self.assertEqual(lev, LEVERAGE)

    def test_turtle_unit_stake_calculation(self):
        settings = config()
        strategy = StrategyResolver.load_strategy(settings)
        strategy.wallets = SimpleNamespace(get_total_stake_amount=Mock(return_value=2000.0))

        stake = strategy.custom_stake_amount(
            pair="SOL/USDT:USDT",
            current_time=datetime.now(UTC),
            current_rate=150.0,
            proposed_stake=100.0,
            min_stake=10.0,
            max_stake=500.0,
            leverage=15.0,
            entry_tag=None,
            side="long",
        )
        # 2000 USDT * 12% = 240 USDT
        self.assertAlmostEqual(stake, 240.0, places=2)

    def test_turtle_pyramiding_adjust_trade_position(self):
        settings = config()
        strategy = StrategyResolver.load_strategy(settings)
        strategy.wallets = SimpleNamespace(get_total_stake_amount=Mock(return_value=1000.0))

        trade = SimpleNamespace(
            pair="SOL/USDT:USDT",
            nr_of_successful_entries=1,
            open_rate=100.0,
            is_short=False,
        )

        # 1. 浮亏单：绝不加仓
        res = strategy.adjust_trade_position(
            trade=trade, current_time=datetime.now(UTC), current_rate=99.0, current_profit=-0.05,
            min_stake=10.0, max_stake=500.0, current_entry_rate=100.0, current_exit_rate=99.0,
            current_entry_profit=-0.05, current_exit_profit=-0.05,
        )
        self.assertIsNone(res)

        # 2. 浮盈未达标 (+5% < +10%)：不触发加仓
        res = strategy.adjust_trade_position(
            trade=trade, current_time=datetime.now(UTC), current_rate=100.33, current_profit=0.05,
            min_stake=10.0, max_stake=500.0, current_entry_rate=100.0, current_exit_rate=100.33,
            current_entry_profit=0.05, current_exit_profit=0.05,
        )
        self.assertIsNone(res)

        # 3. 浮盈达标 (+12% >= +10%)：触发加仓第 2 个 Unit
        res = strategy.adjust_trade_position(
            trade=trade, current_time=datetime.now(UTC), current_rate=100.80, current_profit=0.12,
            min_stake=10.0, max_stake=500.0, current_entry_rate=100.0, current_exit_rate=100.80,
            current_entry_profit=0.12, current_exit_profit=0.12,
        )
        self.assertIsNotNone(res)
        stake_amount, tag = res
        self.assertAlmostEqual(stake_amount, 120.0, places=2)
        self.assertEqual(tag, "turtle_pyramid_1")

        # 4. 已有 2 个 Units，浮盈达标 (+22% >= +20%)：触发加仓第 3 个 Unit
        trade.nr_of_successful_entries = 2
        res = strategy.adjust_trade_position(
            trade=trade, current_time=datetime.now(UTC), current_rate=101.50, current_profit=0.22,
            min_stake=10.0, max_stake=500.0, current_entry_rate=100.40, current_exit_rate=101.50,
            current_entry_profit=0.22, current_exit_profit=0.22,
        )
        self.assertIsNotNone(res)
        stake_amount, tag = res
        self.assertAlmostEqual(stake_amount, 120.0, places=2)
        self.assertEqual(tag, "turtle_pyramid_2")

        # 5. 已达 3 个 Units 上限：不再继续加仓
        trade.nr_of_successful_entries = 3
        res = strategy.adjust_trade_position(
            trade=trade, current_time=datetime.now(UTC), current_rate=102.50, current_profit=0.35,
            min_stake=10.0, max_stake=500.0, current_entry_rate=100.40, current_exit_rate=102.50,
            current_entry_profit=0.35, current_exit_profit=0.35,
        )
        self.assertIsNone(res)

    def test_turtle_dynamic_stoploss_protection(self):
        settings = config()
        strategy = StrategyResolver.load_strategy(settings)

        # 模拟加仓后 (nr_of_successful_entries = 2)，止损线抬升保本
        trade_pyramided = SimpleNamespace(
            pair="ETH/USDT:USDT",
            nr_of_successful_entries=2,
            open_rate=2500.0,
            date_entry_fill_utc=datetime.now(UTC) - timedelta(minutes=15),
            is_short=False,
            leverage=15.0,
            calc_profit_ratio=Mock(return_value=0.15),
        )
        strategy._last_closed_candle = Mock(return_value=pd.Series({
            "date": datetime.now(UTC) - timedelta(minutes=5),
            "close": 2525.0,
        }))

        stop = strategy.custom_stoploss(
            pair="ETH/USDT:USDT",
            trade=trade_pyramided,
            current_time=datetime.now(UTC),
            current_rate=2525.0,
            current_profit=0.15,
        )
        # 加仓后止损应有效返回绝对止损比率 (保本锁利)
        self.assertIsNotNone(stop)
        self.assertGreater(stop, 0.0)

    def test_daily_loss_limit_breaker(self):
        settings = config()
        strategy = StrategyResolver.load_strategy(settings)
        strategy.dp = provider(200.0)
        now = datetime(2026, 10, 15, 12, 0, tzinfo=UTC)

        candle = pd.Series({"close": 150.0, "rust_enter_long": 1, "date": now - timedelta(minutes=5)})
        strategy._last_closed_candle = Mock(return_value=candle)

        with patch.object(Trade, "get_trades_proxy", return_value=[
            SimpleNamespace(close_profit_abs=-120.0, close_date_utc=now - timedelta(hours=1))
        ]):
            confirmed = strategy.confirm_trade_entry(
                pair="SOL/USDT:USDT",
                order_type="limit",
                amount=1.0,
                rate=150.0,
                time_in_force="GTC",
                current_time=now,
                entry_tag="turtle_entry_long",
                side="long",
            )
            self.assertFalse(confirmed)


if __name__ == "__main__":
    unittest.main()
