"""在 Gate 多币种永续市场运行 RustTurtlePortfolioP5（P5 策略）的原生 Freqtrade 完整回测与审计。"""

import argparse
import json
import math
import os
import subprocess
import sys
import zipfile
from collections import Counter, defaultdict
from datetime import UTC, datetime
from importlib.metadata import version
from pathlib import Path

if __package__:
    from .run_candle_turtle_portfolio import (
        DEVELOPMENT,
        FEE,
        HOLDOUT,
        HOUR,
        HOUR_MS,
        LAUNCHER,
        PAIRS,
        PARENT_MS,
        STARTUP,
        STRESS_FEE,
        audit_fills,
        audit_history,
        forced_exit_sensitivity,
        market_evidence,
        profit_factor,
    )
    from .run_turtle_search import is_close, read_results, utc_window, write_json
    from .run_validation import LIBRARY_NAMES, sha256
else:
    from run_candle_turtle_portfolio import (
        DEVELOPMENT,
        FEE,
        HOLDOUT,
        HOUR,
        HOUR_MS,
        LAUNCHER,
        PAIRS,
        PARENT_MS,
        STARTUP,
        STRESS_FEE,
        audit_fills,
        audit_history,
        forced_exit_sensitivity,
        market_evidence,
        profit_factor,
    )
    from run_turtle_search import is_close, read_results, utc_window, write_json
    from run_validation import LIBRARY_NAMES, sha256


ROOT = Path(__file__).resolve().parents[1]
STRATEGY_NAME = "RustTurtlePortfolioP5"
FULL_2026 = ("20260101", "20261201")
SCENARIOS = (
    ("development", DEVELOPMENT, FEE),
    ("holdout", HOLDOUT, FEE),
    ("full_2026", FULL_2026, FEE),
    ("full_2026_stress", FULL_2026, STRESS_FEE),
)


def audit_p5_concurrency(trades, cap):
    starts = defaultdict(list)
    ends = defaultdict(list)
    for trade in trades:
        opened, closed = trade["open_timestamp"], trade["close_timestamp"]
        starts[opened].append((trade["pair"], closed))
        if closed > opened:
            ends[closed].append(trade["pair"])
    active = set()
    additions = Counter()
    exposure_ms = Counter()
    peak = 0
    prior = None
    order = {pair: index for index, pair in enumerate(PAIRS)}
    for now in sorted(set(starts) | set(ends)):
        previous_count = len(active)
        if prior is not None:
            for level in range(2, previous_count + 1):
                exposure_ms[level] += now - prior
        prior = now
        for pair in ends[now]:
            active.remove(pair)
        peak_at_time = len(active)
        for pair, closed in sorted(starts[now], key=lambda item: order[item[0]]):
            if pair in active or len(active) >= cap:
                raise ValueError("Overlapping same-pair trades or configured portfolio cap breached")
            active.add(pair)
            occupied = len(active)
            peak_at_time = max(peak_at_time, occupied)
            additions[occupied] += 1
            if closed == now:
                active.remove(pair)
        peak = max(peak, peak_at_time)
    return {
        "peak_positions": peak,
        "second_entries": additions[2],
        "third_entries": additions[3],
        "hours_at_least_two": exposure_ms[2] / 3_600_000,
        "hours_at_least_three": exposure_ms[3] / 3_600_000,
    }


def verify_entry_anchor(trade):
    side = "short" if trade["is_short"] else "long"
    anchor = trade["enter_tag"]
    if not isinstance(anchor, str):
        raise ValueError("Position is missing its prior 4h candle entry anchor")
    tag, timestamp, atr = anchor.split(":")
    if (
        tag != f"turtle_{side}"
        or int(timestamp) * 1000 + PARENT_MS != trade["open_timestamp"]
        or trade["open_timestamp"] % PARENT_MS != 0
        or not math.isfinite(float(atr))
        or float(atr) <= 0
    ):
        raise ValueError(f"Invalid Turtle P5 entry anchor: {anchor}")


def run_backtest(config, datadir, output, labels, fee, env, metadata):
    start, end = utc_window(labels)
    timerange = f"{int(start.timestamp())}-{int((end - HOUR).timestamp())}"
    command = [sys.executable, "-m", "freqtrade"]
    if metadata is not None:
        command = [sys.executable, str(LAUNCHER), "--gate-metadata", str(metadata)]
    command += [
        "backtesting",
        "--config", str(config),
        "--userdir", str(config.parent),
        "--datadir", str(datadir),
        "--timerange", timerange,
        "--timeframe-detail", "1h",
        "--fee", str(fee),
        "--enable-protections",
        "--cache", "none",
        "--export", "trades",
        "--backtest-directory", str(output),
        "--no-color",
        "--strategy", STRATEGY_NAME,
    ]
    output.mkdir(parents=True)
    log = output / "freqtrade.log"
    with log.open("wb") as stream:
        finished = subprocess.run(command, stdout=stream, stderr=subprocess.STDOUT, env=env)
    log_text = log.read_text(encoding="utf-8", errors="replace")
    reports = list(output.glob("backtest-result-*.zip"))
    if finished.returncode or len(reports) != 1:
        raise ValueError(f"Expected one report from a successful Freqtrade run. See {log}.")
    errors = [line for line in log_text.splitlines() if " - ERROR - " in line or "Traceback" in line]
    if errors:
        raise ValueError(f"Unexpected strategy errors in {log}: {errors[0]}")
    return reports[0]


def summarize_p5(stats, settings, labels, fee, wallet, evidence):
    start, end = utc_window(labels)
    first_ms, end_ms = int(start.timestamp() * 1000), int(end.timestamp() * 1000)
    if (
        stats["strategy_name"] != STRATEGY_NAME
        or stats["backtest_start_ts"] != first_ms
        or stats["backtest_end_ts"] != end_ms - PARENT_MS
        or stats["pairlist"] != list(PAIRS)
        or stats["timeframe"] != "4h"
        or stats["timeframe_detail"] != "1h"
        or stats["trading_mode"] != "futures"
        or stats["margin_mode"] != "isolated"
        or stats["stake_currency"] != "USDT"
        or not is_close(stats["starting_balance"], wallet)
    ):
        raise ValueError("Unexpected Freqtrade settings or data coverage")
    trades = stats["trades"]
    if len(trades) != stats["total_trades"]:
        raise ValueError("Trade count disagrees with report")

    fees = []
    forced_exits = []
    leverage = float(settings["research_leverage"])
    boundary_labels = HOLDOUT if labels[1] == HOLDOUT[1] else DEVELOPMENT

    for trade in trades:
        if (
            trade["pair"] not in PAIRS
            or trade["is_open"]
            or not first_ms <= trade["open_timestamp"] <= trade["close_timestamp"] < end_ms
            or trade["close_timestamp"] % HOUR_MS != 0
            or not is_close(trade["leverage"], leverage)
            or not is_close(trade["fee_open"], fee)
            or not is_close(trade["fee_close"], fee)
            or trade["exit_reason"] in {"liquidation", "turtle_unprotected", "turtle_margin_mismatch", "turtle_stale_fill"}
        ):
            raise ValueError(f"Unexpected fee, leverage, window or risk exit on {trade['pair']}: {trade['exit_reason']}")
        verify_entry_anchor(trade)
        audit_fills(trade)
        expected_stake = trade["amount"] * trade["open_rate"] / trade["leverage"]
        if not is_close(trade["stake_amount"], expected_stake):
            raise ValueError(f"Stake amount mismatch for {trade['pair']}")
        funding = trade["funding_fees"] or 0.0
        trade_evidence = evidence[trade["pair"]]
        if not is_close(funding, trade_evidence.funding(trade, trade["close_timestamp"])):
            raise ValueError(f"Funding differs from official settlement rates for {trade['pair']}")
        quantity = trade["amount"]
        opened, closed = trade["open_rate"], trade["close_rate"]
        direction = -1 if trade["is_short"] else 1
        fees.append(quantity * (opened * trade["fee_open"] + closed * trade["fee_close"]))
        if not is_close(trade["profit_abs"], direction * quantity * (closed - opened) - fees[-1] + funding):
            raise ValueError(f"Realized P&L reconciliation failed for {trade['pair']}")
        if trade["exit_reason"] == "force_exit":
            forced_exits.append(forced_exit_sensitivity(trade, trade_evidence, boundary_labels, end_ms, funding))

    concurrency = audit_p5_concurrency(trades, int(settings["portfolio_cap"]))
    net = stats["final_balance"] - wallet
    ratio = net / wallet
    if (
        not is_close(net, math.fsum(trade["profit_abs"] for trade in trades))
        or not is_close(net, stats["profit_total_abs"])
        or not is_close(ratio, stats["profit_total"])
    ):
        raise ValueError("Net P&L does not reconcile with wallet")

    closed_dd = stats["max_relative_drawdown"]
    wallet_dd = stats.get("wallet_stats", {}).get("max_relative_drawdown")
    drawdowns = [value for value in (closed_dd, wallet_dd) if value is not None]
    factor, wins, losses = profit_factor(trades, stats["profit_factor"])
    end_trade_net = net + math.fsum(row["trade_price_net_delta_usdt"] for row in forced_exits)
    end_mark_net = net + math.fsum(row["mark_price_net_delta_usdt"] for row in forced_exits)
    return {
        "strategy": STRATEGY_NAME,
        "window_utc": list(labels),
        "fee_each_side": fee,
        "starting_balance_usdt": wallet,
        "final_balance_usdt": stats["final_balance"],
        "net_usdt": net,
        "net_return_pct": ratio * 100.0,
        "window_end_trade_price_net_usdt": end_trade_net,
        "window_end_trade_price_return_pct": end_trade_net / wallet * 100.0,
        "window_end_mark_price_net_usdt": end_mark_net,
        "trades": len(trades),
        "wins": wins,
        "losses": losses,
        "win_rate_pct": stats["winrate"] * 100.0,
        "profit_factor": factor,
        "relative_drawdown_pct": max(drawdowns) * 100.0,
        "closed_drawdown_pct": closed_dd * 100.0,
        "sampled_wallet_drawdown_pct": wallet_dd * 100.0 if wallet_dd is not None else None,
        "forced_exits": len(forced_exits),
        "trading_fees_usdt": math.fsum(fees),
        "funding_fees_usdt": math.fsum(trade["funding_fees"] or 0.0 for trade in trades),
        **concurrency,
        "per_pair": [
            {"pair": row["key"], "trades": row["trades"], "net_usdt": row["profit_total_abs"], "win_rate_pct": row["winrate"] * 100.0}
            for row in stats["results_per_pair"] if row["key"] in PAIRS
        ],
        "monthly_closed_pnl": [
            {
                "month": datetime.fromtimestamp(row["date_ts"] / 1000, UTC).strftime("%Y-%m"),
                "trades": row["trades"],
                "net_usdt": row["profit_abs"],
            }
            for row in stats.get("periodic_breakdown", {}).get("month", [])
        ],
    }


def run(args):
    config = args.config.resolve(strict=True)
    datadir = args.datadir.resolve(strict=True)
    config_data = json.loads(config.read_text(encoding="utf-8"))
    wallet = float(config_data["dry_run_wallet"])
    p5_settings = config_data["turtle_p5"]
    if (
        config_data.get("strategy") != STRATEGY_NAME
        or config_data.get("dry_run") is not True
        or config_data.get("trading_mode") != "futures"
        or config_data.get("margin_mode") != "isolated"
        or config_data.get("timeframe") != "4h"
        or config_data["exchange"].get("name") != "gate"
        or config_data["exchange"].get("pair_whitelist") != list(PAIRS)
    ):
        raise ValueError("Expected isolated Gate BTC/ETH/SOL 4h dry-run config for RustTurtlePortfolioP5")

    default_library = ROOT / "target" / "release" / LIBRARY_NAMES[sys.platform]
    library = Path(os.environ.get("RUST_QUANT_LIB", default_library)).resolve(strict=True)
    env = dict(os.environ, RUST_QUANT_LIB=str(library), PYTHONUTF8="1")
    metadata = args.gate_metadata.resolve(strict=True) if args.gate_metadata else None
    history_paths = audit_history(datadir)
    evidence = market_evidence(datadir)
    output = (args.output or ROOT / "target" / "turtle-p5-backtest" / datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")).resolve()
    output.mkdir(parents=True, exist_ok=True)

    summary = {}
    lines = []
    for scen_name, labels, fee in SCENARIOS:
        print(f"{scen_name} {labels[0]}–{labels[1]} UTC | 单边费率 {fee:.3%}", flush=True)
        zip_path = run_backtest(config, datadir, output / scen_name, labels, fee, env, metadata)
        stats = read_results(zip_path)[STRATEGY_NAME]
        row = summarize_p5(stats, p5_settings, labels, fee, wallet, evidence)
        summary[scen_name] = row
        pf_text = f"{row['profit_factor']:.2f}" if row["profit_factor"] is not None else "无亏损成交"
        calmar = row["net_return_pct"] / row["relative_drawdown_pct"] if row["relative_drawdown_pct"] > 0 else 0.0
        boundary = (
            f" | 末1h估值 {row['window_end_trade_price_net_usdt']:+.2f} USDT ({row['window_end_trade_price_return_pct']:+.2f}%)"
            if row["forced_exits"] else ""
        )
        lines.append(
            f"{scen_name:16s} | 期末 {row['final_balance_usdt']:8.2f} USDT | 净收益 {row['net_usdt']:+8.2f} USDT ({row['net_return_pct']:+7.2f}%) "
            f"| {row['trades']:2d} 笔 (胜率 {row['win_rate_pct']:4.1f}%) | PF {pf_text:>5s} | 回撤 {row['relative_drawdown_pct']:5.2f}% "
            f"(平仓 {row['closed_drawdown_pct']:5.2f}%) | R/DD {calmar:4.2f} | 峰值 {row['peak_positions']} 仓{boundary}"
        )

    inputs = [
        Path(__file__).resolve(),
        config,
        library,
        config.parent / "strategies" / f"{STRATEGY_NAME}.py",
        config.parent / "strategies" / "RustTurtlePerpetual.py",
        config.parent / "strategies" / "RustTrend.py",
        *history_paths,
    ]
    if metadata:
        inputs.append(metadata)
    write_json(output / "manifest.json", {
        "strategy": STRATEGY_NAME,
        "turtle_p5": p5_settings,
        "timeframe": "4h",
        "detail": "1h",
        "warmup_candles": STARTUP,
        "gate_metadata": str(metadata) if metadata else None,
        "packages": {name: version(name) for name in ("freqtrade", "ccxt", "pandas", "pyarrow")},
        "inputs_sha256": {str(p): sha256(p) for p in inputs},
    })
    write_json(output / "summary.json", summary)
    report = "\n".join(lines) + "\n"
    (output / "summary.txt").write_text(report, encoding="utf-8")
    print("\n" + report, end="")
    print(f"结果目录: {output}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=ROOT / "user_data" / "config.turtle-p5.json")
    parser.add_argument("--datadir", type=Path, default=ROOT / "user_data" / "data" / "gate-candle-turtle")
    parser.add_argument("--gate-metadata", type=Path, help="可选 Gate 公开合约和风险档位快照")
    parser.add_argument("--output", type=Path, help="输出目录")
    try:
        run(parser.parse_args())
    except (OSError, ValueError, KeyError, TypeError, zipfile.BadZipFile) as error:
        print(f"P5 回测失败：{error}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
