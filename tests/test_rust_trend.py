"""Integration checks for the pandas-to-Rust boundary and Freqtrade callbacks."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import pandas as pd

from freqtrade.configuration import validate_config_consistency
from freqtrade.enums import RunMode, TradingMode
from freqtrade.exceptions import OperationalException
from freqtrade.resolvers import StrategyResolver

from user_data.strategies.RustTrend import RustTrend


def candle_frame() -> pd.DataFrame:
    frame = pd.DataFrame(
        [(100, 100.5, 99.5, 100, 100)] * 230,
        columns=["open", "high", "low", "close", "volume"],
        index=range(1000, 1460, 2),
    ).astype(float)
    frame.iloc[210] = (100, 103.5, 99.5, 103, 115)
    frame.iloc[211] = (103, 104.5, 102.5, 104, 116)
    frame.iloc[212] = (104, 104.5, 98.5, 99, 125)
    frame["date"] = pd.date_range("2024-01-01", periods=len(frame), freq="h", tz="UTC")
    return frame


class RustTrendIntegrationTest(unittest.TestCase):
    metadata = {"pair": "BTC/USDT"}

    def test_signals_keep_candle_positions_and_ohlcv(self) -> None:
        user_dir = Path(__file__).resolve().parents[1] / "user_data"
        config = json.loads((user_dir / "config.spot.json").read_text(encoding="utf-8"))
        config.update({"user_data_dir": user_dir, "runmode": RunMode.BACKTEST})
        strategy = StrategyResolver.load_strategy(config)
        validate_config_consistency(config)
        strategy.ft_bot_start()
        original = candle_frame()
        frame = strategy.advise_indicators(original.copy(), self.metadata)
        frame = strategy.ft_advise_signals(frame, self.metadata)

        pd.testing.assert_frame_equal(frame[original.columns], original)
        self.assertTrue(frame.iloc[:200][["enter_long", "exit_long"]].eq(0).all().all())
        self.assertEqual(frame.iloc[210]["enter_long"], 1)
        self.assertEqual(frame.iloc[210]["enter_tag"], "rust_trend_breakout")
        self.assertEqual(frame.iloc[212]["exit_long"], 1)
        self.assertEqual(frame.iloc[212]["exit_tag"], "rust_trend_exit")
        self.assertFalse((frame["enter_long"].eq(1) & frame["exit_long"].eq(1)).any())

    def test_invalid_candles_fail_analysis(self) -> None:
        strategy = RustTrend({"runmode": RunMode.BACKTEST})
        frame = candle_frame()
        frame.loc[frame.index[-1], "volume"] = -1
        with self.assertRaisesRegex(OperationalException, "rejected candles for BTC/USDT"):
            strategy.populate_indicators(frame, self.metadata)

    def test_out_of_order_or_duplicate_timestamps_fail_analysis(self) -> None:
        strategy = RustTrend({"runmode": RunMode.BACKTEST})
        frame = candle_frame()
        with self.assertRaisesRegex(OperationalException, "unique, increasing candle timestamps"):
            strategy.populate_indicators(frame.iloc[::-1], self.metadata)
        frame.loc[frame.index[-1], "date"] = frame.iloc[-2]["date"]
        with self.assertRaisesRegex(OperationalException, "unique, increasing candle timestamps"):
            strategy.populate_indicators(frame, self.metadata)

    def test_missing_library_fails_startup(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "missing-native-library"
            with patch.dict("os.environ", {"RUST_QUANT_LIB": str(path)}):
                strategy = RustTrend({"runmode": RunMode.DRY_RUN})
                with self.assertRaisesRegex(OperationalException, "Cannot load Rust signals"):
                    strategy.bot_start()

    def test_incompatible_library_fails_startup(self) -> None:
        with patch("user_data.strategies.RustTrend.ctypes.CDLL") as load:
            load.return_value.rust_quant_abi_version.return_value = 2
            strategy = RustTrend({"runmode": RunMode.DRY_RUN})
            with self.assertRaisesRegex(OperationalException, "expected 1, got 2"):
                strategy.bot_start()

    def test_live_and_futures_fail_startup(self) -> None:
        with self.assertRaisesRegex(OperationalException, "dry-run trading only"):
            RustTrend({"runmode": RunMode.LIVE})
        with self.assertRaisesRegex(OperationalException, "requires spot markets"):
            RustTrend({"runmode": RunMode.BACKTEST, "trading_mode": TradingMode.FUTURES}).bot_start()
