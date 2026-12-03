"""检查 Gate 合约行情覆盖，运行 Freqtrade，再核算北京时间每日净收益。"""

import argparse
import json
import os
import subprocess
import sys
from datetime import UTC, datetime, timedelta, timezone
from importlib.metadata import version
from pathlib import Path

import pandas as pd

from run_validation import LIBRARY_NAMES, sha256


SHANGHAI = timezone(timedelta(hours=8))
STARTUP_CANDLES = 120
PAIR = "ETH/USDT:USDT"
ACTIVITY = "ETH_USDT_USDT"
MARKET_DATA = (
    (f"{ACTIVITY}-5m-futures.feather", timedelta(minutes=5), STARTUP_CANDLES),
    (f"{ACTIVITY}-1m-futures.feather", timedelta(minutes=1), 0),
    (f"{ACTIVITY}-1h-mark.feather", timedelta(hours=1), 0),
    (f"{ACTIVITY}-1h-funding_rate.feather", timedelta(hours=8), 0),
)


def parse_local_midnight(text):
    if len(text) != 8 or not text.isascii() or not text.isdigit():
        raise ValueError(f"Invalid date {text!r}. Expected YYYYMMDD.")
    return datetime.strptime(text, "%Y%m%d").replace(tzinfo=SHANGHAI).astimezone(UTC)


def audit_history(datadir, start, end):
    """核对原始文件的逐条时间戳，避免将 Freqtrade 补出的 K 线当成可成交数据。"""
    paths = []
    for filename, interval, warmup in MARKET_DATA:
        path = datadir / "futures" / filename
        first = start - interval * warmup
        dates = pd.to_datetime(pd.read_feather(path, columns=["date"])["date"], utc=True)
        actual = pd.DatetimeIndex(dates[(dates >= first) & (dates < end)])
        expected = pd.date_range(first, end, freq=interval, inclusive="left")
        if not actual.equals(expected):
            raise ValueError(f"{filename} has incomplete, duplicate or unordered records for the window")
        paths.append(path)
    return paths


def run(args):
    start = parse_local_midnight(args.start)
    end = parse_local_midnight(args.end)
    if not start < end <= datetime.now(UTC):
        raise ValueError("Provide a nonempty window of completed Asia/Shanghai days")
    if any(name.startswith("FREQTRADE__") for name in os.environ):
        raise ValueError("Pass validation settings in the config file instead of FREQTRADE__ overrides")

    config = args.config.resolve(strict=True)
    settings = json.loads(config.read_text(encoding="utf-8"))
    fee = args.fee if args.fee is not None else settings.get("fee")
    if not isinstance(fee, (int, float)) or not 0 < fee < 1:
        raise ValueError("Trading fee per side must be positive and less than 1")
    if (
        settings.get("strategy") != "RustEthPerpetual"
        or settings.get("dry_run") is not True
        or settings.get("trading_mode") != "futures"
        or settings.get("margin_mode") != "isolated"
        or settings.get("dataformat_ohlcv") != "feather"
        or settings.get("futures_funding_rate") is not None
        or settings["exchange"].get("name") != "gate"
        or settings["exchange"].get("pair_whitelist") != [PAIR]
    ):
        raise ValueError("Expected isolated ETH/USDT perpetual dry run and historical funding data")

    datadir = (args.datadir or config.parent / "data" / "gate").resolve()
    release = Path(__file__).resolve().parents[1] / "target" / "release"
    validator_name = "validate_daily.exe" if os.name == "nt" else "validate_daily"
    validator = Path(os.environ.get("RUST_QUANT_DAILY_VALIDATOR", release / validator_name)).resolve(strict=True)
    library = Path(os.environ.get("RUST_QUANT_LIB", release / LIBRARY_NAMES[sys.platform])).resolve(strict=True)
    env = dict(os.environ, RUST_QUANT_LIB=str(library), PYTHONUTF8="1")

    # 校验前后重算指纹，发现行情下载、策略文件或构建产物被并发修改时停止出结论。
    files = [Path(__file__).resolve(), config, library, validator, *audit_history(datadir, start, end)]
    files.extend(config.parent / "strategies" / name for name in ("RustEthPerpetual.py", "RustTrend.py"))
    parameters = config.parent / "strategies" / "RustEthPerpetual.json"
    if parameters.is_file():
        files.append(parameters)
    inputs = {str(path): sha256(path) for path in files}

    output = args.output or config.parent / "validation" / datetime.now(UTC).strftime("eth-%Y%m%dT%H%M%S%fZ")
    output = output.resolve()
    output.mkdir(parents=True, exist_ok=False)
    manifest = {
        "exchange": "gate", "pair": PAIR, "leverage": 200, "fee_each_side": fee,
        "window_asia_shanghai": [args.start, args.end],
        "packages": {name: version(name) for name in ("freqtrade", "ccxt", "pandas", "pyarrow")},
        "sha256": inputs,
    }
    (output / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")

    # Freqtrade 的结束时间包含最后一根细节 K 线。23:59 保留完整本地日的 1m 数据。
    timerange = f"{int(start.timestamp())}-{int((end - timedelta(minutes=1)).timestamp())}"
    command = [
        sys.executable, "-m", "freqtrade", "backtesting", "--config", str(config),
        "--userdir", str(config.parent), "--datadir", str(datadir),
        "--timerange", timerange, "--timeframe-detail", "1m", "--enable-protections", "--fee", str(fee),
        "--cache", "none", "--export", "trades", "--backtest-directory", str(output), "--no-color",
    ]
    log = output / "freqtrade.log"
    with log.open("wb") as stream:
        completed = subprocess.run(command, stdout=stream, stderr=subprocess.STDOUT, env=env)
    reports = list(output.glob("backtest-result-*.zip"))
    if completed.returncode or len(reports) != 1:
        raise ValueError(f"Expected one report from a successful Freqtrade run. See {log}.")
    if any(sha256(Path(path)) != digest for path, digest in inputs.items()):
        raise ValueError("Inputs changed during backtesting")

    summary = output / "summary.txt"
    result = subprocess.run(
        [str(validator), "--from", args.start, "--to", args.end, str(reports[0])],
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, encoding="utf-8", env=env,
    )
    summary.write_text(result.stdout, encoding="utf-8")
    print(result.stdout, end="")
    print(f"Saved to {summary}")
    return result.returncode


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--from", dest="start", required=True, help="Asia/Shanghai YYYYMMDD inclusive")
    parser.add_argument("--to", dest="end", required=True, help="Asia/Shanghai YYYYMMDD exclusive")
    parser.add_argument("--config", type=Path, default=Path("user_data/config.json"))
    parser.add_argument("--datadir", type=Path)
    parser.add_argument("--fee", type=float, help="Fee ratio per side for a cost sensitivity run")
    parser.add_argument("--output", type=Path)
    try:
        return run(parser.parse_args())
    except (OSError, ValueError, KeyError) as error:
        print(f"Validation could not complete: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
