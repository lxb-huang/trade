"""Freqtrade 入站适配器，为 Rust 信号引擎提供已收盘 K 线。"""

import ctypes
import logging
import os
import sys
from functools import cached_property
from pathlib import Path

import numpy as np
from numpy.typing import NDArray
from pandas import DataFrame, Series

from freqtrade.constants import Config
from freqtrade.enums import RunMode, TradingMode
from freqtrade.exceptions import OperationalException
from freqtrade.strategy import IStrategy


_CANDLE_COLUMNS = ["open", "high", "low", "close", "volume"]
_LIBRARY_NAMES = {
    "win32": "rust_quant.dll",
    "linux": "librust_quant.so",
    "darwin": "librust_quant.dylib",
}
_ABI_VERSION = 1
logger = logging.getLogger(__name__)


class _Candle(ctypes.Structure):
    _fields_ = [(column, ctypes.c_double) for column in _CANDLE_COLUMNS]


class _Signal(ctypes.Structure):
    _fields_ = [("enter", ctypes.c_uint8), ("exit", ctypes.c_uint8)]


def _library_path() -> Path:
    explicit = os.environ.get("RUST_QUANT_LIB")
    if explicit:
        return Path(explicit).expanduser().resolve()

    name = _LIBRARY_NAMES.get(sys.platform)
    if name is None:
        raise OperationalException("Set RUST_QUANT_LIB to the native library path on this platform.")
    return Path(__file__).resolve().parents[2] / "target" / "release" / name


class _SignalEngine:
    def __init__(
        self, export: str = "rust_quant_signals", signal_type: type[ctypes.Structure] = _Signal
    ) -> None:
        self._signal_type = signal_type
        self._signal_width = ctypes.sizeof(signal_type)
        path = _library_path()
        try:
            self._library = ctypes.CDLL(str(path))
        except OSError as error:
            raise OperationalException(
                f"Cannot load Rust signals from {path}. Run cargo build --release "
                "or set RUST_QUANT_LIB to the matching native library."
            ) from error

        try:
            abi_version = self._library.rust_quant_abi_version
            abi_version.argtypes = []
            abi_version.restype = ctypes.c_uint32
            found_version = abi_version()
            if found_version != _ABI_VERSION:
                raise OperationalException(
                    f"Rust signal ABI mismatch at {path}: "
                    f"expected {_ABI_VERSION}, got {found_version}."
                )
            self._evaluate = getattr(self._library, export)
        except AttributeError as error:
            raise OperationalException(f"Rust signal export {export} is missing from {path}.") from error

        self._evaluate.argtypes = [
            ctypes.POINTER(_Candle), ctypes.c_size_t, ctypes.POINTER(signal_type)
        ]
        self._evaluate.restype = ctypes.c_int32
        logger.info("Loaded Rust signal library from %s (ABI %s)", path, found_version)

    def evaluate(self, frame: DataFrame, pair: str) -> NDArray[np.uint8]:
        output = np.empty((len(frame), self._signal_width), dtype=np.uint8)
        if len(frame) == 0:
            return output

        # 保留 Freqtrade 的行顺序，把 OHLCV 转为与 Rust Candle 兼容的连续内存。
        try:
            values = frame.loc[:, _CANDLE_COLUMNS].to_numpy(dtype=np.float64)
        except (KeyError, TypeError, ValueError) as error:
            raise OperationalException(f"Invalid OHLCV columns for {pair}.") from error
        if values.shape != (len(frame), len(_CANDLE_COLUMNS)):
            raise OperationalException(f"Expected exactly one column per candle field for {pair}.")
        candles = np.require(values, requirements=["C", "A"])
        status = self._evaluate(
            candles.ctypes.data_as(ctypes.POINTER(_Candle)),
            len(frame),
            output.ctypes.data_as(ctypes.POINTER(self._signal_type)),
        )
        if status != 0:
            raise OperationalException(
                f"Rust signal engine rejected candles for {pair} (code {status})."
            )
        return output


def _validate_candle_dates(frame: DataFrame, pair: str) -> None:
    if len(frame):
        dates = frame.get("date")
        if not (isinstance(dates, Series) and dates.is_unique and dates.is_monotonic_increasing):
            raise OperationalException(f"Expected unique, increasing candle timestamps for {pair}.")


class RustTrend(IStrategy):
    """将 Rust 的信号映射到 Freqtrade 的现货订单和保护机制。"""

    INTERFACE_VERSION = 3
    timeframe = "1h"
    startup_candle_count = 200
    process_only_new_candles = True
    can_short = False

    minimal_roi = {}
    stoploss = -0.04
    trailing_stop = False
    use_exit_signal = True
    exit_profit_only = False
    position_adjustment_enable = False
    ignore_buying_expired_candle_after = 300
    order_types = {
        "entry": "market",
        "exit": "market",
        "stoploss": "market",
        "stoploss_on_exchange": False,
    }

    def __init__(self, config: Config) -> None:
        # 构造时拒绝实盘模式，此时 Freqtrade 尚未初始化交易数据库和 RPC。
        if config.get("runmode") == RunMode.LIVE:
            raise OperationalException("RustTrend supports backtesting and dry-run trading only.")
        super().__init__(config)

    @property
    def protections(self) -> list[dict]:
        # 冷却仅锁定已退出交易对。连续止损触发全局暂停开仓。
        return [
            {"method": "CooldownPeriod", "stop_duration_candles": 2},
            {
                "method": "StoplossGuard",
                "lookback_period_candles": 72,
                "trade_limit": 3,
                "stop_duration_candles": 24,
                "only_per_pair": False,
            },
        ]

    @cached_property
    def _engine(self) -> _SignalEngine:
        return _SignalEngine()

    def bot_start(self, **kwargs) -> None:
        trading_mode = self.config.get("trading_mode", TradingMode.SPOT)
        if trading_mode != TradingMode.SPOT or self.timeframe != "1h":
            raise OperationalException("RustTrend requires spot markets and a 1h timeframe.")
        # 启动时检查库和 ABI，使装载问题在分析和模拟撮合前暴露。
        _ = self._engine

    def populate_indicators(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        # Rust 的窗口依赖时间顺序。信号由 Freqtrade 延后到下一根 K 线执行。
        pair = metadata["pair"]
        _validate_candle_dates(dataframe, pair)
        signals = self._engine.evaluate(dataframe, pair)
        dataframe["rust_enter"] = signals[:, 0]
        dataframe["rust_exit"] = signals[:, 1]
        return dataframe

    def populate_entry_trend(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        dataframe["enter_long"] = dataframe["rust_enter"]
        dataframe.loc[dataframe["enter_long"] == 1, "enter_tag"] = "rust_trend_breakout"
        return dataframe

    def populate_exit_trend(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        dataframe["exit_long"] = dataframe["rust_exit"]
        dataframe.loc[dataframe["exit_long"] == 1, "exit_tag"] = "rust_trend_exit"
        return dataframe
