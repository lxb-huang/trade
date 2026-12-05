"""P5 海龟模拟盘本地 SMTP 监控脚本（每分钟巡检异常/变动即时告警 + 定时例行汇报）。

包含实时盯市浮盈、账户估算总净值、固定 2N 止损价与 60 根动态趋势退出线。
凭据默认从本地未入库的 `user_data/.smtp-monitor.env` 或环境变量读取，不在代码中硬编码任何密钥。
"""

import argparse
import datetime
import email.utils
import json
import logging
import os
import pathlib
import smtplib
import sqlite3
import subprocess
import sys
import time
from email.mime.text import MIMEText

import ccxt
import httpx
import numpy as np
import pandas as pd
from sqlalchemy import create_engine, text

try:
    import psutil
except ImportError:
    psutil = None  # type: ignore[assignment]

ROOT = pathlib.Path(__file__).resolve().parents[1]
DATA_DIR = pathlib.Path(os.environ.get("P5_DATA_DIR") or (ROOT / "user_data"))
ENV_FILE = DATA_DIR / ".smtp-monitor.env"
STATE_FILE = DATA_DIR / ".p5-monitor-state.json"
LOG_FILE = DATA_DIR / "logs" / "turtle-p5-monitor.log"
BOT_LOG_FILE = DATA_DIR / "logs" / "turtle-p5-dryrun.log"
BOT_DB_FILE = DATA_DIR / "trades-turtle-p5-dryrun.sqlite"
BOT_CONFIG_FILE = DATA_DIR / "config.turtle-p5.json"
K8S_SA_DIR = pathlib.Path("/var/run/secrets/kubernetes.io/serviceaccount")
PAIRS = ("BTC/USDT:USDT", "ETH/USDT:USDT", "SOL/USDT:USDT")
TZ_CN = datetime.timezone(datetime.timedelta(hours=8))
_sa_engine = None

sys.path.insert(0, str(ROOT / "user_data" / "strategies"))
from RustTurtlePerpetual import _TurtleSignal, _TurtleSignalEngine


def setup_logging() -> logging.Logger:
    LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
    logger = logging.getLogger("p5_monitor")
    logger.setLevel(logging.INFO)
    if not logger.handlers:
        fmt = logging.Formatter("%(asctime)s - %(levelname)s - %(message)s")
        fh = logging.FileHandler(LOG_FILE, encoding="utf-8")
        fh.setFormatter(fmt)
        sh = logging.StreamHandler(sys.stdout)
        sh.setFormatter(fmt)
        logger.addHandler(fh)
        logger.addHandler(sh)
    return logger


def load_smtp_config(env_path: pathlib.Path) -> dict[str, str]:
    cfg: dict[str, str] = {}
    if env_path.exists():
        for raw in env_path.read_text(encoding="utf-8").splitlines():
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            cfg[key.strip()] = value.strip()
    for key in ("SMTP_HOST", "SMTP_PORT", "SMTP_USER", "SMTP_PASS", "MAIL_TO"):
        if os.environ.get(key):
            cfg[key] = os.environ[key]
    missing = [k for k in ("SMTP_HOST", "SMTP_PORT", "SMTP_USER", "SMTP_PASS", "MAIL_TO") if not cfg.get(k)]
    if missing:
        raise ValueError(f"Missing SMTP settings: {', '.join(missing)} (check {env_path})")
    return cfg


def check_process() -> list[str]:
    # K8s 集群内：跨 Pod 无法通过本容器 psutil 看到 bot 进程，改为查询 K8s Pod 状态或共享日志心跳
    if os.environ.get("KUBERNETES_SERVICE_HOST"):
        if (K8S_SA_DIR / "token").exists():
            try:
                host = os.environ["KUBERNETES_SERVICE_HOST"]
                port = os.environ.get("KUBERNETES_SERVICE_PORT", "443")
                ns = os.environ.get("P5_K8S_NAMESPACE") or (K8S_SA_DIR / "namespace").read_text(encoding="utf-8").strip()
                token = (K8S_SA_DIR / "token").read_text(encoding="utf-8").strip()
                res = httpx.get(
                    f"https://{host}:{port}/api/v1/namespaces/{ns}/pods",
                    params={"labelSelector": "app=p5-bot"},
                    headers={"Authorization": f"Bearer {token}"},
                    verify=str(K8S_SA_DIR / "ca.crt"),
                    timeout=5.0,
                )
                res.raise_for_status()
                pods = [
                    it["metadata"]["name"]
                    for it in res.json().get("items", [])
                    if it.get("status", {}).get("phase") == "Running"
                ]
                return pods
            except Exception:
                pass
        # 兜底：若共享日志 5 分钟内有更新则视为存活
        if BOT_LOG_FILE.exists() and (time.time() - BOT_LOG_FILE.stat().st_mtime) < 300:
            return ["p5-bot-pod"]
        return []

    if psutil is not None:
        pids: list[str] = []
        try:
            for proc in psutil.process_iter(["pid", "name", "cmdline"]):
                info = proc.info
                name = (info.get("name") or "").lower()
                if "python" not in name:
                    continue
                cmdline = " ".join(info.get("cmdline") or [])
                if "config.turtle-p5.json" in cmdline:
                    pids.append(str(info["pid"]))
            return sorted(set(pids))
        except Exception:
            pass

    if os.name == "nt":
        out = subprocess.run(
            [
                "powershell", "-NoProfile", "-Command",
                "Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -match 'config\\.turtle-p5\\.json' -and $_.Name -match 'python' } | Select-Object -ExpandProperty ProcessId",
            ],
            capture_output=True, text=True, timeout=15,
        )
        return [p.strip() for p in out.stdout.splitlines() if p.strip().isdigit()]

    out = subprocess.run(
        ["pgrep", "-f", "config.turtle-p5.json"],
        capture_output=True, text=True, timeout=10,
    )
    return [p.strip() for p in out.stdout.splitlines() if p.strip().isdigit()]


def read_log_status() -> tuple[str, str, list[str], list[str]]:
    if not BOT_LOG_FILE.exists():
        return "MISSING", "日志文件不存在", [], []
    lines = BOT_LOG_FILE.read_text(encoding="utf-8", errors="replace").splitlines()
    latest_hb = next((l for l in reversed(lines) if "Bot heartbeat." in l), "无心跳记录")
    errors = [l for l in lines if " - ERROR - " in l or "Traceback" in l]
    warnings = [l for l in lines if " - WARNING - " in l]
    if errors:
        state = f"ERROR({len(errors)})"
    elif warnings:
        state = f"OK (历史警告 {len(warnings)} 条)"
    else:
        state = "OK"
    return state, latest_hb, errors, warnings


def _resolve_db_url() -> str:
    env_url = os.environ.get("P5_DB_URL", "").strip()
    if env_url:
        return env_url
    try:
        cfg_url = str(json.loads(BOT_CONFIG_FILE.read_text(encoding="utf-8")).get("db_url") or "").strip()
        if cfg_url:
            return cfg_url
    except Exception:
        pass
    return f"sqlite:///{BOT_DB_FILE.as_posix()}"


def read_db_status():
    global _sa_engine
    db_url = _resolve_db_url()
    if db_url.startswith("postgresql") or db_url.startswith("postgres"):
        try:
            if _sa_engine is None:
                _sa_engine = create_engine(db_url, pool_pre_ping=True, pool_size=2, max_overflow=2)
            with _sa_engine.connect() as conn:
                rows = [dict(r) for r in conn.execute(text("SELECT * FROM trades ORDER BY id")).mappings().all()]
                order_cnt = int(conn.execute(text("SELECT COUNT(*) FROM orders")).scalar() or 0)
        except Exception:
            return 1000.0, [], [], 0
    else:
        if not BOT_DB_FILE.exists():
            return 1000.0, [], [], 0
        con = sqlite3.connect(BOT_DB_FILE)
        con.row_factory = sqlite3.Row
        try:
            cur = con.cursor()
            rows = [dict(r) for r in cur.execute("SELECT * FROM trades ORDER BY id").fetchall()]
            order_cnt = cur.execute("SELECT COUNT(*) FROM orders").fetchone()[0]
        except sqlite3.OperationalError:
            return 1000.0, [], [], 0
        finally:
            con.close()
    open_trades = [r for r in rows if r["is_open"]]
    closed_trades = [r for r in rows if not r["is_open"]]
    realized = sum(float(r["close_profit_abs"] or 0.0) for r in closed_trades)
    return 1000.0 + realized, open_trades, closed_trades, order_cnt


def fetch_market_snapshot(exchange: ccxt.gate, engine: _TurtleSignalEngine) -> dict[str, dict]:
    snaps: dict[str, dict] = {}
    for pair in PAIRS:
        ohlcv = exchange.fetch_ohlcv(pair, timeframe="4h", limit=370)
        df = pd.DataFrame(ohlcv, columns=["ts", "open", "high", "low", "close", "volume"])
        df["date"] = pd.to_datetime(df["ts"], unit="ms", utc=True)
        closed = df.iloc[:-1].reset_index(drop=True)
        live_px = float(df.iloc[-1]["close"])
        try:
            ticker = exchange.fetch_ticker(pair)
            if ticker.get("last"):
                live_px = float(ticker["last"])
            mark_px = float(ticker.get("info", {}).get("mark_price") or live_px)
        except Exception:
            mark_px = live_px
        raw = engine.evaluate(closed[["date", "open", "high", "low", "close", "volume"]], pair)
        sig = raw.view(np.dtype(_TurtleSignal)).reshape(-1)
        last_sig = sig[-1]
        atr = float(last_sig["atr"])
        ch_high_330 = float(closed["high"].iloc[-330:].max())
        ch_low_330 = float(closed["low"].iloc[-330:].min())
        ch_high_60 = float(closed["high"].iloc[-60:].max())
        ch_low_60 = float(closed["low"].iloc[-60:].min())
        snaps[pair] = {
            "pair": pair,
            "live": live_px,
            "mark": mark_px,
            "atr": atr,
            "atr_pct": atr / live_px * 100.0,
            "ch_low_330": ch_low_330,
            "ch_high_330": ch_high_330,
            "ch_low_60": ch_low_60,
            "ch_high_60": ch_high_60,
            "dist_short_pct": (ch_low_330 - live_px) / live_px * 100.0,
            "dist_long_pct": (ch_high_330 - live_px) / live_px * 100.0,
            "sig_text": (
                "做多信号" if last_sig["enter_long"] else
                "做空信号" if last_sig["enter_short"] else
                "无突破"
            ),
        }
    return snaps


def load_state() -> dict:
    if STATE_FILE.exists():
        return json.loads(STATE_FILE.read_text(encoding="utf-8"))
    return {}


def save_state(state: dict) -> None:
    STATE_FILE.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")


def detect_alerts(prev: dict, cur: dict) -> list[str]:
    alerts = []
    if not cur["proc_ok"]:
        if prev.get("proc_ok", True):
            alerts.append("P5 模拟盘进程已停止运行")
    elif prev and not prev.get("proc_ok", True):
        alerts.append("P5 模拟盘进程已恢复运行")
    if cur["err_count"] > prev.get("err_count", 0):
        alerts.append(f"新增 {cur['err_count'] - prev.get('err_count', 0)} 条日志错误 (ERROR)")
    if prev and cur["open_ids"] != prev.get("open_ids", []):
        alerts.append(f"持仓发生变动（当前持仓 {len(cur['open_ids'])} 笔）")
    if prev and cur["closed_ids"] != prev.get("closed_ids", []):
        alerts.append(f"出现新平仓/止损成交（累计平仓 {len(cur['closed_ids'])} 笔）")
    if prev and cur["order_cnt"] > prev.get("order_cnt", 0):
        alerts.append(f"出现新委托单（累计委托 {cur['order_cnt']} 笔）")
    return alerts


def compute_open_valuation(open_trades: list[dict], snaps: dict[str, dict]):
    enriched = []
    tot_unreal_net = 0.0
    tot_unreal_gross = 0.0
    tot_margin = 0.0
    for t in open_trades:
        pair = t["pair"]
        m = snaps.get(pair)
        is_short = bool(t["is_short"])
        direction = -1.0 if is_short else 1.0
        amt = float(t["amount"])
        open_rate = float(t["open_rate"])
        stake = float(t["stake_amount"])
        lev = float(t["leverage"])
        fee_open = float(t.get("fee_open") or 0.00075)
        fee_close = float(t.get("fee_close") or 0.00075)
        funding = float(t.get("funding_fees") or 0.0)
        stop_loss = float(t["stop_loss"]) if t.get("stop_loss") is not None else 0.0
        liq = float(t["liquidation_price"]) if t.get("liquidation_price") is not None else None
        tot_margin += stake

        if m:
            cur_px = m["live"]
            gross = direction * amt * (cur_px - open_rate)
            est_fees = amt * (open_rate * fee_open + cur_px * fee_close)
            net_unreal = gross - est_fees + funding
            roi_pct = net_unreal / stake * 100.0 if stake > 0 else 0.0
            px_move_pct = direction * (cur_px - open_rate) / open_rate * 100.0
            exit_px = m["ch_high_60"] if is_short else m["ch_low_60"]
            exit_label = "4h收盘 > 60根高点" if is_short else "4h收盘 < 60根低点"
            tot_unreal_gross += gross
            tot_unreal_net += net_unreal
        else:
            cur_px = open_rate
            net_unreal = 0.0
            roi_pct = 0.0
            px_move_pct = 0.0
            exit_px = None
            exit_label = "60根通道"

        enriched.append({
            "pair": pair,
            "is_short": is_short,
            "open_date": str(t["open_date"])[:16],
            "open_rate": open_rate,
            "cur_px": cur_px,
            "px_move_pct": px_move_pct,
            "stake": stake,
            "lev": lev,
            "notional": amt * open_rate,
            "net_unreal": net_unreal,
            "roi_pct": roi_pct,
            "stop_loss": stop_loss,
            "liq": liq,
            "exit_px": exit_px,
            "exit_label": exit_label,
        })
    return enriched, tot_unreal_net, tot_unreal_gross, tot_margin


def pnl_color(value: float) -> str:
    if value > 0:
        return "#1b7a3d"
    if value < 0:
        return "#c62828"
    return "#333333"


def build_html(
    now_cn, health, pids, latest_hb, realized_wallet, enriched_open, tot_unreal_net, tot_margin,
    closed_trades, order_cnt, snaps, errors, warnings, alerts, routine_minutes,
):
    realized_pnl = realized_wallet - 1000.0
    est_equity = realized_wallet + tot_unreal_net
    est_return_pct = (est_equity - 1000.0) / 1000.0 * 100.0

    alert_banner = ""
    if alerts:
        items = "".join(f"<li><b>{a}</b></li>" for a in alerts)
        alert_banner = (
            "<div style='background:#fff3cd;border:1px solid #ffc107;padding:10px 14px;margin-bottom:14px;border-radius:4px;'>"
            f"<b style='color:#856404;'>触发即时告警/变动：</b><ul style='margin:6px 0 0 18px;padding:0;'>{items}</ul></div>"
        )

    pos_html = "<p style='color:#555;'>当前无持仓（空仓等待 4h 收盘突破信号）。</p>"
    if enriched_open:
        p_rows = []
        for p in enriched_open:
            color = pnl_color(p["net_unreal"])
            exit_txt = f"<b>{p['exit_px']:,.2f}</b><br><span style='font-size:11px;color:#666;'>{p['exit_label']}</span>" if p["exit_px"] else "N/A"
            liq_txt = f"{p['liq']:,.2f}" if p["liq"] else "N/A"
            p_rows.append(
                f"<tr>"
                f"<td style='padding:6px 8px;border:1px solid #ddd;'><b>{p['pair']}</b><br><span style='font-size:11px;color:#666;'>{'做空 SHORT' if p['is_short'] else '做多 LONG'}</span></td>"
                f"<td style='padding:6px 8px;border:1px solid #ddd;text-align:right;'>{p['open_rate']:,.2f} → <b>{p['cur_px']:,.2f}</b><br><span style='font-size:11px;color:{color};'>{p['px_move_pct']:+.2f}%</span></td>"
                f"<td style='padding:6px 8px;border:1px solid #ddd;text-align:right;'>{p['stake']:,.2f} USDT<br><span style='font-size:11px;color:#666;'>{p['lev']:.0f}x (名义 {p['notional']:,.0f})</span></td>"
                f"<td style='padding:6px 8px;border:1px solid #ddd;text-align:right;color:{color};'><b>{p['net_unreal']:+,.2f} USDT</b><br><span style='font-size:11px;'>({p['roi_pct']:+.2f}% 保证金)</span></td>"
                f"<td style='padding:6px 8px;border:1px solid #ddd;text-align:right;'><b>{p['stop_loss']:,.2f}</b><br><span style='font-size:11px;color:#666;'>强平 {liq_txt}</span></td>"
                f"<td style='padding:6px 8px;border:1px solid #ddd;text-align:right;'>{exit_txt}</td>"
                f"</tr>"
            )
        pos_html = (
            "<table style='border-collapse:collapse;font-size:13px;width:100%;'>"
            "<tr style='background:#f4f6f8;'>"
            "<th style='padding:6px 8px;border:1px solid #ddd;'>标的/方向</th>"
            "<th style='padding:6px 8px;border:1px solid #ddd;'>开仓价 → 现价</th>"
            "<th style='padding:6px 8px;border:1px solid #ddd;'>保证金/名义</th>"
            "<th style='padding:6px 8px;border:1px solid #ddd;'>实时净浮盈</th>"
            "<th style='padding:6px 8px;border:1px solid #ddd;'>固定 2N 止损</th>"
            "<th style='padding:6px 8px;border:1px solid #ddd;'>动态趋势止盈线 (60根)</th>"
            f"</tr>{''.join(p_rows)}</table>"
            "<p style='font-size:12px;color:#666;margin-top:6px;'>注：P5 无静态止盈目标，空单在 4h 收盘价严格高于前 60 根（10天）高点时自动止盈退出；多单反之。趋势止盈线随 K 线滚动自动跟进。</p>"
        )

    mkt_rows = []
    for pair in PAIRS:
        s = snaps.get(pair)
        if not s:
            continue
        short_lbl = f"{s['dist_short_pct']:+.2f}%" if s["dist_short_pct"] < 0 else f"已破下沿 (+{s['dist_short_pct']:.2f}%)"
        mkt_rows.append(
            f"<tr>"
            f"<td style='padding:6px 8px;border:1px solid #ddd;'><b>{s['pair']}</b></td>"
            f"<td style='padding:6px 8px;border:1px solid #ddd;text-align:right;'>{s['live']:,.2f}</td>"
            f"<td style='padding:6px 8px;border:1px solid #ddd;text-align:right;'>{s['atr']:,.2f} ({s['atr_pct']:.2f}%)</td>"
            f"<td style='padding:6px 8px;border:1px solid #ddd;text-align:right;'>{s['ch_low_330']:,.2f} ~ {s['ch_high_330']:,.2f}</td>"
            f"<td style='padding:6px 8px;border:1px solid #ddd;text-align:right;'>{s['ch_low_60']:,.2f} ~ {s['ch_high_60']:,.2f}</td>"
            f"<td style='padding:6px 8px;border:1px solid #ddd;text-align:right;'>{short_lbl}</td>"
            f"<td style='padding:6px 8px;border:1px solid #ddd;text-align:center;'>{s['sig_text']}</td>"
            f"</tr>"
        )

    closed_html = ""
    if closed_trades:
        c_rows = "".join(
            f"<tr>"
            f"<td style='padding:6px 8px;border:1px solid #ddd;'>{t['pair']} ({'空' if t['is_short'] else '多'})</td>"
            f"<td style='padding:6px 8px;border:1px solid #ddd;'>{str(t['close_date'])[:16]}</td>"
            f"<td style='padding:6px 8px;border:1px solid #ddd;text-align:right;'>{float(t['open_rate']):,.2f} → {float(t['close_rate']):,.2f}</td>"
            f"<td style='padding:6px 8px;border:1px solid #ddd;text-align:right;color:{pnl_color(float(t['close_profit_abs'] or 0))};'><b>{float(t['close_profit_abs'] or 0):+,.2f} USDT</b></td>"
            f"<td style='padding:6px 8px;border:1px solid #ddd;'>{t['exit_reason']}</td>"
            f"</tr>"
            for t in closed_trades[-5:]
        )
        closed_html = (
            "<h3>近期已平仓成交（最新 5 笔）</h3>"
            "<table style='border-collapse:collapse;font-size:13px;width:100%;'>"
            "<tr style='background:#f4f6f8;'>"
            "<th style='padding:6px 8px;border:1px solid #ddd;'>标的</th>"
            "<th style='padding:6px 8px;border:1px solid #ddd;'>平仓时间 UTC</th>"
            "<th style='padding:6px 8px;border:1px solid #ddd;'>开/平仓价</th>"
            "<th style='padding:6px 8px;border:1px solid #ddd;'>净盈亏</th>"
            "<th style='padding:6px 8px;border:1px solid #ddd;'>退出原因</th>"
            f"</tr>{c_rows}</table>"
        )

    err_html = ""
    if errors:
        escaped = "<br>".join(e.replace("<", "&lt;").replace(">", "&gt;") for e in errors[-5:])
        err_html = f"<h3 style='color:#c62828;'>错误日志 (ERROR)</h3><pre style='background:#fff3f3;padding:8px;border:1px solid #f5c6cb;font-size:12px;'>{escaped}</pre>"

    warn_note = f"（历史网络重试等 WARNING 共 {len(warnings)} 条，属正常自动重试）" if warnings else ""
    eq_color = pnl_color(est_equity - 1000.0)
    un_color = pnl_color(tot_unreal_net)

    return f"""<!DOCTYPE html>
<html><body style="font-family:Segoe UI,Microsoft YaHei,Arial,sans-serif;color:#222;line-height:1.6;">
<h2 style="margin-bottom:6px;">P5 海龟模拟盘巡检报告（{now_cn} 北京时间）</h2>
<p style="margin-top:0;color:#555;">策略：<code>RustTurtlePortfolioP5</code>（330/60 纯海龟、3 币独立仓、5x 逐仓、2N=3% 复利）</p>
{alert_banner}
<h3>一、账户净值与运行状态</h3>
<table style="border-collapse:collapse;font-size:13px;width:100%;">
  <tr><td style="padding:5px 12px;border:1px solid #ddd;background:#f7f7f7;width:180px;"><b>估算总净值（含浮盈）</b></td><td style="padding:5px 12px;border:1px solid #ddd;color:{eq_color};font-size:15px;"><b>{est_equity:,.2f} USDT（{est_return_pct:+.2f}%）</b></td></tr>
  <tr><td style="padding:5px 12px;border:1px solid #ddd;background:#f7f7f7;"><b>当前合计净浮盈</b></td><td style="padding:5px 12px;border:1px solid #ddd;color:{un_color};"><b>{tot_unreal_net:+,.2f} USDT</b>（已扣估算双边手续费与资金费）</td></tr>
  <tr><td style="padding:5px 12px;border:1px solid #ddd;background:#f7f7f7;"><b>已实现钱包 / 已用保证金</b></td><td style="padding:5px 12px;border:1px solid #ddd;">{realized_wallet:,.2f} USDT（已平仓 {realized_pnl:+,.2f}）｜ 已用保证金 {tot_margin:,.2f} USDT</td></tr>
  <tr><td style="padding:5px 12px;border:1px solid #ddd;background:#f7f7f7;"><b>持仓 / 已平仓 / 委托</b></td><td style="padding:5px 12px;border:1px solid #ddd;">持仓 {len(enriched_open)} 笔 ｜ 已平仓 {len(closed_trades)} 笔 ｜ 委托 {order_cnt} 笔</td></tr>
  <tr><td style="padding:5px 12px;border:1px solid #ddd;background:#f7f7f7;"><b>进程状态</b></td><td style="padding:5px 12px;border:1px solid #ddd;">{health}（PID: {', '.join(pids) if pids else '未运行'}）{warn_note}</td></tr>
  <tr><td style="padding:5px 12px;border:1px solid #ddd;background:#f7f7f7;"><b>最新心跳</b></td><td style="padding:5px 12px;border:1px solid #ddd;font-family:Consolas,monospace;font-size:12px;">{latest_hb}</td></tr>
</table>

<h3>二、当前持仓与动态止盈/止损价</h3>
{pos_html}
{closed_html}

<h3>三、Gate 实时行情与 330/60 通道</h3>
<table style="border-collapse:collapse;font-size:13px;width:100%;">
  <tr style="background:#f4f6f8;">
    <th style="padding:6px 8px;border:1px solid #ddd;">交易对</th>
    <th style="padding:6px 8px;border:1px solid #ddd;">实时价</th>
    <th style="padding:6px 8px;border:1px solid #ddd;">ATR(20)</th>
    <th style="padding:6px 8px;border:1px solid #ddd;">330 根入场通道</th>
    <th style="padding:6px 8px;border:1px solid #ddd;">60 根趋势退出通道</th>
    <th style="padding:6px 8px;border:1px solid #ddd;">距 330 下沿</th>
    <th style="padding:6px 8px;border:1px solid #ddd;">上根 4h 信号</th>
  </tr>
  {"".join(mkt_rows)}
</table>
{err_html}
<p style="font-size:12px;color:#888;margin-top:16px;">由本地 Python SMTP 监控守护进程自动发送（每分钟巡检变动/ERROR 即时告警 + 每 {routine_minutes} 分钟例行汇报）。</p>
</body></html>
"""


def send_smtp_email(cfg: dict[str, str], subject: str, html_body: str) -> None:
    msg = MIMEText(html_body, "html", "utf-8")
    msg["From"] = email.utils.formataddr(("P5-Turtle-Monitor", cfg["SMTP_USER"]))
    msg["To"] = cfg["MAIL_TO"]
    msg["Subject"] = subject
    msg["Date"] = email.utils.formatdate(localtime=True)
    msg["Message-ID"] = email.utils.make_msgid(domain=cfg["SMTP_USER"].split("@")[-1])

    host = cfg["SMTP_HOST"]
    port = int(cfg["SMTP_PORT"])
    with smtplib.SMTP_SSL(host, port, timeout=30) as server:
        server.login(cfg["SMTP_USER"], cfg["SMTP_PASS"])
        server.sendmail(cfg["SMTP_USER"], [cfg["MAIL_TO"]], msg.as_string())


def run_once(
    cfg: dict[str, str],
    exchange: ccxt.gate,
    engine: _TurtleSignalEngine,
    routine_minutes: int,
    force_send: bool,
    logger: logging.Logger,
) -> None:
    now_epoch = time.time()
    now_dt = datetime.datetime.now(TZ_CN)
    now_cn = now_dt.strftime("%Y-%m-%d %H:%M:%S")
    now_short = now_dt.strftime("%Y-%m-%d %H:%M")

    pids = check_process()
    log_state, latest_hb, errors, warnings = read_log_status()
    realized_wallet, open_trades, closed_trades, order_cnt = read_db_status()

    cur_state = {
        "proc_ok": len(pids) > 0,
        "err_count": len(errors),
        "open_ids": [t["id"] for t in open_trades],
        "closed_ids": [t["id"] for t in closed_trades],
        "order_cnt": order_cnt,
    }
    prev = load_state()
    alerts = detect_alerts(prev, cur_state)
    elapsed = now_epoch - float(prev.get("last_routine_ts", 0.0))
    need_routine = force_send or (elapsed >= routine_minutes * 60)

    if not alerts and not need_routine:
        if not prev:
            cur_state["last_routine_ts"] = now_epoch
            save_state(cur_state)
        return

    try:
        snaps = fetch_market_snapshot(exchange, engine)
    except Exception as exc:
        logger.warning("Failed to fetch Gate market snapshot: %s", exc)
        snaps = {}

    enriched_open, tot_unreal_net, _, tot_margin = compute_open_valuation(open_trades, snaps)
    est_equity = realized_wallet + tot_unreal_net
    health = "正常 RUNNING" if (cur_state["proc_ok"] and not errors) else f"异常 (PID={pids}, LOG={log_state})"
    html = build_html(
        now_cn, health, pids, latest_hb, realized_wallet, enriched_open, tot_unreal_net, tot_margin,
        closed_trades, order_cnt, snaps, errors, warnings, alerts, routine_minutes,
    )
    tag = "即时告警" if alerts else "例行汇报"
    pnl_tag = f"浮盈 {tot_unreal_net:+.2f} USDT" if open_trades else "空仓"
    subject = f"P5 模拟盘{tag} ({pnl_tag}) {now_short}"
    send_smtp_email(cfg, subject, html)

    cur_state["last_routine_ts"] = now_epoch if need_routine else float(prev.get("last_routine_ts", now_epoch))
    save_state(cur_state)
    logger.info(
        "SMTP_SENT [%s] to=%s | health=%s | open=%d | unreal=%+.2f | equity=%.2f | alerts=%s",
        tag, cfg["MAIL_TO"], health, len(open_trades), tot_unreal_net, est_equity, alerts,
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--env-file", type=pathlib.Path, default=ENV_FILE)
    parser.add_argument("--check-seconds", type=int, default=60, help="巡检间隔（秒），默认 60 秒")
    parser.add_argument("--routine-minutes", type=int, default=30, help="例行汇总邮件间隔（分钟），默认 30 分钟")
    parser.add_argument("--once", action="store_true", help="仅执行一次后退出")
    parser.add_argument("--force-send", action="store_true", help="强制立即发送一封状态邮件")
    args = parser.parse_args()

    logger = setup_logging()
    cfg = load_smtp_config(args.env_file)
    exchange = ccxt.gate({
        "timeout": 30000,
        "has": {"fetchCurrencies": False},
        "options": {
            "defaultType": "swap",
            "fetchMarkets": {"types": ["swap"]},
            "swap": {"fetchMarkets": {"settlementCurrencies": ["usdt"]}},
        },
    })
    engine = _TurtleSignalEngine(330, 60)

    if args.once:
        run_once(cfg, exchange, engine, args.routine_minutes, args.force_send, logger)
        return 0

    logger.info(
        "P5 local SMTP monitor started: sender=%s -> to=%s | check=%ds | routine=%dm",
        cfg["SMTP_USER"], cfg["MAIL_TO"], args.check_seconds, args.routine_minutes,
    )
    first = args.force_send
    while True:
        try:
            run_once(cfg, exchange, engine, args.routine_minutes, first, logger)
            first = False
        except Exception:
            logger.exception("Monitor check failed; will retry on next cycle")
        time.sleep(max(10, args.check_seconds))


if __name__ == "__main__":
    sys.exit(main())
