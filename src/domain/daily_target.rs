//! ETH/USDT 永续的日收益规则。这里聚合成交和校验财务结果，不依赖 Freqtrade、文件或网络。

use crate::domain::validation::{close_enough, Period, HOUR_MS};
use std::collections::BTreeMap;

pub const CONTRACT: &str = "ETH/USDT:USDT";
pub const DEFAULT_LEVERAGE: u32 = 200;
pub const DAILY_TARGET_USDT: f64 = 200.0;
pub const SHANGHAI_OFFSET_MS: i64 = 8 * HOUR_MS;
const DAY_MS: i64 = 24 * HOUR_MS;
const DETAIL_CANDLE_MS: i64 = 60_000;
const MAIN_CANDLE_MS: i64 = 5 * DETAIL_CANDLE_MS;

#[derive(Clone, Copy)]
pub struct ShanghaiWindow(Period);

impl ShanghaiWindow {
    /// 两个输入为本地日期对应的名义午夜。减去 8 小时得到真实 UTC 起止点。
    pub fn from_calendar_midnight_ms(start_ms: i64, end_ms: i64) -> Result<Self, String> {
        if start_ms < SHANGHAI_OFFSET_MS
            || end_ms <= start_ms
            || start_ms.rem_euclid(DAY_MS) != 0
            || end_ms.rem_euclid(DAY_MS) != 0
        {
            return Err("expected complete Asia/Shanghai calendar days".into());
        }
        Ok(Self(Period::new(
            start_ms - SHANGHAI_OFFSET_MS,
            end_ms - SHANGHAI_OFFSET_MS,
        )?))
    }

    pub fn period(self) -> Period {
        self.0
    }
}

pub struct SettledTrade {
    pub pair: String,
    pub open_timestamp: i64,
    pub close_timestamp: i64,
    pub is_open: bool,
    pub is_short: bool,
    pub leverage: f64,
    pub amount: f64,
    pub open_rate: f64,
    pub close_rate: f64,
    pub fee_open: f64,
    pub fee_close: f64,
    pub funding_fees: f64,
    pub profit_abs: f64,
    pub exit_reason: String,
}

pub struct FuturesReport {
    pub requested: Period,
    pub observed: Period,
    pub pairlist: Vec<String>,
    pub stake_currency: String,
    pub trading_mode: String,
    pub margin_mode: String,
    pub timeframe: String,
    pub timeframe_detail: String,
    pub starting_balance: f64,
    pub final_balance: f64,
    pub reported_net: f64,
    pub reported_roi: f64,
    pub reported_trades: usize,
    pub reported_drawdown: f64,
    pub wallet_drawdown: Option<f64>,
    pub funding_fallback: Option<f64>,
    pub exchange: Option<String>,
    pub trades: Vec<SettledTrade>,
}

pub struct DayResult {
    pub start_ms: i64,
    pub longs: usize,
    pub shorts: usize,
    pub liquidations: usize,
    pub net: f64,
}

impl DayResult {
    pub fn meets_target(&self) -> bool {
        self.net >= DAILY_TARGET_USDT
    }
}

pub struct DailyAssessment {
    pub days: Vec<DayResult>,
    pub hitting_days: usize,
    pub longest_hitting_streak: usize,
    pub longs: usize,
    pub shorts: usize,
    pub liquidations: usize,
    pub forced_exits: usize,
    pub average_daily_net: f64,
    pub worst_day_start_ms: i64,
    pub worst_day_net: f64,
    pub net: f64,
    pub roi: f64,
    pub drawdown: f64,
    pub funding_net: f64,
    pub trading_fees: f64,
}

impl DailyAssessment {
    pub fn passed(&self) -> bool {
        self.hitting_days == self.days.len()
            && self.longs > 0
            && self.shorts > 0
            && self.liquidations == 0
    }
}

impl SettledTrade {
    fn checked_fees(&self, window: Period, expected_leverage: u32) -> Result<f64, &'static str> {
        if self.pair != CONTRACT || self.is_open || self.exit_reason.is_empty() {
            return Err("expected a closed ETH/USDT perpetual trade with a recorded exit");
        }
        if self.open_timestamp < window.start_ms
            || self.close_timestamp < self.open_timestamp
            || self.close_timestamp >= window.end_ms
        {
            return Err("trade timestamps fall outside the complete report window");
        }
        if self.leverage != f64::from(expected_leverage) {
            return Err("reported trade leverage differs from the requested leverage");
        }
        if [self.amount, self.open_rate, self.close_rate]
            .into_iter()
            .any(|value| !value.is_finite() || value <= 0.0)
            || !(0.0..1.0).contains(&self.fee_open)
            || !(0.0..1.0).contains(&self.fee_close)
            || !self.funding_fees.is_finite()
        {
            return Err("invalid filled quantity, price, commission, or funding");
        }

        // 费率以名义本金计算。资金费在 Freqtrade 中为有符号收支，实际杠杆不再乘入净收益。
        let open_value = self.amount * self.open_rate;
        let close_value = self.amount * self.close_rate;
        let trading_fees = open_value * self.fee_open + close_value * self.fee_close;
        let price_pnl = if self.is_short {
            open_value - close_value
        } else {
            close_value - open_value
        };
        if !close_enough(
            self.profit_abs,
            price_pnl - trading_fees + self.funding_fees,
        ) {
            return Err("net trade P&L disagrees with fills, commissions, and funding");
        }
        Ok(trading_fees)
    }
}

impl FuturesReport {
    pub fn assess(
        &self,
        local_window: ShanghaiWindow,
        expected_leverage: u32,
    ) -> Result<DailyAssessment, String> {
        let window = local_window.period();
        // CLI 终点要包含最后一根 1m 明细。报表观测终点记录最后一根 5m 主 K 线的开盘。
        let detail_coverage = Period::new(window.start_ms, window.end_ms - DETAIL_CANDLE_MS)?;
        let main_coverage = Period::new(window.start_ms, window.end_ms - MAIN_CANDLE_MS)?;
        if self.requested != detail_coverage || self.observed != main_coverage {
            return Err(format!(
                "expected complete 5m/1m candle coverage with requested {detail_coverage:?} and observed {main_coverage:?} (UTC ms), got requested {:?} and observed {:?}",
                self.requested, self.observed,
            ));
        }
        if self.pairlist != [CONTRACT]
            || self.stake_currency != "USDT"
            || self.trading_mode != "futures"
            || self.margin_mode != "isolated"
            || self.timeframe != "5m"
            || self.timeframe_detail != "1m"
            || !self.starting_balance.is_finite()
            || self.starting_balance <= 0.0
            || expected_leverage == 0
        {
            return Err("expected one ETH/USDT:USDT isolated futures contract, a 5m signal timeframe, 1m detail data and a finite wallet".into());
        }
        if self.reported_trades != self.trades.len() {
            return Err("reported trade count does not match trade records".into());
        }

        let mut days: Vec<_> = (window.start_ms..window.end_ms)
            .step_by(DAY_MS as usize)
            .map(|start_ms| DayResult {
                start_ms,
                longs: 0,
                shorts: 0,
                liquidations: 0,
                net: 0.0,
            })
            .collect();
        let mut net = 0.0;
        let mut trading_fees = 0.0;
        let mut funding_net = 0.0;
        let mut forced_exits = 0;
        let mut closed_equity = BTreeMap::<i64, f64>::new();
        for (index, trade) in self.trades.iter().enumerate() {
            trading_fees += trade
                .checked_fees(window, expected_leverage)
                .map_err(|error| format!("trade row {}: {error}", index + 1))?;
            // 已实现收益归入平仓日。先建立所有自然日，因此空仓日也纳入达标统计。
            let day_index = ((trade.close_timestamp - window.start_ms) / DAY_MS) as usize;
            let day = &mut days[day_index];
            day.longs += usize::from(!trade.is_short);
            day.shorts += usize::from(trade.is_short);
            day.liquidations += usize::from(trade.exit_reason == "liquidation");
            forced_exits += usize::from(trade.exit_reason == "force_exit");
            day.net += trade.profit_abs;
            net += trade.profit_abs;
            funding_net += trade.funding_fees;
            *closed_equity.entry(trade.close_timestamp).or_default() += trade.profit_abs;
        }

        let roi = net / self.starting_balance;
        if !close_enough(self.reported_net, net)
            || !close_enough(self.reported_roi, roi)
            || !close_enough(self.final_balance, self.starting_balance + net)
        {
            return Err("reported net P&L, ROI, or final balance disagrees with trades".into());
        }
        let mut balance = self.starting_balance;
        let mut peak = balance;
        let mut drawdown = 0.0_f64;
        // 同一时刻平仓的流水一起结算。若报表钱包序列记录到更深的盘中回撤，采用较大值。
        for change in closed_equity.values() {
            balance += change;
            peak = peak.max(balance);
            drawdown = drawdown.max((peak - balance) / peak);
        }
        for reported in [Some(self.reported_drawdown), self.wallet_drawdown]
            .into_iter()
            .flatten()
        {
            if !reported.is_finite() || reported < 0.0 {
                return Err("invalid reported relative drawdown".into());
            }
            drawdown = drawdown.max(reported);
        }

        let mut hitting_days = 0;
        let mut streak = 0;
        let mut longest_hitting_streak = 0;
        for day in &days {
            if day.meets_target() {
                hitting_days += 1;
                streak += 1;
                longest_hitting_streak = longest_hitting_streak.max(streak);
            } else {
                streak = 0;
            }
        }
        let worst_day = days
            .iter()
            .min_by(|left, right| left.net.total_cmp(&right.net))
            .expect("a daily window always contains at least one complete day");
        Ok(DailyAssessment {
            hitting_days,
            longest_hitting_streak,
            longs: days.iter().map(|day| day.longs).sum(),
            shorts: days.iter().map(|day| day.shorts).sum(),
            liquidations: days.iter().map(|day| day.liquidations).sum(),
            forced_exits,
            average_daily_net: net / days.len() as f64,
            worst_day_start_ms: worst_day.start_ms,
            worst_day_net: worst_day.net,
            net,
            roi,
            drawdown,
            funding_net,
            trading_fees,
            days,
        })
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    const DATE: i64 = 20_454 * DAY_MS;

    fn sample_report(days: i64) -> (ShanghaiWindow, FuturesReport) {
        let window = ShanghaiWindow::from_calendar_midnight_ms(DATE, DATE + days * DAY_MS).unwrap();
        let period = window.period();
        let candle_coverage = Period::new(period.start_ms, period.end_ms - MAIN_CANDLE_MS).unwrap();
        let long = SettledTrade {
            pair: CONTRACT.into(),
            open_timestamp: period.start_ms + DAY_MS - 3 * 60_000,
            close_timestamp: period.start_ms + DAY_MS - 60_000,
            is_open: false,
            is_short: false,
            leverage: f64::from(DEFAULT_LEVERAGE),
            amount: 1.0,
            open_rate: 1_000.0,
            close_rate: 1_260.0,
            fee_open: 0.001,
            fee_close: 0.001,
            funding_fees: 2.26,
            profit_abs: 260.0,
            exit_reason: "exit_signal".into(),
        };
        let short = SettledTrade {
            pair: CONTRACT.into(),
            is_short: true,
            open_timestamp: long.close_timestamp,
            close_timestamp: period.start_ms + DAY_MS,
            close_rate: 700.0,
            funding_fees: -0.3,
            profit_abs: 298.0,
            exit_reason: "exit_signal".into(),
            ..long
        };
        (
            window,
            FuturesReport {
                requested: Period::new(period.start_ms, period.end_ms - DETAIL_CANDLE_MS).unwrap(),
                observed: candle_coverage,
                pairlist: vec![CONTRACT.into()],
                stake_currency: "USDT".into(),
                trading_mode: "futures".into(),
                margin_mode: "isolated".into(),
                timeframe: "5m".into(),
                timeframe_detail: "1m".into(),
                starting_balance: 1_000.0,
                final_balance: 1_558.0,
                reported_net: 558.0,
                reported_roi: 0.558,
                reported_trades: 2,
                reported_drawdown: 0.01,
                wallet_drawdown: Some(0.02),
                funding_fallback: None,
                exchange: Some("gate".into()),
                trades: vec![long, short],
            },
        )
    }

    #[test]
    fn shanghai_midnight_assigns_close_to_next_day_and_zero_day_misses() {
        let (window, report) = sample_report(3);
        let result = report.assess(window, DEFAULT_LEVERAGE).unwrap();
        assert_eq!(result.days[0].start_ms, DATE - 8 * HOUR_MS);
        assert_eq!(result.days[0].net, 260.0);
        assert_eq!(result.days[1].net, 298.0);
        assert_eq!(result.days[2].net, 0.0);
        assert_eq!(result.hitting_days, 2);
        assert_eq!(result.longest_hitting_streak, 2);
        assert_eq!(result.worst_day_start_ms, result.days[2].start_ms);
        assert!(!result.passed());
    }

    #[test]
    fn reconciles_execution_fees_and_funding_and_rejects_a_liquidation() {
        let (window, mut report) = sample_report(2);
        let result = report.assess(window, DEFAULT_LEVERAGE).unwrap();
        assert!(result.passed());
        assert!(close_enough(result.trading_fees, 3.96));
        assert!(close_enough(result.funding_net, 1.96));
        assert_eq!(result.drawdown, 0.02);
        report.trades[0].exit_reason = "liquidation".into();
        assert!(!report.assess(window, DEFAULT_LEVERAGE).unwrap().passed());
        report.trades[0].fee_open = 0.0;
        assert!(report
            .assess(window, DEFAULT_LEVERAGE)
            .err()
            .unwrap()
            .contains("commissions"));
    }

    #[test]
    fn rejects_clamped_leverage_and_truncated_candle_coverage() {
        let (window, mut report) = sample_report(2);
        assert!(report
            .assess(window, 125)
            .err()
            .unwrap()
            .contains("leverage"));
        report.observed.end_ms -= MAIN_CANDLE_MS;
        assert!(report
            .assess(window, DEFAULT_LEVERAGE)
            .err()
            .unwrap()
            .contains("complete 5m/1m candle coverage"));
        report.observed.end_ms += MAIN_CANDLE_MS;
        report.requested.end_ms -= DETAIL_CANDLE_MS;
        assert!(report
            .assess(window, DEFAULT_LEVERAGE)
            .err()
            .unwrap()
            .contains("complete 5m/1m candle coverage"));
    }
}
