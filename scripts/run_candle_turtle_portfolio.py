"""在 Gate 多币种永续市场研究海龟通道、日本蜡烛确认和组合仓位上限。"""

import argparse
import csv
import json
import math
import os
import shutil
import subprocess
import sys
import zipfile
from bisect import bisect_left, bisect_right
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime
from decimal import Decimal, ROUND_CEILING, ROUND_FLOOR
from importlib.metadata import version
from itertools import product
from pathlib import Path

if __package__:
    from .run_turtle_search import FEE, HOUR, MAIN_BAR, STRESS_FEE, is_close, read_results, utc_window, write_json
    from .run_validation import LIBRARY_NAMES, sha256
else:
    from run_turtle_search import FEE, HOUR, MAIN_BAR, STRESS_FEE, is_close, read_results, utc_window, write_json
    from run_validation import LIBRARY_NAMES, sha256


ROOT = Path(__file__).resolve().parents[1]
LAUNCHER = ROOT / "scripts" / "gate_portfolio_backtesting.py"
BASE = "RustCandleTurtlePortfolio"
DEPENDENCIES = ("RustTurtlePerpetual.py", "RustTrend.py")
PAIRS = ("BTC/USDT:USDT", "ETH/USDT:USDT", "SOL/USDT:USDT")
DEVELOPMENT = ("20260101", "20260801")
HOLDOUT = ("20260801", "20261201")
PARENT_MS = 14_400_000
HOUR_MS = 3_600_000
STARTUP = 360
CHANNELS = ((55, 20), (120, 60), (330, 120))
MARGINS = (0.10, 0.125, 0.15)
LEVERAGES = (1, 3, 5, 8)


@dataclass(frozen=True)
class Candidate:
    channel_entry_period: int
    channel_exit_period: int
    confirmation_mode: int
    portfolio_cap: int
    margin_fraction: float = 0.125
    research_leverage: int = 3

    @property
    def name(self):
        margin = round(self.margin_fraction * 1000)
        return (
            f"CandleTurtleE{self.channel_entry_period}X{self.channel_exit_period}"
            f"M{margin}L{self.research_leverage}C{self.confirmation_mode}P{self.portfolio_cap}"
        )


STRUCTURES = tuple(
    Candidate(entry, exit, mode, cap)
    for (entry, exit), mode, cap in product(CHANNELS, (1, 2), (2, 3))
) + tuple(Candidate(entry, exit, 0, 3) for entry, exit in CHANNELS)


def sizing_grid(structure):
    # 结构阶段已得到该组合的 .125/3× 结果，避免重复跑同一交易路径。
    return tuple(
        replace(structure, margin_fraction=margin, research_leverage=leverage)
        for margin, leverage in product(MARGINS, LEVERAGES)
        if (margin, leverage) != (structure.margin_fraction, structure.research_leverage)
    )


def audit_history(datadir):
    import pandas as pd

    start, _ = utc_window(DEVELOPMENT)
    _, end = utc_window(HOLDOUT)
    paths = []
    for pair in PAIRS:
        prefix = pair.replace("/", "_").replace(":", "_")
        for suffix, interval, first in (
            ("4h-futures", MAIN_BAR, start - STARTUP * MAIN_BAR),
            ("1h-futures", HOUR, start),
            ("1h-mark", HOUR, start),
            ("1h-funding_rate", 8 * HOUR, start),
        ):
            path = datadir / "futures" / f"{prefix}-{suffix}.feather"
            dates = pd.to_datetime(pd.read_feather(path, columns=["date"])["date"], utc=True)
            actual = pd.DatetimeIndex(dates[dates.ge(first) & dates.lt(end)]).as_unit("ns")
            expected = pd.date_range(first, end, freq=interval, inclusive="left").as_unit("ns")
            # 某些合约可临时增设结算。中间额外的官方整点费率保留，标准 8h 边界均须覆盖。
            funding = suffix.endswith("funding_rate")
            if funding:
                valid = actual.is_unique and actual.is_monotonic_increasing and actual.equals(actual.floor("h"))
                valid = valid and expected.difference(actual).empty
            else:
                valid = actual.equals(expected)
            if not valid:
                missing = expected.difference(actual)
                reason = f"first missing UTC timestamp {missing[0]}" if len(missing) else "duplicates or order"
                raise ValueError(f"{path.name} lacks complete data: {reason}")
            paths.append(path)
    return paths


@dataclass(frozen=True)
class WindowEnd:
    last_parent_open: float
    last_trade_close: float
    last_mark_close: float


@dataclass(frozen=True)
class MarketEvidence:
    funding_ms: tuple[int, ...]
    funding_per_unit: tuple[float, ...]
    window_ends: dict

    def funding(self, trade, close_ms):
        first = bisect_left(self.funding_ms, trade["open_timestamp"])
        last = bisect_right(self.funding_ms, close_ms)
        direction = 1 if trade["is_short"] else -1
        return direction * trade["amount"] * math.fsum(self.funding_per_unit[first:last])


def market_evidence(datadir):
    import pandas as pd

    evidence = {}
    for pair in PAIRS:
        prefix = pair.replace("/", "_").replace(":", "_")

        def read(suffix, *columns):
            path = datadir / "futures" / f"{prefix}-{suffix}.feather"
            frame = pd.read_feather(path, columns=["date", *columns])
            frame["date"] = pd.to_datetime(frame["date"], utc=True)
            if any(
                not math.isfinite(value) or (column != "funding_rate" and value <= 0)
                for column in columns for value in frame[column]
            ):
                raise ValueError(f"Invalid price or funding rate in {path.name}")
            return frame

        funding = read("1h-funding_rate", "funding_rate")
        marks = read("1h-mark", "open", "close")
        merged = funding.merge(marks[["date", "open"]], on="date", validate="one_to_one").sort_values("date")
        first, _ = utc_window(DEVELOPMENT)
        _, last = utc_window(HOLDOUT)
        expected = funding["date"].ge(first) & funding["date"].lt(last)
        actual = merged["date"].ge(first) & merged["date"].lt(last)
        if expected.sum() != actual.sum():
            raise ValueError(f"{pair} has a funding settlement without an official matching mark")
        main_open = read("4h-futures", "open").set_index("date")["open"]
        trade_close = read("1h-futures", "close").set_index("date")["close"]
        mark_close = marks.set_index("date")["close"]
        window_ends = {}
        for labels in (DEVELOPMENT, HOLDOUT):
            _, end = utc_window(labels)
            window_ends[labels] = WindowEnd(
                float(main_open.loc[end - MAIN_BAR]),
                float(trade_close.loc[end - HOUR]),
                float(mark_close.loc[end - HOUR]),
            )
        evidence[pair] = MarketEvidence(
            tuple(merged["date"].dt.as_unit("ms").astype("int64").tolist()),
            tuple((merged["funding_rate"] * merged["open"]).tolist()),
            window_ends,
        )
    return evidence


def write_variants(base, directory, candidates):
    directory.mkdir()
    for filename in DEPENDENCIES:
        shutil.copyfile(base.with_name(filename), directory / filename)
    # 在同一模块定义子类，以便 Freqtrade 能加载各自的参数并归档源文件。
    lines = [base.read_text(encoding="utf-8").rstrip()]
    for candidate in candidates:
        lines.extend(("", "", f"class {candidate.name}({BASE}):"))
        lines.extend(f"    {key} = {value!r}" for key, value in asdict(candidate).items())
        lines.append(f"    startup_candle_count = {STARTUP}")
    path = directory / "PortfolioVariants.py"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def run_backtest(config, datadir, variants, output, candidates, labels, fee, env, metadata):
    start, end = utc_window(labels)
    # Freqtrade 结束参数包含该小时，窗口严格止于下一窗口前一小时。
    timerange = f"{int(start.timestamp())}-{int((end - HOUR).timestamp())}"
    command = [sys.executable, "-m", "freqtrade"]
    if metadata is not None:
        command = [sys.executable, str(LAUNCHER), "--gate-metadata", str(metadata)]
    names = [candidate.name for candidate in candidates]
    selection = ["--strategy", names[0]] if len(names) == 1 else ["--strategy-list", *names]
    command += [
        "backtesting", "--config", str(config), "--userdir", str(config.parent),
        "--strategy-path", str(variants.parent), "--datadir", str(datadir),
        "--timerange", timerange, "--timeframe-detail", "1h", "--fee", str(fee),
        "--enable-protections", "--cache", "none", "--export", "trades",
        "--backtest-directory", str(output), "--no-color", *selection,
    ]
    output.mkdir()
    log = output / "freqtrade.log"
    with log.open("wb") as stream:
        finished = subprocess.run(command, stdout=stream, stderr=subprocess.STDOUT, env=env)
    reports = list(output.glob("backtest-result-*.zip"))
    if finished.returncode or len(reports) != 1:
        raise ValueError(f"Expected one report from a successful Freqtrade run. See {log}.")
    return reports[0]


def contract_lots(metadata):
    if metadata is None:
        return {}
    markets = json.loads(metadata.read_text(encoding="utf-8"))["markets"]
    lots = {}
    for pair in PAIRS:
        key = f"{pair.split('/', 1)[0]}_USDT"
        contract = markets[key]["contract"]
        multiplier = Decimal(str(contract["quanto_multiplier"]))
        step = Decimal(str(contract["order_size_min"])) if contract.get("enable_decimal") is True else Decimal(1)
        if not multiplier.is_finite() or multiplier <= 0 or not step.is_finite() or step <= 0:
            raise ValueError(f"Invalid official Gate contract multiplier or amount step for {pair}")
        lots[pair] = multiplier * step
    return lots


def check_margin(trade, candidate, wallet, lots):
    stake = trade["stake_amount"]
    amount, rate, leverage = trade["amount"], trade["open_rate"], trade["leverage"]
    if not all(math.isfinite(value) and value > 0 for value in (amount, rate, leverage)):
        raise ValueError(f"{candidate.name} invalid execution quantity or price for {trade['pair']}")
    expected = amount * rate / leverage
    target = wallet * candidate.margin_fraction
    # 10% 边界向上取可成交数量，其余向下。成交数量必须折算为报表中的实际保证金。
    at_lower_bound = candidate.margin_fraction == MARGINS[0]
    if (
        not wallet * MARGINS[0] - 1e-6 <= stake <= wallet * MARGINS[-1] + 1e-6
        or (not at_lower_bound and stake > target + 1e-6)
        or not is_close(stake, expected)
        or not is_close(stake, trade["max_stake_amount"])
    ):
        raise ValueError(f"{candidate.name} invalid realized margin for {trade['pair']}: {stake}")
    if (lot := lots.get(trade["pair"])) is not None:
        quote_notional = Decimal(str(wallet)) * Decimal(str(candidate.margin_fraction)) * Decimal(str(leverage))
        lots_before_rounding = quote_notional / Decimal(str(rate)) / lot
        rounding = ROUND_CEILING if at_lower_bound else ROUND_FLOOR
        expected_quantity = lots_before_rounding.to_integral_value(rounding=rounding) * lot
        if Decimal(str(amount)) != expected_quantity:
            raise ValueError(f"{candidate.name} trade size for {trade['pair']} disagrees with Gate lot rounding")


def entry_strength(trade):
    side = "short" if trade["is_short"] else "long"
    anchor = trade["enter_tag"]
    if not isinstance(anchor, str):
        raise ValueError("Position is missing its prior 4h candle entry anchor")
    tag, timestamp, atr, strength = anchor.split(":")
    if (
        tag != f"turtle_{side}"
        or int(timestamp) * 1000 + PARENT_MS != trade["open_timestamp"]
        or trade["open_timestamp"] % PARENT_MS != 0
        or not math.isfinite(float(atr)) or float(atr) <= 0
        or strength not in {"normal", "strong"}
    ):
        raise ValueError("Position is missing a valid prior 4h candle entry anchor")
    return strength == "strong"


def audit_fills(trade):
    filled = [order for order in trade["orders"] if order["order_filled_timestamp"] is not None]
    if len(filled) != 2:
        raise ValueError("Expected exactly one entry fill and one exit fill")
    entry_side, exit_side = ("sell", "buy") if trade["is_short"] else ("buy", "sell")
    for order, label, side in zip(filled, ("open", "close"), (entry_side, exit_side)):
        if (
            order["ft_is_entry"] != (label == "open")
            or order["ft_order_side"] != side
            or order["order_filled_timestamp"] != trade[f"{label}_timestamp"]
            or not is_close(order["safe_price"], trade[f"{label}_rate"])
            or not is_close(order["amount"], trade["amount"])
        ):
            raise ValueError("Exported trade does not match its entry and exit fills")


def forced_exit_sensitivity(trade, evidence, labels, end_ms, funding):
    boundary = evidence.window_ends[tuple(labels)]
    if (
        trade["close_timestamp"] != end_ms - PARENT_MS
        or not is_close(trade["close_rate"], boundary.last_parent_open)
    ):
        raise ValueError("Forced exit does not use the last 4h candle opening")
    # Freqtrade 在回测末根 4h 开盘价强平仍未退出的仓。另用窗口内最后一小时的收盘价估值，
    # 保持同一持仓和费率，并计入其实际结算资金费。该差值不改变 Freqtrade 的成交和排名。
    funding_change = evidence.funding(trade, end_ms - 1) - funding
    direction = -1 if trade["is_short"] else 1

    def delta(exit_rate):
        quantity_change = trade["amount"] * (exit_rate - trade["close_rate"])
        return quantity_change * (direction - trade["fee_close"]) + funding_change

    return {
        "pair": trade["pair"],
        "native_exit_timestamp_utc": datetime.fromtimestamp(trade["close_timestamp"] / 1000, UTC).isoformat(),
        "native_exit_rate": trade["close_rate"],
        "window_end_trade_price": boundary.last_trade_close,
        "window_end_mark_price": boundary.last_mark_close,
        "trade_price_net_delta_usdt": delta(boundary.last_trade_close),
        "mark_price_net_delta_usdt": delta(boundary.last_mark_close),
    }


def profit_factor(trades, native):
    positive = [trade["profit_abs"] for trade in trades if trade["profit_abs"] > 0]
    negative = [trade["profit_abs"] for trade in trades if trade["profit_abs"] < 0]
    calculated = math.fsum(positive) / -math.fsum(negative) if negative else None
    if not is_close(native, calculated if calculated is not None else 0.0):
        raise ValueError("Exported profit factor does not match realized P&L")
    return calculated, len(positive), len(negative)


def audit_concurrency(trades, cap):
    starts = defaultdict(list)
    ends = defaultdict(list)
    for trade in trades:
        opened, closed = trade["open_timestamp"], trade["close_timestamp"]
        starts[opened].append((trade["pair"], entry_strength(trade), closed))
        if closed > opened:
            ends[closed].append(trade["pair"])
    strong = {}
    additions = Counter()
    episodes = Counter()
    exposure_ms = Counter()
    first_utc = {}
    peak = 0
    prior = None
    order = {pair: index for index, pair in enumerate(PAIRS)}
    for now in sorted(set(starts) | set(ends)):
        previous_count = len(strong)
        if prior is not None:
            for level in range(2, previous_count + 1):
                exposure_ms[level] += now - prior
        prior = now
        # 框架在同一时点优先处理已有仓。新仓按交易对顺序处理，同小时开平仍计峰值。
        for pair in ends[now]:
            del strong[pair]
        peak_at_time = len(strong)
        for pair, is_strong, closed in sorted(starts[now], key=lambda entry: order[entry[0]]):
            if pair in strong or len(strong) >= cap:
                raise ValueError("Overlapping same-pair trades or configured portfolio cap breached")
            if strong and (not is_strong or not all(strong.values())):
                raise ValueError("Concurrent entry lacked a strong current or existing trend")
            strong[pair] = is_strong
            occupied = len(strong)
            peak_at_time = max(peak_at_time, occupied)
            additions[occupied] += 1
            if closed == now:
                del strong[pair]
        peak = max(peak, peak_at_time)
        for level in range(max(2, previous_count + 1), peak_at_time + 1):
            episodes[level] += 1
            first_utc.setdefault(level, datetime.fromtimestamp(now / 1000, UTC).isoformat())
    return {
        "peak_positions": peak,
        "second_entries": additions[2],
        "third_entries": additions[3],
        "two_position_episodes": episodes[2],
        "three_position_episodes": episodes[3],
        "hours_at_least_two": exposure_ms[2] / 3_600_000,
        "hours_at_least_three": exposure_ms[3] / 3_600_000,
        "first_two_positions_utc": first_utc.get(2),
        "first_three_positions_utc": first_utc.get(3),
    }


def summarize(stats, candidate, labels, fee, wallet, lots, evidence):
    start, end = utc_window(labels)
    first_ms, end_ms = int(start.timestamp() * 1000), int(end.timestamp() * 1000)
    if (
        stats["strategy_name"] != candidate.name
        or stats["backtest_start_ts"] != first_ms
        or stats["backtest_end_ts"] != end_ms - PARENT_MS
        or stats["pairlist"] != list(PAIRS)
        or stats["timeframe"] != "4h" or stats["timeframe_detail"] != "1h"
        or stats["trading_mode"] != "futures" or stats["margin_mode"] != "isolated"
        or stats["stake_currency"] != "USDT" or not is_close(stats["starting_balance"], wallet)
    ):
        raise ValueError(f"{candidate.name} has unexpected Freqtrade settings or data coverage")
    trades = stats["trades"]
    if len(trades) != stats["total_trades"]:
        raise ValueError(f"{candidate.name} trade count disagrees with the report")
    fees = []
    forced_exits = []
    for trade in trades:
        if (
            trade["pair"] not in PAIRS or trade["is_open"]
            or not first_ms <= trade["open_timestamp"] <= trade["close_timestamp"] < end_ms
            or trade["close_timestamp"] % HOUR_MS != 0
            or not is_close(trade["leverage"], candidate.research_leverage)
            or not is_close(trade["fee_open"], fee) or not is_close(trade["fee_close"], fee)
            or trade["exit_reason"] in {"turtle_unprotected", "turtle_margin_mismatch"}
        ):
            raise ValueError(f"{candidate.name} trade has unexpected fee, leverage, window or risk exit")
        check_margin(trade, candidate, wallet, lots)
        audit_fills(trade)
        funding = trade["funding_fees"] or 0.0
        trade_evidence = evidence[trade["pair"]]
        if not is_close(funding, trade_evidence.funding(trade, trade["close_timestamp"])):
            raise ValueError(f"{candidate.name} funding differs from official settlement rates and mark prices")
        quantity = trade["amount"]
        opened, closed = trade["open_rate"], trade["close_rate"]
        direction = -1 if trade["is_short"] else 1
        fees.append(quantity * (opened * trade["fee_open"] + closed * trade["fee_close"]))
        if not is_close(trade["profit_abs"], direction * quantity * (closed - opened) - fees[-1] + funding):
            raise ValueError(f"{candidate.name} realized P&L does not match fills, trading fees and funding")
        if trade["exit_reason"] == "force_exit":
            forced_exits.append(forced_exit_sensitivity(trade, trade_evidence, labels, end_ms, funding))
    concurrency = audit_concurrency(trades, candidate.portfolio_cap)
    net = stats["final_balance"] - wallet
    ratio = net / wallet
    if (
        not is_close(net, math.fsum(trade["profit_abs"] for trade in trades))
        or not is_close(net, stats["profit_total_abs"]) or not is_close(ratio, stats["profit_total"])
    ):
        raise ValueError(f"{candidate.name} net P&L does not reconcile with the shared wallet")

    closed_dd = stats["max_relative_drawdown"]
    wallet_dd = stats.get("wallet_stats", {}).get("max_relative_drawdown")
    drawdowns = [value for value in (closed_dd, wallet_dd) if value is not None]
    if not drawdowns or any(not math.isfinite(value) or value < 0 for value in drawdowns):
        raise ValueError(f"{candidate.name} has invalid drawdown metrics")
    factor, wins, losses = profit_factor(trades, stats["profit_factor"])
    end_trade_net = net + math.fsum(row["trade_price_net_delta_usdt"] for row in forced_exits)
    end_mark_net = net + math.fsum(row["mark_price_net_delta_usdt"] for row in forced_exits)
    return {
        "name": candidate.name, **asdict(candidate), "window_utc": list(labels),
        "fee_each_side": fee, "starting_balance_usdt": wallet,
        "final_balance_usdt": stats["final_balance"], "net_usdt": net, "net_return_pct": ratio * 100,
        "trades": len(trades), "long_trades": sum(not trade["is_short"] for trade in trades),
        "win_rate_pct": stats["winrate"] * 100, "profit_factor": factor,
        "freqtrade_profit_factor": stats["profit_factor"], "wins": wins, "losses": losses,
        "relative_drawdown_pct": max(drawdowns) * 100, "closed_drawdown_pct": closed_dd * 100,
        "sampled_wallet_drawdown_pct": wallet_dd * 100 if wallet_dd is not None else None,
        "forced_exits": len(forced_exits),
        "window_end_trade_price_net_usdt": end_trade_net,
        "window_end_mark_price_net_usdt": end_mark_net,
        "forced_exit_pricing_sensitivity": forced_exits,
        "liquidations": sum(trade["exit_reason"] == "liquidation" for trade in trades),
        "realized_margin_min_usdt": min((trade["stake_amount"] for trade in trades), default=None),
        "realized_margin_max_usdt": max((trade["stake_amount"] for trade in trades), default=None),
        "trading_fees_usdt": math.fsum(fees),
        "funding_fees_usdt": math.fsum(trade["funding_fees"] or 0.0 for trade in trades),
        **concurrency,
        "per_pair": [
            {"pair": row["key"], "trades": row["trades"], "net_usdt": row["profit_total_abs"]}
            for row in stats["results_per_pair"] if row["key"] in PAIRS
        ],
        "monthly_closed_pnl": [
            {"month": datetime.fromtimestamp(row["date_ts"] / 1000, UTC).strftime("%Y-%m"),
             "trades": row["trades"], "net_usdt": row["profit_abs"]}
            for row in stats.get("periodic_breakdown", {}).get("month", [])
        ],
    }


def run_phase(config, datadir, variants, directory, candidates, labels, fee, env, metadata, wallet, lots, evidence):
    path = run_backtest(config, datadir, variants, directory, candidates, labels, fee, env, metadata)
    results = read_results(path)
    if set(results) != {candidate.name for candidate in candidates}:
        raise ValueError(f"Unexpected strategy set in {path}")
    return [
        summarize(results[candidate.name], candidate, labels, fee, wallet, lots, evidence)
        for candidate in candidates
    ]


def best(scored, eligible):
    return max((row for row in scored if eligible(row)), key=lambda row: row["net_return_pct"])


def write_ranking(path, ranking):
    skip = {"monthly_closed_pnl", "per_pair", "window_utc", "forced_exit_pricing_sensitivity"}
    fields = ["rank", *(name for name in ranking[0] if name not in skip)]
    with path.open("w", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(stream, fields, extrasaction="ignore")
        writer.writeheader()
        for rank, row in enumerate(ranking, start=1):
            writer.writerow({"rank": rank, **row})


def run(args):
    config = args.config.resolve(strict=True)
    datadir = args.datadir.resolve(strict=True)
    config_data = json.loads(config.read_text(encoding="utf-8"))
    wallet = config_data["dry_run_wallet"]
    if (
        config_data.get("strategy") != BASE or config_data.get("dry_run") is not True
        or config_data.get("trading_mode") != "futures" or config_data.get("margin_mode") != "isolated"
        or config_data.get("timeframe") != "4h" or config_data.get("dataformat_ohlcv") != "feather"
        or config_data.get("futures_funding_rate") is not None or config_data.get("stake_currency") != "USDT"
        or config_data.get("max_open_trades") != 3 or config_data.get("position_stacking", False)
        or config_data["exchange"].get("name") != "gate"
        or config_data["exchange"].get("pair_whitelist") != list(PAIRS)
        or wallet != 1000 or any(name.startswith("FREQTRADE__") for name in os.environ)
    ):
        raise ValueError("Expected an isolated Gate BTC, ETH and SOL futures dry-run config with a 1000 USDT wallet")
    if utc_window(HOLDOUT)[1] > datetime.now(UTC):
        raise ValueError("The complete holdout window must be available")
    default_library = ROOT / "target" / "release" / LIBRARY_NAMES[sys.platform]
    library = Path(os.environ.get("RUST_QUANT_LIB", default_library)).resolve(strict=True)
    env = dict(os.environ, RUST_QUANT_LIB=str(library), PYTHONUTF8="1")
    metadata = args.gate_metadata.resolve(strict=True) if args.gate_metadata else None
    lots = contract_lots(metadata)
    base = config.parent / "strategies" / f"{BASE}.py"
    inputs = [
        Path(__file__).resolve(), ROOT / "scripts" / "run_turtle_search.py", ROOT / "scripts" / "run_validation.py",
        config, library, base, *(base.with_name(name) for name in DEPENDENCIES), *audit_history(datadir),
    ]
    if metadata:
        inputs.extend([LAUNCHER, LAUNCHER.with_name("turtle_gate_backtesting.py"), metadata])
    checksums = {str(path): sha256(path) for path in inputs}
    evidence = market_evidence(datadir)
    output = (args.output or ROOT / "target" / "candle-turtle-portfolio" /
              datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")).resolve()
    output.mkdir(parents=True)
    structures = write_variants(base, output / "structures", STRUCTURES)

    def phase(variants, candidates, folder, labels=DEVELOPMENT, fee=FEE):
        for path in variants.parent.glob("*.py"):
            checksums.setdefault(str(path), sha256(path))
        print(f"{folder} {labels[0]}–{labels[1]} UTC | {len(candidates)} 组 | 单边费率 {fee:.3%}", flush=True)
        return run_phase(
            config, datadir, variants, output / folder, candidates, labels, fee, env, metadata, wallet, lots, evidence,
        )

    structure_results = phase(structures, STRUCTURES, "development_structures")
    selected_structure = best(structure_results, lambda result: result["confirmation_mode"] != 0)
    starter = next(candidate for candidate in STRUCTURES if candidate.name == selected_structure["name"])
    sizing = sizing_grid(starter)
    sized_variants = write_variants(base, output / "sizing", sizing)
    sized_results = phase(sized_variants, sizing, "development_sizing")
    ranking = sorted(
        structure_results + sized_results, key=lambda result: result["net_return_pct"], reverse=True,
    )
    selected_result = best(ranking, lambda result: result["confirmation_mode"] != 0)
    best_baseline = best(ranking, lambda result: result["confirmation_mode"] == 0)
    matched_baseline = next(
        row for row in structure_results
        if row["confirmation_mode"] == 0 and row["channel_entry_period"] == starter.channel_entry_period
    )
    write_ranking(output / "development.csv", ranking)
    write_json(output / "development.json", ranking)
    winner = next(candidate for candidate in (*STRUCTURES, *sizing) if candidate.name == selected_result["name"])
    winner_variants = write_variants(base, output / "winner", (winner,))
    write_json(output / "frozen_candidate.json", selected_result)

    # 只有已冻结的获胜配置进入保留窗口，基准组与其他参数不运行样本外。
    holdout = phase(winner_variants, (winner,), "holdout", HOLDOUT)[0]
    stress = phase(winner_variants, (winner,), "holdout_stress", HOLDOUT, STRESS_FEE)[0]
    if any(sha256(Path(path)) != digest for path, digest in checksums.items()):
        raise ValueError("Inputs changed during the portfolio search")
    write_json(output / "manifest.json", {
        "exchange": "gate", "pair_order": PAIRS, "development_utc": DEVELOPMENT, "holdout_utc": HOLDOUT,
        "timeframe": "4h", "detail": "1h", "warmup_candles": STARTUP, "historical_funding": True,
        "development_structure_candidates": len(STRUCTURES), "development_unique_total": len(ranking),
        "fee_each_side": FEE, "stress_fee_each_side": STRESS_FEE,
        "gate_metadata": str(metadata) if metadata else None,
        "gate_quantity_steps_base_coin": {pair: str(lot) for pair, lot in lots.items()},
        "packages": {name: version(name) for name in ("freqtrade", "ccxt", "pandas", "pyarrow")},
        "inputs_sha256": checksums,
    })
    summary = {
        "selected_structure": selected_structure, "development_winner": selected_result,
        "development_best_unconfirmed": best_baseline, "development_channel_unconfirmed": matched_baseline,
        "holdout": holdout, "holdout_stress": stress,
    }
    write_json(output / "summary.json", summary)
    lines = []
    for name in ("development_winner", "development_best_unconfirmed", "holdout", "holdout_stress"):
        row = summary[name]
        factor = row["profit_factor"]
        factor_text = f"{factor:.2f}" if factor is not None else ("无亏损成交" if row["trades"] else "无成交")
        boundary = (
            f"\n  {row['forced_exits']} 笔按末根 4h 开盘价强制平仓，按窗口最后 1h 成交收盘价估值为 "
            f"{row['window_end_trade_price_net_usdt']:+.2f} USDT"
            if row["forced_exits"] else ""
        )
        lines.append(
            f"{name} | {row['name']} | 净收益 {row['net_usdt']:+.2f} USDT ({row['net_return_pct']:+.2f}%) "
            f"| {row['trades']} 笔 | 利润因子 {factor_text} | 报告回撤 {row['relative_drawdown_pct']:.2f}% "
            f"| 实际峰值 {row['peak_positions']} 仓 | 进入第二仓 {row['second_entries']} 次 "
            f"| 进入第三仓 {row['third_entries']} 次{boundary}"
        )
    report = "\n".join(lines) + "\n"
    (output / "summary.txt").write_text(report, encoding="utf-8")
    print(report, end="")
    print(f"结果目录 {output}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=ROOT / "user_data" / "config.candle-turtle.json")
    parser.add_argument("--datadir", type=Path, default=ROOT / "user_data" / "data" / "gate-candle-turtle")
    parser.add_argument("--gate-metadata", type=Path, help="可选 Gate 公开合约和风险档位快照")
    parser.add_argument("--output", type=Path, help="新建的结果目录")
    try:
        run(parser.parse_args())
    except (OSError, ValueError, KeyError, TypeError, zipfile.BadZipFile) as error:
        print(f"组合搜索未完成。{error}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
