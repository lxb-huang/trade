//! 现货只做多的趋势突破策略。所有信号在对应 K 线收盘后计算。

use super::{
    indicators::{average_true_range, highest_high, mean},
    market::Candle,
};

/// 慢均线窗口，也是完整计算一条信号所需的 K 线数，含当前 K 线。
pub const WARMUP_CANDLES: usize = 120;
const FAST_PERIOD: usize = 24;
const BREAKOUT_PERIOD: usize = 48;
const VOLUME_PERIOD: usize = 20;
const ATR_PERIOD: usize = 14;
const MIN_ATR_RATIO: f64 = 0.0025;
const MAX_ATR_RATIO: f64 = 0.04;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum TradeSignal {
    Hold,
    EnterLong,
    ExitLong,
}

pub(crate) fn trend_signal_at(candles: &[Candle], index: usize) -> TradeSignal {
    if index + 1 < WARMUP_CANDLES {
        return TradeSignal::Hold;
    }
    let candle = &candles[index];
    // 等到有实际成交的 K 线再发出入场或退出信号。
    if candle.volume() == 0.0 {
        return TradeSignal::Hold;
    }

    let fast = mean(
        candles[index + 1 - FAST_PERIOD..=index]
            .iter()
            .map(Candle::close),
    );
    if candle.close() < fast {
        return TradeSignal::ExitLong;
    }
    if candle.close() <= fast {
        return TradeSignal::Hold;
    }

    // 当前与前一根收盘价分别和各自之前的最高价比较，只在首次向上穿越时入场。
    let breakout_start = index - BREAKOUT_PERIOD;
    let resistance = highest_high(&candles[breakout_start..index]);
    if candle.close() <= resistance {
        return TradeSignal::Hold;
    }
    let previous = &candles[index - 1];
    let previous_resistance = highest_high(&candles[breakout_start - 1..index - 1]);
    if previous.close() > previous_resistance {
        return TradeSignal::Hold;
    }

    let slow = mean(
        candles[index + 1 - WARMUP_CANDLES..=index]
            .iter()
            .map(Candle::close),
    );
    let average_volume = mean(
        candles[index - VOLUME_PERIOD..index]
            .iter()
            .map(Candle::volume),
    );
    if fast <= slow || candle.volume() < average_volume {
        return TradeSignal::Hold;
    }

    // 真实波幅计入与前收盘价之间的跳空，除以当前收盘价后可用同一波动率区间筛不同价位的交易对。
    let atr = average_true_range(&candles[index - ATR_PERIOD..=index]);
    if (MIN_ATR_RATIO..=MAX_ATR_RATIO).contains(&(atr / candle.close())) {
        TradeSignal::EnterLong
    } else {
        TradeSignal::Hold
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn market() -> Vec<Candle> {
        let flat = Candle::new(100.0, 100.5, 99.5, 100.0, 100.0).unwrap();
        let mut candles = vec![flat; 320];
        candles[130] = Candle::new(100.0, 103.5, 99.5, 103.0, 115.0).unwrap();
        candles[131] = Candle::new(103.0, 104.5, 102.5, 104.0, 116.0).unwrap();
        candles[132] = Candle::new(104.0, 104.5, 98.5, 99.0, 125.0).unwrap();
        candles[270] = candles[130];
        candles
    }

    #[test]
    fn signals_match_breakout_and_trend_exit() {
        let candles = market();
        assert!((0..WARMUP_CANDLES - 1)
            .all(|index| trend_signal_at(&candles, index) == TradeSignal::Hold));
        assert_eq!(trend_signal_at(&candles, 130), TradeSignal::EnterLong);
        assert_eq!(trend_signal_at(&candles, 131), TradeSignal::Hold);
        assert_eq!(trend_signal_at(&candles, 132), TradeSignal::ExitLong);
        assert_eq!(trend_signal_at(&candles, 270), TradeSignal::EnterLong);
    }

    #[test]
    fn signals_are_causal_and_reproduce_with_full_warmup() {
        let candles = market();
        let full: Vec<_> = (0..candles.len())
            .map(|index| trend_signal_at(&candles, index))
            .collect();
        for end in [0, 119, 120, 130, 131, 132, 133, 270, 271, 320] {
            for (index, expected) in full[..end].iter().enumerate() {
                assert_eq!(trend_signal_at(&candles[..end], index), *expected);
            }
        }
        for start in [1, 11, 55, 151, 191] {
            for (index, expected) in full[start..].iter().enumerate().skip(WARMUP_CANDLES - 1) {
                assert_eq!(trend_signal_at(&candles[start..], index), *expected);
            }
        }
    }

    #[test]
    fn zero_volume_bars_are_valid_and_never_trigger_orders() {
        let mut candles = market();
        for index in [130, 132] {
            let candle = candles[index];
            candles[index] = Candle::new(
                candle.open(),
                candle.high(),
                candle.low(),
                candle.close(),
                0.0,
            )
            .unwrap();
            assert_eq!(trend_signal_at(&candles, index), TradeSignal::Hold);
        }
    }
}
