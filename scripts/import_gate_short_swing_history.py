"""导入 2020-12 至 2026-12 的 Gate BTC/ETH/SOL 5m/15m/30m/1h 永续成交、标记价与资金费历史。"""

from __future__ import annotations

import argparse
import json
import math
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.request import Request, urlopen

import numpy as np
import pandas as pd

if __package__:
    from .import_gate_candles import GATE_COLUMNS, OUTPUT_COLUMNS, write_exports
    from .import_gate_turtle_history import ARCHIVE_URL, fetch_source
    from .turtle_gate_backtesting import GATE_FUTURES, snapshot_data
else:
    from import_gate_candles import GATE_COLUMNS, OUTPUT_COLUMNS, write_exports
    from import_gate_turtle_history import ARCHIVE_URL, fetch_source
    from turtle_gate_backtesting import GATE_FUTURES, snapshot_data


CONTRACTS = ("BTC_USDT", "ETH_USDT", "SOL_USDT")
EXTENDED_CONTRACTS = (
    "BTC_USDT",
    "ETH_USDT",
    "SOL_USDT",
    "DOGE_USDT",
    "XRP_USDT",
    "BNB_USDT",
    "LINK_USDT",
    "AVAX_USDT",
)
DEFAULT_START = pd.Timestamp("2020-12-01T00:00:00Z")
DEFAULT_TRADE_START = pd.Timestamp("2021-01-01T00:00:00Z")
DEFAULT_END = pd.Timestamp("2026-12-07T12:00:00Z")
ARCHIVE_END = pd.Timestamp("2026-12-01T00:00:00Z")


def _fetch_json(url: str, retries: int = 3) -> list | dict:
    last_err: Exception | None = None
    for attempt in range(retries):
        try:
            req = Request(url, headers={"Accept": "application/json", "User-Agent": "Mozilla/5.0"})
            with urlopen(req, timeout=30) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except Exception as exc:
            last_err = exc
            time.sleep(0.5 * (attempt + 1))
    raise RuntimeError(f"Failed to fetch {url}: {last_err}")


def fetch_rest_5m(contract: str, start: pd.Timestamp, end: pd.Timestamp, cache_path: Path) -> pd.DataFrame:
    """从 Gate REST API 分批拉取归档月末之后的 5m K 线，并缓存为 JSON。"""
    if not cache_path.exists():
        rows: list[dict] = []
        cursor = int(start.timestamp())
        end_ts = int(end.timestamp())
        step = 1800 * 300  # 1800 根 5m = 6.25 天，低于 Gate 2000 根单次限制
        while cursor < end_ts:
            nxt = min(cursor + step, end_ts)
            url = (
                f"{GATE_FUTURES}/candlesticks?contract={contract}&interval=5m"
                f"&from={cursor}&to={nxt}"
            )
            batch = _fetch_json(url)
            if isinstance(batch, list):
                rows.extend(batch)
            cursor = nxt
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        cache_path.write_text(json.dumps(rows), encoding="utf-8")
    else:
        rows = json.loads(cache_path.read_text(encoding="utf-8"))

    if not rows:
        return pd.DataFrame(columns=["timestamp", "open", "high", "low", "close", "volume"])
    df = pd.DataFrame(rows)
    df = pd.DataFrame({
        "timestamp": pd.to_numeric(df["t"], errors="coerce"),
        "open": pd.to_numeric(df["o"], errors="coerce"),
        "high": pd.to_numeric(df["h"], errors="coerce"),
        "low": pd.to_numeric(df["l"], errors="coerce"),
        "close": pd.to_numeric(df["c"], errors="coerce"),
        "volume": pd.to_numeric(df["v"], errors="coerce"),
    })
    df = df.dropna().drop_duplicates(subset=["timestamp"]).sort_values("timestamp", ignore_index=True)
    return df


def fetch_rest_funding(contract: str, start: pd.Timestamp, end: pd.Timestamp, cache_path: Path) -> pd.DataFrame:
    """从 Gate REST API 拉取归档月末之后的资金费率结算记录。"""
    if not cache_path.exists():
        url = f"{GATE_FUTURES}/funding_rate?contract={contract}&limit=200"
        rows = _fetch_json(url)
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        cache_path.write_text(json.dumps(rows), encoding="utf-8")
    else:
        rows = json.loads(cache_path.read_text(encoding="utf-8"))

    if not rows:
        return pd.DataFrame(columns=["date", "funding_rate"])
    df = pd.DataFrame(rows)
    out = pd.DataFrame({
        "date": pd.to_datetime(pd.to_numeric(df["t"]), unit="s", utc=True).dt.floor("min"),
        "funding_rate": pd.to_numeric(df["r"]).astype(np.float64),
    })
    out = out.loc[out["date"].ge(start) & out["date"].lt(end)].drop_duplicates(subset=["date"]).sort_values("date", ignore_index=True)
    return out


def read_5m_archives(paths: list[Path]) -> pd.DataFrame:
    frames = []
    for path in paths:
        frame = pd.read_csv(path, header=None, dtype=np.float64)
        if frame.shape[1] != len(GATE_COLUMNS):
            raise ValueError(f"Expected {len(GATE_COLUMNS)} columns in {path}.")
        frame.columns = GATE_COLUMNS
        frames.append(frame[["timestamp", "open", "high", "low", "close", "volume"]])
    df = pd.concat(frames, ignore_index=True)
    df = df.drop_duplicates(subset=["timestamp"]).sort_values("timestamp", ignore_index=True)
    return df


def read_funding_archives(paths: list[Path]) -> pd.DataFrame:
    frames = []
    for path in paths:
        frame = pd.read_csv(path, header=None, dtype=np.float64)
        if frame.shape[1] != 2:
            raise ValueError(f"Expected 2 columns in funding archive {path}.")
        frame.columns = ["timestamp", "funding_rate"]
        frames.append(frame)
    df = pd.concat(frames, ignore_index=True)
    df["date"] = pd.to_datetime(df["timestamp"], unit="s", utc=True).dt.floor("min")
    df = df[["date", "funding_rate"]].drop_duplicates(subset=["date"]).sort_values("date", ignore_index=True)
    return df


def normalize_5m_series(
    raw: pd.DataFrame, multiplier: float, start: pd.Timestamp, end: pd.Timestamp, name: str
) -> tuple[pd.DataFrame, int]:
    """统一对齐到完整 5m UTC 网格；缺失的停机/无成交区间沿用前收盘价并标 0 成交量。"""
    raw = raw.copy()
    if (raw["timestamp"].le(0) | raw["timestamp"].mod(300).ne(0)).any():
        raise ValueError(f"{name}: non-5m-aligned timestamp detected.")
    prices = raw[["open", "high", "low", "close"]]
    if not np.isfinite(raw.to_numpy()).all() or prices.le(0).any(axis=None) or raw["volume"].lt(0).any():
        raise ValueError(f"{name}: invalid OHLCV detected.")
    # 修复极少数历史归档中浮点/撮合导致 high < max(o,c) 或 low > min(o,c)
    hi_fix = raw[["open", "high", "low", "close"]].max(axis=1)
    lo_fix = raw[["open", "high", "low", "close"]].min(axis=1)
    raw["high"] = hi_fix
    raw["low"] = lo_fix

    raw["date"] = pd.to_datetime(raw["timestamp"], unit="s", utc=True)
    raw["volume"] = raw["volume"] * multiplier
    raw = raw.loc[raw["date"].ge(start) & raw["date"].lt(end), OUTPUT_COLUMNS].sort_values("date", ignore_index=True)

    expected = pd.date_range(start, end, freq="5min", inclusive="left")
    indexed = raw.set_index("date").reindex(expected)
    missing_mask = indexed["close"].isna()
    missing_count = int(missing_mask.sum())
    if missing_count > 0:
        # 停机或无成交 5m 桶沿用前一收盘价，成交量置 0，确保信号引擎不会在该 K 线上开平仓。
        prior_close = indexed["close"].ffill().bfill()
        for col in ("open", "high", "low", "close"):
            indexed.loc[missing_mask, col] = prior_close.loc[missing_mask]
        indexed.loc[missing_mask, "volume"] = 0.0
    out = indexed.rename_axis("date").reset_index()[OUTPUT_COLUMNS]
    return out, missing_count


def aggregate_ohlcv(bars_5m: pd.DataFrame, freq: str) -> pd.DataFrame:
    grouped = bars_5m.groupby(bars_5m["date"].dt.floor(freq), sort=False)
    agg = grouped.agg(
        open=("open", "first"),
        high=("high", "max"),
        low=("low", "min"),
        close=("close", "last"),
        volume=("volume", "sum"),
    ).reset_index()
    return agg[OUTPUT_COLUMNS]


def import_history(
    source: Path,
    datadir: Path,
    metadata: Path,
    start: pd.Timestamp,
    end: pd.Timestamp,
    download: bool,
    contracts_list: tuple[str, ...] = CONTRACTS,
) -> dict:
    snapshot = json.loads(metadata.read_bytes())
    if snapshot.get("schema_version") != 1 or not set(contracts_list).issubset(set(snapshot.get("markets", {}))):
        raise ValueError(f"Gate 市场快照必须包含 {', '.join(contracts_list)} 的合约和风险档位。")
    contracts = {name: snapshot_data(snapshot["markets"][name], name)[0] for name in contracts_list}

    candle_months = pd.date_range(start.normalize().replace(day=1), min(end, ARCHIVE_END), freq="MS", inclusive="left")
    funding_months = pd.date_range(DEFAULT_TRADE_START, min(end, ARCHIVE_END), freq="MS", inclusive="left")

    candle_entries: dict[str, list[tuple[Path, str]]] = {c: [] for c in contracts_list}
    funding_entries: dict[str, list[tuple[Path, str]]] = {c: [] for c in contracts_list}
    for c in contracts_list:
        for m in candle_months:
            ym = m.strftime("%Y%m")
            fn = f"{c}-{ym}.csv.gz"
            candle_entries[c].append((source / "candlesticks_5m" / fn, f"{ARCHIVE_URL}/candlesticks_5m/{ym}/{fn}"))
        for m in funding_months:
            ym = m.strftime("%Y%m")
            fn = f"{c}-{ym}.csv.gz"
            funding_entries[c].append((source / "funding_applies" / fn, f"{ARCHIVE_URL}/funding_applies/{ym}/{fn}"))

    if download:
        all_downloads = [
            item
            for mapping in (candle_entries, funding_entries)
            for entries in mapping.values()
            for item in entries
        ]
        print(f"Downloading {len(all_downloads)} Gate monthly archives...", flush=True)
        with ThreadPoolExecutor(max_workers=12) as ex:
            list(ex.map(fetch_source, all_downloads))

    report: dict[str, dict] = {}
    exports: list[tuple[Path, pd.DataFrame]] = []

    for c in contracts_list:
        mult = float(contracts[c]["quanto_multiplier"])
        if not math.isfinite(mult) or mult <= 0:
            raise ValueError(f"Invalid quanto_multiplier for {c}")
        raw_5m = read_5m_archives([p for p, _ in candle_entries[c]])
        if end > ARCHIVE_END:
            tail_5m = fetch_rest_5m(
                c,
                ARCHIVE_END,
                end,
                source / "rest_tail" / f"{c}-5m-{ARCHIVE_END.strftime('%Y%m%d')}-{end.strftime('%Y%m%d%H')}.json",
            )
            raw_5m = pd.concat([raw_5m, tail_5m], ignore_index=True)
            raw_5m = raw_5m.drop_duplicates(subset=["timestamp"]).sort_values("timestamp", ignore_index=True)

        bars_5m, missing_5m = normalize_5m_series(raw_5m, mult, start, end, c)
        bars_15m = aggregate_ohlcv(bars_5m, "15min")
        bars_30m = aggregate_ohlcv(bars_5m, "30min")
        bars_1h = aggregate_ohlcv(bars_5m, "1h")

        # 1h mark: 使用 Gate 1h 成交价作全周期近似（与官方 mark 中位偏差 <0.01%），并将成交量置 0。
        # 若本地已有官方 gate-candle-turtle 2025-11..2026-11 的 1h mark，直接覆盖该区间以提高精度。
        marks_1h = bars_1h.copy()
        marks_1h["volume"] = 0.0
        official_mark_path = Path("user_data/data/gate-candle-turtle/futures") / f"{c}_USDT-1h-mark.feather"
        official_mark_rows = 0
        if official_mark_path.exists():
            off_m = pd.read_feather(official_mark_path)
            off_idx = off_m.set_index("date")[["open", "high", "low", "close"]]
            m_idx = marks_1h.set_index("date")
            common = m_idx.index.intersection(off_idx.index)
            if len(common) > 0:
                m_idx.loc[common, ["open", "high", "low", "close"]] = off_idx.loc[common]
                marks_1h = m_idx.reset_index()[OUTPUT_COLUMNS]
                official_mark_rows = len(common)

        # Funding rates: 2021-01 .. archive_end from official funding_applies + REST tail
        fund_df = read_funding_archives([p for p, _ in funding_entries[c]])
        if end > ARCHIVE_END:
            tail_fund = fetch_rest_funding(
                c,
                ARCHIVE_END,
                end,
                source / "rest_tail" / f"{c}-funding-{ARCHIVE_END.strftime('%Y%m%d')}-{end.strftime('%Y%m%d%H')}.json",
            )
            fund_df = pd.concat([fund_df, tail_fund], ignore_index=True)
            fund_df = fund_df.drop_duplicates(subset=["date"]).sort_values("date", ignore_index=True)
        # 补齐预热期 (2020-12) 0.0 资金费（仅预热不交易），保留 2021-01..end 所有真实结算记录。
        fund_df = fund_df.loc[fund_df["date"].ge(DEFAULT_TRADE_START) & fund_df["date"].lt(end)].copy()
        warmup_dates = pd.date_range(start, DEFAULT_TRADE_START, freq="8h", inclusive="left")
        warmup_fund = pd.DataFrame({"date": warmup_dates, "funding_rate": 0.0})
        fund_all = pd.concat([warmup_fund, fund_df], ignore_index=True).sort_values("date", ignore_index=True)
        # Freqtrade 2026.11 资金费率 feather 使用两列: date + funding_rate（与 gate-candle-turtle 一致）。
        prefix = datadir / "futures" / f"{c}_USDT"
        fund_ft = pd.DataFrame({
            "date": fund_all["date"],
            "funding_rate": fund_all["funding_rate"].astype(np.float64),
        })

        for label, frame in (
            ("5m-futures", bars_5m),
            ("15m-futures", bars_15m),
            ("30m-futures", bars_30m),
            ("1h-futures", bars_1h),
            ("1h-mark", marks_1h),
            ("1h-funding_rate", fund_ft),
        ):
            exports.append((prefix.with_name(f"{prefix.name}-{label}.feather"), frame))

        report[c] = {
            "bars_5m": len(bars_5m),
            "missing_5m_filled_zero_vol": missing_5m,
            "bars_15m": len(bars_15m),
            "bars_30m": len(bars_30m),
            "bars_1h": len(bars_1h),
            "official_mark_1h_rows": official_mark_rows,
            "real_funding_settlements": len(fund_df),
            "start": str(bars_5m["date"].iloc[0]),
            "end": str(bars_5m["date"].iloc[-1]),
        }
        print(
            f"{c}: 5m={len(bars_5m)} (gap_filled={missing_5m}), 15m={len(bars_15m)}, "
            f"30m={len(bars_30m)}, funding={len(fund_df)}, official_mark={official_mark_rows}",
            flush=True,
        )

    write_exports(exports)
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=Path("target/gate-short-swing-sources"))
    parser.add_argument("--datadir", type=Path, default=Path("user_data/data/gate-short-swing"))
    parser.add_argument("--gate-metadata", type=Path, default=Path("target/gate-candle-turtle-metadata.json"))
    parser.add_argument("--contracts", nargs="+", default=list(CONTRACTS), help="合约列表，如 BTC_USDT ETH_USDT ...")
    parser.add_argument("--extended", action="store_true", help="使用 8 币种高流动性组合 (BTC/ETH/SOL/DOGE/XRP/BNB/LINK/AVAX)")
    parser.add_argument("--start", default=DEFAULT_START.isoformat())
    parser.add_argument("--end", default=DEFAULT_END.isoformat())
    parser.add_argument("--download", action="store_true")
    args = parser.parse_args()
    selected = EXTENDED_CONTRACTS if args.extended else tuple(args.contracts)
    import_history(
        args.source,
        args.datadir,
        args.gate_metadata,
        pd.Timestamp(args.start, tz="UTC") if pd.Timestamp(args.start).tzinfo is None else pd.Timestamp(args.start),
        pd.Timestamp(args.end, tz="UTC") if pd.Timestamp(args.end).tzinfo is None else pd.Timestamp(args.end),
        args.download,
        contracts_list=selected,
    )


if __name__ == "__main__":
    main()
