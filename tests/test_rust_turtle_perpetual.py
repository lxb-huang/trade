"""验证 Freqtrade 海龟策略的 Rust ABI、成交边界和固定 2N 风控。"""

import json
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pandas as pd
from ccxt import TICK_SIZE

from freqtrade.configuration import validate_config_consistency
from freqtrade.enums import RunMode
from freqtrade.exceptions import OperationalException
from freqtrade.exchange import amount_to_contract_precision
from freqtrade.persistence import LocalTrade
from freqtrade.resolvers import StrategyResolver

from user_data.strategies.RustTurtlePerpetual import PAIR, RustTurtlePerpetual, _signal_anchor


class RustTurtlePerpetualTest(unittest.TestCase):
    def setUp(self) -> None:
        user_dir = Path(__file__).resolve().parents[1] / "user_data"
        self.config = json.loads((user_dir / "config.turtle.json").read_text(encoding="utf-8"))
        self.config.update({"runmode": RunMode.BACKTEST, "user_data_dir": user_dir})
        self.exchange = Mock()
        self.exchange.get_max_leverage.return_value = 200.0
        self.exchange.get_maintenance_ratio_and_amt.return_value = (0.003, None)
        self.exchange.get_contract_size.return_value = 0.01
        self.exchange.get_precision_amount.return_value = 0.1
        self.exchange.precisionMode = TICK_SIZE
        self.exchange.amount_to_contract_precision.side_effect = (
            lambda pair, amount: amount_to_contract_precision(amount, 0.1, TICK_SIZE, 0.01)
        )
        self.exchange.get_liquidation_price.return_value = 70.0
        self.strategy = StrategyResolver.load_strategy(self.config)
        validate_config_consistency(self.config)
        self.strategy.dp = SimpleNamespace(
            market=lambda pair: {"swap": True, "linear": True, "settle": "USDT"},
            _exchange=self.exchange,
        )
        self.strategy.ft_bot_start()
        self.execution = datetime(2026, 4, 2, 4, tzinfo=UTC)
        self.signal_time = int((self.execution - timedelta(hours=4)).timestamp())

    def test_rust_breakouts_carry_immutable_completed_candle_atr(self) -> None:
        original = pd.DataFrame(
            [(100, 100.5, 99.5, 100, 100)] * 162,
            columns=["open", "high", "low", "close", "volume"],
            index=range(1000, 1324, 2),
        ).astype(float)
        original.iloc[160] = (100, 104, 99.5, 103, 100)
        original.iloc[161] = (103, 103.5, 95.5, 96, 100)
        original["date"] = pd.date_range("2026-02-01", periods=len(original), freq="4h", tz="UTC")
        metadata = {"pair": PAIR}
        frame = self.strategy.advise_indicators(original.copy(), metadata)
        frame = self.strategy.ft_advise_signals(frame, metadata)
        pd.testing.assert_frame_equal(frame[original.columns], original)
        long_signal, short_signal = frame.iloc[160], frame.iloc[161]
        self.assertEqual(long_signal["enter_long"], 1)
        self.assertEqual(short_signal["enter_short"], 1)
        self.assertEqual(short_signal["exit_long"], 1)
        timestamp, atr = _signal_anchor(long_signal["enter_tag"], "long")
        self.assertEqual(timestamp, int(long_signal["date"].timestamp()))
        self.assertAlmostEqual(atr, 1.175)

    def test_fixed_margin_and_confirm_allow_only_exchange_truncation(self) -> None:
        stake_arguments = {
            "pair": PAIR, "current_time": self.execution, "current_rate": 103.7, "proposed_stake": 125.0,
            "min_stake": 2.0, "max_stake": 400.0, "leverage": 3.0,
            "entry_tag": f"turtle_long:{self.signal_time}:5", "side": "long",
        }
        self.assertEqual(self.strategy.custom_stake_amount(**stake_arguments), 125.0)
        self.assertEqual(self.strategy.custom_stake_amount(**(stake_arguments | {"leverage": 2.0})), 0.0)
        self.assertEqual(self.strategy.custom_stake_amount(**(stake_arguments | {"max_stake": 124.99})), 0.0)

        requested = 125 * 3 / 103.7
        rounded = self.exchange.amount_to_contract_precision(PAIR, requested)
        self.assertLess(rounded, requested)
        entry = {
            "pair": PAIR, "order_type": "limit", "amount": rounded, "rate": 103.7,
            "time_in_force": "IOC", "current_time": self.execution,
            "entry_tag": stake_arguments["entry_tag"], "side": "long",
        }
        self.assertTrue(self.strategy.confirm_trade_entry(**entry))
        self.assertFalse(self.strategy.confirm_trade_entry(**(entry | {"amount": rounded - 0.001})))
        self.assertFalse(self.strategy.confirm_trade_entry(**(entry | {"amount": rounded + 0.001})))
        self.assertFalse(self.strategy.confirm_trade_entry(**(entry | {
            "current_time": self.execution + timedelta(hours=1),
        })))
        self.assertFalse(self.strategy.confirm_trade_entry(**(entry | {
            "entry_tag": f"turtle_long:{self.signal_time - 14400}:5",
        })))
        self.exchange.get_liquidation_price.return_value = 100.0
        self.assertFalse(self.strategy.confirm_trade_entry(**entry))

    def test_two_atr_stop_anchors_to_each_side_fill_and_does_not_trail(self) -> None:
        for direction, stop, liquidation in (("long", 90.0, 70.0), ("short", 110.0, 130.0)):
            with self.subTest(direction=direction):
                trade = SimpleNamespace(
                    open_rate=100.0, enter_tag=f"turtle_{direction}:{self.signal_time}:5",
                    is_short=direction == "short", liquidation_price=liquidation, leverage=3.0,
                    stake_amount=125.0, stop_loss=stop, amount=3.75, has_open_position=True,
                    open_rate_requested=100.0, price_precision=0.01, precision_mode_price=TICK_SIZE,
                )
                arguments = {
                    "pair": PAIR, "trade": trade, "current_time": self.execution,
                    "current_rate": 100.0, "current_profit": 0.0,
                }
                self.assertAlmostEqual(self.strategy.custom_stoploss(**arguments, after_fill=True), 0.3)
                self.assertIsNone(self.strategy.custom_stoploss(**arguments, after_fill=False))
                self.assertIsNone(self.strategy.custom_exit(**arguments))
                trade.stake_amount -= 1
                self.assertEqual(self.strategy.custom_exit(**arguments), "turtle_margin_mismatch")
                trade.stake_amount += 1
                trade.stop_loss = liquidation
                self.assertEqual(self.strategy.custom_exit(**arguments), "turtle_unprotected")

    def test_actual_freqtrade_stop_reconstruction_stays_on_intended_tick(self) -> None:
        self.strategy.research_leverage = 8.0
        trade = LocalTrade(
            pair=PAIR, open_rate=103.7, leverage=8.0, is_short=True, liquidation_price=130.0,
            price_precision=0.01, precision_mode_price=TICK_SIZE,
            enter_tag=f"turtle_short:{self.signal_time}:6.085",
        )
        # 2026.11 先将比例反算为价格再按报价舍入，此例未经校正会提前一档。
        self.strategy.ft_stoploss_adjust(103.7, trade, self.execution, 0.0, 0.0, after_fill=True)
        self.assertEqual(trade.stop_loss, 115.87)

    def test_dry_fill_matches_admitted_quantity_and_actual_margin(self) -> None:
        self.strategy.config["runmode"] = RunMode.DRY_RUN
        trade = SimpleNamespace(
            open_rate=98.5, open_rate_requested=100.0, enter_tag=f"turtle_long:{self.signal_time}:5",
            is_short=False, liquidation_price=70.0, leverage=3.0, has_open_position=True,
            amount=3.75, stake_amount=3.75 * 98.5 / 3, stop_loss=88.5,
            price_precision=0.01, precision_mode_price=TICK_SIZE,
            date_entry_fill_utc=self.execution + timedelta(seconds=5), trade_direction="long",
        )
        arguments = {"pair": PAIR, "trade": trade, "current_time": self.execution,
                     "current_rate": 98.5, "current_profit": 0.0}
        self.assertIsNone(self.strategy.custom_exit(**arguments))
        trade.amount = 3.5
        trade.stake_amount = 3.5 * 98.5 / 3
        self.assertEqual(self.strategy.custom_exit(**arguments), "turtle_margin_mismatch")
        trade.amount = 3.75
        trade.stake_amount = 3.75 * 98.5 / 3
        trade.stop_loss = 88.51
        self.assertEqual(self.strategy.custom_exit(**arguments), "turtle_unprotected")

    def test_dry_order_timeout_and_stale_fill_use_signal_boundary(self) -> None:
        self.strategy.config["runmode"] = RunMode.DRY_RUN
        trade = SimpleNamespace(
            enter_tag=f"turtle_long:{self.signal_time}:5", trade_direction="long",
            is_short=False, leverage=3.0, has_open_position=True,
        )
        before = self.execution + timedelta(seconds=59)
        after = self.execution + timedelta(seconds=61)
        self.assertFalse(self.strategy.check_entry_timeout(PAIR, trade, None, before))
        self.assertTrue(self.strategy.check_entry_timeout(PAIR, trade, None, after))
        trade.date_entry_fill_utc = after
        self.assertEqual(self.strategy.custom_exit(PAIR, trade, after, 100.0, 0.0), "turtle_stale_fill")
        trade.has_open_position = False
        self.assertIsNone(self.strategy.custom_exit(PAIR, trade, after, 100.0, 0.0))

    def test_ten_percent_floor_rounds_up_by_one_valid_contract_lot(self) -> None:
        self.strategy.margin_fraction = 0.10
        # 回测组可以共享一份配置。名义比例由研究变体决定。
        self.assertEqual(self.strategy.config["stake_amount"], 125)
        self.strategy.bot_start()
        rate = 103.7
        amount_below_floor = self.exchange.amount_to_contract_precision(PAIR, 100 / rate * 3)
        offered, amount = self.strategy._entry_size(PAIR, rate)
        self.assertAlmostEqual(amount, amount_below_floor + 0.001)
        self.assertGreaterEqual(amount * rate / 3, 100)
        self.assertLessEqual(amount * rate / 3, 150)
        self.assertEqual(self.exchange.amount_to_contract_precision(PAIR, offered / rate * 3), amount)

        self.strategy.config["runmode"] = RunMode.DRY_RUN
        with self.assertRaisesRegex(OperationalException, "fixed initial-wallet stake"):
            self.strategy.bot_start()

    def test_live_rejected_before_initialization(self) -> None:
        with self.assertRaisesRegex(OperationalException, "backtesting or dry run"):
            RustTurtlePerpetual(self.config | {"runmode": RunMode.LIVE})
