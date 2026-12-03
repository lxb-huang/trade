"""将 Gate 官方成交、标记价格与资金费历史导入海龟回测目录。"""

import argparse
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from shutil import copyfileobj
from tempfile import NamedTemporaryFile
from urllib.request import urlopen

import numpy as np
import pandas as pd

from export_gate_research import read_funding, require_coverage, settlement_rates
from import_gate_candles import OUTPUT_COLUMNS, read_archives, write_exports


DEFAULT_DATA = Path("user_data/data/gate-turtle")
ARCHIVE_ROOT = Path("target")
MARK_FIELDS = {"t": "date", "o": "open", "h": "high", "l": "low", "c": "close", "v": "volume"}
ARCHIVE_URL = "https://download.gatedata.org/futures_usdt"
MARK_URL = "https://api.gateio.ws/api/v4/futures/usdt/candlesticks?contract=mark_ETH_USDT&interval=1h"


def fetch_source(item: tuple[Path, str]) -> None:
    path, url = item
    if path.exists():
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    # 在完整响应关闭后才替换目标文件，重新执行时不会采用中断产生的临时文件。
    with NamedTemporaryFile(dir=path.parent, suffix=".tmp", delete=False) as target:
        staging = Path(target.name)
        try:
            with urlopen(url, timeout=60) as response:
                copyfileobj(response, target)
            expected = response.headers.get("Content-Length")
            if target.tell() <= 0 or (expected and target.tell() != int(expected)):
                raise ValueError(f"Incomplete Gate response for {path.name}")
            target.close()
            staging.replace(path)
        finally:
            target.close()
            staging.unlink(missing_ok=True)


def read_marks(paths: list[Path]) -> pd.DataFrame:
    frames = []
    for path in paths:
        month = pd.Timestamp(year=int(path.stem[-6:-2]), month=int(path.stem[-2:]), day=1, tz="UTC")
        rows = pd.read_json(path)[list(MARK_FIELDS)].rename(columns=MARK_FIELDS)
        rows["date"] = pd.to_datetime(rows["date"], unit="s", utc=True)
        # 查询上界可能返回下一月刚开盘的部分 K 线，以上一月的开区间去掉它。
        frames.append(rows.loc[rows["date"].ge(month) & rows["date"].lt(month + pd.offsets.MonthBegin())])
    marks = pd.concat(frames, ignore_index=True).sort_values("date", ignore_index=True)
    prices = marks[["open", "high", "low", "close"]].apply(pd.to_numeric)
    if (
        not np.isfinite(prices.to_numpy()).all()
        or prices.le(0).any(axis=None)
        or prices["high"].lt(prices[["open", "low", "close"]].max(axis=1)).any()
        or prices["low"].gt(prices[["open", "close"]].min(axis=1)).any()
    ):
        raise ValueError("Gate mark history contains invalid OHLC prices.")
    marks[prices.columns] = prices
    marks["volume"] = 0.0  # 标记价格不是成交，Freqtrade 仍要求 OHLCV 的 volume 列。
    return marks[OUTPUT_COLUMNS]


def select_hours(frame: pd.DataFrame, hours: pd.DatetimeIndex, label: str) -> pd.DataFrame:
    selected = frame.loc[frame["date"].ge(hours[0]) & frame["date"].le(hours[-1])].copy()
    require_coverage(pd.DatetimeIndex(selected["date"]), hours, label)
    return selected.reset_index(drop=True)


def import_history(start: pd.Timestamp, end: pd.Timestamp, source: Path, output: Path, download: bool) -> None:
    if end <= start or start.floor("4h") != start or end.floor("4h") != end:
        raise ValueError("Choose a nonempty interval aligned to UTC four-hour boundaries.")
    hours = pd.date_range(start, end, freq="1h", inclusive="left")
    months = pd.date_range(start.normalize().replace(day=1), end - pd.Timedelta(seconds=1), freq="MS")
    keys = [month.strftime("%Y%m") for month in months]
    candle_paths = [source / "gate-turtle-candles" / f"ETH_USDT-{key}.csv.gz" for key in keys]
    mark_paths = [source / "gate-turtle-mark-candles" / f"ETH_USDT-{key}.json" for key in keys]
    funding_paths = [source / "gate-turtle-funding" / f"ETH_USDT-{key}.csv.gz" for key in keys]
    if download:
        inputs = []
        for month, key, candle, mark, funding in zip(months, keys, candle_paths, mark_paths, funding_paths, strict=True):
            next_month = month + pd.offsets.MonthBegin()
            inputs.extend([
                (candle, f"{ARCHIVE_URL}/candlesticks_1h/{key}/{candle.name}"),
                (mark, f"{MARK_URL}&from={int(month.timestamp())}&to={int(next_month.timestamp())}"),
                (funding, f"{ARCHIVE_URL}/funding_applies/{key}/{funding.name}"),
            ])
        with ThreadPoolExecutor(max_workers=4) as workers:
            for _ in workers.map(fetch_source, inputs):
                pass

    hourly = select_hours(read_archives(candle_paths, 0.01, interval_seconds=3600), hours, "Gate futures 1h")
    marks = select_hours(read_marks(mark_paths), hours, "Gate mark 1h")
    # 整个区间验证四小时分组完整性以后再聚合，价格和成交量都来自真实小时线。
    grouped = hourly.groupby(hourly["date"].dt.floor("4h"), sort=False)
    four_hour = grouped.agg(open=("open", "first"), high=("high", "max"), low=("low", "min"),
                            close=("close", "last"), volume=("volume", "sum")).reset_index()
    funds = settlement_rates(read_funding(None, funding_paths), start.ceil("8h"), end).rename_axis("date").reset_index()

    directory = output / "futures"
    write_exports([
        (directory / "ETH_USDT_USDT-1h-futures.feather", hourly),
        (directory / "ETH_USDT_USDT-4h-futures.feather", four_hour[OUTPUT_COLUMNS]),
        (directory / "ETH_USDT_USDT-1h-mark.feather", marks),
        (directory / "ETH_USDT_USDT-1h-funding_rate.feather", funds),
    ])
    print(f"Imported {len(hourly)} 1h trades and marks, {len(four_hour)} 4h bars, and {len(funds)} settlements.")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--start", default="2025-11-01T04:00:00Z", help="Inclusive UTC start")
    parser.add_argument("--end", default="2026-12-01T00:00:00Z", help="Exclusive UTC end")
    parser.add_argument("--source", type=Path, default=ARCHIVE_ROOT, help="Directory with downloaded source folders")
    parser.add_argument("--datadir", type=Path, default=DEFAULT_DATA)
    parser.add_argument("--download", action="store_true", help="Download missing files from the Gate public endpoints")
    args = parser.parse_args()
    try:
        import_history(pd.to_datetime(args.start, utc=True), pd.to_datetime(args.end, utc=True),
                       args.source, args.datadir, args.download)
    except (ArithmeticError, KeyError, TypeError, ValueError, OSError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
