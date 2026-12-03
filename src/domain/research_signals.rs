//! 分钟和十秒级研究信号。候选规则预先固定，所有参数都能从名称和参数表追溯。

use super::indicators::mean;
use super::research_execution::{EntrySide, MinuteBar};

const HISTORY: usize = 32;
const VOLUME_LOOKBACK: usize = 24;
const MAX_TRIGGER_RANGE: f64 = 0.0030;
const MAX_TRIGGER_GAP: f64 = 0.0010;

/// 每个下标对应可执行的一根 K 线。这根 K 线的价格和成交量不参与信号计算。
pub struct SignalVariant {
    pub name: &'static str,
    pub entries: Vec<Option<EntrySide>>,
}

#[derive(Clone, Copy)]
enum Family {
    Momentum {
        horizon: usize,
        impulse: usize,
        minimum_trend: f64,
        minimum_impulse: f64,
        volume_multiple: f64,
    },
    Reversion {
        horizon: usize,
        minimum_excursion: f64,
    },
    Expansion {
        horizon: usize,
        minimum_body_share: f64,
        volume_multiple: f64,
    },
}

// 4 种动量、4 种回归及 4 种区间放量。宽松和严格档分别检验不同成交量或价格要求。
const VARIANTS: [(&str, Family); 12] = [
    ("momentum_06m_broad", momentum(6, 2, 0.00075, 0.00038, 0.85)),
    (
        "momentum_06m_volume",
        momentum(6, 2, 0.00075, 0.00038, 1.25),
    ),
    (
        "momentum_15m_broad",
        momentum(15, 4, 0.00120, 0.00055, 0.85),
    ),
    (
        "momentum_15m_volume",
        momentum(15, 4, 0.00120, 0.00055, 1.25),
    ),
    ("reversion_12m_12bp", reversion(12, 0.0012)),
    ("reversion_12m_20bp", reversion(12, 0.0020)),
    ("reversion_24m_12bp", reversion(24, 0.0012)),
    ("reversion_24m_20bp", reversion(24, 0.0020)),
    ("expansion_08m_broad", expansion(8, 0.55, 0.90)),
    ("expansion_08m_strict", expansion(8, 0.70, 1.20)),
    ("expansion_20m_broad", expansion(20, 0.55, 0.90)),
    ("expansion_20m_strict", expansion(20, 0.70, 1.20)),
];

const fn momentum(
    horizon: usize,
    impulse: usize,
    minimum_trend: f64,
    minimum_impulse: f64,
    volume_multiple: f64,
) -> Family {
    Family::Momentum {
        horizon,
        impulse,
        minimum_trend,
        minimum_impulse,
        volume_multiple,
    }
}

const fn reversion(horizon: usize, minimum_excursion: f64) -> Family {
    Family::Reversion {
        horizon,
        minimum_excursion,
    }
}

const fn expansion(horizon: usize, minimum_body_share: f64, volume_multiple: f64) -> Family {
    Family::Expansion {
        horizon,
        minimum_body_share,
        volume_multiple,
    }
}

/// 先看已经结束的第 `i-1` 分钟，再把信号写到第 `i` 分钟。连续满足同一条件只产生一次信号。
pub fn generate_variants(bars: &[MinuteBar]) -> Vec<SignalVariant> {
    let mut variants: Vec<_> = VARIANTS
        .iter()
        .map(|&(name, _)| SignalVariant {
            name,
            entries: vec![None; bars.len()],
        })
        .collect();
    let mut previous_signal = [None; VARIANTS.len()];
    let mut previous_timestamp = None;
    let mut complete_bars = 0;

    for (closed_index, closed_bar) in bars.iter().take(bars.len().saturating_sub(1)).enumerate() {
        // 出现数据缺口或无效 OHLC 时，从下一根完整 K 线重新累计预热。
        if !valid(closed_bar) {
            complete_bars = 0;
            previous_signal.fill(None);
            previous_timestamp = None;
            continue;
        }
        let consecutive = previous_timestamp
            .is_some_and(|previous| closed_bar.timestamp.checked_sub(previous) == Some(60));
        complete_bars = if consecutive { complete_bars + 1 } else { 1 };
        previous_timestamp = Some(closed_bar.timestamp);
        if complete_bars < HISTORY {
            previous_signal.fill(None);
            continue;
        }

        let history = &bars[closed_index + 1 - HISTORY..=closed_index];
        let view = History::new(history);
        if !view.tradable() {
            previous_signal.fill(None);
            continue;
        }
        for (variant_index, (_, family)) in VARIANTS.iter().enumerate() {
            let candidate = view.evaluate(family);
            if candidate != previous_signal[variant_index] {
                variants[variant_index].entries[closed_index + 1] = candidate;
            }
            previous_signal[variant_index] = candidate;
        }
    }

    variants
}

fn valid(bar: &MinuteBar) -> bool {
    [bar.open, bar.high, bar.low, bar.close]
        .into_iter()
        .all(|price| price.is_finite() && price > 0.0)
        && bar.low <= bar.open.min(bar.close)
        && bar.high >= bar.open.max(bar.close)
        && bar.volume.is_finite()
        && bar.volume >= 0.0
}

struct History<'a> {
    bars: &'a [MinuteBar],
    last: &'a MinuteBar,
    prior: &'a MinuteBar,
    volume_baseline: f64,
}

impl<'a> History<'a> {
    fn new(bars: &'a [MinuteBar]) -> Self {
        let prior = &bars[bars.len() - 2];
        let volume_baseline = mean(
            bars[bars.len() - VOLUME_LOOKBACK - 1..bars.len() - 1]
                .iter()
                .map(|bar| bar.volume),
        );
        Self {
            bars,
            last: &bars[bars.len() - 1],
            prior,
            volume_baseline,
        }
    }

    fn tradable(&self) -> bool {
        self.last.volume > 0.0
            && self.prior.volume > 0.0
            && self.volume_baseline > 0.0
            && (self.last.high - self.last.low) / self.last.open <= MAX_TRIGGER_RANGE
            && displacement(self.last.open, self.prior.close).abs() <= MAX_TRIGGER_GAP
    }

    fn evaluate(&self, policy: &Family) -> Option<EntrySide> {
        match *policy {
            Family::Momentum {
                horizon,
                impulse,
                minimum_trend,
                minimum_impulse,
                volume_multiple,
            } => self.momentum(
                horizon,
                impulse,
                minimum_trend,
                minimum_impulse,
                volume_multiple,
            ),
            Family::Reversion {
                horizon,
                minimum_excursion,
            } => self.reversion(horizon, minimum_excursion),
            Family::Expansion {
                horizon,
                minimum_body_share,
                volume_multiple,
            } => self.range_expansion(horizon, minimum_body_share, volume_multiple),
        }
    }

    fn momentum(
        &self,
        horizon: usize,
        impulse: usize,
        minimum_trend: f64,
        minimum_impulse: f64,
        volume_multiple: f64,
    ) -> Option<EntrySide> {
        let start = self.bars[self.bars.len() - 1 - horizon].close;
        let pivot = self.bars[self.bars.len() - 1 - impulse].close;
        let trend = displacement(self.last.close, start);
        let old_drift = displacement(pivot, start);
        let new_drift = displacement(self.last.close, pivot);
        let side = signed_side(trend);
        if trend.abs() < minimum_trend || self.last.volume < self.volume_baseline * volume_multiple
        {
            return None;
        }
        let impulse_speed = directed(side, new_drift) / impulse as f64;
        // 要求较慢的背景走势与当前脉冲一致，且后段每分钟推进速度明显更快。
        (directed(side, old_drift) > 0.0
            && directed(side, new_drift) >= minimum_impulse
            && directed(side, self.last.close - self.last.open) > 0.0
            && impulse_speed > 1.25 * directed(side, old_drift) / (horizon - impulse) as f64)
            .then_some(side)
    }

    fn reversion(&self, horizon: usize, minimum_excursion: f64) -> Option<EntrySide> {
        // 用急动前的区间估计中枢，排除急动和反转两根，以免信号自己移动参照点。
        let anchor_bars = &self.bars[self.bars.len() - horizon - 2..self.bars.len() - 2];
        let anchor = mean(anchor_bars.iter().map(|bar| bar.close));
        let background_range = mean(
            anchor_bars
                .iter()
                .map(|bar| (bar.high - bar.low) / bar.close),
        );
        let background_drift =
            displacement(anchor_bars.last()?.close, anchor_bars.first()?.close).abs();
        let excursion = displacement(self.prior.close, anchor);
        if background_range > 0.00135
            || background_drift > 0.0008
            || !(minimum_excursion..=0.0045).contains(&excursion.abs())
        {
            return None;
        }

        let side = signed_side(-excursion);
        // 反转至少走出 3bp，且收盘仍距离中枢至少 3bp，避免在大部分回归已经结束时入场。
        (directed(side, displacement(self.last.close, self.prior.close)) >= 0.00030
            && directed(side, displacement(self.last.close, self.last.open)) >= 0.00020
            && directed(side, displacement(anchor, self.last.close)) >= 0.00030
            && self.last.volume >= 0.75 * self.volume_baseline)
            .then_some(side)
    }

    fn range_expansion(
        &self,
        horizon: usize,
        minimum_body_share: f64,
        volume_multiple: f64,
    ) -> Option<EntrySide> {
        let preceding = &self.bars[self.bars.len() - horizon - 1..self.bars.len() - 1];
        let mut high = f64::NEG_INFINITY;
        let mut low = f64::INFINITY;
        for bar in preceding {
            high = high.max(bar.high);
            low = low.min(bar.low);
        }
        let range = self.last.high - self.last.low;
        let body = self.last.close - self.last.open;
        let prior_average_range = mean(preceding.iter().map(|bar| bar.high - bar.low));
        if (high - low) / self.prior.close > 0.0040
            || self.last.volume < volume_multiple * self.volume_baseline
            || range <= 0.0
            || range < 1.15 * prior_average_range
            || body.abs() < minimum_body_share * range
        {
            return None;
        }

        // 收盘真正出边界，且离该方向的极值足够近。穿越一瞬间又回区间的针线不算。
        if body > 0.0
            && displacement(self.last.close, high) >= 0.00006
            && self.last.high - self.last.close <= 0.25 * range
        {
            Some(EntrySide::Long)
        } else if body < 0.0
            && displacement(self.last.close, low) <= -0.00006
            && self.last.close - self.last.low <= 0.25 * range
        {
            Some(EntrySide::Short)
        } else {
            None
        }
    }
}

fn signed_side(change: f64) -> EntrySide {
    if change > 0.0 {
        EntrySide::Long
    } else {
        EntrySide::Short
    }
}

fn directed(side: EntrySide, change: f64) -> f64 {
    match side {
        EntrySide::Long => change,
        EntrySide::Short => -change,
    }
}

fn displacement(value: f64, reference: f64) -> f64 {
    (value - reference) / reference
}

const TEN_SECONDS: i64 = 10;
const BARS_PER_MINUTE: usize = 6;
const MINUTE_SECONDS: i64 = TEN_SECONDS * BARS_PER_MINUTE as i64;

// 以原策略的稳定名称匹配。前缀用于标识同一规则的整分钟对照组。
const MINUTE_REFERENCES: [(&str, &str); 6] = [
    ("momentum_06m_volume", "m1_momentum_06m_volume"),
    ("momentum_15m_broad", "m1_momentum_15m_broad"),
    ("reversion_12m_12bp", "m1_reversion_12m_12bp"),
    ("reversion_24m_20bp", "m1_reversion_24m_20bp"),
    ("expansion_08m_broad", "m1_expansion_08m_broad"),
    ("expansion_20m_broad", "m1_expansion_20m_broad"),
];

#[derive(Clone, Copy)]
enum TenSecondFamily {
    WeightedMomentum {
        horizon: usize,
        minimum_trend: f64,
        volume_multiple: f64,
    },
    Compression {
        horizon: usize,
        volume_multiple: f64,
    },
    Exhaustion {
        horizon: usize,
        minimum_excursion: f64,
    },
}

const TEN_SECOND_RECIPES: [(&str, TenSecondFamily); 6] = [
    (
        "s10_weighted_momentum_90s",
        TenSecondFamily::WeightedMomentum {
            horizon: 9,
            minimum_trend: 0.00038,
            volume_multiple: 1.05,
        },
    ),
    (
        "s10_weighted_momentum_180s",
        TenSecondFamily::WeightedMomentum {
            horizon: 18,
            minimum_trend: 0.00062,
            volume_multiple: 1.15,
        },
    ),
    (
        "s10_compression_60s",
        TenSecondFamily::Compression {
            horizon: 6,
            volume_multiple: 1.20,
        },
    ),
    (
        "s10_compression_100s",
        TenSecondFamily::Compression {
            horizon: 10,
            volume_multiple: 1.35,
        },
    ),
    (
        "s10_exhaustion_120s",
        TenSecondFamily::Exhaustion {
            horizon: 12,
            minimum_excursion: 0.00050,
        },
    ),
    (
        "s10_exhaustion_240s",
        TenSecondFamily::Exhaustion {
            horizon: 24,
            minimum_excursion: 0.00080,
        },
    ),
];

/// 短周期候选与整分钟对照组使用同一批十秒数据。整分钟对照组只在 UTC 分钟边界发信号。
pub fn generate_subminute_variants(bars: &[MinuteBar]) -> Vec<SignalVariant> {
    let mut variants = minute_references(bars);
    variants.extend(ten_second_signals(bars));
    variants
}

/// 在标记价相对平稳、成交价偏离后收窄时尝试反向入场。
/// 每个决策只读取之前三根连续且已收盘的成交和标记 K 线。
pub fn generate_mark_basis_variants(
    bars: &[MinuteBar],
    marks: &[super::research_execution::MarkBar],
) -> Vec<SignalVariant> {
    let configurations = [
        (
            "s10_basis_reclaim_18bp",
            0.0018,
            0.0001,
            0.0009,
            0.0012,
            0.0016,
        ),
        (
            "s10_basis_reclaim_22bp",
            0.0022,
            0.0002,
            0.0008,
            0.0012,
            0.0016,
        ),
        (
            "s10_basis_reclaim_28bp",
            0.0028,
            0.0002,
            0.0007,
            0.0012,
            0.0016,
        ),
        (
            "s10_basis_reclaim_32bp",
            0.0032,
            0.0003,
            0.0006,
            0.0012,
            0.0016,
        ),
        // 快速回归组接受刚出现的偏离，同时要求更明显的成交价折返。
        (
            "s10_basis_fast_18bp",
            0.0018,
            0.0003,
            0.0030,
            0.0002,
            0.00060,
        ),
        (
            "s10_basis_fast_22bp",
            0.0022,
            0.0004,
            0.0040,
            0.0002,
            0.00075,
        ),
    ];
    configurations
        .into_iter()
        .map(
            |(name, min_peak, min_contraction, max_mark_change, min_prior, min_residual)| {
                let mut entries = vec![None; bars.len()];
                if bars.len() == marks.len() {
                    for (i, entry) in entries.iter_mut().enumerate().skip(3) {
                        let trade = &bars[i - 3..i];
                        let mark = &marks[i - 3..i];
                        if trade
                            .iter()
                            .zip(mark)
                            .enumerate()
                            .any(|(offset, (trade, mark))| {
                                trade.timestamp != mark.timestamp
                                    || bars[i].timestamp.checked_sub(trade.timestamp)
                                        != Some((3 - offset as i64) * 10)
                                    || trade.volume <= 0.0
                                    || !trade.close.is_finite()
                                    || trade.close <= 0.0
                                    || !mark.close.is_finite()
                                    || mark.close <= 0.0
                            })
                        {
                            continue;
                        }
                        let last_trade = &trade[2];
                        let band = mark
                            .iter()
                            .map(|value| value.close)
                            .fold((f64::INFINITY, 0.0_f64), |(low, high), price| {
                                (low.min(price), high.max(price))
                            });
                        if band.1 / band.0 - 1.0 > max_mark_change
                            || (last_trade.high - last_trade.low) / last_trade.close > 0.0035
                        {
                            continue;
                        }
                        let basis =
                            [0, 1, 2].map(|index| trade[index].close / mark[index].close - 1.0);
                        let sign = basis[1].signum();
                        if basis[0] * sign >= min_prior
                            && basis[1].abs() >= min_peak
                            && basis[1].abs() > basis[0].abs()
                            && basis[2] * sign >= min_residual
                            && basis[1].abs() - basis[2].abs() >= min_contraction
                            && (trade[2].close - trade[1].close) * sign < 0.0
                        {
                            *entry = Some(if sign > 0.0 {
                                EntrySide::Short
                            } else {
                                EntrySide::Long
                            });
                        }
                    }
                }
                SignalVariant { name, entries }
            },
        )
        .collect()
}

#[cfg(test)]
#[test]
fn basis_signal_uses_only_completed_aligned_bars() {
    use super::research_execution::MarkBar;
    let bars: Vec<_> = [100.15, 100.28, 100.20, 80.0]
        .into_iter()
        .enumerate()
        .map(|(i, close)| MinuteBar {
            timestamp: i as i64 * 10,
            open: close,
            high: close,
            low: close,
            close,
            volume: 1.0,
            funding_rate: 0.0,
        })
        .collect();
    let mut marks: Vec<_> = bars
        .iter()
        .map(|bar| MarkBar {
            timestamp: bar.timestamp,
            open: 100.0,
            high: 100.0,
            low: 100.0,
            close: 100.0,
        })
        .collect();
    let result = generate_mark_basis_variants(&bars, &marks);
    assert_eq!(
        result[0].entries,
        vec![None, None, None, Some(EntrySide::Short)]
    );
    marks[2].timestamp += 10;
    assert!(generate_mark_basis_variants(&bars, &marks)[0].entries[3].is_none());
}

fn minute_references(bars: &[MinuteBar]) -> Vec<SignalVariant> {
    let mut variants: Vec<_> = MINUTE_REFERENCES
        .iter()
        .map(|&(_, name)| SignalVariant {
            name,
            entries: vec![None; bars.len()],
        })
        .collect();
    let mut minutes: Vec<MinuteBar> = Vec::new();
    let mut execution_indices = Vec::new();
    for (start, first) in bars.iter().enumerate() {
        if first.timestamp.rem_euclid(MINUTE_SECONDS) != 0 {
            continue;
        }
        let end = start + BARS_PER_MINUTE;
        let Some(minute) = bars.get(start..end).and_then(aggregate_minute) else {
            continue;
        };
        if minutes
            .last()
            .zip(execution_indices.last())
            .is_some_and(|(previous, &expected)| {
                start != expected
                    || minute.timestamp.checked_sub(previous.timestamp) != Some(MINUTE_SECONDS)
            })
        {
            publish_references(bars, &mut minutes, &execution_indices, &mut variants);
            minutes.clear();
            execution_indices.clear();
        }
        minutes.push(minute);
        execution_indices.push(end);
    }
    publish_references(bars, &mut minutes, &execution_indices, &mut variants);
    variants
}

fn aggregate_minute(bars: &[MinuteBar]) -> Option<MinuteBar> {
    let first = bars.first()?;
    for (offset, bar) in bars.iter().enumerate() {
        if !valid(bar)
            || bar.timestamp.checked_sub(first.timestamp) != Some(offset as i64 * TEN_SECONDS)
        {
            return None;
        }
    }

    // 没有成交的十秒槽只保持时间连续，不能改变实际成交的开高低收。
    let mut trades = bars.iter().filter(|bar| bar.volume > 0.0);
    let Some(first_trade) = trades.next() else {
        let close = bars.last()?.close;
        return Some(MinuteBar {
            timestamp: first.timestamp,
            open: close,
            high: close,
            low: close,
            close,
            volume: 0.0,
            funding_rate: 0.0,
        });
    };
    let mut minute = MinuteBar {
        timestamp: first.timestamp,
        funding_rate: 0.0,
        ..*first_trade
    };
    for bar in trades {
        minute.high = minute.high.max(bar.high);
        minute.low = minute.low.min(bar.low);
        minute.close = bar.close;
        minute.volume += bar.volume;
    }
    minute.volume.is_finite().then_some(minute)
}

fn publish_references(
    bars: &[MinuteBar],
    minutes: &mut Vec<MinuteBar>,
    execution_indices: &[usize],
    output: &mut [SignalVariant],
) {
    if minutes.len() < HISTORY {
        return;
    }
    let last = *minutes.last().expect("the segment has warmed up");
    let Some(next_minute) = last.timestamp.checked_add(MINUTE_SECONDS) else {
        return;
    };
    // 占位只提供最后一个已收盘分钟的输出位置。旧生成器不读取占位的 OHLCV。
    minutes.push(MinuteBar {
        timestamp: next_minute,
        ..last
    });
    let signals = generate_variants(minutes);
    for (reference, &(source, _)) in output.iter_mut().zip(&MINUTE_REFERENCES) {
        let source = signals
            .iter()
            .find(|candidate| candidate.name == source)
            .expect("a minute reference must name an existing strategy");
        for (closed, &index) in execution_indices.iter().enumerate() {
            if bars.get(index).is_some_and(|bar| {
                bar.timestamp.checked_sub(minutes[closed].timestamp) == Some(MINUTE_SECONDS)
            }) {
                reference.entries[index] = source.entries[closed + 1];
            }
        }
    }
}

fn ten_second_signals(bars: &[MinuteBar]) -> Vec<SignalVariant> {
    let mut variants: Vec<_> = TEN_SECOND_RECIPES
        .iter()
        .map(|&(name, _)| SignalVariant {
            name,
            entries: vec![None; bars.len()],
        })
        .collect();
    let mut previous_entries = [None; TEN_SECOND_RECIPES.len()];
    let mut complete = 0;
    for (closed, bar) in bars.iter().take(bars.len().saturating_sub(1)).enumerate() {
        if bar.timestamp.rem_euclid(TEN_SECONDS) != 0 || !valid(bar) {
            complete = 0;
            previous_entries.fill(None);
            continue;
        }
        if closed == 0 || bar.timestamp.checked_sub(bars[closed - 1].timestamp) != Some(TEN_SECONDS)
        {
            complete = 0;
        }
        complete += 1;
        if complete < HISTORY {
            previous_entries.fill(None);
            continue;
        }

        let view = History::new(&bars[closed + 1 - HISTORY..=closed]);
        // 十秒信号使用更窄的波幅与跳空限制，避免在急跳时才追价。
        if !view.tradable()
            || bar.timestamp.checked_add(TEN_SECONDS) != Some(bars[closed + 1].timestamp)
            || (bar.high - bar.low) / bar.open > 0.0015
            || displacement(bar.open, view.prior.close).abs() > 0.00035
        {
            previous_entries.fill(None);
            continue;
        }
        for (index, (_, recipe)) in TEN_SECOND_RECIPES.iter().enumerate() {
            let side = view.evaluate_ten_seconds(recipe);
            if side != previous_entries[index] {
                variants[index].entries[closed + 1] = side;
            }
            previous_entries[index] = side;
        }
    }
    variants
}

impl History<'_> {
    fn evaluate_ten_seconds(&self, recipe: &TenSecondFamily) -> Option<EntrySide> {
        match *recipe {
            TenSecondFamily::WeightedMomentum {
                horizon,
                minimum_trend,
                volume_multiple,
            } => self.weighted_momentum(horizon, minimum_trend, volume_multiple),
            TenSecondFamily::Compression {
                horizon,
                volume_multiple,
            } => self.compression_break(horizon, volume_multiple),
            TenSecondFamily::Exhaustion {
                horizon,
                minimum_excursion,
            } => self.exhaustion(horizon, minimum_excursion),
        }
    }

    fn weighted_momentum(
        &self,
        horizon: usize,
        minimum_trend: f64,
        volume_multiple: f64,
    ) -> Option<EntrySide> {
        let recent = &self.bars[self.bars.len() - horizon - 1..];
        let trend = displacement(self.last.close, recent.first()?.close);
        let side = signed_side(trend);
        if trend.abs() < minimum_trend || self.last.volume < self.volume_baseline * volume_multiple
        {
            return None;
        }

        let mut path = 0.0;
        let mut weighted = 0.0;
        let mut confirmations = 0;
        for (index, pair) in recent.windows(2).enumerate() {
            let change = displacement(pair[1].close, pair[0].close);
            path += change.abs();
            weighted += directed(side, change) * (index + 1) as f64;
            if index + 3 >= horizon && directed(side, change) > 0.0 {
                confirmations += 1;
            }
        }
        // 最近的推进权重更高，还要求净位移占路径长度的一半以上，排除来回抽动。
        (confirmations >= 2
            && trend.abs() >= 0.50 * path
            && weighted / ((horizon + 1) as f64 / 2.0) >= minimum_trend
            && directed(side, self.last.close - self.last.open) > 0.0)
            .then_some(side)
    }

    fn compression_break(&self, horizon: usize, volume_multiple: f64) -> Option<EntrySide> {
        let start = self.bars.len() - horizon - 1;
        let squeezed = &self.bars[start..self.bars.len() - 1];
        let prior = &self.bars[start - 2 * horizon..start];
        let squeezed_range = mean(squeezed.iter().map(|bar| bar.high - bar.low));
        let prior_range = mean(prior.iter().map(|bar| bar.high - bar.low));
        let range = self.last.high - self.last.low;
        let body = self.last.close - self.last.open;
        if squeezed_range > 0.72 * prior_range
            || range < 1.75 * squeezed_range
            || body.abs() < 0.62 * range
            || self.last.volume < volume_multiple * self.volume_baseline
        {
            return None;
        }
        let high = squeezed.iter().map(|bar| bar.high).fold(0.0, f64::max);
        let low = squeezed
            .iter()
            .map(|bar| bar.low)
            .fold(f64::INFINITY, f64::min);
        if (high - low) / self.prior.close > 0.0010 {
            return None;
        }
        // 压缩区本身须窄于前段。突破后收盘靠近波幅端点才确认放量方向。
        if body > 0.0
            && displacement(self.last.close, high) >= 0.00005
            && self.last.high - self.last.close <= 0.22 * range
        {
            Some(EntrySide::Long)
        } else if body < 0.0
            && displacement(self.last.close, low) <= -0.00005
            && self.last.close - self.last.low <= 0.22 * range
        {
            Some(EntrySide::Short)
        } else {
            None
        }
    }

    fn exhaustion(&self, horizon: usize, minimum_excursion: f64) -> Option<EntrySide> {
        let background = &self.bars[self.bars.len() - horizon - 2..self.bars.len() - 2];
        let anchor = mean(background.iter().map(|bar| bar.close));
        let background_range = mean(
            background
                .iter()
                .map(|bar| (bar.high - bar.low) / bar.close),
        );
        let background_drift =
            displacement(background.last()?.close, background.first()?.close).abs();
        if background_range > 0.00055 || background_drift > 0.00060 {
            return None;
        }

        let side = signed_side(displacement(anchor, self.prior.close));
        let extreme = match side {
            EntrySide::Long => self.prior.low,
            EntrySide::Short => self.prior.high,
        };
        let depth = directed(side, displacement(anchor, extreme));
        let wick = directed(side, self.prior.close - extreme);
        // 先出现扎针回收，再用一根已收盘的反向实体确认，且离此前中枢仍有空间。
        ((minimum_excursion..=0.0025).contains(&depth)
            && wick >= 0.25 * (self.prior.high - self.prior.low)
            && directed(side, displacement(self.last.close, self.prior.close)) >= 0.00010
            && directed(side, displacement(self.last.close, self.last.open)) >= 0.00008
            && directed(side, displacement(anchor, self.last.close)) >= 0.00016
            && self.last.volume + self.prior.volume >= 1.65 * self.volume_baseline)
            .then_some(side)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    const TRIGGER: usize = 42;
    const EXECUTE: usize = TRIGGER + 1;

    fn bars(closes: &[f64]) -> Vec<MinuteBar> {
        closes
            .iter()
            .enumerate()
            .map(|(index, &close)| {
                let open = closes[index.saturating_sub(1)];
                MinuteBar {
                    timestamp: 1_700_000_040 + index as i64 * 60,
                    open,
                    high: open.max(close) + 0.15,
                    low: open.min(close) - 0.15,
                    close,
                    volume: if index == TRIGGER { 135.0 } else { 100.0 },
                    funding_rate: 0.0,
                }
            })
            .collect()
    }

    fn trend_fixture() -> Vec<f64> {
        let mut closes = vec![2000.0; 75];
        closes[39..=43].copy_from_slice(&[2000.4, 2000.6, 2000.9, 2002.8, 2003.0]);
        closes[44..].fill(2003.0);
        closes
    }

    fn entry(variants: &[SignalVariant], name: &str, index: usize) -> Option<EntrySide> {
        variants
            .iter()
            .find(|variant| variant.name == name)
            .unwrap()
            .entries[index]
    }

    #[test]
    fn momentum_and_range_expansion_are_mirrored_and_execute_one_bar_later() {
        let mut closes = trend_fixture();
        for side in [EntrySide::Long, EntrySide::Short] {
            let variants = generate_variants(&bars(&closes));
            for name in ["momentum_06m_volume", "expansion_20m_strict"] {
                assert_eq!(entry(&variants, name, TRIGGER), None);
                assert_eq!(entry(&variants, name, EXECUTE), Some(side));
                assert_eq!(entry(&variants, name, EXECUTE + 1), None);
            }
            for close in &mut closes {
                *close = 4000.0 - *close;
            }
        }
    }

    #[test]
    fn reversion_requires_an_excursion_and_a_completed_bounce() {
        let mut closes = vec![2000.0; 75];
        closes[TRIGGER - 1] = 1996.8;
        closes[TRIGGER..].fill(1997.65);
        for side in [EntrySide::Long, EntrySide::Short] {
            let variants = generate_variants(&bars(&closes));
            assert_eq!(entry(&variants, "reversion_12m_12bp", TRIGGER), None);
            assert_eq!(entry(&variants, "reversion_12m_12bp", EXECUTE), Some(side));
            assert_eq!(entry(&variants, "reversion_24m_20bp", EXECUTE), None);
            for close in &mut closes {
                *close = 4000.0 - *close;
            }
        }
    }

    #[test]
    fn execution_candle_and_future_prices_cannot_change_an_earlier_signal() {
        let mut candles = bars(&trend_fixture());
        let expected = generate_variants(&candles);
        for bar in &mut candles[EXECUTE..] {
            bar.close = f64::NAN;
        }
        let changed = generate_variants(&candles);
        let prefix = generate_variants(&candles[..=EXECUTE]);
        for ((expected, changed), prefix) in expected.iter().zip(changed).zip(prefix) {
            assert_eq!(changed.entries[..=EXECUTE], expected.entries[..=EXECUTE]);
            assert_eq!(prefix.entries, expected.entries[..=EXECUTE]);
        }
    }

    #[test]
    fn history_is_rewarmed_after_a_data_gap() {
        let mut candles = bars(&trend_fixture());
        for bar in &mut candles[12..] {
            bar.timestamp += 60;
        }
        let variants = generate_variants(&candles);
        assert!(variants
            .iter()
            .all(|variant| variant.entries[..=EXECUTE].iter().all(Option::is_none)));
    }

    fn as_ten_seconds(minutes: &[MinuteBar]) -> Vec<MinuteBar> {
        let mut result = Vec::new();
        for minute in minutes {
            let delta = (minute.close - minute.open) / BARS_PER_MINUTE as f64;
            for index in 0..BARS_PER_MINUTE {
                let open = minute.open + index as f64 * delta;
                let close = if index + 1 == BARS_PER_MINUTE {
                    minute.close
                } else {
                    open + delta
                };
                result.push(MinuteBar {
                    timestamp: minute.timestamp + index as i64 * TEN_SECONDS,
                    open,
                    high: if index == 0 {
                        minute.high
                    } else {
                        open.max(close)
                    },
                    low: if index == 0 {
                        minute.low
                    } else {
                        open.min(close)
                    },
                    close,
                    volume: minute.volume / BARS_PER_MINUTE as f64,
                    funding_rate: 0.0,
                });
            }
        }
        result
    }

    #[test]
    fn resampled_minute_rules_match_only_at_next_utc_boundary() {
        let minutes = bars(&trend_fixture());
        let ten_seconds = as_ten_seconds(&minutes);
        let completed = generate_subminute_variants(&ten_seconds);
        let direct = generate_variants(&minutes);
        for &(source, name) in &MINUTE_REFERENCES {
            for index in 0..ten_seconds.len() {
                let expected = if index % BARS_PER_MINUTE == 0 {
                    entry(&direct, source, index / BARS_PER_MINUTE)
                } else {
                    None
                };
                assert_eq!(entry(&completed, name, index), expected);
            }
        }
        let execute = EXECUTE * BARS_PER_MINUTE;
        assert_eq!(
            entry(&completed, "m1_expansion_20m_broad", execute),
            Some(EntrySide::Long)
        );

        // 下一整分只存在刚开始的首根十秒 K 线，也应保留来自上一完整分钟的信号。
        let mut prefix = ten_seconds[..=execute].to_vec();
        prefix[execute].close = f64::NAN;
        let truncated = generate_subminute_variants(&prefix);
        assert_eq!(
            entry(&truncated, "m1_expansion_20m_broad", execute),
            Some(EntrySide::Long)
        );
    }

    #[test]
    fn incomplete_minute_breaks_reference_warmup() {
        let mut ten_seconds = as_ten_seconds(&bars(&trend_fixture()));
        ten_seconds.remove(18 * BARS_PER_MINUTE + 3);
        let generated = generate_subminute_variants(&ten_seconds);
        assert_eq!(
            entry(
                &generated,
                "m1_expansion_20m_broad",
                EXECUTE * BARS_PER_MINUTE - 1
            ),
            None
        );
    }

    #[test]
    fn inactive_ten_second_slots_do_not_change_traded_minute_ohlc() {
        let mut candles = as_ten_seconds(&bars(&[2000.0]));
        candles[0].volume = 0.0;
        candles[0].open = 1970.0;
        candles[0].low = 1960.0;
        candles[5].volume = 0.0;
        candles[5].high = 2100.0;
        candles[5].close = 2050.0;
        let aggregate = aggregate_minute(&candles).unwrap();
        assert_eq!(aggregate.timestamp, candles[0].timestamp);
        assert_eq!(aggregate.open, 2000.0);
        assert_eq!(aggregate.high, 2000.0);
        assert_eq!(aggregate.low, 2000.0);
        assert_eq!(aggregate.close, 2000.0);
        assert_eq!(
            aggregate.volume,
            candles[1..5].iter().map(|bar| bar.volume).sum::<f64>()
        );

        for bar in &mut candles {
            bar.volume = 0.0;
        }
        let inactive = aggregate_minute(&candles).unwrap();
        assert_eq!(
            [inactive.open, inactive.high, inactive.low, inactive.close],
            [2050.0; 4]
        );
        assert_eq!(inactive.volume, 0.0);
    }

    fn native_ten_seconds(closes: &[f64]) -> Vec<MinuteBar> {
        let mut candles = bars(closes);
        let origin = candles[0].timestamp;
        for (index, bar) in candles.iter_mut().enumerate() {
            bar.timestamp = origin + index as i64 * TEN_SECONDS;
        }
        candles
    }

    #[test]
    fn native_ten_second_momentum_is_causal_and_rewarms_on_out_of_order_data() {
        let signal = "s10_weighted_momentum_90s";
        let mut candles = native_ten_seconds(&trend_fixture());
        let generated = generate_subminute_variants(&candles);
        assert_eq!(entry(&generated, signal, TRIGGER), None);
        assert_eq!(entry(&generated, signal, EXECUTE), Some(EntrySide::Long));
        candles[EXECUTE].close = f64::NAN;
        let prefix = generate_subminute_variants(&candles[..=EXECUTE]);
        assert_eq!(entry(&prefix, signal, EXECUTE), Some(EntrySide::Long));

        let mut candles = native_ten_seconds(&trend_fixture());
        candles[22].timestamp = candles[21].timestamp;
        let out_of_order = generate_subminute_variants(&candles);
        assert_eq!(entry(&out_of_order, signal, EXECUTE), None);
    }

    #[test]
    fn compression_and_exhaustion_confirm_long_and_short() {
        for side in [EntrySide::Long, EntrySide::Short] {
            let mut closes = vec![2000.0; 75];
            closes[TRIGGER..].fill(2000.0 + directed(side, 1.30));
            let mut candles = native_ten_seconds(&closes);
            for bar in &mut candles[TRIGGER - 10..TRIGGER] {
                bar.high = 2000.05;
                bar.low = 1999.95;
            }
            let compressed = generate_subminute_variants(&candles);
            assert_eq!(
                entry(&compressed, "s10_compression_60s", EXECUTE),
                Some(side)
            );

            let mut closes = vec![2000.0; 75];
            closes[TRIGGER - 1] = 2000.0 - directed(side, 1.00);
            closes[TRIGGER..].fill(2000.0 - directed(side, 0.70));
            let mut candles = native_ten_seconds(&closes);
            match side {
                EntrySide::Long => candles[TRIGGER - 1].low = 1997.60,
                EntrySide::Short => candles[TRIGGER - 1].high = 2002.40,
            }
            let exhausted = generate_subminute_variants(&candles);
            assert_eq!(
                entry(&exhausted, "s10_exhaustion_120s", EXECUTE),
                Some(side)
            );
        }
    }
}
