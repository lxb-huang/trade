"""验证蜡烛海龟组合的原生强度标签及实际占位规则。"""

import json
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pandas as pd
from ccxt import TICK_SIZE

from freqtrade.configuration import validate_config_consistency
from freqtrade.enums import RunMode
from freqtrade.exchange import amount_to_contract_precision
from freqtrade.persistence import LocalTrade, Order, Trade
from freqtrade.resolvers import StrategyResolver

from user_data.strategies.RustCandleTurtlePortfolio import PORTFOLIO_PAIRS


BTC, ETH, SOL = PORTFOLIO_PAIRS


class CandleTurtlePortfolioTest(unittest.TestCase):
    def setUp(self) -> None:
        user_dir = Path(__file__).resolve().parents[1] / "user_data"
        settings = json.loads((user_dir / "config.candle-turtle.json").read_text(encoding="utf-8"))
        settings.update({"user_data_dir": user_dir, "runmode": RunMode.BACKTEST})
        self.strategy = StrategyResolver.load_strategy(settings)
        validate_config_consistency(settings)
        self.gate = Mock(precisionMode=TICK_SIZE)
        self.gate.get_contract_size.return_value = 0.01
        self.gate.get_precision_amount.return_value = 0.1
        self.gate.get_max_leverage.return_value = 150.0
        self.gate.get_maintenance_ratio_and_amt.return_value = (0.003, None)
        self.gate.get_liquidation_price.side_effect = lambda pair, rate, short, *args, **kw: 130.0 if short else 70.0
        self.gate.amount_to_contract_precision.side_effect = (
            lambda pair, amount: amount_to_contract_precision(amount, 0.1, TICK_SIZE, 0.01)
        )
        self.strategy.dp = SimpleNamespace(
            market=lambda pair: {"swap": True, "linear": True, "settle": "USDT"}, _exchange=self.gate,
        )
        self.strategy.ft_bot_start()
        self.execution = datetime(2026, 4, 2, 4, tzinfo=UTC)
        self.signal_time = int((self.execution - timedelta(hours=4)).timestamp())
        self.enterContext(patch.object(Trade, "use_db", False))
        LocalTrade.reset_trades()
        self.addCleanup(LocalTrade.reset_trades)

    def tag(self, strength, direction="long"):
        return f"turtle_{direction}:{self.signal_time}:5:{strength}"

    def confirm(self, pair, strength, direction="long"):
        _, amount = self.strategy._entry_size(pair, 100.0)
        return self.strategy.confirm_trade_entry(
            pair, "limit", amount, 100.0, "IOC", self.execution, self.tag(strength, direction), direction,
        )

    def reserve(self, pair, strength, *, pending=False, short=False):
        trade = LocalTrade(
            pair=pair, enter_tag=self.tag(strength, "short" if short else "long"),
            is_open=True, is_short=short, amount=0.0 if pending else 3.75,
        )
        if pending:
            trade.orders = [Order(ft_is_open=True, ft_order_side=trade.entry_side)]
            self.assertTrue(trade.has_open_orders)
            self.assertFalse(trade.has_open_position)
        LocalTrade.add_bt_trade(trade)

    def test_native_strong_labels_keep_atr_and_support_both_sides(self):
        original = pd.DataFrame(
            [(100, 100.5, 99.5, 100, 100)] * 362, columns=["open", "high", "low", "close", "volume"],
        ).astype(float)
        original.iloc[360] = (100, 104.1, 99.9, 104, 100)
        original.iloc[361] = (102, 102.1, 95.9, 96, 100)
        original["date"] = pd.date_range("2026-01-01", periods=len(original), freq="4h", tz="UTC")
        metadata = {"pair": SOL}
        frame = self.strategy.ft_advise_signals(self.strategy.advise_indicators(original.copy(), metadata), metadata)
        pd.testing.assert_frame_equal(frame[original.columns], original)
        self.assertEqual(frame.iloc[360]["rust_strong_long"], 1)
        self.assertEqual(frame.iloc[361]["rust_strong_short"], 1)
        self.assertTrue(frame.iloc[360]["enter_tag"].endswith(":strong"))
        anchor = self.strategy._parse_signal_anchor(frame.iloc[361]["enter_tag"], "short")
        self.assertEqual(anchor[0], int(frame.iloc[361]["date"].timestamp()))
        self.assertAlmostEqual(anchor[1], frame.iloc[361]["rust_atr"])

    def test_pending_normal_order_blocks_another_pair_and_duplicate(self):
        self.assertTrue(self.confirm(BTC, "normal"))
        self.reserve(BTC, "normal", pending=True)
        self.assertFalse(self.confirm(BTC, "strong"))
        self.assertFalse(self.confirm(ETH, "strong"))

    def test_every_reserved_entry_must_be_strong_and_caps_apply(self):
        self.reserve(BTC, "strong", pending=True)
        self.assertFalse(self.confirm(ETH, "normal"))
        self.assertTrue(self.confirm(ETH, "strong", "short"))
        self.reserve(ETH, "strong", short=True)
        self.strategy.portfolio_cap = 2
        self.assertFalse(self.confirm(SOL, "strong"))
        self.strategy.portfolio_cap = 3
        self.assertTrue(self.confirm(SOL, "strong"))
        self.reserve(SOL, "strong")
        self.assertFalse(self.confirm(SOL, "strong"))

    def test_unavailable_trade_query_vetoes_entry(self):
        with patch.object(Trade, "get_trades_proxy", side_effect=RuntimeError("query offline")) as query:
            with self.assertLogs(level="ERROR"):
                self.assertFalse(self.confirm(BTC, "strong"))
            query.assert_called_once_with(is_open=True)
