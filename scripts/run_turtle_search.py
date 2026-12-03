"""在 Gate ETH 永续开发集遍历海龟参数，冻结冠军后执行样本外回测。"""

import argparse
import csv
import json
import math
import os
import shutil
import subprocess
import sys
import zipfile
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from importlib.metadata import version
from itertools import product
from pathlib import Path

if __package__:
    from .run_validation import LIBRARY_NAMES, sha256
else:
    from run_validation import LIBRARY_NAMES, sha256


ROOT = Path(__file__).resolve().parents[1]
GATE_LAUNCHER = ROOT / "scripts" / "turtle_gate_backtesting.py"
PAIR = "ETH/USDT:USDT"
BASE_STRATEGY = "RustTurtlePerpetual"
DEVELOPMENT = ("20251201", "20260801")
HOLDOUT = ("20260801", "20261201")
EARLIER_HOLDOUT = ("20250601", "20251001")
FEE = 0.00075
STRESS_FEE = 0.001
STARTUP = 160
CALENDAR_STARTUP = 360
CONTRACT_SIZE_ETH = 0.01
HOUR = timedelta(hours=1)
MAIN_BAR = 4 * HOUR
MARKET_DATA = (
    ("ETH_USDT_USDT-4h-futures.feather", MAIN_BAR),
    ("ETH_USDT_USDT-1h-futures.feather", HOUR),
    ("ETH_USDT_USDT-1h-mark.feather", HOUR),
    ("ETH_USDT_USDT-1h-funding_rate.feather", 8 * HOUR),
)


@dataclass(frozen=True)
class Candidate:
    entry: int
    exit: int
    margin_fraction: float
    leverage: int

    @property
    def name(self):
        return f"TurtleE{self.entry}X{self.exit}M{round(self.margin_fraction * 1000)}L{self.leverage}"


def candidate_grid(channels):
    return tuple(
        Candidate(entry, exit, margin, leverage)
        for (entry, exit), margin, leverage in product(
            channels, (0.10, 0.125, 0.15), (1, 2, 3, 5, 8, 10)
        )
    )


CANDIDATES = candidate_grid(((20, 10), (55, 20)))
# 每个 UTC 自然日含 6 根 4h K 线，所以传统 20/10 和 55/20 日窗口对应 120/60 与 330/120 根。
CALENDAR_CANDIDATES = CANDIDATES + candidate_grid(((120, 60), (330, 120)))


def utc_window(labels):
    return tuple(datetime.strptime(label, "%Y%m%d").replace(tzinfo=UTC) for label in labels)


def audit_history(datadir, windows=(DEVELOPMENT, HOLDOUT), startup=STARTUP):
    import pandas as pd

    periods = [utc_window(labels) for labels in windows]
    start = min(first for first, _ in periods)
    end = max(last for _, last in periods)
    paths = []
    for filename, interval in MARKET_DATA:
        path = datadir / "futures" / filename
        warmup = startup if interval == MAIN_BAR else 0
        first = start - interval * warmup
        dates = pd.to_datetime(pd.read_feather(path, columns=["date"])["date"], utc=True)
        actual = pd.DatetimeIndex(dates[dates.ge(first) & dates.lt(end)]).as_unit("ns")
        expected = pd.date_range(first, end, freq=interval, inclusive="left").as_unit("ns")
        if not actual.equals(expected):
            missing = expected.difference(actual)
            detail = f"first missing timestamp {missing[0]}" if len(missing) else "duplicates or order"
            raise ValueError(f"{filename} does not cover the requested UTC range: {detail}")
        paths.append(path)
    return paths


def write_variant_module(base, output, candidates, startup=STARTUP):
    output.mkdir()
    # 复制原策略后，在同一模块内声明子类。Freqtrade 会检查并归档定义该类的源文件。
    shutil.copyfile(base.with_name("RustTrend.py"), output / "RustTrend.py")
    source = base.read_text(encoding="utf-8").rstrip()
    for candidate in candidates:
        source += (
            f"\n\nclass {candidate.name}({BASE_STRATEGY}):\n"
            f"    channel_entry_period = {candidate.entry}\n"
            f"    channel_exit_period = {candidate.exit}\n"
            f"    margin_fraction = {candidate.margin_fraction!r}\n"
            f"    research_leverage = {candidate.leverage}\n"
        )
        if startup != STARTUP:
            source += f"    startup_candle_count = {startup}\n"
    path = output / "TurtleSearchVariants.py"
    path.write_text(source + "\n", encoding="utf-8")
    return path


def run_backtest(config, datadir, variants, output, candidates, labels, fee, env, gate_metadata=None):
    start, end = utc_window(labels)
    # Freqtrade 请求的末端包含 K 线时间。23:00 保留整日 1h 细节，且不会读取下一窗口。
    timerange = f"{int(start.timestamp())}-{int((end - HOUR).timestamp())}"
    selection = ["--strategy", candidates[0].name] if len(candidates) == 1 else [
        "--strategy-list", *(candidate.name for candidate in candidates)
    ]
    output.mkdir()
    command = [sys.executable, "-m", "freqtrade"]
    if gate_metadata is not None:
        command = [sys.executable, str(GATE_LAUNCHER), "--gate-metadata", str(gate_metadata)]
    command += [
        "backtesting",
        "--config", str(config), "--userdir", str(config.parent),
        "--strategy-path", str(variants.parent), "--datadir", str(datadir),
        "--timerange", timerange, "--timeframe-detail", "1h", "--fee", str(fee),
        "--enable-protections", "--cache", "none", "--export", "trades",
        "--backtest-directory", str(output), "--no-color", *selection,
    ]
    log = output / "freqtrade.log"
    with log.open("wb") as stream:
        completed = subprocess.run(command, stdout=stream, stderr=subprocess.STDOUT, env=env)
    reports = list(output.glob("backtest-result-*.zip"))
    if completed.returncode or len(reports) != 1:
        raise ValueError(f"Expected one report from a successful Freqtrade run. See {log}.")
    return reports[0]


def read_results(path):
    with zipfile.ZipFile(path) as archive:
        # Freqtrade 生成用同一文件名前缀命名的结果 JSON 和配置，ZIP 的外部名称可以变更。
        names = set(archive.namelist())
        matches = [
            f"{stem}.json" for name in names
            if (stem := name.removesuffix("_config.json")) != name and f"{stem}.json" in names
        ]
        if len(matches) != 1:
            raise ValueError(f"Expected one Freqtrade results JSON in {path}")
        with archive.open(matches[0]) as stream:
            return json.load(stream)["strategy"]


def is_close(left, right):
    return math.isclose(left, right, rel_tol=1e-8, abs_tol=1e-8)


def realized_margin(trade, candidate, wallet):
    stake, amount, rate, leverage = (
        trade["stake_amount"], trade["amount"], trade["open_rate"], trade["leverage"],
    )
    if (
        not all(math.isfinite(value) and value > 0 for value in (stake, amount, rate, leverage))
        or not is_close(stake, amount * rate / leverage)
        or not is_close(stake, trade["max_stake_amount"])
    ):
        raise ValueError(f"{candidate.name} reported margin does not match the filled notional")

    # 10% 边界向上取合约数量。其他候选向下，实际保证金始终落在 10%–15%。
    # 成交和回调使用交易所最小步长。核对报表时允许的误差最多是一整个 Gate ETH 合约。
    target = wallet * candidate.margin_fraction
    one_contract_margin = CONTRACT_SIZE_ETH * rate / leverage
    if candidate.margin_fraction == 0.10:
        lower, upper = target, target + one_contract_margin
    else:
        lower, upper = target - one_contract_margin, target
    lower, upper = max(wallet * 0.10, lower), min(wallet * 0.15, upper)
    if not lower - 1e-6 <= stake <= upper + 1e-6:
        raise ValueError(
            f"{candidate.name} margin {stake:.8f} USDT is outside [{lower:.8f}, {upper:.8f}]"
        )
    return stake


def summarize(stats, candidate, labels, fee, wallet):
    start, end = utc_window(labels)
    start_ms, end_ms = int(start.timestamp() * 1000), int(end.timestamp() * 1000)
    # 报告保存 4h 主周期的实际开盘时间，当前窗口的最后一根 4h K 线从 20:00 开始。
    last_main_ms = int((end - MAIN_BAR).timestamp() * 1000)
    if (
        stats["strategy_name"] != candidate.name
        or stats["backtest_start_ts"] != start_ms
        or stats["backtest_end_ts"] != last_main_ms
        or stats["pairlist"] != [PAIR]
        or stats["timeframe"] != "4h"
        or stats["timeframe_detail"] != "1h"
        or stats["trading_mode"] != "futures"
        or stats["margin_mode"] != "isolated"
        or stats["stake_currency"] != "USDT"
        or not is_close(stats["starting_balance"], wallet)
    ):
        raise ValueError(f"{candidate.name} has unexpected Freqtrade settings or data coverage")

    trades = stats["trades"]
    if len(trades) != stats["total_trades"]:
        raise ValueError(f"{candidate.name} trade count disagrees with the report")
    margin = wallet * candidate.margin_fraction
    stakes = []
    for trade in trades:
        if (
            trade["pair"] != PAIR
            or trade["is_open"]
            or not start_ms <= trade["open_timestamp"] <= trade["close_timestamp"] < end_ms
            or not is_close(trade["leverage"], candidate.leverage)
            or not is_close(trade["fee_open"], fee)
            or not is_close(trade["fee_close"], fee)
        ):
            raise ValueError(f"{candidate.name} trade has unexpected window, leverage or fee")
        if trade["exit_reason"] in {"turtle_unprotected", "turtle_margin_mismatch"}:
            raise ValueError(f"{candidate.name} did not maintain its entry margin or 2N protection")
        stakes.append(realized_margin(trade, candidate, wallet))

    # Freqtrade 窗口结束时在末根主周期 K 线的开盘价强制平掉仍持有的仓位。
    # 含费及资费的期末余额与逐笔 P&L 相互校验，净收益率保留原始精度供排名。
    final = stats["final_balance"]
    net = final - wallet
    ratio = net / wallet
    if (
        not is_close(net, math.fsum(trade["profit_abs"] for trade in trades))
        or not is_close(net, stats["profit_total_abs"])
        or not is_close(ratio, stats["profit_total"])
    ):
        raise ValueError(f"{candidate.name} net P&L does not reconcile with Freqtrade's final balance")

    wallet_dd = stats.get("wallet_stats", {}).get("max_relative_drawdown")
    closed_dd = stats["max_relative_drawdown"]
    drawdowns = [value for value in (wallet_dd, closed_dd) if value is not None]
    if any(not math.isfinite(value) or value < 0 for value in drawdowns):
        raise ValueError(f"{candidate.name} has invalid drawdown metrics")
    months = [
        {"month": datetime.fromtimestamp(row["date_ts"] / 1000, UTC).strftime("%Y-%m"),
         "trades": row["trades"], "net_usdt": row["profit_abs"]}
        for row in stats.get("periodic_breakdown", {}).get("month", [])
    ]
    return {
        "name": candidate.name,
        **asdict(candidate),
        "margin_target_usdt": margin,
        "realized_margin_min_usdt": min(stakes, default=None),
        "realized_margin_max_usdt": max(stakes, default=None),
        "window_utc": list(labels),
        "fee_each_side": fee,
        "starting_balance_usdt": wallet,
        "final_balance_usdt": final,
        "net_usdt": net,
        "net_return_pct": ratio * 100,
        "trades": len(trades),
        "long_trades": sum(not trade["is_short"] for trade in trades),
        "short_trades": sum(trade["is_short"] for trade in trades),
        "forced_exits": sum(trade["exit_reason"] == "force_exit" for trade in trades),
        "liquidations": sum(trade["exit_reason"] == "liquidation" for trade in trades),
        "win_rate_pct": stats["winrate"] * 100,
        "profit_factor": stats["profit_factor"],
        "relative_drawdown_pct": max(drawdowns) * 100,
        "closed_drawdown_pct": closed_dd * 100,
        "sampled_wallet_drawdown_pct": wallet_dd * 100 if wallet_dd is not None else None,
        "funding_fees_usdt": math.fsum(trade["funding_fees"] or 0.0 for trade in trades),
        "monthly_closed_pnl": months,
    }


def evaluate(path, candidates, labels, fee, wallet):
    stats = read_results(path)
    if set(stats) != {candidate.name for candidate in candidates}:
        raise ValueError(f"Unexpected strategy set in {path}")
    return [summarize(stats[candidate.name], candidate, labels, fee, wallet) for candidate in candidates]


def write_json(path, data):
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False, allow_nan=False) + "\n", encoding="utf-8")


def write_ranking(path, ranking):
    omitted = {"window_utc", "monthly_closed_pnl"}
    with path.open("w", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(
            stream, ["rank", *(key for key in ranking[0] if key not in omitted)], extrasaction="ignore"
        )
        writer.writeheader()
        for rank, row in enumerate(ranking, 1):
            writer.writerow({"rank": rank, **row})


def run(args):
    config = args.config.resolve(strict=True)
    calendar = args.calendar_channels
    candidates = CALENDAR_CANDIDATES if calendar else CANDIDATES
    startup = CALENDAR_STARTUP if calendar else STARTUP
    holdout_windows = [("holdout", HOLDOUT)]
    if calendar:
        holdout_windows.append(("earlier_holdout", EARLIER_HOLDOUT))
    default_data = ROOT / "user_data" / "data" / ("gate-turtle-calendar" if calendar else "gate-turtle")
    datadir = (args.datadir or default_data).resolve(strict=True)
    settings = json.loads(config.read_text(encoding="utf-8"))
    wallet = settings["dry_run_wallet"]
    if (
        settings.get("strategy") != BASE_STRATEGY
        or settings.get("dry_run") is not True
        or settings.get("trading_mode") != "futures"
        or settings.get("margin_mode") != "isolated"
        or settings.get("timeframe") != "4h"
        or settings.get("dataformat_ohlcv") != "feather"
        or settings.get("futures_funding_rate") is not None
        or settings.get("max_open_trades") != 1
        or settings.get("position_stacking", False)
        or settings["exchange"].get("name") != "gate"
        or settings["exchange"].get("pair_whitelist") != [PAIR]
        or settings.get("stake_currency") != "USDT"
        or isinstance(wallet, bool)
        or wallet != 1000
        or any(name.startswith("FREQTRADE__") for name in os.environ)
    ):
        raise ValueError("Expected the unchanged isolated Gate ETH/USDT backtest config and real funding")
    if utc_window(HOLDOUT)[1] > datetime.now(UTC):
        raise ValueError("The complete holdout window must be available")

    default_library = ROOT / "target" / "release" / LIBRARY_NAMES[sys.platform]
    library = Path(os.environ.get("RUST_QUANT_LIB", default_library)).resolve(strict=True)
    env = dict(os.environ, RUST_QUANT_LIB=str(library), PYTHONUTF8="1")
    strategy = config.parent / "strategies" / f"{BASE_STRATEGY}.py"
    inputs = [
        Path(__file__).resolve(), config, strategy, strategy.with_name("RustTrend.py"),
        library, *audit_history(datadir, [DEVELOPMENT, *(labels for _, labels in holdout_windows)], startup),
    ]
    gate_metadata = args.gate_metadata.resolve(strict=True) if args.gate_metadata else None
    if gate_metadata is not None:
        inputs.extend([GATE_LAUNCHER, gate_metadata])
    checksums = {str(path): sha256(path) for path in inputs}

    output = (args.output or ROOT / "target" / "turtle-search" /
              datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")).resolve()
    output.mkdir(parents=True)
    variants = write_variant_module(strategy, output / "strategies", candidates, startup)
    checksums[str(variants)] = sha256(variants)
    checksums[str(variants.with_name("RustTrend.py"))] = sha256(variants.with_name("RustTrend.py"))
    write_json(output / "manifest.json", {
        "exchange": "gate", "pair": PAIR, "trading_mode": "isolated perpetual",
        "timeframe": "4h", "detail": "1h", "funding": "historical", "startup_candles": startup,
        "gate_metadata": str(gate_metadata) if gate_metadata else None,
        "development_utc": DEVELOPMENT, "out_of_sample_utc": HOLDOUT,
        "fee_each_side": FEE, "holdout_stress_fee_each_side": STRESS_FEE if args.stress else None,
        "earlier_comparison_utc": EARLIER_HOLDOUT if calendar else None,
        "candidate_count": len(candidates),
        "packages": {name: version(name) for name in ("freqtrade", "ccxt", "pandas", "pyarrow")},
        "inputs_sha256": checksums,
    })

    print(f"开发集 {DEVELOPMENT[0]} 至 {DEVELOPMENT[1]} UTC，评估 {len(candidates)} 组参数", flush=True)
    report = run_backtest(
        config, datadir, variants, output / "development", candidates, DEVELOPMENT, FEE, env, gate_metadata,
    )
    ranking = sorted(evaluate(report, candidates, DEVELOPMENT, FEE, wallet),
                     key=lambda run: run["net_return_pct"], reverse=True)
    write_ranking(output / "development.csv", ranking)
    # Python 的排序稳定。收益相同就保持预先定义的网格顺序，且只根据开发集选冠军。
    winner = next(candidate for candidate in candidates if candidate.name == ranking[0]["name"])
    write_json(output / "frozen_candidate.json", ranking[0])
    print(f"已冻结 {winner.name}，开发集净收益率 {ranking[0]['net_return_pct']:+.2f}%", flush=True)

    holdout = {}
    for name, labels in holdout_windows:
        scenarios = [(name, FEE)]
        if args.stress:
            scenarios.append((f"{name}_stress", STRESS_FEE))
        for scenario, fee in scenarios:
            print(f"{scenario} {labels[0]} 至 {labels[1]} UTC，单边费率 {fee:.3%}", flush=True)
            report = run_backtest(
                config, datadir, variants, output / scenario, (winner,), labels, fee, env, gate_metadata,
            )
            holdout[scenario] = evaluate(report, (winner,), labels, fee, wallet)[0]
    if any(sha256(Path(path)) != digest for path, digest in checksums.items()):
        raise ValueError("Inputs changed during the search")

    write_json(output / "summary.json", {"development_winner": ranking[0], **holdout})
    lines = [f"开发集冠军: {winner.name}"]
    for name, row in {"development": ranking[0], **holdout}.items():
        low, high = row["realized_margin_min_usdt"], row["realized_margin_max_usdt"]
        sizing = f"{low:.4f}–{high:.4f} USDT" if low is not None else "无成交"
        lines.append(
            f"{name} | 净收益 {row['net_usdt']:+.2f} USDT ({row['net_return_pct']:+.2f}%) "
            f"| {row['trades']} 笔 | PF {row['profit_factor']:.2f} "
            f"| 回撤 {row['relative_drawdown_pct']:.2f}% | 期末 {row['final_balance_usdt']:.2f} USDT "
            f"| 实际保证金 {sizing}"
        )
    summary = "\n".join(lines) + "\n"
    (output / "summary.txt").write_text(summary, encoding="utf-8")
    print(summary, end="")
    print(f"结果目录 {output}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=ROOT / "user_data" / "config.turtle.json")
    parser.add_argument("--datadir", type=Path, help="Gate 历史行情目录")
    parser.add_argument("--output", type=Path, help="新建的回测报表目录")
    parser.add_argument("--gate-metadata", type=Path, help="可选的 Gate 官方合约和风险档位快照")
    parser.add_argument(
        "--calendar-channels", action="store_true",
        help="加入 120/60 和 330/120 根通道，并在冻结后加测较早的独立日期窗口",
    )
    parser.add_argument("--stress", action=argparse.BooleanOptionalAction, default=True, help="用高费率复核冠军")
    try:
        run(parser.parse_args())
    except (OSError, ValueError, KeyError, zipfile.BadZipFile) as error:
        print(f"搜索未完成。{error}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
