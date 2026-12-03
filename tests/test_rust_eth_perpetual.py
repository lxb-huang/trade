"""校验精确杠杆保护、每日暂停和 Freqtrade 多空信号映射。"""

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

from user_data.strategies.RustEthPerpetual import PAIR, RustEthPerpetual


def config():
    userdir = Path(__file__).resolve().parents[1] / "user_data"
    settings = json.loads((userdir / "config.json").read_text(encoding="utf-8"))
    return dict(settings, user_data_dir=userdir, runmode=RunMode.BACKTEST)


def provider(maximum):
    return SimpleNamespace(
        market=Mock(return_value={"swap": True, "linear": True, "settle": "USDT"}),
        _exchange=SimpleNamespace(get_max_leverage=Mock(return_value=maximum)),
    )


def pullback_frame(short=False):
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


class RustEthPerpetualTest(unittest.TestCase):
    def test_strategy_resolver_and_multidirectional_native_signals(self):
        settings = config()
        strategy = StrategyResolver.load_strategy(settings)
        validate_config_consistency(settings)
        strategy.dp = provider(200.0)
        strategy.ft_bot_start()
        strategy.dp._exchange.get_max_leverage.assert_called_once_with(PAIR, 20)
        for side in ("long", "short"):
            with self.subTest(side=side):
                original = pullback_frame(short=side == "short")
                frame = strategy.advise_indicators(original.copy(), {"pair": PAIR})
                frame = strategy.ft_advise_signals(frame, {"pair": PAIR})

                pd.testing.assert_frame_equal(frame[original.columns], original)
                self.assertEqual(frame.iloc[95][f"enter_{side}"], 1)
                self.assertEqual(frame.iloc[95]["enter_tag"], f"pullback_{side}")
                self.assertEqual(frame.iloc[96][f"enter_{side}"], 0)
                self.assertEqual(frame.iloc[97][f"exit_{side}"], 1)

    def test_live_and_unavailable_requested_tier_are_rejected(self):
        with self.assertRaisesRegex(OperationalException, "dry run"):
            RustEthPerpetual(dict(config(), runmode=RunMode.LIVE, dry_run=False))
        strategy = RustEthPerpetual(config())
        strategy.dp = provider(150.0)
        with self.assertRaisesRegex(OperationalException, "150x.*requires 200x"):
            strategy.bot_start()

    def test_clamped_leverage_and_out_of_bounds_margin_cancel_entry(self):
        strategy = RustEthPerpetual(config())
        for leverage, minimum, maximum, expected in (
            (150, 0, 30, 0), (200, 21, 30, 0), (200, 0, 19, 0), (200, 0, 30, 20),
        ):
            with self.subTest(leverage=leverage, minimum=minimum, maximum=maximum):
                self.assertEqual(strategy.custom_stake_amount(
                    PAIR, None, 2000, 20, minimum, maximum, leverage, None, "long"
                ), expected)

    def test_daily_gates_use_shanghai_midnight_and_fee_inclusive_closed_profit(self):
        now = datetime(2026, 11, 18, 16, 10, tzinfo=UTC)
        midnight = now.replace(minute=0)
        strategy = RustEthPerpetual(config())
        for pnl, expected in ((199.99, True), (200.0, False), (-39.99, True), (-40.0, False)):
            closed = SimpleNamespace(close_profit_abs=pnl, close_date_utc=midnight)
            with (patch.object(strategy, "_entry_limit", return_value=2000),
                  patch.object(Trade, "get_trades_proxy", return_value=[closed]) as get_trades):
                admitted = strategy.confirm_trade_entry(PAIR, "limit", 2, 2000, "GTC", now, None, "short")
                self.assertIs(admitted, expected)
                get_trades.assert_called_once_with(
                    pair=PAIR, is_open=False, close_date=midnight - timedelta(microseconds=1),
                )

    def test_limit_uses_only_preceding_closed_candle_and_expires(self):
        strategy = RustEthPerpetual(config())
        now = datetime(2026, 9, 1, 16, 0, 12, tzinfo=UTC)
        frame = pd.DataFrame({
            "date": pd.date_range("2026-09-01 15:55", periods=2, freq="5min", tz="UTC"),
            "close": [2000.0, 3000.0], "rust_enter_long": [1, 1], "rust_enter_short": [0, 1],
        })
        strategy.dp = SimpleNamespace(get_analyzed_dataframe=Mock(return_value=(frame, now)))
        discounted = strategy.custom_entry_price(PAIR, None, now, 2100, None, "long")
        self.assertAlmostEqual(discounted, 1998.8)
        self.assertEqual(strategy.custom_entry_price(PAIR, None, now, 1998.0, None, "long"), 1998.0)
        self.assertIsNone(strategy._entry_limit(PAIR, "short", now))
        self.assertIsNone(strategy._entry_limit(PAIR, "long", now + timedelta(seconds=48)))
        self.assertFalse(strategy.confirm_trade_entry(PAIR, "limit", 2, 2000, "GTC", now, None, "long"))

    def test_time_exit_counts_from_fill_and_trailing_uses_closed_price_only(self):
        strategy = RustEthPerpetual(config())
        now = datetime(2026, 9, 1, 16, 0, tzinfo=UTC)
        trade = SimpleNamespace(
            date_entry_fill_utc=now - timedelta(minutes=119),
            open_date_utc=now - timedelta(hours=3),
            is_short=False, leverage=200, calc_profit_ratio=Mock(return_value=0.6),
        )
        self.assertIsNone(strategy.custom_exit(PAIR, trade, now, 2040, 0.7))
        self.assertEqual(strategy.custom_exit(PAIR, trade, now + timedelta(minutes=1), 2040, 0.7), "max_hold_2h")
        candle = {"date": now - timedelta(minutes=5), "close": 2040.0}
        with patch.object(strategy, "_last_closed_candle", return_value=candle):
            self.assertAlmostEqual(strategy.custom_stoploss(PAIR, trade, now, 2040, -1.0), 0.30)
        trade.calc_profit_ratio.assert_called_once_with(2040.0)
