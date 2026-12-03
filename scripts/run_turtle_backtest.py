"""运行 RustTurtleFutures 海龟永续极速复利策略回测，并输出海龟加仓与绩效报告。"""

import argparse
import glob
import json
import os
import subprocess
import sys
import zipfile
from datetime import datetime
from pathlib import Path


def parse_args():
    parser = argparse.ArgumentParser(description="Run RustTurtleFutures backtest")
    parser.add_argument("--from", dest="start_date", default="20261001", help="Start date (YYYYMMDD)")
    parser.add_argument("--to", dest="end_date", default="20261101", help="End date (YYYYMMDD)")
    parser.add_argument("--config", default="user_data/config.turtle_futures.json", help="Path to config")
    parser.add_argument("--strategy", default="RustTurtleFutures", help="Strategy name")
    parser.add_argument("--datadir", default="user_data/data/gate-pullback", help="Data directory")
    parser.add_argument("--timeframe-detail", default="1m", help="Detail timeframe")
    return parser.parse_args()


def main():
    args = parse_args()
    project_root = Path(__file__).resolve().parents[1]
    config_path = project_root / args.config
    datadir = project_root / args.datadir
    timerange = f"{args.start_date}-{args.end_date}"

    print("================================================================")
    print("  RustTurtleFutures 海龟永续极速复利量化策略回测系统")
    print("================================================================")
    print(f"策略名称: {args.strategy}")
    print(f"回测周期: {args.start_date} -> {args.end_date}")
    print(f"配置文件: {config_path}")
    print(f"数据目录: {datadir}")
    print(f"细节周期: {args.timeframe_detail}")
    print("----------------------------------------------------------------")

    cmd = [
        sys.executable,
        "-m",
        "freqtrade",
        "backtesting",
        "--config",
        str(config_path),
        "--strategy",
        args.strategy,
        "--timerange",
        timerange,
        "--datadir",
        str(datadir),
    ]
    if args.timeframe_detail and args.timeframe_detail.lower() not in ("none", "false", ""):
        cmd.extend(["--timeframe-detail", args.timeframe_detail])

    result = subprocess.run(cmd, cwd=project_root)
    if result.returncode != 0:
        print(f"Freqtrade backtest failed with return code {result.returncode}")
        sys.exit(result.returncode)

    # 提取并解析回测结果
    backtest_dir = project_root / "user_data" / "backtest_results"
    zip_files = sorted(backtest_dir.glob("backtest-result-*.zip"), key=os.path.getmtime)
    if not zip_files:
        print("未找到回测结果压缩包。")
        return

    latest_zip = zip_files[-1]
    with zipfile.ZipFile(latest_zip, "r") as z:
        json_names = [n for n in z.namelist() if n.endswith(".json") and not n.endswith(".meta.json")]
        if not json_names:
            return
        data = json.loads(z.read(json_names[0]))
        strat_stats = data.get("strategy", {}).get(args.strategy, {})

        print("\n================================================================")
        print("  海龟永续极速复利策略【核心指标统计】")
        print("================================================================")
        total_trades = strat_stats.get("total_trades", 0)
        wins = strat_stats.get("wins", 0)
        losses = strat_stats.get("losses", 0)
        win_rate = (wins / total_trades * 100) if total_trades > 0 else 0.0
        profit_total = strat_stats.get("profit_total_abs", 0.0)
        profit_total_pct = strat_stats.get("profit_total", 0.0) * 100
        max_drawdown = strat_stats.get("max_drawdown_abs", 0.0)
        max_drawdown_pct = strat_stats.get("max_drawdown_account", 0.0) * 100
        sharpe = strat_stats.get("sharpe", 0.0)
        calmar = strat_stats.get("calmar", 0.0)
        profit_factor = strat_stats.get("profit_factor", 0.0)

        print(f"总交易次数:      {total_trades} 笔")
        print(f"胜率 (Win Rate): {win_rate:.2f}% (胜 {wins} / 负 {losses})")
        print(f"净利润 (Total):  {profit_total:+.2f} USDT ({profit_total_pct:+.2f}%)")
        print(f"最大回撤 (MDD):  {max_drawdown:.2f} USDT ({max_drawdown_pct:.2f}%)")
        print(f"盈亏比 (PF):     {profit_factor:.2f}")
        print(f"夏普比率:        {sharpe:.2f}")
        print(f"卡尔玛比率:      {calmar:.2f}")
        print("----------------------------------------------------------------")

        # 检查加仓订单
        trades = strat_stats.get("trades", [])
        pyramided_trades = []
        for t in trades:
            orders = t.get("orders", [])
            if len(orders) > 2:  # 超过 1 entry + 1 exit = 存在加仓
                pyramided_trades.append(t)

        print(f"海龟加仓交易数:  {len(pyramided_trades)} 笔 (在强趋势中实现盈利加仓)")
        for pt in pyramided_trades:
            pair = pt.get("pair")
            p_abs = pt.get("profit_abs", 0.0)
            p_pct = pt.get("profit_ratio", 0.0) * 100
            n_entries = pt.get("nr_of_successful_entries", len(pt.get("orders", [])) - 1)
            print(f"  -> {pair} 加仓至 {n_entries} Units | 最终盈利: {p_abs:+.2f} USDT ({p_pct:+.2f}%)")

        print("----------------------------------------------------------------")
        print("各标的详细表现:")
        results_per_pair = strat_stats.get("results_per_pair", [])
        for r in results_per_pair:
            key = r.get("key")
            trades_count = r.get("trades", 0)
            p_abs = r.get("profit_abs", 0.0)
            p_pct = r.get("profit_ratio", 0.0) * 100
            wr = r.get("winrate", 0.0) * 100
            print(f"  {key:<16} | 交易: {trades_count:2d} 笔 | 胜率: {wr:5.1f}% | 收益: {p_abs:+7.2f} USDT ({p_pct:+6.2f}%)")

        print("================================================================\n")


if __name__ == "__main__":
    main()
