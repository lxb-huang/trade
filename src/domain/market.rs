/// 已收盘的 K 线。构造时校验价格为有限正数，并确保最高价和最低价覆盖开盘价与收盘价。
#[derive(Clone, Copy, Debug)]
pub struct Candle {
    open: f64,
    high: f64,
    low: f64,
    close: f64,
    volume: f64,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct InvalidOhlcv;

impl Candle {
    /// 成交量允许为零，以保留无成交时段在时间序列中的位置。
    pub fn new(
        open: f64,
        high: f64,
        low: f64,
        close: f64,
        volume: f64,
    ) -> Result<Self, InvalidOhlcv> {
        let prices_are_valid = [open, high, low, close]
            .iter()
            .all(|price| price.is_finite() && *price > 0.0);
        if !prices_are_valid
            || low > open.min(close)
            || high < open.max(close)
            || !volume.is_finite()
            || volume < 0.0
        {
            return Err(InvalidOhlcv);
        }
        Ok(Self {
            open,
            high,
            low,
            close,
            volume,
        })
    }

    pub fn open(&self) -> f64 {
        self.open
    }

    pub fn high(&self) -> f64 {
        self.high
    }

    pub fn low(&self) -> f64 {
        self.low
    }

    pub fn close(&self) -> f64 {
        self.close
    }

    pub fn volume(&self) -> f64 {
        self.volume
    }
}
