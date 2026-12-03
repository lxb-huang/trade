//! 信号策略共同使用的有限窗口指标。

use super::market::Candle;

pub(super) fn mean(values: impl Iterator<Item = f64>) -> f64 {
    // 从每个窗口的起点按固定顺序更新均值，使结果与窗口外数据无关。
    values.enumerate().fold(0.0, |average, (index, value)| {
        average + (value - average) / (index + 1) as f64
    })
}

pub(super) fn highest_high(candles: &[Candle]) -> f64 {
    candles.iter().map(Candle::high).fold(0.0, f64::max)
}

/// 窗口第一根 K 线提供前收盘价，不参与平均。真实波幅同时计入窗内的价格跳空。
pub(super) fn average_true_range(candles: &[Candle]) -> f64 {
    mean(
        candles
            .windows(2)
            .map(|bars| true_range(bars[0].close(), &bars[1])),
    )
}

pub(super) fn true_range(previous_close: f64, current: &Candle) -> f64 {
    (current.high() - current.low())
        .max((current.high() - previous_close).abs())
        .max((current.low() - previous_close).abs())
}
