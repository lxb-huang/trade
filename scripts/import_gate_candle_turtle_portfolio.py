"""导入 BTC、ETH、SOL 的 Gate 成交、标记价与实际结算资金费。"""

import argparse
import json
import math
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pandas as pd

from export_gate_research import read_funding, settlement_rates
from import_gate_candles import OUTPUT_COLUMNS, read_archives, write_exports
from import_gate_turtle_history import ARCHIVE_URL, fetch_source, read_marks, select_hours
from turtle_gate_backtesting import GATE_FUTURES, snapshot_data


CONTRACTS = ("BTC_USDT", "ETH_USDT", "SOL_USDT")
START = pd.Timestamp("2025-11-01T00:00:00Z")
END = pd.Timestamp("2026-12-01T00:00:00Z")


def historical_sources(source: Path, contract: str) -> dict[str, list[tuple[Path, str]]]:
    sources = {"trades": [], "mark": [], "funding": []}
    for month in pd.date_range(START, END, freq="MS", inclusive="left"):
        key = month.strftime("%Y%m")
        filename = f"{contract}-{key}.csv.gz"
        for kind, table in (("trades", "candlesticks_1h"), ("funding", "funding_applies")):
            sources[kind].append((source / kind / filename, f"{ARCHIVE_URL}/{table}/{key}/{filename}"))
        start = int(month.timestamp())
        end = int((month + pd.offsets.MonthBegin()).timestamp())
        url = f"{GATE_FUTURES}/candlesticks?contract=mark_{contract}&interval=1h&from={start}&to={end}"
        sources["mark"].append((source / "mark" / f"{contract}-{key}.json", url))
    return sources


def import_history(source: Path, datadir: Path, metadata: Path, download: bool) -> None:
    snapshot = json.loads(metadata.read_bytes())
    if snapshot.get("schema_version") != 1 or set(snapshot.get("markets", {})) != set(CONTRACTS):
        raise ValueError("Gate 市场快照必须包含 BTC、ETH、SOL 的合约和风险档位。")
    contracts = {name: snapshot_data(snapshot["markets"][name], name)[0] for name in CONTRACTS}
    sources = {name: historical_sources(source, name) for name in CONTRACTS}
    if download:
        entries = [item for asset in sources.values() for category in asset.values() for item in category]
        with ThreadPoolExecutor(max_workers=8) as executor:
            for _ in executor.map(fetch_source, entries):
                pass

    hours = pd.date_range(START, END, freq="1h", inclusive="left")
    exports = []
    for name, paths in sources.items():
        files = {kind: [path for path, _ in entries] for kind, entries in paths.items()}
        # Gate 归档的成交量以张为单位。换算后与 Freqtrade 读取的标的币数量一致。
        multiplier = float(contracts[name]["quanto_multiplier"])
        if not math.isfinite(multiplier) or multiplier <= 0:
            raise ValueError(f"{name} 的 Gate 合约乘数无效。")
        trades = read_archives(files["trades"], multiplier, interval_seconds=3600)
        trades = select_hours(trades, hours, f"{name} 1h futures")
        marks = select_hours(read_marks(files["mark"]), hours, f"{name} 1h mark")
        # 只有所有原始小时完整才聚合。资金费使用各合约的官方实际结算记录。
        main = trades.groupby(trades["date"].dt.floor("4h"), sort=False).agg(
            open=("open", "first"), high=("high", "max"), low=("low", "min"),
            close=("close", "last"), volume=("volume", "sum"),
        ).reset_index()[OUTPUT_COLUMNS]
        funding = settlement_rates(read_funding(None, files["funding"]), START, END)
        funding = funding.rename_axis("date").reset_index()
        prefix = datadir / "futures" / f"{name}_USDT"
        for label, frame in (("1h-futures", trades), ("4h-futures", main),
                             ("1h-mark", marks), ("1h-funding_rate", funding)):
            exports.append((prefix.with_name(f"{prefix.name}-{label}.feather"), frame))
        print(f"{name}: {len(trades)} hourly trades and marks, {len(main)} strategy bars, {len(funding)} settlements")
    write_exports(exports)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=Path("target/gate-candle-turtle-sources"))
    parser.add_argument("--datadir", type=Path, default=Path("user_data/data/gate-candle-turtle"))
    parser.add_argument("--gate-metadata", type=Path, default=Path("target/gate-candle-turtle-metadata.json"))
    parser.add_argument("--download", action="store_true")
    args = parser.parse_args()
    try:
        import_history(args.source, args.datadir, args.gate_metadata, args.download)
    except (KeyError, OSError, TypeError, ValueError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
