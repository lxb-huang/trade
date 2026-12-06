"""Gate 永续官方 WebSocket 毫秒级行情流 + 4h Rust 原生 330/60 通道缓存服务。"""

from __future__ import annotations

import asyncio
import datetime
import json
import logging
import os
import pathlib
import sys
import time
from typing import Any

import ccxt
import numpy as np
import pandas as pd
import websockets

ROOT = pathlib.Path(__file__).resolve().parents[2]
DATA_DIR = pathlib.Path(os.environ.get("P5_DATA_DIR") or (ROOT / "user_data"))
CONFIG_PATH = DATA_DIR / "config.turtle-p5.json"
PAIRS = ("BTC/USDT:USDT", "ETH/USDT:USDT", "SOL/USDT:USDT")
CONTRACT_TO_PAIR = {f"{p.split('/')[0]}_USDT": p for p in PAIRS}
CONTRACTS = list(CONTRACT_TO_PAIR.keys())
GATE_WS_URL = "wss://fx-ws.gateio.ws/v4/ws/usdt"
TZ_CN = datetime.timezone(datetime.timedelta(hours=8))
logger = logging.getLogger("p5_dashboard.market")

if str(ROOT / "user_data" / "strategies") not in sys.path:
    sys.path.insert(0, str(ROOT / "user_data" / "strategies"))

from RustTurtlePerpetual import _TurtleSignal, _TurtleSignalEngine


def _read_periods() -> tuple[int, int]:
    try:
        cfg = json.loads(CONFIG_PATH.read_text(encoding="utf-8")).get("turtle_p5", {})
        return int(cfg.get("channel_entry_period", 330)), int(cfg.get("channel_exit_period", 60))
    except Exception:
        return 330, 60


class MarketCacheService:
    """两路并行行情引擎：
    1. Gate 官方永续 WebSocket (`futures.trades` + `futures.tickers`) 毫秒级推送最新成交价与标记价；
    2. REST 每 60 秒同步 4h 历史 K 线并调用 `rust_quant.dll` 重算 330/60 唐奇安通道与 ATR(20)。
    """

    def __init__(self, candle_refresh_seconds: int = 60) -> None:
        self.candle_refresh_seconds = candle_refresh_seconds
        self._snapshots: dict[str, dict[str, Any]] = {}
        self._charts: dict[str, dict[str, Any]] = {}
        self._live_prices: dict[str, float] = {}
        self._mark_prices: dict[str, float] = {}
        self._change_24h: dict[str, float] = {}
        self._book_bbo: dict[str, dict[str, float]] = {}
        self._last_trade_ts: dict[str, float] = {}
        self._last_event_ms: dict[str, int] = {}
        self._updated_at: str | None = None
        self._updated_ms: int = 0
        self._updated_ts: float = 0.0
        self._last_error: str | None = None

        self._ws_connected: bool = False
        self._tick_count: int = 0
        self._latency_ms: int | None = None
        self._net_rtt_ms: int | None = None
        self._tick_seq: int = 0
        self._tick_cond: asyncio.Condition | None = None

        self._candle_task: asyncio.Task | None = None
        self._ws_task: asyncio.Task | None = None
        self._exchange = ccxt.gate({
            "timeout": 25000,
            "has": {"fetchCurrencies": False},
            "options": {
                "defaultType": "swap",
                "fetchMarkets": {"types": ["swap"]},
                "swap": {"fetchMarkets": {"settlementCurrencies": ["usdt"]}},
            },
        })
        self._engines: dict[tuple[int, int], _TurtleSignalEngine] = {}

    def _get_engine(self, entry_p: int, exit_p: int) -> _TurtleSignalEngine:
        key = (entry_p, exit_p)
        if key not in self._engines:
            self._engines[key] = _TurtleSignalEngine(entry_p, exit_p)
        return self._engines[key]

    def _apply_live_price(self, pair: str, live_px: float, mark_px: float | None = None, change_pct: float | None = None, event_ms: int | None = None, from_trade: bool = False) -> bool:
        if event_ms:
            prev_ev = self._last_event_ms.get(pair, 0)
            if event_ms < prev_ev:
                return False
            self._last_event_ms[pair] = event_ms
        prev_live = self._live_prices.get(pair)
        prev_mark = self._mark_prices.get(pair)
        self._live_prices[pair] = live_px
        if mark_px is not None:
            self._mark_prices[pair] = mark_px
        if change_pct is not None:
            self._change_24h[pair] = change_pct

        now_ts = time.time()
        if from_trade:
            self._last_trade_ts[pair] = now_ts
        now_ms = int(now_ts * 1000)
        self._updated_ts = now_ts
        self._updated_ms = now_ms
        self._updated_at = datetime.datetime.fromtimestamp(now_ts, TZ_CN).strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]
        if event_ms and self._net_rtt_ms is None:
            diff = now_ms - event_ms
            if -5000 < diff < 60000:
                self._latency_ms = max(1, diff)

        snap = self._snapshots.get(pair)
        if snap is not None:
            snap["live"] = live_px
            if mark_px is not None:
                snap["mark"] = mark_px
            elif snap.get("mark") is None:
                snap["mark"] = live_px
            if change_pct is not None:
                snap["change_24h_pct"] = change_pct
            if live_px > 0:
                snap["atr_pct"] = snap["atr"] / live_px * 100.0
                span = max(snap["ch_high_entry"] - snap["ch_low_entry"], 1e-9)
                snap["pos_in_entry_pct"] = max(0.0, min(100.0, (live_px - snap["ch_low_entry"]) / span * 100.0))
                snap["dist_short_pct"] = (snap["ch_low_entry"] - live_px) / live_px * 100.0
                snap["dist_long_pct"] = (snap["ch_high_entry"] - live_px) / live_px * 100.0

        chart = self._charts.get(pair)
        if chart is not None and chart["candles"]:
            last_bar = chart["candles"][-1]
            last_bar["close"] = live_px
            if live_px > last_bar["high"]:
                last_bar["high"] = live_px
            if live_px < last_bar["low"]:
                last_bar["low"] = live_px

        changed = (prev_live != live_px) or (mark_px is not None and prev_mark != mark_px)
        self._tick_count += 1
        return changed

    def _apply_book_ticker(self, pair: str, bid: float, bid_size: float, ask: float, ask_size: float, event_ms: int | None = None) -> bool:
        if event_ms:
            prev_ev = self._last_event_ms.get(pair, 0)
            if event_ms < prev_ev:
                return False
            self._last_event_ms[pair] = event_ms
        prev = self._book_bbo.get(pair)
        mid = (bid + ask) / 2.0 if (bid > 0 and ask > 0) else 0.0
        spread_bps = ((ask - bid) / mid * 10000.0) if mid > 0 else 0.0
        bbo = {
            "bid": bid,
            "bid_size": bid_size,
            "ask": ask,
            "ask_size": ask_size,
            "spread_bps": round(spread_bps, 2),
        }
        self._book_bbo[pair] = bbo
        now_ts = time.time()
        self._updated_ts = now_ts
        self._updated_ms = int(now_ts * 1000)
        self._updated_at = datetime.datetime.fromtimestamp(now_ts, TZ_CN).strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]
        snap = self._snapshots.get(pair)
        live_synced = False
        if snap is not None:
            snap["bid"] = bid
            snap["bid_size"] = bid_size
            snap["ask"] = ask
            snap["ask_size"] = ask_size
            snap["spread_bps"] = bbo["spread_bps"]
            # 若盘口区间已偏离上一笔成交价，或超过 250ms 无成交帧，立即按实时盘口中间价联动更新现价，绝不滞后
            cur_live = self._live_prices.get(pair, snap.get("live", 0.0))
            if mid > 0 and (
                cur_live <= 0
                or cur_live < bid
                or cur_live > ask
                or (now_ts - self._last_trade_ts.get(pair, 0.0) >= 0.25)
            ):
                synced_px = round(mid, 4)
                if synced_px != cur_live:
                    self._live_prices[pair] = synced_px
                    snap["live"] = synced_px
                    snap["atr_pct"] = snap["atr"] / synced_px * 100.0
                    span = max(snap["ch_high_entry"] - snap["ch_low_entry"], 1e-9)
                    snap["pos_in_entry_pct"] = max(0.0, min(100.0, (synced_px - snap["ch_low_entry"]) / span * 100.0))
                    snap["dist_short_pct"] = (snap["ch_low_entry"] - synced_px) / synced_px * 100.0
                    snap["dist_long_pct"] = (snap["ch_high_entry"] - synced_px) / synced_px * 100.0
                    chart = self._charts.get(pair)
                    if chart is not None and chart["candles"]:
                        last_bar = chart["candles"][-1]
                        last_bar["close"] = synced_px
                        if synced_px > last_bar["high"]:
                            last_bar["high"] = synced_px
                        if synced_px < last_bar["low"]:
                            last_bar["low"] = synced_px
                    live_synced = True
        self._tick_count += 1
        return live_synced or prev is None or prev["bid"] != bid or prev["ask"] != ask or prev["bid_size"] != bid_size or prev["ask_size"] != ask_size

    async def _notify_tick(self) -> None:
        self._tick_seq += 1
        if self._tick_cond is not None:
            async with self._tick_cond:
                self._tick_cond.notify_all()

    async def wait_for_tick(self, last_seq: int, timeout: float = 1.0) -> int:
        if self._tick_cond is None:
            self._tick_cond = asyncio.Condition()
        if self._tick_seq != last_seq:
            return self._tick_seq
        async with self._tick_cond:
            try:
                await asyncio.wait_for(self._tick_cond.wait(), timeout=timeout)
            except asyncio.TimeoutError:
                pass
        return self._tick_seq

    async def _ws_loop(self) -> None:
        backoff = 1.0
        while True:
            try:
                # 禁用 RFC6455 控制帧 ping（Gate 永续节点不支持导致每 40 秒 1011 断线），改用官方 futures.ping 心跳
                async with websockets.connect(
                    GATE_WS_URL,
                    ping_interval=None,
                    ping_timeout=None,
                    close_timeout=5,
                    max_queue=256,
                ) as ws:
                    self._ws_connected = True
                    backoff = 1.0
                    ping_sent_perf = 0.0
                    print(f"[MarketWS] 已连接 Gate 永续 WebSocket: {GATE_WS_URL}", flush=True)
                    logger.info("Connected to Gate Futures WebSocket: %s", GATE_WS_URL)

                    async def _heartbeat_loop() -> None:
                        nonlocal ping_sent_perf
                        while True:
                            try:
                                ping_sent_perf = time.perf_counter()
                                await ws.send(json.dumps({
                                    "time": int(time.time()),
                                    "channel": "futures.ping",
                                }))
                            except Exception:
                                return
                            await asyncio.sleep(15.0)

                    hb_task = asyncio.create_task(_heartbeat_loop())
                    try:
                        for channel in ("futures.book_ticker", "futures.trades", "futures.tickers"):
                            await ws.send(json.dumps({
                                "time": int(time.time()),
                                "channel": channel,
                                "event": "subscribe",
                                "payload": CONTRACTS,
                            }))
                        async for raw_msg in ws:
                            try:
                                msg = json.loads(raw_msg)
                            except json.JSONDecodeError:
                                continue
                            channel = msg.get("channel")
                            if channel == "futures.pong":
                                if ping_sent_perf > 0:
                                    rtt_ms = int(round((time.perf_counter() - ping_sent_perf) * 1000.0))
                                    self._net_rtt_ms = rtt_ms
                                    self._latency_ms = max(1, int(round(rtt_ms / 2.0)))
                                    ping_sent_perf = 0.0
                                continue
                            if msg.get("event") != "update":
                                continue
                            result = msg.get("result")
                            items = result if isinstance(result, list) else ([result] if isinstance(result, dict) else [])
                            any_changed = False
                            if channel == "futures.book_ticker":
                                for item in items:
                                    pair = CONTRACT_TO_PAIR.get(item.get("s", ""))
                                    b_s = item.get("b")
                                    a_s = item.get("a")
                                    if pair and b_s and a_s:
                                        ev_ms = int(item.get("t") or msg.get("time_ms") or 0) or None
                                        if self._apply_book_ticker(
                                            pair,
                                            float(b_s),
                                            float(item.get("B") or 0),
                                            float(a_s),
                                            float(item.get("A") or 0),
                                            event_ms=ev_ms,
                                        ):
                                            any_changed = True
                            elif channel == "futures.trades":
                                for item in items:
                                    pair = CONTRACT_TO_PAIR.get(item.get("contract", ""))
                                    price_str = item.get("price")
                                    if pair and price_str:
                                        px = float(price_str)
                                        ts_ms = int(item.get("create_time_ms") or 0) or None
                                        if self._apply_live_price(pair, px, event_ms=ts_ms, from_trade=True):
                                            any_changed = True
                            elif channel == "futures.tickers":
                                # tickers 约 1 秒推一次且 last 滞后，绝不用它覆盖实时 trades 最新价，仅更新标记价与涨跌幅
                                for item in items:
                                    pair = CONTRACT_TO_PAIR.get(item.get("contract", ""))
                                    if not pair:
                                        continue
                                    last_s = item.get("last")
                                    mark_s = item.get("mark_price")
                                    chg_s = item.get("change_percentage")
                                    px = self._live_prices.get(pair) or (float(last_s) if last_s else None)
                                    if px:
                                        mark_v = float(mark_s) if mark_s else None
                                        chg_v = float(chg_s) if chg_s is not None else None
                                        ts_ms = int(msg.get("time_ms") or 0) or None
                                        if self._apply_live_price(pair, px, mark_px=mark_v, change_pct=chg_v, event_ms=ts_ms):
                                            any_changed = True
                            if any_changed:
                                await self._notify_tick()
                    finally:
                        hb_task.cancel()
            except asyncio.CancelledError:
                self._ws_connected = False
                raise
            except Exception as exc:
                self._ws_connected = False
                logger.warning("Gate Futures WS disconnected (%s); reconnecting in %.1fs", exc, backoff)
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2.0, 15.0)

    def _fetch_candles_sync(self) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:
        entry_p, exit_p = _read_periods()
        engine = self._get_engine(entry_p, exit_p)
        snapshots: dict[str, dict[str, Any]] = {}
        charts: dict[str, dict[str, Any]] = {}
        limit = max(460, entry_p + 130)

        for pair in PAIRS:
            ohlcv = self._exchange.fetch_ohlcv(pair, timeframe="4h", limit=limit)
            df = pd.DataFrame(ohlcv, columns=["ts", "open", "high", "low", "close", "volume"])
            df["date"] = pd.to_datetime(df["ts"], unit="ms", utc=True)
            closed = df.iloc[:-1].reset_index(drop=True)

            # 优先使用已收到的 WS 毫秒最新价，避免 REST 覆盖成旧价格
            live_px = self._live_prices.get(pair, float(df.iloc[-1]["close"]))
            mark_px = self._mark_prices.get(pair, live_px)
            change_24h = self._change_24h.get(pair)
            if pair not in self._live_prices:
                try:
                    ticker = self._exchange.fetch_ticker(pair)
                    if ticker.get("last"):
                        live_px = float(ticker["last"])
                        self._live_prices[pair] = live_px
                    if ticker.get("info", {}).get("mark_price"):
                        mark_px = float(ticker["info"]["mark_price"])
                        self._mark_prices[pair] = mark_px
                    if ticker.get("percentage") is not None:
                        change_24h = float(ticker["percentage"])
                        self._change_24h[pair] = change_24h
                except Exception:
                    pass

            raw = engine.evaluate(closed[["date", "open", "high", "low", "close", "volume"]], pair)
            sig = raw.view(np.dtype(_TurtleSignal)).reshape(-1)
            last_sig = sig[-1]
            atr = float(last_sig["atr"])

            ch_high_entry = float(closed["high"].iloc[-entry_p:].max())
            ch_low_entry = float(closed["low"].iloc[-entry_p:].min())
            ch_high_exit = float(closed["high"].iloc[-exit_p:].max())
            ch_low_exit = float(closed["low"].iloc[-exit_p:].min())

            entry_span = max(ch_high_entry - ch_low_entry, 1e-9)
            pos_in_entry_pct = max(0.0, min(100.0, (live_px - ch_low_entry) / entry_span * 100.0))

            bbo = self._book_bbo.get(pair, {})
            snapshots[pair] = {
                "pair": pair,
                "symbol": pair.split("/")[0],
                "live": live_px,
                "mark": mark_px,
                "bid": bbo.get("bid"),
                "bid_size": bbo.get("bid_size"),
                "ask": bbo.get("ask"),
                "ask_size": bbo.get("ask_size"),
                "spread_bps": bbo.get("spread_bps"),
                "change_24h_pct": change_24h,
                "atr": atr,
                "atr_pct": atr / live_px * 100.0 if live_px > 0 else 0.0,
                "entry_period": entry_p,
                "exit_period": exit_p,
                "ch_low_entry": ch_low_entry,
                "ch_high_entry": ch_high_entry,
                "ch_low_exit": ch_low_exit,
                "ch_high_exit": ch_high_exit,
                "pos_in_entry_pct": pos_in_entry_pct,
                "dist_short_pct": (ch_low_entry - live_px) / live_px * 100.0,
                "dist_long_pct": (ch_high_entry - live_px) / live_px * 100.0,
                "last_closed_utc": str(closed.iloc[-1]["date"])[:16],
                "last_closed_close": float(closed.iloc[-1]["close"]),
                "signal": (
                    "LONG" if last_sig["enter_long"] else
                    "SHORT" if last_sig["enter_short"] else
                    "NONE"
                ),
            }

            display_n = 140
            start_idx = max(entry_p, len(df) - display_n)
            highs = df["high"].to_numpy(dtype=np.float64)
            lows = df["low"].to_numpy(dtype=np.float64)
            opens = df["open"].to_numpy(dtype=np.float64)
            closes = df["close"].to_numpy(dtype=np.float64)
            ts_sec = (df["ts"].to_numpy(dtype=np.int64) // 1000).tolist()

            candles = []
            entry_upper = []
            entry_lower = []
            exit_upper = []
            exit_lower = []
            for idx in range(start_idx, len(df)):
                t = ts_sec[idx]
                c_close = live_px if idx == len(df) - 1 else float(closes[idx])
                c_high = max(float(highs[idx]), c_close) if idx == len(df) - 1 else float(highs[idx])
                c_low = min(float(lows[idx]), c_close) if idx == len(df) - 1 else float(lows[idx])
                candles.append({
                    "time": t,
                    "open": float(opens[idx]),
                    "high": c_high,
                    "low": c_low,
                    "close": c_close,
                })
                if idx >= entry_p:
                    entry_upper.append({"time": t, "value": float(np.max(highs[idx - entry_p : idx]))})
                    entry_lower.append({"time": t, "value": float(np.min(lows[idx - entry_p : idx]))})
                if idx >= exit_p:
                    exit_upper.append({"time": t, "value": float(np.max(highs[idx - exit_p : idx]))})
                    exit_lower.append({"time": t, "value": float(np.min(lows[idx - exit_p : idx]))})

            charts[pair] = {
                "pair": pair,
                "entry_period": entry_p,
                "exit_period": exit_p,
                "candles": candles,
                "entry_upper": entry_upper,
                "entry_lower": entry_lower,
                "exit_upper": exit_upper,
                "exit_lower": exit_lower,
            }

        return snapshots, charts

    async def refresh_once(self) -> None:
        try:
            snapshots, charts = await asyncio.to_thread(self._fetch_candles_sync)
            self._snapshots = snapshots
            self._charts = charts
            now_ts = time.time()
            self._updated_ts = now_ts
            self._updated_ms = int(now_ts * 1000)
            self._updated_at = datetime.datetime.fromtimestamp(now_ts, TZ_CN).strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]
            self._last_error = None
            await self._notify_tick()
        except Exception as exc:
            self._last_error = str(exc)
            logger.warning("Candle cache refresh failed: %s", exc)

    async def _candle_loop(self) -> None:
        while True:
            await self.refresh_once()
            await asyncio.sleep(self.candle_refresh_seconds)

    def start(self) -> None:
        if self._tick_cond is None:
            self._tick_cond = asyncio.Condition()
        if self._candle_task is None or self._candle_task.done():
            self._candle_task = asyncio.create_task(self._candle_loop())
        if self._ws_task is None or self._ws_task.done():
            self._ws_task = asyncio.create_task(self._ws_loop())

    async def stop(self) -> None:
        for task in (self._ws_task, self._candle_task):
            if task and not task.done():
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass
        self._ws_connected = False

    def get_stream_stats(self) -> dict[str, Any]:
        return {
            "gate_ws_connected": self._ws_connected,
            "tick_count": self._tick_count,
            "latency_ms": self._latency_ms,
            "net_rtt_ms": self._net_rtt_ms,
            "updated_at": self._updated_at,
            "updated_ms": self._updated_ms,
        }

    def get_latest_candles(self) -> dict[str, dict[str, Any]]:
        out = {}
        for pair, chart in self._charts.items():
            if chart.get("candles"):
                out[pair] = dict(chart["candles"][-1])
        return out

    def get_snapshots(self) -> dict[str, Any]:
        return {
            "updated_at": self._updated_at,
            "updated_ms": self._updated_ms,
            "age_seconds": round(time.time() - self._updated_ts, 3) if self._updated_ts else None,
            "error": self._last_error,
            "stream": self.get_stream_stats(),
            "pairs": [dict(self._snapshots[p]) for p in PAIRS if p in self._snapshots],
            "by_pair": {p: dict(s) for p, s in self._snapshots.items()},
        }

    def get_chart(self, pair: str) -> dict[str, Any] | None:
        return self._charts.get(pair)


market_service = MarketCacheService()
