//! P5 独立 Rust 极速 L2 订单簿引擎 (`p5-orderbook`)。
//! 环境变量配置：
//!   - ORDERBOOK_CONTRACTS: 逗号分隔的永续合约列表，默认 "BTC_USDT,ETH_USDT,SOL_USDT"
//!   - ORDERBOOK_LEVELS:    档位深度（Gate futures.obu 支持 50 / 400），默认 50
//!   - ORDERBOOK_STALE_MS:  断流/过期熔断阈值（毫秒），默认 5000
//!   - ORDERBOOK_BIND:      监听地址，默认 "0.0.0.0:9100"

mod book;
mod feed;
mod server;

use book::normalize_contract_name;
use feed::{load_quanto_multipliers, run_gate_obu_feed, EngineState};
use server::build_router;
use std::env;
use std::net::SocketAddr;
use tokio::net::TcpListener;

fn parse_contracts() -> Vec<String> {
    let raw = env::var("ORDERBOOK_CONTRACTS")
        .unwrap_or_else(|_| "BTC_USDT,ETH_USDT,SOL_USDT".to_string());
    let mut out = Vec::new();
    for item in raw.split(',') {
        let trimmed = item.trim();
        if trimmed.is_empty() {
            continue;
        }
        let norm = normalize_contract_name(trimmed);
        if !out.contains(&norm) {
            out.push(norm);
        }
    }
    if out.is_empty() {
        out = vec![
            "BTC_USDT".to_string(),
            "ETH_USDT".to_string(),
            "SOL_USDT".to_string(),
        ];
    }
    out
}

#[tokio::main]
async fn main() {
    #[allow(deprecated)]
    let _ = rustls::crypto::ring::default_provider().install_default();
    let contracts = parse_contracts();
    let levels: usize = env::var("ORDERBOOK_LEVELS")
        .ok()
        .and_then(|v| v.parse().ok())
        .filter(|&n| n == 50 || n == 400)
        .unwrap_or(50);
    let stale_ms: u64 = env::var("ORDERBOOK_STALE_MS")
        .ok()
        .and_then(|v| v.parse().ok())
        .unwrap_or(5_000);
    let bind_str = env::var("ORDERBOOK_BIND").unwrap_or_else(|_| "0.0.0.0:9100".to_string());
    let addr: SocketAddr = bind_str
        .parse()
        .unwrap_or_else(|_| SocketAddr::from(([0, 0, 0, 0], 9100)));

    eprintln!(
        "[p5-orderbook] Booting Rust L2 engine: contracts={:?}, levels={}, stale_ms={}, bind={}",
        contracts, levels, stale_ms, addr
    );

    let multipliers = load_quanto_multipliers();
    eprintln!(
        "[p5-orderbook] Loaded {} Gate contract quanto_multipliers",
        multipliers.len()
    );

    let state = EngineState::new(contracts, levels, stale_ms, &multipliers);
    let feed_state = std::sync::Arc::clone(&state);
    tokio::spawn(async move {
        run_gate_obu_feed(feed_state).await;
    });

    let app = build_router(state);
    let listener = TcpListener::bind(addr)
        .await
        .expect("Failed to bind p5-orderbook TCP listener");
    eprintln!("[p5-orderbook] Listening on http://{}", addr);

    axum::serve(listener, app)
        .with_graceful_shutdown(async {
            let _ = tokio::signal::ctrl_c().await;
            eprintln!("[p5-orderbook] Shutting down gracefully...");
        })
        .await
        .expect("p5-orderbook HTTP server exited with error");
}
