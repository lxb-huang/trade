"""独立 Rust 极速订单簿引擎 (p5-orderbook) 内部长连接客户端与实盘策略 SDK。

生产 K3s 集群内通过 `http://p5-orderbook:9100`（ClusterIP + HTTP/1.1 Keep-Alive 连接池）访问，
同机/集群内单次查询仅 < 0.5 ms，算上东京节点到 Gate.io `futures.obu` (~3.9 ms)，总延迟 < 5 ms。
"""

from __future__ import annotations

import os
from typing import Any
from urllib.parse import urlencode

import httpx

DEFAULT_ENGINE_URL = "http://127.0.0.1:9100"

_async_client: httpx.AsyncClient | None = None
_sync_client: httpx.Client | None = None


class OrderBookEngineError(RuntimeError):
    """独立 Rust 订单簿引擎不可达或返回异常。"""

    def __init__(self, message: str, status_code: int = 503) -> None:
        super().__init__(message)
        self.status_code = status_code


def resolve_engine_url() -> str:
    return (os.environ.get("ORDERBOOK_ENGINE_URL") or DEFAULT_ENGINE_URL).rstrip("/")


def normalize_contract(symbol_or_contract: str) -> str:
    up = symbol_or_contract.strip().upper()
    if up.endswith("/USDT:USDT"):
        return f"{up[:-len('/USDT:USDT')]}_USDT"
    if up.endswith("/USDT"):
        return f"{up[:-len('/USDT')]}_USDT"
    if "_" in up:
        return up
    if up.endswith("USDT") and len(up) > 4:
        return f"{up[:-4]}_USDT"
    return f"{up}_USDT"


def _get_async_client() -> httpx.AsyncClient:
    global _async_client
    if _async_client is None or _async_client.is_closed:
        _async_client = httpx.AsyncClient(
            timeout=httpx.Timeout(connect=1.5, read=2.5, write=2.0, pool=2.0),
            limits=httpx.Limits(max_connections=16, max_keepalive_connections=8, keepalive_expiry=60.0),
            trust_env=False,  # 集群内网直连，不走任何宿主机 HTTP 代理
        )
    return _async_client


def _get_sync_client() -> httpx.Client:
    global _sync_client
    if _sync_client is None or _sync_client.is_closed:
        _sync_client = httpx.Client(
            timeout=httpx.Timeout(connect=1.0, read=2.0, write=2.0, pool=2.0),
            limits=httpx.Limits(max_connections=8, max_keepalive_connections=4, keepalive_expiry=60.0),
            trust_env=False,
        )
    return _sync_client


async def close_orderbook_client() -> None:
    global _async_client, _sync_client
    if _async_client is not None and not _async_client.is_closed:
        await _async_client.aclose()
        _async_client = None
    if _sync_client is not None and not _sync_client.is_closed:
        _sync_client.close()
        _sync_client = None


def build_upstream_ws_url(symbol_or_contract: str, depth: int = 20, interval_ms: int = 80) -> str:
    base = resolve_engine_url()
    if base.startswith("https://"):
        ws_base = "wss://" + base[len("https://"):]
    elif base.startswith("http://"):
        ws_base = "ws://" + base[len("http://"):]
    else:
        ws_base = base
    contract = normalize_contract(symbol_or_contract)
    qs = urlencode({"depth": max(1, min(depth, 50)), "interval_ms": max(20, min(interval_ms, 2000))})
    return f"{ws_base}/ws/orderbook/{contract}?{qs}"


async def fetch_orderbook_health() -> dict[str, Any]:
    url = f"{resolve_engine_url()}/health"
    try:
        res = await _get_async_client().get(url)
        res.raise_for_status()
        data = res.json()
        data["available"] = True
        return data
    except Exception as exc:
        return {
            "ok": False,
            "available": False,
            "engine": "p5-orderbook-rust",
            "ws_connected": False,
            "all_healthy": False,
            "contracts": [],
            "error": str(exc),
        }


async def fetch_orderbook_snapshot(symbol_or_contract: str, depth: int = 20) -> dict[str, Any]:
    contract = normalize_contract(symbol_or_contract)
    url = f"{resolve_engine_url()}/v1/orderbook/{contract}"
    try:
        res = await _get_async_client().get(url, params={"depth": max(1, min(depth, 50))})
    except Exception as exc:
        raise OrderBookEngineError(f"Rust 订单簿引擎暂不可用: {exc}", status_code=503) from exc
    if res.status_code == 404:
        detail = res.json().get("detail", f"未订阅合约: {contract}")
        raise OrderBookEngineError(detail, status_code=404)
    if res.status_code >= 400:
        raise OrderBookEngineError(f"订单簿引擎返回异常 ({res.status_code})", status_code=503)
    return res.json()


async def fetch_slippage_estimate(
    symbol_or_contract: str,
    side: str = "buy",
    notional: float = 5000.0,
) -> dict[str, Any]:
    contract = normalize_contract(symbol_or_contract)
    url = f"{resolve_engine_url()}/v1/slippage/{contract}"
    try:
        res = await _get_async_client().get(
            url,
            params={"side": side, "notional": max(10.0, min(notional, 50_000_000.0))},
        )
    except Exception as exc:
        raise OrderBookEngineError(f"Rust 订单簿引擎暂不可用: {exc}", status_code=503) from exc
    if res.status_code == 404:
        detail = res.json().get("detail", f"未订阅合约: {contract}")
        raise OrderBookEngineError(detail, status_code=404)
    if res.status_code >= 400:
        raise OrderBookEngineError(f"滑点估算失败 ({res.status_code})", status_code=503)
    return res.json()


# ---------------------- 供实盘策略 / 脚本直接调用的同步超低延迟 SDK ----------------------


def get_orderbook_sync(symbol_or_contract: str, depth: int = 20) -> dict[str, Any]:
    """同步读取东京本机/集群内 Rust 内存 L2 订单簿（典型耗时 < 0.5 ms）。"""
    contract = normalize_contract(symbol_or_contract)
    res = _get_sync_client().get(
        f"{resolve_engine_url()}/v1/orderbook/{contract}",
        params={"depth": max(1, min(depth, 50))},
    )
    res.raise_for_status()
    return res.json()


def estimate_slippage_sync(
    symbol_or_contract: str,
    side: str = "buy",
    notional_usdt: float = 5000.0,
) -> dict[str, Any]:
    """同步估算指定 USDT 名义金额在真实 50 档盘口下的扫单均价与滑点（bps）。"""
    contract = normalize_contract(symbol_or_contract)
    res = _get_sync_client().get(
        f"{resolve_engine_url()}/v1/slippage/{contract}",
        params={"side": side, "notional": notional_usdt},
    )
    res.raise_for_status()
    return res.json()
