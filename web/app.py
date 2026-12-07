"""P5 量化交易后台管理系统 FastAPI 应用入口。"""

from __future__ import annotations

import asyncio
import json
import os
import pathlib
from collections import defaultdict
from contextlib import asynccontextmanager
from typing import Literal

from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from web.auth import (
    AuthSessionError,
    COOKIE_NAME,
    SESSION_TTL_SECONDS,
    auth_manager,
    extract_token,
    get_permission_catalog,
    require_auth_user,
    require_permission,
    user_has_permission,
)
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
from web.services.orderbook_service import (
    OrderBookEngineError,
    build_upstream_ws_url,
    close_orderbook_client,
    fetch_orderbook_health,
    fetch_orderbook_snapshot,
    fetch_slippage_estimate,
)
from web.services.process_service import (
    get_cached_services_status,
    get_services_status,
    read_logs,
    restart_service,
    start_service,
    stop_service,
)
from web.services.short_swing_service import (
    ShortSwingBacktestRunRequest,
    ShortSwingParamsUpdate,
    control_short_swing_service,
    delete_short_swing_backtest_run,
    get_short_swing_backtests,
    get_short_swing_chart,
    get_short_swing_overview,
    read_short_swing_config,
    read_short_swing_logs,
    start_short_swing_backtest_run,
    update_short_swing_params,
)
from web.services.trade_service import get_fast_portfolio_snapshot, get_portfolio_snapshot, refresh_trade_cache

ROOT = pathlib.Path(__file__).resolve().parents[1]
DIST_DIR = ROOT / "frontend" / "dist"
SYMBOL_TO_PAIR = {p.split("/")[0]: p for p in PAIRS}


async def _slow_sync_loop() -> None:
    """后台独立协程每 3 秒刷新数据库持仓缓存与进程状态，绝不阻塞 /ws/live 毫秒推送。"""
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
    try:
        await asyncio.to_thread(auth_manager.ensure_initialized)
    except Exception:
        pass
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
        await close_orderbook_client()


app = FastAPI(title="P5 海龟量化交易后台", version="2.0.0", lifespan=lifespan)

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


class CreateUserRequest(BaseModel):
    username: str = Field(min_length=3, max_length=32)
    password: str = Field(min_length=8, max_length=128)
    display_name: str = Field(default="", max_length=120)
    role: str = Field(default="viewer", max_length=32)
    is_superuser: bool = False
    permissions: list[str] | None = None
    is_active: bool = True
    notes: str = Field(default="", max_length=300)


class UpdateUserRequest(BaseModel):
    display_name: str | None = Field(default=None, max_length=120)
    role: str | None = Field(default=None, max_length=32)
    is_superuser: bool | None = None
    permissions: list[str] | None = None
    is_active: bool | None = None
    notes: str | None = Field(default=None, max_length=300)


class UpdateUserPermissionsRequest(BaseModel):
    role: str = Field(default="custom", max_length=32)
    is_superuser: bool = False
    permissions: list[str] = Field(default_factory=list)


class ResetUserPasswordRequest(BaseModel):
    new_password: str = Field(min_length=8, max_length=128)


COOKIE_SECURE = os.environ.get("DASHBOARD_COOKIE_SECURE", "0") == "1"
WS_CLOSE_UNAUTHENTICATED = 4401
WS_CLOSE_FORBIDDEN = 4403
WS_CLOSE_SESSION_KICKED = 4409


class SessionConnectionHub:
    """维护在线 WebSocket 会话连接，实现同账号新登录时毫秒级实时踢下旧会话。"""

    def __init__(self) -> None:
        self._connections: dict[int, list[tuple[str, WebSocket]]] = defaultdict(list)

    def register(self, user_id: int, session_id: str, websocket: WebSocket) -> tuple[str, WebSocket]:
        entry = (session_id, websocket)
        self._connections[user_id].append(entry)
        return entry

    def unregister(self, user_id: int, entry: tuple[str, WebSocket]) -> None:
        conns = self._connections.get(user_id)
        if not conns:
            return
        try:
            conns.remove(entry)
        except ValueError:
            pass
        if not conns:
            self._connections.pop(user_id, None)

    async def _notify_and_close(
        self,
        entries: list[tuple[str, WebSocket]],
        *,
        code: str,
        detail: str,
        kicked_at: str | None = None,
        kicked_ip: str | None = None,
    ) -> int:
        close_code = WS_CLOSE_SESSION_KICKED if code == "session_kicked" else WS_CLOSE_UNAUTHENTICATED
        payload = {
            "type": "session_kicked",
            "code": code,
            "detail": detail,
            "kicked_at": kicked_at,
            "kicked_ip": kicked_ip,
        }
        closed = 0
        for _, ws in entries:
            try:
                await ws.send_json(payload)
            except Exception:
                pass
            try:
                await ws.close(code=close_code)
            except Exception:
                pass
            closed += 1
        return closed

    async def kick_other_sessions(
        self,
        user_id: int,
        keep_session_id: str,
        *,
        code: str = "session_kicked",
        detail: str,
        kicked_at: str | None = None,
        kicked_ip: str | None = None,
    ) -> int:
        conns = list(self._connections.get(user_id, []))
        targets = [entry for entry in conns if not keep_session_id or entry[0] != keep_session_id]
        if not targets:
            return 0
        return await self._notify_and_close(
            targets,
            code=code,
            detail=detail,
            kicked_at=kicked_at,
            kicked_ip=kicked_ip,
        )

    async def kick_session(
        self,
        user_id: int,
        session_id: str,
        *,
        code: str = "session_revoked",
        detail: str,
    ) -> int:
        conns = list(self._connections.get(user_id, []))
        targets = [entry for entry in conns if not session_id or entry[0] == session_id]
        if not targets:
            return 0
        return await self._notify_and_close(targets, code=code, detail=detail)


session_hub = SessionConnectionHub()


@app.exception_handler(AuthSessionError)
async def auth_session_error_handler(_: Request, exc: AuthSessionError):
    return JSONResponse(
        status_code=exc.status_code,
        content={
            "detail": exc.detail,
            "code": exc.code,
            "kicked_at": exc.kicked_at,
            "kicked_ip": exc.kicked_ip,
        },
    )


def _client_ip(request: Request) -> str:
    xff = request.headers.get("x-forwarded-for", "").strip()
    if xff:
        first = xff.split(",")[0].strip()
        if first:
            return first
    xri = request.headers.get("x-real-ip", "").strip()
    if xri:
        return xri
    return request.client.host if request.client else "unknown"


# ---------------------- 鉴权与权限目录接口 ----------------------


@app.post("/api/auth/login")
async def login(payload: LoginRequest, request: Request, response: Response):
    ip = _client_ip(request)
    user, session_id, kick_info = await asyncio.to_thread(
        auth_manager.authenticate_login, payload.username, payload.password, ip
    )
    token = await asyncio.to_thread(auth_manager.create_token_for_user, user, session_id)
    kicked_at = user.get("last_login_at")
    when_part = f"于 {kicked_at} " if kicked_at else ""
    ip_part = f"（IP: {ip}）" if ip else ""
    kick_detail = f"您的账号已{when_part}在其他设备{ip_part}登录，当前会话已强制下线。"
    await session_hub.kick_other_sessions(
        user["id"],
        keep_session_id=session_id,
        code="session_kicked",
        detail=kick_detail,
        kicked_at=kicked_at,
        kicked_ip=ip,
    )
    response.set_cookie(
        key=COOKIE_NAME,
        value=token,
        max_age=SESSION_TTL_SECONDS,
        httponly=True,
        secure=COOKIE_SECURE,
        samesite="lax",
    )
    audit_suffix = "，并踢下先前在线会话" if kick_info["kicked_previous"] else ""
    await asyncio.to_thread(
        auth_manager.record_audit,
        user["username"],
        "login",
        f"登录后台（角色: {user['role_label']}{audit_suffix}）",
        ip,
    )
    return {
        "authenticated": True,
        "username": user["username"],
        "user": user,
        "permissions": user["permissions"],
        "is_superuser": user["is_superuser"],
        "kicked_previous": kick_info["kicked_previous"],
        "previous_login_ip": kick_info["previous_login_ip"],
        "previous_login_at": kick_info["previous_login_at"],
    }


@app.post("/api/auth/logout")
async def logout(request: Request, response: Response):
    token = extract_token(request, request.cookies.get(COOKIE_NAME))
    user, session_id = await asyncio.to_thread(auth_manager.logout_token, token, _client_ip(request))
    response.delete_cookie(key=COOKIE_NAME)
    if user:
        await session_hub.kick_session(
            user["id"],
            session_id,
            code="session_revoked",
            detail="当前账号已退出登录。",
        )
    return {"authenticated": False}


@app.get("/api/auth/me")
def me(request: Request):
    token = extract_token(request, request.cookies.get(COOKIE_NAME))
    res = auth_manager.verify_token_status(token)
    if not res["valid"] or not res["user"]:
        return {
            "authenticated": False,
            "username": None,
            "user": None,
            "permissions": [],
            "is_superuser": False,
            "code": res["code"],
            "detail": res["detail"],
            "kicked_at": res.get("kicked_at"),
            "kicked_ip": res.get("kicked_ip"),
        }
    user = res["user"]
    return {
        "authenticated": True,
        "username": user["username"],
        "user": user,
        "permissions": user["permissions"],
        "is_superuser": user["is_superuser"],
    }


@app.post("/api/auth/change-password")
def change_password(
    payload: ChangePasswordRequest,
    request: Request,
    response: Response,
    user: dict = Depends(require_auth_user),
):
    updated = auth_manager.change_password(
        user["username"],
        payload.old_password,
        payload.new_password,
        _client_ip(request),
    )
    new_token = auth_manager.create_token_for_user(updated)
    response.set_cookie(
        key=COOKIE_NAME,
        value=new_token,
        max_age=SESSION_TTL_SECONDS,
        httponly=True,
        secure=COOKIE_SECURE,
        samesite="lax",
    )
    return {"ok": True, "message": "密码已更新"}


@app.get("/api/permissions")
def api_permissions(_: dict = Depends(require_auth_user)):
    return get_permission_catalog()


# ---------------------- 用户与权限管理接口 ----------------------


@app.get("/api/users")
async def api_list_users(
    keyword: str = Query(default=""),
    role: str = Query(default=""),
    status: str = Query(default=""),
    _: dict = Depends(require_permission("users:view")),
):
    return await asyncio.to_thread(auth_manager.list_users, keyword, role, status)


@app.post("/api/users")
async def api_create_user(
    payload: CreateUserRequest,
    request: Request,
    actor: dict = Depends(require_permission("users:create")),
):
    return await asyncio.to_thread(
        auth_manager.create_user,
        actor,
        payload.username,
        payload.password,
        payload.display_name,
        payload.role,
        payload.is_superuser,
        payload.permissions,
        payload.is_active,
        payload.notes,
        _client_ip(request),
    )


@app.put("/api/users/{user_id}")
async def api_update_user(
    user_id: int,
    payload: UpdateUserRequest,
    request: Request,
    actor: dict = Depends(require_permission("users:edit")),
):
    return await asyncio.to_thread(
        auth_manager.update_user,
        actor,
        user_id,
        payload.display_name,
        payload.role,
        payload.is_superuser,
        payload.permissions,
        payload.is_active,
        payload.notes,
        _client_ip(request),
    )


@app.put("/api/users/{user_id}/permissions")
async def api_update_user_permissions(
    user_id: int,
    payload: UpdateUserPermissionsRequest,
    request: Request,
    actor: dict = Depends(require_permission("users:edit")),
):
    return await asyncio.to_thread(
        auth_manager.update_user,
        actor,
        user_id,
        None,
        payload.role,
        payload.is_superuser,
        payload.permissions,
        None,
        None,
        _client_ip(request),
    )


@app.post("/api/users/{user_id}/reset-password")
async def api_reset_user_password(
    user_id: int,
    payload: ResetUserPasswordRequest,
    request: Request,
    actor: dict = Depends(require_permission("users:edit")),
):
    updated = await asyncio.to_thread(
        auth_manager.reset_user_password,
        actor,
        user_id,
        payload.new_password,
        _client_ip(request),
    )
    return {"ok": True, "user": updated, "message": f"已重置用户 {updated['username']} 的登录密码"}


@app.delete("/api/users/{user_id}")
async def api_delete_user(
    user_id: int,
    request: Request,
    actor: dict = Depends(require_permission("users:delete")),
):
    return await asyncio.to_thread(auth_manager.delete_user, actor, user_id, _client_ip(request))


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
async def api_overview(_: dict = Depends(require_permission("overview:view"))):
    # 缓存已就绪时直接走纯内存快照（<1ms），避免每次刷新阻塞等待数据库与 K8s API 查询
    if market_service.get_snapshots()["pairs"]:
        return await asyncio.to_thread(_build_fast_overview_payload)
    return await _build_overview_payload()


@app.post("/api/market/refresh")
async def api_market_refresh(_: dict = Depends(require_permission("market:refresh"))):
    await market_service.refresh_once()
    return {"ok": True, "updated_at": market_service.get_snapshots()["updated_at"]}


@app.get("/api/charts/{symbol}")
async def api_chart(symbol: str, _: dict = Depends(require_permission("charts:view"))):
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
    portfolio = await asyncio.to_thread(get_fast_portfolio_snapshot, market["by_pair"])
    active_pos = next((p for p in portfolio["open_positions"] if p["pair"] == pair), None)
    return {
        **chart,
        "snapshot": market["by_pair"].get(pair),
        "position": active_pos,
    }


@app.get("/api/orderbooks/health")
async def api_orderbooks_health(user: dict = Depends(require_auth_user)):
    if not (user_has_permission(user, "overview:view") or user_has_permission(user, "charts:view")):
        raise HTTPException(status_code=403, detail="缺少盘口查看权限")
    return await fetch_orderbook_health()


@app.get("/api/orderbook/{symbol}")
async def api_orderbook(
    symbol: str,
    depth: int = Query(default=20, ge=1, le=50),
    user: dict = Depends(require_auth_user),
):
    if not (user_has_permission(user, "overview:view") or user_has_permission(user, "charts:view")):
        raise HTTPException(status_code=403, detail="缺少盘口查看权限")
    try:
        return await fetch_orderbook_snapshot(symbol, depth=depth)
    except OrderBookEngineError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc


@app.get("/api/orderbook/{symbol}/slippage")
async def api_orderbook_slippage(
    symbol: str,
    side: Literal["buy", "sell"] = Query(default="buy"),
    notional: float = Query(default=5000.0, ge=10.0, le=50_000_000.0),
    user: dict = Depends(require_auth_user),
):
    if not (user_has_permission(user, "overview:view") or user_has_permission(user, "charts:view")):
        raise HTTPException(status_code=403, detail="缺少盘口查看权限")
    try:
        return await fetch_slippage_estimate(symbol, side=side, notional=notional)
    except OrderBookEngineError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc


@app.get("/api/backtests")
async def api_backtests(_: dict = Depends(require_permission("backtest:view"))):
    reports = await asyncio.to_thread(get_backtest_reports)
    snapshot = await asyncio.to_thread(get_fast_portfolio_snapshot, {})
    return {
        **reports,
        "closed_trades": snapshot.get("closed_trades", []),
    }


@app.get("/api/backtests/runs")
async def api_list_backtest_runs(
    strategy: str = Query(default=""),
    status: str = Query(default=""),
    keyword: str = Query(default=""),
    limit: int = Query(default=100, ge=1, le=200),
    _: dict = Depends(require_permission("backtest:view")),
):
    return await asyncio.to_thread(list_backtest_runs, strategy, status, keyword, limit)


@app.get("/api/backtests/runs/{run_id}")
async def api_get_backtest_run(run_id: int, _: dict = Depends(require_permission("backtest:view"))):
    detail = await asyncio.to_thread(get_backtest_run_detail, run_id)
    if detail is None:
        raise HTTPException(status_code=404, detail=f"未找到回测记录 #{run_id}")
    return detail


@app.post("/api/backtests/runs")
async def api_create_backtest_run(
    payload: BacktestRunCreateRequest,
    request: Request,
    user: dict = Depends(require_permission("backtest:run")),
):
    username = user["username"]
    try:
        run = await asyncio.to_thread(start_backtest_run, payload, username)
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    auth_manager.record_audit(
        username,
        "start_backtest_run",
        f"id={run['id']} name={payload.name} range={payload.start_date}-{payload.end_date} E={payload.channel_entry_period}/X={payload.channel_exit_period}",
        _client_ip(request),
    )
    return run


@app.delete("/api/backtests/runs/{run_id}")
async def api_delete_backtest_run(
    run_id: int,
    request: Request,
    user: dict = Depends(require_permission("backtest:delete")),
):
    try:
        res = await asyncio.to_thread(delete_backtest_run, run_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    auth_manager.record_audit(user["username"], "delete_backtest_run", f"id={run_id}", _client_ip(request))
    return res


@app.get("/api/logs")
async def api_logs(
    source: Literal["bot", "monitor"] = Query(default="bot"),
    limit: int = Query(default=200, ge=20, le=1000),
    hide_heartbeat: bool = Query(default=True),
    level: Literal["ALL", "TRADE", "WARNING", "ERROR"] = Query(default="ALL"),
    keyword: str = Query(default=""),
    _: dict = Depends(require_permission("logs:view")),
):
    return await asyncio.to_thread(read_logs, source, limit, hide_heartbeat, level, keyword)


@app.get("/api/config")
async def api_get_config(user: dict = Depends(require_permission("settings:view"))):
    can_view_audits = user_has_permission(user, "audit:view")
    services = await asyncio.to_thread(get_services_status)
    return {
        "p5": read_p5_config(),
        "smtp": read_smtp_info(),
        "services": services,
        "audits": auth_manager.recent_audits(30) if can_view_audits else [],
        "can_view_audits": can_view_audits,
    }


@app.put("/api/config/p5")
async def api_update_config(
    payload: TurtleP5ParamsUpdate,
    request: Request,
    user: dict = Depends(require_permission("config:edit")),
):
    updated = update_p5_params(payload)
    auth_manager.record_audit(
        user["username"],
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
    user: dict = Depends(require_permission("service:control")),
):
    opts = body or ServiceActionRequest()
    if action == "start":
        result = await asyncio.to_thread(start_service, target, opts.routine_minutes, opts.check_seconds)
    elif action == "stop":
        result = await asyncio.to_thread(stop_service, target)
    else:
        result = await asyncio.to_thread(restart_service, target, opts.routine_minutes, opts.check_seconds)
    auth_manager.record_audit(user["username"], f"service_{action}", f"target={target}", _client_ip(request))
    return {"ok": True, "result": result, "services": await asyncio.to_thread(get_services_status)}


@app.post("/api/monitor/test-email")
async def api_test_email(
    request: Request,
    user: dict = Depends(require_permission("monitor:test_email")),
):
    res = await asyncio.to_thread(send_test_email)
    auth_manager.record_audit(user["username"], "send_test_email", f"ok={res['ok']}", _client_ip(request))
    if not res["ok"]:
        raise HTTPException(status_code=500, detail="\n".join(res["output"]) or "测试邮件发送失败")
    return res


# ---------------------- 短线波段 V3 多策略独立控制台接口 ----------------------


@app.get("/api/short-swing/overview")
async def api_short_swing_overview(
    preset: str = Query(default="v3_5x"),
    _: dict = Depends(require_permission("overview:view")),
):
    market = market_service.get_snapshots()
    try:
        return await asyncio.to_thread(get_short_swing_overview, preset, market["by_pair"])
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.get("/api/short-swing/chart/{symbol}")
async def api_short_swing_chart(
    symbol: str,
    preset: str = Query(default="v3_5x"),
    timeframe: str | None = Query(default=None),
    limit: int = Query(default=260, ge=60, le=600),
    user: dict = Depends(require_auth_user),
):
    if not (user_has_permission(user, "overview:view") or user_has_permission(user, "charts:view")):
        raise HTTPException(status_code=403, detail="缺少图表查看权限")
    market = market_service.get_snapshots()
    try:
        return await asyncio.to_thread(get_short_swing_chart, preset, symbol, timeframe, limit, market["by_pair"])
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@app.get("/api/short-swing/backtests")
async def api_short_swing_backtests(user: dict = Depends(require_auth_user)):
    if not (user_has_permission(user, "overview:view") or user_has_permission(user, "backtest:view")):
        raise HTTPException(status_code=403, detail="缺少回测查看权限")
    return await asyncio.to_thread(get_short_swing_backtests)


@app.post("/api/short-swing/backtests/runs")
async def api_create_short_swing_backtest(
    payload: ShortSwingBacktestRunRequest,
    request: Request,
    user: dict = Depends(require_permission("backtest:run")),
):
    try:
        run = await asyncio.to_thread(start_short_swing_backtest_run, payload, user["username"])
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    auth_manager.record_audit(
        user["username"],
        "start_short_swing_backtest",
        f"id={run['id']} preset={payload.base_preset} tf={payload.timeframe} range={payload.start_date}-{payload.end_date} lev={payload.research_leverage}x pyr={payload.pyramid_max_adds}",
        _client_ip(request),
    )
    return run


@app.delete("/api/short-swing/backtests/runs/{run_id}")
async def api_delete_short_swing_backtest(
    run_id: str,
    request: Request,
    user: dict = Depends(require_permission("backtest:delete")),
):
    try:
        res = await asyncio.to_thread(delete_short_swing_backtest_run, run_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    auth_manager.record_audit(user["username"], "delete_short_swing_backtest", f"id={run_id}", _client_ip(request))
    return res


@app.get("/api/short-swing/config/{preset}")
async def api_get_short_swing_config(
    preset: str,
    user: dict = Depends(require_auth_user),
):
    if not (user_has_permission(user, "overview:view") or user_has_permission(user, "settings:view")):
        raise HTTPException(status_code=403, detail="缺少配置查看权限")
    try:
        return await asyncio.to_thread(read_short_swing_config, preset)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.put("/api/short-swing/config/{preset}")
async def api_update_short_swing_config(
    preset: str,
    payload: ShortSwingParamsUpdate,
    request: Request,
    user: dict = Depends(require_permission("config:edit")),
):
    try:
        updated = await asyncio.to_thread(update_short_swing_params, preset, payload, user["username"])
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    auth_manager.record_audit(
        user["username"],
        "update_short_swing_config",
        f"preset={preset} tf={payload.timeframe} lev={payload.research_leverage}x risk={payload.risk_fraction} vr={payload.min_vol_ratio} pyr={payload.pyramid_max_adds}@{payload.pyramid_arm_atr}",
        _client_ip(request),
    )
    return {"ok": True, "config": updated, "note": "短线波段参数已保存（dry_run 安全锁已强制开启），重启该档模拟引擎后生效。"}


@app.post("/api/short-swing/services/{preset}/{action}")
async def api_control_short_swing_service(
    preset: str,
    action: Literal["start", "stop", "restart"],
    request: Request,
    user: dict = Depends(require_permission("service:control")),
):
    try:
        res = await asyncio.to_thread(control_short_swing_service, preset, action)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    auth_manager.record_audit(
        user["username"],
        f"short_swing_service_{action}",
        f"preset={preset}",
        _client_ip(request),
    )
    return {"ok": True, **res}


@app.get("/api/short-swing/logs/{preset}")
async def api_short_swing_logs(
    preset: str,
    limit: int = Query(default=200, ge=20, le=1000),
    hide_heartbeat: bool = Query(default=True),
    level: Literal["ALL", "TRADE", "WARNING", "ERROR"] = Query(default="ALL"),
    keyword: str = Query(default=""),
    user: dict = Depends(require_auth_user),
):
    if not (user_has_permission(user, "overview:view") or user_has_permission(user, "logs:view")):
        raise HTTPException(status_code=403, detail="缺少日志查看权限")
    try:
        return await asyncio.to_thread(read_short_swing_logs, preset, limit, hide_heartbeat, level, keyword)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


# ---------------------- WebSocket 毫秒级实时推送 ----------------------


def _build_fast_overview_payload() -> dict:
    """纯内存组装完整概览（<0.1ms，无数据库读盘与进程枚举阻塞）。"""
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


@app.websocket("/ws/session")
async def ws_session(websocket: WebSocket):
    """轻量单点登录会话保活通道（适用于未连接 /ws/live 的受限权限用户，实时接收互踢通知）。"""
    token = websocket.cookies.get(COOKIE_NAME)
    auth_res = await asyncio.to_thread(auth_manager.verify_token_status, token)
    if not auth_res["valid"] or not auth_res["user"]:
        close_code = WS_CLOSE_SESSION_KICKED if auth_res["code"] == "session_kicked" else WS_CLOSE_UNAUTHENTICATED
        await websocket.close(code=close_code)
        return
    user = auth_res["user"]
    session_id = str(auth_res.get("session_id") or "")
    await websocket.accept()
    hub_entry = session_hub.register(int(user["id"]), session_id, websocket)
    try:
        while True:
            try:
                await asyncio.wait_for(websocket.receive_text(), timeout=10.0)
            except asyncio.TimeoutError:
                check = await asyncio.to_thread(auth_manager.verify_token_status, token)
                if not check["valid"]:
                    close_code = (
                        WS_CLOSE_SESSION_KICKED if check["code"] == "session_kicked" else WS_CLOSE_UNAUTHENTICATED
                    )
                    try:
                        await websocket.send_json({
                            "type": "session_kicked",
                            "code": check["code"],
                            "detail": check["detail"],
                            "kicked_at": check.get("kicked_at"),
                            "kicked_ip": check.get("kicked_ip"),
                        })
                    except Exception:
                        pass
                    try:
                        await websocket.close(code=close_code)
                    except Exception:
                        pass
                    return
    except WebSocketDisconnect:
        return
    except Exception:
        return
    finally:
        session_hub.unregister(int(user["id"]), hub_entry)


@app.websocket("/ws/live")
async def ws_live(websocket: WebSocket):
    token = websocket.cookies.get(COOKIE_NAME)
    auth_res = await asyncio.to_thread(auth_manager.verify_token_status, token)
    if not auth_res["valid"] or not auth_res["user"]:
        close_code = WS_CLOSE_SESSION_KICKED if auth_res["code"] == "session_kicked" else WS_CLOSE_UNAUTHENTICATED
        await websocket.close(code=close_code)
        return
    user = auth_res["user"]
    session_id = str(auth_res.get("session_id") or "")
    if not user_has_permission(user, "overview:view"):
        await websocket.close(code=WS_CLOSE_FORBIDDEN)
        return
    await websocket.accept()
    hub_entry = session_hub.register(int(user["id"]), session_id, websocket)

    # mode="sync": 浏览器已高速直连 Gate 60fps，仅每 3 秒下发轻量状态同步
    # mode="full": 浏览器未开 VPN / 直连 Gate 较慢或断流时的东京极速中继流（30fps / 33ms）
    mode_state = {"mode": "sync" if websocket.query_params.get("mode") == "sync" else "full"}
    mode_event = asyncio.Event()

    async def _recv_control() -> None:
        try:
            while True:
                raw = await websocket.receive_text()
                try:
                    cmd = json.loads(raw)
                except Exception:
                    continue
                if isinstance(cmd, dict) and cmd.get("type") == "mode" and cmd.get("mode") in ("sync", "full"):
                    if mode_state["mode"] != cmd["mode"]:
                        mode_state["mode"] = cmd["mode"]
                        mode_event.set()
        except Exception:
            return
        finally:
            mode_event.set()

    recv_task = asyncio.create_task(_recv_control())
    last_seq = -1
    last_full_sync = 0.0
    last_tick_push = 0.0
    last_auth_check = 0.0
    min_tick_interval = 0.033  # 东京极速中继流 ~30fps（33ms），无 VPN 访问 ilxb.cn 同样丝滑实时
    try:
        # 建连瞬间立即下发完整快照（缓存已热时 <1ms）
        payload = (
            await asyncio.to_thread(_build_fast_overview_payload)
            if market_service.get_snapshots()["pairs"]
            else await _build_overview_payload()
        )
        await websocket.send_json({
            "type": "overview",
            "data": payload,
            "latest_candles": market_service.get_latest_candles(),
        })
        last_full_sync = asyncio.get_running_loop().time()
        last_tick_push = last_full_sync
        last_auth_check = last_full_sync
        last_seq = market_service._tick_seq

        while not recv_task.done():
            now_check = asyncio.get_running_loop().time()
            if now_check - last_auth_check >= 10.0:
                last_auth_check = now_check
                check = await asyncio.to_thread(auth_manager.verify_token_status, token)
                if not check["valid"]:
                    close_code = (
                        WS_CLOSE_SESSION_KICKED if check["code"] == "session_kicked" else WS_CLOSE_UNAUTHENTICATED
                    )
                    try:
                        await websocket.send_json({
                            "type": "session_kicked",
                            "code": check["code"],
                            "detail": check["detail"],
                            "kicked_at": check.get("kicked_at"),
                            "kicked_ip": check.get("kicked_ip"),
                        })
                    except Exception:
                        pass
                    try:
                        await websocket.close(code=close_code)
                    except Exception:
                        pass
                    return

            if mode_state["mode"] == "sync":
                mode_event.clear()
                try:
                    await asyncio.wait_for(mode_event.wait(), timeout=0.5)
                except asyncio.TimeoutError:
                    pass
                if recv_task.done():
                    break
                if mode_state["mode"] != "sync":
                    continue
                now = asyncio.get_running_loop().time()
                if now - last_full_sync >= 3.0:
                    payload = await asyncio.to_thread(_build_fast_overview_payload)
                    await websocket.send_json({
                        "type": "overview",
                        "data": payload,
                        "latest_candles": market_service.get_latest_candles(),
                    })
                    last_full_sync = now
                    last_tick_push = now
                    last_seq = market_service._tick_seq
                continue

            new_seq = await market_service.wait_for_tick(last_seq, timeout=0.5)
            if recv_task.done():
                break
            now = asyncio.get_running_loop().time()

            # 每 3 秒同步一次后台已缓存的持仓/进程心跳（纯内存 <0.1ms，绝不阻塞价格流）
            if now - last_full_sync >= 3.0:
                payload = await asyncio.to_thread(_build_fast_overview_payload)
                await websocket.send_json({
                    "type": "overview",
                    "data": payload,
                    "latest_candles": market_service.get_latest_candles(),
                })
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
                            "updated_ms": market.get("updated_ms"),
                            "age_seconds": market["age_seconds"],
                            "error": market["error"],
                            "stream": market.get("stream"),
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
    finally:
        session_hub.unregister(int(user["id"]), hub_entry)
        recv_task.cancel()


@app.websocket("/ws/orderbook/{symbol}")
async def ws_orderbook_proxy(websocket: WebSocket, symbol: str):
    """鉴权后将独立 Rust p5-orderbook 引擎的多档实时盘口流透传给前端控制台。"""
    import websockets

    token = websocket.cookies.get(COOKIE_NAME)
    auth_res = await asyncio.to_thread(auth_manager.verify_token_status, token)
    if not auth_res["valid"] or not auth_res["user"]:
        close_code = WS_CLOSE_SESSION_KICKED if auth_res["code"] == "session_kicked" else WS_CLOSE_UNAUTHENTICATED
        await websocket.close(code=close_code)
        return
    user = auth_res["user"]
    session_id = str(auth_res.get("session_id") or "")
    if not (user_has_permission(user, "overview:view") or user_has_permission(user, "charts:view")):
        await websocket.close(code=WS_CLOSE_FORBIDDEN)
        return
    await websocket.accept()
    hub_entry = session_hub.register(int(user["id"]), session_id, websocket)

    try:
        depth = int(websocket.query_params.get("depth", "20"))
    except ValueError:
        depth = 20
    try:
        interval_ms = int(websocket.query_params.get("interval_ms", "80"))
    except ValueError:
        interval_ms = 80

    upstream_url = build_upstream_ws_url(symbol, depth=depth, interval_ms=interval_ms)

    async def _drain_client() -> None:
        try:
            while True:
                await websocket.receive_text()
        except Exception:
            return

    drain_task = asyncio.create_task(_drain_client())
    try:
        async with websockets.connect(
            upstream_url,
            open_timeout=5,
            ping_interval=15,
            ping_timeout=10,
            max_queue=32,
            proxy=None,
        ) as upstream:
            async for raw in upstream:
                if isinstance(raw, bytes):
                    await websocket.send_bytes(raw)
                else:
                    await websocket.send_text(raw)
    except WebSocketDisconnect:
        return
    except Exception as exc:
        try:
            await websocket.send_json({
                "error": True,
                "detail": f"Rust 订单簿流连接中断: {exc}",
            })
        except Exception:
            pass
    finally:
        session_hub.unregister(int(user["id"]), hub_entry)
        drain_task.cancel()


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
