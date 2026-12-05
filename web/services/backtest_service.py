"""读取仓库内已生成的原生 Freqtrade P5 与 7 方案回测审计报表。"""

from __future__ import annotations

import json
import os
import pathlib
from typing import Any

ROOT = pathlib.Path(__file__).resolve().parents[2]
P5_REL = pathlib.Path("turtle-p5-backtest") / "gate-20261203" / "summary.json"
BENCHMARK_REL = pathlib.Path("candle-turtle-portfolio") / "proposals-benchmark" / "benchmark_summary.json"
P0_REL = pathlib.Path("candle-turtle-portfolio") / "gate-20261203" / "summary.json"

P5_SUMMARY = ROOT / "target" / P5_REL
BENCHMARK_SUMMARY = ROOT / "target" / BENCHMARK_REL
P0_SUMMARY = ROOT / "target" / P0_REL


def _candidate_paths(rel: pathlib.Path) -> list[pathlib.Path]:
    paths: list[pathlib.Path] = []
    data_dir = os.environ.get("P5_DATA_DIR", "").strip()
    if data_dir:
        paths.append(pathlib.Path(data_dir) / "backtest_reports" / rel)
    paths.append(ROOT / "target" / rel)
    paths.append(ROOT / "user_data" / "backtest_reports" / rel)
    return paths


def _load_first_json(rel: pathlib.Path) -> dict[str, Any] | None:
    for path in _candidate_paths(rel):
        if not path.exists():
            continue
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            continue
    return None


PROPOSAL_LABELS = {
    "P0_Current_C1_330_120": "P0 现状基线 (330/120 C1 强锁 不复利)",
    "P1_C0_330_120_Fixed": "P1 仅去蜡烛 (330/120 C0 强锁 不复利)",
    "P2_C0_Indep_Vol3_NoCmp": "P2 独立3仓 + 3%波动率定仓 (不复利)",
    "P3_C0_Indep_Vol25_Pyr_NoCmp": "P3 独立3仓 + 2.5%定仓 + 顺势加仓",
    "P4_C0_Indep_Vol3_Cmp": "P4 330/120 独立3仓 + 3%复利",
    "P5_C0_330_60_Vol3_Cmp": "P5 330/60 独立3仓 + 3%复利 (当前启用)",
    "P6_C0_Indep_Vol2_PartTP10N": "P6 330/120 + 2%定仓 + 10N半仓保本",
}


def get_backtest_reports() -> dict[str, Any]:
    p5 = _load_first_json(P5_REL)
    bench = _load_first_json(BENCHMARK_REL)
    p0 = _load_first_json(P0_REL)

    comparison_rows = []
    if bench:
        dev = bench.get("dev_7m", {})
        hold = bench.get("holdout_4m", {})
        full = bench.get("full_11m", {})
        stress = bench.get("full_11m_stress", {})
        for key, label in PROPOSAL_LABELS.items():
            if key not in full:
                continue
            f = full[key]
            d = dev.get(key, {})
            h = hold.get(key, {})
            s = stress.get(key, {})
            dd = float(f.get("dd") or 0.0)
            ret = float(f.get("ret_pct") or 0.0)
            comparison_rows.append({
                "key": key,
                "label": label,
                "is_active": key == "P5_C0_330_60_Vol3_Cmp",
                "dev_ret_pct": round(float(d.get("ret_pct") or 0.0), 2),
                "holdout_ret_pct": round(float(h.get("ret_pct") or 0.0), 2),
                "full_ret_pct": round(ret, 2),
                "end_1h_ret_pct": round(float(f.get("end_1h_ret_pct") or 0.0), 2),
                "stress_ret_pct": round(float(s.get("ret_pct") or 0.0), 2),
                "max_dd_pct": round(dd, 2),
                "return_dd_ratio": round(ret / dd, 2) if dd > 0 else 0.0,
                "trades": int(f.get("trades") or 0),
                "winrate_pct": round(float(f.get("winrate") or 0.0), 1),
                "profit_factor": round(float(f.get("pf") or 0.0), 2),
                "peak_positions": int(f.get("peak_pos") or 0),
            })

    return {
        "p5_windows": p5,
        "p0_baseline": p0,
        "proposal_comparison": comparison_rows,
    }
