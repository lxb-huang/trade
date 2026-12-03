//! 依次核对各个验证窗口的基准成本和压力成本场景。

use crate::domain::validation::{
    check_window, close_enough, Backtest, Period, RunMetrics, MIN_WINDOWS,
};

pub struct WindowRuns {
    pub label: String,
    pub period: Period,
    pub baseline: Backtest,
    pub stress: Backtest,
}

pub struct WindowAssessment {
    pub label: String,
    pub market_change: f64,
    pub stake_currency: String,
    pub baseline: RunMetrics,
    pub stress: RunMetrics,
    pub failures: Vec<String>,
}

pub struct ValidationOutcome {
    pub minimum_windows: usize,
    pub assessments: Vec<WindowAssessment>,
}

impl ValidationOutcome {
    pub fn passed(&self) -> bool {
        self.assessments.len() >= self.minimum_windows
            && self
                .assessments
                .iter()
                .all(|assessment| assessment.failures.is_empty())
    }
}

/// 按 UTC 时间顺序接收窗口。每个窗口独立使用期初钱包。
/// 逐窗评估组合收益，避免把重置钱包后的窗口收益当作连续复利。
pub fn validate(
    windows: impl IntoIterator<Item = Result<WindowRuns, String>>,
) -> Result<ValidationOutcome, String> {
    let mut assessments = Vec::new();
    let mut previous_end = None;
    let mut common_settings = None;
    let mut common_exchange = None;
    let mut expected_base_fee = None;
    let mut expected_stress_fee = None;
    for input in windows {
        let WindowRuns {
            label,
            period,
            baseline,
            stress,
        } = input?;
        if previous_end.is_some_and(|end| end > period.start_ms) {
            return Err(format!(
                "{label} overlaps a previous validation window or is out of order"
            ));
        }
        previous_end = Some(period.end_ms);
        let base_metrics = baseline
            .metrics(period)
            .map_err(|error| format!("{label} baseline: {error}"))?;
        let stress_metrics = stress
            .metrics(period)
            .map_err(|error| format!("{label} stress: {error}"))?;
        // 比较同一策略、交易对顺序和资金/风控配置，费率应为两种场景的主要差异。
        // 多个窗口的市场条件可以不同，但归档中能取得的交易所信息必须一致。
        if baseline.settings != stress.settings
            || baseline.observed_period != stress.observed_period
            || !close_enough(baseline.market_change, stress.market_change)
            || common_settings
                .as_ref()
                .is_some_and(|settings| settings != &baseline.settings)
        {
            return Err(format!(
                "{label} has inconsistent backtest settings or data coverage"
            ));
        }
        for exchange in [baseline.exchange, stress.exchange].into_iter().flatten() {
            if common_exchange
                .get_or_insert_with(|| exchange.clone())
                .as_str()
                != exchange
            {
                return Err(format!("{label} has inconsistent exchange settings"));
            }
        }
        for (metrics, previous_fee) in [
            (&base_metrics, &mut expected_base_fee),
            (&stress_metrics, &mut expected_stress_fee),
        ] {
            if let Some(fee) = metrics.fee.filter(|_| metrics.trade_count > 0) {
                if !close_enough(*previous_fee.get_or_insert(fee), fee) {
                    return Err(format!("{label} has fees inconsistent with other windows"));
                }
            }
        }
        let failures = check_window(period, &base_metrics, &stress_metrics);
        assessments.push(WindowAssessment {
            label,
            market_change: baseline.market_change,
            stake_currency: baseline.settings.stake_currency.clone(),
            baseline: base_metrics,
            stress: stress_metrics,
            failures,
        });
        common_settings = Some(baseline.settings);
    }
    Ok(ValidationOutcome {
        minimum_windows: MIN_WINDOWS,
        assessments,
    })
}
