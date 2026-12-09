"""在 Gate 多币种永续市场运行 RustShortSwing（5m/15m/30m 双层超级趋势短线波段）原生 Freqtrade 2021-2026 完整回测与审计。"""

from __future__ import annotations

import argparse
import json
import math
import os
import statistics
import subprocess
import sys
import zipfile
from collections import Counter, defaultdict
from datetime import UTC, datetime, timedelta
from importlib.metadata import version
from pathlib import Path

if __package__:
    from .run_candle_turtle_portfolio import FEE, LAUNCHER, PAIRS, STRESS_FEE, profit_factor
    from .run_turtle_p5_backtest import audit_p5_concurrency
    from .run_turtle_search import is_close, read_results, write_json
    from .run_validation import LIBRARY_NAMES, sha256
else:
    from run_candle_turtle_portfolio import FEE, LAUNCHER, PAIRS, STRESS_FEE, profit_factor
    from run_turtle_p5_backtest import audit_p5_concurrency
    from run_turtle_search import is_close, read_results, write_json
    from run_validation import LIBRARY_NAMES, sha256


ROOT = Path(__file__).resolve().parents[1]
STRATEGY_NAME = "RustShortSwing"
FULL_START = datetime(2021, 1, 1, 0, 0, tzinfo=UTC)
EX21_START = datetime(2022, 1, 1, 0, 0, tzinfo=UTC)
DEV_END = datetime(2025, 1, 1, 0, 0, tzinfo=UTC)
FULL_END = datetime(2026, 12, 7, 12, 0, tzinfo=UTC)

TIMEFRAME_SECONDS = {"5m": 300, "15m": 900, "30m": 1800}

# 开发期 (2021-2024) 冻结的代表档位（V2 含 ATR 波动率扩张门控；V3 叠加浮盈金字塔加仓；V4 升级三速共识 + 同向相关性衰减 + 费率免疫保本锁）。
PRESETS: dict[str, dict] = {
    "30m_v4_shield": {
        "timeframe": "30m",
        "short_swing": {
            "atr_period": 20,
            "fast_mult": 4.0,
            "slow_mult": 8.0,
            "ema_fast_period": 0,
            "ema_slow_period": 0,
            "atr_long_period": 80,
            "min_vol_ratio": 0.80,
            "stop_atr_multiplier": 4.6,
            "min_stop_atr_multiplier": 0.8,
            "use_band_stop": True,
            "cooldown_candles": 2,
            "portfolio_cap": 3,
            "risk_fraction": 0.012,
            "max_notional_fraction": 1.5,
            "max_total_notional_fraction": 3.6,
            "research_leverage": 4.0,
            "compound_wallet": True,
            "pyramid_arm_atr": 0.0,
            "pyramid_max_adds": 0,
            "pyramid_size_mult": 1.0,
            "pyramid_max_pair_notional_mult": 1.5,
            "pyramid_lock_be_offset": 0.0045,
            "max_stop_liq_ratio": 0.60,
            "consensus_mode": 1,
            "fast_reentry_only": False,
            "same_dir_risk_decay": 0.60,
        },
    },
    "30m_v4_convex": {
        "timeframe": "30m",
        "short_swing": {
            "atr_period": 20,
            "fast_mult": 4.0,
            "slow_mult": 8.0,
            "ema_fast_period": 48,
            "ema_slow_period": 192,
            "atr_long_period": 80,
            "min_vol_ratio": 0.80,
            "stop_atr_multiplier": 4.6,
            "min_stop_atr_multiplier": 0.8,
            "use_band_stop": True,
            "cooldown_candles": 2,
            "portfolio_cap": 3,
            "risk_fraction": 0.012,
            "max_notional_fraction": 1.5,
            "max_total_notional_fraction": 3.6,
            "research_leverage": 4.0,
            "compound_wallet": True,
            "pyramid_arm_atr": 4.0,
            "pyramid_max_adds": 1,
            "pyramid_size_mult": 0.75,
            "pyramid_max_pair_notional_mult": 1.5,
            "pyramid_lock_be_offset": 0.0045,
            "max_stop_liq_ratio": 0.60,
            "consensus_mode": 1,
            "fast_reentry_only": True,
            "same_dir_risk_decay": 0.60,
        },
    },
    "30m_v3": {
        "timeframe": "30m",
        "short_swing": {
            "atr_period": 20,
            "fast_mult": 4.0,
            "slow_mult": 8.0,
            "ema_fast_period": 48,
            "ema_slow_period": 192,
            "atr_long_period": 80,
            "min_vol_ratio": 0.80,
            "stop_atr_multiplier": 4.6,
            "min_stop_atr_multiplier": 0.8,
            "use_band_stop": True,
            "cooldown_candles": 2,
            "portfolio_cap": 3,
            "risk_fraction": 0.025,
            "max_notional_fraction": 2.0,
            "max_total_notional_fraction": 5.5,
            "research_leverage": 6.0,
            "compound_wallet": True,
            "pyramid_arm_atr": 4.0,
            "pyramid_max_adds": 1,
            "pyramid_size_mult": 1.0,
            "pyramid_max_pair_notional_mult": 1.75,
            "pyramid_lock_be_offset": 0.002,
            "max_stop_liq_ratio": 0.60,
        },
    },
    "30m_v3_5x": {
        "timeframe": "30m",
        "short_swing": {
            "atr_period": 20,
            "fast_mult": 4.0,
            "slow_mult": 8.0,
            "ema_fast_period": 48,
            "ema_slow_period": 192,
            "atr_long_period": 80,
            "min_vol_ratio": 0.80,
            "stop_atr_multiplier": 4.6,
            "min_stop_atr_multiplier": 0.8,
            "use_band_stop": True,
            "cooldown_candles": 2,
            "portfolio_cap": 3,
            "risk_fraction": 0.025,
            "max_notional_fraction": 2.0,
            "max_total_notional_fraction": 4.8,
            "research_leverage": 5.0,
            "compound_wallet": True,
            "pyramid_arm_atr": 4.0,
            "pyramid_max_adds": 1,
            "pyramid_size_mult": 1.0,
            "pyramid_max_pair_notional_mult": 1.5,
            "pyramid_lock_be_offset": 0.002,
            "max_stop_liq_ratio": 0.60,
        },
    },
    "30m": {
        "timeframe": "30m",
        "short_swing": {
            "atr_period": 20,
            "fast_mult": 4.0,
            "slow_mult": 8.0,
            "ema_fast_period": 48,
            "ema_slow_period": 192,
            "atr_long_period": 80,
            "min_vol_ratio": 0.85,
            "stop_atr_multiplier": 4.6,
            "min_stop_atr_multiplier": 0.8,
            "use_band_stop": True,
            "cooldown_candles": 2,
            "portfolio_cap": 3,
            "risk_fraction": 0.025,
            "max_notional_fraction": 2.0,
            "max_total_notional_fraction": 4.5,
            "research_leverage": 5.0,
            "compound_wallet": True,
        },
    },
    "30m_balanced": {
        "timeframe": "30m",
        "short_swing": {
            "atr_period": 20,
            "fast_mult": 4.0,
            "slow_mult": 8.0,
            "ema_fast_period": 48,
            "ema_slow_period": 192,
            "atr_long_period": 80,
            "min_vol_ratio": 0.80,
            "stop_atr_multiplier": 4.6,
            "min_stop_atr_multiplier": 0.8,
            "use_band_stop": True,
            "cooldown_candles": 2,
            "portfolio_cap": 3,
            "risk_fraction": 0.02,
            "max_notional_fraction": 1.5,
            "max_total_notional_fraction": 4.0,
            "research_leverage": 5.0,
            "compound_wallet": True,
        },
    },
    "15m": {
        "timeframe": "15m",
        "short_swing": {
            "atr_period": 40,
            "fast_mult": 6.0,
            "slow_mult": 12.0,
            "ema_fast_period": 0,
            "ema_slow_period": 0,
            "atr_long_period": 160,
            "min_vol_ratio": 0.85,
            "stop_atr_multiplier": 6.0,
            "min_stop_atr_multiplier": 0.8,
            "use_band_stop": False,
            "cooldown_candles": 2,
            "portfolio_cap": 3,
            "risk_fraction": 0.015,
            "max_notional_fraction": 1.5,
            "max_total_notional_fraction": 4.0,
            "research_leverage": 5.0,
            "compound_wallet": True,
        },
    },
    "5m": {
        "timeframe": "5m",
        "short_swing": {
            "atr_period": 40,
            "fast_mult": 11.5,
            "slow_mult": 23.0,
            "ema_fast_period": 0,
            "ema_slow_period": 0,
            "atr_long_period": 160,
            "min_vol_ratio": 0.85,
            "stop_atr_multiplier": 13.225,
            "min_stop_atr_multiplier": 0.8,
            "use_band_stop": True,
            "cooldown_candles": 2,
            "portfolio_cap": 3,
            "risk_fraction": 0.015,
            "max_notional_fraction": 1.5,
            "max_total_notional_fraction": 4.0,
            "research_leverage": 5.0,
            "compound_wallet": True,
        },
    },
}

SCENARIOS = (
    ("development_2021_2024", FULL_START, DEV_END, FEE),
    ("holdout_2025_2026", DEV_END, FULL_END, FEE),
    ("full_2021_2026", FULL_START, FULL_END, FEE),
    ("full_2021_2026_stress", FULL_START, FULL_END, STRESS_FEE),
)

ALL_SCENARIOS = (
    ("development_2021_2024", FULL_START, DEV_END, FEE),
    ("dev_ex21_2022_2024", EX21_START, DEV_END, FEE),
    ("holdout_2025_2026", DEV_END, FULL_END, FEE),
    ("holdout_2025_2026_stress", DEV_END, FULL_END, STRESS_FEE),
    ("ex21_2022_2026", EX21_START, FULL_END, FEE),
    ("ex21_2022_2026_stress", EX21_START, FULL_END, STRESS_FEE),
    ("full_2021_2026", FULL_START, FULL_END, FEE),
    ("full_2021_2026_stress", FULL_START, FULL_END, STRESS_FEE),
)


def verify_swing_anchor(trade: dict, bar_ms: int) -> None:
    side = "short" if trade["is_short"] else "long"
    anchor = trade["enter_tag"]
    if not isinstance(anchor, str):
        raise ValueError("Position is missing Short Swing entry anchor")
    parts = anchor.split(":")
    if len(parts) not in (4, 5):
        raise ValueError(f"Invalid Short Swing entry anchor format: {anchor}")
    tag, ts_str, atr_str, band_str = parts[:4]
    strength_str = parts[4] if len(parts) == 5 else "1.0"
    ts = int(ts_str)
    atr = float(atr_str)
    band = float(band_str)
    strength = float(strength_str)
    if (
        tag != f"swing_{side}"
        or ts * 1000 + bar_ms != trade["open_timestamp"]
        or trade["open_timestamp"] % bar_ms != 0
        or not math.isfinite(atr)
        or atr <= 0
        or not math.isfinite(band)
        or band < 0
        or not math.isfinite(strength)
        or not (0.0 < strength <= 1.0)
    ):
        raise ValueError(f"Invalid Short Swing entry anchor values: {anchor}")


def run_backtest(
    config: Path,
    datadir: Path,
    output: Path,
    timeframe: str,
    start: datetime,
    end: datetime,
    fee: float,
    env: dict[str, str],
    metadata: Path | None,
    reuse_existing: bool = False,
) -> Path:
    if reuse_existing and output.exists():
        existing = list(output.glob("backtest-result-*.zip"))
        if len(existing) == 1:
            return existing[0]
    if output.exists():
        for old in output.glob("backtest-result-*"):
            old.unlink(missing_ok=True)
    bar_sec = TIMEFRAME_SECONDS[timeframe]
    timerange = f"{int(start.timestamp())}-{int(end.timestamp() - bar_sec)}"
    command = [sys.executable, "-m", "freqtrade"]
    if metadata is not None:
        command = [sys.executable, str(LAUNCHER), "--gate-metadata", str(metadata)]
    command += [
        "backtesting",
        "--config", str(config),
        "--userdir", str(ROOT / "user_data"),
        "--datadir", str(datadir),
        "--timerange", timerange,
        "--fee", str(fee),
        "--enable-protections",
        "--cache", "none",
        "--export", "trades",
        "--backtest-directory", str(output),
        "--no-color",
        "--strategy", STRATEGY_NAME,
    ]
    if timeframe != "5m":
        command += ["--timeframe-detail", "5m"]

    output.mkdir(parents=True, exist_ok=True)
    log = output / "freqtrade.log"
    with log.open("wb") as stream:
        run_kwargs: dict = {"stdout": stream, "stderr": subprocess.STDOUT, "env": env}
        if os.name == "nt":
            run_kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        finished = subprocess.run(command, **run_kwargs)
    log_text = log.read_text(encoding="utf-8", errors="replace")
    reports = list(output.glob("backtest-result-*.zip"))
    if finished.returncode or len(reports) != 1:
        tail = "\n".join(log_text.splitlines()[-30:])
        raise ValueError(f"Freqtrade backtest failed (rc={finished.returncode}). Tail:\n{tail}")
    errors = [line for line in log_text.splitlines() if " - ERROR - " in line or "Traceback" in line]
    if errors:
        raise ValueError(f"Unexpected strategy errors in {log}: {errors[0]}")
    return reports[0]


def summarize_short_swing(
    stats: dict,
    timeframe: str,
    settings: dict,
    start: datetime,
    end: datetime,
    fee: float,
    wallet: float,
) -> dict:
    bar_ms = TIMEFRAME_SECONDS[timeframe] * 1000
    first_ms, end_ms = int(start.timestamp() * 1000), int(end.timestamp() * 1000)
    expected_detail = "" if timeframe == "5m" else "5m"
    actual_detail = stats.get("timeframe_detail") or ""
    if (
        stats["strategy_name"] != STRATEGY_NAME
        or stats["pairlist"] != list(PAIRS)
        or stats["timeframe"] != timeframe
        or actual_detail != expected_detail
        or stats["trading_mode"] != "futures"
        or stats["margin_mode"] != "isolated"
        or stats["stake_currency"] != "USDT"
        or not is_close(stats["starting_balance"], wallet)
    ):
        raise ValueError(
            f"Unexpected Freqtrade settings: tf={stats.get('timeframe')}, detail={stats.get('timeframe_detail')}"
        )

    trades = stats["trades"]
    if len(trades) != stats["total_trades"]:
        raise ValueError("Trade count disagrees with report")

    fees: list[float] = []
    hold_hours: list[float] = []
    exit_reasons: Counter[str] = Counter()
    leverage = float(settings["research_leverage"])
    yearly_pnl: dict[int, float] = defaultdict(float)
    yearly_trades: Counter[int] = Counter()
    long_trades = 0
    short_trades = 0
    long_pnl = 0.0
    short_pnl = 0.0
    pyramid_trades = 0

    for trade in trades:
        if (
            trade["pair"] not in PAIRS
            or trade["is_open"]
            or not first_ms <= trade["open_timestamp"] <= trade["close_timestamp"] < end_ms
            or not is_close(trade["leverage"], leverage)
            or not is_close(trade["fee_open"], fee)
            or not is_close(trade["fee_close"], fee)
            or trade["exit_reason"] in {"liquidation", "swing_unprotected", "swing_margin_mismatch", "swing_stale_fill"}
        ):
            raise ValueError(
                f"Unexpected fee, leverage, window or risk exit on {trade['pair']}: {trade['exit_reason']}"
            )
        verify_swing_anchor(trade, bar_ms)
        entry_side = "sell" if trade["is_short"] else "buy"
        entry_orders = [o for o in trade.get("orders", []) if o.get("ft_order_side") == entry_side and o.get("amount")]
        if len(entry_orders) > 1:
            pyramid_trades += 1
            entry_notional = math.fsum(float(o["amount"]) * float(o["safe_price"]) for o in entry_orders)
            quantity = math.fsum(float(o["amount"]) for o in entry_orders)
            opened = entry_notional / quantity
            expected_stake = entry_notional / trade["leverage"]
        else:
            quantity = trade["amount"]
            opened = trade["open_rate"]
            expected_stake = quantity * opened / trade["leverage"]
        if not math.isclose(trade["stake_amount"], expected_stake, rel_tol=1e-4, abs_tol=1e-3):
            raise ValueError(f"Stake amount mismatch for {trade['pair']}: {trade['stake_amount']} vs {expected_stake}")

        funding = trade["funding_fees"] or 0.0
        closed = trade["close_rate"]
        direction = -1 if trade["is_short"] else 1
        trade_fee = quantity * (opened * trade["fee_open"] + closed * trade["fee_close"])
        fees.append(trade_fee)
        expected_pnl = direction * quantity * (closed - opened) - trade_fee + funding
        if not math.isclose(trade["profit_abs"], expected_pnl, rel_tol=1e-3, abs_tol=1e-2):
            raise ValueError(f"Realized P&L reconciliation failed for {trade['pair']}: {trade['profit_abs']} vs {expected_pnl}")

        hold_hours.append((trade["close_timestamp"] - trade["open_timestamp"]) / 3_600_000.0)
        exit_reasons[trade["exit_reason"]] += 1
        close_year = datetime.fromtimestamp(trade["close_timestamp"] / 1000, UTC).year
        yearly_pnl[close_year] += trade["profit_abs"]
        yearly_trades[close_year] += 1
        if trade["is_short"]:
            short_trades += 1
            short_pnl += trade["profit_abs"]
        else:
            long_trades += 1
            long_pnl += trade["profit_abs"]

    concurrency = audit_p5_concurrency(trades, int(settings["portfolio_cap"]))
    net = stats["final_balance"] - wallet
    ratio = net / wallet
    if (
        not math.isclose(net, math.fsum(trade["profit_abs"] for trade in trades), rel_tol=1e-4, abs_tol=1e-2)
        or not math.isclose(net, stats["profit_total_abs"], rel_tol=1e-4, abs_tol=1e-2)
    ):
        raise ValueError("Net P&L does not reconcile with wallet")

    closed_dd = stats["max_relative_drawdown"]
    wallet_dd = stats.get("wallet_stats", {}).get("max_relative_drawdown")
    drawdowns = [value for value in (closed_dd, wallet_dd) if value is not None]
    reported_dd = max(drawdowns) if drawdowns else 0.0
    factor, wins, losses = profit_factor(trades, stats["profit_factor"])

    years = (end - start).total_seconds() / (365.25 * 86400.0)
    cagr_pct = (((stats["final_balance"] / wallet) ** (1.0 / years)) - 1.0) * 100.0 if stats["final_balance"] > 0 and years > 0 else -100.0
    calmar = cagr_pct / (reported_dd * 100.0) if reported_dd > 0 else 0.0

    # 逐年收益率（基于各年起始已实现净值累计复利计算）
    yearly_breakdown = []
    running_eq = wallet
    for yr in sorted(yearly_pnl):
        pnl = yearly_pnl[yr]
        ret_pct = (pnl / running_eq * 100.0) if running_eq > 0 else 0.0
        yearly_breakdown.append({
            "year": yr,
            "start_equity_usdt": round(running_eq, 2),
            "trades": yearly_trades[yr],
            "net_usdt": round(pnl, 2),
            "return_pct": round(ret_pct, 2),
            "end_equity_usdt": round(running_eq + pnl, 2),
        })
        running_eq += pnl

    return {
        "strategy": STRATEGY_NAME,
        "timeframe": timeframe,
        "timeframe_detail": expected_detail,
        "window_utc": [start.strftime("%Y-%m-%d"), end.strftime("%Y-%m-%d")],
        "window_utc_exact": [start.isoformat(), end.isoformat()],
        "fee_each_side": fee,
        "starting_balance_usdt": wallet,
        "final_balance_usdt": stats["final_balance"],
        "net_usdt": net,
        "net_return_pct": ratio * 100.0,
        "cagr_pct": cagr_pct,
        "calmar_ratio": calmar,
        "trades": len(trades),
        "pyramid_trades": pyramid_trades,
        "wins": wins,
        "losses": losses,
        "win_rate_pct": stats["winrate"] * 100.0,
        "profit_factor": factor,
        "relative_drawdown_pct": reported_dd * 100.0,
        "closed_drawdown_pct": closed_dd * 100.0,
        "sampled_wallet_drawdown_pct": wallet_dd * 100.0 if wallet_dd is not None else None,
        "avg_hold_hours": statistics.fmean(hold_hours) if hold_hours else 0.0,
        "median_hold_hours": statistics.median(hold_hours) if hold_hours else 0.0,
        "long_trades": long_trades,
        "long_net_usdt": long_pnl,
        "short_trades": short_trades,
        "short_net_usdt": short_pnl,
        "trading_fees_usdt": math.fsum(fees),
        "funding_fees_usdt": math.fsum(trade["funding_fees"] or 0.0 for trade in trades),
        "exit_reasons": dict(exit_reasons),
        **concurrency,
        "per_pair": [
            {
                "pair": row["key"],
                "trades": row["trades"],
                "net_usdt": row["profit_total_abs"],
                "win_rate_pct": row["winrate"] * 100.0,
            }
            for row in stats["results_per_pair"] if row["key"] in PAIRS
        ],
        "yearly_closed_pnl": yearly_breakdown,
    }


def run_preset(
    preset_name: str,
    base_config_data: dict,
    datadir: Path,
    output: Path,
    env: dict[str, str],
    metadata: Path | None,
    scenarios_filter: set[str] | None,
    reuse_existing: bool = False,
    full_end: datetime = FULL_END,
) -> dict:
    cfg = json.loads(json.dumps(base_config_data))
    if preset_name in PRESETS:
        cfg["timeframe"] = PRESETS[preset_name]["timeframe"]
        cfg["short_swing"] = dict(PRESETS[preset_name]["short_swing"])
    timeframe = cfg["timeframe"]
    settings = cfg["short_swing"]
    wallet = float(cfg["dry_run_wallet"])

    preset_out = output / preset_name
    preset_out.mkdir(parents=True, exist_ok=True)
    cfg_path = preset_out / f"config.{preset_name}.json"
    cfg_path.write_text(json.dumps(cfg, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    summary: dict[str, dict] = {}
    lines: list[str] = [f"=== {STRATEGY_NAME} [{preset_name}] timeframe={timeframe} ==="]
    scenario_list = ALL_SCENARIOS if scenarios_filter is not None else SCENARIOS
    for scen_name, start, default_end, fee in scenario_list:
        if scenarios_filter and scen_name not in scenarios_filter:
            continue
        end = full_end if default_end == FULL_END else default_end
        print(
            f"[{preset_name}] {scen_name} {start:%Y-%m-%d %H:%M}..{end:%Y-%m-%d %H:%M} UTC | fee {fee:.3%}",
            flush=True,
        )
        zip_path = run_backtest(
            cfg_path, datadir, preset_out / scen_name, timeframe, start, end, fee, env, metadata,
            reuse_existing=reuse_existing,
        )
        stats = read_results(zip_path)[STRATEGY_NAME]
        row = summarize_short_swing(stats, timeframe, settings, start, end, fee, wallet)
        summary[scen_name] = row
        pf_text = f"{row['profit_factor']:.2f}" if row["profit_factor"] is not None else "INF"
        yr_str = " ".join(f"{y['year']}:{y['return_pct']:+.0f}%" for y in row["yearly_closed_pnl"])
        line = (
            f"  {scen_name:22s} | 期末 {row['final_balance_usdt']:10.2f} USDT | 收益 {row['net_return_pct']:+8.2f}% "
            f"(CAGR {row['cagr_pct']:+6.1f}%) | 回撤 {row['relative_drawdown_pct']:5.2f}% (平仓 {row['closed_drawdown_pct']:5.2f}%) "
            f"| Cal {row['calmar_ratio']:4.2f} | PF {pf_text:>5s} | {row['trades']:4d}笔 (胜率 {row['win_rate_pct']:4.1f}%) "
            f"| 均持 {row['avg_hold_hours']:4.1f}h (中位 {row['median_hold_hours']:4.1f}h) | {yr_str}"
        )
        lines.append(line)
        print(line, flush=True)

    write_json(preset_out / "summary.json", summary)
    (preset_out / "summary.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return summary


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=ROOT / "user_data" / "config.short-swing.json")
    parser.add_argument("--datadir", type=Path, default=ROOT / "user_data" / "data" / "gate-short-swing")
    parser.add_argument("--gate-metadata", type=Path, default=ROOT / "target" / "gate-candle-turtle-metadata.json")
    parser.add_argument(
        "--preset",
        choices=("config", "5m", "15m", "30m", "30m_balanced", "30m_v3", "30m_v3_5x", "30m_v4_shield", "30m_v4_convex", "v4", "all"),
        default="config",
    )
    parser.add_argument("--scenarios", nargs="*", default=None, help="可选过滤场景名")
    parser.add_argument("--all-scenarios", action="store_true", help="运行全部 8 个含剔除 2021 与双压测的场景")
    parser.add_argument("--reuse-existing", action="store_true", help="复用已有回测 ZIP 报表")
    parser.add_argument("--end", type=datetime.fromisoformat, default=None, metavar="ISO8601", help="全段和验证场景的排他结束时间，须指定时区并对齐 UTC 整点")
    parser.add_argument("--output", type=Path, default=None)
    args = parser.parse_args()

    config = args.config.resolve(strict=True)
    datadir = args.datadir.resolve(strict=True)
    metadata = args.gate_metadata.resolve(strict=True) if args.gate_metadata else None
    base_cfg = json.loads(config.read_text(encoding="utf-8"))
    full_end = FULL_END
    if args.end is not None:
        if args.end.utcoffset() is None:
            parser.error("--end requires an explicit timezone, for example 2026-12-08T08:00:00Z")
        full_end = args.end.astimezone(UTC)
        if full_end <= DEV_END or full_end.timestamp() % 3600 != 0:
            parser.error("--end must be on a UTC hour after the development window")
        if args.reuse_existing:
            parser.error("--reuse-existing cannot be combined with --end")

    default_library = ROOT / "target" / "release" / LIBRARY_NAMES[sys.platform]
    library = Path(os.environ.get("RUST_QUANT_LIB", default_library)).resolve(strict=True)
    env = dict(os.environ, RUST_QUANT_LIB=str(library), PYTHONUTF8="1")

    output = (args.output or ROOT / "target" / "short-swing-backtest" / datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")).resolve()
    output.mkdir(parents=True, exist_ok=True)
    scen_filter = (
        {name for name, *_ in ALL_SCENARIOS}
        if args.all_scenarios
        else (set(args.scenarios) if args.scenarios else None)
    )

    if args.preset == "all":
        targets = ["30m", "15m", "5m"]
    elif args.preset == "v4":
        targets = ["30m_v4_shield", "30m_v4_convex"]
    else:
        targets = [args.preset]
    if args.end is not None and any(
        end == FULL_END and (scen_filter is None or name in scen_filter)
        for name, _, end, _ in ALL_SCENARIOS
    ):
        from pyarrow import feather

        timeframes = {PRESETS[target]["timeframe"] if target in PRESETS else base_cfg["timeframe"] for target in targets}
        required_candles = {f"{timeframe}-futures": TIMEFRAME_SECONDS[timeframe] for timeframe in timeframes | {"5m"}}
        required_candles["1h-mark"] = 3600
        for pair in PAIRS:
            prefix = pair.replace("/", "_").replace(":", "_")
            for suffix, seconds in required_candles.items():
                path = datadir / "futures" / f"{prefix}-{suffix}.feather"
                dates = feather.read_table(path, columns=["date"]).column("date")
                if not len(dates) or dates[-1].as_py() < full_end - timedelta(seconds=seconds):
                    raise ValueError(f"{path} does not cover the requested end {full_end.isoformat()}")
    all_summary: dict[str, dict] = {}
    for target in targets:
        all_summary[target] = run_preset(
            target, base_cfg, datadir, output, env, metadata, scen_filter,
            reuse_existing=args.reuse_existing, full_end=full_end,
        )

    write_json(output / "manifest.json", {
        "strategy": STRATEGY_NAME,
        "presets": targets,
        "gate_metadata": str(metadata) if metadata else None,
        "datadir": str(datadir),
        "full_end_utc_exclusive": full_end.isoformat(),
        "packages": {name: version(name) for name in ("freqtrade", "ccxt", "pandas", "pyarrow")},
        "inputs_sha256": {
            str(p): sha256(p)
            for p in (
                Path(__file__).resolve(),
                config,
                library,
                ROOT / "user_data" / "strategies" / f"{STRATEGY_NAME}.py",
                ROOT / "user_data" / "strategies" / "RustTrend.py",
                *([metadata] if metadata else []),
            )
        },
    })
    write_json(output / "summary_all.json", all_summary)
    print(f"\n结果目录: {output}")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, ValueError, KeyError, TypeError, zipfile.BadZipFile) as err:
        print(f"Short Swing 回测失败：{err}", file=sys.stderr)
        sys.exit(2)
