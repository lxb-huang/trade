//! 回测窗口的财务核对和准入规则。领域层只处理交易和数值，不读取文件。

use std::collections::{BTreeMap, BTreeSet};

pub const MIN_WINDOWS: usize = 3;
const MIN_DAYS: i64 = 30;
const MIN_TRADES: usize = 10;
const MIN_BASE_FACTOR: f64 = 1.15;
const MIN_STRESS_FACTOR: f64 = 1.0;
const MAX_DRAWDOWN: f64 = 0.10;
const MIN_FEE_MULTIPLE: f64 = 1.5;
const MIN_FEE_INCREASE: f64 = 0.0005;
pub const HOUR_MS: i64 = 3_600_000;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Period {
    /// UTC Unix 时间戳，单位为毫秒。
    pub start_ms: i64,
    pub end_ms: i64,
}

impl Period {
    pub fn new(start_ms: i64, end_ms: i64) -> Result<Self, String> {
        if start_ms < 0 || end_ms <= start_ms {
            return Err("expected a positive, bounded UTC interval".into());
        }
        Ok(Self { start_ms, end_ms })
    }
}

#[derive(PartialEq)]
pub enum Stake {
    Fixed(f64),
    Unlimited,
}

#[derive(PartialEq)]
pub struct Settings {
    pub pairlist: Vec<String>,
    pub timeframe: String,
    pub timeframe_detail: String,
    pub starting_balance: f64,
    pub stake_currency: String,
    pub stake_amount: Stake,
    pub max_open_trades_setting: i64,
    pub trading_mode: String,
    pub enable_protections: bool,
    pub stoploss: f64,
    pub minimal_roi: BTreeMap<String, f64>,
    pub trailing_stop: bool,
    pub trailing_stop_positive: Option<f64>,
    pub trailing_stop_positive_offset: f64,
    pub trailing_only_offset_is_reached: bool,
    pub use_custom_stoploss: bool,
    pub use_exit_signal: bool,
    pub exit_profit_only: bool,
    pub exit_profit_offset: f64,
    pub ignore_roi_if_entry_signal: bool,
}

pub struct Trade {
    pub pair: String,
    pub open_timestamp: i64,
    pub close_timestamp: i64,
    pub is_open: bool,
    pub is_short: bool,
    pub leverage: f64,
    pub fee_open: f64,
    pub fee_close: f64,
    pub profit_abs: f64,
}

pub struct Backtest {
    pub settings: Settings,
    pub requested_period: Period,
    pub observed_period: Period,
    pub total_trades: usize,
    pub trades: Vec<Trade>,
    /// 相对收益以比率表示，例如 0.02 表示 2%。绝对收益以账户计价币表示。
    pub profit_total: f64,
    pub profit_total_abs: f64,
    pub final_balance: f64,
    pub profit_factor: f64,
    pub max_relative_drawdown: f64,
    pub wallet_relative_drawdown: Option<f64>,
    pub market_change: f64,
    pub exchange: Option<String>,
    pub configured_fee: Option<f64>,
}

pub struct RunMetrics {
    /// 单边费率，0.001 表示 0.1%。无足够证据时为空。
    pub fee: Option<f64>,
    /// 相对峰值的最大回撤，0.10 表示 10%。
    pub drawdown: f64,
    pub trade_count: usize,
    pub profit_abs: f64,
    pub profit_ratio: f64,
    pub profit_factor: f64,
}

#[derive(Clone, Copy)]
pub enum Scenario {
    Baseline,
    Stress,
}

impl Scenario {
    pub fn name(self) -> &'static str {
        match self {
            Self::Baseline => "baseline",
            Self::Stress => "stress",
        }
    }
}

pub fn close_enough(a: f64, b: f64) -> bool {
    // Freqtrade/Pandas 与 Rust 的浮点求和顺序可能不同，保留小量误差。
    a.is_finite() && b.is_finite() && (a - b).abs() <= 1e-8 * a.abs().max(b.abs()).max(1.0)
}

impl Backtest {
    /// 从成交记录核对策略汇总，并计算该窗口的钱包级指标。
    pub fn metrics(&self, window: Period) -> Result<RunMetrics, String> {
        // 工作流窗口右端不包含，Freqtrade 则可能返回包含在内的整点末根。
        // 兼容两种导出边界，覆盖不足一根 K 线之外的报表无法用于跨窗比较。
        let end_matches =
            |timestamp| timestamp == window.end_ms || timestamp == window.end_ms - HOUR_MS;
        if self.requested_period.start_ms != window.start_ms
            || !end_matches(self.requested_period.end_ms)
            || self.observed_period.start_ms != window.start_ms
            || !end_matches(self.observed_period.end_ms)
            || self.observed_period.end_ms > self.requested_period.end_ms
        {
            return Err(format!(
                "expected full window coverage, got requested {:?} and observed {:?} in ms UTC",
                self.requested_period, self.observed_period
            ));
        }

        let settings = &self.settings;
        let pairs: BTreeSet<_> = settings.pairlist.iter().collect();
        if settings.timeframe != "1h"
            || settings.trading_mode != "spot"
            || !settings.enable_protections
            || !settings.starting_balance.is_finite()
            || settings.starting_balance <= 0.0
            || matches!(settings.stake_amount, Stake::Fixed(amount) if !amount.is_finite() || amount <= 0.0)
            || settings.stake_currency.is_empty()
            || settings.max_open_trades_setting <= 0
            || !(-1.0..0.0).contains(&settings.stoploss)
            || pairs.is_empty()
            || pairs.len() != settings.pairlist.len()
        {
            return Err(
                "expected protected 1h spot settings with a finite wallet and position limit"
                    .into(),
            );
        }
        if self.total_trades != self.trades.len() {
            return Err("reported trade count does not match trade records".into());
        }

        let fee = self.trades.first().map(|trade| trade.fee_open);
        let mut closed = BTreeMap::<i64, f64>::new();
        let mut wins = 0.0;
        let mut losses = 0.0;
        for (index, trade) in self.trades.iter().enumerate() {
            if !pairs.contains(&trade.pair)
                || trade.is_open
                || trade.is_short
                || trade.leverage != 1.0
                || trade.open_timestamp < self.observed_period.start_ms
                || trade.close_timestamp < trade.open_timestamp
                || trade.close_timestamp > self.observed_period.end_ms
                || !trade.profit_abs.is_finite()
            {
                return Err(format!("invalid spot trade at row {}", index + 1));
            }
            let expected = fee.expect("a nonempty trade list has a first fee");
            if !(0.0..1.0).contains(&expected)
                || !close_enough(trade.fee_open, expected)
                || !close_enough(trade.fee_close, expected)
            {
                return Err(format!("inconsistent fee at trade row {}", index + 1));
            }
            if trade.profit_abs > 0.0 {
                wins += trade.profit_abs;
            } else {
                losses -= trade.profit_abs;
            }
            *closed.entry(trade.close_timestamp).or_default() += trade.profit_abs;
        }

        // Freqtrade 在没有亏损成交时用 0 表示未定义的利润因子。
        // 期末强制平仓后，净收益也应等于期末余额减期初余额。
        let net = wins - losses;
        let factor = if losses > 0.0 { wins / losses } else { 0.0 };
        if !close_enough(self.profit_total_abs, net)
            || !close_enough(self.profit_total, net / settings.starting_balance)
            || !close_enough(self.final_balance, settings.starting_balance + net)
            || !close_enough(self.profit_factor, factor)
        {
            return Err(
                "reported P&L, final balance, or profit factor disagrees with trade records".into(),
            );
        }

        // 同一结算时点的成交先汇总，以免挂账顺序制造中间回撤。
        // 从期初钱包开始追踪，实现收益回撤与报表中钱包回撤取较大值。
        let mut equity = settings.starting_balance;
        let mut peak = equity;
        let mut drawdown = 0.0_f64;
        for profit in closed.values() {
            equity += profit;
            peak = peak.max(equity);
            drawdown = drawdown.max((peak - equity) / peak);
        }
        for reported in [
            Some(self.max_relative_drawdown),
            self.wallet_relative_drawdown,
        ]
        .into_iter()
        .flatten()
        {
            if !reported.is_finite() || reported < 0.0 {
                return Err("invalid relative drawdown".into());
            }
            drawdown = drawdown.max(reported);
        }

        Ok(RunMetrics {
            fee: fee.or(self
                .configured_fee
                .filter(|value| (0.0..1.0).contains(value))),
            drawdown,
            trade_count: self.total_trades,
            profit_abs: self.profit_total_abs,
            profit_ratio: self.profit_total,
            profit_factor: self.profit_factor,
        })
    }
}

impl RunMetrics {
    fn check(&self, scenario: Scenario, failures: &mut Vec<String>) {
        let role = scenario.name();
        let min_factor = match scenario {
            Scenario::Baseline => MIN_BASE_FACTOR,
            Scenario::Stress => MIN_STRESS_FACTOR,
        };
        if self.trade_count < MIN_TRADES {
            failures.push(format!("{role} has fewer than {MIN_TRADES} closed trades"));
        }
        if self.profit_abs <= 0.0 {
            failures.push(format!("{role} net P&L is not positive"));
        }
        if self.profit_factor < min_factor {
            failures.push(format!("{role} profit factor below {min_factor:.2}"));
        }
        if self.drawdown > MAX_DRAWDOWN {
            failures.push(format!(
                "{role} relative drawdown exceeds {:.0}%",
                MAX_DRAWDOWN * 100.0
            ));
        }
    }
}

pub fn check_window(window: Period, baseline: &RunMetrics, stress: &RunMetrics) -> Vec<String> {
    let mut failures = Vec::new();
    baseline.check(Scenario::Baseline, &mut failures);
    stress.check(Scenario::Stress, &mut failures);
    if window.end_ms - window.start_ms < MIN_DAYS * 24 * HOUR_MS {
        failures.push(format!("window shorter than {MIN_DAYS} days"));
    }
    match (baseline.fee, stress.fee) {
        (Some(base_fee), Some(stress_fee)) => {
            let needed_fee = (base_fee * MIN_FEE_MULTIPLE).max(base_fee + MIN_FEE_INCREASE);
            if base_fee <= 0.0 || stress_fee + 1e-10 < needed_fee {
                failures.push("stress fee must be at least 1.5x baseline and at least 5 bps higher per side, with a positive baseline fee".into());
            }
        }
        _ => failures.push("insufficient fee evidence".into()),
    }
    failures
}
