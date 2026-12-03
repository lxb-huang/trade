//! 将 Freqtrade 2026.11 的历史报表转换为领域值。
//! ZIP 中只读取结果和配置 JSON，策略代码、pickle 等附加文件不会执行。

use crate::domain::validation::{Backtest, Period, Settings, Stake, Trade};
use chrono::{NaiveDate, NaiveDateTime};
use serde::{de::Error, Deserialize, Deserializer};
use serde_json::Value;
use std::{
    collections::{BTreeMap, BTreeSet},
    fs::File,
    io::{Read, Seek},
    path::Path,
};
use zip::ZipArchive;

const JSON_LIMIT: u64 = 32 * 1024 * 1024;

type Result<T> = std::result::Result<T, String>;

#[derive(Deserialize)]
#[serde(remote = "Settings")]
struct SettingsJson {
    pairlist: Vec<String>,
    timeframe: String,
    timeframe_detail: String,
    starting_balance: f64,
    stake_currency: String,
    #[serde(deserialize_with = "stake")]
    stake_amount: Stake,
    max_open_trades_setting: i64,
    trading_mode: String,
    enable_protections: bool,
    stoploss: f64,
    minimal_roi: BTreeMap<String, f64>,
    trailing_stop: bool,
    trailing_stop_positive: Option<f64>,
    trailing_stop_positive_offset: f64,
    trailing_only_offset_is_reached: bool,
    use_custom_stoploss: bool,
    use_exit_signal: bool,
    exit_profit_only: bool,
    exit_profit_offset: f64,
    ignore_roi_if_entry_signal: bool,
}

fn stake<'de, D: Deserializer<'de>>(deserializer: D) -> std::result::Result<Stake, D::Error> {
    let value = Value::deserialize(deserializer)?;
    match value.as_f64() {
        Some(amount) => Ok(Stake::Fixed(amount)),
        None if value.as_str() == Some("unlimited") => Ok(Stake::Unlimited),
        None => Err(D::Error::custom(
            "expected a numeric or unlimited stake_amount",
        )),
    }
}

#[derive(Deserialize)]
#[serde(remote = "Trade")]
struct TradeJson {
    pair: String,
    open_timestamp: i64,
    close_timestamp: i64,
    is_open: bool,
    is_short: bool,
    leverage: f64,
    fee_open: f64,
    fee_close: f64,
    profit_abs: f64,
}

#[derive(Deserialize)]
#[serde(transparent)]
struct TradeRecord(#[serde(with = "TradeJson")] Trade);

#[derive(Deserialize)]
struct WalletJson {
    max_relative_drawdown: Option<f64>,
}

#[derive(Deserialize)]
struct ReportJson {
    #[serde(flatten, with = "SettingsJson")]
    settings: Settings,
    strategy_name: String,
    timerange: String,
    backtest_start_ts: i64,
    backtest_end_ts: i64,
    total_trades: usize,
    trades: Vec<TradeRecord>,
    profit_total: f64,
    profit_total_abs: f64,
    final_balance: f64,
    profit_factor: f64,
    max_relative_drawdown: f64,
    market_change: f64,
    wallet_stats: WalletJson,
}

pub fn date_ms(text: &str) -> Result<i64> {
    if text.len() != 8 || !text.bytes().all(|byte| byte.is_ascii_digit()) {
        return Err(format!("expected a YYYYMMDD date, got {text:?}"));
    }
    let date = NaiveDate::parse_from_str(text, "%Y%m%d").map_err(|error| error.to_string())?;
    Ok(date
        .and_hms_opt(0, 0, 0)
        .unwrap()
        .and_utc()
        .timestamp_millis())
}

pub(super) fn report_time_ms(text: &str) -> Result<i64> {
    // Freqtrade 参数可用 UTC 日历格式或 Unix 时间戳。统一为回测字段中的毫秒。
    let digits_only = text.bytes().all(|byte| byte.is_ascii_digit());
    let format = match (text.len(), digits_only) {
        (8, _) => return date_ms(text),
        (10 | 13, true) => {
            let time = text.parse::<i64>().map_err(|error| error.to_string())?;
            return Ok(if text.len() == 10 { time * 1000 } else { time });
        }
        (13, false) => "%Y%m%dT%H%M",
        (15, false) => "%Y%m%dT%H%M%S",
        _ => return Err(format!("unsupported Freqtrade timestamp {text:?}")),
    };
    NaiveDateTime::parse_from_str(text, format)
        .map(|date| date.and_utc().timestamp_millis())
        .map_err(|error| error.to_string())
}

fn read_json(reader: impl Read) -> Result<Value> {
    let mut bytes = Vec::new();
    reader
        .take(JSON_LIMIT + 1)
        .read_to_end(&mut bytes)
        .map_err(|error| error.to_string())?;
    if bytes.len() as u64 > JSON_LIMIT {
        return Err("report JSON exceeds 32 MiB".into());
    }
    serde_json::from_slice(&bytes).map_err(|error| error.to_string())
}

fn read_zip(reader: impl Read + Seek) -> Result<(Value, Value)> {
    let mut archive = ZipArchive::new(reader).map_err(|error| error.to_string())?;
    // Freqtrade 用同一个文件名主体写入统计与配置，因此外部 ZIP 改名不影响读取。
    let (stats, config) = {
        let names: BTreeSet<_> = archive.file_names().collect();
        let mut candidates = names.iter().filter_map(|name| {
            let stem = name.strip_suffix("_config.json")?;
            let stats = format!("{stem}.json");
            names
                .contains(stats.as_str())
                .then(|| (stats, name.to_string()))
        });
        candidates
            .next()
            .filter(|_| candidates.next().is_none())
            .ok_or("expected one Freqtrade result and matching config in the ZIP")?
    };
    let stats = read_json(archive.by_name(&stats).map_err(|error| error.to_string())?)?;
    let config = read_json(
        archive
            .by_name(&config)
            .map_err(|error| error.to_string())?,
    )?;
    Ok((stats, config))
}

pub(super) fn strategy_result(mut stats: Value, strategy: &str) -> Result<Value> {
    stats
        .get_mut("strategy")
        .and_then(|strategies| strategies.get_mut(strategy))
        .map(Value::take)
        .ok_or_else(|| format!("strategy {strategy:?} is missing from report"))
}

fn parse_report(stats: Value, config: Value, strategy: &str) -> Result<Backtest> {
    let entry = strategy_result(stats, strategy)?;
    let report: ReportJson = serde_json::from_value(entry).map_err(|error| error.to_string())?;
    if report.strategy_name != strategy {
        return Err(format!("strategy_name does not match {strategy:?}"));
    }
    let (start, end) = report
        .timerange
        .split_once('-')
        .ok_or("expected a bounded Freqtrade timerange")?;

    Ok(Backtest {
        settings: report.settings,
        requested_period: Period::new(report_time_ms(start)?, report_time_ms(end)?)?,
        observed_period: Period::new(report.backtest_start_ts, report.backtest_end_ts)?,
        total_trades: report.total_trades,
        trades: report.trades.into_iter().map(|trade| trade.0).collect(),
        profit_total: report.profit_total,
        profit_total_abs: report.profit_total_abs,
        final_balance: report.final_balance,
        profit_factor: report.profit_factor,
        max_relative_drawdown: report.max_relative_drawdown,
        wallet_relative_drawdown: report.wallet_stats.max_relative_drawdown,
        market_change: report.market_change,
        exchange: config
            .pointer("/exchange/name")
            .and_then(Value::as_str)
            .map(str::to_owned),
        // 归档配置可能早于 CLI 费率覆盖。成交费率优先，无成交时才展示配置中的值。
        // 无成交仍会触发最小笔数、净收益和利润因子门槛。
        configured_fee: config.get("fee").and_then(Value::as_f64),
    })
}

pub(super) fn read_report_documents(path: &Path) -> Result<(Value, Value)> {
    let file = File::open(path).map_err(|error| error.to_string())?;
    match path.extension().and_then(|ext| ext.to_str()) {
        Some(ext) if ext.eq_ignore_ascii_case("zip") => read_zip(file),
        Some(ext) if ext.eq_ignore_ascii_case("json") => Ok((read_json(file)?, Value::Null)),
        _ => Err("expected a .zip or .json result".into()),
    }
}

pub fn load_report(path: &Path, strategy: &str) -> Result<Backtest> {
    let load = || {
        let (stats, config) = read_report_documents(path)?;
        parse_report(stats, config, strategy)
    };
    load().map_err(|error| format!("{}: {error}", path.display()))
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::domain::validation::{check_window, HOUR_MS};
    use serde_json::json;
    use std::io::{Cursor, Write};
    use zip::{write::SimpleFileOptions, CompressionMethod, ZipWriter};

    fn sample() -> (Period, Value) {
        let start = date_ms("20240101").unwrap();
        let end = date_ms("20240701").unwrap();
        let profits = [-10, 20, 20, -10, 20, -10, 20, -10, 20, -10];
        let trades: Vec<_> = profits
            .iter()
            .enumerate()
            .map(|(index, profit)| {
                json!({
                    "pair": "BTC/USDT",
                    "open_timestamp": start + (2 * index as i64 + 1) * HOUR_MS,
                    "close_timestamp": start + (2 * index as i64 + 2) * HOUR_MS,
                    "is_open": false,
                    "is_short": false,
                    "leverage": 1.0,
                    "fee_open": 0.001,
                    "fee_close": 0.001,
                    "profit_abs": profit,
                })
            })
            .collect();
        let stats = json!({
            "pairlist": ["BTC/USDT"],
            "timeframe": "1h",
            "timeframe_detail": "",
            "starting_balance": 1000,
            "stake_currency": "USDT",
            "stake_amount": 100,
            "max_open_trades_setting": 1,
            "trading_mode": "spot",
            "enable_protections": true,
            "stoploss": -0.04,
            "minimal_roi": {},
            "trailing_stop": false,
            "trailing_stop_positive": null,
            "trailing_stop_positive_offset": 0.0,
            "trailing_only_offset_is_reached": false,
            "use_custom_stoploss": false,
            "use_exit_signal": true,
            "exit_profit_only": false,
            "exit_profit_offset": 0.0,
            "ignore_roi_if_entry_signal": false,
            "strategy_name": "RustTrend",
            "timerange": format!("20240101-{}", (end - HOUR_MS) / 1000),
            "backtest_start_ts": start,
            "backtest_end_ts": end - HOUR_MS,
            "total_trades": trades.len(),
            "trades": trades,
            "profit_total": 0.05,
            "profit_total_abs": 50,
            "final_balance": 1050,
            "profit_factor": 2.0,
            "max_relative_drawdown": 0.009,
            "market_change": 0.08,
            "wallet_stats": {"max_relative_drawdown": 0.015}
        });
        (Period::new(start, end).unwrap(), stats)
    }

    #[test]
    fn reads_freqtrade_archive_and_applies_fee_stress() {
        let (window, stats) = sample();
        let mut zip = ZipWriter::new(Cursor::new(Vec::new()));
        let options = SimpleFileOptions::default().compression_method(CompressionMethod::Deflated);
        zip.start_file("backtest-result-2026.json", options)
            .unwrap();
        zip.write_all(
            json!({"strategy": {"RustTrend": stats}})
                .to_string()
                .as_bytes(),
        )
        .unwrap();
        zip.start_file("backtest-result-2026_config.json", options)
            .unwrap();
        zip.write_all(br#"{"exchange":{"name":"binance"}}"#)
            .unwrap();
        let (stats, config) = read_zip(zip.finish().unwrap()).unwrap();
        let report = parse_report(stats, config, "RustTrend").unwrap();
        assert_eq!(report.exchange.as_deref(), Some("binance"));
        let baseline = report.metrics(window).unwrap();
        assert_eq!(baseline.fee, Some(0.001));
        assert_eq!(baseline.drawdown, 0.015);
        let invalid = check_window(window, &baseline, &baseline);
        assert_eq!(invalid.len(), 1);
        assert!(invalid[0].contains("stress fee"));
        let stress = crate::domain::validation::RunMetrics {
            fee: Some(0.0025),
            ..report.metrics(window).unwrap()
        };
        assert!(check_window(window, &baseline, &stress).is_empty());
    }

    #[test]
    fn rejects_truncated_windows_and_handles_no_trades() {
        let (window, mut stats) = sample();
        let mut report = parse_report(
            json!({"strategy": {"RustTrend": stats.clone()}}),
            Value::Null,
            "RustTrend",
        )
        .unwrap();
        report.observed_period.end_ms -= HOUR_MS;
        assert!(report.metrics(window).is_err());

        for name in [
            "total_trades",
            "profit_total",
            "profit_total_abs",
            "profit_factor",
            "max_relative_drawdown",
        ] {
            stats[name] = json!(0);
        }
        stats["trades"] = json!([]);
        stats["final_balance"] = json!(1000);
        stats["wallet_stats"] = json!({});
        let report = parse_report(
            json!({"strategy": {"RustTrend": stats}}),
            Value::Null,
            "RustTrend",
        )
        .unwrap();
        let empty = report.metrics(window).unwrap();
        assert_eq!(empty.fee, None);
        assert_eq!(check_window(window, &empty, &empty).len(), 7);
    }
}
