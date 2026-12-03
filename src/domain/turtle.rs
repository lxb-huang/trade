//! 海龟策略以收盘价确认多空通道突破，并提供计算仓位与止损所需的波动率 N。

use super::{
    futures_strategy::{FuturesSignal, Side},
    indicators::{average_true_range, true_range},
    market::Candle,
};

const ATR_PERIOD: usize = 20;

/// 入场通道与退出通道的周期。周期均为正，退出通道最长与入场通道等长。
#[derive(Clone, Copy, Debug)]
pub struct TurtlePeriods {
    entry: usize,
    exit: usize,
}

impl TurtlePeriods {
    pub fn new(entry: usize, exit: usize) -> Option<Self> {
        (exit > 0 && exit <= entry).then_some(Self { entry, exit })
    }
}

#[derive(Clone, Copy, Debug, Default, PartialEq)]
pub struct TurtleSignal {
    pub direction: FuturesSignal,
    /// ATR 需要 20 个带前收盘价的真实波幅。预热期间为 `None`。
    pub atr: Option<f64>,
}

fn prior_channel(candles: &[Candle], index: usize, period: usize) -> Option<(f64, f64)> {
    let start = index.checked_sub(period)?;
    // 窗口止于上一根 K 线。信号 K 线的影线与实体均不参与确定通道。
    Some(
        candles[start..index]
            .iter()
            .fold((f64::INFINITY, 0.0_f64), |(low, high), bar| {
                (low.min(bar.low()), high.max(bar.high()))
            }),
    )
}

pub(super) fn entry_displacement(
    candles: &[Candle],
    index: usize,
    periods: TurtlePeriods,
    side: Side,
) -> Option<f64> {
    let (low, high) = prior_channel(candles, index, periods.entry)?;
    let close = candles[index].close();
    Some(match side {
        Side::Long => close - high,
        Side::Short => low - close,
    })
}

fn breakout_side(candles: &[Candle], index: usize, period: usize) -> Option<Side> {
    let (low, high) = prior_channel(candles, index, period)?;
    // 收盘价须严格越过历史高低点，触及边界时继续持有。
    let close = candles[index].close();
    if close > high {
        Some(Side::Long)
    } else if close < low {
        Some(Side::Short)
    } else {
        None
    }
}

/// 按已收盘 K 线的时间顺序输出信号。通道各自完成预热后即可参与判断。
pub fn turtle_signals(candles: &[Candle], periods: TurtlePeriods) -> Vec<TurtleSignal> {
    let mut atr = None;
    let mut signals = Vec::with_capacity(candles.len());
    for (index, candle) in candles.iter().enumerate() {
        if index == ATR_PERIOD {
            // 首根 K 线只提供前收盘价，以随后 20 个真实波幅的算术均值初始化 Wilder ATR。
            atr = Some(average_true_range(&candles[..=index]));
        } else if let Some(previous_atr) = atr {
            // Wilder 平滑每根只更新一次。用增量式计算可避免先乘周期再除造成的中间溢出。
            let range = true_range(candles[index - 1].close(), candle);
            atr = Some(previous_atr + (range - previous_atr) / ATR_PERIOD as f64);
        }

        let mut direction = FuturesSignal::default();
        if candle.volume() > 0.0 {
            direction.entry = breakout_side(candles, index, periods.entry);
            // 短通道反向突破用于退出。加速反转时，同根 K 线还可以触发新方向的入场信号。
            direction.exit = breakout_side(candles, index, periods.exit).map(|side| match side {
                Side::Long => Side::Short,
                Side::Short => Side::Long,
            });
        }
        signals.push(TurtleSignal { direction, atr });
    }
    signals
}

#[cfg(test)]
mod tests {
    use super::*;

    fn candle(low: f64, high: f64, close: f64) -> Candle {
        Candle::new(close, high, low, close, 100.0).unwrap()
    }

    #[test]
    fn strict_breakouts_use_independent_past_entry_and_exit_windows() {
        let bars = [
            candle(98.0, 102.0, 100.0),
            candle(90.0, 110.0, 100.0),
            candle(98.0, 102.0, 100.0),
            candle(107.0, 115.0, 110.0),
            candle(114.0, 118.0, 116.0),
            candle(103.0, 106.0, 105.0),
            candle(96.0, 98.0, 97.0),
            candle(106.0, 108.0, 107.0),
            candle(1.0, 250.0, 105.0),
        ];
        let directions: Vec<_> = turtle_signals(&bars, TurtlePeriods::new(3, 2).unwrap())
            .into_iter()
            .map(|signal| signal.direction)
            .collect();

        assert_eq!(directions[..4], [FuturesSignal::default(); 4]);
        assert_eq!(directions[4].entry, Some(Side::Long));
        assert_eq!(directions[4].exit, Some(Side::Short));
        assert_eq!(directions[5].entry, None);
        assert_eq!(directions[5].exit, Some(Side::Long));
        assert_eq!(directions[6].entry, Some(Side::Short));
        assert_eq!(directions[6].exit, Some(Side::Long));
        assert_eq!(directions[7].entry, None);
        assert_eq!(directions[7].exit, Some(Side::Short));
        assert_eq!(directions[8], FuturesSignal::default());
    }

    #[test]
    fn wilder_atr_uses_complete_true_ranges_and_is_causal() {
        let mut bars = vec![candle(99.0, 101.0, 100.0); 23];
        bars[0] = candle(1.0, 200.0, 100.0);
        bars[21] = candle(111.0, 113.0, 112.0);
        bars[22] = Candle::new(120.0, 121.0, 119.0, 120.0, 0.0).unwrap();
        let periods = TurtlePeriods::new(20, 10).unwrap();
        let signals = turtle_signals(&bars, periods);

        assert!(signals[..20].iter().all(|signal| signal.atr.is_none()));
        assert_eq!(signals[20].atr, Some(2.0));
        assert!((signals[21].atr.unwrap() - 2.55).abs() < 1e-12);
        assert!((signals[22].atr.unwrap() - 2.8725).abs() < 1e-12);
        assert_eq!(signals[22].direction, FuturesSignal::default());

        for end in 0..bars.len() {
            assert_eq!(turtle_signals(&bars[..end], periods), signals[..end]);
        }
    }
}
