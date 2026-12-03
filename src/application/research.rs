//! 将固定策略参数网格逐一放在开发窗口中做基准和交易成本压力测试。

use crate::domain::{
    daily_target::DAILY_TARGET_USDT,
    research_execution::{
        simulate_with_marks, Evaluation, IntrabarStopOrder, MarkBar, MinuteBar, Model,
    },
    research_signals::{
        generate_mark_basis_variants, generate_subminute_variants, generate_variants,
    },
};

const ENTRY_BPS: [u16; 4] = [0, 3, 6, 10];
const STOP_BPS: [u16; 3] = [8, 12, 16];
const TARGET_BPS: [u16; 3] = [25, 45, 75];
const HOLD_MINUTES: [i64; 3] = [20, 60, 120];
const EXTENDED_TARGET_BPS: [u16; 6] = [25, 45, 75, 120, 250, 600];
const EXTENDED_HOLD_MINUTES: [i64; 5] = [20, 60, 120, 360, 720];
const BASE_COSTS: (f64, f64) = (0.00075, 0.00015);
const STRESS_COSTS: (f64, f64) = (0.001, 0.00030);

#[derive(Clone, Copy, PartialEq, Eq)]
pub enum Profile {
    Standard,
    FeeFree,
    StopFirst,
    Combined,
    PassiveFees,
}

impl Profile {
    pub fn label(self) -> &'static str {
        match self {
            Self::Standard => "standard",
            Self::FeeFree => "fee-free",
            Self::StopFirst => "stop-first",
            Self::Combined => "combined",
            Self::PassiveFees => "passive-fees",
        }
    }

    pub fn description(self) -> &'static str {
        match self {
            Self::Standard => "Standard: 0.075% / 0.10% fee per side, 1.5 / 3 bp slippage, conservative intrabar order",
            Self::FeeFree => "Diagnostic: zero fees and zero slippage, conservative intrabar order",
            Self::StopFirst => "Diagnostic: standard fees and slippage, prompt intrabar stops",
            Self::Combined => "Diagnostic: zero fees and zero slippage, prompt intrabar stops",
            Self::PassiveFees => "Diagnostic: 0.02% assumed fee for resting fills, other fills use standard fees and slippage, prompt intrabar stops",
        }
    }

    fn assumptions(self, stress: bool) -> ((f64, f64), IntrabarStopOrder) {
        let costs = match self {
            Self::FeeFree | Self::Combined => (0.0, 0.0),
            _ if stress => STRESS_COSTS,
            _ => BASE_COSTS,
        };
        let order = match self {
            Self::StopFirst | Self::Combined | Self::PassiveFees => IntrabarStopOrder::StopFirst,
            _ => IntrabarStopOrder::Conservative,
        };
        (costs, order)
    }
}

pub struct Window {
    pub start: i64,
    pub end: i64,
    pub bars: Vec<MinuteBar>,
    pub marks: Option<Vec<MarkBar>>,
}

#[derive(Clone, Copy)]
pub struct Candidate {
    pub id: usize,
    pub name: &'static str,
    pub entry_bps: u16,
    pub stop_bps: u16,
    pub target_bps: u16,
    pub hold_minutes: i64,
}

impl Candidate {
    pub fn passive_order_seconds(self, bar_seconds: i64) -> i64 {
        if self.name.starts_with("m1_") {
            60
        } else {
            bar_seconds
        }
    }

    fn model(self, profile: Profile, stress: bool, bar_seconds: i64) -> Model {
        let ((fee_each_side, slippage), intrabar_stop_order) = profile.assumptions(stress);
        Model {
            bar_seconds,
            passive_order_seconds: Some(self.passive_order_seconds(bar_seconds)),
            entry_offset: f64::from(self.entry_bps) / 10_000.0,
            stop_fraction: f64::from(self.stop_bps) / 10_000.0,
            target_fraction: f64::from(self.target_bps) / 10_000.0,
            max_hold_minutes: self.hold_minutes,
            fee_each_side,
            passive_fee_each_side: (profile == Profile::PassiveFees).then_some(0.00020),
            slippage,
            cooldown_minutes: 10,
            intrabar_stop_order,
        }
    }
}

pub struct ScenarioScore {
    pub days: usize,
    pub target_days: usize,
    pub positive_days: usize,
    pub positive_windows: usize,
    pub trades: usize,
    pub liquidations: usize,
    pub net: f64,
    pub fees: f64,
    pub funding: f64,
    pub max_drawdown: f64,
    pub best_day: f64,
    pub worst_window_daily_net: f64,
    both_sides_in_every_window: bool,
}

impl ScenarioScore {
    fn new() -> Self {
        Self {
            days: 0,
            target_days: 0,
            positive_days: 0,
            positive_windows: 0,
            trades: 0,
            liquidations: 0,
            net: 0.0,
            fees: 0.0,
            funding: 0.0,
            max_drawdown: 0.0,
            best_day: f64::NEG_INFINITY,
            worst_window_daily_net: f64::INFINITY,
            both_sides_in_every_window: true,
        }
    }

    fn record(&mut self, result: Evaluation) {
        let days = result.daily.len();
        self.days += days;
        self.positive_windows += usize::from(result.net > 0.0);
        self.trades += result.trades;
        self.liquidations += result.liquidations;
        self.net += result.net;
        self.fees += result.fees;
        self.funding += result.funding;
        self.max_drawdown = self.max_drawdown.max(result.max_drawdown);
        self.worst_window_daily_net = self.worst_window_daily_net.min(result.net / days as f64);
        self.both_sides_in_every_window &= result.longs > 0 && result.shorts > 0;
        for day in result.daily {
            self.target_days += usize::from(day.net >= DAILY_TARGET_USDT);
            self.positive_days += usize::from(day.net > 0.0);
            self.best_day = self.best_day.max(day.net);
        }
    }

    pub fn passes(&self) -> bool {
        self.days > 0
            && self.target_days == self.days
            && self.both_sides_in_every_window
            && self.liquidations == 0
    }
}

pub struct CandidateScore {
    pub candidate: Candidate,
    pub base: ScenarioScore,
    pub stress: ScenarioScore,
    profile: Profile,
}

impl CandidateScore {
    pub fn passes(&self) -> bool {
        self.profile == Profile::Standard && self.base.passes() && self.stress.passes()
    }
}

pub fn sweep(
    windows: &[Window],
    locked: Option<usize>,
    profile: Profile,
    extended_horizons: bool,
    bar_seconds: i64,
    signal_prefix: Option<&str>,
) -> Result<Vec<CandidateScore>, String> {
    let generate = match bar_seconds {
        10 => generate_subminute_variants,
        60 => generate_variants,
        _ => return Err("research bars must be 10 or 60 seconds".into()),
    };
    let prepared = windows
        .iter()
        .map(|window| {
            let mut variants = generate(&window.bars);
            if bar_seconds == 10 {
                if let Some(marks) = &window.marks {
                    variants.extend(generate_mark_basis_variants(&window.bars, marks));
                }
            }
            variants
        })
        .collect::<Vec<_>>();
    let variants = prepared
        .first()
        .ok_or("at least one complete research window is required")?;
    let mut scores = Vec::new();
    let mut id = 0;
    // 同一名义仓位下，延长持仓和扩大止盈范围是独立的开发实验。
    let (targets, holding_times): (&[u16], &[i64]) = if extended_horizons {
        (&EXTENDED_TARGET_BPS, &EXTENDED_HOLD_MINUTES)
    } else {
        (&TARGET_BPS, &HOLD_MINUTES)
    };
    for (variant_index, variant) in variants.iter().enumerate() {
        for entry_bps in ENTRY_BPS {
            for stop_bps in STOP_BPS {
                for &target_bps in targets {
                    for &hold_minutes in holding_times {
                        id += 1;
                        if locked.is_some_and(|wanted| wanted != id)
                            || signal_prefix.is_some_and(|prefix| !variant.name.starts_with(prefix))
                        {
                            continue;
                        }
                        let candidate = Candidate {
                            id,
                            name: variant.name,
                            entry_bps,
                            stop_bps,
                            target_bps,
                            hold_minutes,
                        };
                        let mut base = ScenarioScore::new();
                        let mut stress = ScenarioScore::new();
                        // 钱包在窗口之间重置。排名看最差窗口，避免长窗口掩盖逆风行情。
                        for (window, signals) in windows.iter().zip(&prepared) {
                            let entries = &signals[variant_index].entries;
                            base.record(simulate_with_marks(
                                &window.bars,
                                entries,
                                window.start,
                                window.end,
                                candidate.model(profile, false, bar_seconds),
                                window.marks.as_deref(),
                            )?);
                            stress.record(simulate_with_marks(
                                &window.bars,
                                entries,
                                window.start,
                                window.end,
                                candidate.model(profile, true, bar_seconds),
                                window.marks.as_deref(),
                            )?);
                        }
                        scores.push(CandidateScore {
                            candidate,
                            base,
                            stress,
                            profile,
                        });
                    }
                }
            }
        }
    }
    if scores.is_empty() {
        return Err(format!(
            "no candidate matched the filters (ID range: 1..={id})"
        ));
    }
    scores.sort_by(|left, right| {
        right
            .passes()
            .cmp(&left.passes())
            .then_with(|| right.stress.target_days.cmp(&left.stress.target_days))
            .then_with(|| {
                right
                    .stress
                    .worst_window_daily_net
                    .total_cmp(&left.stress.worst_window_daily_net)
            })
            .then_with(|| right.stress.net.total_cmp(&left.stress.net))
    });
    Ok(scores)
}
