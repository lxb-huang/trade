//! 超低延迟 HTTP + WebSocket 订单簿接口层（Axum + Hyper 1.x，内存 RwLock 读取 < 0.1ms）。

use crate::book::{normalize_contract_name, now_epoch_ms, ContractHealthSummary};
use crate::feed::EngineState;
use axum::extract::ws::{Message, WebSocket, WebSocketUpgrade};
use axum::extract::{Path, Query, State};
use axum::http::{HeaderValue, StatusCode};
use axum::response::{IntoResponse, Response};
use axum::routing::get;
use axum::{Json, Router};
use serde::{Deserialize, Serialize};
use std::sync::atomic::Ordering;
use std::sync::Arc;
use std::time::{Duration, Instant};

#[derive(Debug, Deserialize)]
pub struct DepthQuery {
    pub depth: Option<usize>,
}

#[derive(Debug, Deserialize)]
pub struct SlippageQuery {
    pub side: Option<String>,
    pub notional: Option<f64>,
}

#[derive(Debug, Deserialize)]
pub struct WsOrderBookQuery {
    pub depth: Option<usize>,
    pub interval_ms: Option<u64>,
}

#[derive(Debug, Serialize)]
struct EngineHealthPayload {
    ok: bool,
    engine: &'static str,
    ws_connected: bool,
    ws_rtt_ms: Option<f64>,
    levels_configured: usize,
    stale_threshold_ms: u64,
    uptime_sec: u64,
    all_healthy: bool,
    contracts: Vec<ContractHealthSummary>,
}

pub fn build_router(state: Arc<EngineState>) -> Router {
    Router::new()
        .route("/health", get(api_health))
        .route("/v1/orderbooks", get(api_list_orderbooks))
        .route("/v1/orderbook/:contract", get(api_get_orderbook))
        .route("/v1/slippage/:contract", get(api_get_slippage))
        .route("/ws/orderbook/:contract", get(ws_orderbook))
        .with_state(state)
}

fn collect_summaries(state: &EngineState) -> Vec<ContractHealthSummary> {
    let ws_up = state.ws_connected.load(Ordering::Relaxed);
    let mut out = Vec::with_capacity(state.contracts.len());
    for contract in &state.contracts {
        if let Some(lock) = state.books.get(contract) {
            if let Ok(book) = lock.read() {
                out.push(book.health_summary(ws_up, state.stale_threshold_ms));
            }
        }
    }
    out
}

async fn api_health(State(state): State<Arc<EngineState>>) -> impl IntoResponse {
    let ws_up = state.ws_connected.load(Ordering::Relaxed);
    let summaries = collect_summaries(&state);
    let all_healthy = !summaries.is_empty() && summaries.iter().all(|s| s.healthy);
    let uptime_sec = now_epoch_ms().saturating_sub(state.started_at_ms) / 1000;
    let payload = EngineHealthPayload {
        ok: true,
        engine: "p5-orderbook-rust",
        ws_connected: ws_up,
        ws_rtt_ms: state
            .current_ws_rtt_ms()
            .map(|v| (v * 100.0).round() / 100.0),
        levels_configured: state.levels,
        stale_threshold_ms: state.stale_threshold_ms,
        uptime_sec,
        all_healthy,
        contracts: summaries,
    };
    (StatusCode::OK, Json(payload))
}

async fn api_list_orderbooks(State(state): State<Arc<EngineState>>) -> impl IntoResponse {
    let ws_up = state.ws_connected.load(Ordering::Relaxed);
    let summaries = collect_summaries(&state);
    Json(serde_json::json!({
        "engine": "p5-orderbook-rust",
        "ws_connected": ws_up,
        "ws_rtt_ms": state.current_ws_rtt_ms().map(|v| (v * 100.0).round() / 100.0),
        "contracts": summaries,
    }))
}

async fn api_get_orderbook(
    State(state): State<Arc<EngineState>>,
    Path(raw_contract): Path<String>,
    Query(query): Query<DepthQuery>,
) -> Response {
    let t0 = Instant::now();
    let contract = normalize_contract_name(&raw_contract);
    let depth = query.depth.unwrap_or(20).clamp(1, state.levels.max(50));
    let Some(lock) = state.books.get(&contract) else {
        return (
            StatusCode::NOT_FOUND,
            Json(serde_json::json!({
                "detail": format!("未订阅合约: {}", contract),
                "available_contracts": state.contracts,
            })),
        )
            .into_response();
    };
    let ws_up = state.ws_connected.load(Ordering::Relaxed);
    let ws_rtt = state.current_ws_rtt_ms();
    let snap = {
        let Ok(book) = lock.read() else {
            return (
                StatusCode::INTERNAL_SERVER_ERROR,
                Json(serde_json::json!({ "detail": "orderbook_lock_poisoned" })),
            )
                .into_response();
        };
        let read_us = t0.elapsed().as_micros() as u64;
        book.snapshot(depth, ws_up, ws_rtt, state.stale_threshold_ms, read_us)
    };
    let total_us = t0.elapsed().as_micros() as u64;
    let mut resp = Json(snap).into_response();
    if let Ok(v) = HeaderValue::from_str(&total_us.to_string()) {
        resp.headers_mut().insert("X-Server-Read-Us", v);
    }
    resp.headers_mut()
        .insert("Cache-Control", HeaderValue::from_static("no-store"));
    resp
}

async fn api_get_slippage(
    State(state): State<Arc<EngineState>>,
    Path(raw_contract): Path<String>,
    Query(query): Query<SlippageQuery>,
) -> Response {
    let t0 = Instant::now();
    let contract = normalize_contract_name(&raw_contract);
    let side = query.side.as_deref().unwrap_or("buy");
    let notional = query.notional.unwrap_or(5_000.0).clamp(10.0, 50_000_000.0);
    let Some(lock) = state.books.get(&contract) else {
        return (
            StatusCode::NOT_FOUND,
            Json(serde_json::json!({
                "detail": format!("未订阅合约: {}", contract),
                "available_contracts": state.contracts,
            })),
        )
            .into_response();
    };
    let ws_up = state.ws_connected.load(Ordering::Relaxed);
    let (estimate, healthy, age_ms) = {
        let Ok(book) = lock.read() else {
            return (
                StatusCode::INTERNAL_SERVER_ERROR,
                Json(serde_json::json!({ "detail": "orderbook_lock_poisoned" })),
            )
                .into_response();
        };
        let summary = book.health_summary(ws_up, state.stale_threshold_ms);
        (
            book.simulate_sweep(side, notional),
            summary.healthy,
            summary.age_ms,
        )
    };
    let read_us = t0.elapsed().as_micros() as u64;
    Json(serde_json::json!({
        "contract": contract,
        "healthy": healthy,
        "age_ms": age_ms,
        "server_read_us": read_us,
        "estimate": estimate,
    }))
    .into_response()
}

async fn ws_orderbook(
    State(state): State<Arc<EngineState>>,
    Path(raw_contract): Path<String>,
    Query(query): Query<WsOrderBookQuery>,
    ws: WebSocketUpgrade,
) -> Response {
    let contract = normalize_contract_name(&raw_contract);
    if !state.books.contains_key(&contract) {
        return (
            StatusCode::NOT_FOUND,
            Json(serde_json::json!({ "detail": format!("未订阅合约: {}", contract) })),
        )
            .into_response();
    }
    let depth = query.depth.unwrap_or(20).clamp(1, state.levels.max(50));
    let interval_ms = query.interval_ms.unwrap_or(5).clamp(0, 2000);
    ws.on_upgrade(move |socket| handle_ws_stream(socket, state, contract, depth, interval_ms))
}

async fn handle_ws_stream(
    mut socket: WebSocket,
    state: Arc<EngineState>,
    contract: String,
    depth: usize,
    interval_ms: u64,
) {
    let mut rx = state.update_tx.subscribe();
    let min_gap = Duration::from_millis(interval_ms);
    let mut last_push = Instant::now() - min_gap;
    let mut keepalive = tokio::time::interval(Duration::from_secs(2));
    let mut dirty = false;
    let flush_sleep = tokio::time::sleep(Duration::from_secs(86_400));
    tokio::pin!(flush_sleep);

    let make_payload = |state: &EngineState| -> Option<String> {
        let t0 = Instant::now();
        let lock = state.books.get(&contract)?;
        let ws_up = state.ws_connected.load(Ordering::Relaxed);
        let ws_rtt = state.current_ws_rtt_ms();
        let book = lock.read().ok()?;
        let read_us = t0.elapsed().as_micros() as u64;
        let snap = book.snapshot(depth, ws_up, ws_rtt, state.stale_threshold_ms, read_us);
        serde_json::to_string(&snap).ok()
    };

    // 建连瞬间立刻下发首帧
    if let Some(payload) = make_payload(&state) {
        if socket.send(Message::Text(payload)).await.is_err() {
            return;
        }
        last_push = Instant::now();
    }

    loop {
        tokio::select! {
            biased;
            _ = &mut flush_sleep, if dirty => {
                dirty = false;
                if let Some(payload) = make_payload(&state) {
                    if socket.send(Message::Text(payload)).await.is_err() {
                        return;
                    }
                    last_push = Instant::now();
                }
            }
            recv = rx.recv() => {
                match recv {
                    Ok(updated_contract) if updated_contract == contract => {
                        let elapsed = last_push.elapsed();
                        if min_gap.is_zero() || elapsed >= min_gap {
                            dirty = false;
                            if let Some(payload) = make_payload(&state) {
                                if socket.send(Message::Text(payload)).await.is_err() {
                                    return;
                                }
                                last_push = Instant::now();
                            }
                        } else if !dirty {
                            dirty = true;
                            let remain = min_gap.saturating_sub(elapsed);
                            flush_sleep.as_mut().reset(tokio::time::Instant::now() + remain);
                        }
                    }
                    Ok(_) => {}
                    Err(tokio::sync::broadcast::error::RecvError::Lagged(_)) => {
                        let elapsed = last_push.elapsed();
                        if min_gap.is_zero() || elapsed >= min_gap {
                            dirty = false;
                            if let Some(payload) = make_payload(&state) {
                                if socket.send(Message::Text(payload)).await.is_err() {
                                    return;
                                }
                                last_push = Instant::now();
                            }
                        } else if !dirty {
                            dirty = true;
                            let remain = min_gap.saturating_sub(elapsed);
                            flush_sleep.as_mut().reset(tokio::time::Instant::now() + remain);
                        }
                    }
                    Err(tokio::sync::broadcast::error::RecvError::Closed) => return,
                }
            }
            _ = keepalive.tick() => {
                dirty = false;
                if let Some(payload) = make_payload(&state) {
                    if socket.send(Message::Text(payload)).await.is_err() {
                        return;
                    }
                    last_push = Instant::now();
                }
            }
            incoming = socket.recv() => {
                match incoming {
                    Some(Ok(Message::Close(_))) | None => return,
                    Some(Ok(Message::Ping(p))) => {
                        let _ = socket.send(Message::Pong(p)).await;
                    }
                    Some(Err(_)) => return,
                    _ => {}
                }
            }
        }
    }
}
