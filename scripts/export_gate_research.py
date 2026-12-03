"""将 Gate ETH_USDT 官方 K 线和实际资金费率导出为 Rust 筛选输入。"""

import argparse
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import NamedTemporaryFile

import numpy as np
import pandas as pd

from import_gate_candles import read_archives
from run_futures_validation import parse_local_midnight


PRICE_COLUMNS = ["open", "high", "low", "close"]
MARK_ARCHIVE_COLUMNS = ["timestamp", "index_price", "mark_price", "last_price"]
MARK_COLUMNS = ["mark_open", "mark_high", "mark_low", "mark_close"]
# Gate ETH_USDT 2026 年 2 月的最大原始间隔为 10.348 秒。为正常的十秒发布周期留出抖动余量。
MAX_MARK_GAP_SECONDS = 11.0


def require_coverage(actual: pd.DatetimeIndex, expected: pd.DatetimeIndex, label: str) -> None:
    if actual.as_unit("ns").equals(expected.as_unit("ns")):
        return
    missing = expected.difference(actual)
    if len(missing):
        raise ValueError(f"{label} is missing {len(missing)} timestamps, starting at {missing[0]}.")
    raise ValueError(f"{label} has unexpected, duplicate or unordered timestamps.")


def reconcile_inactive_bars(
    candles: pd.DataFrame, reference: pd.DataFrame, expected: pd.DatetimeIndex,
) -> tuple[pd.DataFrame, int, int]:
    minutes = expected[::6]
    require_coverage(pd.DatetimeIndex(reference["date"]), minutes, "Official Gate 1m history")

    # 先聚合实际观测的 10 秒 K 线，尚未补入的时间点不参与官方 OHLCV 对照。
    minute_keys = candles["date"].dt.floor("min")
    observed = candles.groupby(minute_keys, sort=False).agg(
        open=("open", "first"), high=("high", "max"), low=("low", "min"),
        close=("close", "last"), volume=("volume", "sum"),
    )
    require_coverage(observed.index, minutes, "Minutes observed in Gate 10s history")

    missing = expected.difference(pd.DatetimeIndex(candles["date"]))
    if missing.empty:
        return candles, 0, 0
    incomplete = missing.floor("min").unique()
    observed = observed.reindex(incomplete)
    official = reference.set_index("date").reindex(incomplete)[observed.columns]
    # 只对需要补入的分钟核验集合量，容差仅覆盖浮点运算。原生 10 秒记录原样保留。
    matches = np.isclose(observed.to_numpy(), official.to_numpy(), rtol=1e-12, atol=1e-12)
    if not matches.all():
        row, column = np.argwhere(~matches)[0]
        raise ValueError(
            f"Gate 10s and official 1m {observed.columns[column]} disagree at {observed.index[row]} "
            f"({observed.iat[row, column]} vs {official.iat[row, column]})."
        )

    traded = candles["volume"].gt(0).groupby(minute_keys, sort=False).any()
    traded_incomplete = traded.reindex(incomplete)
    if not traded_incomplete.all():
        raise ValueError(f"Gate 10s history has no observed trade at {traded_incomplete.idxmin()}.")

    reconciled = candles.set_index("date").reindex(expected)
    prior_close = reconciled["close"].ffill().loc[missing]
    if prior_close.isna().any():
        raise ValueError(f"Gate 10s history has no previous close for leading gap at {missing[0]}.")
    # 缺少成交记录的时段沿用前一收盘价，以零成交量标记为不能成交的 K 线。
    for column in PRICE_COLUMNS:
        reconciled.loc[missing, column] = prior_close
    reconciled.loc[missing, "volume"] = 0.0
    return reconciled.rename_axis("date").reset_index(), len(missing), len(incomplete)


def read_funding(path: Path | None, archives: list[Path]) -> pd.DataFrame:
    if path is not None:
        return pd.read_feather(path, columns=["date", "funding_rate"])
    rows = [pd.read_csv(archive, header=None, dtype=np.float64) for archive in archives]
    if any(frame.shape[1] != 2 for frame in rows):
        raise ValueError("Expected timestamp and funding rate in each Gate funding archive.")
    funding = pd.concat(rows, ignore_index=True)
    funding.columns = ["timestamp", "funding_rate"]
    timestamps = funding.pop("timestamp")
    if not np.isfinite(timestamps).all() or (timestamps <= 0).any():
        raise ValueError("Invalid timestamp in Gate funding archives.")
    # 归档记录可能比计划结算晚几秒，统一映射到该分钟的结算边界。
    funding["date"] = pd.to_datetime(timestamps, unit="s", utc=True).dt.floor("min")
    return funding.sort_values("date", ignore_index=True)


def settlement_rates(funding: pd.DataFrame, start: datetime, end: datetime) -> pd.Series:
    dates = pd.to_datetime(funding["date"], utc=True)
    if dates.isna().any():
        raise ValueError("Funding Feather contains a missing timestamp.")
    selected = dates.ge(start) & dates.lt(end)
    settlements = pd.DatetimeIndex(dates[selected])
    expected = pd.date_range(start, end, freq="8h", inclusive="left")
    require_coverage(settlements, expected, "Gate 8h funding history")
    rates = pd.to_numeric(funding.loc[selected, "funding_rate"]).to_numpy(dtype=np.float64)
    if not np.isfinite(rates).all():
        raise ValueError("Gate funding rates must be finite within the screening window.")
    return pd.Series(rates, index=settlements, name="funding_rate")


def read_mark_archives(archives: list[Path]) -> tuple[np.ndarray, np.ndarray]:
    frames = []
    for path in archives:
        frame = pd.read_csv(path, header=None, dtype=np.float64, float_precision="round_trip")
        if frame.shape[1] != len(MARK_ARCHIVE_COLUMNS):
            raise ValueError(f"Expected {len(MARK_ARCHIVE_COLUMNS)} columns in mark archive {path}.")
        values = frame.to_numpy()
        if frame.empty or not np.isfinite(values).all() or (values <= 0).any():
            raise ValueError(f"Invalid mark timestamp or price in {path}.")
        frame.columns = MARK_ARCHIVE_COLUMNS
        frames.append(frame[["timestamp", "mark_price"]])
    updates = pd.concat(frames, ignore_index=True).sort_values("timestamp", ignore_index=True)
    if not updates["timestamp"].is_unique:
        raise ValueError("Gate mark archives contain duplicate or overlapping timestamps.")
    return updates["timestamp"].to_numpy(), updates["mark_price"].to_numpy()


def require_mark_cadence(timestamps: np.ndarray, start: int, end: int) -> None:
    if len(timestamps) == 0:
        raise ValueError("Gate mark history has no tick at or before the first candle.")
    if start - timestamps[0] > MAX_MARK_GAP_SECONDS:
        raise ValueError("Gate mark history has no fresh opening tick at the first candle.")
    if end - timestamps[-1] > MAX_MARK_GAP_SECONDS:
        raise ValueError("Gate mark history ends with a stale tick before the last candle closes.")
    gaps = np.diff(timestamps)
    if len(gaps) and gaps.max() > MAX_MARK_GAP_SECONDS:
        gap_index = int(gaps.argmax())
        gap_start = pd.to_datetime(timestamps[gap_index], unit="s", utc=True)
        raise ValueError(f"Gate mark history has a {gaps[gap_index]:.3f}s publication gap at {gap_start}.")


def mark_candles(
    timestamps: np.ndarray, prices: np.ndarray, bar_starts: np.ndarray, interval_seconds: int,
) -> np.ndarray:
    # 标记价格在下一次发布前沿用上一值。开盘含边界更新，收盘严格排除下一根开盘更新。
    openings = np.searchsorted(timestamps, bar_starts, side="right") - 1
    ends = np.searchsorted(timestamps, bar_starts + interval_seconds, side="left")
    if openings[0] < 0:
        raise ValueError("Gate mark history has no tick at or before the first candle.")
    require_mark_cadence(
        timestamps[openings[0]:ends[-1]], int(bar_starts[0]), int(bar_starts[-1]) + interval_seconds,
    )
    mark_open = prices[openings]
    mark_close = prices[ends - 1]
    mark_high = mark_open.copy()
    mark_low = mark_open.copy()
    # 极值从开盘沿用值起算，再纳入每根 K 线时段内已发布的更新。
    first_tick = np.searchsorted(timestamps, bar_starts[0], side="left")
    positions = slice(first_tick, ends[-1])
    buckets = ((timestamps[positions] - bar_starts[0]) // interval_seconds).astype(np.intp)
    np.maximum.at(mark_high, buckets, prices[positions])
    np.minimum.at(mark_low, buckets, prices[positions])
    return np.column_stack((mark_open, mark_high, mark_low, mark_close))


def write_csv(frame: pd.DataFrame, output: Path) -> None:
    output.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=output.parent, suffix=".tmp", delete=False) as temporary:
        temporary_path = Path(temporary.name)
    try:
        frame.to_csv(temporary_path, index=False, lineterminator="\n")
        temporary_path.replace(output)
    finally:
        temporary_path.unlink(missing_ok=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", nargs="+", type=Path, help="Gate ETH_USDT candlesticks_10s or candlesticks_1m .csv.gz")
    funding = parser.add_mutually_exclusive_group(required=True)
    funding.add_argument("--funding", type=Path, help="Freqtrade funding-rate Feather file")
    funding.add_argument("--funding-archive", action="append", type=Path, help="Gate funding_applies .csv.gz, repeatable")
    parser.add_argument("--from", dest="start", required=True, help="Asia/Shanghai YYYYMMDD inclusive")
    parser.add_argument("--to", dest="end", required=True, help="Asia/Shanghai YYYYMMDD exclusive")
    parser.add_argument("--warmup-minutes", type=int, default=120, help="Minutes before the screening window")
    parser.add_argument("--bar-seconds", type=int, choices=(10, 60), default=60, help="Native archive interval in seconds")
    parser.add_argument("--reconcile-minute", action="append", type=Path, default=[], help="Official 1m archive for 10s reconciliation, repeatable")
    parser.add_argument("--mark-archive", action="append", type=Path, default=[], help="Gate mark_prices .csv.gz, repeatable")
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    bar_label = "1m" if args.bar_seconds == 60 else "10s"

    try:
        funding_paths = [args.funding] if args.funding is not None else args.funding_archive
        sources = [*funding_paths, *args.archive, *args.reconcile_minute, *args.mark_archive]
        if args.output.resolve() in {path.resolve() for path in sources}:
            raise ValueError("Choose an output path separate from the source inputs.")
        if args.reconcile_minute and args.bar_seconds != 10:
            raise ValueError("--reconcile-minute requires --bar-seconds 10.")
        start = parse_local_midnight(args.start)
        end = parse_local_midnight(args.end)
        if start >= end or args.warmup_minutes < 0:
            raise ValueError("Expected a nonempty window and nonnegative warmup minutes.")
        first = start - timedelta(minutes=args.warmup_minutes)
        candles = read_archives(args.archive, contract_size=0.01, interval_seconds=args.bar_seconds)
        candles = candles.loc[candles["date"].ge(first) & candles["date"].lt(end)].copy()
        expected = pd.date_range(first, end, freq=timedelta(seconds=args.bar_seconds), inclusive="left")
        reconstructed = 0
        reconciled_minutes = 0
        if args.reconcile_minute:
            reference = read_archives(args.reconcile_minute, contract_size=0.01)
            reference = reference.loc[reference["date"].ge(first) & reference["date"].lt(end)]
            candles, reconstructed, reconciled_minutes = reconcile_inactive_bars(candles, reference, expected)
        dates = pd.DatetimeIndex(candles.pop("date"))
        # 默认要求全部原生周期记录。经独立归档核验的补入结果也要有完整覆盖。
        require_coverage(dates, expected, f"Gate {bar_label} candle history")
        rates = settlement_rates(read_funding(args.funding, args.funding_archive or []), start, end)

        # 预热只提供指标历史。资金费率只写入测试期内结算时刻开盘的那根 K 线。
        bar_starts = dates.as_unit("s").asi8
        candles.insert(0, "timestamp", bar_starts)
        candles["funding_rate"] = rates.reindex(dates, fill_value=0.0).to_numpy()
        if args.mark_archive:
            timestamps, mark_prices = read_mark_archives(args.mark_archive)
            candles[MARK_COLUMNS] = mark_candles(timestamps, mark_prices, bar_starts, args.bar_seconds)
        write_csv(candles, args.output)
    except (KeyError, OSError, OverflowError, TypeError, ValueError) as error:
        parser.error(str(error))
    print(f"Exported {len(candles)} {bar_label} candles and {len(rates)} settlements to {args.output}.")
    if args.reconcile_minute:
        print(f"Reconstructed {reconstructed} inactive 10s candles in {reconciled_minutes} reconciled minutes.")


if __name__ == "__main__":
    main()
