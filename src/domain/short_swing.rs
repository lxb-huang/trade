//! 双层超级趋势非对称短线波段策略（Dual-Supertrend Asymmetric Short Swing V2）。
//!
//! 适用于 5m / 15m / 30m 永续合约短线波段：
//! - 慢速超级趋势（`slow_mult`）定义当前波段主潮方向，同时作为波段反转退出线；
//! - 快速超级趋势（`fast_mult`）在主潮方向上捕捉启动点，并提供紧贴起涨/起跌位的初始止损参考带（`stop_band`）；
//! - 可选的快/慢 EMA 趋势过滤器（`ema_fast_period` / `ema_slow_period`）用于过滤逆势震荡；
//! - 可选的波动率扩张过滤器（`atr_long_period` / `min_vol_ratio`）：当短期 `ATR / 长期 ATR < min_vol_ratio`
//!   （行情处于死水缩量震荡期）时跳过新开仓，但始终保留已有仓位的反转平仓信号；
//! - 严格因果（仅依赖当前及历史已收盘 K 线），零未来函数，零成交量 K 线不产生交易信号。

use super::{
    futures_strategy::{FuturesSignal, Side},
    indicators::{average_true_range, true_range},
    market::Candle,
};

/// 双层超级趋势短线波段参数。
#[derive(Clone, Copy, Debug, PartialEq)]
pub struct ShortSwingConfig {
    pub atr_period: usize,
    pub fast_mult: f64,
    pub slow_mult: f64,
    /// `0` 表示关闭 EMA 过滤；开启时须满足 `2 <= ema_fast_period < ema_slow_period`。
    pub ema_fast_period: usize,
    pub ema_slow_period: usize,
    /// `0` 表示关闭波动率扩张过滤；开启时须满足 `atr_long_period > atr_period` 且 `min_vol_ratio > 0.0`。
    pub atr_long_period: usize,
    pub min_vol_ratio: f64,
}

impl ShortSwingConfig {
    pub fn new(
        atr_period: usize,
        fast_mult: f64,
        slow_mult: f64,
        ema_fast_period: usize,
        ema_slow_period: usize,
        atr_long_period: usize,
        min_vol_ratio: f64,
    ) -> Option<Self> {
        let valid_atr = atr_period >= 2;
        let valid_mults = fast_mult.is_finite()
            && slow_mult.is_finite()
            && fast_mult > 0.0
            && slow_mult >= fast_mult;
        let valid_ema = (ema_fast_period == 0 && ema_slow_period == 0)
            || (ema_fast_period >= 2 && ema_slow_period > ema_fast_period);
        let valid_vol = (atr_long_period == 0 && min_vol_ratio == 0.0)
            || (atr_long_period > atr_period && min_vol_ratio.is_finite() && min_vol_ratio > 0.0);
        (valid_atr && valid_mults && valid_ema && valid_vol).then_some(Self {
            atr_period,
            fast_mult,
            slow_mult,
            ema_fast_period,
            ema_slow_period,
            atr_long_period,
            min_vol_ratio,
        })
    }

    pub fn warmup_bars(&self) -> usize {
        (self.atr_period + 5)
            .max(self.ema_slow_period + 1)
            .max(self.atr_long_period + 2)
    }
}

#[derive(Clone, Copy, Debug, Default, PartialEq)]
pub struct ShortSwingSignal {
    pub direction: FuturesSignal,
    /// 当前已收盘 K 线的 Wilder ATR。预热期间为 `None`。
    pub atr: Option<f64>,
    /// 当前快速超级趋势轨道价，可作为紧止损参考。预热期间为 `None`。
    pub stop_band: Option<f64>,
}

/// V4 慢速主潮共识模式。
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum ConsensusMode {
    /// 经典单慢速超级趋势（`slow_mult`，与 V2/V3 完全一致）。
    SingleSlow = 0,
    /// 三速慢潮共识投票（`[0.75 * slow_mult, 1.0 * slow_mult, 1.25 * slow_mult]`，2/3 多数决，3/3 满仓、2/3 0.75x）。
    ThreeSpeed = 1,
}

/// V4 短线波段参数（向后兼容 V2/V3 `ShortSwingConfig`）。
#[derive(Clone, Copy, Debug, PartialEq)]
pub struct ShortSwingV4Config {
    pub base: ShortSwingConfig,
    pub consensus_mode: ConsensusMode,
    /// 为 `true` 时仅允许顺大潮回踩再启动（`fast_flip`），跳过噪声偏高的 `slow_flip` 追高/追空。
    pub fast_reentry_only: bool,
}

impl ShortSwingV4Config {
    pub fn new(
        base: ShortSwingConfig,
        consensus_mode: ConsensusMode,
        fast_reentry_only: bool,
    ) -> Option<Self> {
        if consensus_mode == ConsensusMode::ThreeSpeed && base.slow_mult * 0.75 < base.fast_mult {
            return None;
        }
        Some(Self {
            base,
            consensus_mode,
            fast_reentry_only,
        })
    }
}

#[derive(Clone, Copy, Debug, Default, PartialEq)]
pub struct ShortSwingV4Signal {
    pub direction: FuturesSignal,
    pub atr: Option<f64>,
    pub stop_band: Option<f64>,
    /// 入场信号共识强度：非入场 K 线为 `0.0`，单慢速或三速全票（3/3）为 `1.0`，三速多数（2/3）为 `0.75`。
    pub signal_strength: f64,
}

struct SupertrendState {
    mult: f64,
    initialized: bool,
    upper: f64,
    lower: f64,
    dir: i8,
}

impl SupertrendState {
    fn new(mult: f64) -> Self {
        Self {
            mult,
            initialized: false,
            upper: 0.0,
            lower: 0.0,
            dir: 0,
        }
    }

    /// 严格按时间顺序推进一根已收盘 K 线，返回 `(prev_dir, cur_dir, active_band)`。
    fn update(&mut self, prev_close: f64, candle: &Candle, atr: f64) -> (i8, i8, f64) {
        let hl2 = 0.5 * (candle.high() + candle.low());
        let basic_upper = hl2 + self.mult * atr;
        let basic_lower = hl2 - self.mult * atr;
        if !self.initialized {
            self.initialized = true;
            self.upper = basic_upper;
            self.lower = basic_lower;
            self.dir = 1;
            return (0, 1, self.lower);
        }
        let prev_dir = self.dir;
        if basic_upper < self.upper || prev_close > self.upper {
            self.upper = basic_upper;
        }
        if basic_lower > self.lower || prev_close < self.lower {
            self.lower = basic_lower;
        }
        self.dir = if prev_dir == 1 {
            if candle.close() < self.lower {
                -1
            } else {
                1
            }
        } else if candle.close() > self.upper {
            1
        } else {
            -1
        };
        let band = if self.dir == 1 {
            self.lower
        } else {
            self.upper
        };
        (prev_dir, self.dir, band)
    }
}

/// 按时间升序对已收盘 K 线逐根计算双层超级趋势短线波段信号。
pub fn short_swing_signals(
    candles: &[Candle],
    config: ShortSwingConfig,
) -> Vec<ShortSwingSignal> {
    let n = candles.len();
    let mut signals = Vec::with_capacity(n);
    if n == 0 {
        return signals;
    }

    let mut atr: Option<f64> = None;
    let mut atr_long: Option<f64> = None;
    let use_vol_filter = config.atr_long_period > 0 && config.min_vol_ratio > 0.0;
    let mut fast_st = SupertrendState::new(config.fast_mult);
    let mut slow_st = SupertrendState::new(config.slow_mult);

    let use_ema = config.ema_fast_period > 0;
    let alpha_fast = if use_ema {
        2.0 / (config.ema_fast_period as f64 + 1.0)
    } else {
        0.0
    };
    let alpha_slow = if use_ema {
        2.0 / (config.ema_slow_period as f64 + 1.0)
    } else {
        0.0
    };
    let mut ema_fast = candles[0].close();
    let mut ema_slow = candles[0].close();
    let warmup = config.warmup_bars();

    for (index, candle) in candles.iter().enumerate() {
        if index > 0 && use_ema {
            ema_fast = alpha_fast * candle.close() + (1.0 - alpha_fast) * ema_fast;
            ema_slow = alpha_slow * candle.close() + (1.0 - alpha_slow) * ema_slow;
        }

        if index == config.atr_period {
            atr = Some(average_true_range(&candles[..=index]));
        } else if let Some(previous_atr) = atr {
            let range = true_range(candles[index - 1].close(), candle);
            atr = Some(previous_atr + (range - previous_atr) / config.atr_period as f64);
        }

        if use_vol_filter {
            if index == config.atr_long_period {
                atr_long = Some(average_true_range(&candles[..=index]));
            } else if let Some(previous_long) = atr_long {
                let range = true_range(candles[index - 1].close(), candle);
                atr_long =
                    Some(previous_long + (range - previous_long) / config.atr_long_period as f64);
            }
        }

        let mut fast_prev = 0i8;
        let mut fast_dir = 0i8;
        let mut fast_band = None;
        let mut slow_prev = 0i8;
        let mut slow_dir = 0i8;

        // 超级趋势在 ATR 初始化后的下一根 K 线起步，确保前收盘价与当前 ATR 均已就绪。
        if index > config.atr_period {
            if let Some(current_atr) = atr {
                let prev_close = candles[index - 1].close();
                let (fp, fd, fb) = fast_st.update(prev_close, candle, current_atr);
                let (sp, sd, _) = slow_st.update(prev_close, candle, current_atr);
                fast_prev = fp;
                fast_dir = fd;
                fast_band = Some(fb);
                slow_prev = sp;
                slow_dir = sd;
            }
        }

        let mut direction = FuturesSignal::default();
        let current_atr = atr.filter(|&v| v.is_finite() && v > 0.0);
        if index >= warmup && candle.volume() > 0.0 {
            if let Some(cur_atr) = current_atr {
                // 慢速超级趋势反转时始终发出平仓退出信号，不受波动率或 EMA 过滤阻塞。
                if slow_dir == -1 && slow_prev == 1 {
                    direction.exit = Some(Side::Long);
                } else if slow_dir == 1 && slow_prev == -1 {
                    direction.exit = Some(Side::Short);
                }

                let vol_ok = !use_vol_filter
                    || atr_long.is_some_and(|long_v| {
                        long_v.is_finite()
                            && long_v > 0.0
                            && cur_atr / long_v >= config.min_vol_ratio
                    });

                if vol_ok {
                    let fast_flip_up = fast_dir == 1 && fast_prev == -1;
                    let fast_flip_dn = fast_dir == -1 && fast_prev == 1;
                    let slow_flip_up = slow_dir == 1 && slow_prev == -1 && fast_dir == 1;
                    let slow_flip_dn = slow_dir == -1 && slow_prev == 1 && fast_dir == -1;

                    let ema_ok_long = !use_ema || ema_fast > ema_slow;
                    let ema_ok_short = !use_ema || ema_fast < ema_slow;

                    if ((fast_flip_up && slow_dir == 1) || slow_flip_up) && ema_ok_long {
                        direction.entry = Some(Side::Long);
                    } else if ((fast_flip_dn && slow_dir == -1) || slow_flip_dn) && ema_ok_short {
                        direction.entry = Some(Side::Short);
                    }
                }
            }
        }

        signals.push(ShortSwingSignal {
            direction,
            atr: current_atr,
            stop_band: fast_band.filter(|&v| v.is_finite() && v > 0.0),
        });
    }

    signals
}

/// 按时间升序计算 V4 短线波段信号（支持三速慢潮共识投票、共识强度定仓与仅顺潮回踩启动）。
///
/// 当 `consensus_mode == ConsensusMode::SingleSlow` 且 `fast_reentry_only == false` 时，
/// 输出的方向、`atr` 与 `stop_band` 与 `short_swing_signals` 逐根完全一致。
pub fn short_swing_v4_signals(
    candles: &[Candle],
    config: ShortSwingV4Config,
) -> Vec<ShortSwingV4Signal> {
    let n = candles.len();
    let mut signals = Vec::with_capacity(n);
    if n == 0 {
        return signals;
    }

    let base = config.base;
    let use_three_speed = config.consensus_mode == ConsensusMode::ThreeSpeed;
    let full_vote: i8 = if use_three_speed { 3 } else { 1 };
    let mut atr: Option<f64> = None;
    let mut atr_long: Option<f64> = None;
    let use_vol_filter = base.atr_long_period > 0 && base.min_vol_ratio > 0.0;

    let mut fast_st = SupertrendState::new(base.fast_mult);
    let mut slow_st_fast = SupertrendState::new(base.slow_mult * 0.75);
    let mut slow_st_mid = SupertrendState::new(base.slow_mult);
    let mut slow_st_wide = SupertrendState::new(base.slow_mult * 1.25);

    let use_ema = base.ema_fast_period > 0;
    let alpha_fast = if use_ema {
        2.0 / (base.ema_fast_period as f64 + 1.0)
    } else {
        0.0
    };
    let alpha_slow = if use_ema {
        2.0 / (base.ema_slow_period as f64 + 1.0)
    } else {
        0.0
    };
    let mut ema_fast = candles[0].close();
    let mut ema_slow = candles[0].close();
    let warmup = base.warmup_bars();

    for (index, candle) in candles.iter().enumerate() {
        if index > 0 && use_ema {
            ema_fast = alpha_fast * candle.close() + (1.0 - alpha_fast) * ema_fast;
            ema_slow = alpha_slow * candle.close() + (1.0 - alpha_slow) * ema_slow;
        }

        if index == base.atr_period {
            atr = Some(average_true_range(&candles[..=index]));
        } else if let Some(previous_atr) = atr {
            let range = true_range(candles[index - 1].close(), candle);
            atr = Some(previous_atr + (range - previous_atr) / base.atr_period as f64);
        }

        if use_vol_filter {
            if index == base.atr_long_period {
                atr_long = Some(average_true_range(&candles[..=index]));
            } else if let Some(previous_long) = atr_long {
                let range = true_range(candles[index - 1].close(), candle);
                atr_long =
                    Some(previous_long + (range - previous_long) / base.atr_long_period as f64);
            }
        }

        let mut fast_prev = 0i8;
        let mut fast_dir = 0i8;
        let mut fast_band = None;
        let mut prev_vote = 0i8;
        let mut vote = 0i8;

        if index > base.atr_period {
            if let Some(current_atr) = atr {
                let prev_close = candles[index - 1].close();
                let (fp, fd, fb) = fast_st.update(prev_close, candle, current_atr);
                fast_prev = fp;
                fast_dir = fd;
                fast_band = Some(fb);

                let (sp2, sd2, _) = slow_st_mid.update(prev_close, candle, current_atr);
                if use_three_speed {
                    let (sp1, sd1, _) = slow_st_fast.update(prev_close, candle, current_atr);
                    let (sp3, sd3, _) = slow_st_wide.update(prev_close, candle, current_atr);
                    prev_vote = sp1 + sp2 + sp3;
                    vote = sd1 + sd2 + sd3;
                } else {
                    prev_vote = sp2;
                    vote = sd2;
                }
            }
        }

        let mut direction = FuturesSignal::default();
        let mut signal_strength = 0.0;
        let current_atr = atr.filter(|&v| v.is_finite() && v > 0.0);
        if index >= warmup && candle.volume() > 0.0 {
            if let Some(cur_atr) = current_atr {
                // 慢潮共识反转时始终发出平仓退出信号，不受波动率或 EMA 过滤阻塞。
                if vote <= -1 && prev_vote > -1 {
                    direction.exit = Some(Side::Long);
                } else if vote >= 1 && prev_vote < 1 {
                    direction.exit = Some(Side::Short);
                }

                let vol_ok = !use_vol_filter
                    || atr_long.is_some_and(|long_v| {
                        long_v.is_finite()
                            && long_v > 0.0
                            && cur_atr / long_v >= base.min_vol_ratio
                    });

                if vol_ok {
                    let fast_flip_up = fast_dir == 1 && fast_prev == -1 && vote >= 1;
                    let fast_flip_dn = fast_dir == -1 && fast_prev == 1 && vote <= -1;
                    let slow_flip_up = vote >= 1 && prev_vote < 1 && fast_dir == 1;
                    let slow_flip_dn = vote <= -1 && prev_vote > -1 && fast_dir == -1;

                    let ema_ok_long = !use_ema || ema_fast > ema_slow;
                    let ema_ok_short = !use_ema || ema_fast < ema_slow;

                    if (fast_flip_up || (!config.fast_reentry_only && slow_flip_up)) && ema_ok_long
                    {
                        direction.entry = Some(Side::Long);
                        signal_strength = if vote >= full_vote { 1.0 } else { 0.75 };
                    } else if (fast_flip_dn || (!config.fast_reentry_only && slow_flip_dn))
                        && ema_ok_short
                    {
                        direction.entry = Some(Side::Short);
                        signal_strength = if vote <= -full_vote { 1.0 } else { 0.75 };
                    }
                }
            }
        }

        signals.push(ShortSwingV4Signal {
            direction,
            atr: current_atr,
            stop_band: fast_band.filter(|&v| v.is_finite() && v > 0.0),
            signal_strength,
        });
    }

    signals
}

#[cfg(test)]
mod tests {
    use super::*;

    fn bar(open: f64, high: f64, low: f64, close: f64, volume: f64) -> Candle {
        Candle::new(open, high, low, close, volume).unwrap()
    }

    #[test]
    fn config_validation_rejects_invalid_periods_and_multipliers() {
        assert!(ShortSwingConfig::new(1, 4.0, 8.0, 0, 0, 0, 0.0).is_none());
        assert!(ShortSwingConfig::new(20, 0.0, 8.0, 0, 0, 0, 0.0).is_none());
        assert!(ShortSwingConfig::new(20, 8.0, 4.0, 0, 0, 0, 0.0).is_none());
        assert!(ShortSwingConfig::new(20, f64::NAN, 8.0, 0, 0, 0, 0.0).is_none());
        assert!(ShortSwingConfig::new(20, 4.0, 8.0, 48, 0, 0, 0.0).is_none());
        assert!(ShortSwingConfig::new(20, 4.0, 8.0, 48, 48, 0, 0.0).is_none());
        assert!(ShortSwingConfig::new(20, 4.0, 8.0, 0, 0, 20, 0.85).is_none());
        assert!(ShortSwingConfig::new(20, 4.0, 8.0, 0, 0, 80, 0.0).is_none());
        assert!(ShortSwingConfig::new(20, 4.0, 8.0, 0, 0, 0, 0.85).is_none());
        assert!(ShortSwingConfig::new(20, 4.0, 8.0, 0, 0, 0, 0.0).is_some());
        assert!(ShortSwingConfig::new(20, 4.0, 8.0, 48, 192, 80, 0.85).is_some());
    }

    #[test]
    fn signals_are_strictly_causal_across_every_prefix() {
        let mut candles = Vec::new();
        let mut price = 100.0_f64;
        for i in 0..240 {
            let delta = match i {
                0..=29 => -0.5,
                30..=54 => 2.5,
                55..=60 => -4.5, // 上涨中的短线回踩触发快速超级趋势下翻
                61..=95 => 3.5,  // 再度启动触发顺势多头入场
                96..=145 => -3.0,
                146..=151 => 4.5, // 下跌中的短线反弹触发快速超级趋势上翻
                152..=199 => -3.5, // 再度下挫触发顺势空头入场
                _ => 4.0,
            };
            let open = price;
            let close = (price + delta).max(20.0);
            let high = open.max(close) + 0.4;
            let low = (open.min(close) - 0.4).max(1.0);
            candles.push(bar(open, high, low, close, 100.0));
            price = close;
        }
        let cfg = ShortSwingConfig::new(10, 2.0, 4.0, 8, 24, 30, 0.70).unwrap();
        let full = short_swing_signals(&candles, cfg);
        assert!(full.iter().any(|s| s.direction.entry == Some(Side::Long)));
        assert!(full.iter().any(|s| s.direction.entry == Some(Side::Short)));
        assert!(full.iter().any(|s| s.direction.exit == Some(Side::Long)));
        assert!(full.iter().any(|s| s.direction.exit == Some(Side::Short)));

        // 前缀不变性：任何历史时刻的信号不得受未来 K 线影响。
        for end in 0..=candles.len() {
            assert_eq!(short_swing_signals(&candles[..end], cfg), full[..end]);
        }
    }

    #[test]
    fn zero_volume_bars_never_emit_entry_or_exit() {
        let mut candles = Vec::new();
        let mut price = 100.0_f64;
        for i in 0..90 {
            let delta = if i < 30 {
                0.1
            } else if i < 55 {
                -2.0
            } else {
                3.0
            };
            let open = price;
            let close = (price + delta).max(10.0);
            let vol = if i == 55 || i == 60 { 0.0 } else { 50.0 };
            candles.push(bar(
                open,
                open.max(close) + 0.5,
                (open.min(close) - 0.5).max(1.0),
                close,
                vol,
            ));
            price = close;
        }
        let cfg = ShortSwingConfig::new(10, 1.5, 3.0, 0, 0, 0, 0.0).unwrap();
        let out = short_swing_signals(&candles, cfg);
        assert_eq!(out[55].direction, FuturesSignal::default());
        assert_eq!(out[60].direction, FuturesSignal::default());
    }

    #[test]
    fn ema_filter_blocks_counter_trend_entries_but_preserves_exits() {
        let mut candles = Vec::new();
        let mut price = 100.0_f64;
        for i in 0..120 {
            let delta = if i < 80 {
                1.2
            } else if i < 95 {
                -3.0
            } else {
                -4.0
            };
            let open = price;
            let close = (price + delta).max(10.0);
            candles.push(bar(
                open,
                open.max(close) + 0.5,
                (open.min(close) - 0.5).max(1.0),
                close,
                100.0,
            ));
            price = close;
        }
        let no_ema =
            short_swing_signals(&candles, ShortSwingConfig::new(10, 1.5, 3.0, 0, 0, 0, 0.0).unwrap());
        let with_ema = short_swing_signals(
            &candles,
            ShortSwingConfig::new(10, 1.5, 3.0, 12, 60, 0, 0.0).unwrap(),
        );

        let first_exit = no_ema
            .iter()
            .position(|s| s.direction.exit == Some(Side::Long))
            .unwrap();
        assert_eq!(with_ema[first_exit].direction.exit, Some(Side::Long));
        assert_eq!(no_ema[first_exit].direction.entry, Some(Side::Short));
        assert_eq!(with_ema[first_exit].direction.entry, None);
    }

    #[test]
    fn vol_expansion_filter_blocks_low_vol_entries_but_preserves_exits() {
        let mut candles = Vec::new();
        let mut price = 200.0_f64;
        for i in 0..120 {
            // 前 50 根大波动推高长期 ATR，随后波动收敛并缓慢下行触发反转
            let (delta, wick) = if i < 50 {
                (if i % 2 == 0 { 4.0 } else { -3.5 }, 5.0)
            } else {
                (-1.0, 0.3)
            };
            let open = price;
            let close = (price + delta).max(20.0);
            candles.push(bar(
                open,
                open.max(close) + wick,
                (open.min(close) - wick).max(1.0),
                close,
                100.0,
            ));
            price = close;
        }
        let no_vol =
            short_swing_signals(&candles, ShortSwingConfig::new(10, 1.5, 3.0, 0, 0, 0, 0.0).unwrap());
        let with_vol = short_swing_signals(
            &candles,
            ShortSwingConfig::new(10, 1.5, 3.0, 0, 0, 40, 0.85).unwrap(),
        );

        let exit_idx = no_vol
            .iter()
            .enumerate()
            .skip(55)
            .find(|(_, s)| s.direction.exit == Some(Side::Long))
            .map(|(idx, _)| idx)
            .unwrap();
        assert_eq!(with_vol[exit_idx].direction.exit, Some(Side::Long));
        assert_eq!(no_vol[exit_idx].direction.entry, Some(Side::Short));
        assert_eq!(with_vol[exit_idx].direction.entry, None);
    }

    #[test]
    fn v4_config_validation_and_exact_v3_parity() {
        let base_narrow = ShortSwingConfig::new(20, 4.0, 5.0, 0, 0, 0, 0.0).unwrap();
        assert!(ShortSwingV4Config::new(base_narrow, ConsensusMode::SingleSlow, false).is_some());
        assert!(ShortSwingV4Config::new(base_narrow, ConsensusMode::ThreeSpeed, false).is_none());

        let base = ShortSwingConfig::new(10, 2.0, 4.0, 8, 24, 30, 0.70).unwrap();
        let v4_single = ShortSwingV4Config::new(base, ConsensusMode::SingleSlow, false).unwrap();

        let mut candles = Vec::new();
        let mut price = 100.0_f64;
        for i in 0..220 {
            let delta = match i {
                0..=29 => -0.5,
                30..=54 => 2.5,
                55..=60 => -4.5,
                61..=95 => 3.5,
                96..=145 => -3.0,
                146..=151 => 4.5,
                152..=199 => -3.5,
                _ => 4.0,
            };
            let open = price;
            let close = (price + delta).max(20.0);
            candles.push(bar(
                open,
                open.max(close) + 0.4,
                (open.min(close) - 0.4).max(1.0),
                close,
                100.0,
            ));
            price = close;
        }

        let v3 = short_swing_signals(&candles, base);
        let v4 = short_swing_v4_signals(&candles, v4_single);
        assert_eq!(v3.len(), v4.len());
        for (a, b) in v3.iter().zip(&v4) {
            assert_eq!(a.direction, b.direction);
            assert_eq!(a.atr, b.atr);
            assert_eq!(a.stop_band, b.stop_band);
            if b.direction.entry.is_some() {
                assert_eq!(b.signal_strength, 1.0);
            } else {
                assert_eq!(b.signal_strength, 0.0);
            }
        }
    }

    #[test]
    fn v4_three_speed_consensus_and_fast_reentry_only_are_strictly_causal() {
        let mut candles = Vec::new();
        let mut price = 100.0_f64;
        for i in 0..260 {
            let delta = match i {
                0..=29 => -0.4,
                30..=64 => 2.2,
                65..=67 => -3.5, // 上涨中短线回踩触发 fast_st 下翻，但保持 3-speed 慢潮多头共识
                68..=115 => 3.0,
                116..=165 => -2.8,
                166..=168 => 4.2, // 下跌中短线反弹触发 fast_st 上翻，但保持 3-speed 慢潮空头共识
                169..=220 => -3.0,
                _ => 3.5,
            };
            let open = price;
            let close = (price + delta).max(20.0);
            candles.push(bar(
                open,
                open.max(close) + 0.4,
                (open.min(close) - 0.4).max(1.0),
                close,
                100.0,
            ));
            price = close;
        }
        let base = ShortSwingConfig::new(10, 2.0, 4.0, 0, 0, 30, 0.70).unwrap();
        let full_cfg = ShortSwingV4Config::new(base, ConsensusMode::ThreeSpeed, false).unwrap();
        let fast_only_cfg = ShortSwingV4Config::new(base, ConsensusMode::ThreeSpeed, true).unwrap();

        let full_sig = short_swing_v4_signals(&candles, full_cfg);
        let fast_sig = short_swing_v4_signals(&candles, fast_only_cfg);

        assert!(full_sig.iter().any(|s| s.direction.entry == Some(Side::Long)));
        assert!(full_sig.iter().any(|s| s.direction.entry == Some(Side::Short)));
        assert!(fast_sig.iter().any(|s| s.direction.entry == Some(Side::Long)));
        assert!(fast_sig.iter().any(|s| s.direction.entry == Some(Side::Short)));
        // fast_reentry_only 必须是全量入场的真子集，且退出信号与原版完全一致
        let full_entries = full_sig.iter().filter(|s| s.direction.entry.is_some()).count();
        let fast_entries = fast_sig.iter().filter(|s| s.direction.entry.is_some()).count();
        assert!(fast_entries < full_entries);
        for (f, o) in full_sig.iter().zip(&fast_sig) {
            assert_eq!(f.direction.exit, o.direction.exit);
            if o.direction.entry.is_some() {
                assert_eq!(o.direction.entry, f.direction.entry);
                assert!(o.signal_strength == 0.75 || o.signal_strength == 1.0);
            }
        }

        // 严格前缀因果性：历史信号不受未来 K 线影响
        for end in 0..=candles.len() {
            assert_eq!(short_swing_v4_signals(&candles[..end], full_cfg), full_sig[..end]);
            assert_eq!(short_swing_v4_signals(&candles[..end], fast_only_cfg), fast_sig[..end]);
        }
    }
}
