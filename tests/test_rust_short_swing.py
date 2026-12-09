"""验证 RustShortSwing 多币种双层超级趋势短线波段策略（5m/15m/30m）的信号、定仓、止损与风控保护。"""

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
from freqtrade.exceptions import OperationalException, StrategyError
from freqtrade.exchange import amount_to_contract_precision
from freqtrade.persistence import LocalTrade, Trade
from freqtrade.resolvers import StrategyResolver

from user_data.strategies.RustShortSwing import (
    PORTFOLIO_PAIRS,
    RustShortSwing,
    _parse_swing_anchor,
)


BTC, ETH, SOL = PORTFOLIO_PAIRS


class RustShortSwingTest(unittest.TestCase):
    def _build_strategy(self, overrides: dict | None = None) -> RustShortSwing:
        user_dir = Path(__file__).resolve().parents[1] / "user_data"
        cfg = json.loads((user_dir / "config.short-swing.json").read_text(encoding="utf-8"))
        if overrides:
            cfg = {**cfg, **overrides}
        cfg.update({"user_data_dir": user_dir, "runmode": RunMode.BACKTEST})
        strategy = StrategyResolver.load_strategy(cfg)
        validate_config_consistency(cfg)
        gate = Mock(precisionMode=TICK_SIZE)
        gate.get_contract_size.return_value = 0.01
        gate.get_precision_amount.return_value = 0.1
        gate.get_max_leverage.return_value = 100.0
        gate.get_maintenance_ratio_and_amt.return_value = (0.003, None)
        gate.get_liquidation_price.side_effect = (
            lambda pair, rate, short, *args, **kw: rate * (1.18 if short else 0.82)
        )
        gate.amount_to_contract_precision.side_effect = (
            lambda pair, amount: amount_to_contract_precision(amount, 0.1, TICK_SIZE, 0.01)
        )
        strategy.dp = SimpleNamespace(
            market=lambda pair: {"swap": True, "linear": True, "settle": "USDT"},
            _exchange=gate,
        )
        wallets = Mock()
        wallets.get_total_stake_amount.return_value = 1000.0 * 0.99
        strategy.wallets = wallets
        strategy.ft_bot_start()
        self.gate = gate
        self.wallets = wallets
        self.config = cfg
        return strategy

    def setUp(self) -> None:
        self.strategy = self._build_strategy()
        self.execution = datetime(2026, 4, 2, 4, 30, tzinfo=UTC)
        self.signal_time = int((self.execution - timedelta(minutes=30)).timestamp())
        self.enterContext(patch.object(Trade, "use_db", False))
        LocalTrade.reset_trades()
        self.addCleanup(LocalTrade.reset_trades)

    def tag(self, atr: float = 1.0, band: float = 97.5, direction: str = "long") -> str:
        return f"swing_{direction}:{self.signal_time}:{atr}:{band}"

    def reserve(self, pair: str, stake: float = 200.0, leverage: float = 5.0, short: bool = False) -> None:
        trade = LocalTrade(
            pair=pair,
            enter_tag=self.tag(1.0, 102.5 if short else 97.5, "short" if short else "long"),
            is_open=True,
            is_short=short,
            stake_amount=stake,
            leverage=leverage,
            amount=stake * leverage / 100.0,
        )
        LocalTrade.add_bt_trade(trade)

    def test_config_validation_and_live_rejection(self) -> None:
        self.assertEqual(self.strategy.timeframe, "30m")
        self.assertEqual(self.strategy.atr_period, 20)
        self.assertAlmostEqual(self.strategy.fast_mult, 4.0)
        self.assertAlmostEqual(self.strategy.slow_mult, 8.0)
        self.assertEqual(self.strategy.portfolio_cap, 3)

        with self.assertRaisesRegex(OperationalException, "backtesting or dry run"):
            RustShortSwing(self.config | {"runmode": RunMode.LIVE})
        bad_cfg = dict(self.config, short_swing={**self.config["short_swing"], "bad_key": 1})
        with self.assertRaisesRegex(OperationalException, "Unknown Short Swing parameter"):
            RustShortSwing(bad_cfg)
        with self.assertRaisesRegex(StrategyError, "5m/15m/30m"):
            self._build_strategy({"timeframe": "4h"})

        user_dir = Path(__file__).resolve().parents[1] / "user_data"
        for filename, expected_tf in (
            ("config.short-swing.json", "30m"),
            ("config.short-swing-v3-6x.json", "30m"),
            ("config.short-swing-two-adds-5x.json", "30m"),
            ("config.short-swing-balanced.json", "30m"),
            ("config.short-swing-15m.json", "15m"),
            ("config.short-swing-5m.json", "5m"),
        ):
            preset_cfg = json.loads((user_dir / filename).read_text(encoding="utf-8"))
            strat = self._build_strategy(preset_cfg)
            self.assertEqual(strat.timeframe, expected_tf)

    def test_supports_5m_15m_30m_native_rust_signals(self) -> None:
        for tf, step in (("5m", "5min"), ("15m", "15min"), ("30m", "30min")):
            strat = self._build_strategy({
                "timeframe": tf,
                "short_swing": {
                    **self.config["short_swing"],
                    "atr_period": 10,
                    "fast_mult": 2.0,
                    "slow_mult": 4.0,
                    "ema_fast_period": 0,
                    "ema_slow_period": 0,
                    "atr_long_period": 40,
                    "min_vol_ratio": 0.70,
                    "stop_atr_multiplier": 2.3,
                },
            })
            rows = []
            price = 100.0
            for i in range(180):
                delta = -1.2 if i < 45 else (2.4 if i < 110 else -2.8)
                o = price
                c = max(price + delta, 10.0)
                rows.append((o, max(o, c) + 0.4, max(min(o, c) - 0.4, 1.0), c, 100.0))
                price = c
            frame = pd.DataFrame(rows, columns=["open", "high", "low", "close", "volume"])
            frame["date"] = pd.date_range("2026-01-01", periods=len(frame), freq=step, tz="UTC")
            metadata = {"pair": SOL}
            out = strat.ft_advise_signals(strat.advise_indicators(frame.copy(), metadata), metadata)
            self.assertGreater(int(out["enter_long"].sum()), 0, f"{tf} should emit enter_long")
            self.assertGreater(int(out["enter_short"].sum()), 0, f"{tf} should emit enter_short")
            self.assertGreater(int(out["exit_long"].sum()), 0, f"{tf} should emit exit_long")
            first_long = out.loc[out["enter_long"] == 1].iloc[0]
            anchor = _parse_swing_anchor(first_long["enter_tag"], "long")
            self.assertIsNotNone(anchor)
            self.assertEqual(anchor[0], int(first_long["date"].timestamp()))
            self.assertGreater(anchor[1], 0.0)
            self.assertGreater(anchor[2], 0.0)

    def test_btc_long_momentum_uses_exact_closed_candle_times(self) -> None:
        settings = {**self.config["short_swing"], "btc_long_momentum_hours": 72}
        strategy = self._build_strategy({"short_swing": settings})
        dates = pd.date_range("2026-04-01", periods=5, freq="30min", tz="UTC")
        lagged = dates - timedelta(hours=72)
        frame = pd.DataFrame({
            "date": dates, "open": 100.0, "high": 101.0, "low": 99.0,
            "close": 100.0, "volume": 100.0,
        })
        btc = pd.DataFrame({
            "date": [*lagged[[0, 1, 2, 4]], *dates[:4], dates[-1] + timedelta(minutes=30)],
            "close": [120.0, 120.0, 110.0, 100.0, 130.0, 115.0, 110.0, 200.0, 300.0],
        })
        strategy.dp.get_pair_dataframe = Mock(return_value=btc)
        metadata = {"pair": ETH}

        signals = strategy.populate_indicators(frame.copy(), metadata)
        strategy.dp.get_pair_dataframe.assert_called_once_with(BTC, "30m")
        self.assertEqual(signals["btc_long_momentum_ok"].tolist(), [True, False, False, False, False])
        strategy.dp.get_pair_dataframe.return_value = btc.loc[btc["date"].le(dates[1])]
        prefix = strategy.populate_indicators(frame.iloc[:2].copy(), metadata)
        self.assertEqual(prefix["btc_long_momentum_ok"].tolist(), [True, False])

        signals["rust_enter_long"] = 1
        signals["rust_enter_short"] = [0, 1, 0, 0, 0]
        signals["rust_exit_long"] = [0, 1, 0, 0, 0]
        signals["rust_atr"] = 1.0
        signals["rust_stop_band"] = 98.0
        out = strategy.populate_exit_trend(strategy.populate_entry_trend(signals.copy(), metadata), metadata)
        self.assertEqual(out["enter_long"].tolist(), [1, 0, 0, 0, 0])
        self.assertEqual(out["enter_short"].tolist(), [0, 1, 0, 0, 0])
        self.assertEqual(out["exit_long"].tolist(), [0, 1, 0, 0, 0])

        legacy = self.strategy.populate_indicators(frame.copy(), metadata)
        self.assertNotIn("btc_long_momentum_ok", legacy.columns)
        legacy["rust_enter_long"] = 1
        self.assertEqual(self.strategy.populate_entry_trend(legacy, metadata)["enter_long"].tolist(), [1] * 5)

    def test_btc_long_momentum_lookback_must_fit_startup_window(self) -> None:
        settings = self.config["short_swing"]
        for hours in (-1, 300):
            with self.subTest(hours=hours), self.assertRaisesRegex(StrategyError, "Invalid Short Swing indicator"):
                self._build_strategy({"short_swing": {**settings, "btc_long_momentum_hours": hours}})

    def test_two_adds_hourly_entry_filters_use_only_completed_hours(self) -> None:
        strategy = self._build_strategy({
            "short_swing": {
                **self.config["short_swing"],
                "sol_trend_lookback_hours": 480,
                "short_vol_ratio_min": 0.8,
            },
        })
        self.assertFalse(self.strategy.informative_pairs())
        self.assertEqual(
            {(pair, timeframe) for pair, timeframe, *_ in strategy.informative_pairs()},
            {(pair, "1h") for pair in PORTFOLIO_PAIRS},
        )

        boundary = pd.Timestamp("2026-04-01 00:00:00", tz="UTC")
        frame = pd.DataFrame({
            "date": pd.date_range(boundary, periods=2, freq="30min"),
            "open": 100.0, "high": 101.0, "low": 99.0, "close": 100.0, "volume": 100.0,
        })
        # Last 72 hourly returns are flat before the new hour closes with a sharp loss.
        closes = [90.0 + index % 2 for index in range(404)] + [100.0] * 77 + [40.0]
        hourly = pd.DataFrame({
            "date": pd.date_range(end=boundary, periods=len(closes), freq="h"),
            "close": closes,
        })
        strategy.dp.get_pair_dataframe = Mock(return_value=hourly)
        sol_metadata = {"pair": SOL}
        sol = strategy.populate_indicators(frame.copy(), sol_metadata)
        expected = {
            "sol_long_trend_ok": [True, False],
            "sol_short_trend_ok": [False, True],
            "short_hourly_volatility_ok": [False, True],
        }
        self.assertEqual({column: sol[column].tolist() for column in expected}, expected)

        strategy.dp.get_pair_dataframe.return_value = hourly.iloc[:-1]
        prefix = strategy.populate_indicators(frame.iloc[:1].copy(), sol_metadata)
        pd.testing.assert_frame_equal(prefix[list(expected)], sol.iloc[:1][list(expected)])

        strategy.dp.get_pair_dataframe.return_value = hourly
        eth_metadata = {"pair": ETH}
        eth = strategy.populate_indicators(frame.copy(), eth_metadata)
        for metadata, signals, expected_longs in ((sol_metadata, sol, [1, 0]), (eth_metadata, eth, [1, 1])):
            with self.subTest(pair=metadata["pair"]):
                signals = signals.assign(
                    rust_enter_long=1, rust_enter_short=1, rust_atr=1.0, rust_stop_band=98.0,
                    rust_exit_long=[0, 1], rust_exit_short=[1, 0],
                )
                out = strategy.populate_exit_trend(strategy.populate_entry_trend(signals, metadata), metadata)
                self.assertEqual(out["enter_long"].tolist(), expected_longs)
                self.assertEqual(out["enter_short"].tolist(), [0, 1])
                self.assertEqual(out["rust_enter_long"].tolist(), [1, 1])
                self.assertEqual(out["rust_enter_short"].tolist(), [1, 1])
                self.assertEqual(out["exit_long"].tolist(), [0, 1])
                self.assertEqual(out["exit_short"].tolist(), [1, 0])

    def test_two_adds_requires_hourly_data_for_filtered_entries(self) -> None:
        strategy = self._build_strategy({
            "short_swing": {
                **self.config["short_swing"],
                "sol_trend_lookback_hours": 480,
                "short_vol_ratio_min": 0.8,
            },
        })
        frame = pd.DataFrame({
            "date": pd.date_range("2026-04-01", periods=2, freq="30min", tz="UTC"),
            "open": 100.0, "high": 101.0, "low": 99.0, "close": 100.0, "volume": 100.0,
        })
        strategy.dp.get_pair_dataframe = Mock(return_value=pd.DataFrame())
        strategy.dp.runmode = RunMode.BACKTEST
        with self.assertRaises(OperationalException):
            strategy.populate_indicators(frame.copy(), {"pair": SOL})

        strategy.config["runmode"] = strategy.dp.runmode = RunMode.DRY_RUN
        for pair, expected_long in ((SOL, [0, 0]), (ETH, [1, 1])):
            with self.subTest(pair=pair):
                metadata = {"pair": pair}
                signals = strategy.populate_indicators(frame.copy(), metadata).assign(
                    rust_enter_long=1, rust_enter_short=1, rust_atr=1.0, rust_stop_band=98.0,
                )
                out = strategy.populate_entry_trend(signals, metadata)
                self.assertEqual(out["enter_long"].tolist(), expected_long)
                self.assertEqual(out["enter_short"].tolist(), [0, 0])

    def test_band_stop_and_fixed_atr_stop_volatility_sizing_and_compounding(self) -> None:
        # 默认 V2: risk=2.5% (25 USDT), max_notional=2.0x (2000 USDT => 5x stake=400 USDT)
        # ATR=1.0, band=97.5 => band_dist=2.5 (< 4.6*1.0), notional=25/0.025=1000 => 5x stake=200 USDT
        stake = self.strategy.custom_stake_amount(
            BTC, self.execution, 100.0, 300.0, 5.0, 990.0, 5.0, self.tag(1.0, 97.5, "long"), "long",
        )
        self.assertAlmostEqual(stake, 200.0, places=6)

        # 若 band 距入场过远 (90.0 => 10.0 > 4.6), 止损截断为 max_dist=4.6 => notional=543.48 => 5x stake=108.68
        capped = self.strategy.custom_stake_amount(
            BTC, self.execution, 100.0, 300.0, 5.0, 990.0, 5.0, self.tag(1.0, 90.0, "long"), "long",
        )
        self.assertAlmostEqual(capped, 108.68, places=2)

        # 低波动触发单笔 2.0x 名义上限 (2000 USDT => 5x stake=400 USDT)
        notional_capped = self.strategy.custom_stake_amount(
            BTC, self.execution, 100.0, 500.0, 5.0, 990.0, 5.0, self.tag(0.2, 99.6, "long"), "long",
        )
        self.assertAlmostEqual(notional_capped, 400.0, places=6)

        # 净值翻倍至 2000 USDT 时复利按比例放大至 400 USDT 保证金
        self.wallets.get_total_stake_amount.return_value = 2000.0 * 0.99
        compounded = self.strategy.custom_stake_amount(
            BTC, self.execution, 100.0, 600.0, 5.0, 1980.0, 5.0, self.tag(1.0, 97.5, "long"), "long",
        )
        self.assertAlmostEqual(compounded, 400.0, places=6)

    def test_independent_three_slots_and_liquidation_guard(self) -> None:
        _, amount = self.strategy._target_entry_size(BTC, 100.0, 1.0, 97.5, "long")
        self.assertTrue(
            self.strategy.confirm_trade_entry(
                BTC, "limit", amount, 100.0, "IOC", self.execution, self.tag(1.0, 97.5, "long"), "long",
            )
        )
        self.reserve(BTC, stake=160.0, leverage=5.0)
        # 同币种不可重复开仓
        self.assertFalse(
            self.strategy.confirm_trade_entry(
                BTC, "limit", amount, 100.0, "IOC", self.execution, self.tag(1.0, 97.5, "long"), "long",
            )
        )
        # 止损超过 max_stop_liq_ratio 或位于强平价之外时拒绝入场 (ATR=5.0 => max_dist=23.0 => stop=77 < liq=82)
        self.assertIsNone(self.strategy._target_entry_size(ETH, 100.0, 5.0, 0.0, "long"))
        self.assertFalse(
            self.strategy.confirm_trade_entry(
                ETH, "limit", amount, 100.0, "IOC", self.execution, self.tag(5.0, 0.0, "long"), "long",
            )
        )
        # 其余币种正常并发占用第 2、3 仓
        self.assertTrue(
            self.strategy.confirm_trade_entry(
                ETH, "limit", amount, 100.0, "IOC", self.execution, self.tag(1.0, 102.5, "short"), "short",
            )
        )

    def test_custom_stoploss_and_custom_exit_verification(self) -> None:
        self.strategy.config["runmode"] = RunMode.DRY_RUN
        trade = SimpleNamespace(
            open_rate=100.0,
            enter_tag=self.tag(1.0, 97.5, "long"),
            is_short=False,
            liquidation_price=82.0,
            leverage=5.0,
            amount=6.0,
            stake_amount=120.0,
            stop_loss=97.5,
            has_open_position=True,
            price_precision=0.01,
            precision_mode_price=TICK_SIZE,
            date_entry_fill_utc=self.execution + timedelta(seconds=10),
        )
        sl = self.strategy.custom_stoploss(BTC, trade, self.execution, 100.0, 0.0, after_fill=True)
        self.assertIsNotNone(sl)
        self.assertAlmostEqual(sl, 0.125, places=6)  # 2.5% price move * 5x leverage = 12.5%
        self.assertIsNone(self.strategy.custom_exit(BTC, trade, self.execution, 100.0, 0.0))

        # 止损未对齐 -> 立即保护退出
        trade.stop_loss = 96.0
        self.assertEqual(self.strategy.custom_exit(BTC, trade, self.execution, 100.0, 0.0), "swing_unprotected")

        # 保证金不对账 -> 立即保护退出
        trade.stop_loss = 97.5
        trade.stake_amount = 110.0
        self.assertEqual(self.strategy.custom_exit(BTC, trade, self.execution, 100.0, 0.0), "swing_margin_mismatch")

        # 迟到成交 -> 立即退出
        trade.stake_amount = 120.0
        trade.date_entry_fill_utc = self.execution + timedelta(seconds=90)
        self.assertEqual(self.strategy.custom_exit(BTC, trade, self.execution, 100.0, 0.0), "swing_stale_fill")

    def test_early_stop_uses_closed_candle_and_preserves_pyramid_lock(self) -> None:
        strategy = self._build_strategy({
            "short_swing": {**self.config["short_swing"], "early_stop_arm_atr": 1.5},
        })
        now = self.execution + timedelta(minutes=30)
        for is_short, side, direction in ((False, "long", 1), (True, "short", -1)):
            with self.subTest(side=side):
                initial_stop = 100.0 - direction * 2.5
                trade = SimpleNamespace(
                    open_rate=100.0,
                    enter_tag=self.tag(1.0, initial_stop, side),
                    is_short=is_short,
                    liquidation_price=100.0 - direction * 18.0,
                    leverage=5.0,
                    amount=6.0,
                    stake_amount=120.0,
                    stop_loss=initial_stop,
                    has_open_position=True,
                    nr_of_successful_entries=1,
                    price_precision=0.01,
                    precision_mode_price=TICK_SIZE,
                    date_entry_fill_utc=self.execution,
                )
                df = pd.DataFrame({
                    "date": [self.execution, now],
                    "close": [100.0 + direction * 1.49, 100.0 + direction * 6.0],
                })
                strategy.dp.get_analyzed_dataframe = Mock(return_value=(df, None))
                bound = df.loc[1, "close"]

                self.assertIsNone(strategy.custom_stoploss(BTC, trade, now, bound, 0.30, False))
                df.loc[0, "close"] = 100.0 + direction * 1.5
                self.assertIsNone(strategy.custom_stoploss(BTC, trade, now + timedelta(minutes=5), bound, 0.30, False))
                self.assertIsNone(strategy.custom_stoploss(BTC, trade, now, 100.0, 0.0, False))
                self.assertIsNone(self.strategy.custom_stoploss(BTC, trade, now, bound, 0.30, False))

                risk = strategy.custom_stoploss(BTC, trade, now, bound, 0.30, False)
                self.assertIsNotNone(risk)
                self.assertAlmostEqual(bound * (1.0 - direction * risk / trade.leverage), 100.0)
                self.assertEqual(trade.stop_loss, initial_stop)
                trade.stop_loss = 100.0
                self.assertIsNone(strategy.custom_exit(BTC, trade, now, bound, 0.30))
                self.assertIsNone(strategy.custom_stoploss(BTC, trade, now, bound, 0.30, False))

                trade.nr_of_successful_entries = 2
                trade.open_rate = 100.0 + direction * 2.0
                trade.stake_amount = trade.amount * trade.open_rate / trade.leverage
                risk = strategy.custom_stoploss(BTC, trade, now, bound, 0.30, True)
                self.assertIsNotNone(risk)
                trade.stop_loss = 102.21 if not is_short else 97.80
                self.assertAlmostEqual(bound * (1.0 - direction * risk / trade.leverage), trade.stop_loss)
                self.assertIsNone(strategy.custom_exit(BTC, trade, now, bound, 0.30))

    def test_v3_profit_funded_pyramid_and_breakeven_stop_lock(self) -> None:
        v3 = self._build_strategy({
            "short_swing": {
                **self.config["short_swing"],
                "min_vol_ratio": 0.80,
                "max_notional_fraction": 2.0,
                "max_total_notional_fraction": 5.5,
                "research_leverage": 6.0,
                "pyramid_arm_atr": 4.0,
                "pyramid_max_adds": 1,
                "pyramid_size_mult": 1.0,
                "pyramid_max_pair_notional_mult": 1.75,
                "pyramid_lock_be_offset": 0.002,
                "max_stop_liq_ratio": 0.60,
            }
        })
        self.assertTrue(v3.position_adjustment_enable)
        self.assertEqual(v3.max_entry_position_adjustment, 1)
        self.assertEqual(v3.version(), "short-swing-3.0")

        # 超过 max_stop_liq_ratio (0.60 / 6.0 = 10%) 的宽止损入场被拒绝
        self.assertIsNone(v3._target_entry_size(BTC, 100.0, 3.0, 0.0, "long"))  # 4.6*3=13.8% >= 10%
        self.assertIsNotNone(v3._target_entry_size(BTC, 100.0, 1.0, 97.5, "long"))  # 2.5% < 10%

        # 构造严格因果行情表（含历史与未来 K 线，确保只读 execution - 30m 的已完成 K 线）
        bar_prev = self.execution - timedelta(minutes=30)
        bar_next = self.execution
        df = pd.DataFrame(
            [
                {"date": bar_prev, "volume": 100.0, "rust_atr": 1.0, "rust_stop_band": 102.0, "exit_long": 0, "exit_short": 0},
                {"date": bar_next, "volume": 100.0, "rust_atr": 1.0, "rust_stop_band": 102.0, "exit_long": 1, "exit_short": 0},
            ]
        )
        v3.dp = SimpleNamespace(
            market=v3.dp.market,
            _exchange=self.gate,
            get_analyzed_dataframe=lambda pair, tf: (df, None),
        )
        first_order = SimpleNamespace(
            ft_order_side="buy", status="closed", ft_is_open=False, filled=10.0,
            safe_amount_after_fee=10.0, safe_price=100.0,
        )
        trade = SimpleNamespace(
            pair=BTC,
            open_rate=100.0,
            enter_tag=self.tag(1.0, 97.5, "long"),
            is_short=False,
            entry_side="buy",
            liquidation_price=84.0,
            leverage=6.0,
            amount=10.0,
            stake_amount=1000.0 / 6.0,
            stop_loss=97.5,
            has_open_position=True,
            has_open_orders=False,
            nr_of_successful_entries=1,
            orders=[first_order],
            price_precision=0.01,
            precision_mode_price=TICK_SIZE,
            date_entry_fill_utc=self.execution,
        )

        # 浮盈未达 +4.0 ATR -> 不加仓
        self.assertIsNone(
            v3.adjust_trade_position(trade, self.execution, 103.5, 0.21, 5.0, 500.0, 103.5, 103.5, 0.21, 0.21)
        )
        # 非 30m 收盘边界（例如盘中 +5m 针刺）-> 严禁追高加仓
        self.assertIsNone(
            v3.adjust_trade_position(
                trade, self.execution + timedelta(minutes=5), 104.5, 0.27, 5.0, 500.0, 104.5, 104.5, 0.27, 0.27
            )
        )
        # 浮盈达到 +4.5 ATR 且已完成前一根 K 线无 exit_long（即使未来 K 线 exit_long=1）-> 正常触发加仓
        adj = v3.adjust_trade_position(trade, self.execution, 104.5, 0.27, 5.0, 500.0, 104.5, 104.5, 0.27, 0.27)
        self.assertIsNotNone(adj)
        add_stake, add_tag = adj
        self.assertGreater(add_stake, 0.0)
        self.assertEqual(add_tag, "swing_long_pyramid_1")

        # 若已完成前一根 K 线已触发 exit_long=1 -> 禁止加仓
        df.loc[0, "exit_long"] = 1
        self.assertIsNone(
            v3.adjust_trade_position(trade, self.execution, 104.5, 0.27, 5.0, 500.0, 104.5, 104.5, 0.27, 0.27)
        )

        # 模拟加仓成交后：加权均价 ~102.2533，open_rate 四舍五入为 102.25，止损锁定于 102.25 * 1.002 -> 102.46
        second_order = SimpleNamespace(
            ft_order_side="buy", status="closed", ft_is_open=False, filled=9.5,
            safe_amount_after_fee=9.5, safe_price=104.5,
        )
        trade.orders = [first_order, second_order]
        trade.nr_of_successful_entries = 2
        trade.amount = 19.5
        trade.open_rate = 102.25
        trade.stake_amount = (10.0 * 100.0 + 9.5 * 104.5) / 6.0
        trade.liquidation_price = 86.0
        sl_after_pyr = v3.custom_stoploss(BTC, trade, self.execution, 104.5, 0.13, after_fill=True)
        self.assertIsNotNone(sl_after_pyr)
        installed_stop = 104.5 * (1.0 - sl_after_pyr / 6.0)
        self.assertAlmostEqual(round(installed_stop, 2), 102.46, places=2)
        trade.stop_loss = 102.46
        self.assertIsNone(v3.custom_exit(BTC, trade, self.execution, 104.5, 0.13))

    def test_v4_three_speed_consensus_correlation_decay_and_fee_safe_pyramid(self) -> None:
        v4_base = {
            **self.config["short_swing"],
            "atr_period": 10,
            "fast_mult": 2.0,
            "slow_mult": 4.0,
            "ema_fast_period": 0,
            "ema_slow_period": 0,
            "atr_long_period": 30,
            "min_vol_ratio": 0.70,
            "stop_atr_multiplier": 2.3,
            "risk_fraction": 0.012,
            "max_notional_fraction": 1.5,
            "max_total_notional_fraction": 3.6,
            "research_leverage": 4.0,
            "pyramid_arm_atr": 4.0,
            "pyramid_max_adds": 1,
            "pyramid_size_mult": 0.75,
            "pyramid_max_pair_notional_mult": 1.5,
            "pyramid_lock_be_offset": 0.0045,
            "max_stop_liq_ratio": 0.60,
            "consensus_mode": 1,
            "fast_reentry_only": True,
            "same_dir_risk_decay": 0.60,
        }
        v4 = self._build_strategy({"short_swing": v4_base})
        self.assertEqual(v4.version(), "short-swing-4.0")

        # 非法 V4 参数校验：三速模式下 0.75*slow < fast、非法 consensus_mode、超界衰减系数
        with self.assertRaisesRegex(StrategyError, "Invalid Short Swing"):
            self._build_strategy({"short_swing": {**v4_base, "fast_mult": 4.0, "slow_mult": 5.0}})
        with self.assertRaisesRegex(StrategyError, "Invalid Short Swing"):
            self._build_strategy({"short_swing": {**v4_base, "consensus_mode": 2}})
        with self.assertRaisesRegex(StrategyError, "Invalid Short Swing"):
            self._build_strategy({"short_swing": {**v4_base, "same_dir_risk_decay": 0.1}})

        # 原生 Rust V4 FFI 信号与 5 段锚点（含 signal_strength）验证
        rows = []
        price = 100.0
        for i in range(240):
            if i <= 29:
                delta = -0.4
            elif i <= 64:
                delta = 2.2
            elif i <= 67:
                delta = -3.5
            elif i <= 115:
                delta = 3.0
            elif i <= 165:
                delta = -2.8
            elif i <= 168:
                delta = 4.2
            else:
                delta = -3.0
            o = price
            c = max(price + delta, 20.0)
            rows.append((o, max(o, c) + 0.4, max(min(o, c) - 0.4, 1.0), c, 100.0))
            price = c
        frame = pd.DataFrame(rows, columns=["open", "high", "low", "close", "volume"])
        frame["date"] = pd.date_range("2026-01-01", periods=len(frame), freq="30min", tz="UTC")
        metadata = {"pair": BTC}
        out = v4.ft_advise_signals(v4.advise_indicators(frame.copy(), metadata), metadata)
        self.assertGreater(int(out["enter_long"].sum()), 0)
        self.assertGreater(int(out["enter_short"].sum()), 0)
        first_long = out.loc[out["enter_long"] == 1].iloc[0]
        anchor = _parse_swing_anchor(first_long["enter_tag"], "long")
        self.assertIsNotNone(anchor)
        self.assertIn(anchor[3], (0.75, 1.0))

        # 同向相关性衰减 + 共识信号强度缩放验证
        # risk=1.2% (12 USDT), stop_dist=2.0 (ATR=1.0, band=98.0 => 2%), notional=600 => 4x stake=150
        tag_full = f"swing_long:{self.signal_time}:1.0:98.0:1"
        tag_part = f"swing_long:{self.signal_time}:1.0:98.0:0.75"
        stake_full = v4.custom_stake_amount(BTC, self.execution, 100.0, 200.0, 5.0, 990.0, 4.0, tag_full, "long")
        stake_part = v4.custom_stake_amount(BTC, self.execution, 100.0, 200.0, 5.0, 990.0, 4.0, tag_part, "long")
        self.assertAlmostEqual(stake_full, 150.0, places=6)
        self.assertAlmostEqual(stake_part, 112.5, places=6)

        # 已有 1 个同向多单时，第 2 个同向多单按 0.60 衰减（150 * 0.60 = 90），反向空单不受衰减（仍为 150）
        self.reserve(BTC, stake=150.0, leverage=4.0, short=False)
        stake_second_long = v4.custom_stake_amount(ETH, self.execution, 100.0, 200.0, 5.0, 990.0, 4.0, tag_full, "long")
        self.assertAlmostEqual(stake_second_long, 90.0, places=6)
        _, amt_second_long = v4._target_entry_size(ETH, 100.0, 1.0, 98.0, "long", 1.0)
        self.assertTrue(
            v4.confirm_trade_entry(ETH, "limit", amt_second_long, 100.0, "IOC", self.execution, tag_full, "long")
        )
        tag_short = f"swing_short:{self.signal_time}:1.0:102.0:1"
        stake_opp_short = v4.custom_stake_amount(ETH, self.execution, 100.0, 200.0, 5.0, 990.0, 4.0, tag_short, "short")
        self.assertAlmostEqual(stake_opp_short, 150.0, places=6)

        # 已有 2 个同向多单时，第 3 个同向多单按 0.60^2 = 0.36 衰减（150 * 0.36 = 54）
        self.reserve(ETH, stake=90.0, leverage=4.0, short=False)
        stake_third_long = v4.custom_stake_amount(SOL, self.execution, 100.0, 200.0, 5.0, 990.0, 4.0, tag_full, "long")
        self.assertAlmostEqual(stake_third_long, 54.0, places=6)

        # 费率免疫 +0.45% 保本止损锁验证（排除自身，仅按另一个同向 ETH 持仓衰减 0.60）
        bar_prev = self.execution - timedelta(minutes=30)
        df = pd.DataFrame([
            {"date": bar_prev, "volume": 100.0, "rust_atr": 1.0, "rust_stop_band": 102.5, "exit_long": 0, "exit_short": 0},
        ])
        v4.dp = SimpleNamespace(
            market=v4.dp.market,
            _exchange=self.gate,
            get_analyzed_dataframe=lambda pair, tf: (df, None),
        )
        first_order = SimpleNamespace(
            ft_order_side="buy", status="closed", ft_is_open=False, filled=6.0,
            safe_amount_after_fee=6.0, safe_price=100.0,
        )
        trade = SimpleNamespace(
            pair=BTC,
            open_rate=100.0,
            enter_tag=tag_full,
            is_short=False,
            entry_side="buy",
            liquidation_price=80.0,
            leverage=4.0,
            amount=6.0,
            stake_amount=150.0,
            stop_loss=98.0,
            has_open_position=True,
            has_open_orders=False,
            nr_of_successful_entries=1,
            orders=[first_order],
            price_precision=0.01,
            precision_mode_price=TICK_SIZE,
            date_entry_fill_utc=self.execution,
        )
        adj = v4.adjust_trade_position(trade, self.execution, 104.5, 0.18, 5.0, 500.0, 104.5, 104.5, 0.18, 0.18)
        self.assertIsNotNone(adj)
        add_stake, add_tag = adj
        self.assertEqual(add_tag, "swing_long_pyramid_1")
        # 1000 * 0.012 * 0.60 * 0.75 * (104.5 / 2.0) = 282.15 notional => 4x stake ≈ 70.54
        self.assertAlmostEqual(add_stake, 70.54, delta=0.2)
        # 加仓后锁定 +0.45% 费率免疫止损价
        trade.nr_of_successful_entries = 2
        trade.open_rate = 101.4
        be_stop = v4._expected_trade_stop(trade, _parse_swing_anchor(tag_full, "long"), "long")
        self.assertAlmostEqual(be_stop, round(101.4 * 1.0045, 2), places=2)


if __name__ == "__main__":
    unittest.main()
