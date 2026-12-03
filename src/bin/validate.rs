//! 验证入口只处理参数、报告加载和终端输出，财务规则由领域层执行。

use rust_quant::{
    adapters::freqtrade_report::{date_ms, load_report},
    application::validation::{validate, WindowRuns},
    domain::validation::{Period, RunMetrics, Scenario},
};
use std::{env, path::PathBuf, process::ExitCode};

const USAGE: &str =
    "Usage: validate [--strategy RustTrend] --window YYYYMMDD-YYYYMMDD BASE STRESS [--window ...]
BASE and STRESS are Freqtrade backtest ZIP archives or extracted result JSON files.
Windows are UTC. Exit status: 0 passed, 1 failed thresholds, 2 invalid input.";

struct Files {
    label: String,
    period: Period,
    baseline: PathBuf,
    stress: PathBuf,
}

fn print_run(role: Scenario, currency: &str, metrics: &RunMetrics) {
    let fee = metrics
        .fee
        .map_or("unknown".to_owned(), |fee| format!("{:.3}%", fee * 100.0));
    println!(
        "  {:<8} {:>4} trades | P&L {:+.4} {} ({:+.2}%) | PF {:.3} | DD {:.2}% | fee/side {}",
        role.name(),
        metrics.trade_count,
        metrics.profit_abs,
        currency,
        metrics.profit_ratio * 100.0,
        metrics.profit_factor,
        metrics.drawdown * 100.0,
        fee
    );
}

fn run() -> Result<ExitCode, String> {
    let mut args = env::args_os().skip(1);
    let mut strategy = "RustTrend".to_owned();
    let mut windows = Vec::new();
    while let Some(flag) = args.next() {
        match flag.to_str() {
            Some("--help" | "-h") => {
                println!("{USAGE}");
                return Ok(ExitCode::SUCCESS);
            }
            Some("--strategy") => {
                strategy = args
                    .next()
                    .and_then(|arg| arg.into_string().ok())
                    .filter(|name| !name.is_empty() && !name.starts_with('-'))
                    .ok_or("--strategy requires a name")?;
            }
            Some("--window") => {
                let label = args
                    .next()
                    .and_then(|arg| arg.into_string().ok())
                    .ok_or("--window requires YYYYMMDD-YYYYMMDD BASE STRESS")?;
                let (start, end) = label
                    .split_once('-')
                    .ok_or_else(|| format!("expected a bounded window, got {label:?}"))?;
                let period = Period::new(date_ms(start)?, date_ms(end)?)?;
                let baseline = args
                    .next()
                    .map(PathBuf::from)
                    .ok_or("missing baseline report")?;
                let stress = args
                    .next()
                    .map(PathBuf::from)
                    .ok_or("missing stress report")?;
                windows.push(Files {
                    label,
                    period,
                    baseline,
                    stress,
                });
            }
            _ => return Err(format!("unknown argument {flag:?}")),
        }
    }
    if windows.is_empty() {
        return Err("provide at least one --window".into());
    }
    windows.sort_by_key(|window| window.period.start_ms);
    let outcome = validate(windows.into_iter().map(|files| {
        Ok(WindowRuns {
            label: files.label,
            period: files.period,
            baseline: load_report(&files.baseline, &strategy)?,
            stress: load_report(&files.stress, &strategy)?,
        })
    }))?;
    if outcome.assessments.len() < outcome.minimum_windows {
        println!(
            "Require at least {} distinct windows.",
            outcome.minimum_windows
        );
    }
    for assessment in &outcome.assessments {
        println!(
            "{} UTC | market change {:+.2}%",
            assessment.label,
            assessment.market_change * 100.0
        );
        print_run(
            Scenario::Baseline,
            &assessment.stake_currency,
            &assessment.baseline,
        );
        print_run(
            Scenario::Stress,
            &assessment.stake_currency,
            &assessment.stress,
        );
        if assessment.failures.is_empty() {
            println!("  PASS");
        }
        for failure in &assessment.failures {
            println!("  FAIL {failure}");
        }
    }
    if outcome.passed() {
        println!("PASS  Historical validation thresholds met.");
        Ok(ExitCode::SUCCESS)
    } else {
        println!("FAIL  Historical validation thresholds unmet.");
        Ok(ExitCode::FAILURE)
    }
}

fn main() -> ExitCode {
    run().unwrap_or_else(|error| {
        eprintln!("ERROR {error}\n{USAGE}");
        ExitCode::from(2)
    })
}
