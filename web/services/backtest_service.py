"""回测审计报表、PostgreSQL `backtest_runs` 历史归档库与云端原生 Freqtrade 异步回测执行服务。"""

from __future__ import annotations

import datetime
import json
import math
import os
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import uuid
import zipfile
from collections import defaultdict
from typing import Any

from pydantic import BaseModel, Field, model_validator
from sqlalchemy import text

from web.services.trade_service import _get_sa_engine, resolve_db_url

ROOT = pathlib.Path(__file__).resolve().parents[2]
DATA_DIR = pathlib.Path(os.environ.get("P5_DATA_DIR") or (ROOT / "user_data"))
P5_REL = pathlib.Path("turtle-p5-backtest") / "gate-20261203" / "summary.json"
BENCHMARK_REL = pathlib.Path("candle-turtle-portfolio") / "proposals-benchmark" / "benchmark_summary.json"
P0_REL = pathlib.Path("candle-turtle-portfolio") / "gate-20261203" / "summary.json"

P5_SUMMARY = ROOT / "target" / P5_REL
BENCHMARK_SUMMARY = ROOT / "target" / BENCHMARK_REL
P0_SUMMARY = ROOT / "target" / P0_REL

PAIRS = ("BTC/USDT:USDT", "ETH/USDT:USDT", "SOL/USDT:USDT")
TZ_CN = datetime.timezone(datetime.timedelta(hours=8))
_DATE_RE = re.compile(r"^\d{8}$")

_schema_initialized: set[str] = set()
_schema_lock = threading.Lock()
_runner_lock = threading.Lock()
_active_run_id: int | None = None

PROPOSAL_LABELS = {
    "P0_Current_C1_330_120": "P0 现状基线 (330/120 C1 强锁 不复利)",
    "P1_C0_330_120_Fixed": "P1 仅去蜡烛 (330/120 C0 强锁 不复利)",
    "P2_C0_Indep_Vol3_NoCmp": "P2 独立3仓 + 3%波动率定仓 (不复利)",
    "P3_C0_Indep_Vol25_Pyr_NoCmp": "P3 独立3仓 + 2.5%定仓 + 顺势加仓",
    "P4_C0_Indep_Vol3_Cmp": "P4 330/120 独立3仓 + 3%复利",
    "P5_C0_330_60_Vol3_Cmp": "P5 330/60 独立3仓 + 3%复利 (当前启用)",
    "P6_C0_Indep_Vol2_PartTP10N": "P6 330/120 + 2%定仓 + 10N半仓保本",
}

PROPOSAL_PARAMS: dict[str, dict[str, Any]] = {
    "P0_Current_C1_330_120": {
        "channel_entry_period": 330, "channel_exit_period": 120, "portfolio_cap": 3,
        "risk_fraction": 0.0, "research_leverage": 5.0, "compound_wallet": False, "candle_filter": "C1",
    },
    "P1_C0_330_120_Fixed": {
        "channel_entry_period": 330, "channel_exit_period": 120, "portfolio_cap": 3,
        "risk_fraction": 0.0, "research_leverage": 5.0, "compound_wallet": False, "candle_filter": "C0",
    },
    "P2_C0_Indep_Vol3_NoCmp": {
        "channel_entry_period": 330, "channel_exit_period": 120, "portfolio_cap": 3,
        "risk_fraction": 0.03, "max_notional_fraction": 1.2, "max_total_notional_fraction": 3.0,
        "research_leverage": 5.0, "compound_wallet": False, "candle_filter": "C0",
    },
    "P3_C0_Indep_Vol25_Pyr_NoCmp": {
        "channel_entry_period": 330, "channel_exit_period": 120, "portfolio_cap": 3,
        "risk_fraction": 0.025, "research_leverage": 5.0, "compound_wallet": False, "pyramiding": True,
    },
    "P4_C0_Indep_Vol3_Cmp": {
        "channel_entry_period": 330, "channel_exit_period": 120, "portfolio_cap": 3,
        "risk_fraction": 0.03, "max_notional_fraction": 1.2, "max_total_notional_fraction": 3.0,
        "research_leverage": 5.0, "compound_wallet": True, "candle_filter": "C0",
    },
    "P5_C0_330_60_Vol3_Cmp": {
        "channel_entry_period": 330, "channel_exit_period": 60, "portfolio_cap": 3,
        "risk_fraction": 0.03, "max_notional_fraction": 1.2, "max_total_notional_fraction": 3.0,
        "research_leverage": 5.0, "compound_wallet": True, "candle_filter": "C0",
    },
    "P6_C0_Indep_Vol2_PartTP10N": {
        "channel_entry_period": 330, "channel_exit_period": 120, "portfolio_cap": 3,
        "risk_fraction": 0.02, "research_leverage": 5.0, "compound_wallet": False, "partial_tp_10n": True,
    },
}


class BacktestRunCreateRequest(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    strategy: str = Field(default="RustTurtlePortfolioP5", min_length=1, max_length=80)
    start_date: str = Field(default="20260101")
    end_date: str = Field(default="20261201")
    channel_entry_period: int = Field(default=330, ge=20, le=359)
    channel_exit_period: int = Field(default=60, ge=5, le=359)
    portfolio_cap: int = Field(default=3, ge=1, le=3)
    risk_fraction: float = Field(default=0.03, gt=0.001, le=0.10)
    max_notional_fraction: float = Field(default=1.2, gt=0.1, le=2.5)
    max_total_notional_fraction: float = Field(default=3.0, gt=0.1, le=5.0)
    research_leverage: float = Field(default=5.0, ge=1.0, le=10.0)
    compound_wallet: bool = True
    fee: float = Field(default=0.00075, ge=0.0001, le=0.005)
    starting_balance: float = Field(default=1000.0, ge=100.0, le=1_000_000.0)
    auto_download_data: bool = True
    notes: str = Field(default="", max_length=300)

    @model_validator(mode="after")
    def validate_fields(self) -> "BacktestRunCreateRequest":
        if self.strategy != "RustTurtlePortfolioP5":
            raise ValueError("当前云端回测仅支持 RustTurtlePortfolioP5 策略。")
        if not _DATE_RE.match(self.start_date) or not _DATE_RE.match(self.end_date):
            raise ValueError("日期格式必须为 YYYYMMDD，例如 20260101。")
        try:
            d1 = datetime.datetime.strptime(self.start_date, "%Y%m%d")
            d2 = datetime.datetime.strptime(self.end_date, "%Y%m%d")
        except ValueError as exc:
            raise ValueError("无效的日期值。") from exc
        if d2 <= d1:
            raise ValueError("结束日期必须晚于开始日期。")
        if (d2 - d1).days > 1830:
            raise ValueError("单次回测跨度不能超过 5 年（1830 天）。")
        if self.channel_exit_period > self.channel_entry_period:
            raise ValueError("退出通道周期不得大于入场通道周期。")
        if self.max_notional_fraction > self.max_total_notional_fraction:
            raise ValueError("单笔名义上限不得大于组合总名义上限。")
        return self


def _now_str() -> str:
    return datetime.datetime.now(TZ_CN).strftime("%Y-%m-%d %H:%M:%S")


def _resolve_python_exe() -> pathlib.Path:
    for candidate in (ROOT / ".venv" / "bin" / "python", ROOT / ".venv" / "Scripts" / "python.exe"):
        if candidate.exists():
            return candidate
    return pathlib.Path(sys.executable)


def _is_postgres(db_url: str) -> bool:
    return db_url.startswith("postgresql") or db_url.startswith("postgres")


def _parse_json_field(val: Any) -> Any:
    if val is None:
        return {}
    if isinstance(val, (dict, list)):
        return val
    if isinstance(val, str):
        try:
            return json.loads(val)
        except Exception:
            return {}
    return {}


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


def _ensure_sqlite_parent(db_url: str) -> None:
    if db_url.startswith("sqlite:///"):
        raw = db_url[len("sqlite:///"):]
        p = pathlib.Path(raw)
        if not p.is_absolute():
            p = ROOT / p
        p.parent.mkdir(parents=True, exist_ok=True)


def ensure_backtest_schema_and_seed(db_url: str | None = None) -> str:
    """确保 `backtest_runs` 表存在，并幂等导入 7 方案审计基准到数据库（支持 PostgreSQL JSONB 与 SQLite）。"""
    resolved = db_url or resolve_db_url()
    with _schema_lock:
        if resolved in _schema_initialized:
            return resolved
        _ensure_sqlite_parent(resolved)
        eng = _get_sa_engine(resolved)
        is_pg = _is_postgres(resolved)
        ddl = (
            """
            CREATE TABLE IF NOT EXISTS backtest_runs (
                id SERIAL PRIMARY KEY,
                run_key VARCHAR(128) UNIQUE NOT NULL,
                name VARCHAR(160) NOT NULL,
                strategy VARCHAR(80) NOT NULL,
                exchange VARCHAR(32) NOT NULL DEFAULT 'gate',
                timeframe VARCHAR(16) NOT NULL DEFAULT '4h',
                timerange VARCHAR(32) NOT NULL,
                source VARCHAR(32) NOT NULL DEFAULT 'dashboard_run',
                status VARCHAR(24) NOT NULL DEFAULT 'completed',
                params_json JSONB NOT NULL DEFAULT '{}'::jsonb,
                net_return_pct DOUBLE PRECISION,
                net_usdt DOUBLE PRECISION,
                max_dd_pct DOUBLE PRECISION,
                return_dd_ratio DOUBLE PRECISION,
                profit_factor DOUBLE PRECISION,
                win_rate_pct DOUBLE PRECISION,
                trades_count INTEGER,
                peak_positions INTEGER,
                detail_json JSONB NOT NULL DEFAULT '{}'::jsonb,
                error_message TEXT,
                notes TEXT,
                created_by VARCHAR(64) NOT NULL DEFAULT 'system',
                created_at VARCHAR(32) NOT NULL,
                finished_at VARCHAR(32),
                duration_sec DOUBLE PRECISION
            )
            """
            if is_pg
            else """
            CREATE TABLE IF NOT EXISTS backtest_runs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                run_key TEXT UNIQUE NOT NULL,
                name TEXT NOT NULL,
                strategy TEXT NOT NULL,
                exchange TEXT NOT NULL DEFAULT 'gate',
                timeframe TEXT NOT NULL DEFAULT '4h',
                timerange TEXT NOT NULL,
                source TEXT NOT NULL DEFAULT 'dashboard_run',
                status TEXT NOT NULL DEFAULT 'completed',
                params_json TEXT NOT NULL DEFAULT '{}',
                net_return_pct REAL,
                net_usdt REAL,
                max_dd_pct REAL,
                return_dd_ratio REAL,
                profit_factor REAL,
                win_rate_pct REAL,
                trades_count INTEGER,
                peak_positions INTEGER,
                detail_json TEXT NOT NULL DEFAULT '{}',
                error_message TEXT,
                notes TEXT,
                created_by TEXT NOT NULL DEFAULT 'system',
                created_at TEXT NOT NULL,
                finished_at TEXT,
                duration_sec REAL
            )
            """
        )
        with eng.begin() as conn:
            conn.execute(text(ddl))
            conn.execute(
                text(
                    "CREATE INDEX IF NOT EXISTS idx_backtest_runs_strategy_created "
                    "ON backtest_runs (strategy, created_at DESC)"
                )
            )
            conn.execute(
                text("CREATE INDEX IF NOT EXISTS idx_backtest_runs_status ON backtest_runs (status)")
            )
            # 若上次容器重启时有未完成任务，标记为已中断，防止死锁显示
            conn.execute(
                text(
                    "UPDATE backtest_runs SET status = 'failed', "
                    "error_message = COALESCE(error_message, '服务重启导致回测任务中断，请重新发起'), "
                    "finished_at = COALESCE(finished_at, :now) "
                    "WHERE status = 'running'"
                ),
                {"now": _now_str()},
            )

        _seed_baseline_runs(resolved)
        _schema_initialized.add(resolved)
        return resolved


def _seed_baseline_runs(db_url: str) -> None:
    bench = _load_first_json(BENCHMARK_REL)
    p5_windows = _load_first_json(P5_REL) or {}
    if not bench:
        return

    dev = bench.get("dev_7m", {})
    hold = bench.get("holdout_4m", {})
    full = bench.get("full_11m", {})
    stress = bench.get("full_11m_stress", {})
    is_pg = _is_postgres(db_url)
    eng = _get_sa_engine(db_url)

    insert_sql = (
        """
        INSERT INTO backtest_runs (
            run_key, name, strategy, exchange, timeframe, timerange, source, status,
            params_json, net_return_pct, net_usdt, max_dd_pct, return_dd_ratio,
            profit_factor, win_rate_pct, trades_count, peak_positions,
            detail_json, notes, created_by, created_at, finished_at, duration_sec
        ) VALUES (
            :run_key, :name, :strategy, 'gate', '4h', '20260101-20261201', 'seed_baseline', 'completed',
            CAST(:params_json AS jsonb), :net_return_pct, :net_usdt, :max_dd_pct, :return_dd_ratio,
            :profit_factor, :win_rate_pct, :trades_count, :peak_positions,
            CAST(:detail_json AS jsonb), :notes, 'system', :created_at, :finished_at, 0.0
        ) ON CONFLICT (run_key) DO NOTHING
        """
        if is_pg
        else """
        INSERT OR IGNORE INTO backtest_runs (
            run_key, name, strategy, exchange, timeframe, timerange, source, status,
            params_json, net_return_pct, net_usdt, max_dd_pct, return_dd_ratio,
            profit_factor, win_rate_pct, trades_count, peak_positions,
            detail_json, notes, created_by, created_at, finished_at, duration_sec
        ) VALUES (
            :run_key, :name, :strategy, 'gate', '4h', '20260101-20261201', 'seed_baseline', 'completed',
            :params_json, :net_return_pct, :net_usdt, :max_dd_pct, :return_dd_ratio,
            :profit_factor, :win_rate_pct, :trades_count, :peak_positions,
            :detail_json, :notes, 'system', :created_at, :finished_at, 0.0
        )
        """
    )

    p5_full = p5_windows.get("full_2026") or {}
    with eng.begin() as conn:
        for idx, (key, label) in enumerate(PROPOSAL_LABELS.items()):
            if key not in full:
                continue
            f = full[key]
            d = dev.get(key, {})
            h = hold.get(key, {})
            s = stress.get(key, {})
            ret = round(float(f.get("ret_pct") or 0.0), 2)
            dd = round(float(f.get("dd") or 0.0), 2)
            is_p5 = key == "P5_C0_330_60_Vol3_Cmp"
            net_usdt = round(float(p5_full.get("net_usdt") if is_p5 and p5_full.get("net_usdt") is not None else ret * 10.0), 2)
            detail: dict[str, Any] = {
                "proposal_key": key,
                "dev_ret_pct": round(float(d.get("ret_pct") or 0.0), 2),
                "holdout_ret_pct": round(float(h.get("ret_pct") or 0.0), 2),
                "stress_ret_pct": round(float(s.get("ret_pct") or 0.0), 2),
                "end_1h_ret_pct": round(float(f.get("end_1h_ret_pct") or 0.0), 2),
            }
            if is_p5 and p5_full:
                detail["monthly_closed_pnl"] = p5_full.get("monthly_closed_pnl", [])
                detail["per_pair"] = p5_full.get("per_pair", [])
                detail["trading_fees_usdt"] = round(float(p5_full.get("trading_fees_usdt") or 0.0), 2)
                detail["funding_fees_usdt"] = round(float(p5_full.get("funding_fees_usdt") or 0.0), 2)
                detail["windows"] = {
                    w: {
                        "net_return_pct": round(float(v.get("net_return_pct") or 0.0), 2),
                        "relative_drawdown_pct": round(float(v.get("relative_drawdown_pct") or 0.0), 2),
                        "trades": int(v.get("trades") or 0),
                    }
                    for w, v in p5_windows.items()
                    if isinstance(v, dict)
                }

            params = {
                **PROPOSAL_PARAMS.get(key, {}),
                "fee": 0.00075,
                "starting_balance": 1000.0,
            }
            ts = f"2026-12-03 15:46:{idx:02d}"
            conn.execute(
                text(insert_sql),
                {
                    "run_key": f"seed:{key}:20260101-20261201",
                    "name": label,
                    "strategy": "RustTurtlePortfolioP5" if is_p5 else "RustCandleTurtlePortfolio",
                    "params_json": json.dumps(params, ensure_ascii=False),
                    "net_return_pct": ret,
                    "net_usdt": net_usdt,
                    "max_dd_pct": dd,
                    "return_dd_ratio": round(ret / dd, 2) if dd > 0 else 0.0,
                    "profit_factor": round(float(f.get("pf") or 0.0), 2),
                    "win_rate_pct": round(float(f.get("winrate") or 0.0), 1),
                    "trades_count": int(f.get("trades") or 0),
                    "peak_positions": int(f.get("peak_pos") or 0),
                    "detail_json": json.dumps(detail, ensure_ascii=False),
                    "notes": "2026 Gate BTC/ETH/SOL 原生 Freqtrade 审计基准",
                    "created_at": ts,
                    "finished_at": ts,
                },
            )


def _serialize_run(row: dict[str, Any], include_detail: bool = False) -> dict[str, Any]:
    detail = _parse_json_field(row.get("detail_json"))
    item: dict[str, Any] = {
        "id": int(row["id"]),
        "run_key": row["run_key"],
        "name": row["name"],
        "strategy": row["strategy"],
        "exchange": row["exchange"],
        "timeframe": row["timeframe"],
        "timerange": row["timerange"],
        "source": row["source"],
        "status": row["status"],
        "params": _parse_json_field(row.get("params_json")),
        "net_return_pct": row.get("net_return_pct"),
        "net_usdt": row.get("net_usdt"),
        "max_dd_pct": row.get("max_dd_pct"),
        "return_dd_ratio": row.get("return_dd_ratio"),
        "profit_factor": row.get("profit_factor"),
        "win_rate_pct": row.get("win_rate_pct"),
        "trades_count": row.get("trades_count"),
        "peak_positions": row.get("peak_positions"),
        "error_message": row.get("error_message"),
        "notes": row.get("notes") or "",
        "created_by": row.get("created_by") or "system",
        "created_at": row.get("created_at"),
        "finished_at": row.get("finished_at"),
        "duration_sec": row.get("duration_sec"),
        "has_charts": bool(detail.get("monthly_closed_pnl") or detail.get("per_pair")),
    }
    if include_detail:
        item["detail"] = detail
    return item


def list_backtest_runs(
    strategy: str = "",
    status: str = "",
    keyword: str = "",
    limit: int = 100,
    db_url: str | None = None,
) -> dict[str, Any]:
    resolved = ensure_backtest_schema_and_seed(db_url)
    eng = _get_sa_engine(resolved)
    clauses: list[str] = []
    bind: dict[str, Any] = {"limit": max(1, min(int(limit), 200))}
    if strategy.strip():
        clauses.append("strategy = :strategy")
        bind["strategy"] = strategy.strip()
    if status.strip():
        clauses.append("status = :status")
        bind["status"] = status.strip()
    if keyword.strip():
        clauses.append("(LOWER(name) LIKE :kw OR LOWER(timerange) LIKE :kw OR LOWER(COALESCE(notes, '')) LIKE :kw)")
        bind["kw"] = f"%{keyword.strip().lower()}%"

    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    sql = f"SELECT * FROM backtest_runs {where_sql} ORDER BY id DESC LIMIT :limit"
    with eng.connect() as conn:
        rows = [dict(r) for r in conn.execute(text(sql), bind).mappings().all()]
        total = int(conn.execute(text(f"SELECT COUNT(*) FROM backtest_runs {where_sql}"), bind).scalar() or 0)
        running_row = conn.execute(
            text("SELECT id FROM backtest_runs WHERE status = 'running' ORDER BY id DESC LIMIT 1")
        ).fetchone()
    return {
        "storage_backend": "postgresql" if _is_postgres(resolved) else "sqlite",
        "total": total,
        "running_id": int(running_row[0]) if running_row else _active_run_id,
        "items": [_serialize_run(r, include_detail=False) for r in rows],
    }


def get_backtest_run_detail(run_id: int, db_url: str | None = None) -> dict[str, Any] | None:
    resolved = ensure_backtest_schema_and_seed(db_url)
    eng = _get_sa_engine(resolved)
    with eng.connect() as conn:
        row = conn.execute(
            text("SELECT * FROM backtest_runs WHERE id = :id"),
            {"id": int(run_id)},
        ).mappings().first()
    if not row:
        return None
    return _serialize_run(dict(row), include_detail=True)


def delete_backtest_run(run_id: int, db_url: str | None = None) -> dict[str, Any]:
    resolved = ensure_backtest_schema_and_seed(db_url)
    eng = _get_sa_engine(resolved)
    with eng.begin() as conn:
        row = conn.execute(
            text("SELECT id, status, source, name FROM backtest_runs WHERE id = :id"),
            {"id": int(run_id)},
        ).mappings().first()
        if not row:
            raise KeyError(f"回测记录 #{run_id} 不存在")
        if row["status"] == "running":
            raise ValueError("运行中的回测任务不可删除，请等待其完成。")
        if row["source"] == "seed_baseline":
            raise ValueError("系统预置审计基准记录不可删除，以便长期对照参考。")
        conn.execute(text("DELETE FROM backtest_runs WHERE id = :id"), {"id": int(run_id)})
    return {"ok": True, "deleted_id": int(run_id), "name": row["name"]}


def _compute_peak_positions(trades: list[dict[str, Any]]) -> int:
    events: list[tuple[int, int]] = []
    for t in trades:
        o = int(t.get("open_timestamp") or 0)
        c = int(t.get("close_timestamp") or 0)
        if o > 0:
            events.append((o, 1))
        if c > 0:
            events.append((c, -1))
    events.sort(key=lambda item: (item[0], item[1]))
    cur = 0
    peak = 0
    for _, delta in events:
        cur += delta
        if cur > peak:
            peak = cur
    return peak


def _read_freqtrade_zip_stats(zip_path: pathlib.Path, strategy_name: str) -> dict[str, Any]:
    with zipfile.ZipFile(zip_path) as archive:
        names = set(archive.namelist())
        matches = [
            f"{stem}.json"
            for name in names
            if (stem := name.removesuffix("_config.json")) != name and f"{stem}.json" in names
        ]
        if len(matches) != 1:
            raise ValueError(f"回测压缩包内未找到唯一结果 JSON: {zip_path.name}")
        with archive.open(matches[0]) as stream:
            data = json.load(stream)
    strat_map = data.get("strategy", {})
    if strategy_name in strat_map:
        return strat_map[strategy_name]
    if strat_map:
        return next(iter(strat_map.values()))
    raise ValueError("Freqtrade 回测结果中缺少 strategy 统计段")


def _summarize_freqtrade_stats(stats: dict[str, Any], starting_balance: float) -> tuple[dict[str, Any], dict[str, Any]]:
    trades = stats.get("trades") or []
    final_balance = float(stats.get("final_balance") or starting_balance)
    net_usdt = float(stats.get("profit_total_abs") if stats.get("profit_total_abs") is not None else (final_balance - starting_balance))
    net_ret_pct = float(stats.get("profit_total") or 0.0) * 100.0
    closed_dd = float(stats.get("max_relative_drawdown") or 0.0)
    wallet_dd = stats.get("wallet_stats", {}).get("max_relative_drawdown")
    drawdowns = [v for v in (closed_dd, float(wallet_dd) if wallet_dd is not None else None) if v is not None]
    max_dd_pct = max(drawdowns) * 100.0 if drawdowns else 0.0
    ret_dd_ratio = round(net_ret_pct / max_dd_pct, 2) if max_dd_pct > 0 else 0.0

    wins = sum(1 for t in trades if float(t.get("profit_abs") or 0.0) > 0)
    losses = sum(1 for t in trades if float(t.get("profit_abs") or 0.0) <= 0)
    gross_win = math.fsum(float(t.get("profit_abs") or 0.0) for t in trades if float(t.get("profit_abs") or 0.0) > 0)
    gross_loss = abs(math.fsum(float(t.get("profit_abs") or 0.0) for t in trades if float(t.get("profit_abs") or 0.0) <= 0))
    pf = round(gross_win / gross_loss, 2) if gross_loss > 0 else round(float(stats.get("profit_factor") or 0.0), 2)
    win_rate = round(float(stats.get("winrate") or 0.0) * 100.0, 1)
    peak_pos = _compute_peak_positions(trades)

    per_pair = [
        {
            "pair": row["key"],
            "trades": int(row.get("trades") or 0),
            "net_usdt": round(float(row.get("profit_total_abs") or 0.0), 2),
            "win_rate_pct": round(float(row.get("winrate") or 0.0) * 100.0, 1),
        }
        for row in stats.get("results_per_pair", [])
        if row.get("key") in PAIRS
    ]

    monthly_closed_pnl = []
    for row in stats.get("periodic_breakdown", {}).get("month", []):
        ts = row.get("date_ts")
        month_str = (
            datetime.datetime.fromtimestamp(ts / 1000.0, datetime.timezone.utc).strftime("%Y-%m")
            if ts
            else str(row.get("date", ""))[:7]
        )
        monthly_closed_pnl.append({
            "month": month_str,
            "trades": int(row.get("trades") or 0),
            "net_usdt": round(float(row.get("profit_abs") or 0.0), 2),
        })
    if not monthly_closed_pnl and trades:
        by_month: dict[str, list[float]] = defaultdict(list)
        for t in trades:
            m = str(t.get("close_date") or "")[:7]
            if m:
                by_month[m].append(float(t.get("profit_abs") or 0.0))
        for m in sorted(by_month):
            vals = by_month[m]
            monthly_closed_pnl.append({"month": m, "trades": len(vals), "net_usdt": round(math.fsum(vals), 2)})

    trading_fees = math.fsum(
        float(t.get("amount") or 0.0)
        * (
            float(t.get("open_rate") or 0.0) * float(t.get("fee_open") or 0.0)
            + float(t.get("close_rate") or 0.0) * float(t.get("fee_close") or 0.0)
        )
        for t in trades
    )
    funding_fees = math.fsum(float(t.get("funding_fees") or 0.0) for t in trades)

    trades_preview = [
        {
            "pair": t.get("pair"),
            "side": "SHORT" if t.get("is_short") else "LONG",
            "open_date": str(t.get("open_date") or "")[:19],
            "close_date": str(t.get("close_date") or "")[:19],
            "open_rate": round(float(t.get("open_rate") or 0.0), 4),
            "close_rate": round(float(t.get("close_rate") or 0.0), 4),
            "stake_amount": round(float(t.get("stake_amount") or 0.0), 2),
            "profit_abs": round(float(t.get("profit_abs") or 0.0), 2),
            "profit_pct": round(float(t.get("profit_ratio") or 0.0) * 100.0, 2),
            "exit_reason": t.get("exit_reason") or "",
        }
        for t in trades[-200:]
    ]

    metrics = {
        "net_return_pct": round(net_ret_pct, 2),
        "net_usdt": round(net_usdt, 2),
        "max_dd_pct": round(max_dd_pct, 2),
        "return_dd_ratio": ret_dd_ratio,
        "profit_factor": pf,
        "win_rate_pct": win_rate,
        "trades_count": len(trades),
        "peak_positions": peak_pos,
    }
    detail = {
        "starting_balance_usdt": starting_balance,
        "final_balance_usdt": round(final_balance, 2),
        "wins": wins,
        "losses": losses,
        "trading_fees_usdt": round(trading_fees, 2),
        "funding_fees_usdt": round(funding_fees, 2),
        "per_pair": per_pair,
        "monthly_closed_pnl": monthly_closed_pnl,
        "trades_preview": trades_preview,
    }
    return metrics, detail


def _resolve_backtest_datadir() -> pathlib.Path:
    env_dir = os.environ.get("P5_DATA_DIR", "").strip()
    if env_dir:
        d = pathlib.Path(env_dir) / "data"
        d.mkdir(parents=True, exist_ok=True)
        return d
    d = ROOT / "user_data" / "data"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _update_run_result(
    db_url: str,
    run_id: int,
    status: str,
    metrics: dict[str, Any] | None = None,
    detail: dict[str, Any] | None = None,
    error_message: str | None = None,
    duration_sec: float = 0.0,
) -> None:
    eng = _get_sa_engine(db_url)
    is_pg = _is_postgres(db_url)
    m = metrics or {}
    detail_str = json.dumps(detail or {}, ensure_ascii=False)
    detail_expr = "CAST(:detail_json AS jsonb)" if is_pg else ":detail_json"
    sql = f"""
        UPDATE backtest_runs SET
            status = :status,
            net_return_pct = :net_return_pct,
            net_usdt = :net_usdt,
            max_dd_pct = :max_dd_pct,
            return_dd_ratio = :return_dd_ratio,
            profit_factor = :profit_factor,
            win_rate_pct = :win_rate_pct,
            trades_count = :trades_count,
            peak_positions = :peak_positions,
            detail_json = {detail_expr},
            error_message = :error_message,
            finished_at = :finished_at,
            duration_sec = :duration_sec
        WHERE id = :id
    """
    with eng.begin() as conn:
        conn.execute(
            text(sql),
            {
                "id": int(run_id),
                "status": status,
                "net_return_pct": m.get("net_return_pct"),
                "net_usdt": m.get("net_usdt"),
                "max_dd_pct": m.get("max_dd_pct"),
                "return_dd_ratio": m.get("return_dd_ratio"),
                "profit_factor": m.get("profit_factor"),
                "win_rate_pct": m.get("win_rate_pct"),
                "trades_count": m.get("trades_count"),
                "peak_positions": m.get("peak_positions"),
                "detail_json": detail_str,
                "error_message": error_message,
                "finished_at": _now_str(),
                "duration_sec": round(duration_sec, 2),
            },
        )


def _execute_backtest_worker(run_id: int, req: BacktestRunCreateRequest, db_url: str) -> None:
    global _active_run_id
    t0 = time.perf_counter()
    log_lines: list[str] = []
    tmp_root = pathlib.Path(tempfile.mkdtemp(prefix=f"p5-bt-{run_id}-"))
    try:
        base_cfg_path = DATA_DIR / "config.turtle-p5.json"
        if not base_cfg_path.exists():
            base_cfg_path = ROOT / "user_data" / "config.turtle-p5.json"
        cfg = json.loads(base_cfg_path.read_text(encoding="utf-8"))
        cfg["dry_run"] = True
        cfg["dry_run_wallet"] = float(req.starting_balance)
        cfg["fee"] = float(req.fee)
        cfg["turtle_p5"] = {
            "channel_entry_period": req.channel_entry_period,
            "channel_exit_period": req.channel_exit_period,
            "portfolio_cap": req.portfolio_cap,
            "risk_fraction": req.risk_fraction,
            "max_notional_fraction": req.max_notional_fraction,
            "max_total_notional_fraction": req.max_total_notional_fraction,
            "research_leverage": req.research_leverage,
            "compound_wallet": req.compound_wallet,
        }
        cfg.pop("db_url", None)

        tmp_cfg = tmp_root / "config.backtest.json"
        tmp_cfg.write_text(json.dumps(cfg, indent=2, ensure_ascii=False), encoding="utf-8")
        out_dir = tmp_root / "results"
        out_dir.mkdir(parents=True, exist_ok=True)
        datadir = _resolve_backtest_datadir()

        py = str(_resolve_python_exe())
        env = dict(os.environ, PYTHONUTF8="1")
        nice_prefix = ["nice", "-n", "10"] if (os.name != "nt" and shutil.which("nice")) else []

        # 自动补全 Gate 4h + 1h 历史数据（提前 70 天以满足 360 根 4h 预热窗口）
        if req.auto_download_data:
            start_dt = datetime.datetime.strptime(req.start_date, "%Y%m%d")
            warmup_start = (start_dt - datetime.timedelta(days=70)).strftime("%Y%m%d")
            dl_cmd = nice_prefix + [
                py, "-m", "freqtrade", "download-data",
                "--config", str(tmp_cfg),
                "--datadir", str(datadir),
                "--timerange", f"{warmup_start}-{req.end_date}",
                "--timeframes", "4h", "1h",
                "--trading-mode", "futures",
                "--prepend",
            ]
            dl_res = subprocess.run(dl_cmd, cwd=str(ROOT), env=env, capture_output=True, text=True, timeout=600)
            dl_out = ((dl_res.stdout or "") + "\n" + (dl_res.stderr or "")).splitlines()
            log_lines.extend(dl_out[-15:])
            if dl_res.returncode != 0:
                raise RuntimeError(f"Gate 历史 K 线下载失败 (exit={dl_res.returncode}): " + " | ".join(dl_out[-3:]))

        bt_cmd = nice_prefix + [
            py, "-m", "freqtrade", "backtesting",
            "--config", str(tmp_cfg),
            "--datadir", str(datadir),
            "--strategy-path", str(ROOT / "user_data" / "strategies"),
            "--strategy", req.strategy,
            "--timerange", f"{req.start_date}-{req.end_date}",
            "--timeframe", "4h",
            "--timeframe-detail", "1h",
            "--fee", str(req.fee),
            "--enable-protections",
            "--cache", "none",
            "--export", "trades",
            "--backtest-directory", str(out_dir),
            "--no-color",
        ]
        bt_res = subprocess.run(bt_cmd, cwd=str(ROOT), env=env, capture_output=True, text=True, timeout=900)
        bt_out = ((bt_res.stdout or "") + "\n" + (bt_res.stderr or "")).splitlines()
        log_lines.extend(bt_out[-25:])
        if bt_res.returncode != 0:
            raise RuntimeError(f"Freqtrade 原生回测失败 (exit={bt_res.returncode}): " + " | ".join(bt_out[-4:]))

        zips = sorted(out_dir.glob("backtest-result-*.zip"), key=lambda p: p.stat().st_mtime)
        if not zips:
            raise RuntimeError("Freqtrade 未生成回测结果压缩包，请检查数据时间范围是否覆盖。")

        stats = _read_freqtrade_zip_stats(zips[-1], req.strategy)
        metrics, detail = _summarize_freqtrade_stats(stats, req.starting_balance)
        detail["log_tail"] = log_lines[-25:]
        _update_run_result(
            db_url=db_url,
            run_id=run_id,
            status="completed",
            metrics=metrics,
            detail=detail,
            duration_sec=time.perf_counter() - t0,
        )
    except Exception as exc:
        _update_run_result(
            db_url=db_url,
            run_id=run_id,
            status="failed",
            detail={"log_tail": log_lines[-25:]},
            error_message=str(exc)[:1000],
            duration_sec=time.perf_counter() - t0,
        )
    finally:
        shutil.rmtree(tmp_root, ignore_errors=True)
        with _runner_lock:
            if _active_run_id == run_id:
                _active_run_id = None


def start_backtest_run(
    req: BacktestRunCreateRequest,
    actor: str = "admin",
    db_url: str | None = None,
    spawn_worker: bool = True,
) -> dict[str, Any]:
    """在 PostgreSQL/SQLite 中创建 `running` 回测记录并启动后台异步原生 Freqtrade 回测线程。"""
    global _active_run_id
    resolved = ensure_backtest_schema_and_seed(db_url)
    with _runner_lock:
        if _active_run_id is not None:
            raise RuntimeError(f"已有回测任务 #{_active_run_id} 正在运行中，请等待其完成后再发起新回测。")

        run_key = f"run:{datetime.datetime.now(TZ_CN).strftime('%Y%m%d%H%M%S')}:{uuid.uuid4().hex[:8]}"
        params = {
            "channel_entry_period": req.channel_entry_period,
            "channel_exit_period": req.channel_exit_period,
            "portfolio_cap": req.portfolio_cap,
            "risk_fraction": req.risk_fraction,
            "max_notional_fraction": req.max_notional_fraction,
            "max_total_notional_fraction": req.max_total_notional_fraction,
            "research_leverage": req.research_leverage,
            "compound_wallet": req.compound_wallet,
            "fee": req.fee,
            "starting_balance": req.starting_balance,
            "auto_download_data": req.auto_download_data,
        }
        now_s = _now_str()
        is_pg = _is_postgres(resolved)
        eng = _get_sa_engine(resolved)
        params_expr = "CAST(:params_json AS jsonb)" if is_pg else ":params_json"
        detail_expr = "CAST('{}' AS jsonb)" if is_pg else "'{}'"
        returning = " RETURNING id" if is_pg else ""
        sql = f"""
            INSERT INTO backtest_runs (
                run_key, name, strategy, exchange, timeframe, timerange, source, status,
                params_json, detail_json, notes, created_by, created_at
            ) VALUES (
                :run_key, :name, :strategy, 'gate', '4h', :timerange, 'dashboard_run', 'running',
                {params_expr}, {detail_expr}, :notes, :created_by, :created_at
            ){returning}
        """
        with eng.begin() as conn:
            res = conn.execute(
                text(sql),
                {
                    "run_key": run_key,
                    "name": req.name.strip(),
                    "strategy": req.strategy,
                    "timerange": f"{req.start_date}-{req.end_date}",
                    "params_json": json.dumps(params, ensure_ascii=False),
                    "notes": req.notes.strip(),
                    "created_by": actor,
                    "created_at": now_s,
                },
            )
            if is_pg:
                run_id = int(res.scalar_one())
            else:
                run_id = int(res.lastrowid)

        if spawn_worker:
            _active_run_id = run_id
            thread = threading.Thread(
                target=_execute_backtest_worker,
                args=(run_id, req, resolved),
                name=f"p5-backtest-{run_id}",
                daemon=True,
            )
            thread.start()

    detail = get_backtest_run_detail(run_id, db_url=resolved)
    assert detail is not None
    return detail


def get_backtest_reports(db_url: str | None = None) -> dict[str, Any]:
    resolved = ensure_backtest_schema_and_seed(db_url)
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

    runs = list_backtest_runs(limit=50, db_url=resolved)
    return {
        "storage_backend": runs["storage_backend"],
        "runs_total": runs["total"],
        "running_id": runs["running_id"],
        "runs": runs["items"],
        "p5_windows": p5,
        "p0_baseline": p0,
        "proposal_comparison": comparison_rows,
    }
