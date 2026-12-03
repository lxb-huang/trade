//! ETH 永续趋势回踩策略。以已收盘的 5 分钟 K 线为输入，等待快均线被收复后入场。

use super::{
    indicators::{average_true_range, mean},
    market::Candle,
};

/// 完整计算一条信号所需的 K 线数，含当前 K 线。
pub const WARMUP_CANDLES: usize = 96;
const FAST_PERIOD: usize = 24;
const SLOPE_LOOKBACK: usize = 6;
const PULLBACK_LOOKBACK: usize = 5;
const TREND_CONTEXT_LOOKBACK: usize = 12;
const VOLUME_PERIOD: usize = 20;
const ATR_PERIOD: usize = 14;

const MIN_TREND_SEPARATION: f64 = 0.0008;
const MIN_FAST_SLOPE: f64 = 0.0002;
const MIN_PRIOR_EXTENSION: f64 = 0.0006;
const MIN_PULLBACK_DEPTH: f64 = 0.0002;
const MAX_PULLBACK_DEPTH: f64 = 0.0035;
const MIN_RECLAIM: f64 = 0.00012;
const MAX_RECLAIM: f64 = 0.0018;
const EXIT_BUFFER: f64 = 0.0010;
const MIN_VOLUME_RATIO: f64 = 0.85;
const MAX_ATR_RATIO: f64 = 0.0035;
const MAX_RANGE_RATIO: f64 = 0.0045;
const MAX_OPEN_GAP_RATIO: f64 = 0.002;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Side {
    Long,
    Short,
}

impl Side {
    /// 将价格变化转换为沿交易方向的变化量，使多空规则可以复用同一组阈值。
    fn directed(self, change: f64) -> f64 {
        match self {
            Self::Long => change,
            Self::Short => -change,
        }
    }
}

/// 方向切换时允许退出旧方向，并提供反向入场信号。适配器负责仓位生命周期和撮合规则。
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub struct FuturesSignal {
    pub entry: Option<Side>,
    pub exit: Option<Side>,
}

pub(crate) fn futures_signal_at(candles: &[Candle], index: usize) -> FuturesSignal {
    if index + 1 < WARMUP_CANDLES || candles[index].volume() == 0.0 {
        return FuturesSignal::default();
    }

    let candle = &candles[index];
    let fast = close_average_at(candles, index, FAST_PERIOD);
    let displacement = relative_change(candle.close(), fast);
    // 退出采用独立缓冲，容许贴近均线的噪声。过大波动可拦截新开仓，仍保留已有仓位的退出信号。
    let exit = if displacement <= -EXIT_BUFFER {
        Some(Side::Long)
    } else if displacement >= EXIT_BUFFER {
        Some(Side::Short)
    } else {
        None
    };

    FuturesSignal {
        entry: reclaim_entry(candles, index, fast, displacement),
        exit,
    }
}

fn reclaim_entry(candles: &[Candle], index: usize, fast: f64, displacement: f64) -> Option<Side> {
    if !(MIN_RECLAIM..=MAX_RECLAIM).contains(&displacement.abs()) {
        return None;
    }
    let side = if displacement > 0.0 {
        Side::Long
    } else {
        Side::Short
    };
    let current = &candles[index];
    let previous = &candles[index - 1];
    let range_ratio = (current.high() - current.low()) / current.close();
    let gap_ratio = relative_change(current.open(), previous.close()).abs();
    if previous.volume() == 0.0
        || side.directed(current.close() - current.open()) <= 0.0
        || side.directed(current.close() - previous.close()) <= 0.0
        || range_ratio > MAX_RANGE_RATIO
        || gap_ratio > MAX_OPEN_GAP_RATIO
    {
        return None;
    }

    // 慢均线判别大趋势，快均线与半小时前相比仍须沿趋势移动。
    let slow = close_average_at(candles, index, WARMUP_CANDLES);
    let earlier_fast = close_average_at(candles, index - SLOPE_LOOKBACK, FAST_PERIOD);
    if side.directed(relative_change(fast, slow)) < MIN_TREND_SEPARATION
        || side.directed(relative_change(fast, earlier_fast)) < MIN_FAST_SLOPE
        || !confirms_pullback(candles, index, side)
    {
        return None;
    }

    let average_volume = mean(
        candles[index - VOLUME_PERIOD..index]
            .iter()
            .map(Candle::volume),
    );
    let atr_ratio = average_true_range(&candles[index - ATR_PERIOD..=index]) / current.close();
    (current.volume() >= MIN_VOLUME_RATIO * average_volume && atr_ratio <= MAX_ATR_RATIO)
        .then_some(side)
}

fn confirms_pullback(candles: &[Candle], index: usize, side: Side) -> bool {
    let directed_displacement = |prior_index| {
        let prior_fast = close_average_at(candles, prior_index, FAST_PERIOD);
        side.directed(relative_change(candles[prior_index].close(), prior_fast))
    };

    // 每根历史 K 线都与当时已知的快均线比较。前一根已收复时，不重复触发入场。
    if directed_displacement(index - 1) >= MIN_RECLAIM {
        return false;
    }
    let pullback_start = index - PULLBACK_LOOKBACK;
    let mut closes_through_fast = 0;
    let mut deepest = 0.0_f64;
    for (offset, candle) in candles[pullback_start..index].iter().enumerate() {
        if candle.volume() == 0.0 {
            continue;
        }
        let displacement = directed_displacement(pullback_start + offset);
        // 一次收复即结束旧回踩。计算新信号时不能沿用旧回踩的触线根数及深度。
        if displacement >= MIN_RECLAIM {
            closes_through_fast = 0;
            deepest = 0.0;
        } else if displacement <= 0.0 {
            closes_through_fast += 1;
            deepest = deepest.max(-displacement);
        }
    }

    // 多根收盘到达均线才算回踩。再向前确认市场曾沿该方向运行，而非长期横盘。
    closes_through_fast >= 2
        && (MIN_PULLBACK_DEPTH..=MAX_PULLBACK_DEPTH).contains(&deepest)
        && (index - TREND_CONTEXT_LOOKBACK..pullback_start).any(|prior_index| {
            candles[prior_index].volume() > 0.0
                && directed_displacement(prior_index) >= MIN_PRIOR_EXTENSION
        })
}

fn close_average_at(candles: &[Candle], index: usize, period: usize) -> f64 {
    mean(
        candles[index + 1 - period..=index]
            .iter()
            .map(Candle::close),
    )
}

fn relative_change(price: f64, reference: f64) -> f64 {
    (price - reference) / reference
}

#[cfg(test)]
pub(crate) fn reclaim_fixture(side: Side) -> Vec<Candle> {
    let mut closes: Vec<_> = (0..120).map(|index| 2000.0 + 0.2 * index as f64).collect();
    closes[91..=97].copy_from_slice(&[
        2016.15, 2015.65, 2015.50, 2015.95, 2017.60, 2017.70, 2013.00,
    ]);
    closes
        .iter()
        .enumerate()
        .map(|(index, &close)| {
            let open = closes[index.saturating_sub(1)];
            let (open, close) = match side {
                Side::Long => (open, close),
                Side::Short => (4000.0 - open, 4000.0 - close),
            };
            Candle::new(
                open,
                open.max(close) + 0.4,
                open.min(close) - 0.4,
                close,
                100.0,
            )
            .unwrap()
        })
        .collect()
}

#[cfg(test)]
mod tests {
    use super::*;

    const ENTRY: usize = 95;

    #[test]
    fn first_reclaim_and_buffered_exit_are_symmetric() {
        for side in [Side::Long, Side::Short] {
            let candles = reclaim_fixture(side);
            assert!(
                (0..ENTRY).all(|index| futures_signal_at(&candles, index) == Default::default())
            );
            assert_eq!(
                futures_signal_at(&candles, ENTRY),
                FuturesSignal {
                    entry: Some(side),
                    exit: None,
                }
            );
            assert_eq!(futures_signal_at(&candles, ENTRY + 1), Default::default());
            assert_eq!(
                futures_signal_at(&candles, ENTRY + 2),
                FuturesSignal {
                    entry: None,
                    exit: Some(side),
                }
            );
        }
    }

    #[test]
    fn an_earlier_reclaim_does_not_supply_touch_count_to_the_next_one() {
        let mut candles = reclaim_fixture(Side::Long);
        candles[92] = Candle::new(2016.15, 2016.55, 2014.8, 2015.2, 100.0).unwrap();
        candles[93] = Candle::new(2015.2, 2017.4, 2014.8, 2017.0, 100.0).unwrap();
        candles[94] = Candle::new(2017.0, 2017.4, 2015.55, 2015.95, 100.0).unwrap();
        assert!(!confirms_pullback(&candles, ENTRY, Side::Long));
        assert!(futures_signal_at(&candles, ENTRY).entry.is_none());
    }

    #[test]
    fn entries_are_filtered_on_volume_spikes_in_range_and_gaps() {
        let mut candles = reclaim_fixture(Side::Long);
        let original = candles[ENTRY];
        for rejected in [
            Candle::new(
                original.open(),
                original.high(),
                original.low(),
                original.close(),
                10.0,
            ),
            Candle::new(
                original.open(),
                original.high(),
                2007.0,
                original.close(),
                100.0,
            ),
            Candle::new(2011.5, original.high(), 2011.0, original.close(), 100.0),
            Candle::new(
                original.open(),
                original.high(),
                original.low(),
                original.close(),
                0.0,
            ),
        ] {
            candles[ENTRY] = rejected.unwrap();
            assert!(futures_signal_at(&candles, ENTRY).entry.is_none());
        }

        candles[ENTRY] = original;
        for candle in &mut candles[ENTRY - ATR_PERIOD..ENTRY] {
            *candle =
                Candle::new(candle.open(), candle.high(), 2005.0, candle.close(), 100.0).unwrap();
        }
        assert!(futures_signal_at(&candles, ENTRY).entry.is_none());
    }

    #[test]
    fn signals_are_identical_with_only_their_required_history() {
        for side in [Side::Long, Side::Short] {
            let candles = reclaim_fixture(side);
            for index in ENTRY..candles.len() {
                let expected = futures_signal_at(&candles, index);
                assert_eq!(futures_signal_at(&candles[..=index], index), expected);
                assert_eq!(
                    futures_signal_at(&candles[index - ENTRY..=index], ENTRY),
                    expected
                );
                assert_ne!(
                    expected
                        .entry
                        .zip(expected.exit)
                        .map(|(entry, exit)| entry == exit),
                    Some(true)
                );
            }
        }
    }
}
