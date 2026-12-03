//! 读取由 Gate 数据导出器生成的成交、结算资金费及可选标记价。

use crate::domain::research_execution::{MarkBar, MinuteBar};
use std::{
    fs::File,
    io::{BufRead, BufReader},
    path::Path,
};

const HEADER: &str = "timestamp,open,high,low,close,volume,funding_rate";
const MARK_HEADER: &str =
    "timestamp,open,high,low,close,volume,funding_rate,mark_open,mark_high,mark_low,mark_close";

pub struct MarketData {
    pub bars: Vec<MinuteBar>,
    pub marks: Option<Vec<MarkBar>>,
}

pub fn read_market_data(path: &Path) -> Result<MarketData, String> {
    let file = File::open(path).map_err(|error| format!("{}: {error}", path.display()))?;
    let mut lines = BufReader::new(file).lines();
    let header = lines
        .next()
        .transpose()
        .map_err(|error| error.to_string())?;
    let mut result = MarketData {
        bars: Vec::new(),
        marks: match header.as_deref() {
            Some(HEADER) => None,
            Some(MARK_HEADER) => Some(Vec::new()),
            _ => {
                return Err(format!(
                    "{}: expected {HEADER} with optional mark OHLC columns",
                    path.display()
                ))
            }
        },
    };
    for (index, row) in lines.enumerate() {
        let fail = |error: &str| format!("{}:{}: {error}", path.display(), index + 2);
        let row = row.map_err(|error| fail(&error.to_string()))?;
        let mut values = row.split(',');
        let timestamp = values
            .next()
            .and_then(|value| value.parse().ok())
            .ok_or_else(|| fail("expected a UTC timestamp in seconds"))?;
        let mut number = || {
            values
                .next()
                .and_then(|value| value.parse().ok())
                .ok_or_else(|| fail("expected a numeric candle, funding, or mark field"))
        };
        let bar = MinuteBar {
            timestamp,
            open: number()?,
            high: number()?,
            low: number()?,
            close: number()?,
            volume: number()?,
            funding_rate: number()?,
        };
        if let Some(marks) = &mut result.marks {
            marks.push(MarkBar {
                timestamp,
                open: number()?,
                high: number()?,
                low: number()?,
                close: number()?,
            });
        }
        if values.next().is_some() {
            return Err(fail("unexpected extra columns"));
        }
        result.bars.push(bar);
    }
    Ok(result)
}
