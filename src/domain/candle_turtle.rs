//! 海龟通道给出基础方向。日式 K 线形态确认入场，强突破可用于组合的并发准入。

use super::{
    futures_strategy::{FuturesSignal, Side},
    market::Candle,
    turtle::{entry_displacement, turtle_signals, TurtlePeriods},
};

const MIN_CONFIRM_BODY_ATR: f64 = 0.35;
const MIN_MARUBOZU_BODY_RATIO: f64 = 0.55;
const MAX_MARUBOZU_CLOSE_SHADOW: f64 = 0.18;
const MIN_STRONG_DISPLACEMENT_ATR: f64 = 0.20;
const MIN_STRONG_BODY_ATR: f64 = 0.80;
const MIN_STRONG_BODY_RATIO: f64 = 0.65;
const MAX_STRONG_CLOSE_SHADOW: f64 = 0.12;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum ConfirmationMode {
    TurtleOnly,
    Candlestick,
    StrongOnly,
}

impl ConfirmationMode {
    fn accepts(self, quality: CandleQuality) -> bool {
        match self {
            Self::TurtleOnly => true,
            Self::Candlestick => quality != CandleQuality::Unconfirmed,
            Self::StrongOnly => quality == CandleQuality::Strong,
        }
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum CandleQuality {
    Unconfirmed,
    Confirmed,
    Strong,
}

#[derive(Clone, Copy, Debug, Default, PartialEq)]
pub struct CandleTurtleSignal {
    pub direction: FuturesSignal,
    /// 对应入场方向通过强突破门槛时给出，供组合层判断额外的仓位容量。
    pub strong_entry: Option<Side>,
    /// 保留当前收盘时的海龟 ATR，供入场后的止损计算使用。
    pub atr: Option<f64>,
}

/// 仅修改通道入场与强突破标记，通道退出和 ATR 沿用海龟领域规则。
pub fn candle_turtle_signals(
    candles: &[Candle],
    periods: TurtlePeriods,
    mode: ConfirmationMode,
) -> Vec<CandleTurtleSignal> {
    let mut previous_atr = None;
    turtle_signals(candles, periods)
        .into_iter()
        .enumerate()
        .map(|(index, mut baseline)| {
            // 用信号 K 线之前已确定的 ATR 衡量突破，避免信号本身抬高其确认门槛。
            let atr_before_breakout = previous_atr;
            previous_atr = baseline.atr;
            let mut strong_entry = None;
            if let Some(side) = baseline.direction.entry {
                let quality = candle_quality(candles, index, periods, side, atr_before_breakout);
                if !mode.accepts(quality) {
                    baseline.direction.entry = None;
                }
                if quality == CandleQuality::Strong {
                    strong_entry = Some(side);
                }
            }
            CandleTurtleSignal {
                direction: baseline.direction,
                strong_entry,
                atr: baseline.atr,
            }
        })
        .collect()
}

fn candle_quality(
    candles: &[Candle],
    index: usize,
    periods: TurtlePeriods,
    side: Side,
    previous_atr: Option<f64>,
) -> CandleQuality {
    let Some(atr) = previous_atr.filter(|atr| *atr > 0.0) else {
        return CandleQuality::Unconfirmed;
    };

    let current = &candles[index];
    let previous = &candles[index - 1];
    let (body, close_shadow) = match side {
        Side::Long => (
            current.close() - current.open(),
            current.high() - current.close(),
        ),
        Side::Short => (
            current.open() - current.close(),
            current.close() - current.low(),
        ),
    };
    if body <= 0.0 || body < MIN_CONFIRM_BODY_ATR * atr {
        return CandleQuality::Unconfirmed;
    }

    let range = current.high() - current.low();
    let strong_body = body >= MIN_STRONG_BODY_ATR * atr
        && body >= MIN_STRONG_BODY_RATIO * range
        && close_shadow <= MAX_STRONG_CLOSE_SHADOW * range;
    if strong_body
        && entry_displacement(candles, index, periods, side)
            .is_some_and(|distance| distance >= MIN_STRONG_DISPLACEMENT_ATR * atr)
    {
        return CandleQuality::Strong;
    }

    // 宽实体和靠近趋势端的收盘确认方向。吞没形态需要当前实体覆盖上一根反向实体。
    let marubozu = body >= MIN_MARUBOZU_BODY_RATIO * range
        && close_shadow <= MAX_MARUBOZU_CLOSE_SHADOW * range;
    if marubozu || engulfs(current, previous, side) {
        CandleQuality::Confirmed
    } else {
        CandleQuality::Unconfirmed
    }
}

fn engulfs(current: &Candle, previous: &Candle, side: Side) -> bool {
    previous.volume() > 0.0
        && match side {
            Side::Long => {
                previous.close() < previous.open()
                    && current.open() <= previous.close()
                    && current.close() >= previous.open()
            }
            Side::Short => {
                previous.close() > previous.open()
                    && current.open() >= previous.close()
                    && current.close() <= previous.open()
            }
        }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn bar(open: f64, high: f64, low: f64, close: f64) -> Candle {
        Candle::new(open, high, low, close, 100.0).unwrap()
    }

    fn flat_market() -> Vec<Candle> {
        vec![bar(100.0, 100.5, 99.5, 100.0); 30]
    }

    fn last_signal(candles: &[Candle], mode: ConfirmationMode) -> CandleTurtleSignal {
        let periods = TurtlePeriods::new(20, 10).unwrap();
        *candle_turtle_signals(candles, periods, mode)
            .last()
            .unwrap()
    }

    #[test]
    fn confirmation_and_strong_modes_preserve_turtle_exits_and_atr() {
        let mut candles = flat_market();
        candles.push(bar(101.9, 103.0, 100.0, 102.0));
        let baseline = last_signal(&candles, ConfirmationMode::TurtleOnly);
        assert_eq!(baseline.direction.entry, Some(Side::Long));
        assert_eq!(baseline.direction.exit, Some(Side::Short));
        assert_eq!(baseline.strong_entry, None);
        let filtered = last_signal(&candles, ConfirmationMode::Candlestick);
        assert_eq!(filtered.direction.entry, None);
        assert_eq!(filtered.direction.exit, baseline.direction.exit);
        assert_eq!(filtered.atr, baseline.atr);

        // 实体本身足够强，收盘越过旧通道的幅度只有 0.16 倍前值 ATR。
        *candles.last_mut().unwrap() = bar(99.5, 100.72, 99.49, 100.66);
        let confirmed = last_signal(&candles, ConfirmationMode::Candlestick);
        assert_eq!(confirmed.direction.entry, Some(Side::Long));
        assert_eq!(confirmed.strong_entry, None);
        assert_eq!(
            last_signal(&candles, ConfirmationMode::StrongOnly)
                .direction
                .entry,
            None
        );

        *candles.last_mut().unwrap() = bar(100.0, 104.1, 99.9, 104.0);
        for mode in [
            ConfirmationMode::TurtleOnly,
            ConfirmationMode::Candlestick,
            ConfirmationMode::StrongOnly,
        ] {
            let strong = last_signal(&candles, mode);
            assert_eq!(strong.direction.entry, Some(Side::Long));
            assert_eq!(strong.strong_entry, Some(Side::Long));
        }
    }

    #[test]
    fn engulfing_and_strong_flags_are_mirrored_for_short_breakouts() {
        let mut candles = flat_market();
        candles[29] = bar(100.4, 100.5, 99.8, 99.9);
        // 上影线较长，只通过吞没确认。
        candles.push(bar(99.85, 102.0, 99.75, 100.7));
        assert_eq!(
            last_signal(&candles, ConfirmationMode::Candlestick)
                .direction
                .entry,
            Some(Side::Long)
        );

        candles.extend(flat_market());
        candles.push(bar(100.0, 105.1, 99.9, 105.0));
        let mirrored: Vec<_> = candles
            .iter()
            .map(|candle| {
                bar(
                    220.0 - candle.open(),
                    220.0 - candle.low(),
                    220.0 - candle.high(),
                    220.0 - candle.close(),
                )
            })
            .collect();
        let periods = TurtlePeriods::new(20, 10).unwrap();
        let mode = ConfirmationMode::Candlestick;
        let shorts = candle_turtle_signals(&mirrored, periods, mode);
        assert_eq!(shorts[30].direction.entry, Some(Side::Short));
        assert_eq!(shorts[30].strong_entry, None);
        assert_eq!(shorts[61].strong_entry, Some(Side::Short));
        assert_eq!(
            candle_turtle_signals(&mirrored[..31], periods, mode),
            shorts[..31]
        );
    }
}
