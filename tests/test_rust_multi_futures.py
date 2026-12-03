"""测试 RustMultiFutures 策略：多币种接入、15x 逐仓杠杆、10%~15% 动态保证金及风控熔断。"""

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

from user_data.strategies.RustMultiFutures import LEVERAGE, STAKE_RATIO, RustMultiFutures


def config():
    userdir = Path(__file__).resolve().parents[1] / "user_data"
    settings = json.loads((userdir / "config.multifutures.json").read_text(encoding="utf-8"))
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


class RustMultiFuturesTest(unittest.TestCase):
    def test_load_and_validate_multi_futures_strategy(self):
        settings = config()
        strategy = StrategyResolver.load_strategy(settings)
        validate_config_consistency(settings)
        strategy.dp = provider(200.0)
        strategy.ft_bot_start()

        self.assertEqual(strategy.leverage("ETH/USDT:USDT", datetime.now(UTC), 2500, 15, 100, None, "long"), 15.0)
        self.assertEqual(strategy.leverage("BTC/USDT:USDT", datetime.now(UTC), 60000, 15, 100, None, "short"), 15.0)

    def test_dynamic_stake_amount_12_percent(self):
        settings = config()
        strategy = StrategyResolver.load_strategy(settings)
        strategy.wallets = SimpleNamespace(get_total_stake_amount=Mock(return_value=1000.0))

        # 1000 USDT 总资产下的 12% 保证金 = 120 USDT (落在 10%~15% 区间)
        stake = strategy.custom_stake_amount(
            pair="ETH/USDT:USDT",
            current_time=datetime.now(UTC),
            current_rate=2500.0,
            proposed_stake=100.0,
            min_stake=10.0,
            max_stake=500.0,
            leverage=15.0,
            entry_tag=None,
            side="long",
        )
        self.assertAlmostEqual(stake, 120.0, places=2)

        # 账户本金增长到 2000 USDT 时，单笔保证金动态调整为 240 USDT
        strategy.wallets.get_total_stake_amount.return_value = 2000.0
        stake_scaled = strategy.custom_stake_amount(
            pair="BTC/USDT:USDT",
            current_time=datetime.now(UTC),
            current_rate=60000.0,
            proposed_stake=100.0,
            min_stake=10.0,
            max_stake=500.0,
            leverage=15.0,
            entry_tag=None,
            side="long",
        )
        self.assertAlmostEqual(stake_scaled, 240.0, places=2)

    def test_multi_pair_indicators_and_signals(self):
        settings = config()
        strategy = StrategyResolver.load_strategy(settings)
        strategy.dp = provider(200.0)

        for pair in ["ETH/USDT:USDT", "BTC/USDT:USDT", "SOL/USDT:USDT"]:
            frame = sample_candle_frame(short=False)
            analyzed = strategy.advise_indicators(frame.copy(), {"pair": pair})
            self.assertIn("rust_enter_long", analyzed.columns)
            self.assertIn("rust_enter_short", analyzed.columns)

            signaled = strategy.ft_advise_signals(analyzed, {"pair": pair})
            self.assertIn("enter_long", signaled.columns)
            self.assertIn("enter_short", signaled.columns)

    def test_daily_loss_limit_breaker(self):
        settings = config()
        strategy = StrategyResolver.load_strategy(settings)
        now = datetime(2026, 10, 15, 12, 0, tzinfo=UTC)

        candle = pd.Series({"close": 2500.0, "rust_enter_long": 1, "date": now - timedelta(minutes=5)})
        strategy._last_closed_candle = Mock(return_value=candle)

        # 当日累计亏损 -50 USDT (未超 -100 阈值) -> 允许开仓
        with patch.object(Trade, "get_trades_proxy", return_value=[
            SimpleNamespace(close_profit_abs=-50.0, close_date_utc=now - timedelta(hours=1))
        ]):
            allowed = strategy.confirm_trade_entry(
                pair="ETH/USDT:USDT", order_type="limit", amount=1.0, rate=2500.0 * (1 - 0.0006),
                time_in_force="GTC", current_time=now, entry_tag="pullback_long", side="long"
            )
            self.assertTrue(allowed)

        # 当日累计亏损 -120 USDT (超过 -100 阈值) -> 熔断拒单
        with patch.object(Trade, "get_trades_proxy", return_value=[
            SimpleNamespace(close_profit_abs=-120.0, close_date_utc=now - timedelta(hours=1))
        ]):
            refused = strategy.confirm_trade_entry(
                pair="ETH/USDT:USDT", order_type="limit", amount=1.0, rate=2500.0 * (1 - 0.0006),
                time_in_force="GTC", current_time=now, entry_tag="pullback_long", side="long"
            )
            self.assertFalse(refused)


if __name__ == "__main__":
    unittest.main()
