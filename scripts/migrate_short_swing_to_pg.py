"""一键将本地短线波段（RustShortSwing V3/V2）数据幂等迁移至服务器 PostgreSQL（如 lxb_trade）。

迁移范围（完全独立，零侵入原有 P5 的 public.trades / public.orders / public.backtest_runs）：
1. 创建 5 个隔离 Schema（ss_v3_5x / ss_v3_6x / ss_v2_balanced / ss_v2_5m / ss_v2_15m）；
2. 将本地存在的各档模拟盘 SQLite（如 trades-short-swing-v3-6x-dryrun.sqlite 等）结构与数据
   完整、幂等迁移到各自独立 Schema 中，并自动同步 PostgreSQL 序列（setval）；
3. 将 V1/V2/V3 2021–2026 原生审计基线（summary.json）与自定义在线回测（custom_runs.json）
   写入 public.short_swing_backtest_runs；
4. 将 5 套短线波段配置 JSON 同步写入 public.short_swing_configs；
5. 自动应用 deploy/sql/add_short_swing_pg_comments.sql 中文表/字段/Schema 注释。

示例：
    python scripts/migrate_short_swing_to_pg.py --db-url "postgresql+psycopg://user:pass@host:5432/lxb_trade"
    python scripts/migrate_short_swing_to_pg.py --dry-run
"""

from __future__ import annotations

import argparse
import json
import os
import pathlib
import sqlite3
import sys
from typing import Any

from sqlalchemy import inspect, text
from sqlalchemy.engine import Engine

ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from web.services import short_swing_service as sss
from web.services import trade_service

# Freqtrade 模拟盘表迁移顺序（遵守外键依赖：trades -> orders / trade_custom_data）
FREQTRADE_TABLES = (
    "trades",
    "orders",
    "wallet_history",
    "pairlocks",
    "trade_custom_data",
    "KeyValueStore",
)

# 布尔列集合（SQLite 存储为 0/1 整数，PostgreSQL 为 BOOLEAN）
BOOL_COLUMNS = frozenset({
    "is_open",
    "is_short",
    "is_stop_loss_trailing",
    "ft_is_open",
    "active",
})


def _read_sqlite_table_rows(db_path: pathlib.Path, table: str) -> list[dict[str, Any]]:
    uri = f"file:{db_path.as_posix()}?mode=ro"
    con = sqlite3.connect(uri, uri=True, timeout=5)
    con.row_factory = sqlite3.Row
    try:
        cur = con.cursor()
        exists = cur.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
            (table,),
        ).fetchone()
        if not exists:
            return []
        return [dict(r) for r in cur.execute(f'SELECT * FROM "{table}"').fetchall()]
    finally:
        con.close()


def _ensure_freqtrade_schema_tables(schema_pg_url: str) -> None:
    """使用 Freqtrade 原生 ORM 初始化目标 Schema 的精确表结构（与 Freqtrade 2026.11 100% 对齐）。"""
    from freqtrade.persistence import init_db

    init_db(schema_pg_url)


def _coerce_value(col_name: str, val: Any, is_pg: bool) -> Any:
    if val is None:
        return None
    if is_pg and col_name in BOOL_COLUMNS and isinstance(val, int):
        return bool(val)
    return val


def migrate_sqlite_ledger_to_schema(
    sqlite_path: pathlib.Path,
    target_eng: Engine,
    schema: str,
    schema_pg_url: str | None,
    is_pg: bool,
    dry_run: bool = False,
) -> dict[str, Any]:
    """将单个 Freqtrade 模拟盘 SQLite 账本幂等导入目标 PostgreSQL Schema（或测试 SQLAlchemy 引擎）。"""
    report: dict[str, Any] = {
        "sqlite_path": str(sqlite_path),
        "schema": schema,
        "exists": sqlite_path.exists(),
        "tables": {},
    }
    if not sqlite_path.exists():
        return report

    counts_preview: dict[str, int] = {}
    for tbl in FREQTRADE_TABLES:
        rows = _read_sqlite_table_rows(sqlite_path, tbl)
        counts_preview[tbl] = len(rows)

    if dry_run:
        report["tables"] = {t: {"source_rows": n, "migrated_rows": 0, "dry_run": True} for t, n in counts_preview.items()}
        return report

    if is_pg and schema_pg_url:
        _ensure_freqtrade_schema_tables(schema_pg_url)

    insp = inspect(target_eng)
    target_schema = schema if is_pg else None

    with target_eng.begin() as conn:
        for tbl in FREQTRADE_TABLES:
            rows = _read_sqlite_table_rows(sqlite_path, tbl)
            if not rows:
                report["tables"][tbl] = {"source_rows": 0, "migrated_rows": 0}
                continue
            if not insp.has_table(tbl, schema=target_schema):
                report["tables"][tbl] = {"source_rows": len(rows), "migrated_rows": 0, "skipped": "target_table_missing"}
                continue
            target_cols = {c["name"] for c in insp.get_columns(tbl, schema=target_schema)}
            common_cols = [c for c in rows[0].keys() if c in target_cols]
            if not common_cols:
                report["tables"][tbl] = {"source_rows": len(rows), "migrated_rows": 0, "skipped": "no_common_columns"}
                continue

            quoted_tbl = f'"{schema}"."{tbl}"' if is_pg else f'"{tbl}"'
            col_list = ", ".join(f'"{c}"' for c in common_cols)
            param_list = ", ".join(f":p_{idx}" for idx in range(len(common_cols)))
            insert_sql = text(
                f"INSERT INTO {quoted_tbl} ({col_list}) VALUES ({param_list}) ON CONFLICT DO NOTHING"
            )

            migrated = 0
            for row in rows:
                params = {
                    f"p_{idx}": _coerce_value(col, row.get(col), is_pg)
                    for idx, col in enumerate(common_cols)
                }
                res = conn.execute(insert_sql, params)
                if res.rowcount and res.rowcount > 0:
                    migrated += int(res.rowcount)

            # 同步 PostgreSQL 自增序列，避免后续 Freqtrade 插入新订单时主键冲突
            if is_pg and "id" in common_cols:
                conn.execute(
                    text(
                        f"""
                        SELECT setval(
                            pg_get_serial_sequence(:full_tbl, 'id'),
                            COALESCE((SELECT MAX(id) FROM {quoted_tbl}), 1),
                            COALESCE((SELECT COUNT(*) > 0 FROM {quoted_tbl}), false)
                        )
                        """
                    ),
                    {"full_tbl": f'{schema}."{tbl}"'},
                )
            report["tables"][tbl] = {"source_rows": len(rows), "migrated_rows": migrated}

    return report


def apply_pg_comments(eng: Engine, comments_file: pathlib.Path) -> bool:
    if not comments_file.exists():
        return False
    sql_text = comments_file.read_text(encoding="utf-8")
    # 剥离事务包装，由 SQLAlchemy eng.begin() 统一管理事务
    statements = [
        stmt.strip()
        for stmt in sql_text.split(";")
        if stmt.strip() and stmt.strip().upper() not in ("BEGIN", "COMMIT")
    ]
    with eng.begin() as conn:
        for stmt in statements:
            # 跳过纯注释片段
            lines = [ln for ln in stmt.splitlines() if ln.strip() and not ln.strip().startswith("--")]
            if not lines:
                continue
            conn.execute(text(stmt))
    return True


def run_migration(
    db_url: str,
    data_dir: pathlib.Path | None = None,
    dry_run: bool = False,
    apply_comments: bool = True,
) -> dict[str, Any]:
    if data_dir is not None:
        sss.DATA_DIR = data_dir
        sss.REPORTS_BASE = data_dir / "backtest_reports" / "short-swing-backtest"
        sss.CUSTOM_RUNS_FILE = sss.REPORTS_BASE / "custom_runs.json"

    pg = sss.is_postgres_url(db_url)
    summary: dict[str, Any] = {
        "target_backend": "postgresql" if pg else "sqlite",
        "database_name": sss.extract_db_name(db_url),
        "dry_run": dry_run,
        "ledgers": {},
        "seeded_backtests": 0,
        "seeded_configs": 0,
        "comments_applied": False,
    }

    if dry_run:
        for pid, meta in sss.SHORT_SWING_PRESETS.items():
            cfg = sss.read_short_swing_config(pid)
            sqlite_path = sss._resolve_preset_sqlite_path(cfg)
            if sqlite_path:
                summary["ledgers"][pid] = migrate_sqlite_ledger_to_schema(
                    sqlite_path=sqlite_path,
                    target_eng=trade_service._get_sa_engine("sqlite:///:memory:"),
                    schema=meta["pg_schema"],
                    schema_pg_url=None,
                    is_pg=pg,
                    dry_run=True,
                )
        summary["seeded_backtests"] = len(sss._load_audited_from_files()) + len(sss._read_legacy_custom_runs_file())
        summary["seeded_configs"] = len(sss.SHORT_SWING_PRESETS)
        return summary

    # 1. 创建 5 个独立 Schema + short_swing_backtest_runs + short_swing_configs 并覆盖刷新审计基线与配置
    eng, is_pg = sss._ensure_short_swing_db_ready(db_url)
    summary["seeded_backtests"] = sss._seed_audited_baselines_to_db(eng, is_pg, overwrite=True)
    summary["seeded_configs"] = sss._seed_configs_to_db(eng, is_pg, overwrite=True)

    # 2. 迁移本地存在的每套短线模拟盘 SQLite 账本到独立 PostgreSQL Schema
    for pid, meta in sss.SHORT_SWING_PRESETS.items():
        cfg = sss.read_short_swing_config(pid)
        sqlite_path = sss._resolve_preset_sqlite_path(cfg)
        if sqlite_path is None:
            continue
        schema_url = sss.build_preset_pg_url(db_url, meta["pg_schema"]) if is_pg else None
        summary["ledgers"][pid] = migrate_sqlite_ledger_to_schema(
            sqlite_path=sqlite_path,
            target_eng=eng,
            schema=meta["pg_schema"],
            schema_pg_url=schema_url,
            is_pg=is_pg,
            dry_run=False,
        )

    # 3. 写入 PostgreSQL 中文表/字段/Schema 注释
    if is_pg and apply_comments:
        comments_sql = ROOT / "deploy" / "sql" / "add_short_swing_pg_comments.sql"
        summary["comments_applied"] = apply_pg_comments(eng, comments_sql)

    return summary


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--db-url",
        default="",
        help="目标 PostgreSQL 连接串（默认读取 SHORT_SWING_DB_URL 或 P5_DB_URL）",
    )
    parser.add_argument(
        "--data-dir",
        default="",
        help="本地 user_data 目录路径（默认仓库 user_data）",
    )
    parser.add_argument("--dry-run", action="store_true", help="仅预检将要迁移的数据量，不写入目标库")
    parser.add_argument("--skip-comments", action="store_true", help="跳过中文 COMMENT SQL 注释写入")
    args = parser.parse_args()

    db_url = args.db_url.strip() or sss.resolve_main_db_url()
    if not args.dry_run and not sss.is_postgres_url(db_url):
        print("错误：请通过 --db-url 或环境变量 P5_DB_URL 提供 PostgreSQL 连接串（如 postgresql+psycopg://.../lxb_trade）。", file=sys.stderr)
        return 2

    data_dir = pathlib.Path(args.data_dir).resolve() if args.data_dir.strip() else None
    result = run_migration(
        db_url=db_url,
        data_dir=data_dir,
        dry_run=args.dry_run,
        apply_comments=not args.skip_comments,
    )
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
