"""验证 P5 多币种波动率定仓海龟策略的通道信号、独立三仓、2N 定仓复利与风控保护。"""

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
from freqtrade.exceptions import OperationalException
from freqtrade.exchange import amount_to_contract_precision
from freqtrade.persistence import LocalTrade, Trade
from freqtrade.resolvers import StrategyResolver

from user_data.strategies.RustTurtlePortfolioP5 import PORTFOLIO_PAIRS, RustTurtlePortfolioP5


BTC, ETH, SOL = PORTFOLIO_PAIRS


class RustTurtlePortfolioP5Test(unittest.TestCase):
    def setUp(self) -> None:
        user_dir = Path(__file__).resolve().parents[1] / "user_data"
        self.config = json.loads((user_dir / "config.turtle-p5.json").read_text(encoding="utf-8"))
        self.config.update({"user_data_dir": user_dir, "runmode": RunMode.BACKTEST})
        self.strategy = StrategyResolver.load_strategy(self.config)
        validate_config_consistency(self.config)
        self.gate = Mock(precisionMode=TICK_SIZE)
        self.gate.get_contract_size.return_value = 0.01
        self.gate.get_precision_amount.return_value = 0.1
        self.gate.get_max_leverage.return_value = 100.0
        self.gate.get_maintenance_ratio_and_amt.return_value = (0.003, None)
        self.gate.get_liquidation_price.side_effect = (
            lambda pair, rate, short, *args, **kw: rate * (1.18 if short else 0.82)
        )
        self.gate.amount_to_contract_precision.side_effect = (
            lambda pair, amount: amount_to_contract_precision(amount, 0.1, TICK_SIZE, 0.01)
        )
        self.strategy.dp = SimpleNamespace(
            market=lambda pair: {"swap": True, "linear": True, "settle": "USDT"},
            _exchange=self.gate,
        )
        self.wallets = Mock()
        self.wallets.get_total_stake_amount.return_value = 1000.0 * 0.99
        self.strategy.wallets = self.wallets
        self.strategy.ft_bot_start()
        self.execution = datetime(2026, 4, 2, 4, tzinfo=UTC)
        self.signal_time = int((self.execution - timedelta(hours=4)).timestamp())
        self.enterContext(patch.object(Trade, "use_db", False))
        LocalTrade.reset_trades()
        self.addCleanup(LocalTrade.reset_trades)

    def tag(self, atr: float = 2.0, direction: str = "long") -> str:
        return f"turtle_{direction}:{self.signal_time}:{atr}"

    def reserve(self, pair: str, stake: float = 200.0, leverage: float = 5.0, short: bool = False) -> None:
        trade = LocalTrade(
            pair=pair,
            enter_tag=self.tag(2.0, "short" if short else "long"),
            is_open=True,
            is_short=short,
            stake_amount=stake,
            leverage=leverage,
            amount=stake * leverage / 100.0,
        )
        LocalTrade.add_bt_trade(trade)

    def test_config_loads_p5_defaults_and_rejects_live_or_unknown_keys(self) -> None:
        self.assertEqual(self.strategy.channel_entry_period, 330)
        self.assertEqual(self.strategy.channel_exit_period, 60)
        self.assertEqual(self.strategy.portfolio_cap, 3)
        self.assertAlmostEqual(self.strategy.risk_fraction, 0.03)
        self.assertAlmostEqual(self.strategy.max_notional_fraction, 1.20)
        self.assertAlmostEqual(self.strategy.max_total_notional_fraction, 3.00)
        self.assertAlmostEqual(self.strategy.research_leverage, 5.0)
        self.assertTrue(self.strategy.compound_wallet)

        with self.assertRaisesRegex(OperationalException, "backtesting or dry run"):
            RustTurtlePortfolioP5(self.config | {"runmode": RunMode.LIVE})
        bad_cfg = dict(self.config, turtle_p5={**self.config["turtle_p5"], "unknown_key": 1})
        with self.assertRaisesRegex(OperationalException, "Unknown Turtle P5 parameter"):
            RustTurtlePortfolioP5(bad_cfg)

    def test_pure_turtle_330_60_signals_without_candle_filter(self) -> None:
        # 构造小实体但严格收盘突破前 330 根高点的 K 线，确认关闭蜡烛过滤后正常触发。
        frame = pd.DataFrame(
            [(100.0, 100.5, 99.5, 100.0, 100.0)] * 362,
            columns=["open", "high", "low", "close", "volume"],
        )
        frame.iloc[360] = (100.55, 101.2, 99.8, 100.6, 100.0)
        frame.iloc[361] = (99.45, 100.2, 98.8, 99.4, 100.0)
        frame["date"] = pd.date_range("2026-01-01", periods=len(frame), freq="4h", tz="UTC")
        metadata = {"pair": SOL}
        out = self.strategy.ft_advise_signals(self.strategy.advise_indicators(frame.copy(), metadata), metadata)
        self.assertEqual(out.iloc[360]["enter_long"], 1)
        self.assertEqual(out.iloc[361]["enter_short"], 1)
        self.assertEqual(out.iloc[361]["exit_long"], 1)
        anchor = self.strategy._parse_signal_anchor(out.iloc[360]["enter_tag"], "long")
        self.assertEqual(anchor[0], int(out.iloc[360]["date"].timestamp()))
        self.assertGreater(anchor[1], 0.0)

    def test_volatility_risk_sizing_caps_and_compounding(self) -> None:
        # 2N = 4.0 (4% 止损距离)，3% 风险 = 30 USDT -> 目标名义 750 USDT -> 5x 保证金 150 USDT。
        stake = self.strategy.custom_stake_amount(
            BTC, self.execution, 100.0, 300.0, 5.0, 990.0, 5.0, self.tag(2.0), "long",
        )
        self.assertAlmostEqual(stake, 150.0, places=6)

        # 低波动（ATR=0.5, 2N=1.0%）应触发单笔 1.2x 名义上限 = 1200 USDT -> 5x 保证金 240 USDT。
        capped_stake = self.strategy.custom_stake_amount(
            BTC, self.execution, 100.0, 300.0, 5.0, 990.0, 5.0, self.tag(0.5), "long",
        )
        self.assertAlmostEqual(capped_stake, 240.0, places=6)

        # 净值翻倍至 2000 USDT 时，复利按比例放大至 300 USDT 保证金。
        self.wallets.get_total_stake_amount.return_value = 2000.0 * 0.99
        compounded = self.strategy.custom_stake_amount(
            BTC, self.execution, 100.0, 600.0, 5.0, 1980.0, 5.0, self.tag(2.0), "long",
        )
        self.assertAlmostEqual(compounded, 300.0, places=6)

        # 已有两笔合计 2400 USDT 名义仓位，在 1000 净值下剩余总名义额度仅 600 USDT -> 5x 保证金 120 USDT。
        self.wallets.get_total_stake_amount.return_value = 1000.0 * 0.99
        self.reserve(BTC, stake=240.0, leverage=5.0)
        self.reserve(ETH, stake=240.0, leverage=5.0)
        third_stake = self.strategy.custom_stake_amount(
            SOL, self.execution, 100.0, 300.0, 5.0, 500.0, 5.0, self.tag(0.5), "long",
        )
        self.assertAlmostEqual(third_stake, 120.0, places=6)

    def test_independent_three_pair_slots_and_entry_confirmation(self) -> None:
        _, amount = self.strategy._target_entry_size(BTC, 100.0, 2.0)
        self.assertTrue(
            self.strategy.confirm_trade_entry(BTC, "limit", amount, 100.0, "IOC", self.execution, self.tag(2.0), "long")
        )
        # 持仓无需 strong 标签即可独立开第 2、第 3 个币种，但同币种不可重复开仓。
        self.reserve(BTC, stake=150.0, leverage=5.0)
        self.assertFalse(
            self.strategy.confirm_trade_entry(BTC, "limit", amount, 100.0, "IOC", self.execution, self.tag(2.0), "long")
        )
        self.assertFalse(
            self.strategy.confirm_trade_entry(ETH, "limit", amount, 100.0, "IOC", self.execution, self.tag(2.0, "long"), "short")
        )
        self.assertTrue(
            self.strategy.confirm_trade_entry(ETH, "limit", amount, 100.0, "IOC", self.execution, self.tag(2.0, "short"), "short")
        )
        self.reserve(ETH, stake=150.0, leverage=5.0, short=True)
        self.assertTrue(
            self.strategy.confirm_trade_entry(SOL, "limit", amount, 100.0, "IOC", self.execution, self.tag(2.0), "long")
        )
        # 超出目标波动率仓位上限被拒。
        self.assertFalse(
            self.strategy.confirm_trade_entry(
                SOL, "limit", amount * 1.1, 100.0, "IOC", self.execution, self.tag(2.0), "long"
            )
        )
        # 达到组合 3 仓上限后拒单。
        self.reserve(SOL, stake=150.0, leverage=5.0)
        self.assertFalse(
            self.strategy.confirm_trade_entry(SOL, "limit", amount, 100.0, "IOC", self.execution, self.tag(2.0), "long")
        )

    def test_custom_exit_tolerates_valid_partial_fill_and_enforces_2n_stop(self) -> None:
        self.strategy.config["runmode"] = RunMode.DRY_RUN
        # 目标 7.5 单位，假设 IOC 部分成交了 5.0 单位且保证金对账一致、止损精确在 96.0 (100 - 2*2)。
        trade = SimpleNamespace(
            open_rate=100.0,
            enter_tag=self.tag(2.0, "long"),
            is_short=False,
            liquidation_price=82.0,
            leverage=5.0,
            amount=5.0,
            stake_amount=100.0,
            stop_loss=96.0,
            has_open_position=True,
            price_precision=0.01,
            precision_mode_price=TICK_SIZE,
            date_entry_fill_utc=self.execution + timedelta(seconds=10),
        )
        self.assertIsNone(self.strategy.custom_exit(BTC, trade, self.execution, 100.0, 0.0))

        # 止损偏差立即保护退出。
        trade.stop_loss = 95.0
        self.assertEqual(self.strategy.custom_exit(BTC, trade, self.execution, 100.0, 0.0), "turtle_unprotected")

        # 保证金与成交数量不对账立即退出。
        trade.stop_loss = 96.0
        trade.stake_amount = 90.0
        self.assertEqual(self.strategy.custom_exit(BTC, trade, self.execution, 100.0, 0.0), "turtle_margin_mismatch")

        # 迟到成交立即退出。
        trade.stake_amount = 100.0
        trade.date_entry_fill_utc = self.execution + timedelta(seconds=90)
        self.assertEqual(self.strategy.custom_exit(BTC, trade, self.execution, 100.0, 0.0), "turtle_stale_fill")


if __name__ == "__main__":
    unittest.main()
