"""P5 量化交易后台管理系统 FastAPI 应用入口。"""

from __future__ import annotations

import asyncio
import os
import pathlib
from contextlib import asynccontextmanager
from typing import Literal

from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from web.auth import COOKIE_NAME, SESSION_TTL_SECONDS, auth_manager, require_user
from web.services.backtest_service import (
    BacktestRunCreateRequest,
    delete_backtest_run,
    ensure_backtest_schema_and_seed,
    get_backtest_reports,
    get_backtest_run_detail,
    list_backtest_runs,
    start_backtest_run,
)
from web.services.config_service import (
    TurtleP5ParamsUpdate,
    read_p5_config,
    read_smtp_info,
    send_test_email,
    update_p5_params,
)
from web.services.market_service import PAIRS, market_service
from web.services.process_service import (
    get_cached_services_status,
    get_services_status,
    read_logs,
    restart_service,
    start_service,
    stop_service,
)
from web.services.trade_service import get_fast_portfolio_snapshot, get_portfolio_snapshot, refresh_trade_cache

ROOT = pathlib.Path(__file__).resolve().parents[1]
DIST_DIR = ROOT / "frontend" / "dist"
SYMBOL_TO_PAIR = {p.split("/")[0]: p for p in PAIRS}


async def _slow_sync_loop() -> None:
    """后台独立协程每 3 秒刷新 SQLite 持仓缓存与进程状态，绝不阻塞 /ws/live 毫秒推送。"""
    while True:
        try:
            await asyncio.to_thread(refresh_trade_cache)
            await asyncio.to_thread(get_services_status)
        except asyncio.CancelledError:
            raise
        except Exception:
            pass
        await asyncio.sleep(3.0)


@asynccontextmanager
async def lifespan(_: FastAPI):
    slow_task: asyncio.Task | None = None
    if os.environ.get("P5_DASHBOARD_SKIP_MARKET_LOOP") != "1":
        try:
            await asyncio.to_thread(ensure_backtest_schema_and_seed)
        except Exception:
            pass
        market_service.start()
        slow_task = asyncio.create_task(_slow_sync_loop())
    try:
        yield
    finally:
        if slow_task and not slow_task.done():
            slow_task.cancel()
            try:
                await slow_task
            except asyncio.CancelledError:
                pass
        await market_service.stop()


app = FastAPI(title="P5 海龟量化交易后台", version="1.0.0", lifespan=lifespan)

# 仅开发期 Vite 代理/本地调试开放同机跨域
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://127.0.0.1:5173", "http://localhost:5173"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


class LoginRequest(BaseModel):
    username: str
    password: str


class ChangePasswordRequest(BaseModel):
    old_password: str
    new_password: str


class ServiceActionRequest(BaseModel):
    routine_minutes: int = 30
    check_seconds: int = 60


COOKIE_SECURE = os.environ.get("DASHBOARD_COOKIE_SECURE", "0") == "1"


def _client_ip(request: Request) -> str:
    return request.client.host if request.client else "unknown"


# ---------------------- 鉴权接口 ----------------------


@app.post("/api/auth/login")
def login(payload: LoginRequest, request: Request, response: Response):
    ip = _client_ip(request)
    if not auth_manager.verify_credentials(payload.username, payload.password, ip):
        auth_manager.record_audit(payload.username, "login_failed", "用户名或密码错误", ip)
        raise HTTPException(status_code=401, detail="用户名或密码错误")
    token = auth_manager.create_token(payload.username.strip())
    response.set_cookie(
        key=COOKIE_NAME,
        value=token,
        max_age=SESSION_TTL_SECONDS,
        httponly=True,
        secure=COOKIE_SECURE,
        samesite="lax",
    )
    auth_manager.record_audit(payload.username.strip(), "login", "管理员登录后台", ip)
    return {"authenticated": True, "username": payload.username.strip()}


@app.post("/api/auth/logout")
def logout(request: Request, response: Response):
    token = request.cookies.get(COOKIE_NAME)
    user = auth_manager.verify_token(token) or "anonymous"
    response.delete_cookie(key=COOKIE_NAME)
    auth_manager.record_audit(user, "logout", "管理员退出登录", _client_ip(request))
    return {"authenticated": False}


@app.get("/api/auth/me")
def me(request: Request):
    token = request.cookies.get(COOKIE_NAME)
    user = auth_manager.verify_token(token)
    return {"authenticated": user is not None, "username": user}


@app.post("/api/auth/change-password")
def change_password(
    payload: ChangePasswordRequest,
    request: Request,
    response: Response,
    user: str = Depends(require_user),
):
    auth_manager.change_password(payload.old_password, payload.new_password, _client_ip(request))
    new_token = auth_manager.create_token(user)
    response.set_cookie(
        key=COOKIE_NAME,
        value=new_token,
        max_age=SESSION_TTL_SECONDS,
        httponly=True,
        secure=COOKIE_SECURE,
        samesite="lax",
    )
    return {"ok": True, "message": "密码已更新"}


# ---------------------- 核心量化数据接口 ----------------------


async def _build_overview_payload() -> dict:
    market = market_service.get_snapshots()
    if not market["pairs"] and os.environ.get("P5_DASHBOARD_SKIP_MARKET_LOOP") != "1":
        await market_service.refresh_once()
        market = market_service.get_snapshots()
    portfolio = await asyncio.to_thread(get_portfolio_snapshot, market["by_pair"])
    services = await asyncio.to_thread(get_services_status)
    config = read_p5_config()
    return {
        "portfolio": portfolio,
        "market": {
            "updated_at": market["updated_at"],
            "updated_ms": market.get("updated_ms"),
            "age_seconds": market["age_seconds"],
            "error": market["error"],
            "stream": market.get("stream"),
            "pairs": market["pairs"],
        },
        "services": services,
        "config_summary": {
            "strategy": config["strategy"],
            "timeframe": config["timeframe"],
            "dry_run": config["dry_run"],
            "turtle_p5": config["turtle_p5"],
        },
    }


@app.get("/api/overview")
async def api_overview(_: str = Depends(require_user)):
    return await _build_overview_payload()


@app.post("/api/market/refresh")
async def api_market_refresh(_: str = Depends(require_user)):
    await market_service.refresh_once()
    return {"ok": True, "updated_at": market_service.get_snapshots()["updated_at"]}


@app.get("/api/charts/{symbol}")
async def api_chart(symbol: str, _: str = Depends(require_user)):
    pair = SYMBOL_TO_PAIR.get(symbol.upper(), symbol)
    if pair not in PAIRS:
        raise HTTPException(status_code=404, detail=f"不支持的交易对: {symbol}")
    chart = market_service.get_chart(pair)
    if chart is None and os.environ.get("P5_DASHBOARD_SKIP_MARKET_LOOP") != "1":
        await market_service.refresh_once()
        chart = market_service.get_chart(pair)
    if chart is None:
        raise HTTPException(status_code=503, detail="行情数据暂未就绪，请稍后重试")
    market = market_service.get_snapshots()
    portfolio = await asyncio.to_thread(get_portfolio_snapshot, market["by_pair"])
    active_pos = next((p for p in portfolio["open_positions"] if p["pair"] == pair), None)
    return {
        **chart,
        "snapshot": market["by_pair"].get(pair),
        "position": active_pos,
    }


@app.get("/api/backtests")
async def api_backtests(_: str = Depends(require_user)):
    return await asyncio.to_thread(get_backtest_reports)


@app.get("/api/backtests/runs")
async def api_list_backtest_runs(
    strategy: str = Query(default=""),
    status: str = Query(default=""),
    keyword: str = Query(default=""),
    limit: int = Query(default=100, ge=1, le=200),
    _: str = Depends(require_user),
):
    return await asyncio.to_thread(list_backtest_runs, strategy, status, keyword, limit)


@app.get("/api/backtests/runs/{run_id}")
async def api_get_backtest_run(run_id: int, _: str = Depends(require_user)):
    detail = await asyncio.to_thread(get_backtest_run_detail, run_id)
    if detail is None:
        raise HTTPException(status_code=404, detail=f"未找到回测记录 #{run_id}")
    return detail


@app.post("/api/backtests/runs")
async def api_create_backtest_run(
    payload: BacktestRunCreateRequest,
    request: Request,
    user: str = Depends(require_user),
):
    try:
        run = await asyncio.to_thread(start_backtest_run, payload, user)
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    auth_manager.record_audit(
        user,
        "start_backtest_run",
        f"id={run['id']} name={payload.name} range={payload.start_date}-{payload.end_date} E={payload.channel_entry_period}/X={payload.channel_exit_period}",
        _client_ip(request),
    )
    return run


@app.delete("/api/backtests/runs/{run_id}")
async def api_delete_backtest_run(
    run_id: int,
    request: Request,
    user: str = Depends(require_user),
):
    try:
        res = await asyncio.to_thread(delete_backtest_run, run_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    auth_manager.record_audit(user, "delete_backtest_run", f"id={run_id}", _client_ip(request))
    return res


@app.get("/api/logs")
async def api_logs(
    source: Literal["bot", "monitor"] = Query(default="bot"),
    limit: int = Query(default=200, ge=20, le=1000),
    hide_heartbeat: bool = Query(default=True),
    level: Literal["ALL", "TRADE", "WARNING", "ERROR"] = Query(default="ALL"),
    keyword: str = Query(default=""),
    _: str = Depends(require_user),
):
    return await asyncio.to_thread(read_logs, source, limit, hide_heartbeat, level, keyword)


@app.get("/api/config")
async def api_get_config(_: str = Depends(require_user)):
    return {
        "p5": read_p5_config(),
        "smtp": read_smtp_info(),
        "audits": auth_manager.recent_audits(30),
    }


@app.put("/api/config/p5")
async def api_update_config(
    payload: TurtleP5ParamsUpdate,
    request: Request,
    user: str = Depends(require_user),
):
    updated = update_p5_params(payload)
    auth_manager.record_audit(
        user,
        "update_p5_config",
        f"E={payload.channel_entry_period}/X={payload.channel_exit_period}, risk={payload.risk_fraction}, lev={payload.research_leverage}x, cmp={payload.compound_wallet}",
        _client_ip(request),
    )
    return {"ok": True, "p5": updated, "note": "参数已保存，重启模拟交易引擎后生效（dry_run 安全锁已强制保持开启）。"}


@app.post("/api/services/{target}/{action}")
async def api_control_service(
    target: Literal["bot", "monitor"],
    action: Literal["start", "stop", "restart"],
    request: Request,
    body: ServiceActionRequest | None = None,
    user: str = Depends(require_user),
):
    opts = body or ServiceActionRequest()
    if action == "start":
        result = await asyncio.to_thread(start_service, target, opts.routine_minutes, opts.check_seconds)
    elif action == "stop":
        result = await asyncio.to_thread(stop_service, target)
    else:
        result = await asyncio.to_thread(restart_service, target, opts.routine_minutes, opts.check_seconds)
    auth_manager.record_audit(user, f"service_{action}", f"target={target}", _client_ip(request))
    return {"ok": True, "result": result, "services": await asyncio.to_thread(get_services_status)}


@app.post("/api/monitor/test-email")
async def api_test_email(request: Request, user: str = Depends(require_user)):
    res = await asyncio.to_thread(send_test_email)
    auth_manager.record_audit(user, "send_test_email", f"ok={res['ok']}", _client_ip(request))
    if not res["ok"]:
        raise HTTPException(status_code=500, detail="\n".join(res["output"]) or "测试邮件发送失败")
    return res


# ---------------------- WebSocket 毫秒级实时推送 ----------------------


def _build_fast_overview_payload() -> dict:
    """纯内存组装完整概览（<0.1ms，无 SQLite 读盘与进程枚举阻塞）。"""
    market = market_service.get_snapshots()
    portfolio = get_fast_portfolio_snapshot(market["by_pair"])
    services = get_cached_services_status()
    config = read_p5_config()
    return {
        "portfolio": portfolio,
        "market": {
            "updated_at": market["updated_at"],
            "updated_ms": market.get("updated_ms"),
            "age_seconds": market["age_seconds"],
            "error": market["error"],
            "stream": market.get("stream"),
            "pairs": market["pairs"],
        },
        "services": services,
        "config_summary": {
            "strategy": config["strategy"],
            "timeframe": config["timeframe"],
            "dry_run": config["dry_run"],
            "turtle_p5": config["turtle_p5"],
        },
    }


@app.websocket("/ws/live")
async def ws_live(websocket: WebSocket):
    token = websocket.cookies.get(COOKIE_NAME)
    if not auth_manager.verify_token(token):
        await websocket.close(code=4401)
        return
    await websocket.accept()
    last_seq = -1
    last_full_sync = 0.0
    last_tick_push = 0.0
    min_tick_interval = 0.033  # 后端兜底流 30fps（33ms），杜绝忙等空转
    try:
        # 建连瞬间立即下发完整快照
        payload = await _build_overview_payload()
        await websocket.send_json({"type": "overview", "data": payload})
        last_full_sync = asyncio.get_running_loop().time()
        last_tick_push = last_full_sync

        while True:
            new_seq = await market_service.wait_for_tick(last_seq, timeout=0.5)
            now = asyncio.get_running_loop().time()

            # 每 3 秒同步一次后台已缓存的持仓/进程心跳（纯内存 <0.1ms，绝不阻塞价格流）
            if now - last_full_sync >= 3.0:
                payload = _build_fast_overview_payload()
                await websocket.send_json({"type": "overview", "data": payload})
                last_full_sync = now
                last_tick_push = now
                last_seq = new_seq
                continue

            if new_seq != last_seq:
                elapsed = now - last_tick_push
                if elapsed < min_tick_interval:
                    await asyncio.sleep(min_tick_interval - elapsed)
                    now = asyncio.get_running_loop().time()
                market = market_service.get_snapshots()
                fast_portfolio = get_fast_portfolio_snapshot(market["by_pair"])
                await websocket.send_json({
                    "type": "tick",
                    "data": {
                        "portfolio": fast_portfolio,
                        "market": {
                            "updated_at": market["updated_at"],
                            "updated_ms": market["updated_ms"],
                            "age_seconds": market["age_seconds"],
                            "error": market["error"],
                            "stream": market["stream"],
                            "pairs": market["pairs"],
                        },
                        "latest_candles": market_service.get_latest_candles(),
                    },
                })
                last_tick_push = now
                last_seq = market_service._tick_seq
    except WebSocketDisconnect:
        return
    except Exception:
        return


# ---------------------- 前端 Vue SPA 静态托管 ----------------------


if (DIST_DIR / "assets").exists():
    app.mount("/assets", StaticFiles(directory=str(DIST_DIR / "assets")), name="assets")


@app.get("/{full_path:path}")
async def serve_spa(full_path: str):
    if full_path.startswith("api/") or full_path.startswith("ws/"):
        return JSONResponse({"detail": "Not Found"}, status_code=404)
    index_file = DIST_DIR / "index.html"
    if not index_file.exists():
        return JSONResponse(
            {"detail": "前端尚未构建，请先在 frontend 目录运行 npm run build。"},
            status_code=503,
        )
    candidate = DIST_DIR / full_path
    if full_path and candidate.is_file() and DIST_DIR in candidate.resolve().parents:
        return FileResponse(str(candidate))
    return FileResponse(
        str(index_file),
        headers={"Cache-Control": "no-store, no-cache, must-revalidate", "Pragma": "no-cache"},
    )
