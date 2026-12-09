use std::mem::{size_of, MaybeUninit};
use std::ops::Range;
use std::slice;

use crate::application::evaluate_signals::{
    evaluate_candle_turtle_signals, evaluate_futures_signals, evaluate_short_swing_signals,
    evaluate_short_swing_v4_signals, evaluate_signals, evaluate_turtle_signals, InvalidCandle,
};
use crate::domain::{
    candle_turtle::{CandleTurtleSignal, ConfirmationMode},
    futures_strategy::{FuturesSignal, Side},
    market::{Candle, InvalidOhlcv},
    short_swing::{
        ConsensusMode, ShortSwingConfig, ShortSwingSignal, ShortSwingV4Config, ShortSwingV4Signal,
    },
    strategy::TradeSignal,
    turtle::{TurtlePeriods, TurtleSignal},
};

// ABI 的字段顺序、类型和布局与 Freqtrade 适配器的 ctypes 声明同步，由版本号标识。
#[derive(Clone, Copy)]
#[repr(C)]
struct FfiCandle {
    open: f64,
    high: f64,
    low: f64,
    close: f64,
    volume: f64,
}

impl TryFrom<FfiCandle> for Candle {
    type Error = InvalidOhlcv;

    fn try_from(candle: FfiCandle) -> Result<Self, Self::Error> {
        Self::new(
            candle.open,
            candle.high,
            candle.low,
            candle.close,
            candle.volume,
        )
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
#[repr(C)]
struct FfiSignal {
    enter: u8,
    exit: u8,
}

impl From<TradeSignal> for FfiSignal {
    fn from(signal: TradeSignal) -> Self {
        match signal {
            TradeSignal::Hold => Self { enter: 0, exit: 0 },
            TradeSignal::EnterLong => Self { enter: 1, exit: 0 },
            TradeSignal::ExitLong => Self { enter: 0, exit: 1 },
        }
    }
}

// 追加独立合约接口。现货结构与已发布的 ABI 版本保持兼容。
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
#[repr(C)]
struct FfiFuturesSignal {
    enter_long: u8,
    exit_long: u8,
    enter_short: u8,
    exit_short: u8,
}

impl From<FuturesSignal> for FfiFuturesSignal {
    fn from(signal: FuturesSignal) -> Self {
        Self {
            enter_long: u8::from(signal.entry == Some(Side::Long)),
            exit_long: u8::from(signal.exit == Some(Side::Long)),
            enter_short: u8::from(signal.entry == Some(Side::Short)),
            exit_short: u8::from(signal.exit == Some(Side::Short)),
        }
    }
}

#[derive(Clone, Copy, Debug, Default, PartialEq)]
#[repr(C)]
struct FfiTurtleSignal {
    enter_long: u8,
    exit_long: u8,
    enter_short: u8,
    exit_short: u8,
    atr: f64,
}

impl From<TurtleSignal> for FfiTurtleSignal {
    fn from(signal: TurtleSignal) -> Self {
        let FfiFuturesSignal {
            enter_long,
            exit_long,
            enter_short,
            exit_short,
        } = signal.direction.into();
        Self {
            enter_long,
            exit_long,
            enter_short,
            exit_short,
            atr: signal.atr.unwrap_or_default(),
        }
    }
}

#[derive(Clone, Copy, Debug, Default, PartialEq)]
#[repr(C)]
struct FfiCandleTurtleSignal {
    enter_long: u8,
    exit_long: u8,
    enter_short: u8,
    exit_short: u8,
    strong_long: u8,
    strong_short: u8,
    atr: f64,
}

impl From<CandleTurtleSignal> for FfiCandleTurtleSignal {
    fn from(signal: CandleTurtleSignal) -> Self {
        let FfiFuturesSignal {
            enter_long,
            exit_long,
            enter_short,
            exit_short,
        } = signal.direction.into();
        Self {
            enter_long,
            exit_long,
            enter_short,
            exit_short,
            strong_long: u8::from(signal.strong_entry == Some(Side::Long)),
            strong_short: u8::from(signal.strong_entry == Some(Side::Short)),
            atr: signal.atr.unwrap_or_default(),
        }
    }
}

#[derive(Clone, Copy, Debug, Default, PartialEq)]
#[repr(C)]
struct FfiShortSwingSignal {
    enter_long: u8,
    exit_long: u8,
    enter_short: u8,
    exit_short: u8,
    atr: f64,
    stop_band: f64,
}

impl From<ShortSwingSignal> for FfiShortSwingSignal {
    fn from(signal: ShortSwingSignal) -> Self {
        let FfiFuturesSignal {
            enter_long,
            exit_long,
            enter_short,
            exit_short,
        } = signal.direction.into();
        Self {
            enter_long,
            exit_long,
            enter_short,
            exit_short,
            atr: signal.atr.unwrap_or_default(),
            stop_band: signal.stop_band.unwrap_or_default(),
        }
    }
}

#[derive(Clone, Copy, Debug, Default, PartialEq)]
#[repr(C)]
struct FfiShortSwingV4Signal {
    enter_long: u8,
    exit_long: u8,
    enter_short: u8,
    exit_short: u8,
    atr: f64,
    stop_band: f64,
    signal_strength: f64,
}

impl From<ShortSwingV4Signal> for FfiShortSwingV4Signal {
    fn from(signal: ShortSwingV4Signal) -> Self {
        let FfiFuturesSignal {
            enter_long,
            exit_long,
            enter_short,
            exit_short,
        } = signal.direction.into();
        Self {
            enter_long,
            exit_long,
            enter_short,
            exit_short,
            atr: signal.atr.unwrap_or_default(),
            stop_band: signal.stop_band.unwrap_or_default(),
            signal_strength: signal.signal_strength,
        }
    }
}

#[unsafe(no_mangle)]
extern "C" fn rust_quant_abi_version() -> u32 {
    1
}

// 计算缓冲区的字节地址范围，用于排除超长切片和输入输出重叠。
fn memory_range<T>(pointer: *const T, len: usize) -> Option<Range<usize>> {
    if pointer.is_null() || !pointer.is_aligned() {
        return None;
    }
    let bytes = len.checked_mul(size_of::<T>())?;
    if bytes > isize::MAX as usize {
        return None;
    }
    let start = pointer as usize;
    Some(start..start.checked_add(bytes)?)
}

/// 按输入顺序为每根 K 线写一条信号。成功返回 `0`，缓冲区参数错误返回 `1`，
/// K 线校验失败返回 `2`。整批校验通过后才写入输出。空批次允许传空指针。
///
/// # Safety
///
/// 非空批次中，每个指针通过检查后，所覆盖的 `len` 个连续元素必须位于单个有效的内存分配内。
/// 输入必须已初始化，调用期间保持只读。调用方必须保证输出独占可写，可以传入未初始化的输出内存。
#[unsafe(no_mangle)]
unsafe extern "C" fn rust_quant_signals(
    candles: *const FfiCandle,
    len: usize,
    output: *mut FfiSignal,
) -> i32 {
    unsafe {
        write_signal_batch(candles, len, output, |bars| {
            evaluate_signals(bars.iter().copied().map(Candle::try_from))
        })
    }
}

/// 为永续合约逐根写入多空信号。返回码和整批校验语义与现货入口一致。
///
/// # Safety
///
/// 指针有效性、初始化和独占约定与 `rust_quant_signals` 相同。输出结构为 4 个 `u8`。
#[unsafe(no_mangle)]
unsafe extern "C" fn rust_quant_futures_signals(
    candles: *const FfiCandle,
    len: usize,
    output: *mut FfiFuturesSignal,
) -> i32 {
    unsafe {
        write_signal_batch(candles, len, output, |bars| {
            evaluate_futures_signals(bars.iter().copied().map(Candle::try_from))
        })
    }
}

/// 输出海龟通道信号和 Wilder ATR。ATR 预热时以 `0.0` 表示。无效通道周期返回 `3`，
/// 缓冲区与 K 线的返回码由现货入口约定。
///
/// # Safety
///
/// 指针约定与 `rust_quant_signals` 相同。输出使用 C 布局，四个方向字节后按 C ABI 对齐 `f64` ATR。
#[unsafe(no_mangle)]
unsafe extern "C" fn rust_quant_turtle_signals(
    candles: *const FfiCandle,
    len: usize,
    entry_period: usize,
    exit_period: usize,
    output: *mut FfiTurtleSignal,
) -> i32 {
    let Some(periods) = TurtlePeriods::new(entry_period, exit_period) else {
        return 3;
    };
    unsafe {
        write_signal_batch(candles, len, output, |bars| {
            evaluate_turtle_signals(bars.iter().copied().map(Candle::try_from), periods)
        })
    }
}

/// 在海龟信号上附加日式 K 线确认。模式 `0`、`1`、`2` 分别为原始海龟、
/// 形态确认和仅强突破。无效模式返回 `4`，其余返回码沿用海龟入口。
///
/// # Safety
///
/// 指针约定与 `rust_quant_signals` 相同。输出使用 C 布局，六个方向字节后对齐 `f64` ATR。
#[unsafe(no_mangle)]
unsafe extern "C" fn rust_quant_candle_turtle_signals(
    candles: *const FfiCandle,
    len: usize,
    entry_period: usize,
    exit_period: usize,
    confirmation_mode: u8,
    output: *mut FfiCandleTurtleSignal,
) -> i32 {
    let Some(periods) = TurtlePeriods::new(entry_period, exit_period) else {
        return 3;
    };
    let mode = match confirmation_mode {
        0 => ConfirmationMode::TurtleOnly,
        1 => ConfirmationMode::Candlestick,
        2 => ConfirmationMode::StrongOnly,
        _ => return 4,
    };
    unsafe {
        write_signal_batch(candles, len, output, |bars| {
            evaluate_candle_turtle_signals(
                bars.iter().copied().map(Candle::try_from),
                periods,
                mode,
            )
        })
    }
}

/// 输出双层超级趋势短线波段信号、Wilder ATR 和快速止损轨道价。
/// 无效策略参数返回 `3`，其余返回码与现货/海龟入口一致。
///
/// # Safety
///
/// 指针约定与 `rust_quant_signals` 相同。输出使用 C 布局：四个方向字节后按 C ABI 对齐两个 `f64`。
#[unsafe(no_mangle)]
unsafe extern "C" fn rust_quant_short_swing_signals(
    candles: *const FfiCandle,
    len: usize,
    atr_period: usize,
    fast_mult: f64,
    slow_mult: f64,
    ema_fast_period: usize,
    ema_slow_period: usize,
    atr_long_period: usize,
    min_vol_ratio: f64,
    output: *mut FfiShortSwingSignal,
) -> i32 {
    let Some(config) = ShortSwingConfig::new(
        atr_period,
        fast_mult,
        slow_mult,
        ema_fast_period,
        ema_slow_period,
        atr_long_period,
        min_vol_ratio,
    ) else {
        return 3;
    };
    unsafe {
        write_signal_batch(candles, len, output, |bars| {
            evaluate_short_swing_signals(bars.iter().copied().map(Candle::try_from), config)
        })
    }
}

/// 输出 V4 三速慢潮共识短线波段信号、Wilder ATR、快速止损轨道价和共识信号强度。
/// `consensus_mode`: `0` = 单慢速（兼容 V2/V3），`1` = 三速共识投票（0.75/1.0/1.25×`slow_mult`）。
/// `fast_reentry_only`: `0` = 全量入场，`1` = 仅顺潮回踩再启动。
/// 无效策略参数返回 `3`，无效模式返回 `4`，其余返回码与现货/海龟入口一致。
///
/// # Safety
///
/// 指针约定与 `rust_quant_signals` 相同。输出使用 C 布局：四个方向字节后按 C ABI 对齐三个 `f64`。
#[unsafe(no_mangle)]
unsafe extern "C" fn rust_quant_short_swing_v4_signals(
    candles: *const FfiCandle,
    len: usize,
    atr_period: usize,
    fast_mult: f64,
    slow_mult: f64,
    ema_fast_period: usize,
    ema_slow_period: usize,
    atr_long_period: usize,
    min_vol_ratio: f64,
    consensus_mode: u8,
    fast_reentry_only: u8,
    output: *mut FfiShortSwingV4Signal,
) -> i32 {
    let mode = match consensus_mode {
        0 => ConsensusMode::SingleSlow,
        1 => ConsensusMode::ThreeSpeed,
        _ => return 4,
    };
    let fast_only = match fast_reentry_only {
        0 => false,
        1 => true,
        _ => return 4,
    };
    let Some(base) = ShortSwingConfig::new(
        atr_period,
        fast_mult,
        slow_mult,
        ema_fast_period,
        ema_slow_period,
        atr_long_period,
        min_vol_ratio,
    ) else {
        return 3;
    };
    let Some(config) = ShortSwingV4Config::new(base, mode, fast_only) else {
        return 3;
    };
    unsafe {
        write_signal_batch(candles, len, output, |bars| {
            evaluate_short_swing_v4_signals(bars.iter().copied().map(Candle::try_from), config)
        })
    }
}

/// 调用方保证指针有效。本函数集中校验可从地址和长度判断的约束。
unsafe fn write_signal_batch<Signal, Output: From<Signal>>(
    candles: *const FfiCandle,
    len: usize,
    output: *mut Output,
    evaluate: impl FnOnce(&[FfiCandle]) -> Result<Vec<Signal>, InvalidCandle>,
) -> i32 {
    if len == 0 {
        return 0;
    }
    let (Some(input_range), Some(output_range)) =
        (memory_range(candles, len), memory_range(output, len))
    else {
        return 1;
    };
    if input_range.start < output_range.end && output_range.start < input_range.end {
        return 1;
    }
    // 地址检查已处理空指针、对齐、长度和重叠，内存有效性由调用方保证。
    let candles = unsafe { slice::from_raw_parts(candles, len) };
    let Ok(signals) = evaluate(candles) else {
        return 2;
    };
    // `MaybeUninit` 允许为尚未初始化的输出槽创建切片。
    let output = unsafe { slice::from_raw_parts_mut(output.cast::<MaybeUninit<Output>>(), len) };
    for (slot, signal) in output.iter_mut().zip(signals) {
        slot.write(signal.into());
    }
    0
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::application::evaluate_signals::InvalidCandle;
    use crate::domain::strategy::WARMUP_CANDLES;
    use std::ptr::{null, null_mut};

    const FLAT: FfiCandle = FfiCandle {
        open: 100.0,
        high: 100.5,
        low: 99.5,
        close: 100.0,
        volume: 100.0,
    };

    #[test]
    fn ffi_validates_the_whole_batch_before_writing() {
        let candles = [
            FLAT,
            FfiCandle {
                low: f64::NAN,
                ..FLAT
            },
        ];
        let sentinel = FfiSignal { enter: 7, exit: 7 };
        let mut output = [sentinel; 2];
        assert_eq!(
            evaluate_signals(candles.into_iter().map(Candle::try_from)),
            Err(InvalidCandle { index: 1 })
        );
        assert_eq!(
            unsafe { rust_quant_signals(candles.as_ptr(), candles.len(), output.as_mut_ptr()) },
            2
        );
        assert_eq!(output, [sentinel; 2]);
    }

    #[test]
    fn ffi_writes_signals_to_uninitialized_output() {
        let mut candles = vec![FLAT; WARMUP_CANDLES - 1];
        candles.push(FfiCandle {
            high: 103.5,
            close: 103.0,
            volume: 115.0,
            ..FLAT
        });
        candles.push(FfiCandle {
            open: 103.0,
            high: 103.5,
            low: 98.5,
            close: 99.0,
            volume: 125.0,
        });
        let mut output = vec![MaybeUninit::<FfiSignal>::uninit(); candles.len()];
        assert_eq!(
            unsafe {
                rust_quant_signals(candles.as_ptr(), candles.len(), output.as_mut_ptr().cast())
            },
            0
        );
        let signals: Vec<_> = output
            .into_iter()
            .map(|signal| unsafe { signal.assume_init() })
            .collect();
        assert!(signals[..WARMUP_CANDLES - 1]
            .iter()
            .all(|signal| *signal == FfiSignal { enter: 0, exit: 0 }));
        assert_eq!(signals[WARMUP_CANDLES - 1], FfiSignal { enter: 1, exit: 0 });
        assert_eq!(signals[WARMUP_CANDLES], FfiSignal { enter: 0, exit: 1 });
    }

    #[test]
    fn ffi_handles_empty_and_rejects_malformed_buffers() {
        let mut candle = FLAT;
        assert_eq!(rust_quant_abi_version(), 1);
        assert_eq!(unsafe { rust_quant_signals(null(), 0, null_mut()) }, 0);
        assert_eq!(unsafe { rust_quant_signals(&candle, 1, null_mut()) }, 1);
        let address: *mut FfiCandle = &mut candle;
        assert_eq!(
            unsafe { rust_quant_signals(address, 1, address.cast::<FfiSignal>()) },
            1
        );
    }

    #[test]
    fn futures_ffi_preserves_both_directions_and_rejects_invalid_batch_atomically() {
        use crate::domain::futures_strategy::{reclaim_fixture, WARMUP_CANDLES};

        let long = reclaim_fixture(Side::Long);
        let long_segment_len = long.len();
        let mut candles: Vec<_> = long
            .into_iter()
            .chain(reclaim_fixture(Side::Short))
            .map(|candle| FfiCandle {
                open: candle.open(),
                high: candle.high(),
                low: candle.low(),
                close: candle.close(),
                volume: candle.volume(),
            })
            .collect();
        let mut output = vec![FfiFuturesSignal::default(); candles.len()];
        assert_eq!(size_of::<FfiFuturesSignal>(), 4);
        assert_eq!(
            unsafe {
                rust_quant_futures_signals(candles.as_ptr(), candles.len(), output.as_mut_ptr())
            },
            0
        );
        let first_reclaim = WARMUP_CANDLES - 1;
        assert_eq!(
            output[first_reclaim],
            FfiFuturesSignal {
                enter_long: 1,
                ..Default::default()
            }
        );
        assert_eq!(
            output[first_reclaim + 2],
            FfiFuturesSignal {
                exit_long: 1,
                ..Default::default()
            }
        );
        assert_eq!(
            output[long_segment_len + first_reclaim],
            FfiFuturesSignal {
                enter_short: 1,
                ..Default::default()
            }
        );
        assert_eq!(
            output[long_segment_len + first_reclaim + 2],
            FfiFuturesSignal {
                exit_short: 1,
                ..Default::default()
            }
        );

        let unchanged = output.clone();
        candles.last_mut().unwrap().close = f64::NAN;
        assert_eq!(
            unsafe {
                rust_quant_futures_signals(candles.as_ptr(), candles.len(), output.as_mut_ptr())
            },
            2
        );
        assert_eq!(output, unchanged);
    }

    #[test]
    fn turtle_ffi_reports_atr_direction_and_status() {
        let mut candles = vec![FLAT; 21];
        candles.push(FfiCandle {
            high: 104.0,
            close: 103.0,
            ..FLAT
        });
        candles.push(FfiCandle {
            low: 96.0,
            close: 97.0,
            ..FLAT
        });
        let mut output = vec![FfiTurtleSignal::default(); candles.len()];
        let len = candles.len();
        assert_eq!(
            unsafe {
                rust_quant_turtle_signals(candles.as_ptr(), len, 20, 10, output.as_mut_ptr())
            },
            0
        );
        assert_eq!(output[19].atr, 0.0);
        assert_eq!(output[20].atr, 1.0);
        assert_eq!(output[21].enter_long, 1);
        assert_eq!(output[21].exit_short, 1);
        assert!((output[21].atr - 1.175).abs() < 1e-12);
        assert_eq!(output[22].enter_short, 1);
        assert_eq!(output[22].exit_long, 1);

        let unchanged = output.clone();
        assert_eq!(
            unsafe {
                rust_quant_turtle_signals(candles.as_ptr(), len, 10, 20, output.as_mut_ptr())
            },
            3
        );
        assert_eq!(output, unchanged);
        candles.last_mut().unwrap().volume = -1.0;
        assert_eq!(
            unsafe {
                rust_quant_turtle_signals(candles.as_ptr(), len, 20, 10, output.as_mut_ptr())
            },
            2
        );
        assert_eq!(output, unchanged);
    }

    #[test]
    fn candle_turtle_ffi_extends_the_old_layout_with_strong_directions() {
        let mut candles = vec![FLAT; 160];
        candles.push(FfiCandle {
            high: 104.1,
            low: 99.9,
            close: 104.0,
            ..FLAT
        });
        candles.push(FfiCandle {
            open: 102.0,
            high: 102.1,
            low: 95.9,
            close: 96.0,
            ..FLAT
        });
        let len = candles.len();
        let mut previous = vec![FfiTurtleSignal::default(); len];
        let mut output = vec![FfiCandleTurtleSignal::default(); len];
        assert_eq!(std::mem::offset_of!(FfiCandleTurtleSignal, atr), 8);
        assert_eq!(
            unsafe {
                rust_quant_turtle_signals(candles.as_ptr(), len, 20, 10, previous.as_mut_ptr())
            },
            0
        );
        for mode in 0..=2 {
            assert_eq!(
                unsafe {
                    rust_quant_candle_turtle_signals(
                        candles.as_ptr(),
                        len,
                        20,
                        10,
                        mode,
                        output.as_mut_ptr(),
                    )
                },
                0
            );
            assert_eq!(output[160].strong_long, 1);
            assert_eq!(output[161].strong_short, 1);
            for (old, new) in previous.iter().zip(&output) {
                assert_eq!(old.enter_long, new.enter_long);
                assert_eq!(old.exit_long, new.exit_long);
                assert_eq!(old.enter_short, new.enter_short);
                assert_eq!(old.exit_short, new.exit_short);
                assert_eq!(old.atr, new.atr);
            }
        }
        let unchanged = output.clone();
        assert_eq!(
            unsafe {
                rust_quant_candle_turtle_signals(
                    candles.as_ptr(),
                    len,
                    20,
                    10,
                    3,
                    output.as_mut_ptr(),
                )
            },
            4
        );
        assert_eq!(output, unchanged);
    }

    #[test]
    fn short_swing_ffi_reports_signals_atr_stop_band_and_validates_config() {
        assert_eq!(std::mem::offset_of!(FfiShortSwingSignal, atr), 8);
        assert_eq!(std::mem::offset_of!(FfiShortSwingSignal, stop_band), 16);
        let mut candles = Vec::new();
        let mut price = 100.0_f64;
        for i in 0..160 {
            let delta = match i {
                0..=39 => -1.5,
                40..=99 => 2.5,
                _ => -3.0,
            };
            let open = price;
            let close = (price + delta).max(20.0);
            candles.push(FfiCandle {
                open,
                high: open.max(close) + 0.4,
                low: (open.min(close) - 0.4).max(1.0),
                close,
                volume: 100.0,
            });
            price = close;
        }
        let len = candles.len();
        let mut output = vec![FfiShortSwingSignal::default(); len];
        assert_eq!(
            unsafe {
                rust_quant_short_swing_signals(
                    candles.as_ptr(),
                    len,
                    10,
                    2.0,
                    4.0,
                    0,
                    0,
                    40,
                    0.70,
                    output.as_mut_ptr(),
                )
            },
            0
        );
        assert!(output.iter().any(|s| s.enter_long == 1 && s.atr > 0.0 && s.stop_band > 0.0));
        assert!(output.iter().any(|s| s.exit_long == 1));
        assert!(output.iter().any(|s| s.enter_short == 1));

        let unchanged = output.clone();
        assert_eq!(
            unsafe {
                rust_quant_short_swing_signals(
                    candles.as_ptr(),
                    len,
                    10,
                    5.0,
                    4.0,
                    0,
                    0,
                    0,
                    0.0,
                    output.as_mut_ptr(),
                )
            },
            3
        );
        assert_eq!(output, unchanged);
    }

    #[test]
    fn short_swing_v4_ffi_layout_parity_and_validation() {
        assert_eq!(std::mem::offset_of!(FfiShortSwingV4Signal, atr), 8);
        assert_eq!(std::mem::offset_of!(FfiShortSwingV4Signal, stop_band), 16);
        assert_eq!(std::mem::offset_of!(FfiShortSwingV4Signal, signal_strength), 24);
        assert_eq!(size_of::<FfiShortSwingV4Signal>(), 32);

        let mut candles = Vec::new();
        let mut price = 100.0_f64;
        for i in 0..200 {
            let delta = match i {
                0..=29 => -0.6,
                30..=64 => 2.2,
                65..=67 => -3.5,
                68..=115 => 3.0,
                116..=165 => -2.8,
                _ => 3.2,
            };
            let open = price;
            let close = (price + delta).max(20.0);
            candles.push(FfiCandle {
                open,
                high: open.max(close) + 0.4,
                low: (open.min(close) - 0.4).max(1.0),
                close,
                volume: 100.0,
            });
            price = close;
        }
        let len = candles.len();
        let mut legacy = vec![FfiShortSwingSignal::default(); len];
        let mut v4_single = vec![FfiShortSwingV4Signal::default(); len];
        let mut v4_three = vec![FfiShortSwingV4Signal::default(); len];

        assert_eq!(
            unsafe {
                rust_quant_short_swing_signals(
                    candles.as_ptr(), len, 10, 2.0, 4.0, 0, 0, 30, 0.70, legacy.as_mut_ptr(),
                )
            },
            0
        );
        assert_eq!(
            unsafe {
                rust_quant_short_swing_v4_signals(
                    candles.as_ptr(), len, 10, 2.0, 4.0, 0, 0, 30, 0.70, 0, 0, v4_single.as_mut_ptr(),
                )
            },
            0
        );
        for (a, b) in legacy.iter().zip(&v4_single) {
            assert_eq!(a.enter_long, b.enter_long);
            assert_eq!(a.exit_long, b.exit_long);
            assert_eq!(a.enter_short, b.enter_short);
            assert_eq!(a.exit_short, b.exit_short);
            assert_eq!(a.atr, b.atr);
            assert_eq!(a.stop_band, b.stop_band);
        }

        assert_eq!(
            unsafe {
                rust_quant_short_swing_v4_signals(
                    candles.as_ptr(), len, 10, 2.0, 4.0, 0, 0, 30, 0.70, 1, 1, v4_three.as_mut_ptr(),
                )
            },
            0
        );
        assert!(v4_three.iter().any(|s| s.enter_long == 1 && (s.signal_strength == 0.75 || s.signal_strength == 1.0)));

        let unchanged = v4_three.clone();
        // 非法模式返回 4
        assert_eq!(
            unsafe {
                rust_quant_short_swing_v4_signals(
                    candles.as_ptr(), len, 10, 2.0, 4.0, 0, 0, 30, 0.70, 2, 0, v4_three.as_mut_ptr(),
                )
            },
            4
        );
        assert_eq!(
            unsafe {
                rust_quant_short_swing_v4_signals(
                    candles.as_ptr(), len, 10, 2.0, 4.0, 0, 0, 30, 0.70, 1, 2, v4_three.as_mut_ptr(),
                )
            },
            4
        );
        // 三速模式下 0.75 * slow_mult < fast_mult 返回 3
        assert_eq!(
            unsafe {
                rust_quant_short_swing_v4_signals(
                    candles.as_ptr(), len, 10, 4.0, 5.0, 0, 0, 0, 0.0, 1, 0, v4_three.as_mut_ptr(),
                )
            },
            3
        );
        assert_eq!(v4_three, unchanged);
    }
}
