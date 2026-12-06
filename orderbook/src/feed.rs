//! Gate.io 永续合约 `futures.obu` 50 档超低延迟增量订单簿长连订阅器：
//! - 单连接多路复用所有配置合约，启用 `TCP_NODELAY`；
//! - 应用层 `futures.ping` 15 秒心跳并实测东京→Gate 真实 RTT；
//! - 任何单合约发生序列号断层或盘口倒挂时，仅针对该合约毫秒级 `unsubscribe + subscribe` 自愈，不影响其它合约。

use crate::book::{
    default_quanto_multiplier, normalize_contract_name, now_epoch_ms, DeltaOutcome, OrderBook,
};
use futures_util::{SinkExt, StreamExt};
use serde::Deserialize;
use std::collections::HashMap;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, RwLock};
use std::time::{Duration, Instant};
use tokio::sync::broadcast;
use tokio_tungstenite::connect_async_with_config;
use tokio_tungstenite::tungstenite::Message;

pub const GATE_FUTURES_WS_URL: &str = "wss://fx-ws.gateio.ws/v4/ws/usdt";

pub struct EngineState {
    pub contracts: Vec<String>,
    pub levels: usize,
    pub stale_threshold_ms: u64,
    pub started_at_ms: u64,
    pub ws_connected: AtomicBool,
    pub ws_rtt_ms: RwLock<Option<f64>>,
    pub books: HashMap<String, RwLock<OrderBook>>,
    pub update_tx: broadcast::Sender<String>,
}

impl EngineState {
    pub fn new(
        contracts: Vec<String>,
        levels: usize,
        stale_threshold_ms: u64,
        multipliers: &HashMap<String, f64>,
    ) -> Arc<Self> {
        let mut books = HashMap::with_capacity(contracts.len());
        for c in &contracts {
            let mult = multipliers
                .get(c)
                .copied()
                .unwrap_or_else(|| default_quanto_multiplier(c));
            books.insert(
                c.clone(),
                RwLock::new(OrderBook::new(c.clone(), levels, mult)),
            );
        }
        let (update_tx, _) = broadcast::channel(1024);
        Arc::new(Self {
            contracts,
            levels,
            stale_threshold_ms,
            started_at_ms: now_epoch_ms(),
            ws_connected: AtomicBool::new(false),
            ws_rtt_ms: RwLock::new(None),
            books,
            update_tx,
        })
    }

    pub fn current_ws_rtt_ms(&self) -> Option<f64> {
        self.ws_rtt_ms.read().ok().and_then(|g| *g)
    }
}

/// 加载 Gate 永续合约乘数表（内置主流合约 + 支持 ORDERBOOK_QUANTO_MAP="BTC_USDT=0.0001,ETH_USDT=0.01" 动态覆盖）。
pub fn load_quanto_multipliers() -> HashMap<String, f64> {
    let mut map: HashMap<String, f64> = [
        ("BTC_USDT", 0.0001),
        ("ETH_USDT", 0.01),
        ("SOL_USDT", 1.0),
        ("BNB_USDT", 0.001),
        ("XRP_USDT", 10.0),
        ("DOGE_USDT", 10.0),
        ("ADA_USDT", 10.0),
        ("AVAX_USDT", 1.0),
        ("LINK_USDT", 1.0),
        ("DOT_USDT", 1.0),
        ("SUI_USDT", 1.0),
        ("LTC_USDT", 0.1),
        ("BCH_USDT", 0.01),
        ("TRX_USDT", 100.0),
        ("TON_USDT", 1.0),
        ("ARB_USDT", 10.0),
        ("OP_USDT", 1.0),
        ("APT_USDT", 1.0),
        ("NEAR_USDT", 1.0),
    ]
    .into_iter()
    .map(|(k, v)| (k.to_string(), v))
    .collect();

    if let Ok(raw) = std::env::var("ORDERBOOK_QUANTO_MAP") {
        for entry in raw.split(',') {
            if let Some((k, v)) = entry.split_once('=') {
                if let Ok(m) = v.trim().parse::<f64>() {
                    if m > 0.0 {
                        map.insert(normalize_contract_name(k), m);
                    }
                }
            }
        }
    }
    map
}

#[derive(Debug, Deserialize)]
struct GateWsEnvelope {
    channel: Option<String>,
    event: Option<String>,
    time_ms: Option<u64>,
    result: Option<serde_json::Value>,
}

#[derive(Debug, Deserialize)]
struct GateObuResult {
    t: Option<u64>,
    #[serde(default)]
    full: bool,
    s: String,
    #[serde(rename = "U")]
    first_u: Option<u64>,
    u: u64,
    #[serde(default)]
    b: Vec<(String, String)>,
    #[serde(default)]
    a: Vec<(String, String)>,
}

fn stream_name(contract: &str, levels: usize) -> String {
    format!("ob.{}.{}", contract, levels)
}

fn contract_from_stream(stream: &str) -> Option<String> {
    // 格式: ob.BTC_USDT.50
    let mut parts = stream.split('.');
    if parts.next()? != "ob" {
        return None;
    }
    let contract = parts.next()?;
    Some(normalize_contract_name(contract))
}

fn build_sub_msg(event: &str, streams: &[String]) -> String {
    serde_json::json!({
        "time": now_epoch_ms() / 1000,
        "channel": "futures.obu",
        "event": event,
        "payload": streams,
    })
    .to_string()
}

pub async fn run_gate_obu_feed(state: Arc<EngineState>) {
    let mut backoff_ms: u64 = 200;
    loop {
        match connect_and_stream(Arc::clone(&state)).await {
            Ok(()) => {
                eprintln!("[p5-orderbook] Gate WS closed cleanly, reconnecting...");
                backoff_ms = 200;
            }
            Err(err) => {
                eprintln!(
                    "[p5-orderbook] Gate WS error: {} — reconnecting in {}ms",
                    err, backoff_ms
                );
            }
        }
        state.ws_connected.store(false, Ordering::Relaxed);
        for lock in state.books.values() {
            if let Ok(mut book) = lock.write() {
                book.mark_disconnected("ws_reconnecting");
            }
        }
        tokio::time::sleep(Duration::from_millis(backoff_ms)).await;
        backoff_ms = (backoff_ms * 2).min(5_000);
    }
}

async fn connect_and_stream(state: Arc<EngineState>) -> Result<(), String> {
    // disable_nagle = true 开启 TCP_NODELAY，彻底关闭 Nagle 缓冲延迟
    let (ws_stream, _) = tokio::time::timeout(
        Duration::from_secs(10),
        connect_async_with_config(GATE_FUTURES_WS_URL, None, true),
    )
    .await
    .map_err(|_| "ws_connect_timeout".to_string())?
    .map_err(|e| format!("ws_connect_failed: {}", e))?;

    let (mut write, mut read) = ws_stream.split();
    state.ws_connected.store(true, Ordering::Relaxed);

    let streams: Vec<String> = state
        .contracts
        .iter()
        .map(|c| stream_name(c, state.levels))
        .collect();
    eprintln!(
        "[p5-orderbook] Connected to {} (TCP_NODELAY=1), subscribing {:?}",
        GATE_FUTURES_WS_URL, streams
    );

    // Gate.io futures.obu 支持逐个或批量订阅，这里按合约分别发送 subscribe 确保首帧全量快照互不阻塞
    for st in &streams {
        let msg = build_sub_msg("subscribe", std::slice::from_ref(st));
        write
            .send(Message::Text(msg))
            .await
            .map_err(|e| format!("subscribe_send_failed: {}", e))?;
    }

    let mut ping_ticker = tokio::time::interval(Duration::from_secs(15));
    let mut ping_sent: Option<Instant> = None;
    let mut last_rx_instant = Instant::now();
    let mut last_resync_at: HashMap<String, Instant> = HashMap::new();

    loop {
        tokio::select! {
            _ = ping_ticker.tick() => {
                if last_rx_instant.elapsed() > Duration::from_secs(28) {
                    return Err("ws_idle_timeout_28s".to_string());
                }
                ping_sent = Some(Instant::now());
                let ping_payload = serde_json::json!({
                    "time": now_epoch_ms() / 1000,
                    "channel": "futures.ping",
                }).to_string();
                write
                    .send(Message::Text(ping_payload))
                    .await
                    .map_err(|e| format!("ping_send_failed: {}", e))?;
            }
            next = read.next() => {
                let frame = match next {
                    Some(Ok(m)) => m,
                    Some(Err(e)) => return Err(format!("ws_read_error: {}", e)),
                    None => return Ok(()),
                };
                last_rx_instant = Instant::now();
                match frame {
                    Message::Text(text) => {
                        if let Some(resync_contract) = handle_text_frame(&state, &text, &mut ping_sent) {
                            let allow_resync = last_resync_at
                                .get(&resync_contract)
                                .map(|t| t.elapsed() >= Duration::from_millis(800))
                                .unwrap_or(true);
                            if allow_resync {
                                last_resync_at.insert(resync_contract.clone(), Instant::now());
                                let st = stream_name(&resync_contract, state.levels);
                                eprintln!("[p5-orderbook] Auto-resyncing {} via unsubscribe+subscribe", st);
                                let unsub = build_sub_msg("unsubscribe", std::slice::from_ref(&st));
                                let sub = build_sub_msg("subscribe", std::slice::from_ref(&st));
                                write.send(Message::Text(unsub)).await.map_err(|e| format!("resync_unsub_err: {}", e))?;
                                write.send(Message::Text(sub)).await.map_err(|e| format!("resync_sub_err: {}", e))?;
                            }
                        }
                    }
                    Message::Ping(payload) => {
                        let _ = write.send(Message::Pong(payload)).await;
                    }
                    Message::Close(_) => return Ok(()),
                    _ => {}
                }
            }
        }
    }
}

/// 解析单帧 JSON 并更新本地订单簿，返回需要触发自愈重订阅的合约名（如有）。
fn handle_text_frame(
    state: &EngineState,
    text: &str,
    ping_sent: &mut Option<Instant>,
) -> Option<String> {
    let t_start = Instant::now();
    let rx_ms = now_epoch_ms();
    let env: GateWsEnvelope = serde_json::from_str(text).ok()?;
    let channel = env.channel.as_deref()?;

    if channel == "futures.pong" {
        if let Some(sent) = ping_sent.take() {
            let rtt_ms = sent.elapsed().as_secs_f64() * 1000.0;
            if let Ok(mut guard) = state.ws_rtt_ms.write() {
                *guard = Some(rtt_ms);
            }
        }
        return None;
    }

    if channel != "futures.obu" || env.event.as_deref() != Some("update") {
        return None;
    }

    let result_val = env.result?;
    let obu: GateObuResult = serde_json::from_value(result_val).ok()?;
    let contract = contract_from_stream(&obu.s)?;
    let book_lock = state.books.get(&contract)?;
    let exchange_ts_ms = obu.t.or(env.time_ms).unwrap_or(0);

    let outcome = {
        let mut book = book_lock.write().ok()?;
        let out = if obu.full {
            book.apply_snapshot(obu.u, exchange_ts_ms, rx_ms, 0, &obu.b, &obu.a)
        } else {
            let first_u = obu.first_u.unwrap_or(obu.u);
            book.apply_delta(first_u, obu.u, exchange_ts_ms, rx_ms, 0, &obu.b, &obu.a)
        };
        if out == DeltaOutcome::Applied {
            book.update_last_apply_us(t_start.elapsed().as_micros() as u64);
        }
        out
    };

    match outcome {
        DeltaOutcome::Applied => {
            let _ = state.update_tx.send(contract);
            None
        }
        DeltaOutcome::IgnoredStale => None,
        DeltaOutcome::NeedsResync(reason) => {
            eprintln!(
                "[p5-orderbook] {} needs resync ({}), triggering snapshot reload",
                contract, reason
            );
            Some(contract)
        }
    }
}
