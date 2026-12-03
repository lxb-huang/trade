"""运行 RustMultiFutures 多币种趋势轮动永续合约回测，并输出详细绩效指标。"""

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
    parser = argparse.ArgumentParser(description="Run RustMultiFutures backtest")
    parser.add_argument("--from", dest="start_date", default="20261001", help="Start date (YYYYMMDD)")
    parser.add_argument("--to", dest="end_date", default="20261101", help="End date (YYYYMMDD)")
    parser.add_argument("--config", default="user_data/config.multifutures.json", help="Path to config")
    parser.add_argument("--datadir", default="user_data/data/gate-pullback", help="Data directory")
    parser.add_argument("--timeframe-detail", default="1m", help="Detail timeframe")
    return parser.parse_args()


def main():
    args = parse_args()
    project_root = Path(__file__).resolve().parents[1]
    config_path = project_root / args.config
    datadir = project_root / args.datadir
    timerange = f"{args.start_date}-{args.end_date}"

    print(f"================================================================")
    print(f"  RustMultiFutures 多币种横截面趋势轮动永续合约回测系统")
    print(f"================================================================")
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
        "RustMultiFutures",
        "--timerange",
        timerange,
        "--datadir",
        str(datadir),
        "--timeframe-detail",
        args.timeframe_detail,
    ]

    result = subprocess.run(cmd, cwd=project_root)
    if result.returncode != 0:
        print(f"Freqtrade backtest failed with return code {result.returncode}")
        sys.exit(result.returncode)

    # 读取最新的结果压缩包并格式化输出
    results_dir = project_root / "user_data" / "backtest_results"
    zips = sorted(results_dir.glob("backtest-result-*.zip"), key=lambda p: p.stat().st_mtime)
    if not zips:
        print("未找到回测结果文件。")
        return

    latest_zip = zips[-1]
    with zipfile.ZipFile(latest_zip) as z:
        json_files = [n for n in z.namelist() if n.endswith(".json") and not n.endswith(".meta.json")]
        if not json_files:
            return
        with z.open(json_files[0]) as f:
            data = json.load(f)

    strat = data.get("strategy", {}).get("RustMultiFutures", {})
    if not strat:
        return

    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass

    total_profit_abs = strat.get("profit_total_abs", 0.0)
    total_pct = strat.get("profit_total", 0.0) * 100.0

    print("\n================================================================")
    print("                    多币种轮动回测绩效报告                        ")
    print("================================================================")
    print(f"初始本金:          1,000.00 USDT")
    print(f"期末资产:          {1000.0 + strat.get('profit_total_abs', 0.0):.2f} USDT")
    print(f"净收益额:          {strat.get('profit_total_abs', 0.0):+.2f} USDT")
    print(f"净收益率:          {total_pct:+.2f}%")
    print(f"总交易笔数:        {strat.get('total_trades', 0)} 笔")
    print(f"整体胜率:          {strat.get('winrate', 0.0) * 100:.1f}%")
    print(f"盈亏比 (PF):       {strat.get('profit_factor', 0.0):.2f}")
    print(f"最大账户回撤:      {strat.get('max_drawdown_account', 0.0) * 100:.2f}% ({strat.get('max_drawdown_abs', 0.0):.2f} USDT)")
    print(f"夏普比率 (Sharpe): {strat.get('sharpe', 0.0):.2f}")
    print(f"卡玛比率 (Calmar): {strat.get('calmar', 0.0):.2f}")
    print("----------------------------------------------------------------")
    print("各币种贡献明细:")
    print(f"{'币种交易对':<18} | {'交易数':<6} | {'胜率':<8} | {'净利润 (USDT)':<14} | {'收益率':<8} | {'最大回撤':<8}")
    print("-" * 75)
    for p in strat.get("results_per_pair", []):
        key = p.get("key", "")
        if key == "TOTAL":
            continue
        tr = p.get("trades", 0)
        wr = p.get("winrate", 0.0) * 100
        pr = p.get("profit_total_abs", 0.0)
        pct = p.get("profit_total_pct", 0.0)
        mdd = p.get("max_drawdown_account", 0.0) * 100
        print(f"{key:<18} | {tr:<6d} | {wr:<7.1f}% | {pr:<+14.2f} | {pct:<+7.2f}% | {mdd:<7.2f}%")
    print("================================================================\n")


if __name__ == "__main__":
    main()
