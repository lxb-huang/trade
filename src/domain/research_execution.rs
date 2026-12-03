//! ETH 永续研究回放。K 线 OHLCV 只能约束价格范围，资金费名义价值及强平使用近似模型。

use super::{
    daily_target::{DAILY_TARGET_USDT, DEFAULT_LEVERAGE, SHANGHAI_OFFSET_MS},
    market::Candle,
};

const MINUTE_SECONDS: i64 = 60;
const DAY_SECONDS: i64 = 24 * 60 * MINUTE_SECONDS;
const SHANGHAI_OFFSET_SECONDS: i64 = SHANGHAI_OFFSET_MS / 1000;
const INITIAL_WALLET: f64 = 1000.0;
const TRADE_MARGIN: f64 = 20.0;
const NOTIONAL: f64 = TRADE_MARGIN * DEFAULT_LEVERAGE as f64;
const DAILY_LOSS_PAUSE: f64 = 40.0;
const MAINTENANCE_MARGIN_RATE: f64 = 0.003;
const LIQUIDATION_FRACTION: f64 = 1.0 / DEFAULT_LEVERAGE as f64 - MAINTENANCE_MARGIN_RATE;

/// 输入 K 线。保留类型名与原有 CSV 入口兼容，实际跨度取决于 Model。
#[derive(Clone, Copy, Debug)]
pub struct MinuteBar {
    /// UTC 开盘时间戳，单位为秒。
    pub timestamp: i64,
    pub open: f64,
    pub high: f64,
    pub low: f64,
    pub close: f64,
    pub volume: f64,
    /// 在这根 K 线开盘时结算的资金费率。其他时段填零。
    pub funding_rate: f64,
}

/// 同时间段的标记价格。用于估算强平和账面价值。
#[derive(Clone, Copy, Debug)]
pub struct MarkBar {
    pub timestamp: i64,
    pub open: f64,
    pub high: f64,
    pub low: f64,
    pub close: f64,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum EntrySide {
    Long,
    Short,
}

impl EntrySide {
    fn sign(self) -> f64 {
        match self {
            Self::Long => 1.0,
            Self::Short => -1.0,
        }
    }

    fn extremes(self, bar: &MinuteBar) -> (f64, f64) {
        match self {
            Self::Long => (bar.low, bar.high),
            Self::Short => (bar.high, bar.low),
        }
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum IntrabarStopOrder {
    /// 同根 K 线同时穿过止损和估算强平线时，以强平计入。
    Conservative,
    /// 诊断假设，价格在 K 线内连续变动且止损可在估算强平线之前成交。
    StopFirst,
}

#[derive(Clone, Copy, Debug)]
pub struct Model {
    /// 回放 K 线跨度，单位为秒。支持 10 秒和 60 秒。
    pub bar_seconds: i64,
    /// 挂单有效秒数。缺省时等于一根回放 K 线，结束时刻不参与撮合。
    pub passive_order_seconds: Option<i64>,
    /// 相对前一根 K 线收盘价的挂价距离。零表示在当前 K 线开盘跨价成交。
    pub entry_offset: f64,
    /// 标的价格的变动比例，均未乘杠杆。
    pub stop_fraction: f64,
    pub target_fraction: f64,
    pub max_hold_minutes: i64,
    pub fee_each_side: f64,
    /// 仅限开盘未跨价的被动挂单诊断。缺省时所有成交按普通费率计入。
    pub passive_fee_each_side: Option<f64>,
    /// 跨价入场、市价止损、超时和期末平仓模拟的额外不利价差。
    pub slippage: f64,
    pub cooldown_minutes: i64,
    pub intrabar_stop_order: IntrabarStopOrder,
}

impl Model {
    fn execution_fee(self, rested_before_fill: bool) -> f64 {
        if rested_before_fill {
            self.passive_fee_each_side.unwrap_or(self.fee_each_side)
        } else {
            self.fee_each_side
        }
    }
}

#[derive(Clone, Copy, Debug)]
pub struct DailyProfit {
    /// 北京时间午夜所对应的 UTC 秒时间戳。
    pub start: i64,
    pub net: f64,
    pub trades: usize,
}

#[derive(Debug)]
pub struct Evaluation {
    pub daily: Vec<DailyProfit>,
    pub trades: usize,
    pub longs: usize,
    pub shorts: usize,
    pub stopouts: usize,
    pub liquidations: usize,
    pub targets: usize,
    pub time_exits: usize,
    pub force_exits: usize,
    pub net: f64,
    pub fees: f64,
    pub funding: f64,
    /// 按 K 线收盘和每次平仓估值，相对此前峰值的最大回撤比例。
    pub max_drawdown: f64,
}

#[derive(Clone, Copy)]
struct PendingEntry {
    side: EntrySide,
    limit: f64,
    expires_at: i64,
    rested_at_submission: bool,
}

impl PendingEntry {
    fn new(side: EntrySide, bar: &MinuteBar, previous: &MinuteBar, model: Model) -> Self {
        let sign = side.sign();
        let limit = previous.close * (1.0 - sign * model.entry_offset);
        Self {
            side,
            limit,
            expires_at: bar
                .timestamp
                .saturating_add(model.passive_order_seconds.unwrap_or(model.bar_seconds)),
            rested_at_submission: sign * (bar.open - limit) > 0.0,
        }
    }

    fn fill(self, bar: &MinuteBar, model: Model) -> Option<Position> {
        let (adverse, _) = self.side.extremes(bar);
        // 挂单价格在整个有效期内固定。仅当真实成交价格穿过挂价时按挂价成交。
        if bar.volume <= 0.0 || self.side.sign() * (adverse - self.limit) >= 0.0 {
            return None;
        }
        Some(Position::open(
            self.side,
            bar.timestamp,
            self.limit,
            self.rested_at_submission,
            model,
        ))
    }
}

#[derive(Clone, Copy, Debug)]
struct Position {
    side: EntrySide,
    opened: i64,
    price: f64,
    quantity: f64,
    entry_fee: f64,
    funding: f64,
}

#[derive(Clone, Copy)]
enum Exit {
    Stop,
    Liquidation,
    Target,
    Time,
    End,
}

impl Position {
    fn open(side: EntrySide, timestamp: i64, price: f64, rested: bool, model: Model) -> Self {
        Self {
            side,
            opened: timestamp,
            price,
            quantity: NOTIONAL / price,
            entry_fee: NOTIONAL * model.execution_fee(rested),
            funding: 0.0,
        }
    }

    fn exit(self, bar: &MinuteBar, model: Model, mark: Option<&MarkBar>) -> Option<(Exit, f64)> {
        let has_trades = bar.volume > 0.0;
        if !has_trades && mark.is_none() {
            return None;
        }
        let sign = self.side.sign();
        let prices = |fraction: f64| self.price * (1.0 + sign * fraction);
        let liquidation = prices(-LIQUIDATION_FRACTION);
        let stop = prices(-model.stop_fraction);
        let target = prices(model.target_fraction);
        let (adverse, favorable) = self.side.extremes(bar);
        let (liquidation_open, liquidation_adverse) = mark.map_or((bar.open, adverse), |mark| {
            let adverse = match self.side {
                EntrySide::Long => mark.low,
                EntrySide::Short => mark.high,
            };
            (mark.open, adverse)
        });
        let stop_hit = |price: f64, threshold: f64| sign * (price - threshold) <= 0.0;
        let target_hit = |price: f64| sign * (price - target) > 0.0;
        let market_exit = |price: f64| price * (1.0 - sign * model.slippage);
        let assumes_continuous_path = model.intrabar_stop_order == IntrabarStopOrder::StopFirst;
        let liquidation_hit = stop_hit(liquidation_adverse, liquidation);
        let stop_execution = |price: f64| {
            let fill = market_exit(price);
            if assumes_continuous_path
                && (mark.is_none() || liquidation_hit)
                && stop_hit(fill, liquidation)
            {
                (Exit::Liquidation, fill)
            } else {
                (Exit::Stop, fill)
            }
        };
        let may_target = model.entry_offset == 0.0 || bar.timestamp > self.opened;

        // 已有仓位优先处理开盘跳空。被动挂单当根无法知道分时顺序，此处保守保留跌穿风险。
        if bar.timestamp > self.opened {
            if stop_hit(liquidation_open, liquidation) {
                return Some((Exit::Liquidation, liquidation_open));
            }
            if has_trades && stop_hit(bar.open, stop) {
                return Some(stop_execution(bar.open));
            }
            if has_trades && target_hit(bar.open) {
                return Some((Exit::Target, target));
            }
        }
        if has_trades
            && bar.timestamp - self.opened >= model.max_hold_minutes.saturating_mul(MINUTE_SECONDS)
        {
            return Some((Exit::Time, market_exit(bar.open)));
        }
        // 只用 OHLCV 无法知道 K 线内价格路径。诊断模式才假定更近的止损先成交，且滑点可能越过强平线。
        if liquidation_hit {
            if assumes_continuous_path
                && model.stop_fraction < LIQUIDATION_FRACTION
                && !stop_hit(liquidation_open, liquidation)
                // 有独立标记价时，须由成交价穿过止损，才能假定止损先成交。
                && has_trades
                && stop_hit(adverse, stop)
            {
                let stop_trigger = if stop_hit(bar.open, stop) {
                    bar.open
                } else {
                    stop
                };
                Some(stop_execution(stop_trigger))
            } else {
                Some((Exit::Liquidation, liquidation))
            }
        } else if has_trades && stop_hit(adverse, stop) {
            Some(stop_execution(stop))
        } else if has_trades && may_target && target_hit(favorable) {
            Some((Exit::Target, target))
        } else {
            None
        }
    }

    fn fees(self, price: f64, exit_fee_each_side: f64) -> f64 {
        self.entry_fee + self.quantity * price * exit_fee_each_side
    }

    fn net(self, price: f64, exit_fee_each_side: f64, liquidated: bool) -> f64 {
        let price_pnl = (price - self.price) * self.side.sign() * self.quantity;
        let collateral_pnl = if liquidated {
            -TRADE_MARGIN
        } else {
            price_pnl.max(-TRADE_MARGIN)
        };
        collateral_pnl - self.fees(price, exit_fee_each_side) + self.funding
    }
}

impl Evaluation {
    fn settle(
        &mut self,
        day: usize,
        position: Position,
        exit: Exit,
        price: f64,
        exit_fee_each_side: f64,
    ) {
        // Freqtrade 成交流水保留 8 位小数。累计也使用同一精度，防止浮点误差越过每日限额。
        let round_usdt = |value: f64| (value * 100_000_000.0).round() / 100_000_000.0;
        let net =
            round_usdt(position.net(price, exit_fee_each_side, matches!(exit, Exit::Liquidation)));
        self.trades += 1;
        match position.side {
            EntrySide::Long => self.longs += 1,
            EntrySide::Short => self.shorts += 1,
        }
        match exit {
            Exit::Stop => self.stopouts += 1,
            Exit::Liquidation => self.liquidations += 1,
            Exit::Target => self.targets += 1,
            Exit::Time => self.time_exits += 1,
            Exit::End => self.force_exits += 1,
        }
        self.net = round_usdt(self.net + net);
        self.fees += position.fees(price, exit_fee_each_side);
        self.funding += position.funding;
        self.daily[day].net = round_usdt(self.daily[day].net + net);
        self.daily[day].trades += 1;
    }
}

/// 回放由调用方冻结的可执行信号。时间窗口为完整的北京时间自然日，右端不包含。
/// `signals[i]` 只允许由 bar i 开盘前的已完成数据给出，每个信号只尝试一次。
pub fn simulate(
    bars: &[MinuteBar],
    signals: &[Option<EntrySide>],
    start: i64,
    end: i64,
    model: Model,
) -> Result<Evaluation, String> {
    simulate_with_marks(bars, signals, start, end, model, None)
}

/// 可选独立标记价驱动强平、账面估值与资金费名义价值。订单成交仍使用实际成交 K 线。
/// 标记价与成交价的同根 K 线都缺少逐笔顺序，StopFirst 仍是诊断假设。
pub fn simulate_with_marks(
    bars: &[MinuteBar],
    signals: &[Option<EntrySide>],
    start: i64,
    end: i64,
    model: Model,
    marks: Option<&[MarkBar]>,
) -> Result<Evaluation, String> {
    let bar_seconds = model.bar_seconds;
    if !matches!(bar_seconds, 10 | MINUTE_SECONDS) {
        return Err("expected a 10-second or 60-second replay cadence".into());
    }
    let start_of_day =
        |timestamp: i64| timestamp.rem_euclid(DAY_SECONDS) == DAY_SECONDS - SHANGHAI_OFFSET_SECONDS;
    if bars.len() != signals.len()
        || start < 0
        || end <= start
        || !start_of_day(start)
        || !start_of_day(end)
    {
        return Err("expected one signal per bar and complete Asia/Shanghai calendar days".into());
    }
    if marks.is_some_and(|marks| marks.len() != bars.len()) {
        return Err("expected one aligned mark bar for every trade bar".into());
    }
    let proportion = |value: f64| (0.0..1.0).contains(&value);
    if model
        .passive_order_seconds
        .is_some_and(|seconds| seconds < bar_seconds || seconds % bar_seconds != 0)
        || !proportion(model.entry_offset)
        || !proportion(model.fee_each_side)
        || model
            .passive_fee_each_side
            .is_some_and(|fee| !proportion(fee) || fee > model.fee_each_side)
        || !proportion(model.slippage)
        || !proportion(model.stop_fraction)
        || model.stop_fraction == 0.0
        || !proportion(model.target_fraction)
        || model.target_fraction == 0.0
        || model.max_hold_minutes <= 0
        || model.cooldown_minutes < 0
    {
        return Err("invalid simulated price, fee, or timing assumptions".into());
    }
    let first = bars.partition_point(|bar| bar.timestamp < start);
    let last = bars.partition_point(|bar| bar.timestamp < end);
    if i64::try_from(last.saturating_sub(first)) != Ok((end - start) / bar_seconds) {
        return Err("incomplete bar coverage for the simulation window".into());
    }
    let window = &bars[first..last];
    let mark_window = marks.map(|marks| &marks[first..last]);
    for (offset, bar) in window.iter().enumerate() {
        if bar.timestamp != start + offset as i64 * bar_seconds
            || Candle::new(bar.open, bar.high, bar.low, bar.close, bar.volume).is_err()
            || !bar.funding_rate.is_finite()
        {
            return Err(format!(
                "invalid or discontinuous bar at UTC timestamp {}",
                bar.timestamp
            ));
        }
        if let Some(mark) = mark_window.map(|marks| &marks[offset]) {
            if mark.timestamp != bar.timestamp
                || Candle::new(mark.open, mark.high, mark.low, mark.close, 0.0).is_err()
            {
                return Err(format!(
                    "invalid or misaligned mark bar at UTC timestamp {}",
                    bar.timestamp
                ));
            }
        }
    }
    if model.entry_offset > 0.0
        && signals[first].is_some()
        && (first == 0
            || bars[first - 1].timestamp != start - bar_seconds
            || !bars[first - 1].close.is_finite()
            || bars[first - 1].close <= 0.0)
    {
        return Err("a passive signal on the first bar needs the previous close".into());
    }

    let mut result = Evaluation {
        daily: (start..end)
            .step_by(DAY_SECONDS as usize)
            .map(|start| DailyProfit {
                start,
                net: 0.0,
                trades: 0,
            })
            .collect(),
        trades: 0,
        longs: 0,
        shorts: 0,
        stopouts: 0,
        liquidations: 0,
        targets: 0,
        time_exits: 0,
        force_exits: 0,
        net: 0.0,
        fees: 0.0,
        funding: 0.0,
        max_drawdown: 0.0,
    };
    let mut position: Option<Position> = None;
    let mut pending: Option<PendingEntry> = None;
    let mut next_entry = start;
    let mut peak = INITIAL_WALLET;
    for (offset, bar) in window.iter().enumerate() {
        let day = ((bar.timestamp - start) / DAY_SECONDS) as usize;
        let day_net = result.daily[day].net;
        let index = first + offset;
        let mark = mark_window.map(|marks| &marks[offset]);
        let mark_close = mark.map_or(bar.close, |mark| mark.close);
        if let Some(held) = position.as_mut() {
            // 资金费只收付开盘时已有仓位，正费率时多头支付、空头收到。
            let settlement_price = mark.map_or(bar.close, |mark| mark.open);
            held.funding -= held.side.sign() * held.quantity * settlement_price * bar.funding_rate;
        } else if index + 1 < last
            && bar.timestamp >= next_entry
            && INITIAL_WALLET + result.net >= TRADE_MARGIN + 2.0 * NOTIONAL * model.fee_each_side
            && day_net > -DAILY_LOSS_PAUSE
            && day_net < DAILY_TARGET_USDT
        {
            if model.entry_offset == 0.0 {
                if bar.volume > 0.0 {
                    position = signals[index].map(|side| {
                        let price = bar.open * (1.0 + side.sign() * model.slippage);
                        Position::open(side, bar.timestamp, price, false, model)
                    });
                }
            } else {
                // 到期后才接受新信号。尚未到期的挂单保留最初的价格和方向。
                pending = pending.filter(|order| bar.timestamp < order.expires_at);
                if pending.is_none() {
                    pending = signals[index]
                        .zip(index.checked_sub(1))
                        .map(|(side, previous)| {
                            PendingEntry::new(side, bar, &bars[previous], model)
                        });
                }
                position = pending.and_then(|order| order.fill(bar, model));
                if position.is_some() {
                    pending = None;
                }
            }
        }

        if let Some(held) = position {
            let mut exit = held.exit(bar, model, mark);
            if exit.is_none() && index + 1 == last {
                // 回放结束按成交收盘价估计强制平仓，区别于可从成交量确认的普通离场。
                exit = Some((
                    Exit::End,
                    bar.close * (1.0 - held.side.sign() * model.slippage),
                ));
            }
            if let Some((reason, fill)) = exit {
                // 已在此前 K 线开仓的目标价单才假定提前挂出。其余离场按主动费率结算。
                let rested_target = matches!(reason, Exit::Target) && bar.timestamp > held.opened;
                result.settle(day, held, reason, fill, model.execution_fee(rested_target));
                position = None;
                next_entry = bar
                    .timestamp
                    .saturating_add(model.cooldown_minutes.saturating_mul(MINUTE_SECONDS));
            }
        }

        // 每根 K 线估值预留按主动费率立即平仓的成本。
        let unrealized =
            position.map_or(0.0, |held| held.net(mark_close, model.fee_each_side, false));
        let equity = INITIAL_WALLET + result.net + unrealized;
        if !equity.is_finite() {
            return Err(format!(
                "invalid wallet equity at UTC timestamp {}",
                bar.timestamp
            ));
        }
        peak = peak.max(equity);
        result.max_drawdown = result.max_drawdown.max((peak - equity) / peak);
    }
    Ok(result)
}

#[cfg(test)]
mod tests {
    use super::*;

    const FIRST_DAY: i64 = DAY_SECONDS - SHANGHAI_OFFSET_SECONDS;

    fn fixture(days: i64) -> (Vec<MinuteBar>, Vec<Option<EntrySide>>) {
        fixture_with_cadence(days, MINUTE_SECONDS)
    }

    fn fixture_with_cadence(
        days: i64,
        bar_seconds: i64,
    ) -> (Vec<MinuteBar>, Vec<Option<EntrySide>>) {
        let bars: Vec<_> = (FIRST_DAY..FIRST_DAY + days * DAY_SECONDS)
            .step_by(bar_seconds as usize)
            .map(|timestamp| MinuteBar {
                timestamp,
                open: 100.0,
                high: 100.0,
                low: 100.0,
                close: 100.0,
                volume: 1.0,
                funding_rate: 0.0,
            })
            .collect();
        let signals = vec![None; bars.len()];
        (bars, signals)
    }

    fn model() -> Model {
        Model {
            bar_seconds: MINUTE_SECONDS,
            passive_order_seconds: None,
            entry_offset: 0.0,
            stop_fraction: 0.001,
            target_fraction: 0.001,
            max_hold_minutes: 10,
            fee_each_side: 0.0,
            passive_fee_each_side: None,
            slippage: 0.0,
            cooldown_minutes: 0,
            intrabar_stop_order: IntrabarStopOrder::Conservative,
        }
    }

    fn marks_from(bars: &[MinuteBar]) -> Vec<MarkBar> {
        bars.iter()
            .map(|bar| MarkBar {
                timestamp: bar.timestamp,
                open: bar.open,
                high: bar.high,
                low: bar.low,
                close: bar.close,
            })
            .collect()
    }

    #[test]
    fn passive_limit_rests_at_original_price_until_exclusive_expiry() {
        let sample = MinuteBar {
            timestamp: 60,
            open: 100.0,
            high: 100.0,
            low: 100.0,
            close: 100.0,
            volume: 1.0,
            funding_rate: 0.0,
        };
        let config = Model {
            bar_seconds: 10,
            passive_order_seconds: Some(60),
            entry_offset: 0.001,
            ..model()
        };
        let pending = PendingEntry::new(EntrySide::Long, &sample, &sample, config);
        assert!(pending.fill(&sample, config).is_none());
        let matching = MinuteBar {
            timestamp: 110,
            low: 99.8,
            ..sample
        };
        assert_eq!(pending.expires_at, 120);
        assert!((pending.fill(&matching, config).unwrap().price - 99.9).abs() < 1e-10);
        let inactive = MinuteBar {
            volume: 0.0,
            ..matching
        };
        assert!(pending.fill(&inactive, config).is_none());
    }

    #[test]
    fn overlapping_stop_and_target_use_stop_for_both_sides() {
        let (mut bars, mut signals) = fixture(1);
        for (index, side) in [EntrySide::Long, EntrySide::Short].into_iter().enumerate() {
            signals[index] = Some(side);
            bars[index].high = 100.15;
            bars[index].low = 99.85;
        }
        let result =
            simulate(&bars, &signals, FIRST_DAY, FIRST_DAY + DAY_SECONDS, model()).unwrap();
        assert_eq!((result.longs, result.shorts, result.stopouts), (1, 1, 2));
        assert_eq!(result.net, -8.0);
    }

    #[test]
    fn passive_fill_requires_strict_through_and_cannot_immediately_take_profit() {
        let (mut bars, mut signals) = fixture(1);
        let model = Model {
            entry_offset: 0.0005,
            ..model()
        };
        let limit = 100.0 * (1.0 - model.entry_offset);
        signals[1] = Some(EntrySide::Long);
        bars[1].low = limit;
        signals[2] = Some(EntrySide::Long);
        bars[2].low = limit - 0.001;
        bars[2].high = 100.2;
        bars[3].low = 99.8;
        let result = simulate(&bars, &signals, FIRST_DAY, FIRST_DAY + DAY_SECONDS, model).unwrap();
        assert_eq!((result.trades, result.targets, result.stopouts), (1, 0, 1));
        assert_eq!(result.net, -4.0);
    }

    #[test]
    fn funding_and_fees_settle_on_shanghai_close_day() {
        let (mut bars, mut signals) = fixture(2);
        let midnight = (DAY_SECONDS / MINUTE_SECONDS) as usize;
        signals[midnight - 1] = Some(EntrySide::Long);
        bars[midnight].funding_rate = 0.0001;
        let model = Model {
            fee_each_side: 0.00075,
            max_hold_minutes: 1,
            ..model()
        };
        let result = simulate(
            &bars,
            &signals,
            FIRST_DAY,
            FIRST_DAY + 2 * DAY_SECONDS,
            model,
        )
        .unwrap();
        assert_eq!(
            (result.time_exits, result.fees, result.funding),
            (1, 6.0, -0.4)
        );
        assert_eq!(result.daily[0].net, 0.0);
        assert_eq!(result.daily[1].start, FIRST_DAY + DAY_SECONDS);
        assert_eq!(result.daily[1].net, -6.4);

        signals[midnight - 1] = Some(EntrySide::Short);
        let result = simulate(
            &bars,
            &signals,
            FIRST_DAY,
            FIRST_DAY + 2 * DAY_SECONDS,
            model,
        )
        .unwrap();
        assert_eq!(result.daily[1].net, -5.6);
    }

    #[test]
    fn opening_gap_through_liquidation_consumes_isolated_margin() {
        let (mut bars, mut signals) = fixture(1);
        signals[0] = Some(EntrySide::Long);
        bars[1] = MinuteBar {
            open: 95.0,
            low: 95.0,
            high: 95.0,
            close: 95.0,
            ..bars[1]
        };
        let result =
            simulate(&bars, &signals, FIRST_DAY, FIRST_DAY + DAY_SECONDS, model()).unwrap();
        assert_eq!(
            (result.liquidations, result.stopouts, result.net),
            (1, 0, -20.0)
        );
    }

    #[test]
    fn realized_daily_loss_pauses_new_entries_until_next_day() {
        let (mut bars, mut signals) = fixture(2);
        for (bar, signal) in bars.iter_mut().zip(&mut signals) {
            bar.low = 99.85;
            *signal = Some(EntrySide::Long);
        }
        let result = simulate(
            &bars,
            &signals,
            FIRST_DAY,
            FIRST_DAY + 2 * DAY_SECONDS,
            model(),
        )
        .unwrap();
        assert_eq!(result.stopouts, 20);
        assert_eq!((result.daily[0].net, result.daily[1].net), (-40.0, -40.0));
    }

    #[test]
    fn stop_first_diagnoses_liquidation_wicks_but_respects_gaps_and_slippage() {
        let (mut bars, mut signals) = fixture(1);
        signals[1] = Some(EntrySide::Long);
        bars[1].low = 99.94;
        bars[2].low = 99.6;
        let conservative = Model {
            entry_offset: 0.0005,
            ..model()
        };
        let optimistic = Model {
            intrabar_stop_order: IntrabarStopOrder::StopFirst,
            ..conservative
        };
        let replay = |bars: &[MinuteBar], model| {
            simulate(bars, &signals, FIRST_DAY, FIRST_DAY + DAY_SECONDS, model).unwrap()
        };

        let original = replay(&bars, conservative);
        let continuous = replay(&bars, optimistic);
        assert_eq!((original.liquidations, original.net), (1, -20.0));
        assert_eq!((continuous.stopouts, continuous.net), (1, -4.0));

        let slipped = replay(
            &bars,
            Model {
                slippage: 0.0012,
                ..optimistic
            },
        );
        assert_eq!((slipped.liquidations, slipped.net), (1, -20.0));

        // 被动挂单成交的那根线开盘就越过强平价，无法假定能在更接近入场价处止损。
        bars[1].open = 99.7;
        bars[1].low = 99.69;
        let gapped = replay(&bars, optimistic);
        assert_eq!((gapped.liquidations, gapped.net), (1, -20.0));
    }

    #[test]
    fn resting_entry_and_later_target_receive_passive_fee() {
        let (mut bars, mut signals) = fixture(1);
        signals[1] = Some(EntrySide::Long);
        bars[1].low = 99.94;
        bars[2].high = 100.11;
        let diagnostic = Model {
            entry_offset: 0.0005,
            fee_each_side: 0.00075,
            passive_fee_each_side: Some(0.0002),
            ..model()
        };
        let replay = |bars: &[MinuteBar], model| {
            simulate(bars, &signals, FIRST_DAY, FIRST_DAY + DAY_SECONDS, model).unwrap()
        };

        let result = replay(&bars, diagnostic);
        assert_eq!((result.targets, result.net), (1, 2.3992));
        assert!((result.fees - 1.6008).abs() < 1e-10);
        // 被动建仓后，估值时仍预留主动退出的手续费。
        assert!((0.0017..0.002).contains(&result.max_drawdown));

        let baseline = replay(
            &bars,
            Model {
                passive_fee_each_side: None,
                ..diagnostic
            },
        );
        assert_eq!((baseline.targets, baseline.net), (1, -2.003));

        bars[2].low = 99.8;
        let stop = replay(&bars, diagnostic);
        assert_eq!((stop.stopouts, stop.net), (1, -7.797));
        assert!((stop.fees - 3.797).abs() < 1e-10);

        bars[1].open = 99.94;
        bars[2].low = 100.0;
        let crossed_open = replay(&bars, diagnostic);
        assert_eq!((crossed_open.targets, crossed_open.net), (1, 0.1992));
        assert!((crossed_open.fees - 3.8008).abs() < 1e-10);
    }

    #[test]
    fn market_entry_and_same_minute_target_use_active_fee() {
        let (mut bars, mut signals) = fixture(1);
        signals[1] = Some(EntrySide::Short);
        bars[1].low = 99.89;
        let diagnostic = Model {
            fee_each_side: 0.00075,
            passive_fee_each_side: Some(0.0002),
            ..model()
        };
        let result = simulate(
            &bars,
            &signals,
            FIRST_DAY,
            FIRST_DAY + DAY_SECONDS,
            diagnostic,
        )
        .unwrap();
        assert_eq!((result.shorts, result.targets, result.net), (1, 1, -1.997));
        assert!((result.fees - 5.997).abs() < 1e-10);
    }

    #[test]
    fn ten_second_bars_localize_stop_before_later_liquidation_wick() {
        let (mut minute_bars, mut minute_signals) = fixture(1);
        minute_signals[0] = Some(EntrySide::Long);
        minute_bars[1].low = 99.70;
        let coarse = simulate(
            &minute_bars,
            &minute_signals,
            FIRST_DAY,
            FIRST_DAY + DAY_SECONDS,
            model(),
        )
        .unwrap();
        assert_eq!(
            (coarse.liquidations, coarse.stopouts, coarse.net),
            (1, 0, -20.0)
        );

        // 同一分钟有相同的 OHLC，但先到止损，再由较晚的十秒子 K 线越过强平线。
        let (mut bars, mut signals) = fixture_with_cadence(1, 10);
        signals[0] = Some(EntrySide::Long);
        bars[6].low = 99.88;
        bars[11].low = 99.70;
        let fine = simulate(
            &bars,
            &signals,
            FIRST_DAY,
            FIRST_DAY + DAY_SECONDS,
            Model {
                bar_seconds: 10,
                ..model()
            },
        )
        .unwrap();
        assert_eq!((fine.liquidations, fine.stopouts, fine.net), (0, 1, -4.0));
    }

    #[test]
    fn ten_second_replay_checks_cadence_and_uses_elapsed_minutes_for_timeout() {
        let (mut bars, mut signals) = fixture_with_cadence(1, 10);
        signals[0] = Some(EntrySide::Long);
        bars[6].open = 100.08;
        bars[6].high = 100.08;
        let model = Model {
            bar_seconds: 10,
            max_hold_minutes: 1,
            ..model()
        };
        let result = simulate(&bars, &signals, FIRST_DAY, FIRST_DAY + DAY_SECONDS, model).unwrap();
        assert_eq!((result.time_exits, result.net), (1, 3.2));

        bars[4].timestamp += 1;
        let error =
            simulate(&bars, &signals, FIRST_DAY, FIRST_DAY + DAY_SECONDS, model).unwrap_err();
        assert!(error.contains("discontinuous bar"));
    }

    #[test]
    fn mark_data_distinguishes_a_traded_stop_from_a_liquidation() {
        let (mut bars, mut signals) = fixture(1);
        signals[0] = Some(EntrySide::Long);
        let mut marks = marks_from(&bars);
        bars[1].low = 99.7;
        let proxy = simulate(&bars, &signals, FIRST_DAY, FIRST_DAY + DAY_SECONDS, model()).unwrap();
        assert_eq!((proxy.liquidations, proxy.net), (1, -20.0));

        let replay = |bars: &[MinuteBar], marks: &[MarkBar], model| {
            simulate_with_marks(
                bars,
                &signals,
                FIRST_DAY,
                FIRST_DAY + DAY_SECONDS,
                model,
                Some(marks),
            )
            .unwrap()
        };
        let separate = replay(&bars, &marks, model());
        assert_eq!(
            (separate.liquidations, separate.stopouts, separate.net),
            (0, 1, -4.0)
        );

        // 一开盘就触及标记价强平线，优先于由实际成交价引发的止损。
        bars[1].open = 99.85;
        marks[1].open = 99.7;
        marks[1].low = 99.7;
        let diagnostic = Model {
            intrabar_stop_order: IntrabarStopOrder::StopFirst,
            ..model()
        };
        let gap = replay(&bars, &marks, diagnostic);
        assert_eq!((gap.liquidations, gap.stopouts, gap.net), (1, 0, -20.0));

        // 整根 K 线无成交也可能发生标记价强平。不能凭空假定止损已成交。
        bars[1].volume = 0.0;
        marks[1].open = 100.0;
        let without_trade = replay(&bars, &marks, diagnostic);
        assert_eq!((without_trade.liquidations, without_trade.stopouts), (1, 0));
    }

    #[test]
    fn marks_value_open_equity_and_funding_with_strict_alignment() {
        let (mut bars, mut signals) = fixture(1);
        signals[0] = Some(EntrySide::Long);
        let mut marks = marks_from(&bars);
        marks[0].low = 99.85;
        marks[0].close = 99.85;
        bars[1].funding_rate = 0.001;
        marks[1].high = 100.05;
        marks[1].close = 100.05;
        let model = Model {
            max_hold_minutes: 1,
            ..model()
        };
        let replay = |marks: &[MarkBar]| {
            simulate_with_marks(
                &bars,
                &signals,
                FIRST_DAY,
                FIRST_DAY + DAY_SECONDS,
                model,
                Some(marks),
            )
        };
        let result = replay(&marks).unwrap();
        assert_eq!((result.time_exits, result.net), (1, -4.0));
        assert!((result.funding + 4.0).abs() < 1e-10);
        assert!((0.0059..0.0061).contains(&result.max_drawdown));

        marks[1].timestamp += 10;
        assert!(replay(&marks).unwrap_err().contains("misaligned mark bar"));
    }
}
