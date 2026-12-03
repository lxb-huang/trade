"""运行独立的 Freqtrade 回测，并交由 Rust 判断两种成本场景是否合格。"""

import argparse
import hashlib
import json
import os
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from importlib.metadata import version
from pathlib import Path


# 每次调用 Freqtrade 都重新初始化钱包和交易保护。
# 币安 2023-03-24 现货停机造成小时缺失。首个半年分开评估，留出完整预热时段。
WINDOWS = (
    "20230101-20230324",
    "20230402-20230701",
    "20230701-20240101",
    "20240101-20240701",
    "20240701-20250101",
    "20250101-20250701",
    "20250701-20260101",
)
FEES = {"baseline": "0.001", "stress": "0.0025"}
# 与 Freqtrade 适配器的 startup_candle_count 保持同步。
STARTUP = 200
HOUR = timedelta(hours=1)
LIBRARY_NAMES = {
    "win32": "rust_quant.dll",
    "darwin": "librust_quant.dylib",
    "linux": "librust_quant.so",
}


def parse_window(label):
    if len(label) != 17 or label[8] != "-" or not (label[:8] + label[9:]).isdigit():
        raise ValueError(f"Invalid window {label!r}. Expected YYYYMMDD-YYYYMMDD.")
    start, end = (
        datetime.strptime(part, "%Y%m%d").replace(tzinfo=UTC) for part in label.split("-")
    )
    if end - start < timedelta(days=30) or end > datetime.now(UTC):
        raise ValueError(f"Window {label} must cover at least 30 completed UTC days.")
    return start, end


def sha256(path):
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def audit_candles(datadir, pairs, windows):
    """逐交易对验证窗口覆盖，避免汇总日期掩盖单个交易对的数据缺口。"""
    import pandas as pd

    inputs = []
    for pair in pairs:
        path = datadir / f"{pair.replace('/', '_')}-1h.feather"
        digest = sha256(path)
        timestamps = pd.to_datetime(pd.read_feather(path, columns=["date"])["date"], utc=True)
        for label, (start, end) in windows:
            warm_start = start - STARTUP * HOUR
            actual = pd.DatetimeIndex(timestamps[(timestamps >= warm_start) & (timestamps < end)])
            expected = pd.date_range(warm_start, end - HOUR, freq="h")
            if not actual.equals(expected):
                raise ValueError(f"{pair} {label} has missing, unordered or duplicate hourly data")
        inputs.append({"path": str(path), "sha256": digest})
    return inputs


def run_backtest(config, datadir, folder, scenario, start, end, env):
    folder.mkdir(parents=True)
    # Freqtrade 包含结束时间对应的 K 线。回退一小时，保持窗口右开。
    timerange = f"{int(start.timestamp())}-{int((end - HOUR).timestamp())}"
    command = [
        sys.executable, "-m", "freqtrade", "backtesting",
        "--config", str(config), "--userdir", str(config.parent),
        "--strategy", "RustTrend", "--datadir", str(datadir),
        "--timerange", timerange, "--fee", FEES[scenario], "--enable-protections",
        "--cache", "none", "--export", "trades", "--backtest-directory", str(folder),
        "--no-color",
    ]
    log = folder / "freqtrade.log"
    # 场景使用独立目录，避免同一秒生成的报表相互覆盖。
    with log.open("wb") as stream:
        completed = subprocess.run(command, stdout=stream, stderr=subprocess.STDOUT, env=env)
    if completed.returncode:
        raise ValueError(f"Freqtrade exited {completed.returncode}. See {log}.")
    reports = list(folder.glob("backtest-result-*.zip"))
    if len(reports) != 1:
        raise ValueError(f"Expected one Freqtrade ZIP in {folder}. See {log}.")
    return reports[0]


def validate(args):
    config = args.config.resolve(strict=True)
    settings = json.loads(config.read_text(encoding="utf-8"))
    if any(name.startswith("FREQTRADE__") for name in os.environ):
        raise ValueError("Pass validation settings in the config file instead of FREQTRADE__ overrides")
    if (
        settings.get("dry_run") is not True
        or settings.get("trading_mode") != "spot"
        or settings.get("timeframe") != "1h"
        or settings.get("dataformat_ohlcv") != "feather"
        or settings["exchange"].get("name") != "binance"
        or settings["exchange"].get("pair_whitelist") != ["BTC/USDT", "ETH/USDT"]
    ):
        raise ValueError("Expected the Binance BTC/USDT and ETH/USDT spot 1h dry-run configuration")
    windows = sorted((label, parse_window(label)) for label in (args.window or WINDOWS))
    if len(windows) < 3 or any(a[1][1] > b[1][0] for a, b in zip(windows, windows[1:])):
        raise ValueError("Provide at least three non-overlapping windows")
    datadir = (args.datadir or config.parent / "data" / "binance").resolve()
    release = Path(__file__).resolve().parents[1] / "target" / "release"
    validator_name = "validate.exe" if os.name == "nt" else "validate"
    validator = Path(os.environ.get("RUST_QUANT_VALIDATOR", release / validator_name)).resolve(strict=True)
    library = Path(os.environ.get("RUST_QUANT_LIB", release / LIBRARY_NAMES[sys.platform])).resolve(strict=True)
    env = dict(os.environ, RUST_QUANT_LIB=str(library), PYTHONUTF8="1")
    inputs = audit_candles(datadir, settings["exchange"]["pair_whitelist"], windows)
    strategy = config.parent / "strategies" / "RustTrend.py"
    files = [config, strategy, library, validator]
    parameters = strategy.with_suffix(".json")
    if parameters.is_file():
        files.append(parameters)
    inputs.extend({"path": str(path), "sha256": sha256(path)} for path in files)

    output = (args.output or config.parent / "validation" / datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ"))
    output = output.resolve()
    output.mkdir(parents=True, exist_ok=False)
    manifest = {
        "python": sys.version.split()[0],
        "packages": {name: version(name) for name in ("freqtrade", "ccxt", "pandas", "pyarrow")},
        "windows_utc": [label for label, _ in windows],
        "fee_each_side": FEES,
        "startup_candles": STARTUP,
        "inputs": inputs,
    }
    (output / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")

    command = [str(validator)]
    for label, (start, end) in windows:
        reports = []
        for scenario in FEES:
            print(f"{label} {scenario} fee={FEES[scenario]}", flush=True)
            reports.append(run_backtest(config, datadir, output / label / scenario, scenario, start, end, env))
        command.extend(["--window", label, *(str(report) for report in reports)])
    # 数据下载或重编译可能与批量任务并发。发生变更时整批报表失去可比性。
    for item in inputs:
        if sha256(Path(item["path"])) != item["sha256"]:
            raise ValueError(f"Input changed during validation: {item['path']}")

    result = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            encoding="utf-8", env=env)
    summary = output / "summary.txt"
    summary.write_text(result.stdout, encoding="utf-8")
    print(result.stdout, end="")
    print(f"Saved to {summary}")
    return result.returncode


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=Path("user_data/config.spot.json"))
    parser.add_argument("--datadir", type=Path, help="Directory containing Binance spot feather files")
    parser.add_argument("--output", type=Path, help="New directory for logs, report ZIPs and validation summary")
    parser.add_argument("--window", action="append", help="UTC YYYYMMDD-YYYYMMDD, end exclusive; repeat at least three times")
    args = parser.parse_args()
    try:
        return validate(args)
    except (OSError, ValueError, KeyError) as error:
        print(f"Validation could not complete: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
