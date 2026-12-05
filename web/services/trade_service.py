"""交易数据库查询与毫秒级内存浮盈重算服务（支持 PostgreSQL 与只读 SQLite 双后端）。"""

from __future__ import annotations

import json
import os
import pathlib
import sqlite3
import time
from typing import Any

from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine

ROOT = pathlib.Path(__file__).resolve().parents[2]
DATA_DIR = pathlib.Path(os.environ.get("P5_DATA_DIR") or (ROOT / "user_data"))
DB_PATH = DATA_DIR / "trades-turtle-p5-dryrun.sqlite"
CONFIG_PATH = DATA_DIR / "config.turtle-p5.json"

_CACHE_TTL_SEC = 3.0
_db_cache: dict[str, Any] = {"ts": 0.0, "rows": [], "order_cnt": 0, "initial_wallet": 1000.0}
_sa_engines: dict[str, Engine] = {}


def _initial_wallet() -> float:
    try:
        return float(json.loads(CONFIG_PATH.read_text(encoding="utf-8")).get("dry_run_wallet", 1000.0))
    except Exception:
        return 1000.0


def resolve_db_url() -> str:
    env_url = os.environ.get("P5_DB_URL", "").strip()
    if env_url:
        return env_url
    try:
        cfg_url = str(json.loads(CONFIG_PATH.read_text(encoding="utf-8")).get("db_url") or "").strip()
        if cfg_url:
            return cfg_url
    except Exception:
        pass
    return f"sqlite:///{DB_PATH.as_posix()}"


def _get_sa_engine(db_url: str) -> Engine:
    eng = _sa_engines.get(db_url)
    if eng is None:
        kwargs: dict[str, Any] = {"pool_pre_ping": True}
        if not db_url.startswith("sqlite"):
            kwargs["pool_size"] = 2
            kwargs["max_overflow"] = 4
        eng = create_engine(db_url, **kwargs)
        _sa_engines[db_url] = eng
    return eng


def _read_sqlalchemy_rows(db_url: str) -> tuple[list[dict[str, Any]], int]:
    eng = _get_sa_engine(db_url)
    try:
        with eng.connect() as conn:
            trades = [dict(r) for r in conn.execute(text("SELECT * FROM trades ORDER BY id")).mappings().all()]
            order_cnt = int(conn.execute(text("SELECT COUNT(*) FROM orders")).scalar() or 0)
            return trades, order_cnt
    except Exception:
        # 首次启动 Freqtrade 尚未建表时优雅返回空仓，避免接口 500
        return [], 0


def _read_sqlite_rows(db_path: pathlib.Path = DB_PATH) -> tuple[list[dict[str, Any]], int]:
    if not db_path.exists():
        return [], 0
    uri = f"file:{db_path.as_posix()}?mode=ro"
    con = sqlite3.connect(uri, uri=True, timeout=5)
    con.row_factory = sqlite3.Row
    try:
        cur = con.cursor()
        trades = [dict(row) for row in cur.execute("SELECT * FROM trades ORDER BY id").fetchall()]
        order_cnt = int(cur.execute("SELECT COUNT(*) FROM orders").fetchone()[0])
        return trades, order_cnt
    except sqlite3.OperationalError:
        return [], 0
    finally:
        con.close()


def _read_db_rows(db_path: pathlib.Path | None = None) -> tuple[list[dict[str, Any]], int]:
    if db_path is not None:
        return _read_sqlite_rows(db_path)
    db_url = resolve_db_url()
    if db_url.startswith("postgresql") or db_url.startswith("postgres"):
        return _read_sqlalchemy_rows(db_url)
    if db_url.startswith("sqlite:///"):
        raw = db_url[len("sqlite:///"):]
        p = pathlib.Path(raw)
        if not p.is_absolute():
            p = ROOT / p
        return _read_sqlite_rows(p)
    return _read_sqlite_rows(DB_PATH)


def refresh_trade_cache(db_path: pathlib.Path | None = None) -> None:
    rows, order_cnt = _read_db_rows(db_path)
    _db_cache["rows"] = rows
    _db_cache["order_cnt"] = order_cnt
    _db_cache["initial_wallet"] = _initial_wallet()
    _db_cache["ts"] = time.time()


def _compute_snapshot(
    rows: list[dict[str, Any]],
    order_cnt: int,
    initial_wallet: float,
    market_by_pair: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    open_raw = [r for r in rows if r.get("is_open")]
    closed_raw = [r for r in rows if not r.get("is_open")]

    realized_pnl = sum(float(r.get("close_profit_abs") or 0.0) for r in closed_raw)
    realized_wallet = initial_wallet + realized_pnl

    open_positions = []
    tot_unreal_net = 0.0
    tot_unreal_gross = 0.0
    tot_est_fees = 0.0
    tot_funding = 0.0
    tot_margin = 0.0
    tot_notional = 0.0

    for t in open_raw:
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

        tot_margin += stake
        tot_notional += amount * open_rate
        tot_funding += funding

        if m:
            cur_px = float(m["live"])
            mark_px = float(m["mark"])
            gross = direction * amount * (cur_px - open_rate)
            est_fees = amount * (open_rate * fee_open + cur_px * fee_close)
            net_unreal = gross - est_fees + funding
            roi_pct = net_unreal / stake * 100.0 if stake > 0 else 0.0
            px_move_pct = direction * (cur_px - open_rate) / open_rate * 100.0
            exit_px = float(m["ch_high_exit"] if is_short else m["ch_low_exit"])
            exit_rule = f"4h收盘 > {m['exit_period']}根高点" if is_short else f"4h收盘 < {m['exit_period']}根低点"
            dist_to_stop_pct = direction * (cur_px - stop_loss) / cur_px * 100.0 if stop_loss else None
            tot_unreal_gross += gross
            tot_est_fees += est_fees
            tot_unreal_net += net_unreal
        else:
            cur_px = open_rate
            mark_px = open_rate
            gross = 0.0
            est_fees = 0.0
            net_unreal = 0.0
            roi_pct = 0.0
            px_move_pct = 0.0
            exit_px = None
            exit_rule = "60根趋势通道"
            dist_to_stop_pct = None

        open_positions.append({
            "id": int(t["id"]),
            "pair": pair,
            "symbol": pair.split("/")[0],
            "side": "SHORT" if is_short else "LONG",
            "is_short": is_short,
            "open_date_utc": str(t["open_date"])[:19],
            "open_rate": open_rate,
            "current_rate": cur_px,
            "mark_price": mark_px,
            "price_move_pct": round(px_move_pct, 2),
            "amount": amount,
            "stake_amount": round(stake, 2),
            "leverage": leverage,
            "notional_usdt": round(amount * open_rate, 2),
            "fee_open": fee_open,
            "fee_close": fee_close,
            "funding_fees": round(funding, 4),
            "gross_unreal_usdt": round(gross, 2),
            "est_fees_usdt": round(est_fees, 2),
            "net_unreal_usdt": round(net_unreal, 2),
            "roi_margin_pct": round(roi_pct, 2),
            "stop_loss": stop_loss,
            "dist_to_stop_pct": round(dist_to_stop_pct, 2) if dist_to_stop_pct is not None else None,
            "liquidation_price": liq_price,
            "trend_exit_price": exit_px,
            "trend_exit_rule": exit_rule,
            "enter_tag": t.get("enter_tag"),
        })

    closed_trades = []
    for t in reversed(closed_raw):
        closed_trades.append({
            "id": int(t["id"]),
            "pair": t["pair"],
            "side": "SHORT" if t["is_short"] else "LONG",
            "open_date_utc": str(t["open_date"])[:19],
            "close_date_utc": str(t["close_date"])[:19] if t.get("close_date") else None,
            "open_rate": float(t["open_rate"]),
            "close_rate": float(t["close_rate"]) if t.get("close_rate") is not None else None,
            "stake_amount": round(float(t["stake_amount"]), 2),
            "leverage": float(t["leverage"]),
            "profit_abs": round(float(t.get("close_profit_abs") or 0.0), 2),
            "profit_pct": round(float(t.get("close_profit") or 0.0) * 100.0, 2),
            "funding_fees": round(float(t.get("funding_fees") or 0.0), 4),
            "exit_reason": t.get("exit_reason") or "",
        })

    est_equity = realized_wallet + tot_unreal_net
    total_return_pct = (est_equity - initial_wallet) / initial_wallet * 100.0 if initial_wallet > 0 else 0.0
    free_margin = max(0.0, realized_wallet - tot_margin)

    return {
        "initial_wallet": round(initial_wallet, 2),
        "realized_wallet": round(realized_wallet, 2),
        "realized_pnl": round(realized_pnl, 2),
        "unrealized_net": round(tot_unreal_net, 2),
        "unrealized_gross": round(tot_unreal_gross, 2),
        "est_fees": round(tot_est_fees, 2),
        "funding_fees": round(tot_funding, 4),
        "estimated_equity": round(est_equity, 2),
        "total_return_pct": round(total_return_pct, 2),
        "used_margin": round(tot_margin, 2),
        "free_margin": round(free_margin, 2),
        "total_notional": round(tot_notional, 2),
        "open_count": len(open_positions),
        "closed_count": len(closed_trades),
        "order_count": order_cnt,
        "open_positions": open_positions,
        "closed_trades": closed_trades,
    }


def get_portfolio_snapshot(
    market_by_pair: dict[str, dict[str, Any]],
    db_path: pathlib.Path | None = None,
) -> dict[str, Any]:
    rows, order_cnt = _read_db_rows(db_path)
    initial_wallet = _initial_wallet()
    if db_path is None or db_path == DB_PATH:
        _db_cache["rows"] = rows
        _db_cache["order_cnt"] = order_cnt
        _db_cache["initial_wallet"] = initial_wallet
        _db_cache["ts"] = time.time()
    return _compute_snapshot(rows, order_cnt, initial_wallet, market_by_pair)


def get_fast_portfolio_snapshot(market_by_pair: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """零磁盘 IO 的纯内存毫秒级浮盈重算（依赖每 3 秒后台刷新缓存）。"""
    if _db_cache["ts"] == 0.0 or (time.time() - _db_cache["ts"] > _CACHE_TTL_SEC * 3):
        refresh_trade_cache()
    return _compute_snapshot(
        _db_cache["rows"],
        _db_cache["order_cnt"],
        _db_cache["initial_wallet"],
        market_by_pair,
    )
