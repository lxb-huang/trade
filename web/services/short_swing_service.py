"""短线波段策略（RustShortSwing V3 / V4）独立后台管理服务。

完全独立于 P5 海龟策略服务，零改动原有 P5 配置、进程、数据库与报表。
支持 V3 5 倍、V3 6 倍和三速 V4 的：
1. 只读 SQLite 模拟盘持仓与实时浮盈估值（含浮盈加仓次数与保本止损锁状态）；
2. 多周期（5m / 15m / 30m）实时 K 线拉取 + 因果双层超级趋势 / EMA / ATR 波动率扩张指标计算；
3. 2021–2026 审计回测报表聚合与异步原生 Freqtrade 在线回测；
4. 参数严格校验读写（强制 dry_run=true 安全锁）与独立模拟盘进程启停/日志查看。
"""

from __future__ import annotations

import datetime
import json
import math
import os
import pathlib
import re
import shutil
import signal
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import httpx
import numpy as np
import pandas as pd
from pydantic import BaseModel, Field, model_validator
from sqlalchemy import text
from sqlalchemy.engine import Engine

from web.services import process_service, trade_service

try:
    import psutil
except ImportError:
    psutil = None  # type: ignore[assignment]

ROOT = pathlib.Path(__file__).resolve().parents[2]
DATA_DIR = pathlib.Path(os.environ.get("P5_DATA_DIR") or (ROOT / "user_data"))
SHORT_SWING_DATADIR = DATA_DIR / "data" / "gate-short-swing"
REPORTS_BASE = DATA_DIR / "backtest_reports" / "short-swing-backtest"
BUNDLED_REPORTS_BASE = ROOT / "user_data" / "backtest_reports" / "short-swing-backtest"
CUSTOM_RUNS_FILE = REPORTS_BASE / "custom_runs.json"
GATE_METADATA = ROOT / "target" / "gate-candle-turtle-metadata.json"

PAIRS = ("BTC/USDT:USDT", "ETH/USDT:USDT", "SOL/USDT:USDT")
SYMBOL_TO_PAIR = {p.split("/")[0]: p for p in PAIRS}
PAIR_TO_CONTRACT = {p: f"{p.split('/')[0]}_USDT" for p in PAIRS}
TF_SECONDS = {"5m": 300, "15m": 900, "30m": 1800}
_DATE_RE = re.compile(r"^\d{8}$")

SHORT_SWING_PRESETS: dict[str, dict[str, Any]] = {
    "v3_5x": {
        "id": "v3_5x",
        "name": "V3 30m 5x 主力千倍档",
        "short_name": "V3 · 5x 主力",
        "version": "V3",
        "badge": "1,006.2x · 默认",
        "description": "双层超级趋势 + ATR 波动扩张门控 + 30m 收盘边界浮盈加仓与保本锁（5x 逐仓，6 年每年 ≥ +60%）",
        "config_file": "config.short-swing.json",
        "log_file": "short-swing-v3-5x.log",
        "pg_schema": "ss_v3_5x",
        "report_source": ("gate-20261208-v3", "30m_v3_5x"),
        "default_timeframe": "30m",
    },
    "v3_6x": {
        "id": "v3_6x",
        "name": "V3 30m 6x 极限千倍档",
        "short_name": "V3 · 6x 极限",
        "version": "V3",
        "badge": "1,081.2x · 最高",
        "description": "6x 逐仓 + 更高组合名义上限（5.5x）+ 浮盈加仓保本锁，6 年历史最高复利与卡玛 3.45",
        "config_file": "config.short-swing-v3-6x.json",
        "log_file": "short-swing-v3-6x.log",
        "pg_schema": "ss_v3_6x",
        "report_source": ("gate-20261208-v3", "30m_v3"),
        "default_timeframe": "30m",
    },
    "v4_5x": {
        "id": "v4_5x",
        "name": "V4 30m 5x 三速共识",
        "short_name": "V4 · 三速共识",
        "version": "V4",
        "badge": "三速共识",
        "description": "三条慢线投票确认方向，快线翻转触发入场，按同向持仓数衰减风险预算。",
        "config_file": "config.short-swing-v4-convex-tuned.json",
        "log_file": "short-swing-v4-5x.log",
        "pg_schema": "ss_v4_5x",
        "report_source": ("gate-20261208-v4", "v4_5x"),
        "default_timeframe": "30m",
    },
}

# Historical reports can still replay their saved V2 templates.
ARCHIVED_BACKTEST_CONFIGS = {
    "v2_balanced": "config.short-swing-balanced.json",
    "v2_5m": "config.short-swing-5m.json",
    "v2_15m": "config.short-swing-15m.json",
}

_ALLOWED_PG_SCHEMAS: frozenset[str] = frozenset(m["pg_schema"] for m in SHORT_SWING_PRESETS.values())

AUDITED_CATALOG: list[tuple[str, str, str, str, float, bool, str, str, dict[str, Any]]] = [
    (
        "v3_5x", "V3 30m 5x 主力千倍档（默认）", "V3", "30m", 5.0, True, "gate-20261208-v3", "30m_v3_5x",
        {"base_preset": "v3_5x", "timeframe": "30m", "risk_fraction": 0.025, "research_leverage": 5.0, "min_vol_ratio": 0.80, "pyramid_arm_atr": 4.0, "pyramid_max_adds": 1, "pyramid_size_mult": 1.0, "pyramid_lock_be_offset": 0.002},
    ),
    (
        "v3_6x", "V3 30m 6x 极限千倍档", "V3", "30m", 6.0, True, "gate-20261208-v3", "30m_v3",
        {"base_preset": "v3_6x", "timeframe": "30m", "risk_fraction": 0.025, "research_leverage": 6.0, "min_vol_ratio": 0.80, "pyramid_arm_atr": 4.0, "pyramid_max_adds": 1, "pyramid_size_mult": 1.0, "pyramid_lock_be_offset": 0.002},
    ),
    (
        "v4_5x", "V4 30m 5x 三速共识", "V4", "30m", 5.0, True, "gate-20261208-v4", "v4_5x",
        {"base_preset": "v4_5x", "timeframe": "30m", "risk_fraction": 0.025, "research_leverage": 5.0, "min_vol_ratio": 0.80, "pyramid_arm_atr": 4.0, "pyramid_max_adds": 1, "pyramid_size_mult": 0.85, "pyramid_lock_be_offset": 0.0045},
    ),
    (
        "v2_30m", "V2 30m 极限收益档", "V2", "30m", 5.0, False, "gate-20261207-v2", "30m",
        {"base_preset": "v2_balanced", "timeframe": "30m", "risk_fraction": 0.025, "research_leverage": 5.0, "min_vol_ratio": 0.85, "pyramid_arm_atr": 0.0, "pyramid_max_adds": 0, "pyramid_size_mult": 1.0, "pyramid_lock_be_offset": 0.002},
    ),
    (
        "v2_balanced", "V2 30m 低回撤均衡档", "V2", "30m", 5.0, False, "gate-20261207-v2", "30m_balanced",
        {"base_preset": "v2_balanced", "timeframe": "30m", "risk_fraction": 0.020, "research_leverage": 5.0, "min_vol_ratio": 0.85, "pyramid_arm_atr": 0.0, "pyramid_max_adds": 0, "pyramid_size_mult": 1.0, "pyramid_lock_be_offset": 0.002},
    ),
    (
        "v2_5m", "V2 5m 全天候档", "V2", "5m", 5.0, False, "gate-20261207-v2", "5m",
        {"base_preset": "v2_5m", "timeframe": "5m", "risk_fraction": 0.020, "research_leverage": 5.0, "min_vol_ratio": 0.85, "pyramid_arm_atr": 0.0, "pyramid_max_adds": 0, "pyramid_size_mult": 1.0, "pyramid_lock_be_offset": 0.002},
    ),
    (
        "v2_15m", "V2 15m 纯双层档", "V2", "15m", 5.0, False, "gate-20261207-v2", "15m",
        {"base_preset": "v2_15m", "timeframe": "15m", "risk_fraction": 0.020, "research_leverage": 5.0, "min_vol_ratio": 0.0, "pyramid_arm_atr": 0.0, "pyramid_max_adds": 0, "pyramid_size_mult": 1.0, "pyramid_lock_be_offset": 0.002},
    ),
    (
        "v1_30m", "V1 30m 原始基线", "V1", "30m", 5.0, False, "gate-20261207", "30m",
        {"base_preset": "v2_balanced", "timeframe": "30m", "risk_fraction": 0.020, "research_leverage": 5.0, "min_vol_ratio": 0.0, "pyramid_arm_atr": 0.0, "pyramid_max_adds": 0, "pyramid_size_mult": 1.0, "pyramid_lock_be_offset": 0.002},
    ),
]

_bt_lock = threading.Lock()
_db_init_lock = threading.Lock()
_db_initialized_urls: set[str] = set()
_active_custom_bt_id: str | None = None
_chart_cache: dict[tuple[str, str, int], tuple[float, pd.DataFrame, str]] = {}
_CHART_CACHE_TTL = 5.0
_pid_cache_lock = threading.Lock()
_pid_cache_ts: float = 0.0
_pid_cache_map: dict[str, list[int]] = {}
_PID_CACHE_TTL = 4.0
_k8s_deploy_cache: dict[str, tuple[float, bool]] = {}
_K8S_DEPLOY_CACHE_TTL = 30.0
_k8s_pods_cache_ts: float = 0.0
_k8s_pods_cache: dict[str, list[str]] = {}
_json_file_cache: dict[str, tuple[int, int, Any]] = {}
_feather_cache: dict[str, tuple[float, dict[str, Any]]] = {}
_FEATHER_CACHE_TTL = 15.0

# K3s 生产环境下 V3 主力/极限两套短线策略运行为独立 Deployment（与 p5-dashboard Pod 解耦，发布后台永不中断策略）
K8S_SHORT_SWING_DEPLOYMENTS: dict[str, str] = {
    "v3_5x": "ss-v3-5x-bot",
    "v3_6x": "ss-v3-6x-bot",
}


def _resolve_python_exe() -> pathlib.Path:
    for candidate in (ROOT / ".venv" / "bin" / "python", ROOT / ".venv" / "Scripts" / "python.exe"):
        if candidate.exists():
            return candidate
    return pathlib.Path(sys.executable)


PYTHON_EXE = _resolve_python_exe()


def _get_preset_meta(preset_id: str) -> dict[str, Any]:
    meta = SHORT_SWING_PRESETS.get(preset_id)
    if meta is None:
        raise ValueError(f"未知短线波段预设: {preset_id}")
    return meta


def _resolve_config_file(config_file: str) -> pathlib.Path:
    primary = DATA_DIR / config_file
    if primary.exists():
        return primary
    bundled = ROOT / "user_data" / config_file
    if bundled.exists():
        return bundled
    return primary


def _config_path(preset_id: str) -> pathlib.Path:
    return _resolve_config_file(_get_preset_meta(preset_id)["config_file"])


def _writable_config_path(preset_id: str) -> pathlib.Path:
    meta = _get_preset_meta(preset_id)
    target = DATA_DIR / meta["config_file"]
    if not target.exists():
        bundled = ROOT / "user_data" / meta["config_file"]
        if bundled.exists():
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(bundled, target)
    return target


def _log_path(preset_id: str) -> pathlib.Path:
    meta = _get_preset_meta(preset_id)
    return DATA_DIR / "logs" / meta["log_file"]


def _resolve_report_file(folder: str, filename: str = "summary.json") -> pathlib.Path:
    primary = REPORTS_BASE / folder / filename
    if primary.exists():
        return primary
    bundled = BUNDLED_REPORTS_BASE / folder / filename
    if bundled.exists():
        return bundled
    return primary


# ---------------------- 0. PostgreSQL / SQLite 双后端存储底座 ----------------------


def resolve_main_db_url() -> str:
    """解析主数据库连接串：优先 SHORT_SWING_DB_URL，其次复用 P5_DB_URL（K3s 下即 PostgreSQL lxb_trade）。"""
    override = (os.environ.get("SHORT_SWING_DB_URL") or "").strip()
    if override:
        return override
    return trade_service.resolve_db_url()


def is_postgres_url(db_url: str) -> bool:
    low = (db_url or "").strip().lower()
    return low.startswith("postgresql") or low.startswith("postgres")


def extract_db_name(db_url: str) -> str:
    if not is_postgres_url(db_url):
        return "SQLite"
    try:
        parsed = urlsplit(db_url)
        name = parsed.path.lstrip("/").split("/")[0]
        return name or "postgresql"
    except Exception:
        return "postgresql"


def build_preset_pg_url(base_pg_url: str, schema: str) -> str:
    """构造带独立 PostgreSQL search_path 的连接串（不附带 public，彻底杜绝跨策略串仓）。"""
    if schema not in _ALLOWED_PG_SCHEMAS:
        raise ValueError(f"非法短线 PostgreSQL Schema: {schema}")
    if not is_postgres_url(base_pg_url):
        raise ValueError("仅支持 PostgreSQL 连接串设置独立 Schema。")
    parts = urlsplit(base_pg_url)
    qpairs = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if k != "options"]
    existing_opts = [v for k, v in parse_qsl(parts.query, keep_blank_values=True) if k == "options"]
    cleaned_tokens: list[str] = []
    for opt in existing_opts:
        for tok in opt.split():
            if not tok.startswith("-csearch_path=") and not tok.startswith("search_path="):
                cleaned_tokens.append(tok)
    cleaned_tokens.append(f"-csearch_path={schema}")
    qpairs.append(("options", " ".join(cleaned_tokens)))
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(qpairs), parts.fragment))


def _json_dumps(obj: Any) -> str | None:
    if obj is None:
        return None
    return json.dumps(obj, ensure_ascii=False)


def _json_loads(raw: Any) -> Any:
    if raw is None:
        return None
    if isinstance(raw, (dict, list)):
        return raw
    try:
        return json.loads(str(raw))
    except Exception:
        return None


def _ensure_short_swing_db_ready(db_url: str | None = None) -> tuple[Engine, bool]:
    url = db_url or resolve_main_db_url()
    pg = is_postgres_url(url)
    eng = trade_service._get_sa_engine(url)
    if url in _db_initialized_urls:
        return eng, pg
    with _db_init_lock:
        if url in _db_initialized_urls:
            return eng, pg
        json_col = "JSONB" if pg else "TEXT"
        with eng.begin() as conn:
            if pg:
                for schema in sorted(_ALLOWED_PG_SCHEMAS):
                    conn.execute(text(f"CREATE SCHEMA IF NOT EXISTS {schema}"))
            conn.execute(
                text(
                    f"""
                    CREATE TABLE IF NOT EXISTS short_swing_backtest_runs (
                        id VARCHAR(64) PRIMARY KEY,
                        run_type VARCHAR(24) NOT NULL,
                        name VARCHAR(200) NOT NULL,
                        version VARCHAR(16) NOT NULL DEFAULT 'CUSTOM',
                        base_preset VARCHAR(32) NOT NULL DEFAULT 'v3_5x',
                        timeframe VARCHAR(16) NOT NULL DEFAULT '30m',
                        leverage DOUBLE PRECISION NOT NULL DEFAULT 5.0,
                        pyramid_enabled BOOLEAN NOT NULL DEFAULT FALSE,
                        timerange VARCHAR(32) NOT NULL DEFAULT '',
                        fee DOUBLE PRECISION NOT NULL DEFAULT 0.00075,
                        starting_balance DOUBLE PRECISION NOT NULL DEFAULT 1000.0,
                        status VARCHAR(24) NOT NULL DEFAULT 'completed',
                        net_return_pct DOUBLE PRECISION,
                        final_balance_usdt DOUBLE PRECISION,
                        max_dd_pct DOUBLE PRECISION,
                        calmar_ratio DOUBLE PRECISION,
                        profit_factor DOUBLE PRECISION,
                        trades_count INTEGER,
                        report_file VARCHAR(260) NOT NULL DEFAULT '',
                        retest_template_json {json_col},
                        params_json {json_col},
                        development_json {json_col},
                        holdout_json {json_col},
                        full_json {json_col},
                        stress_json {json_col},
                        summary_json {json_col},
                        error TEXT,
                        elapsed_sec DOUBLE PRECISION,
                        created_by VARCHAR(64) NOT NULL DEFAULT 'system',
                        created_at VARCHAR(64) NOT NULL,
                        finished_at VARCHAR(64),
                        sort_order INTEGER NOT NULL DEFAULT 100
                    )
                    """
                )
            )
            conn.execute(
                text(
                    f"""
                    CREATE TABLE IF NOT EXISTS short_swing_configs (
                        preset_id VARCHAR(32) PRIMARY KEY,
                        name VARCHAR(120) NOT NULL,
                        version VARCHAR(16) NOT NULL,
                        config_file VARCHAR(120) NOT NULL,
                        pg_schema VARCHAR(48) NOT NULL,
                        timeframe VARCHAR(16) NOT NULL,
                        leverage DOUBLE PRECISION NOT NULL,
                        dry_run BOOLEAN NOT NULL DEFAULT TRUE,
                        desired_running BOOLEAN NOT NULL DEFAULT FALSE,
                        config_json {json_col} NOT NULL,
                        updated_by VARCHAR(64) NOT NULL DEFAULT 'system',
                        updated_at VARCHAR(64) NOT NULL
                    )
                    """
                )
            )
            # 幂等补列：兼容从旧版升级的 PostgreSQL / SQLite 数据库
            if pg:
                conn.execute(
                    text(
                        "ALTER TABLE short_swing_configs "
                        "ADD COLUMN IF NOT EXISTS desired_running BOOLEAN NOT NULL DEFAULT FALSE"
                    )
                )
            else:
                cols = {str(r[1]) for r in conn.execute(text("PRAGMA table_info(short_swing_configs)")).fetchall()}
                if "desired_running" not in cols:
                    conn.execute(
                        text("ALTER TABLE short_swing_configs ADD COLUMN desired_running BOOLEAN NOT NULL DEFAULT FALSE")
                    )
        try:
            _seed_audited_baselines_to_db(eng, pg)
            _seed_configs_to_db(eng, pg)
        except Exception:
            pass
        _db_initialized_urls.add(url)
    return eng, pg


def _seed_audited_baselines_to_db(eng: Engine, is_pg: bool, overwrite: bool = False) -> int:
    """幂等写入审计基线及历史 custom_runs.json 至数据库表 short_swing_backtest_runs。"""
    cast = "CAST(:val AS JSONB)" if is_pg else ":val"
    def _j(name: str) -> str:
        return f"CAST(:{name} AS JSONB)" if is_pg else f":{name}"

    if overwrite:
        conflict_clause = (
            "ON CONFLICT (id) DO UPDATE SET "
            "name=EXCLUDED.name, version=EXCLUDED.version, timeframe=EXCLUDED.timeframe, "
            "leverage=EXCLUDED.leverage, pyramid_enabled=EXCLUDED.pyramid_enabled, "
            "net_return_pct=EXCLUDED.net_return_pct, final_balance_usdt=EXCLUDED.final_balance_usdt, "
            "max_dd_pct=EXCLUDED.max_dd_pct, calmar_ratio=EXCLUDED.calmar_ratio, "
            "profit_factor=EXCLUDED.profit_factor, trades_count=EXCLUDED.trades_count, "
            "report_file=EXCLUDED.report_file, retest_template_json=EXCLUDED.retest_template_json, "
            "development_json=EXCLUDED.development_json, holdout_json=EXCLUDED.holdout_json, "
            "full_json=EXCLUDED.full_json, stress_json=EXCLUDED.stress_json, sort_order=EXCLUDED.sort_order"
        )
    else:
        conflict_clause = "ON CONFLICT (id) DO NOTHING"

    insert_sql = text(
        f"""
        INSERT INTO short_swing_backtest_runs (
            id, run_type, name, version, base_preset, timeframe, leverage, pyramid_enabled,
            timerange, fee, starting_balance, status,
            net_return_pct, final_balance_usdt, max_dd_pct, calmar_ratio, profit_factor, trades_count,
            report_file, retest_template_json, params_json,
            development_json, holdout_json, full_json, stress_json, summary_json,
            error, elapsed_sec, created_by, created_at, finished_at, sort_order
        ) VALUES (
            :id, :run_type, :name, :version, :base_preset, :timeframe, :leverage, :pyramid_enabled,
            :timerange, :fee, :starting_balance, :status,
            :net_return_pct, :final_balance_usdt, :max_dd_pct, :calmar_ratio, :profit_factor, :trades_count,
            :report_file, {_j('retest_template_json')}, {_j('params_json')},
            {_j('development_json')}, {_j('holdout_json')}, {_j('full_json')}, {_j('stress_json')}, {_j('summary_json')},
            :error, :elapsed_sec, :created_by, :created_at, :finished_at, :sort_order
        ) {conflict_clause}
        """
    )

    loaded_files: dict[str, dict[str, Any]] = {}
    now_iso = datetime.datetime.now(datetime.timezone.utc).isoformat()
    count = 0
    with eng.begin() as conn:
        for idx, (cid, label, ver, tf, lev, pyr, folder, key, retest_tpl) in enumerate(AUDITED_CATALOG):
            fpath = _resolve_report_file(folder, "summary.json")
            if folder not in loaded_files:
                if fpath.exists():
                    try:
                        loaded_files[folder] = json.loads(fpath.read_text(encoding="utf-8"))
                    except Exception:
                        loaded_files[folder] = {}
                else:
                    loaded_files[folder] = {}
            payload = loaded_files[folder].get(key)
            if not payload:
                continue
            full = payload.get("full_2021_2026") or {}
            window = full.get("window_utc") or ("2021-01-01", "2026-12-07")
            conn.execute(
                insert_sql,
                {
                    "id": f"audit_{cid}",
                    "run_type": "seed_audit",
                    "name": label,
                    "version": ver,
                    "base_preset": retest_tpl["base_preset"],
                    "timeframe": tf,
                    "leverage": float(lev),
                    "pyramid_enabled": bool(pyr),
                    "timerange": "-".join(day.replace("-", "") for day in window),
                    "fee": float(full.get("fee_each_side", 0.00075)),
                    "starting_balance": float(full.get("starting_balance_usdt", 1000.0)),
                    "status": "completed",
                    "net_return_pct": float(full["net_return_pct"]) if full.get("net_return_pct") is not None else None,
                    "final_balance_usdt": float(full["final_balance_usdt"]) if full.get("final_balance_usdt") is not None else None,
                    "max_dd_pct": float(full["relative_drawdown_pct"]) if full.get("relative_drawdown_pct") is not None else None,
                    "calmar_ratio": float(full["calmar_ratio"]) if full.get("calmar_ratio") is not None else None,
                    "profit_factor": float(full["profit_factor"]) if full.get("profit_factor") is not None else None,
                    "trades_count": int(full["trades"]) if full.get("trades") is not None else None,
                    "report_file": _fmt_rel_path(fpath),
                    "retest_template_json": _json_dumps(retest_tpl),
                    "params_json": _json_dumps(retest_tpl),
                    "development_json": _json_dumps(payload.get("development_2021_2024")),
                    "holdout_json": _json_dumps(payload.get("holdout_2025_2026")),
                    "full_json": _json_dumps(payload.get("full_2021_2026")),
                    "stress_json": _json_dumps(payload.get("full_2021_2026_stress")),
                    "summary_json": None,
                    "error": None,
                    "elapsed_sec": None,
                    "created_by": "system_audit",
                    "created_at": now_iso,
                    "finished_at": now_iso,
                    "sort_order": idx,
                },
            )
            count += 1

        # 迁移遗留的 custom_runs.json 记录（仅导入不存在的 run_id）
        legacy_runs = _read_legacy_custom_runs_file()
        for r in legacy_runs:
            rid = str(r.get("id") or "")
            if not rid:
                continue
            summ = r.get("summary") or {}
            params = r.get("params") or {}
            conn.execute(
                text(
                    f"""
                    INSERT INTO short_swing_backtest_runs (
                        id, run_type, name, version, base_preset, timeframe, leverage, pyramid_enabled,
                        timerange, fee, starting_balance, status,
                        net_return_pct, final_balance_usdt, max_dd_pct, calmar_ratio, profit_factor, trades_count,
                        report_file, retest_template_json, params_json,
                        development_json, holdout_json, full_json, stress_json, summary_json,
                        error, elapsed_sec, created_by, created_at, finished_at, sort_order
                    ) VALUES (
                        :id, 'custom_run', :name, 'CUSTOM', :base_preset, :timeframe, :leverage, :pyramid_enabled,
                        :timerange, :fee, :starting_balance, :status,
                        :net_return_pct, :final_balance_usdt, :max_dd_pct, :calmar_ratio, :profit_factor, :trades_count,
                        '', NULL, {_j('params_json')},
                        NULL, NULL, NULL, NULL, {_j('summary_json')},
                        :error, :elapsed_sec, :created_by, :created_at, :finished_at, 1000
                    ) ON CONFLICT (id) DO NOTHING
                    """
                ),
                {
                    "id": rid,
                    "name": str(r.get("name") or rid),
                    "base_preset": str(r.get("base_preset") or "v3_5x"),
                    "timeframe": str(r.get("timeframe") or "30m"),
                    "leverage": float(params.get("research_leverage", 5.0)),
                    "pyramid_enabled": int(params.get("pyramid_max_adds", 0)) > 0,
                    "timerange": str(r.get("timerange") or ""),
                    "fee": float(r.get("fee", 0.00075)),
                    "starting_balance": float(r.get("starting_balance", 1000.0)),
                    "status": str(r.get("status") or "completed"),
                    "net_return_pct": float(summ["net_return_pct"]) if summ.get("net_return_pct") is not None else None,
                    "final_balance_usdt": float(summ["final_balance_usdt"]) if summ.get("final_balance_usdt") is not None else None,
                    "max_dd_pct": float(summ["relative_drawdown_pct"]) if summ.get("relative_drawdown_pct") is not None else None,
                    "calmar_ratio": float(summ["calmar_ratio"]) if summ.get("calmar_ratio") is not None else None,
                    "profit_factor": float(summ["profit_factor"]) if summ.get("profit_factor") is not None else None,
                    "trades_count": int(summ["trades"]) if summ.get("trades") is not None else None,
                    "params_json": _json_dumps(params),
                    "summary_json": _json_dumps(r.get("summary")),
                    "error": r.get("error"),
                    "elapsed_sec": r.get("elapsed_sec"),
                    "created_by": str(r.get("created_by") or "admin"),
                    "created_at": str(r.get("created_at") or now_iso),
                    "finished_at": r.get("finished_at"),
                },
            )
    return count


def _seed_configs_to_db(eng: Engine, is_pg: bool, overwrite: bool = False) -> int:
    """将后台启用的短线波段配置同步至 short_swing_configs 表。"""
    cfg_expr = "CAST(:config_json AS JSONB)" if is_pg else ":config_json"
    conflict = (
        "ON CONFLICT (preset_id) DO UPDATE SET "
        "timeframe=EXCLUDED.timeframe, leverage=EXCLUDED.leverage, dry_run=TRUE, "
        "config_json=EXCLUDED.config_json, updated_by=EXCLUDED.updated_by, updated_at=EXCLUDED.updated_at"
        if overwrite
        else "ON CONFLICT (preset_id) DO NOTHING"
    )
    sql = text(
        f"""
        INSERT INTO short_swing_configs (
            preset_id, name, version, config_file, pg_schema, timeframe, leverage, dry_run,
            config_json, updated_by, updated_at
        ) VALUES (
            :preset_id, :name, :version, :config_file, :pg_schema, :timeframe, :leverage, TRUE,
            {cfg_expr}, :updated_by, :updated_at
        ) {conflict}
        """
    )
    now_iso = datetime.datetime.now(datetime.timezone.utc).isoformat()
    count = 0
    with eng.begin() as conn:
        for pid, meta in SHORT_SWING_PRESETS.items():
            cpath = _config_path(pid)
            if not cpath.exists():
                continue
            try:
                raw = json.loads(cpath.read_text(encoding="utf-8"))
            except Exception:
                continue
            ss = raw.get("short_swing") or {}
            conn.execute(
                sql,
                {
                    "preset_id": pid,
                    "name": meta["name"],
                    "version": meta["version"],
                    "config_file": meta["config_file"],
                    "pg_schema": meta["pg_schema"],
                    "timeframe": str(raw.get("timeframe", meta["default_timeframe"])),
                    "leverage": float(ss.get("research_leverage", 5.0)),
                    "config_json": _json_dumps(raw),
                    "updated_by": "system_seed",
                    "updated_at": now_iso,
                },
            )
            count += 1
    return count


def _sync_single_config_to_db(preset_id: str, raw_cfg: dict[str, Any], updated_by: str = "admin") -> None:
    try:
        eng, pg = _ensure_short_swing_db_ready()
        meta = _get_preset_meta(preset_id)
        cfg_expr = "CAST(:config_json AS JSONB)" if pg else ":config_json"
        ss = raw_cfg.get("short_swing") or {}
        now_iso = datetime.datetime.now(datetime.timezone.utc).isoformat()
        with eng.begin() as conn:
            conn.execute(
                text(
                    f"""
                    INSERT INTO short_swing_configs (
                        preset_id, name, version, config_file, pg_schema, timeframe, leverage, dry_run,
                        config_json, updated_by, updated_at
                    ) VALUES (
                        :preset_id, :name, :version, :config_file, :pg_schema, :timeframe, :leverage, TRUE,
                        {cfg_expr}, :updated_by, :updated_at
                    )
                    ON CONFLICT (preset_id) DO UPDATE SET
                        timeframe=EXCLUDED.timeframe,
                        leverage=EXCLUDED.leverage,
                        dry_run=TRUE,
                        config_json=EXCLUDED.config_json,
                        updated_by=EXCLUDED.updated_by,
                        updated_at=EXCLUDED.updated_at
                    """
                ),
                {
                    "preset_id": preset_id,
                    "name": meta["name"],
                    "version": meta["version"],
                    "config_file": meta["config_file"],
                    "pg_schema": meta["pg_schema"],
                    "timeframe": str(raw_cfg.get("timeframe", meta["default_timeframe"])),
                    "leverage": float(ss.get("research_leverage", 5.0)),
                    "config_json": _json_dumps(raw_cfg),
                    "updated_by": updated_by,
                    "updated_at": now_iso,
                },
            )
    except Exception:
        pass


# ---------------------- 1. 参数校验与读写（硬锁 dry_run=true） ----------------------


class ShortSwingParamsUpdate(BaseModel):
    timeframe: str = Field(default="30m")
    atr_period: int = Field(ge=5, le=120)
    fast_mult: float = Field(gt=0.5, le=30.0)
    slow_mult: float = Field(gt=1.0, le=60.0)
    ema_fast_period: int = Field(ge=0, le=200)
    ema_slow_period: int = Field(ge=0, le=500)
    atr_long_period: int = Field(ge=0, le=500)
    min_vol_ratio: float = Field(ge=0.0, le=2.0)
    stop_atr_multiplier: float = Field(gt=0.5, le=30.0)
    min_stop_atr_multiplier: float = Field(gt=0.1, le=10.0)
    use_band_stop: bool = True
    cooldown_candles: int = Field(ge=0, le=24)
    portfolio_cap: int = Field(ge=1, le=3)
    risk_fraction: float = Field(gt=0.001, le=0.05)
    max_notional_fraction: float = Field(gt=0.2, le=4.0)
    max_total_notional_fraction: float = Field(gt=0.5, le=8.0)
    research_leverage: float = Field(ge=1.0, le=10.0)
    compound_wallet: bool = True
    pyramid_arm_atr: float = Field(default=0.0, ge=0.0, le=30.0)
    pyramid_max_adds: int = Field(default=0, ge=0, le=2)
    pyramid_size_mult: float = Field(default=1.0, gt=0.1, le=2.0)
    pyramid_max_pair_notional_mult: float = Field(default=1.5, ge=1.0, le=3.0)
    pyramid_lock_be_offset: float = Field(default=0.002, ge=0.0, le=0.04)
    max_stop_liq_ratio: float = Field(default=0.6, ge=0.0, le=0.85)

    @model_validator(mode="after")
    def validate_relations(self) -> "ShortSwingParamsUpdate":
        if self.timeframe not in TF_SECONDS:
            raise ValueError("周期仅支持 5m / 15m / 30m。")
        if self.slow_mult < self.fast_mult:
            raise ValueError("慢速超级趋势倍数不得小于快速倍数。")
        if (self.ema_fast_period == 0) != (self.ema_slow_period == 0):
            raise ValueError("EMA 快慢周期需同时为 0（关闭）或同时启用。")
        if self.ema_fast_period > 0 and self.ema_slow_period <= self.ema_fast_period:
            raise ValueError("EMA 慢线周期必须大于快线周期。")
        if (self.atr_long_period == 0) != (self.min_vol_ratio == 0.0):
            raise ValueError("ATR 波动率扩张门控的长期周期与阈值需同时关闭或同时开启。")
        if self.atr_long_period > 0 and self.atr_long_period <= self.atr_period:
            raise ValueError("长期 ATR 周期必须大于短期 ATR 周期。")
        if self.min_stop_atr_multiplier > self.stop_atr_multiplier:
            raise ValueError("最小止损倍数不得大于最大止损倍数。")
        if self.max_notional_fraction > self.max_total_notional_fraction:
            raise ValueError("单笔名义上限不得大于组合总名义上限。")
        if (self.pyramid_max_adds == 0) != (self.pyramid_arm_atr == 0.0):
            raise ValueError("浮盈加仓次数与触发 ATR 阈值需同时为 0（关闭）或同时开启。")
        return self


def read_short_swing_config(preset_id: str) -> dict[str, Any]:
    meta = _get_preset_meta(preset_id)
    path = _config_path(preset_id)
    raw = json.loads(path.read_text(encoding="utf-8"))
    ss = dict(raw.get("short_swing", {}))
    # 补齐 V3 可选字段默认值，便于前端表单直接绑定
    ss.setdefault("pyramid_arm_atr", 0.0)
    ss.setdefault("pyramid_max_adds", 0)
    ss.setdefault("pyramid_size_mult", 1.0)
    ss.setdefault("pyramid_max_pair_notional_mult", 1.5)
    ss.setdefault("pyramid_lock_be_offset", 0.002)
    ss.setdefault("max_stop_liq_ratio", 0.0)
    return {
        "preset_id": preset_id,
        "name": meta["name"],
        "version": meta["version"],
        "badge": meta["badge"],
        "description": meta["description"],
        "config_file": meta["config_file"],
        "strategy": raw.get("strategy", "RustShortSwing"),
        "timeframe": raw.get("timeframe", meta["default_timeframe"]),
        "trading_mode": raw.get("trading_mode", "futures"),
        "margin_mode": raw.get("margin_mode", "isolated"),
        "dry_run": bool(raw.get("dry_run", True)),
        "dry_run_wallet": float(raw.get("dry_run_wallet", 1000.0)),
        "fee": float(raw.get("fee", 0.00075)),
        "db_url": str(raw.get("db_url") or ""),
        "pairs": raw.get("exchange", {}).get("pair_whitelist", list(PAIRS)),
        "short_swing": ss,
    }


def update_short_swing_params(
    preset_id: str,
    params: ShortSwingParamsUpdate,
    updated_by: str = "admin",
) -> dict[str, Any]:
    path = _writable_config_path(preset_id)
    raw = json.loads(path.read_text(encoding="utf-8"))
    dumped = params.model_dump()
    tf = dumped.pop("timeframe")
    settings = {**raw.get("short_swing", {}), **dumped}
    if settings.get("consensus_mode") == 1 and settings["slow_mult"] * 0.75 < settings["fast_mult"]:
        raise ValueError("三速共识要求最窄慢线的倍数不小于快线倍数。")
    # 硬性安全锁：后台严禁关闭 dry_run 或切到其他策略
    raw["dry_run"] = True
    raw["strategy"] = "RustShortSwing"
    raw["timeframe"] = tf
    raw["short_swing"] = settings
    path.write_text(json.dumps(raw, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    _sync_single_config_to_db(preset_id, raw, updated_by=updated_by)
    return read_short_swing_config(preset_id)


# ---------------------- 2. 独立模拟盘进程管理与日志读取 ----------------------


def _load_json_cached(path: pathlib.Path) -> Any:
    if not path.exists():
        return None
    try:
        st = path.stat()
    except OSError:
        return None
    key = str(path)
    cached = _json_file_cache.get(key)
    if cached and cached[0] == st.st_mtime_ns and cached[1] == st.st_size:
        return cached[2]
    try:
        parsed = json.loads(path.read_text(encoding="utf-8"))
        _json_file_cache[key] = (st.st_mtime_ns, st.st_size, parsed)
        return parsed
    except Exception:
        return None


def _invalidate_pid_cache() -> None:
    global _pid_cache_ts, _k8s_pods_cache_ts
    with _pid_cache_lock:
        _pid_cache_ts = 0.0
        _k8s_pods_cache_ts = 0.0


def _set_desired_running(preset_id: str, desired: bool) -> None:
    """持久化短线预设的期望运行状态（用于服务重启或 K3s 部署重建后自动恢复）。"""
    _get_preset_meta(preset_id)
    try:
        eng, _ = _ensure_short_swing_db_ready()
        with eng.begin() as conn:
            res = conn.execute(
                text("UPDATE short_swing_configs SET desired_running = :desired WHERE preset_id = :pid"),
                {"desired": bool(desired), "pid": preset_id},
            )
            updated = res.rowcount
        if updated == 0:
            cpath = _config_path(preset_id)
            if cpath.exists():
                raw = json.loads(cpath.read_text(encoding="utf-8"))
                _sync_single_config_to_db(preset_id, raw, updated_by="system_control")
                with eng.begin() as conn:
                    conn.execute(
                        text("UPDATE short_swing_configs SET desired_running = :desired WHERE preset_id = :pid"),
                        {"desired": bool(desired), "pid": preset_id},
                    )
    except Exception:
        pass


def _get_desired_running_map() -> dict[str, bool]:
    try:
        eng, _ = _ensure_short_swing_db_ready()
        with eng.connect() as conn:
            rows = conn.execute(text("SELECT preset_id, desired_running FROM short_swing_configs")).fetchall()
            return {str(r[0]): bool(r[1]) for r in rows}
    except Exception:
        return {}


def _list_desired_running_presets() -> list[str]:
    dmap = _get_desired_running_map()
    return [pid for pid in SHORT_SWING_PRESETS if dmap.get(pid, False)]


def _k8s_deployment_exists(deploy_name: str, force: bool = False) -> bool:
    if not process_service._is_k8s():
        return False
    now = time.monotonic()
    with _pid_cache_lock:
        cached = _k8s_deploy_cache.get(deploy_name)
        if not force and cached and (now - cached[0]) < _K8S_DEPLOY_CACHE_TTL:
            return cached[1]
    try:
        base, ns, headers, ca = process_service._k8s_context()
        url = f"{base}/apis/apps/v1/namespaces/{ns}/deployments/{deploy_name}"
        res = httpx.get(url, headers=headers, verify=ca, timeout=4.0)
        if res.status_code == 200:
            with _pid_cache_lock:
                _k8s_deploy_cache[deploy_name] = (time.monotonic(), True)
            return True
        if res.status_code == 404:
            with _pid_cache_lock:
                _k8s_deploy_cache[deploy_name] = (time.monotonic(), False)
            return False
    except Exception:
        pass
    return False


def _k8s_preset_deployment(preset_id: str, force: bool = False) -> str | None:
    deploy = K8S_SHORT_SWING_DEPLOYMENTS.get(preset_id)
    if not deploy:
        return None
    if _k8s_deployment_exists(deploy, force=force):
        return deploy
    return None


def _k8s_list_all_ss_pods(force: bool = False) -> dict[str, list[str]]:
    """单次 K8s API 查询获取所有短线独立 Deployment 的活跃 Pod（4 秒缓存）。"""
    global _k8s_pods_cache_ts, _k8s_pods_cache
    if not process_service._is_k8s():
        return {}
    now = time.monotonic()
    with _pid_cache_lock:
        if not force and _k8s_pods_cache and (now - _k8s_pods_cache_ts) < _PID_CACHE_TTL:
            return {k: list(v) for k, v in _k8s_pods_cache.items()}

    deploys = list(K8S_SHORT_SWING_DEPLOYMENTS.values())
    found: dict[str, list[str]] = {d: [] for d in deploys}
    bad_reasons = {
        "ImagePullBackOff",
        "ErrImagePull",
        "CrashLoopBackOff",
        "CreateContainerConfigError",
        "InvalidImageName",
    }
    try:
        base, ns, headers, ca = process_service._k8s_context()
        url = f"{base}/api/v1/namespaces/{ns}/pods"
        selector = f"app in ({','.join(deploys)})"
        res = httpx.get(url, params={"labelSelector": selector}, headers=headers, verify=ca, timeout=5.0)
        res.raise_for_status()
        for item in res.json().get("items", []):
            meta = item.get("metadata") or {}
            if meta.get("deletionTimestamp"):
                continue
            app_lbl = (meta.get("labels") or {}).get("app")
            if app_lbl not in found:
                continue
            status = item.get("status") or {}
            phase = status.get("phase")
            pod_name = meta.get("name") or app_lbl
            if phase == "Running":
                found[app_lbl].append(pod_name)
            elif phase == "Pending":
                conds = status.get("conditions") or []
                scheduled = any(c.get("type") == "PodScheduled" and c.get("status") == "True" for c in conds)
                statuses = (status.get("initContainerStatuses") or []) + (status.get("containerStatuses") or [])
                has_err = any(
                    ((cs.get("state") or {}).get("waiting") or {}).get("reason") in bad_reasons
                    for cs in statuses
                )
                if scheduled and not has_err:
                    found[app_lbl].append(pod_name)
    except Exception:
        pass

    with _pid_cache_lock:
        _k8s_pods_cache_ts = time.monotonic()
        _k8s_pods_cache = found
    return {k: list(v) for k, v in found.items()}


def _k8s_patch_ss_deployment(deploy_name: str, action: str) -> dict[str, Any]:
    base, ns, headers, ca = process_service._k8s_context()
    url = f"{base}/apis/apps/v1/namespaces/{ns}/deployments/{deploy_name}"
    if action == "stop":
        patch_body: dict[str, Any] = {"spec": {"replicas": 0}}
    elif action == "start":
        patch_body = {"spec": {"replicas": 1}}
    else:
        now_iso = datetime.datetime.now(datetime.timezone.utc).isoformat()
        patch_body = {
            "spec": {
                "replicas": 1,
                "template": {"metadata": {"annotations": {"p5.quant/restartedAt": now_iso}}},
            }
        }
    res = httpx.patch(
        url,
        json=patch_body,
        headers={**headers, "Content-Type": "application/strategic-merge-patch+json"},
        verify=ca,
        timeout=10.0,
    )
    if res.status_code >= 300:
        raise RuntimeError(f"K8s Deployment {deploy_name} {action} 失败: HTTP {res.status_code} {res.text[:200]}")
    return {
        "mode": "k8s",
        "deployment": deploy_name,
        "action": action,
        "ok": True,
        "status_code": res.status_code,
    }


def _kill_local_preset_pids(preset_id: str) -> list[int]:
    stopped_pids: list[int] = []
    pids = _find_preset_pids(preset_id, force=True)
    for pid in pids:
        try:
            if os.name == "nt":
                subprocess.run(
                    ["taskkill", "/PID", str(pid), "/T", "/F"],
                    capture_output=True,
                    timeout=10,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
            else:
                os.kill(pid, signal.SIGTERM)
            stopped_pids.append(pid)
        except Exception:
            pass
    if stopped_pids:
        time.sleep(1.0)
        _invalidate_pid_cache()
    return stopped_pids


def _find_all_preset_pids(force: bool = False) -> dict[str, list[int]]:
    """单次遍历系统进程一次性匹配全部 5 套短线预设 PID（4 秒内存缓存），避免多次扫描拖慢事件循环。"""
    global _pid_cache_ts, _pid_cache_map
    now = time.monotonic()
    with _pid_cache_lock:
        if not force and _pid_cache_map and (now - _pid_cache_ts) < _PID_CACHE_TTL:
            return {k: list(v) for k, v in _pid_cache_map.items()}

    patterns = {
        pid: re.compile(rf"freqtrade.*trade.*{re.escape(meta['config_file'])}", re.IGNORECASE)
        for pid, meta in SHORT_SWING_PRESETS.items()
    }
    found: dict[str, set[int]] = {pid: set() for pid in SHORT_SWING_PRESETS}
    scanned = False
    if psutil is not None:
        try:
            for proc in psutil.process_iter(["pid", "name", "cmdline"]):
                info = proc.info
                name = (info.get("name") or "").lower()
                if "python" not in name:
                    continue
                cmdline = " ".join(info.get("cmdline") or [])
                if not cmdline or "freqtrade" not in cmdline.lower():
                    continue
                proc_pid = int(info["pid"])
                for pid, pat in patterns.items():
                    if pat.search(cmdline):
                        found[pid].add(proc_pid)
            scanned = True
        except Exception:
            scanned = False

    if not scanned and os.name == "nt":
        cmd = (
            "Get-CimInstance Win32_Process | "
            "Where-Object { $_.CommandLine -match 'freqtrade.*trade.*config\\.short-swing' -and $_.Name -match 'python' } | "
            "ForEach-Object { \"$($_.ProcessId)|$($_.CommandLine)\" }"
        )
        try:
            res = subprocess.run(
                ["powershell", "-NoProfile", "-Command", cmd],
                capture_output=True,
                text=True,
                timeout=10,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            for line in res.stdout.splitlines():
                if "|" not in line:
                    continue
                pid_str, cmdline = line.split("|", 1)
                if not pid_str.strip().isdigit():
                    continue
                proc_pid = int(pid_str.strip())
                for pid, pat in patterns.items():
                    if pat.search(cmdline):
                        found[pid].add(proc_pid)
        except Exception:
            pass

    result = {pid: sorted(s) for pid, s in found.items()}
    with _pid_cache_lock:
        _pid_cache_ts = time.monotonic()
        _pid_cache_map = result
    return {k: list(v) for k, v in result.items()}


def _find_preset_pids(preset_id: str, force: bool = False) -> list[int]:
    _get_preset_meta(preset_id)
    return _find_all_preset_pids(force=force).get(preset_id, [])


def _log_summary(log_file: pathlib.Path) -> dict[str, Any]:
    if not log_file.exists():
        return {"latest_heartbeat": None, "error_count": 0, "warning_count": 0, "line_count": 0}
    lines = log_file.read_text(encoding="utf-8", errors="replace").splitlines()
    hb = next((l for l in reversed(lines) if "Bot heartbeat." in l), None)
    errors = sum(1 for l in lines if " - ERROR - " in l or "Traceback" in l)
    warnings = sum(1 for l in lines if " - WARNING - " in l)
    return {
        "latest_heartbeat": hb,
        "error_count": errors,
        "warning_count": warnings,
        "line_count": len(lines),
    }


def get_short_swing_service_status(preset_id: str, force: bool = False) -> dict[str, Any]:
    _get_preset_meta(preset_id)
    log_file = _log_path(preset_id)
    summary = _log_summary(log_file)
    deploy = _k8s_preset_deployment(preset_id, force=force)
    if deploy:
        pods = _k8s_list_all_ss_pods(force=force).get(deploy, [])
        return {
            "preset_id": preset_id,
            "running": len(pods) > 0,
            "pids": pods,
            "mode": "k8s",
            "deployment": deploy,
            "log_file": str(log_file),
            **summary,
        }
    pids = _find_preset_pids(preset_id, force=force)
    return {
        "preset_id": preset_id,
        "running": len(pids) > 0,
        "pids": pids,
        "mode": "process",
        "deployment": None,
        "log_file": str(log_file),
        **summary,
    }


def control_short_swing_service(preset_id: str, action: str) -> dict[str, Any]:
    cfg_path = _config_path(preset_id)
    log_file = _log_path(preset_id)
    if action not in ("start", "stop", "restart"):
        raise ValueError(f"不支持的控制动作: {action}")

    # start / restart：强制先校验 dry_run=true 再执行任何启停或写入状态
    if action in ("start", "restart"):
        cfg = read_short_swing_config(preset_id)
        if not cfg["dry_run"]:
            raise ValueError("安全锁拦截：短线波段后台仅允许 dry_run=true 模拟运行。")

    # 持久化用户的期望运行状态（重建/部署后自动恢复）
    _set_desired_running(preset_id, action != "stop")

    # K3s 独立 Deployment 模式（ss-v3-5x-bot / ss-v3-6x-bot）：与 p5-dashboard Pod 彻底解耦
    deploy = _k8s_preset_deployment(preset_id, force=True)
    if deploy:
        # 顺手清理可能遗留的旧版 Dashboard 子进程，杜绝重复持仓
        stopped_legacy = _kill_local_preset_pids(preset_id)
        patch_res = _k8s_patch_ss_deployment(deploy, action)
        time.sleep(1.2 if action == "stop" else 1.5)
        _invalidate_pid_cache()
        return {
            "action": action,
            "mode": "k8s",
            "deployment": deploy,
            "k8s": patch_res,
            "stopped_pids": stopped_legacy,
            "status": get_short_swing_service_status(preset_id, force=True),
        }

    stopped_pids: list[int] = []
    if action in ("stop", "restart"):
        stopped_pids = _kill_local_preset_pids(preset_id)
        if action == "stop":
            return {"action": "stop", "mode": "process", "stopped_pids": stopped_pids, "status": get_short_swing_service_status(preset_id, force=True)}

    existing = _find_preset_pids(preset_id, force=True)
    if existing:
        return {"action": action, "mode": "process", "already_running": True, "pids": existing, "status": get_short_swing_service_status(preset_id, force=True)}

    log_file.parent.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ, PYTHONUTF8="1")
    meta = _get_preset_meta(preset_id)
    main_db_url = resolve_main_db_url()
    cmd = [
        str(PYTHON_EXE),
        "-m",
        "freqtrade",
        "trade",
        "-c",
        str(cfg_path),
        "--logfile",
        str(log_file),
    ]
    if is_postgres_url(main_db_url):
        _ensure_short_swing_db_ready(main_db_url)
        cmd += ["--db-url", build_preset_pg_url(main_db_url, meta["pg_schema"])]
    creationflags = 0
    startupinfo = None
    if os.name == "nt":
        # Windows 11 下 DETACHED_PROCESS 会触发 Windows Terminal 弹出空白黑框；
        # 改用 CREATE_NO_WINDOW + SW_HIDE 静默后台运行（与 DETACHED_PROCESS 互斥，不可混用）。
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        startupinfo = subprocess.STARTUPINFO()
        startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        startupinfo.wShowWindow = getattr(subprocess, "SW_HIDE", 0)
    with open(os.devnull, "wb") as devnull:
        proc = subprocess.Popen(
            cmd,
            cwd=str(ROOT),
            env=env,
            stdin=devnull,
            stdout=devnull,
            stderr=devnull,
            creationflags=creationflags,
            startupinfo=startupinfo,
            start_new_session=(os.name != "nt"),
        )
    time.sleep(1.5)
    _invalidate_pid_cache()
    return {
        "action": action,
        "mode": "process",
        "launched_pid": proc.pid,
        "stopped_pids": stopped_pids,
        "status": get_short_swing_service_status(preset_id, force=True),
    }


def restore_short_swing_desired_services() -> list[str]:
    """后台启动时自动恢复用户上次已启动（desired_running=TRUE）但当前未运行的短线模拟盘引擎。"""
    if os.environ.get("P5_DASHBOARD_SKIP_MARKET_LOOP") == "1":
        return []
    restored: list[str] = []
    for pid in _list_desired_running_presets():
        try:
            status = get_short_swing_service_status(pid, force=True)
            if status["running"]:
                continue
            control_short_swing_service(pid, "start")
            restored.append(pid)
        except Exception:
            continue
    return restored


def read_short_swing_logs(
    preset_id: str,
    limit: int = 200,
    hide_heartbeat: bool = True,
    level: str = "ALL",
    keyword: str = "",
) -> dict[str, Any]:
    log_file = _log_path(preset_id)
    if not log_file.exists():
        return {"preset_id": preset_id, "log_file": str(log_file), "total": 0, "lines": []}
    raw_lines = log_file.read_text(encoding="utf-8", errors="replace").splitlines()
    out: list[str] = []
    kw = keyword.strip().lower()
    for line in raw_lines:
        if hide_heartbeat and "Bot heartbeat." in line:
            continue
        if level == "ERROR" and (" - ERROR - " not in line and "Traceback" not in line):
            continue
        if level == "WARNING" and " - WARNING - " not in line:
            continue
        if level == "TRADE" and not any(
            k in line for k in ("ShortSwing", "Order", "Long signal", "Short signal", "Exit", "pyramid", "stoploss", "position")
        ):
            continue
        if kw and kw not in line.lower():
            continue
        out.append(line)
    return {
        "preset_id": preset_id,
        "log_file": str(log_file),
        "total": len(out),
        "lines": out[-limit:],
    }


# ---------------------- 3. 只读模拟盘持仓估值（含 V3 加仓与保本锁状态） ----------------------


def _resolve_preset_sqlite_path(cfg: dict[str, Any]) -> pathlib.Path | None:
    db_url = cfg.get("db_url") or ""
    if db_url.startswith("sqlite:///"):
        raw = db_url[len("sqlite:///"):]
        p = pathlib.Path(raw)
        if not p.is_absolute():
            p = ROOT / p
        return p
    return None


def _read_preset_sqlite(db_path: pathlib.Path | None) -> tuple[list[dict[str, Any]], dict[int, list[dict[str, Any]]]]:
    if db_path is None or not db_path.exists():
        return [], {}
    uri = f"file:{db_path.as_posix()}?mode=ro"
    con = sqlite3.connect(uri, uri=True, timeout=5)
    con.row_factory = sqlite3.Row
    try:
        cur = con.cursor()
        trades = [dict(row) for row in cur.execute("SELECT * FROM trades ORDER BY id").fetchall()]
        orders_by_trade: dict[int, list[dict[str, Any]]] = {}
        try:
            for row in cur.execute("SELECT * FROM orders ORDER BY id").fetchall():
                od = dict(row)
                tid = int(od.get("ft_trade_id") or 0)
                orders_by_trade.setdefault(tid, []).append(od)
        except sqlite3.OperationalError:
            pass
        return trades, orders_by_trade
    except sqlite3.OperationalError:
        return [], {}
    finally:
        con.close()


def _read_preset_pg_schema(
    db_url: str, schema: str
) -> tuple[list[dict[str, Any]], dict[int, list[dict[str, Any]]], bool]:
    if schema not in _ALLOWED_PG_SCHEMAS:
        return [], {}, False
    eng = trade_service._get_sa_engine(db_url)
    try:
        with eng.connect() as conn:
            exists = conn.execute(
                text("SELECT to_regclass(:tbl) IS NOT NULL"),
                {"tbl": f"{schema}.trades"},
            ).scalar()
            if not exists:
                return [], {}, False
            trades = [
                dict(r)
                for r in conn.execute(text(f"SELECT * FROM {schema}.trades ORDER BY id")).mappings().all()
            ]
            orders_by_trade: dict[int, list[dict[str, Any]]] = {}
            try:
                for row in conn.execute(text(f"SELECT * FROM {schema}.orders ORDER BY id")).mappings().all():
                    od = dict(row)
                    tid = int(od.get("ft_trade_id") or 0)
                    orders_by_trade.setdefault(tid, []).append(od)
            except Exception:
                pass
            return trades, orders_by_trade, True
    except Exception:
        return [], {}, False


def _read_preset_ledger(
    preset_id: str, cfg: dict[str, Any]
) -> tuple[list[dict[str, Any]], dict[int, list[dict[str, Any]]], dict[str, Any]]:
    meta = _get_preset_meta(preset_id)
    main_url = resolve_main_db_url()
    if is_postgres_url(main_url):
        schema = meta["pg_schema"]
        rows, orders_map, exists = _read_preset_pg_schema(main_url, schema)
        db_name = extract_db_name(main_url)
        return rows, orders_map, {
            "storage_mode": "postgresql",
            "db_exists": exists,
            "db_path": f"PostgreSQL · {db_name}.{schema}",
            "db_rel_path": f"PostgreSQL · {db_name}.{schema}",
            "db_size_kb": 0.0,
            "db_updated_at": None,
            "pg_schema": schema,
        }
    db_path = _resolve_preset_sqlite_path(cfg)
    rows, orders_map = _read_preset_sqlite(db_path)
    exists, size_kb, updated = _file_meta(db_path)
    return rows, orders_map, {
        "storage_mode": "sqlite",
        "db_exists": exists,
        "db_path": str(db_path) if db_path else "",
        "db_rel_path": _fmt_rel_path(db_path),
        "db_size_kb": size_kb,
        "db_updated_at": updated,
        "pg_schema": meta["pg_schema"],
    }


def _parse_anchor_atr(enter_tag: str | None) -> float | None:
    if not isinstance(enter_tag, str):
        return None
    parts = enter_tag.split(":")
    if len(parts) != 4:
        return None
    try:
        atr = float(parts[2])
        return atr if math.isfinite(atr) and atr > 0 else None
    except ValueError:
        return None


def get_short_swing_portfolio(preset_id: str, market_by_pair: dict[str, dict[str, Any]]) -> dict[str, Any]:
    cfg = read_short_swing_config(preset_id)
    ss = cfg["short_swing"]
    initial_wallet = float(cfg["dry_run_wallet"])
    rows, orders_by_trade, ledger_meta = _read_preset_ledger(preset_id, cfg)

    open_raw = [r for r in rows if r.get("is_open")]
    closed_raw = [r for r in rows if not r.get("is_open")]
    realized_pnl = sum(float(r.get("close_profit_abs") or 0.0) for r in closed_raw)
    realized_wallet = initial_wallet + realized_pnl

    pyr_arm = float(ss.get("pyramid_arm_atr") or 0.0)
    pyr_max = int(ss.get("pyramid_max_adds") or 0)
    pyr_be = float(ss.get("pyramid_lock_be_offset") or 0.002)

    open_positions = []
    tot_unreal_net = 0.0
    tot_margin = 0.0
    tot_notional = 0.0
    tot_funding = 0.0

    for t in open_raw:
        tid = int(t["id"])
        pair = t["pair"]
        m = market_by_pair.get(pair)
        is_short = bool(t["is_short"])
        direction = -1.0 if is_short else 1.0
        amount = float(t["amount"])
        open_rate = float(t["open_rate"])
        stake = float(t["stake_amount"])
        leverage = float(t["leverage"])
        fee_open = float(t.get("fee_open") or 0.00075)
        fee_close = float(t.get("fee_close") or 0.00075)
        funding = float(t.get("funding_fees") or 0.0)
        stop_loss = float(t["stop_loss"]) if t.get("stop_loss") is not None else None
        liq_price = float(t["liquidation_price"]) if t.get("liquidation_price") is not None else None

        entry_side = "sell" if is_short else "buy"
        t_orders = orders_by_trade.get(tid, [])
        filled_entries = [
            o for o in t_orders
            if o.get("ft_order_side") == entry_side and o.get("status") == "closed" and float(o.get("filled") or 0.0) > 0
        ]
        entry_count = max(len(filled_entries), 1)
        is_pyramided = entry_count > 1
        first_entry_px = float(filled_entries[0].get("average") or filled_entries[0].get("price") or open_rate) if filled_entries else open_rate
        entry_atr = _parse_anchor_atr(t.get("enter_tag"))

        pyr_trigger_price = None
        if pyr_max > 0 and pyr_arm > 0 and not is_pyramided and entry_atr:
            pyr_trigger_price = first_entry_px + direction * pyr_arm * entry_atr

        be_locked = False
        if is_pyramided and stop_loss is not None:
            expected_be = open_rate * (1.0 - pyr_be if is_short else 1.0 + pyr_be)
            be_locked = (stop_loss <= expected_be * 1.001) if is_short else (stop_loss >= expected_be * 0.999)

        cur_px = float(m["live"]) if m else open_rate
        mark_px = float(m["mark"]) if m else open_rate
        gross = direction * amount * (cur_px - open_rate)
        est_fees = amount * (open_rate * fee_open + cur_px * fee_close)
        net_unreal = gross - est_fees + funding
        roi_pct = net_unreal / stake * 100.0 if stake > 0 else 0.0
        px_move_pct = direction * (cur_px - open_rate) / open_rate * 100.0 if open_rate > 0 else 0.0
        dist_to_stop_pct = direction * (cur_px - stop_loss) / cur_px * 100.0 if (stop_loss and cur_px > 0) else None
        dist_to_liq_pct = direction * (cur_px - liq_price) / cur_px * 100.0 if (liq_price and cur_px > 0) else None

        tot_margin += stake
        tot_notional += amount * cur_px
        tot_funding += funding
        tot_unreal_net += net_unreal

        open_positions.append({
            "id": tid,
            "pair": pair,
            "symbol": pair.split("/")[0],
            "side": "SHORT" if is_short else "LONG",
            "is_short": is_short,
            "open_date_utc": str(t.get("open_date") or ""),
            "open_rate": open_rate,
            "current_rate": cur_px,
            "mark_price": mark_px,
            "price_move_pct": round(px_move_pct, 3),
            "amount": amount,
            "stake_amount": round(stake, 4),
            "leverage": leverage,
            "notional_usdt": round(amount * cur_px, 2),
            "funding_fees": round(funding, 4),
            "net_unreal_usdt": round(net_unreal, 4),
            "roi_margin_pct": round(roi_pct, 2),
            "stop_loss": stop_loss,
            "dist_to_stop_pct": round(dist_to_stop_pct, 2) if dist_to_stop_pct is not None else None,
            "liquidation_price": liq_price,
            "dist_to_liq_pct": round(dist_to_liq_pct, 2) if dist_to_liq_pct is not None else None,
            "entry_count": entry_count,
            "is_pyramided": is_pyramided,
            "be_locked": be_locked,
            "pyr_trigger_price": round(pyr_trigger_price, 4) if pyr_trigger_price is not None else None,
            "enter_tag": t.get("enter_tag"),
        })

    closed_trades = []
    wins = 0
    for t in reversed(closed_raw[-100:]):
        tid = int(t["id"])
        is_short = bool(t["is_short"])
        pnl = float(t.get("close_profit_abs") or 0.0)
        if pnl > 0:
            wins += 1
        entry_side = "sell" if is_short else "buy"
        t_orders = orders_by_trade.get(tid, [])
        entry_cnt = sum(1 for o in t_orders if o.get("ft_order_side") == entry_side and o.get("status") == "closed")
        closed_trades.append({
            "id": tid,
            "pair": t["pair"],
            "symbol": t["pair"].split("/")[0],
            "side": "SHORT" if is_short else "LONG",
            "open_date_utc": str(t.get("open_date") or ""),
            "close_date_utc": str(t.get("close_date") or ""),
            "open_rate": float(t["open_rate"]),
            "close_rate": float(t["close_rate"]) if t.get("close_rate") is not None else None,
            "stake_amount": round(float(t["stake_amount"]), 2),
            "leverage": float(t["leverage"]),
            "profit_abs": round(pnl, 4),
            "profit_pct": round(float(t.get("close_profit") or 0.0) * 100.0, 2),
            "funding_fees": round(float(t.get("funding_fees") or 0.0), 4),
            "exit_reason": str(t.get("exit_reason") or ""),
            "is_pyramided": entry_cnt > 1,
        })

    total_equity = realized_wallet + tot_unreal_net
    free_margin = max(0.0, realized_wallet - tot_margin)
    return {
        "preset_id": preset_id,
        "storage_mode": ledger_meta["storage_mode"],
        "pg_schema": ledger_meta["pg_schema"],
        "db_exists": bool(ledger_meta["db_exists"]),
        "db_path": str(ledger_meta["db_path"]),
        "initial_wallet_usdt": round(initial_wallet, 2),
        "realized_wallet_usdt": round(realized_wallet, 2),
        "realized_pnl_usdt": round(realized_pnl, 2),
        "unrealized_pnl_usdt": round(tot_unreal_net, 2),
        "total_equity_usdt": round(total_equity, 2),
        "total_return_pct": round((total_equity / initial_wallet - 1.0) * 100.0, 2) if initial_wallet > 0 else 0.0,
        "used_margin_usdt": round(tot_margin, 2),
        "free_margin_usdt": round(free_margin, 2),
        "total_notional_usdt": round(tot_notional, 2),
        "effective_leverage": round(tot_notional / total_equity, 2) if total_equity > 0 else 0.0,
        "funding_fees_usdt": round(tot_funding, 4),
        "open_count": len(open_positions),
        "closed_count": len(closed_raw),
        "win_rate_pct": round(wins / len(closed_trades) * 100.0, 1) if closed_trades else 0.0,
        "open_positions": open_positions,
        "closed_trades": closed_trades,
    }


def _load_archived_preset_summary(preset_id: str) -> dict[str, Any] | None:
    meta = _get_preset_meta(preset_id)
    folder, key = meta["report_source"]
    path = _resolve_report_file(folder, "summary.json")
    data = _load_json_cached(path)
    return data.get(key) if isinstance(data, dict) else None


def _fmt_rel_path(path: pathlib.Path | None) -> str:
    if path is None:
        return ""
    try:
        return path.resolve().relative_to(ROOT.resolve()).as_posix()
    except Exception:
        return str(path).replace("\\", "/")


def _file_meta(path: pathlib.Path | None) -> tuple[bool, float, str | None]:
    if path is None or not path.exists():
        return False, 0.0, None
    try:
        st = path.stat()
        mtime = datetime.datetime.fromtimestamp(st.st_mtime, tz=datetime.timezone.utc).isoformat()
        return True, round(st.st_size / 1024.0, 2), mtime
    except OSError:
        return False, 0.0, None


def get_short_swing_storage_inventory() -> dict[str, Any]:
    """实时盘点 5 套短线波段预设的模拟盘账本（PostgreSQL / SQLite）、运行日志、审计报表与本地历史行情库。"""
    main_url = resolve_main_db_url()
    pg = is_postgres_url(main_url)
    db_name = extract_db_name(main_url)
    dryrun_ledgers: list[dict[str, Any]] = []
    for pid, meta in SHORT_SWING_PRESETS.items():
        pcfg = read_short_swing_config(pid)
        pstat = get_short_swing_service_status(pid)
        prows, _, lmeta = _read_preset_ledger(pid, pcfg)
        open_cnt = sum(1 for r in prows if r.get("is_open"))
        closed_raw = [r for r in prows if not r.get("is_open")]
        init_w = float(pcfg.get("dry_run_wallet", 1000.0))
        realized_pnl = sum(float(r.get("close_profit_abs") or 0.0) for r in closed_raw)
        log_path = _log_path(pid)
        log_exists, log_size_kb, log_updated = _file_meta(log_path)
        dryrun_ledgers.append({
            "preset_id": pid,
            "name": meta["name"],
            "short_name": meta["short_name"],
            "version": meta["version"],
            "config_file": meta["config_file"],
            "config_rel_path": f"user_data/{meta['config_file']}",
            "timeframe": pcfg["timeframe"],
            "leverage": float(pcfg["short_swing"].get("research_leverage", 5.0)),
            "storage_mode": lmeta["storage_mode"],
            "pg_schema": meta["pg_schema"],
            "db_rel_path": lmeta["db_rel_path"],
            "db_exists": lmeta["db_exists"],
            "db_size_kb": lmeta["db_size_kb"],
            "db_updated_at": lmeta["db_updated_at"],
            "open_count": open_cnt,
            "closed_count": len(closed_raw),
            "initial_wallet_usdt": round(init_w, 2),
            "realized_wallet_usdt": round(init_w + realized_pnl, 2),
            "realized_pnl_usdt": round(realized_pnl, 2),
            "log_rel_path": _fmt_rel_path(log_path),
            "log_exists": log_exists,
            "log_size_kb": log_size_kb,
            "log_updated_at": log_updated,
            "running": pstat["running"],
            "pids": pstat["pids"],
        })

    audit_specs = [
        ("v3_audit", "V3 完整审计报告（5x 1,006.2x & 6x 1,081.2x）", "V3", _resolve_report_file("gate-20261208-v3")),
        ("v4_audit", "V4 三速共识审计报告", "V4", _resolve_report_file("gate-20261208-v4")),
        ("v2_audit", "V2 对照审计报告（均衡 / 5m / 15m / 30m）", "V2", _resolve_report_file("gate-20261207-v2")),
        ("v1_audit", "V1 原始双层超级趋势基线报告", "V1", _resolve_report_file("gate-20261207")),
        ("custom_runs", "后台自定义在线回测历史档案", "CUSTOM", CUSTOM_RUNS_FILE),
    ]
    audit_reports: list[dict[str, Any]] = []
    for aid, label, ver, fpath in audit_specs:
        exists, size_kb, updated = _file_meta(fpath)
        entry_count = 0
        if exists:
            parsed = _load_json_cached(fpath)
            entry_count = len(parsed) if isinstance(parsed, (list, dict)) else 0
        audit_reports.append({
            "id": aid,
            "label": label,
            "version": ver,
            "rel_path": _fmt_rel_path(fpath),
            "exists": exists,
            "size_kb": size_kb,
            "updated_at": updated,
            "entry_count": entry_count,
        })

    futures_dir = SHORT_SWING_DATADIR / "futures"
    fcache_key = str(futures_dir)
    now_m = time.monotonic()
    fcached = _feather_cache.get(fcache_key)
    if fcached and (now_m - fcached[0]) < _FEATHER_CACHE_TTL:
        market_data = fcached[1]
    else:
        feather_files: list[dict[str, Any]] = []
        pairs_found: set[str] = set()
        tfs_found: set[str] = set()
        total_bytes = 0
        if futures_dir.exists():
            for fpath in sorted(futures_dir.glob("*.feather")):
                try:
                    st = fpath.stat()
                    total_bytes += st.st_size
                    mtime = datetime.datetime.fromtimestamp(st.st_mtime, tz=datetime.timezone.utc).isoformat()
                except OSError:
                    continue
                stem = fpath.stem  # e.g. BTC_USDT_USDT-30m-futures
                parts = stem.split("-")
                sym = parts[0].split("_")[0] if parts else stem
                tf = parts[1] if len(parts) >= 2 else ""
                kind = parts[2] if len(parts) >= 3 else "futures"
                pairs_found.add(sym)
                if tf:
                    tfs_found.add(tf)
                feather_files.append({
                    "name": fpath.name,
                    "symbol": sym,
                    "timeframe": tf,
                    "kind": kind,
                    "size_mb": round(st.st_size / (1024.0 * 1024.0), 2),
                    "updated_at": mtime,
                })

        core_ready = all(
            (futures_dir / f"{sym}_USDT_USDT-{tf}-futures.feather").exists()
            for sym in ("BTC", "ETH", "SOL")
            for tf in ("5m", "15m", "30m", "1h")
        )
        market_data = {
            "rel_dir": _fmt_rel_path(futures_dir),
            "exists": futures_dir.exists(),
            "core_ready": core_ready,
            "file_count": len(feather_files),
            "total_size_mb": round(total_bytes / (1024.0 * 1024.0), 2),
            "symbols": sorted(pairs_found),
            "timeframes": sorted(tfs_found, key=lambda x: TF_SECONDS.get(x, 3600)),
            "files": feather_files,
        }
        _feather_cache[fcache_key] = (now_m, market_data)

    return {
        "storage_backend": "postgresql" if pg else "sqlite",
        "database_name": db_name,
        "dryrun_ledgers": dryrun_ledgers,
        "audit_reports": audit_reports,
        "market_data": market_data,
    }


def get_short_swing_overview(preset_id: str, market_by_pair: dict[str, dict[str, Any]]) -> dict[str, Any]:
    cfg = read_short_swing_config(preset_id)
    portfolio = get_short_swing_portfolio(preset_id, market_by_pair)
    service = get_short_swing_service_status(preset_id)
    archived = _load_archived_preset_summary(preset_id)

    presets_summary = []
    for pid, meta in SHORT_SWING_PRESETS.items():
        pcfg = read_short_swing_config(pid)
        pstat = get_short_swing_service_status(pid)
        parch = _load_archived_preset_summary(pid)
        full = (parch or {}).get("full_2021_2026") or {}
        oos = (parch or {}).get("holdout_2025_2026") or {}
        stress = (parch or {}).get("full_2021_2026_stress") or {}
        ex21 = (parch or {}).get("ex21_2022_2026")
        prows, _, _ = _read_preset_ledger(pid, pcfg)
        open_cnt = sum(1 for r in prows if r.get("is_open"))
        presets_summary.append({
            "id": pid,
            "name": meta["name"],
            "short_name": meta["short_name"],
            "version": meta["version"],
            "badge": meta["badge"],
            "description": meta["description"],
            "timeframe": pcfg["timeframe"],
            "leverage": float(pcfg["short_swing"].get("research_leverage", 5.0)),
            "pyramid_enabled": int(pcfg["short_swing"].get("pyramid_max_adds", 0)) > 0,
            "running": pstat["running"],
            "open_count": open_cnt,
            "audited_full_return_pct": round(float(full.get("net_return_pct", 0.0)), 2) if full else None,
            "audited_full_final_usdt": round(float(full.get("final_balance_usdt", 0.0)), 2) if full else None,
            "audited_oos_return_pct": round(float(oos.get("net_return_pct", 0.0)), 2) if oos else None,
            "audited_ex21_multiple": float(ex21["final_balance_usdt"]) / float(ex21["starting_balance_usdt"]) if ex21 else None,
            "audited_stress_return_pct": round(float(stress.get("net_return_pct", 0.0)), 2) if stress else None,
            "audited_calmar": round(float(full.get("calmar_ratio", 0.0)), 2) if full else None,
            "audited_closed_dd_pct": round(float(full.get("closed_drawdown_pct", 0.0)), 2) if full else None,
        })

    return {
        "preset_id": preset_id,
        "config": cfg,
        "service": service,
        "portfolio": portfolio,
        "audited": archived,
        "presets": presets_summary,
        "storage": get_short_swing_storage_inventory(),
        "updated_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
    }


# ---------------------- 4. 多周期 K 线拉取 + 因果双层超级趋势计算 ----------------------


def _fetch_gate_candles_rest(pair: str, timeframe: str, count: int) -> pd.DataFrame | None:
    contract = PAIR_TO_CONTRACT[pair]
    url = "https://api.gateio.ws/api/v4/futures/usdt/candlesticks"
    try:
        with httpx.Client(timeout=6.0) as client:
            resp = client.get(url, params={"contract": contract, "interval": timeframe, "limit": min(count, 1000)})
            resp.raise_for_status()
            raw = resp.json()
    except Exception:
        return None
    if not isinstance(raw, list) or len(raw) < 50:
        return None
    rows = []
    for item in raw:
        try:
            rows.append((
                int(item["t"]),
                float(item["o"]),
                float(item["h"]),
                float(item["l"]),
                float(item["c"]),
                float(item.get("v", 0.0)),
            ))
        except (KeyError, TypeError, ValueError):
            continue
    if len(rows) < 50:
        return None
    df = pd.DataFrame(rows, columns=["ts", "open", "high", "low", "close", "volume"]).sort_values("ts").drop_duplicates("ts").reset_index(drop=True)
    return df


def _load_local_feather_candles(pair: str, timeframe: str, count: int) -> pd.DataFrame | None:
    base = pair.split("/")[0]
    fpath = SHORT_SWING_DATADIR / "futures" / f"{base}_USDT_USDT-{timeframe}-futures.feather"
    if not fpath.exists():
        return None
    try:
        df = pd.read_feather(fpath)
    except Exception:
        return None
    if df.empty:
        return None
    tail = df.tail(count).copy().reset_index(drop=True)
    tail["ts"] = tail["date"].dt.as_unit("s").astype("int64")
    return tail[["ts", "open", "high", "low", "close", "volume"]]


def _load_candles_for_chart(pair: str, timeframe: str, count: int) -> tuple[pd.DataFrame, str]:
    now = time.time()
    ckey = (pair, timeframe, count)
    cached = _chart_cache.get(ckey)
    if cached and (now - cached[0]) < _CHART_CACHE_TTL:
        return cached[1], cached[2]

    df = None
    source = "local_feather"
    if os.environ.get("P5_DASHBOARD_SKIP_MARKET_LOOP") != "1":
        df = _fetch_gate_candles_rest(pair, timeframe, count)
        if df is not None:
            source = "gate_live_rest"
    if df is None:
        df = _load_local_feather_candles(pair, timeframe, count)
        source = "local_feather"
    if df is None or df.empty:
        raise RuntimeError(f"无法获取 {pair} {timeframe} K 线数据（请先导入历史数据或检查 Gate 网络连通性）。")
    _chart_cache[ckey] = (now, df, source)
    return df, source


def _calc_ema_arr(closes: np.ndarray, period: int) -> np.ndarray:
    n = len(closes)
    out = np.zeros(n, dtype=np.float64)
    if n == 0 or period <= 0:
        return out
    alpha = 2.0 / (period + 1.0)
    out[0] = closes[0]
    for i in range(1, n):
        out[i] = alpha * closes[i] + (1.0 - alpha) * out[i - 1]
    return out


def _calc_wilder_atr_arr(highs: np.ndarray, lows: np.ndarray, closes: np.ndarray, period: int) -> np.ndarray:
    n = len(closes)
    out = np.zeros(n, dtype=np.float64)
    if n <= period or period <= 0:
        return out
    tr = np.zeros(n, dtype=np.float64)
    for i in range(1, n):
        pc = closes[i - 1]
        tr[i] = max(highs[i] - lows[i], abs(highs[i] - pc), abs(lows[i] - pc))
    atr = float(np.mean(tr[1:period + 1]))
    out[period] = atr
    for i in range(period + 1, n):
        atr += (tr[i] - atr) / period
        out[i] = atr
    return out


def _calc_supertrend_arr(
    highs: np.ndarray, lows: np.ndarray, closes: np.ndarray, atr: np.ndarray, mult: float, start_idx: int
) -> tuple[np.ndarray, np.ndarray]:
    n = len(closes)
    upper = np.zeros(n, dtype=np.float64)
    lower = np.zeros(n, dtype=np.float64)
    direction = np.zeros(n, dtype=np.int8)
    band = np.zeros(n, dtype=np.float64)
    for i in range(start_idx, n):
        hl2 = 0.5 * (highs[i] + lows[i])
        bu = hl2 + mult * atr[i]
        bl = hl2 - mult * atr[i]
        if i == start_idx:
            upper[i], lower[i], direction[i], band[i] = bu, bl, 1, bl
            continue
        upper[i] = bu if (bu < upper[i - 1] or closes[i - 1] > upper[i - 1]) else upper[i - 1]
        lower[i] = bl if (bl > lower[i - 1] or closes[i - 1] < lower[i - 1]) else lower[i - 1]
        if direction[i - 1] == 1:
            direction[i] = -1 if closes[i] < lower[i] else 1
        else:
            direction[i] = 1 if closes[i] > upper[i] else -1
        band[i] = lower[i] if direction[i] == 1 else upper[i]
    return direction, band


def get_short_swing_chart(
    preset_id: str,
    symbol: str,
    timeframe: str | None,
    limit: int,
    market_by_pair: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    sym = symbol.upper()
    if sym not in SYMBOL_TO_PAIR:
        raise ValueError(f"不支持的交易对: {symbol}")
    pair = SYMBOL_TO_PAIR[sym]
    cfg = read_short_swing_config(preset_id)
    ss = cfg["short_swing"]
    tf = timeframe or cfg["timeframe"]
    if tf not in TF_SECONDS:
        raise ValueError(f"不支持的周期: {tf}")

    atr_p = int(ss["atr_period"])
    atr_long_p = int(ss.get("atr_long_period") or 0)
    min_vr = float(ss.get("min_vol_ratio") or 0.0)
    fast_m = float(ss["fast_mult"])
    slow_m = float(ss["slow_mult"])
    ema_f_p = int(ss.get("ema_fast_period") or 0)
    ema_s_p = int(ss.get("ema_slow_period") or 0)

    warmup = max(atr_p * 4 + 10, atr_long_p + 10, ema_s_p + 10, 220)
    fetch_count = min(max(limit + warmup, 420), 950)
    df, source = _load_candles_for_chart(pair, tf, fetch_count)

    ts = df["ts"].to_numpy(dtype=np.int64)
    opens = df["open"].to_numpy(dtype=np.float64)
    highs = df["high"].to_numpy(dtype=np.float64)
    lows = df["low"].to_numpy(dtype=np.float64)
    closes = df["close"].to_numpy(dtype=np.float64)
    vols = df["volume"].to_numpy(dtype=np.float64)
    n = len(ts)

    atr = _calc_wilder_atr_arr(highs, lows, closes, atr_p)
    atr_long = _calc_wilder_atr_arr(highs, lows, closes, atr_long_p) if atr_long_p > 0 else np.zeros(n)
    f_dir, f_band = _calc_supertrend_arr(highs, lows, closes, atr, fast_m, min(atr_p + 1, max(n - 1, 0)))
    s_dir, s_band = _calc_supertrend_arr(highs, lows, closes, atr, slow_m, min(atr_p + 1, max(n - 1, 0)))
    slow_vote = s_dir
    if ss.get("consensus_mode") == 1:
        trend_start = min(atr_p + 1, max(n - 1, 0))
        narrow, _ = _calc_supertrend_arr(highs, lows, closes, atr, slow_m * 0.75, trend_start)
        wide, _ = _calc_supertrend_arr(highs, lows, closes, atr, slow_m * 1.25, trend_start)
        slow_vote = narrow + s_dir + wide
    fast_reentry_only = bool(ss.get("fast_reentry_only"))
    ema_f = _calc_ema_arr(closes, ema_f_p) if ema_f_p > 0 else np.zeros(n)
    ema_s = _calc_ema_arr(closes, ema_s_p) if ema_s_p > 0 else np.zeros(n)

    sig_start = max(atr_p + 2, atr_long_p + 2, ema_s_p + 1)
    view_start = max(n - limit, sig_start)

    candles = []
    fast_line = []
    slow_line = []
    ema_fast_line = []
    ema_slow_line = []
    markers = []

    for i in range(view_start, n):
        t_val = int(ts[i])
        candles.append({
            "time": t_val,
            "open": round(float(opens[i]), 6),
            "high": round(float(highs[i]), 6),
            "low": round(float(lows[i]), 6),
            "close": round(float(closes[i]), 6),
            "volume": round(float(vols[i]), 4),
        })
        if f_band[i] > 0:
            fast_line.append({"time": t_val, "value": round(float(f_band[i]), 6), "dir": int(f_dir[i])})
        if s_band[i] > 0:
            slow_line.append({"time": t_val, "value": round(float(s_band[i]), 6), "dir": int(s_dir[i])})
        if ema_f_p > 0 and ema_f[i] > 0:
            ema_fast_line.append({"time": t_val, "value": round(float(ema_f[i]), 6)})
        if ema_s_p > 0 and ema_s[i] > 0:
            ema_slow_line.append({"time": t_val, "value": round(float(ema_s[i]), 6)})

        if i > sig_start and vols[i] > 0 and atr[i] > 0:
            vr_ok = True
            if atr_long_p > 0 and min_vr > 0:
                vr_ok = atr_long[i] > 0 and (atr[i] / atr_long[i]) >= min_vr
            exit_l = slow_vote[i] < 0 <= slow_vote[i - 1]
            exit_s = slow_vote[i] > 0 >= slow_vote[i - 1]
            if exit_l:
                markers.append({"time": t_val, "position": "aboveBar", "color": "#f59e0b", "shape": "circle", "text": "平多"})
            if exit_s:
                markers.append({"time": t_val, "position": "belowBar", "color": "#f59e0b", "shape": "circle", "text": "平空"})
            if vr_ok:
                flip_up = f_dir[i] == 1 and f_dir[i - 1] == -1
                flip_dn = f_dir[i] == -1 and f_dir[i - 1] == 1
                s_up = not fast_reentry_only and exit_s and f_dir[i] == 1
                s_dn = not fast_reentry_only and exit_l and f_dir[i] == -1
                ok_l = ema_f_p == 0 or ema_f[i] > ema_s[i]
                ok_s = ema_f_p == 0 or ema_f[i] < ema_s[i]
                if ((flip_up and slow_vote[i] > 0) or s_up) and ok_l:
                    markers.append({"time": t_val, "position": "belowBar", "color": "#10b981", "shape": "arrowUp", "text": "做多"})
                elif ((flip_dn and slow_vote[i] < 0) or s_dn) and ok_s:
                    markers.append({"time": t_val, "position": "aboveBar", "color": "#f43f5e", "shape": "arrowDown", "text": "做空"})

    last_i = n - 1
    last_vr = float(atr[last_i] / atr_long[last_i]) if (atr_long_p > 0 and atr_long[last_i] > 0) else 1.0
    vol_gate_open = True if (atr_long_p == 0 or min_vr <= 0) else (last_vr >= min_vr)
    portfolio = get_short_swing_portfolio(preset_id, market_by_pair)
    open_pos = next((p for p in portfolio["open_positions"] if p["pair"] == pair), None)
    live_snap = market_by_pair.get(pair)
    if source == "gate_live_rest" and live_snap and candles:
        live_px = float(live_snap["live"])
        if live_px > 0:
            last_c = candles[-1]
            last_c["close"] = round(live_px, 6)
            if live_px > last_c["high"]:
                last_c["high"] = round(live_px, 6)
            if live_px < last_c["low"]:
                last_c["low"] = round(live_px, 6)

    return {
        "preset_id": preset_id,
        "symbol": sym,
        "pair": pair,
        "timeframe": tf,
        "source": source,
        "params": {
            "atr_period": atr_p,
            "atr_long_period": atr_long_p,
            "min_vol_ratio": min_vr,
            "fast_mult": fast_m,
            "slow_mult": slow_m,
            "ema_fast_period": ema_f_p,
            "ema_slow_period": ema_s_p,
            "pyramid_arm_atr": float(ss.get("pyramid_arm_atr") or 0.0),
            "pyramid_max_adds": int(ss.get("pyramid_max_adds") or 0),
        },
        "latest": {
            "time": int(ts[last_i]),
            "close": round(float(closes[last_i]), 6),
            "live": float(live_snap["live"]) if live_snap else round(float(closes[last_i]), 6),
            "atr": round(float(atr[last_i]), 6),
            "atr_pct": round(float(atr[last_i] / closes[last_i] * 100.0), 3) if closes[last_i] > 0 else 0.0,
            "vol_ratio": round(last_vr, 3),
            "vol_gate_open": vol_gate_open,
            "fast_dir": int(f_dir[last_i]),
            "slow_dir": int(np.sign(slow_vote[last_i])),
            "fast_band": round(float(f_band[last_i]), 6),
            "slow_band": round(float(s_band[last_i]), 6),
            "ema_fast": round(float(ema_f[last_i]), 6) if ema_f_p > 0 else None,
            "ema_slow": round(float(ema_s[last_i]), 6) if ema_s_p > 0 else None,
            "ema_bull": bool(ema_f[last_i] > ema_s[last_i]) if ema_f_p > 0 else None,
        },
        "position": open_pos,
        "candles": candles,
        "fast_st": fast_line,
        "slow_st": slow_line,
        "ema_fast": ema_fast_line,
        "ema_slow": ema_slow_line,
        "markers": markers[-80:],
    }


# ---------------------- 5. 审计回测对比 & 云端在线回测（PostgreSQL / SQLite 双后端持久化） ----------------------


def _read_legacy_custom_runs_file() -> list[dict[str, Any]]:
    if not CUSTOM_RUNS_FILE.exists():
        return []
    try:
        data = json.loads(CUSTOM_RUNS_FILE.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except Exception:
        return []


def _insert_custom_run_db(record: dict[str, Any]) -> None:
    eng, pg = _ensure_short_swing_db_ready()
    j = lambda name: f"CAST(:{name} AS JSONB)" if pg else f":{name}"
    params = record.get("params") or {}
    with eng.begin() as conn:
        conn.execute(
            text(
                f"""
                INSERT INTO short_swing_backtest_runs (
                    id, run_type, name, version, base_preset, timeframe, leverage, pyramid_enabled,
                    timerange, fee, starting_balance, status,
                    report_file, params_json, created_by, created_at, sort_order
                ) VALUES (
                    :id, 'custom_run', :name, 'CUSTOM', :base_preset, :timeframe, :leverage, :pyramid_enabled,
                    :timerange, :fee, :starting_balance, :status,
                    '', {j('params_json')}, :created_by, :created_at, 1000
                )
                """
            ),
            {
                "id": record["id"],
                "name": record["name"],
                "base_preset": record["base_preset"],
                "timeframe": record["timeframe"],
                "leverage": float(params.get("research_leverage", 5.0)),
                "pyramid_enabled": int(params.get("pyramid_max_adds", 0)) > 0,
                "timerange": record["timerange"],
                "fee": float(record["fee"]),
                "starting_balance": float(record["starting_balance"]),
                "status": record["status"],
                "params_json": _json_dumps(params),
                "created_by": record["created_by"],
                "created_at": record["created_at"],
            },
        )


def _update_custom_run_db(
    run_id: str,
    status: str,
    elapsed_sec: float,
    finished_at: str,
    summary: dict[str, Any] | None = None,
    error: str | None = None,
) -> None:
    eng, pg = _ensure_short_swing_db_ready()
    sum_expr = "CAST(:summary_json AS JSONB)" if pg else ":summary_json"
    with eng.begin() as conn:
        conn.execute(
            text(
                f"""
                UPDATE short_swing_backtest_runs
                SET status = :status,
                    elapsed_sec = :elapsed_sec,
                    finished_at = :finished_at,
                    net_return_pct = :net_return_pct,
                    final_balance_usdt = :final_balance_usdt,
                    max_dd_pct = :max_dd_pct,
                    calmar_ratio = :calmar_ratio,
                    profit_factor = :profit_factor,
                    trades_count = :trades_count,
                    summary_json = {sum_expr},
                    error = :error
                WHERE id = :id AND run_type = 'custom_run'
                """
            ),
            {
                "id": run_id,
                "status": status,
                "elapsed_sec": elapsed_sec,
                "finished_at": finished_at,
                "net_return_pct": float(summary["net_return_pct"]) if summary and summary.get("net_return_pct") is not None else None,
                "final_balance_usdt": float(summary["final_balance_usdt"]) if summary and summary.get("final_balance_usdt") is not None else None,
                "max_dd_pct": float(summary["relative_drawdown_pct"]) if summary and summary.get("relative_drawdown_pct") is not None else None,
                "calmar_ratio": float(summary["calmar_ratio"]) if summary and summary.get("calmar_ratio") is not None else None,
                "profit_factor": float(summary["profit_factor"]) if summary and summary.get("profit_factor") is not None else None,
                "trades_count": int(summary["trades"]) if summary and summary.get("trades") is not None else None,
                "summary_json": _json_dumps(summary),
                "error": error,
            },
        )


def _load_audited_from_files() -> list[dict[str, Any]]:
    audited_entries: list[dict[str, Any]] = []
    loaded_files: dict[str, dict[str, Any]] = {}
    for cid, label, ver, tf, lev, pyr, folder, key, retest_tpl in AUDITED_CATALOG:
        fpath = _resolve_report_file(folder, "summary.json")
        if folder not in loaded_files:
            if fpath.exists():
                try:
                    loaded_files[folder] = json.loads(fpath.read_text(encoding="utf-8"))
                except Exception:
                    loaded_files[folder] = {}
            else:
                loaded_files[folder] = {}
        payload = loaded_files[folder].get(key)
        if not payload:
            continue
        audited_entries.append({
            "id": cid,
            "name": label,
            "version": ver,
            "timeframe": tf,
            "leverage": lev,
            "pyramid_enabled": pyr,
            "report_file": _fmt_rel_path(fpath),
            "retest_template": retest_tpl,
            "development_2021_2024": payload.get("development_2021_2024"),
            "holdout_2025_2026": payload.get("holdout_2025_2026"),
            "full_2021_2026": payload.get("full_2021_2026"),
            "full_2021_2026_stress": payload.get("full_2021_2026_stress"),
        })
    return audited_entries


def get_short_swing_backtests() -> dict[str, Any]:
    audited_entries: list[dict[str, Any]] = []
    custom_runs: list[dict[str, Any]] = []
    storage_backend = "sqlite"
    try:
        eng, pg = _ensure_short_swing_db_ready()
        storage_backend = "postgresql" if pg else "sqlite"
        with eng.connect() as conn:
            seed_rows = conn.execute(
                text(
                    "SELECT * FROM short_swing_backtest_runs "
                    "WHERE run_type = 'seed_audit' ORDER BY sort_order ASC"
                )
            ).mappings().all()
            for r in seed_rows:
                raw_id = str(r["id"])
                cid = raw_id[len("audit_"):] if raw_id.startswith("audit_") else raw_id
                audited_entries.append({
                    "id": cid,
                    "name": r["name"],
                    "version": r["version"],
                    "timeframe": r["timeframe"],
                    "leverage": float(r["leverage"]),
                    "pyramid_enabled": bool(r["pyramid_enabled"]),
                    "report_file": r["report_file"] or "",
                    "retest_template": _json_loads(r["retest_template_json"]),
                    "development_2021_2024": _json_loads(r["development_json"]),
                    "holdout_2025_2026": _json_loads(r["holdout_json"]),
                    "full_2021_2026": _json_loads(r["full_json"]),
                    "full_2021_2026_stress": _json_loads(r["stress_json"]),
                })
            custom_rows = conn.execute(
                text(
                    "SELECT * FROM short_swing_backtest_runs "
                    "WHERE run_type = 'custom_run' ORDER BY created_at DESC LIMIT 50"
                )
            ).mappings().all()
            for r in custom_rows:
                custom_runs.append({
                    "id": str(r["id"]),
                    "name": r["name"],
                    "base_preset": r["base_preset"],
                    "timeframe": r["timeframe"],
                    "timerange": r["timerange"],
                    "fee": float(r["fee"]),
                    "starting_balance": float(r["starting_balance"]),
                    "params": _json_loads(r["params_json"]) or {},
                    "status": r["status"],
                    "created_by": r["created_by"],
                    "created_at": r["created_at"],
                    "finished_at": r["finished_at"],
                    "elapsed_sec": r["elapsed_sec"],
                    "summary": _json_loads(r["summary_json"]),
                    "error": r["error"],
                })
    except Exception:
        audited_entries = _load_audited_from_files()
        custom_runs = list(reversed(_read_legacy_custom_runs_file()))

    if not audited_entries:
        audited_entries = _load_audited_from_files()

    return {
        "storage_backend": storage_backend,
        "audited": audited_entries,
        "custom_runs": custom_runs,
        "active_run_id": _active_custom_bt_id,
        "history_available": (SHORT_SWING_DATADIR / "futures" / "BTC_USDT_USDT-30m-futures.feather").exists(),
        "storage": get_short_swing_storage_inventory(),
    }


class ShortSwingBacktestRunRequest(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    base_preset: str = Field(default="v3_5x")
    timeframe: str = Field(default="30m")
    start_date: str = Field(default="20250101")
    end_date: str = Field(default="20261207")
    fee: float = Field(default=0.00075, ge=0.0001, le=0.005)
    starting_balance: float = Field(default=1000.0, ge=100.0, le=1_000_000.0)
    risk_fraction: float = Field(default=0.025, gt=0.001, le=0.05)
    research_leverage: float = Field(default=5.0, ge=1.0, le=10.0)
    min_vol_ratio: float = Field(default=0.80, ge=0.0, le=2.0)
    pyramid_arm_atr: float = Field(default=4.0, ge=0.0, le=30.0)
    pyramid_max_adds: int = Field(default=1, ge=0, le=2)
    pyramid_size_mult: float = Field(default=1.0, gt=0.1, le=2.0)
    pyramid_lock_be_offset: float = Field(default=0.002, ge=0.0, le=0.04)
    notes: str = Field(default="", max_length=300)

    @model_validator(mode="before")
    @classmethod
    def use_v4_preset_defaults(cls, data: Any) -> Any:
        if isinstance(data, dict) and data.get("base_preset") == "v4_5x":
            cfg = read_short_swing_config("v4_5x")
            settings = cfg["short_swing"]
            defaults = {name: settings[name] for name in (
                "risk_fraction", "research_leverage", "min_vol_ratio", "pyramid_arm_atr",
                "pyramid_max_adds", "pyramid_size_mult", "pyramid_lock_be_offset",
            )}
            return {**defaults, "timeframe": cfg["timeframe"], "fee": cfg["fee"], **data}
        return data

    @model_validator(mode="after")
    def validate_fields(self) -> "ShortSwingBacktestRunRequest":
        if self.base_preset not in ARCHIVED_BACKTEST_CONFIGS:
            _get_preset_meta(self.base_preset)
        if self.timeframe not in TF_SECONDS:
            raise ValueError("周期仅支持 5m / 15m / 30m。")
        if not _DATE_RE.match(self.start_date) or not _DATE_RE.match(self.end_date):
            raise ValueError("日期格式必须为 YYYYMMDD，例如 20250101。")
        d1 = datetime.datetime.strptime(self.start_date, "%Y%m%d")
        d2 = datetime.datetime.strptime(self.end_date, "%Y%m%d")
        if d2 <= d1:
            raise ValueError("结束日期必须晚于开始日期。")
        if (self.pyramid_max_adds == 0) != (self.pyramid_arm_atr == 0.0):
            raise ValueError("浮盈加仓次数与触发 ATR 需同时关闭或同时开启。")
        return self


def _execute_custom_backtest_thread(run_id: str, req: ShortSwingBacktestRunRequest) -> None:
    global _active_custom_bt_id
    from scripts.run_short_swing_backtest import run_backtest, summarize_short_swing
    from scripts.run_turtle_search import read_results
    from scripts.run_validation import LIBRARY_NAMES

    t0 = time.time()
    work_dir = pathlib.Path(tempfile.mkdtemp(prefix=f"ss_bt_{run_id}_"))
    try:
        archived_file = ARCHIVED_BACKTEST_CONFIGS.get(req.base_preset)
        config_path = _resolve_config_file(archived_file) if archived_file else _config_path(req.base_preset)
        base_cfg = json.loads(config_path.read_text(encoding="utf-8"))
        base_cfg["dry_run"] = True
        base_cfg["strategy"] = "RustShortSwing"
        base_cfg["timeframe"] = req.timeframe
        base_cfg["dry_run_wallet"] = float(req.starting_balance)
        base_cfg["fee"] = float(req.fee)
        ss = dict(base_cfg.get("short_swing", {}))
        ss["risk_fraction"] = float(req.risk_fraction)
        ss["research_leverage"] = float(req.research_leverage)
        ss["min_vol_ratio"] = float(req.min_vol_ratio)
        if req.min_vol_ratio == 0.0:
            ss["atr_long_period"] = 0
        elif int(ss.get("atr_long_period") or 0) <= int(ss.get("atr_period", 20)):
            ss["atr_long_period"] = int(ss.get("atr_period", 20)) * 4
        ss["pyramid_arm_atr"] = float(req.pyramid_arm_atr)
        ss["pyramid_max_adds"] = int(req.pyramid_max_adds)
        ss["pyramid_size_mult"] = float(req.pyramid_size_mult)
        ss["pyramid_lock_be_offset"] = float(req.pyramid_lock_be_offset)
        if req.research_leverage > 5.0 and float(ss.get("max_stop_liq_ratio") or 0.0) == 0.0:
            ss["max_stop_liq_ratio"] = 0.60
        base_cfg["short_swing"] = ss

        cfg_file = work_dir / "config.json"
        cfg_file.write_text(json.dumps(base_cfg, indent=2, ensure_ascii=False), encoding="utf-8")

        default_lib = ROOT / "target" / "release" / LIBRARY_NAMES[sys.platform]
        library = pathlib.Path(os.environ.get("RUST_QUANT_LIB", default_lib)).resolve(strict=True)
        env = dict(os.environ, RUST_QUANT_LIB=str(library), PYTHONUTF8="1")

        start_dt = datetime.datetime.strptime(req.start_date, "%Y%m%d").replace(tzinfo=datetime.timezone.utc)
        end_dt = datetime.datetime.strptime(req.end_date, "%Y%m%d").replace(tzinfo=datetime.timezone.utc)
        if req.end_date == "20261207":
            end_dt = end_dt.replace(hour=12, minute=0)
        metadata = GATE_METADATA if GATE_METADATA.exists() else None

        report_zip = run_backtest(
            cfg_file,
            SHORT_SWING_DATADIR,
            work_dir / "run",
            req.timeframe,
            start_dt,
            end_dt,
            float(req.fee),
            env,
            metadata,
        )
        stats = read_results(report_zip)["strategy"]["RustShortSwing"]
        summary = summarize_short_swing(stats, req.timeframe, ss, start_dt, end_dt, float(req.fee), float(req.starting_balance))
        elapsed = round(time.time() - t0, 1)

        with _bt_lock:
            _update_custom_run_db(
                run_id=run_id,
                status="completed",
                elapsed_sec=elapsed,
                finished_at=datetime.datetime.now(datetime.timezone.utc).isoformat(),
                summary=summary,
                error=None,
            )
    except Exception as exc:
        elapsed = round(time.time() - t0, 1)
        with _bt_lock:
            _update_custom_run_db(
                run_id=run_id,
                status="failed",
                elapsed_sec=elapsed,
                finished_at=datetime.datetime.now(datetime.timezone.utc).isoformat(),
                summary=None,
                error=str(exc),
            )
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)
        with _bt_lock:
            if _active_custom_bt_id == run_id:
                _active_custom_bt_id = None


def start_short_swing_backtest_run(req: ShortSwingBacktestRunRequest, username: str) -> dict[str, Any]:
    global _active_custom_bt_id
    if not (SHORT_SWING_DATADIR / "futures" / f"BTC_USDT_USDT-{req.timeframe}-futures.feather").exists():
        raise RuntimeError(f"缺少 {req.timeframe} 历史 Feather 数据，请先运行 scripts/import_gate_short_swing_history.py。")
    with _bt_lock:
        if _active_custom_bt_id is not None:
            raise RuntimeError(f"已有短线波段云端回测任务 #{_active_custom_bt_id} 正在运行，请等待完成后再发起。")
        run_id = uuid.uuid4().hex[:8]
        record = {
            "id": run_id,
            "name": req.name,
            "base_preset": req.base_preset,
            "timeframe": req.timeframe,
            "timerange": f"{req.start_date}-{req.end_date}",
            "fee": req.fee,
            "starting_balance": req.starting_balance,
            "params": req.model_dump(),
            "status": "running",
            "created_by": username,
            "created_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
            "finished_at": None,
            "elapsed_sec": None,
            "summary": None,
            "error": None,
        }
        _insert_custom_run_db(record)
        _active_custom_bt_id = run_id

    t = threading.Thread(target=_execute_custom_backtest_thread, args=(run_id, req), daemon=True)
    t.start()
    return record


def delete_short_swing_backtest_run(run_id: str) -> dict[str, Any]:
    with _bt_lock:
        if _active_custom_bt_id == run_id:
            raise ValueError("运行中的回测任务不可删除。")
        eng, _ = _ensure_short_swing_db_ready()
        with eng.begin() as conn:
            res = conn.execute(
                text("DELETE FROM short_swing_backtest_runs WHERE id = :id AND run_type = 'custom_run'"),
                {"id": run_id},
            )
            if res.rowcount == 0:
                raise KeyError(f"未找到自定义短线回测记录 {run_id}")
    return {"ok": True, "deleted_id": run_id}
