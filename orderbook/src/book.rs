//! 定点数价格树 L2 增量订单簿引擎：
//! - 使用 1e8 定点整数作为 BTreeMap 价格键，彻底消除浮点精度漂移；
//! - 严格校验 Gate.io `futures.obu` 增量序列号 (`U == last_u + 1`) 与盘口防倒挂 (`best_bid < best_ask`)；
//! - 实时统计单程网络延迟 (p50/p99)、本地 Rust 增量合并耗时 (µs)、盘口失衡度 (OBI) 与扫单滑点估算。

use serde::Serialize;
use std::collections::{BTreeMap, VecDeque};
use std::time::{SystemTime, UNIX_EPOCH};

pub const PRICE_SCALE: i64 = 100_000_000;
const PRICE_SCALE_F64: f64 = 100_000_000.0;
const LATENCY_WINDOW: usize = 256;
const MAX_STORED_LEVELS: usize = 200;

pub fn now_epoch_ms() -> u64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_millis() as u64)
        .unwrap_or(0)
}

/// 将十进制价格字符串无损转换为 1e8 定点整数键，避免浮点哈希/排序误差。
pub fn parse_price_tick(s: &str) -> Option<i64> {
    let trimmed = s.trim();
    if trimmed.is_empty() || trimmed.starts_with('-') {
        return None;
    }
    if trimmed.contains('e') || trimmed.contains('E') {
        let v = trimmed.parse::<f64>().ok()?;
        if !v.is_finite() || v < 0.0 {
            return None;
        }
        return Some((v * PRICE_SCALE_F64).round() as i64);
    }
    let mut parts = trimmed.split('.');
    let int_part = parts.next()?;
    let frac_part = parts.next().unwrap_or("");
    if parts.next().is_some() {
        return None;
    }
    let whole: i64 = if int_part.is_empty() {
        0
    } else {
        int_part.parse().ok()?
    };
    let mut frac_scaled: i64 = 0;
    let mut digits = 0usize;
    for b in frac_part.bytes() {
        if !b.is_ascii_digit() {
            return None;
        }
        if digits < 8 {
            frac_scaled = frac_scaled * 10 + (b - b'0') as i64;
            digits += 1;
        }
    }
    while digits < 8 {
        frac_scaled *= 10;
        digits += 1;
    }
    whole.checked_mul(PRICE_SCALE)?.checked_add(frac_scaled)
}

#[inline]
pub fn tick_to_f64(tick: i64) -> f64 {
    (tick as f64) / PRICE_SCALE_F64
}

pub fn default_quanto_multiplier(contract: &str) -> f64 {
    match contract {
        "BTC_USDT" => 0.0001,
        "ETH_USDT" => 0.01,
        "SOL_USDT" => 1.0,
        "BNB_USDT" => 0.001,
        "XRP_USDT" => 10.0,
        "DOGE_USDT" => 10.0,
        "SUI_USDT" => 1.0,
        _ => 1.0,
    }
}

pub fn normalize_contract_name(raw: &str) -> String {
    let up = raw.trim().to_ascii_uppercase();
    if let Some(base) = up.strip_suffix("/USDT:USDT") {
        return format!("{}_USDT", base);
    }
    if let Some(base) = up.strip_suffix("/USDT") {
        return format!("{}_USDT", base);
    }
    if up.contains('_') {
        return up;
    }
    if up.ends_with("USDT") && up.len() > 4 {
        return format!("{}_USDT", &up[..up.len() - 4]);
    }
    format!("{}_USDT", up)
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum DeltaOutcome {
    Applied,
    IgnoredStale,
    NeedsResync(&'static str),
}

#[derive(Debug, Clone, Serialize)]
pub struct BookLevel {
    pub price: f64,
    pub size: f64,
    pub base_qty: f64,
    pub notional_usdt: f64,
    pub cum_base: f64,
    pub cum_usdt: f64,
    pub depth_pct: f64,
}

#[derive(Debug, Clone, Serialize)]
pub struct SlippageEstimate {
    pub side: String,
    pub target_notional_usdt: f64,
    pub filled_usdt: f64,
    pub filled_base: f64,
    pub filled_contracts: f64,
    pub vwap: f64,
    pub best_price: f64,
    pub worst_price: f64,
    pub mid_price: f64,
    pub slippage_vs_mid_bps: f64,
    pub slippage_vs_best_bps: f64,
    pub levels_consumed: usize,
    pub fully_filled: bool,
}

#[derive(Debug, Clone, Serialize)]
pub struct LatencyMetrics {
    pub last_oneway_ms: Option<f64>,
    pub p50_oneway_ms: Option<f64>,
    pub p99_oneway_ms: Option<f64>,
    pub min_oneway_ms: Option<f64>,
    pub last_apply_us: u64,
    pub p99_apply_us: u64,
    pub ws_rtt_ms: Option<f64>,
    pub server_read_us: u64,
    pub age_ms: u64,
    pub updates_total: u64,
    pub updates_per_sec: f64,
    pub gap_resyncs: u64,
    pub crossed_resyncs: u64,
}

#[derive(Debug, Clone, Serialize)]
pub struct OrderBookSnapshot {
    pub contract: String,
    pub symbol: String,
    pub pair: String,
    pub quanto_multiplier: f64,
    pub levels_configured: usize,
    pub depth_returned: usize,
    pub synced: bool,
    pub ws_connected: bool,
    pub healthy: bool,
    pub stale: bool,
    pub stale_reason: Option<String>,
    pub last_update_id: u64,
    pub exchange_ts_ms: u64,
    pub local_rx_ms: u64,
    pub best_bid: f64,
    pub best_bid_size: f64,
    pub best_ask: f64,
    pub best_ask_size: f64,
    pub mid_price: f64,
    pub spread_abs: f64,
    pub spread_bps: f64,
    pub obi_5: f64,
    pub obi_20: f64,
    pub bid_depth_usdt_20: f64,
    pub ask_depth_usdt_20: f64,
    pub bids: Vec<BookLevel>,
    pub asks: Vec<BookLevel>,
    pub slippage_presets: Vec<SlippageEstimate>,
    pub latency: LatencyMetrics,
}

#[derive(Debug, Clone, Serialize)]
pub struct ContractHealthSummary {
    pub contract: String,
    pub symbol: String,
    pub synced: bool,
    pub healthy: bool,
    pub stale: bool,
    pub best_bid: f64,
    pub best_ask: f64,
    pub spread_bps: f64,
    pub obi_5: f64,
    pub obi_20: f64,
    pub bid_levels: usize,
    pub ask_levels: usize,
    pub last_update_id: u64,
    pub age_ms: u64,
    pub p50_oneway_ms: Option<f64>,
    pub p99_oneway_ms: Option<f64>,
    pub p99_apply_us: u64,
    pub updates_total: u64,
    pub updates_per_sec: f64,
    pub gap_resyncs: u64,
    pub crossed_resyncs: u64,
}

pub struct OrderBook {
    pub contract: String,
    pub symbol: String,
    pub pair: String,
    pub quanto_multiplier: f64,
    pub levels_configured: usize,
    pub bids: BTreeMap<i64, f64>,
    pub asks: BTreeMap<i64, f64>,
    pub synced: bool,
    pub last_update_id: u64,
    pub exchange_ts_ms: u64,
    pub local_rx_ms: u64,
    pub updates_total: u64,
    pub gap_resyncs: u64,
    pub crossed_resyncs: u64,
    pub last_resync_reason: Option<String>,
    oneway_samples: VecDeque<f64>,
    apply_us_samples: VecDeque<u64>,
    recent_rx_ms: VecDeque<u64>,
}

impl OrderBook {
    pub fn new(contract: String, levels_configured: usize, quanto_multiplier: f64) -> Self {
        let symbol = contract
            .split('_')
            .next()
            .unwrap_or(&contract)
            .to_string();
        let pair = format!("{}/USDT:USDT", symbol);
        Self {
            contract,
            symbol,
            pair,
            quanto_multiplier,
            levels_configured,
            bids: BTreeMap::new(),
            asks: BTreeMap::new(),
            synced: false,
            last_update_id: 0,
            exchange_ts_ms: 0,
            local_rx_ms: 0,
            updates_total: 0,
            gap_resyncs: 0,
            crossed_resyncs: 0,
            last_resync_reason: Some("initializing".to_string()),
            oneway_samples: VecDeque::with_capacity(LATENCY_WINDOW),
            apply_us_samples: VecDeque::with_capacity(LATENCY_WINDOW),
            recent_rx_ms: VecDeque::with_capacity(512),
        }
    }

    pub fn mark_disconnected(&mut self, reason: &str) {
        self.synced = false;
        self.last_resync_reason = Some(reason.to_string());
    }

    pub fn apply_snapshot(
        &mut self,
        update_id: u64,
        exchange_ts_ms: u64,
        rx_ms: u64,
        apply_us: u64,
        bids: &[(String, String)],
        asks: &[(String, String)],
    ) -> DeltaOutcome {
        self.bids.clear();
        self.asks.clear();
        for (p_str, s_str) in bids {
            if let (Some(tick), Ok(sz)) = (parse_price_tick(p_str), s_str.parse::<f64>()) {
                if sz > 0.0 {
                    self.bids.insert(tick, sz);
                }
            }
        }
        for (p_str, s_str) in asks {
            if let (Some(tick), Ok(sz)) = (parse_price_tick(p_str), s_str.parse::<f64>()) {
                if sz > 0.0 {
                    self.asks.insert(tick, sz);
                }
            }
        }
        self.trim_levels();

        if self.is_crossed() {
            self.synced = false;
            self.crossed_resyncs += 1;
            self.last_resync_reason = Some("snapshot_crossed_book".to_string());
            return DeltaOutcome::NeedsResync("snapshot_crossed_book");
        }

        self.last_update_id = update_id;
        self.exchange_ts_ms = exchange_ts_ms;
        self.local_rx_ms = rx_ms;
        self.synced = !self.bids.is_empty() && !self.asks.is_empty();
        self.last_resync_reason = if self.synced {
            None
        } else {
            Some("empty_snapshot".to_string())
        };
        self.record_timing(exchange_ts_ms, rx_ms, apply_us);
        if self.synced {
            DeltaOutcome::Applied
        } else {
            DeltaOutcome::NeedsResync("empty_snapshot")
        }
    }

    pub fn apply_delta(
        &mut self,
        first_u: u64,
        last_u: u64,
        exchange_ts_ms: u64,
        rx_ms: u64,
        apply_us: u64,
        bids: &[(String, String)],
        asks: &[(String, String)],
    ) -> DeltaOutcome {
        if !self.synced {
            return DeltaOutcome::NeedsResync("not_synced");
        }
        if last_u <= self.last_update_id {
            return DeltaOutcome::IgnoredStale;
        }
        if first_u != self.last_update_id + 1 {
            self.synced = false;
            self.gap_resyncs += 1;
            self.last_resync_reason = Some(format!(
                "sequence_gap: expected {}, got {}-{}",
                self.last_update_id + 1,
                first_u,
                last_u
            ));
            return DeltaOutcome::NeedsResync("sequence_gap");
        }

        for (p_str, s_str) in bids {
            if let (Some(tick), Ok(sz)) = (parse_price_tick(p_str), s_str.parse::<f64>()) {
                if sz <= 0.0 {
                    self.bids.remove(&tick);
                } else {
                    self.bids.insert(tick, sz);
                }
            }
        }
        for (p_str, s_str) in asks {
            if let (Some(tick), Ok(sz)) = (parse_price_tick(p_str), s_str.parse::<f64>()) {
                if sz <= 0.0 {
                    self.asks.remove(&tick);
                } else {
                    self.asks.insert(tick, sz);
                }
            }
        }
        self.trim_levels();

        if self.is_crossed() {
            self.synced = false;
            self.crossed_resyncs += 1;
            self.last_resync_reason = Some("crossed_book".to_string());
            return DeltaOutcome::NeedsResync("crossed_book");
        }

        self.last_update_id = last_u;
        self.exchange_ts_ms = exchange_ts_ms;
        self.local_rx_ms = rx_ms;
        self.record_timing(exchange_ts_ms, rx_ms, apply_us);
        DeltaOutcome::Applied
    }

    fn trim_levels(&mut self) {
        let cap = self.levels_configured.max(MAX_STORED_LEVELS);
        while self.bids.len() > cap {
            if let Some((&lowest_bid, _)) = self.bids.iter().next() {
                self.bids.remove(&lowest_bid);
            } else {
                break;
            }
        }
        while self.asks.len() > cap {
            if let Some((&highest_ask, _)) = self.asks.iter().next_back() {
                self.asks.remove(&highest_ask);
            } else {
                break;
            }
        }
    }

    #[inline]
    fn is_crossed(&self) -> bool {
        match (self.bids.iter().next_back(), self.asks.iter().next()) {
            (Some((&best_bid, _)), Some((&best_ask, _))) => best_bid >= best_ask,
            _ => false,
        }
    }

    fn record_timing(&mut self, exchange_ts_ms: u64, rx_ms: u64, apply_us: u64) {
        self.updates_total += 1;
        if exchange_ts_ms > 0 {
            let diff = (rx_ms as i128) - (exchange_ts_ms as i128);
            // 仅记录合理范围内的单程耗时（防 NTP 极端跳变污染统计）
            if diff >= -500 && diff <= 30_000 {
                let clamped = (diff.max(0)) as f64;
                if self.oneway_samples.len() >= LATENCY_WINDOW {
                    self.oneway_samples.pop_front();
                }
                self.oneway_samples.push_back(clamped);
            }
        }
        if self.apply_us_samples.len() >= LATENCY_WINDOW {
            self.apply_us_samples.pop_front();
        }
        self.apply_us_samples.push_back(apply_us);

        self.recent_rx_ms.push_back(rx_ms);
        let cutoff = rx_ms.saturating_sub(2000);
        while let Some(&front) = self.recent_rx_ms.front() {
            if front < cutoff {
                self.recent_rx_ms.pop_front();
            } else {
                break;
            }
        }
    }

    pub fn update_last_apply_us(&mut self, apply_us: u64) {
        if let Some(last) = self.apply_us_samples.back_mut() {
            *last = apply_us;
        }
    }

    pub fn best_bid(&self) -> Option<(f64, f64)> {
        self.bids
            .iter()
            .next_back()
            .map(|(&t, &sz)| (tick_to_f64(t), sz))
    }

    pub fn best_ask(&self) -> Option<(f64, f64)> {
        self.asks
            .iter()
            .next()
            .map(|(&t, &sz)| (tick_to_f64(t), sz))
    }

    fn compute_obi(&self, levels: usize) -> f64 {
        let bid_notional: f64 = self
            .bids
            .iter()
            .rev()
            .take(levels)
            .map(|(&t, &sz)| tick_to_f64(t) * sz * self.quanto_multiplier)
            .sum();
        let ask_notional: f64 = self
            .asks
            .iter()
            .take(levels)
            .map(|(&t, &sz)| tick_to_f64(t) * sz * self.quanto_multiplier)
            .sum();
        let denom = bid_notional + ask_notional;
        if denom <= 0.0 {
            0.0
        } else {
            ((bid_notional - ask_notional) / denom * 10000.0).round() / 10000.0
        }
    }

    fn oneway_percentiles(&self) -> (Option<f64>, Option<f64>, Option<f64>, Option<f64>) {
        if self.oneway_samples.is_empty() {
            return (None, None, None, None);
        }
        let last = self.oneway_samples.back().copied();
        let mut sorted: Vec<f64> = self.oneway_samples.iter().copied().collect();
        sorted.sort_by(|a, b| a.total_cmp(b));
        let n = sorted.len();
        let min_v = Some((sorted[0] * 100.0).round() / 100.0);
        let p50 = Some((sorted[n / 2] * 100.0).round() / 100.0);
        let p99_idx = ((n as f64) * 0.99).floor() as usize;
        let p99 = Some((sorted[p99_idx.min(n - 1)] * 100.0).round() / 100.0);
        (last.map(|v| (v * 100.0).round() / 100.0), p50, p99, min_v)
    }

    fn apply_us_stats(&self) -> (u64, u64) {
        if self.apply_us_samples.is_empty() {
            return (0, 0);
        }
        let last = self.apply_us_samples.back().copied().unwrap_or(0);
        let mut sorted: Vec<u64> = self.apply_us_samples.iter().copied().collect();
        sorted.sort_unstable();
        let n = sorted.len();
        let p99_idx = ((n as f64) * 0.99).floor() as usize;
        (last, sorted[p99_idx.min(n - 1)])
    }

    fn updates_per_sec(&self, now_ms: u64) -> f64 {
        let cutoff = now_ms.saturating_sub(2000);
        let recent: Vec<u64> = self
            .recent_rx_ms
            .iter()
            .copied()
            .filter(|&ts| ts >= cutoff)
            .collect();
        if recent.len() < 2 {
            return 0.0;
        }
        let span_ms = (recent[recent.len() - 1].saturating_sub(recent[0])).max(250);
        let rate = ((recent.len() - 1) as f64) * 1000.0 / (span_ms as f64);
        (rate * 10.0).round() / 10.0
    }

    /// 实盘扫单滑点估算器：按当前 50 档真实挂单逐档吃单，返回成交均价、滑点(bps)与可成交比例。
    pub fn simulate_sweep(&self, side: &str, target_notional_usdt: f64) -> SlippageEstimate {
        let is_buy = !side.eq_ignore_ascii_case("sell");
        let side_label = if is_buy { "buy" } else { "sell" }.to_string();
        let (best_bid, _) = self.best_bid().unwrap_or((0.0, 0.0));
        let (best_ask, _) = self.best_ask().unwrap_or((0.0, 0.0));
        let mid = if best_bid > 0.0 && best_ask > 0.0 {
            (best_bid + best_ask) / 2.0
        } else {
            0.0
        };
        let best_px = if is_buy { best_ask } else { best_bid };

        let mut remaining_usdt = target_notional_usdt.max(0.0);
        let mut filled_usdt = 0.0;
        let mut filled_base = 0.0;
        let mut filled_contracts = 0.0;
        let mut worst_px = best_px;
        let mut levels_consumed = 0usize;

        let iter_levels: Vec<(i64, f64)> = if is_buy {
            self.asks.iter().map(|(&t, &s)| (t, s)).collect()
        } else {
            self.bids.iter().rev().map(|(&t, &s)| (t, s)).collect()
        };

        for (tick, contracts) in iter_levels {
            if remaining_usdt <= 1e-9 {
                break;
            }
            let px = tick_to_f64(tick);
            if px <= 0.0 || contracts <= 0.0 {
                continue;
            }
            let level_base = contracts * self.quanto_multiplier;
            let level_usdt = level_base * px;
            levels_consumed += 1;
            worst_px = px;
            if level_usdt >= remaining_usdt {
                let take_base = remaining_usdt / px;
                let take_contracts = take_base / self.quanto_multiplier.max(1e-12);
                filled_usdt += remaining_usdt;
                filled_base += take_base;
                filled_contracts += take_contracts;
                remaining_usdt = 0.0;
                break;
            } else {
                filled_usdt += level_usdt;
                filled_base += level_base;
                filled_contracts += contracts;
                remaining_usdt -= level_usdt;
            }
        }

        let vwap = if filled_base > 0.0 {
            filled_usdt / filled_base
        } else {
            0.0
        };
        let dir = if is_buy { 1.0 } else { -1.0 };
        let slip_mid = if mid > 0.0 && vwap > 0.0 {
            dir * (vwap - mid) / mid * 10_000.0
        } else {
            0.0
        };
        let slip_best = if best_px > 0.0 && vwap > 0.0 {
            dir * (vwap - best_px) / best_px * 10_000.0
        } else {
            0.0
        };

        SlippageEstimate {
            side: side_label,
            target_notional_usdt: (target_notional_usdt * 100.0).round() / 100.0,
            filled_usdt: (filled_usdt * 100.0).round() / 100.0,
            filled_base: (filled_base * 1_000_000.0).round() / 1_000_000.0,
            filled_contracts: (filled_contracts * 100.0).round() / 100.0,
            vwap: (vwap * 10_000.0).round() / 10_000.0,
            best_price: best_px,
            worst_price: worst_px,
            mid_price: (mid * 10_000.0).round() / 10_000.0,
            slippage_vs_mid_bps: (slip_mid * 100.0).round() / 100.0,
            slippage_vs_best_bps: (slip_best * 100.0).round() / 100.0,
            levels_consumed,
            fully_filled: remaining_usdt <= 1e-6 && filled_usdt > 0.0,
        }
    }

    pub fn snapshot(
        &self,
        depth: usize,
        ws_connected: bool,
        ws_rtt_ms: Option<f64>,
        stale_threshold_ms: u64,
        server_read_us: u64,
    ) -> OrderBookSnapshot {
        let now_ms = now_epoch_ms();
        let age_ms = if self.local_rx_ms > 0 {
            now_ms.saturating_sub(self.local_rx_ms)
        } else {
            u64::MAX
        };
        let depth_clamped = depth.clamp(1, self.levels_configured.max(50));

        let mut bids = Vec::with_capacity(depth_clamped);
        let mut cum_base = 0.0;
        let mut cum_usdt = 0.0;
        for (&tick, &contracts) in self.bids.iter().rev().take(depth_clamped) {
            let price = tick_to_f64(tick);
            let base_qty = contracts * self.quanto_multiplier;
            let notional_usdt = base_qty * price;
            cum_base += base_qty;
            cum_usdt += notional_usdt;
            bids.push(BookLevel {
                price,
                size: contracts,
                base_qty: (base_qty * 1_000_000.0).round() / 1_000_000.0,
                notional_usdt: (notional_usdt * 100.0).round() / 100.0,
                cum_base: (cum_base * 1_000_000.0).round() / 1_000_000.0,
                cum_usdt: (cum_usdt * 100.0).round() / 100.0,
                depth_pct: 0.0,
            });
        }
        let max_bid_cum = cum_usdt;

        let mut asks = Vec::with_capacity(depth_clamped);
        let mut ask_cum_base = 0.0;
        let mut ask_cum_usdt = 0.0;
        for (&tick, &contracts) in self.asks.iter().take(depth_clamped) {
            let price = tick_to_f64(tick);
            let base_qty = contracts * self.quanto_multiplier;
            let notional_usdt = base_qty * price;
            ask_cum_base += base_qty;
            ask_cum_usdt += notional_usdt;
            asks.push(BookLevel {
                price,
                size: contracts,
                base_qty: (base_qty * 1_000_000.0).round() / 1_000_000.0,
                notional_usdt: (notional_usdt * 100.0).round() / 100.0,
                cum_base: (ask_cum_base * 1_000_000.0).round() / 1_000_000.0,
                cum_usdt: (ask_cum_usdt * 100.0).round() / 100.0,
                depth_pct: 0.0,
            });
        }
        let max_ask_cum = ask_cum_usdt;
        let max_cum = max_bid_cum.max(max_ask_cum).max(1e-9);
        for lv in &mut bids {
            lv.depth_pct = ((lv.cum_usdt / max_cum) * 10000.0).round() / 100.0;
        }
        for lv in &mut asks {
            lv.depth_pct = ((lv.cum_usdt / max_cum) * 10000.0).round() / 100.0;
        }

        let (best_bid, best_bid_size) = self.best_bid().unwrap_or((0.0, 0.0));
        let (best_ask, best_ask_size) = self.best_ask().unwrap_or((0.0, 0.0));
        let mid_price = if best_bid > 0.0 && best_ask > 0.0 {
            (best_bid + best_ask) / 2.0
        } else {
            0.0
        };
        let spread_abs = if best_bid > 0.0 && best_ask > 0.0 {
            ((best_ask - best_bid) * 1_000_000.0).round() / 1_000_000.0
        } else {
            0.0
        };
        let spread_bps = if mid_price > 0.0 {
            (((best_ask - best_bid) / mid_price) * 10_000.0 * 100.0).round() / 100.0
        } else {
            0.0
        };

        let bid_depth_usdt_20: f64 = self
            .bids
            .iter()
            .rev()
            .take(20)
            .map(|(&t, &s)| tick_to_f64(t) * s * self.quanto_multiplier)
            .sum();
        let ask_depth_usdt_20: f64 = self
            .asks
            .iter()
            .take(20)
            .map(|(&t, &s)| tick_to_f64(t) * s * self.quanto_multiplier)
            .sum();

        let is_fresh = self.local_rx_ms > 0 && age_ms <= stale_threshold_ms;
        let healthy = ws_connected && self.synced && is_fresh && !self.is_crossed();
        let stale = !healthy;
        let stale_reason = if healthy {
            None
        } else if !ws_connected {
            Some("ws_disconnected".to_string())
        } else if !self.synced {
            self.last_resync_reason
                .clone()
                .or_else(|| Some("resyncing".to_string()))
        } else if !is_fresh {
            Some(format!("stale_age_{}ms", age_ms))
        } else {
            Some("book_unhealthy".to_string())
        };

        let (last_oneway_ms, p50_oneway_ms, p99_oneway_ms, min_oneway_ms) =
            self.oneway_percentiles();
        let (last_apply_us, p99_apply_us) = self.apply_us_stats();

        let slippage_presets = vec![
            self.simulate_sweep("buy", 5_000.0),
            self.simulate_sweep("sell", 5_000.0),
            self.simulate_sweep("buy", 25_000.0),
            self.simulate_sweep("sell", 25_000.0),
        ];

        OrderBookSnapshot {
            contract: self.contract.clone(),
            symbol: self.symbol.clone(),
            pair: self.pair.clone(),
            quanto_multiplier: self.quanto_multiplier,
            levels_configured: self.levels_configured,
            depth_returned: bids.len().max(asks.len()),
            synced: self.synced,
            ws_connected,
            healthy,
            stale,
            stale_reason,
            last_update_id: self.last_update_id,
            exchange_ts_ms: self.exchange_ts_ms,
            local_rx_ms: self.local_rx_ms,
            best_bid,
            best_bid_size,
            best_ask,
            best_ask_size,
            mid_price: (mid_price * 10_000.0).round() / 10_000.0,
            spread_abs,
            spread_bps,
            obi_5: self.compute_obi(5),
            obi_20: self.compute_obi(20),
            bid_depth_usdt_20: (bid_depth_usdt_20 * 100.0).round() / 100.0,
            ask_depth_usdt_20: (ask_depth_usdt_20 * 100.0).round() / 100.0,
            bids,
            asks,
            slippage_presets,
            latency: LatencyMetrics {
                last_oneway_ms,
                p50_oneway_ms,
                p99_oneway_ms,
                min_oneway_ms,
                last_apply_us,
                p99_apply_us,
                ws_rtt_ms: ws_rtt_ms.map(|v| (v * 100.0).round() / 100.0),
                server_read_us,
                age_ms: if self.local_rx_ms > 0 { age_ms } else { 0 },
                updates_total: self.updates_total,
                updates_per_sec: self.updates_per_sec(now_ms),
                gap_resyncs: self.gap_resyncs,
                crossed_resyncs: self.crossed_resyncs,
            },
        }
    }

    pub fn health_summary(
        &self,
        ws_connected: bool,
        stale_threshold_ms: u64,
    ) -> ContractHealthSummary {
        let now_ms = now_epoch_ms();
        let age_ms = if self.local_rx_ms > 0 {
            now_ms.saturating_sub(self.local_rx_ms)
        } else {
            u64::MAX
        };
        let (best_bid, _) = self.best_bid().unwrap_or((0.0, 0.0));
        let (best_ask, _) = self.best_ask().unwrap_or((0.0, 0.0));
        let mid = if best_bid > 0.0 && best_ask > 0.0 {
            (best_bid + best_ask) / 2.0
        } else {
            0.0
        };
        let spread_bps = if mid > 0.0 {
            (((best_ask - best_bid) / mid) * 10_000.0 * 100.0).round() / 100.0
        } else {
            0.0
        };
        let is_fresh = self.local_rx_ms > 0 && age_ms <= stale_threshold_ms;
        let healthy = ws_connected && self.synced && is_fresh && !self.is_crossed();
        let (_, p50_oneway_ms, p99_oneway_ms, _) = self.oneway_percentiles();
        let (_, p99_apply_us) = self.apply_us_stats();

        ContractHealthSummary {
            contract: self.contract.clone(),
            symbol: self.symbol.clone(),
            synced: self.synced,
            healthy,
            stale: !healthy,
            best_bid,
            best_ask,
            spread_bps,
            obi_5: self.compute_obi(5),
            obi_20: self.compute_obi(20),
            bid_levels: self.bids.len(),
            ask_levels: self.asks.len(),
            last_update_id: self.last_update_id,
            age_ms: if self.local_rx_ms > 0 { age_ms } else { 0 },
            p50_oneway_ms,
            p99_oneway_ms,
            p99_apply_us,
            updates_total: self.updates_total,
            updates_per_sec: self.updates_per_sec(now_ms),
            gap_resyncs: self.gap_resyncs,
            crossed_resyncs: self.crossed_resyncs,
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn lv(p: &str, s: &str) -> (String, String) {
        (p.to_string(), s.to_string())
    }

    #[test]
    fn parse_price_tick_is_exact_without_float_drift() {
        assert_eq!(parse_price_tick("46482.8"), Some(4_648_280_000_000));
        assert_eq!(parse_price_tick("0.00012345"), Some(12_345));
        assert_eq!(parse_price_tick("60"), Some(6_000_000_000));
        assert_eq!(parse_price_tick("-1.2"), None);
        assert_eq!(parse_price_tick("abc"), None);
        assert!((tick_to_f64(4_648_280_000_000) - 46482.8).abs() < 1e-9);
    }

    #[test]
    fn snapshot_delta_delete_gap_and_crossed_book_guards() {
        let now = now_epoch_ms();
        let mut ob = OrderBook::new("BTC_USDT".into(), 50, 0.0001);

        // 1. 初始快照
        let r0 = ob.apply_snapshot(
            1000,
            now.saturating_sub(4),
            now,
            15,
            &[lv("50000.0", "100"), lv("49999.0", "200")],
            &[lv("50001.0", "150"), lv("50002.0", "300")],
        );
        assert_eq!(r0, DeltaOutcome::Applied);
        assert!(ob.synced);
        assert_eq!(ob.best_bid(), Some((50000.0, 100.0)));
        assert_eq!(ob.best_ask(), Some((50001.0, 150.0)));

        // 2. 连续增量：删除 50001.0 卖一档位并更新买一
        let r1 = ob.apply_delta(
            1001,
            1005,
            now.saturating_sub(3),
            now,
            12,
            &[lv("50000.5", "50")],
            &[lv("50001.0", "0")],
        );
        assert_eq!(r1, DeltaOutcome::Applied);
        assert_eq!(ob.best_bid(), Some((50000.5, 50.0)));
        assert_eq!(ob.best_ask(), Some((50002.0, 300.0)));

        // 3. 过期旧帧应忽略
        let r_old = ob.apply_delta(990, 1005, now, now, 5, &[], &[]);
        assert_eq!(r_old, DeltaOutcome::IgnoredStale);

        // 4. 序列号断层必须立即触发自愈重同步
        let r_gap = ob.apply_delta(1008, 1010, now, now, 8, &[lv("50000.5", "60")], &[]);
        assert_eq!(r_gap, DeltaOutcome::NeedsResync("sequence_gap"));
        assert!(!ob.synced);
        assert_eq!(ob.gap_resyncs, 1);

        // 5. 重同步后模拟盘口倒挂（买一 >= 卖一）必须立即熔断
        ob.apply_snapshot(
            2000,
            now,
            now,
            10,
            &[lv("50000.0", "100")],
            &[lv("50001.0", "100")],
        );
        let r_cross = ob.apply_delta(2001, 2002, now, now, 10, &[lv("50001.5", "10")], &[]);
        assert_eq!(r_cross, DeltaOutcome::NeedsResync("crossed_book"));
        assert!(!ob.synced);
        assert_eq!(ob.crossed_resyncs, 1);
    }

    #[test]
    fn sweep_slippage_computes_exact_vwap_across_levels() {
        let now = now_epoch_ms();
        let mut ob = OrderBook::new("BTC_USDT".into(), 50, 0.0001);
        // BTC_USDT: 1 张 = 0.0001 BTC
        // Ask1: 50000 * (1000 * 0.0001) = 5000 USDT
        // Ask2: 50100 * (2000 * 0.0001) = 10020 USDT
        ob.apply_snapshot(
            10,
            now.saturating_sub(3),
            now,
            10,
            &[lv("49990.0", "1000")],
            &[lv("50000.0", "1000"), lv("50100.0", "2000")],
        );

        let est = ob.simulate_sweep("buy", 10_000.0);
        assert!(est.fully_filled);
        assert_eq!(est.levels_consumed, 2);
        assert_eq!(est.best_price, 50000.0);
        assert_eq!(est.worst_price, 50100.0);
        // 5000 USDT @ 50000 => 0.1 BTC; 5000 USDT @ 50100 => 0.0998003992 BTC; total = 0.1998003992 BTC
        // VWAP = 10000 / 0.1998003992 = 50049.95005
        assert!((est.vwap - 50049.95).abs() < 0.05);
        assert!(est.slippage_vs_best_bps > 9.0 && est.slippage_vs_best_bps < 11.0);
    }
}
