use crate::domain::{
    candle_turtle::{candle_turtle_signals, CandleTurtleSignal, ConfirmationMode},
    futures_strategy::{futures_signal_at, FuturesSignal},
    market::{Candle, InvalidOhlcv},
    short_swing::{
        short_swing_signals, short_swing_v4_signals, ShortSwingConfig, ShortSwingSignal,
        ShortSwingV4Config, ShortSwingV4Signal,
    },
    strategy::{trend_signal_at, TradeSignal},
    turtle::{turtle_signals, TurtlePeriods, TurtleSignal},
};

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct InvalidCandle {
    pub index: usize,
}

/// 按时间升序接收已收盘的 K 线，并按原顺序返回信号。
/// 整批校验成功后才计算信号，校验失败时返回首条无效 K 线的零基索引。
pub fn evaluate_signals(
    input: impl IntoIterator<Item = Result<Candle, InvalidOhlcv>>,
) -> Result<Vec<TradeSignal>, InvalidCandle> {
    evaluate_batch(input, trend_signal_at)
}

/// 校验一批按时间升序排列的永续合约 K 线，并逐根返回多空方向。
pub fn evaluate_futures_signals(
    input: impl IntoIterator<Item = Result<Candle, InvalidOhlcv>>,
) -> Result<Vec<FuturesSignal>, InvalidCandle> {
    evaluate_batch(input, futures_signal_at)
}

/// 以同一批已收盘 K 线计算海龟通道信号和 Wilder ATR。
pub fn evaluate_turtle_signals(
    input: impl IntoIterator<Item = Result<Candle, InvalidOhlcv>>,
    periods: TurtlePeriods,
) -> Result<Vec<TurtleSignal>, InvalidCandle> {
    Ok(turtle_signals(&checked_candles(input)?, periods))
}

/// 校验整批 K 线后，计算日式 K 线确认、海龟进出场与强突破标记。
pub fn evaluate_candle_turtle_signals(
    input: impl IntoIterator<Item = Result<Candle, InvalidOhlcv>>,
    periods: TurtlePeriods,
    mode: ConfirmationMode,
) -> Result<Vec<CandleTurtleSignal>, InvalidCandle> {
    Ok(candle_turtle_signals(
        &checked_candles(input)?,
        periods,
        mode,
    ))
}

/// 校验整批 K 线后，计算双层超级趋势短线波段进出场、Wilder ATR 及快速止损带。
pub fn evaluate_short_swing_signals(
    input: impl IntoIterator<Item = Result<Candle, InvalidOhlcv>>,
    config: ShortSwingConfig,
) -> Result<Vec<ShortSwingSignal>, InvalidCandle> {
    Ok(short_swing_signals(&checked_candles(input)?, config))
}

/// 校验整批 K 线后，计算 V4 三速慢潮共识短线波段进出场、Wilder ATR、快速止损带及信号共识强度。
pub fn evaluate_short_swing_v4_signals(
    input: impl IntoIterator<Item = Result<Candle, InvalidOhlcv>>,
    config: ShortSwingV4Config,
) -> Result<Vec<ShortSwingV4Signal>, InvalidCandle> {
    Ok(short_swing_v4_signals(&checked_candles(input)?, config))
}

fn evaluate_batch<Signal>(
    input: impl IntoIterator<Item = Result<Candle, InvalidOhlcv>>,
    signal_at: fn(&[Candle], usize) -> Signal,
) -> Result<Vec<Signal>, InvalidCandle> {
    let candles = checked_candles(input)?;
    Ok((0..candles.len())
        .map(|index| signal_at(&candles, index))
        .collect())
}

fn checked_candles(
    input: impl IntoIterator<Item = Result<Candle, InvalidOhlcv>>,
) -> Result<Vec<Candle>, InvalidCandle> {
    input
        .into_iter()
        .enumerate()
        .map(|(index, candle)| candle.map_err(|InvalidOhlcv| InvalidCandle { index }))
        .collect()
}
