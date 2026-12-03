//! ETH/USDT 永续日收益验证的命令行入口。

use chrono::{DateTime, NaiveDate, Utc};
use rust_quant::{
    adapters::{freqtrade_report::date_ms, futures_report::load_futures_report},
    domain::daily_target::{
        ShanghaiWindow, CONTRACT, DAILY_TARGET_USDT, DEFAULT_LEVERAGE, SHANGHAI_OFFSET_MS,
    },
};
use std::{env, path::PathBuf, process::ExitCode};

const USAGE: &str = "Usage: validate_daily --from YYYYMMDD --to YYYYMMDD [--leverage N] [--strategy RustEthPerpetual] REPORT.zip|json
Dates are Asia/Shanghai, with an exclusive end date. Default leverage is 200.
Only ETH/USDT perpetual with 5m candles and 1m detail is accepted.
The report timerange ends at the final included minute, one minute before the end date starts.
Exit status: 0 passed in the reported sample, 1 target unmet, 2 invalid evidence or arguments.";

fn local_date(timestamp_ms: i64) -> NaiveDate {
    DateTime::<Utc>::from_timestamp_millis(timestamp_ms + SHANGHAI_OFFSET_MS)
        .expect("a result date comes from a parsed local calendar window")
        .date_naive()
}

fn run() -> Result<ExitCode, String> {
    let mut args = env::args_os().skip(1);
    let mut start_ms = None;
    let mut end_ms = None;
    let mut leverage = DEFAULT_LEVERAGE;
    let mut strategy = "RustEthPerpetual".to_owned();
    let mut path = None;
    while let Some(flag) = args.next() {
        let mut next_text = || {
            args.next()
                .and_then(|arg| arg.into_string().ok())
                .filter(|arg| !arg.is_empty() && !arg.starts_with('-'))
                .ok_or_else(|| format!("{flag:?} requires a value"))
        };
        match flag.to_str() {
            Some("--help" | "-h") => {
                println!("{USAGE}");
                return Ok(ExitCode::SUCCESS);
            }
            Some("--from") => start_ms = Some(date_ms(&next_text()?)?),
            Some("--to") => end_ms = Some(date_ms(&next_text()?)?),
            Some("--strategy") => strategy = next_text()?,
            Some("--leverage") => {
                leverage = next_text()?
                    .parse::<u32>()
                    .ok()
                    .filter(|value| *value > 0)
                    .ok_or("--leverage requires a positive integer")?;
            }
            Some(value) if value.starts_with('-') => {
                return Err(format!("unknown argument {flag:?}"))
            }
            _ if path.is_none() => path = Some(PathBuf::from(flag)),
            _ => return Err(format!("unexpected report argument {flag:?}")),
        }
    }

    let window = ShanghaiWindow::from_calendar_midnight_ms(
        start_ms.ok_or("missing --from")?,
        end_ms.ok_or("missing --to")?,
    )?;
    let report = load_futures_report(&path.ok_or("missing .zip or .json report path")?, &strategy)?;
    let result = report.assess(window, leverage)?;
    println!(
        "{CONTRACT} | {strategy} | requested leverage {leverage}x | historical simulation | exchange {}",
        report.exchange.as_deref().unwrap_or("unknown (no archived configuration)")
    );
    if result.longs + result.shorts > 0 {
        println!("All reported trades used {leverage}x. Broker capability is outside this report.");
    } else {
        println!("No simulated fills. Effective leverage was not observed.");
    }
    if let Some(fallback) = report.funding_fallback {
        println!("Funding fallback rate configured in the report: {fallback}.");
    }
    println!("Asia/Shanghai date | long | short | liquidations | net USDT | daily target");
    for day in &result.days {
        println!(
            "{} | {:4} | {:5} | {:12} | {:+9.4} | {}",
            local_date(day.start_ms),
            day.longs,
            day.shorts,
            day.liquidations,
            day.net,
            if day.meets_target() { "met" } else { "missed" },
        );
    }
    println!(
        "Days >= {DAILY_TARGET_USDT:.0} USDT: {}/{} ({:.1}%) | longest streak: {} days | average net: {:+.4} USDT",
        result.hitting_days,
        result.days.len(),
        100.0 * result.hitting_days as f64 / result.days.len() as f64,
        result.longest_hitting_streak,
        result.average_daily_net,
    );
    println!(
        "Trades: {} long, {} short | liquidations {} | end-of-window force exits {}",
        result.longs, result.shorts, result.liquidations, result.forced_exits,
    );
    println!(
        "Net P&L {:+.4} USDT | ROI {:+.2}% | max drawdown {:.2}% | worst day {}: {:+.4} USDT",
        result.net,
        100.0 * result.roi,
        100.0 * result.drawdown,
        local_date(result.worst_day_start_ms),
        result.worst_day_net,
    );
    println!(
        "Trading fees {:.4} USDT | net funding {:+.4} USDT (both included in P&L)",
        result.trading_fees, result.funding_net,
    );
    if result.passed() {
        println!(
            "PASS  Historical sample met the daily target, both sides traded, no liquidations."
        );
        Ok(ExitCode::SUCCESS)
    } else {
        println!(
            "FAIL  Historical daily target, both-sides coverage, or liquidation criteria unmet."
        );
        Ok(ExitCode::FAILURE)
    }
}

fn main() -> ExitCode {
    run().unwrap_or_else(|error| {
        eprintln!("ERROR {error}\n{USAGE}");
        ExitCode::from(2)
    })
}
