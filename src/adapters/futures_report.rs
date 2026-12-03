//! 把 Freqtrade 的永续回测报表转换成日收益核算用的领域数据。

use super::freqtrade_report::{read_report_documents, report_time_ms, strategy_result};
use crate::domain::{
    daily_target::{FuturesReport, SettledTrade},
    validation::Period,
};
use serde::Deserialize;
use std::path::Path;

#[derive(Deserialize)]
#[serde(remote = "SettledTrade")]
struct TradeJson {
    pair: String,
    open_timestamp: i64,
    close_timestamp: i64,
    is_open: bool,
    is_short: bool,
    leverage: f64,
    amount: f64,
    open_rate: f64,
    close_rate: f64,
    fee_open: f64,
    fee_close: f64,
    funding_fees: f64,
    profit_abs: f64,
    exit_reason: String,
}

#[derive(Deserialize)]
#[serde(transparent)]
struct TradeRecord(#[serde(with = "TradeJson")] SettledTrade);

#[derive(Deserialize)]
struct WalletJson {
    max_relative_drawdown: Option<f64>,
}

#[derive(Deserialize)]
struct ReportJson {
    strategy_name: String,
    timerange: String,
    backtest_start_ts: i64,
    backtest_end_ts: i64,
    pairlist: Vec<String>,
    stake_currency: String,
    trading_mode: String,
    margin_mode: String,
    timeframe: String,
    timeframe_detail: String,
    starting_balance: f64,
    final_balance: f64,
    profit_total_abs: f64,
    profit_total: f64,
    total_trades: usize,
    max_relative_drawdown: f64,
    wallet_stats: WalletJson,
    trades: Vec<TradeRecord>,
}

pub fn load_futures_report(path: &Path, strategy: &str) -> Result<FuturesReport, String> {
    let load = || {
        let (stats, config) = read_report_documents(path)?;
        let report: ReportJson = serde_json::from_value(strategy_result(stats, strategy)?)
            .map_err(|error| error.to_string())?;
        if report.strategy_name != strategy {
            return Err(format!("strategy_name does not match {strategy:?}"));
        }
        let (start, end) = report
            .timerange
            .split_once('-')
            .ok_or("expected a bounded Freqtrade timerange")?;
        // 回测边界字段为 UTC 毫秒。CLI timerange 可用纪元秒或 Freqtrade 日期格式。
        Ok(FuturesReport {
            requested: Period::new(report_time_ms(start)?, report_time_ms(end)?)?,
            observed: Period::new(report.backtest_start_ts, report.backtest_end_ts)?,
            pairlist: report.pairlist,
            stake_currency: report.stake_currency,
            trading_mode: report.trading_mode,
            margin_mode: report.margin_mode,
            timeframe: report.timeframe,
            timeframe_detail: report.timeframe_detail,
            starting_balance: report.starting_balance,
            final_balance: report.final_balance,
            reported_net: report.profit_total_abs,
            reported_roi: report.profit_total,
            reported_trades: report.total_trades,
            reported_drawdown: report.max_relative_drawdown,
            wallet_drawdown: report.wallet_stats.max_relative_drawdown,
            // JSON 卸载时没有归档配置，因此无法从单独的结果推断交易所和资金费回退参数。
            funding_fallback: config.get("futures_funding_rate").and_then(|v| v.as_f64()),
            exchange: config
                .pointer("/exchange/name")
                .and_then(|v| v.as_str())
                .map(str::to_owned),
            trades: report.trades.into_iter().map(|trade| trade.0).collect(),
        })
    };
    load().map_err(|error| format!("{}: {error}", path.display()))
}
