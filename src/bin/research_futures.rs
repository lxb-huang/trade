//! 候选筛选命令行。真实成交建模和参数筛选分别在领域层与应用层。

use rust_quant::{
    adapters::{freqtrade_report::date_ms, research_csv::read_market_data},
    application::research::{sweep, CandidateScore, Profile, ScenarioScore, Window},
    domain::daily_target::{ShanghaiWindow, DAILY_TARGET_USDT},
};
use std::{
    env,
    fs::{self, OpenOptions},
    io::{BufWriter, Write},
    path::{Path, PathBuf},
    process::ExitCode,
};

const USAGE: &str = "Usage: research_futures --window CSV FROM TO [--window CSV FROM TO ...] --output RESULTS.csv [--bar-seconds 10|60] [--candidate ID] [--signal-prefix PREFIX] [--extended-horizons] [--diagnostic fee-free|stop-first|combined|passive-fees]
Dates use Asia/Shanghai YYYYMMDD and exclude TO. A grid sweep requires at least two non-overlapping windows.
--candidate runs only an ID from the same grid. Diagnostics cannot qualify a strategy for holdout.
Exit status: 0 qualified, 1 target unmet, 2 invalid input.";

fn row(file: &mut impl Write, score: &ScenarioScore) -> std::io::Result<()> {
    write!(
        file,
        ",{},{},{},{},{},{:.6},{:.6},{:.6},{:.6},{:.6},{:.6}",
        score.target_days,
        score.positive_days,
        score.positive_windows,
        score.trades,
        score.liquidations,
        score.net,
        score.fees,
        score.funding,
        score.max_drawdown,
        score.best_day,
        score.worst_window_daily_net
    )
}

fn export(
    path: &Path,
    scores: &[CandidateScore],
    profile: Profile,
    extended: bool,
    bar_seconds: i64,
    mark_source: &str,
) -> std::io::Result<()> {
    let profile_label = if extended {
        format!("{}-extended", profile.label())
    } else {
        profile.label().to_owned()
    };
    if let Some(parent) = path
        .parent()
        .filter(|parent| !parent.as_os_str().is_empty())
    {
        fs::create_dir_all(parent)?;
    }
    let file = OpenOptions::new().write(true).create_new(true).open(path)?;
    let mut file = BufWriter::new(file);
    write!(
        file,
        "profile,bar_seconds,passive_order_seconds,liquidation_source,id,signal,entry_bps,stop_bps,target_bps,hold_minutes,days,qualified"
    )?;
    for cost in ["base", "stress"] {
        for metric in [
            "target_days",
            "positive_days",
            "positive_windows",
            "trades",
            "liquidations",
            "net_usdt",
            "fees_usdt",
            "funding_usdt",
            "max_drawdown_ratio",
            "best_day_usdt",
            "worst_window_daily_net_usdt",
        ] {
            write!(file, ",{cost}_{metric}")?;
        }
    }
    writeln!(file)?;
    for score in scores {
        let candidate = score.candidate;
        write!(
            file,
            "{},{},{},{},{},{},{},{},{},{},{},{}",
            profile_label,
            bar_seconds,
            candidate.passive_order_seconds(bar_seconds),
            mark_source,
            candidate.id,
            candidate.name,
            candidate.entry_bps,
            candidate.stop_bps,
            candidate.target_bps,
            candidate.hold_minutes,
            score.base.days,
            score.passes()
        )?;
        row(&mut file, &score.base)?;
        row(&mut file, &score.stress)?;
        writeln!(file)?;
    }
    file.flush()
}

fn run() -> Result<ExitCode, String> {
    let mut args = env::args_os().skip(1);
    let mut windows = Vec::new();
    let mut output = None;
    let mut locked = None;
    let mut profile = Profile::Standard;
    let mut extended = false;
    let mut bar_seconds = None;
    let mut signal_prefix = None;
    while let Some(flag) = args.next() {
        match flag.to_str() {
            Some("--help" | "-h") => {
                println!("{USAGE}");
                return Ok(ExitCode::SUCCESS);
            }
            Some("--window") => {
                let path = PathBuf::from(args.next().ok_or("--window needs CSV FROM TO")?);
                let mut read_date = || -> Result<i64, String> {
                    let date = args
                        .next()
                        .and_then(|value| value.into_string().ok())
                        .ok_or("--window needs FROM and TO")?;
                    date_ms(&date)
                };
                let period =
                    ShanghaiWindow::from_calendar_midnight_ms(read_date()?, read_date()?)?.period();
                let market = read_market_data(&path)?;
                windows.push(Window {
                    start: period.start_ms / 1000,
                    end: period.end_ms / 1000,
                    bars: market.bars,
                    marks: market.marks,
                });
            }
            Some("--output") if output.is_none() => output = args.next().map(PathBuf::from),
            Some("--candidate") if locked.is_none() => {
                locked = Some(
                    args.next()
                        .and_then(|value| value.into_string().ok())
                        .and_then(|id| id.parse::<usize>().ok())
                        .filter(|id| *id > 0)
                        .ok_or("--candidate requires a positive ID")?,
                );
            }
            Some("--diagnostic") if profile == Profile::Standard => {
                profile =
                    match args.next().as_deref().and_then(|value| value.to_str()) {
                        Some("fee-free") => Profile::FeeFree,
                        Some("stop-first") => Profile::StopFirst,
                        Some("combined") => Profile::Combined,
                        Some("passive-fees") => Profile::PassiveFees,
                        _ => return Err(
                            "--diagnostic requires fee-free, stop-first, combined or passive-fees"
                                .into(),
                        ),
                    };
            }
            Some("--extended-horizons") if !extended => extended = true,
            Some("--signal-prefix") if signal_prefix.is_none() => {
                signal_prefix = Some(
                    args.next()
                        .and_then(|value| value.into_string().ok())
                        .filter(|prefix| !prefix.is_empty() && !prefix.starts_with('-'))
                        .ok_or("--signal-prefix requires a nonempty prefix")?,
                );
            }
            Some("--bar-seconds") if bar_seconds.is_none() => {
                bar_seconds = Some(
                    match args.next().as_deref().and_then(|value| value.to_str()) {
                        Some("10") => 10,
                        Some("60") => 60,
                        _ => return Err("--bar-seconds requires 10 or 60".into()),
                    },
                );
            }
            _ => return Err(format!("unexpected argument {flag:?}")),
        }
    }
    let output = output.ok_or("missing --output")?;
    windows.sort_by_key(|window| window.start);
    if windows.len() < if locked.is_some() { 1 } else { 2 }
        || windows.windows(2).any(|pair| pair[0].end > pair[1].start)
    {
        return Err("provide complete non-overlapping windows".into());
    }
    let bar_seconds = bar_seconds.unwrap_or(60);
    let marks = windows[0].marks.is_some();
    if windows.iter().any(|window| window.marks.is_some() != marks) {
        return Err(
            "choose either mark prices or trade prices consistently across all windows".into(),
        );
    }
    let mark_source = if marks {
        "published_marks"
    } else {
        "trade_price_proxy"
    };
    let scores = sweep(
        &windows,
        locked,
        profile,
        extended,
        bar_seconds,
        signal_prefix.as_deref(),
    )?;
    export(
        &output,
        &scores,
        profile,
        extended,
        bar_seconds,
        mark_source,
    )
    .map_err(|error| format!("{}: {error}", output.display()))?;
    let qualified = scores.iter().filter(|score| score.passes()).count();
    let stress_positive = scores
        .iter()
        .filter(|score| score.stress.positive_windows == windows.len())
        .count();
    let all_days_positive = scores
        .iter()
        .filter(|score| score.stress.positive_days == score.stress.days)
        .count();
    let base_best = scores
        .iter()
        .map(|score| score.base.best_day)
        .fold(f64::NEG_INFINITY, f64::max);
    let stress_best = scores
        .iter()
        .map(|score| score.stress.best_day)
        .fold(f64::NEG_INFINITY, f64::max);
    println!("ETH/USDT perpetual | 200x isolated | 1,000 USDT wallet | 20 USDT fixed margin");
    println!("Execution bars: {bar_seconds} seconds");
    println!("Liquidation source: {mark_source}");
    println!("{}", profile.description());
    if extended {
        println!("Extended grid: targets up to 600 bp and holding times up to 720 minutes");
    }
    println!(
        "{} combinations, {} windows, {} complete Shanghai days per combination",
        scores.len(),
        windows.len(),
        scores[0].base.days
    );
    println!(
        "Qualified at {DAILY_TARGET_USDT:.0} USDT every day: {qualified}/{}",
        scores.len()
    );
    println!("Stress net positive in every window: {stress_positive}; stress net positive every day: {all_days_positive}");
    println!("Largest realized day across the grid: baseline {base_best:+.4} USDT, stress {stress_best:+.4} USDT");
    println!("Top by stressed daily target count and worst-window average:");
    for score in scores.iter().take(5) {
        let candidate = score.candidate;
        println!("#{} {} | entry/stop/target {}/{}/{} bp | hold {}m | base net {:+.2} | stress net {:+.2} | stress target days {}/{} | worst-window stress net/day {:+.2} USDT",
                 candidate.id, candidate.name, candidate.entry_bps, candidate.stop_bps, candidate.target_bps,
                 candidate.hold_minutes, score.base.net, score.stress.net, score.stress.target_days,
                 score.stress.days, score.stress.worst_window_daily_net);
    }
    println!("Saved {}", output.display());
    Ok(if qualified > 0 {
        ExitCode::SUCCESS
    } else {
        ExitCode::FAILURE
    })
}

fn main() -> ExitCode {
    run().unwrap_or_else(|error| {
        eprintln!("ERROR {error}\n{USAGE}");
        ExitCode::from(2)
    })
}
