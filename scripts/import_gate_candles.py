"""将 Gate 官方 ETH_USDT 月度 1 分钟 K 线归档导入 Freqtrade。"""

import argparse
import math
from pathlib import Path
from tempfile import NamedTemporaryFile

import numpy as np
import pandas as pd


DEFAULT_DATADIR = Path("user_data/data/gate")
GATE_COLUMNS = ["timestamp", "volume", "close", "high", "low", "open"]
OUTPUT_COLUMNS = ["date", "open", "high", "low", "close", "volume"]


def read_archives(
    archives: list[Path], contract_size: float, *, interval_seconds: int = 60
) -> pd.DataFrame:
    if interval_seconds <= 0:
        raise ValueError("The candle interval in seconds must be positive.")
    frames = []
    for archive in archives:
        frame = pd.read_csv(archive, header=None, dtype=np.float64)
        if frame.shape[1] != len(GATE_COLUMNS):
            raise ValueError(f"Expected {len(GATE_COLUMNS)} columns in {archive}.")
        frame.columns = GATE_COLUMNS
        frames.append(frame)
    candles = pd.concat(frames, ignore_index=True).sort_values("timestamp", ignore_index=True)
    if candles.empty or not np.isfinite(candles.to_numpy()).all():
        raise ValueError("Gate archive contains empty, missing or non-finite candle values.")
    timestamps = candles["timestamp"]
    if not timestamps.is_unique:
        raise ValueError("Gate archives contain duplicate or overlapping timestamps.")
    # Gate 归档的时间戳是各 K 线的 UTC 起点，必须落在请求周期的整齐边界。
    if (timestamps.le(0) | timestamps.mod(interval_seconds).ne(0)).any():
        raise ValueError(f"Gate candle timestamps must align to positive UTC {interval_seconds}s boundaries.")

    prices = candles[["open", "high", "low", "close"]]
    invalid_price = prices.le(0).any(axis=1) | (
        prices["high"].lt(prices[["open", "low", "close"]].max(axis=1))
        | prices["low"].gt(prices[["open", "close"]].min(axis=1))
    )
    if invalid_price.any() or candles["volume"].lt(0).any():
        raise ValueError("Gate archive contains invalid OHLC prices or negative volume.")

    candles["date"] = pd.to_datetime(timestamps, unit="s", utc=True)
    # Gate 的归档记录合约数量，Freqtrade 读取标的资产数量。
    candles["volume"] = candles["volume"] * contract_size
    if not np.isfinite(candles["volume"]).all():
        raise ValueError("Gate archive volume is non-finite after conversion to ETH.")
    return candles[OUTPUT_COLUMNS]


def aggregate_five_minutes(candles: pd.DataFrame) -> pd.DataFrame:
    dates = candles["date"]
    gap = dates.diff().iloc[1:].ne(pd.Timedelta(minutes=1))
    if gap.any():
        following_date = dates.loc[gap.idxmax()]
        raise ValueError(f"Gate 1m history has an internal gap before {following_date}.")

    # 每个 UTC 5 分钟桶都需要五根连续的真实 K 线。仅丢弃边界不满的桶。
    grouped = candles.groupby(dates.dt.floor("5min"), sort=False)
    aggregated = grouped.agg(
        open=("open", "first"), high=("high", "max"), low=("low", "min"),
        close=("close", "last"), volume=("volume", "sum"),
    )
    aggregated = aggregated.loc[grouped.size().eq(5)].reset_index()
    if aggregated.empty:
        raise ValueError("Gate archive contains no complete UTC 5m candle.")
    if not np.isfinite(aggregated["volume"]).all():
        raise ValueError("Gate aggregate volume is non-finite.")
    return aggregated[OUTPUT_COLUMNS]


def write_exports(exports: list[tuple[Path, pd.DataFrame]]) -> None:
    staged = []
    try:
        # 先生成所有 Feather，再逐个原子替换，避免留下写入一半的数据文件。
        for output, candles in exports:
            output.parent.mkdir(parents=True, exist_ok=True)
            with NamedTemporaryFile(dir=output.parent, suffix=".tmp", delete=False) as temp:
                path = Path(temp.name)
            staged.append((path, output))
            candles.to_feather(path)
        for path, output in staged:
            path.replace(output)
    finally:
        for path, _ in staged:
            path.unlink(missing_ok=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", nargs="+", type=Path, help="Gate ETH_USDT candlesticks_1m .csv.gz")
    output_options = parser.add_mutually_exclusive_group()
    output_options.add_argument("--datadir", type=Path, default=DEFAULT_DATADIR, help="Gate data directory")
    output_options.add_argument("--output", type=Path, help="Override the 1m Feather output path")
    parser.add_argument("--aggregate-5m", action="store_true", help="Also write complete UTC 5m candles")
    parser.add_argument("--contract-size", type=float, default=0.01, help="ETH per Gate contract")
    args = parser.parse_args()
    if not math.isfinite(args.contract_size) or args.contract_size <= 0:
        parser.error("contract size must be positive and finite")

    minute_output = args.output or args.datadir / "futures" / "ETH_USDT_USDT-1m-futures.feather"
    five_minute_output = minute_output.with_name("ETH_USDT_USDT-5m-futures.feather")
    if args.aggregate_5m and minute_output.resolve() == five_minute_output.resolve():
        parser.error("1m and 5m outputs must have different paths")

    try:
        candles = read_archives(args.archive, args.contract_size)
        exports = [(minute_output, candles)]
        if args.aggregate_5m:
            exports.append((five_minute_output, aggregate_five_minutes(candles)))
        write_exports(exports)
    except (ValueError, OSError) as error:
        parser.error(str(error))
    for output, frame in exports:
        print(f"Imported {len(frame)} closed candles from {frame.date.min()} to {frame.date.max()} in {output}.")


if __name__ == "__main__":
    main()
