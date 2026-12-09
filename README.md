# Rust + Freqtrade 量化交易研究系统

Rust 计算信号，Freqtrade 2026.11 负责连接交易所、管理仓位、执行回测和模拟撮合。仓库目前提供两套主力多币种组合策略：

- **多币种双层超级趋势短线波段策略（`RustShortSwing`，`short-swing-3.0`，5m / 15m / 30m）**：面向短线波段与 2021–2026 跨牛熊超高复利收益，默认配置 `user_data/config.short-swing.json`（V3 `30m` 5x 千倍主力档），另附 `user_data/config.short-swing-v3-6x.json`（V3 `30m` 6x 极限档）、`user_data/config.short-swing-balanced.json`（V2 `30m` 无加仓低回撤档）、`user_data/config.short-swing-5m.json`（V2 `5m` 全天候档）和 `user_data/config.short-swing-15m.json`（V2 `15m` 档）；
- **多币种波动率定仓海龟策略（P5，`RustTurtlePortfolioP5`，4h）**：中长线趋势组合，使用 `user_data/config.turtle-p5.json`；旧版蜡烛图海龟策略保留在 `user_data/config.candle-turtle.json`。

## 多币种双层超级趋势短线波段策略（5m / 15m / 30m，V3）

`src/domain/short_swing.rs` 与 `src/adapters/ffi.rs`（`rust_quant_short_swing_signals`）实现了严格因果、零未来函数的 **双层超级趋势非对称短线波段引擎**，`user_data/strategies/RustShortSwing.py`（`short-swing-3.0`）将其接入 Gate 的 BTC、ETH、SOL USDT 逐仓永续合约：

1. **双层超级趋势非对称结构**：慢速超级趋势（`slow_mult`）界定当前波段主潮并在反向突破时发出波段平仓退出信号；快速超级趋势（`fast_mult`）仅在主潮同向翻转时触发顺势波段入场，避免震荡追高；
2. **因果 ATR 波动率扩张门控（V2 升级）**：短期/长期 Wilder ATR 比值过滤（`ATR(atr_period) / ATR(atr_long_period) >= min_vol_ratio`，如 `0.80–0.85`），自动跳过死水横盘期的假突破入场磨损，同时永不阻断已有持仓的退出信号；
3. **浮盈金字塔加仓 + 加权均价保本止损锁（V3 升级）**：严格在已完成 `30m` 收盘边界评估（严禁盘中 5m 针刺追高），当持仓浮盈达到 `+4.0 × entry_atr` 且主潮未反转时，触发 1 次波动率等风险顺势加仓，并立即通过 `custom_stoploss(after_fill=True)` 将合并仓位止损上移至 **加权均价 + 0.2%（保本锁）**，同时保持 Gate 真实逐仓风险档位与 `0.60 / leverage` 强平前安全距离校验；
4. **三币种独立并发 + 冷却保护**：BTC、ETH、SOL 各自独立占用 1 仓（上限 3 仓），平仓后冷却 2 根 K 线防止短线连击磨损；支持 `5m` / `15m` / `30m` 三种周期一键切换，策略入口强制仅允许回测与模拟（`dry_run`）。

```powershell
cargo build --release --locked --lib
.\.venv\Scripts\python.exe scripts/import_gate_short_swing_history.py --download
.\.venv\Scripts\python.exe scripts/run_short_swing_backtest.py --preset 30m_v3_5x --gate-metadata target/gate-candle-turtle-metadata.json
.\.venv\Scripts\python.exe -m freqtrade trade -c user_data/config.short-swing.json
```

使用 1,000 USDT 起始钱包、Gate 官方历史 5m 成交与 2021–2026 真实资金费结算记录（2025-11 至 2026-11 叠加 Gate 官方 1h 标记价，其余区间使用 Gate 1h 成交价近似标记价；15m/30m 使用 `5m` 撮合细节；锁定 Gate 公开合约精度与逐仓风险档位），按 **2021–2024 开发期锁定参数 → 2025–2026 样本外验证 → 2021–2026 全段与 0.100% 压力费率审计**，原生 Freqtrade 完整审计结果保存在 `user_data/backtest_reports/short-swing-backtest/gate-20261208-v3/summary.json`（V2/V1 留档于 `gate-20261207-v2/`、`gate-20261207/`）：

| 周期与配置（V3 / V2） | 2021–2024 开发期 (0.075%) | 2025–2026 样本外 (0.075%) | **2021–2026 全段 (0.075%)** | 2021–2026 压力费率 (0.100%) | 成交笔数 / 中位持仓 | 报告回撤（平仓） / 卡玛 | 2021–2026 逐年收益 (0.075%) |
| --- | ---: | ---: | ---: | ---: | :---: | :---: | --- |
| **V3 30m 5x 主力千倍档（默认）** (`config.short-swing.json`) | +24,351.71% | **+293.71%** | **+100,517.84%** (1,006,178 USDT) | **+47,081.55%** (471,815 USDT) | 1,254 笔 / **26.0h** | 65.79% (55.29%) / 3.36 | +1,031% / +97% / +474% / +91% / +157% / +60% |
| **V3 30m 6x 极限千倍档** (`config.short-swing-v3-6x.json`) | +35,181.65% | **+217.52%** | **+108,017.73%** (1,081,177 USDT) | **+48,233.54%** (483,335 USDT) | 1,266 笔 / **25.2h** | 65.22% (55.68%) / **3.45** | +1,173% / +118% / +531% / +101% / +139% / +28% |
| **V2 30m 无加仓低回撤档** (`config.short-swing-balanced.json`) | +3,021.30% | **+159.40%** | **+7,921.60%** (80,216 USDT) | **+5,358.62%** (54,586 USDT) | 1,040 笔 / 48.5h | **54.67% (47.84%)** / 2.00 | +284% / +17% / +246% / +100% / +88% / +36% |
| **V2 5m 全天候档** (`config.short-swing-5m.json`) | +1,690.17% | **+147.58%** | **+4,060.71%** (41,607 USDT) | **+2,561.54%** (26,615 USDT) | 1,554 笔 / 42.6h | 61.01% (56.20%) / 1.43 | +148% / +142% / +118% / +36% / +11% / +110% |
| **V2 15m 纯双层档** (`config.short-swing-15m.json`) | +2,824.89% | +20.04% | **+3,092.88%** (31,929 USDT) | **+2,014.07%** (21,141 USDT) | 1,395 笔 / 42.2h | 62.77% (54.73%) / 1.26 | +85% / +168% / +189% / +103% / +2% / +8% |

### 双线两次加仓研究配置（30m，5 倍逐仓）

显式选择 `user_data/config.short-swing-two-adds-5x.json` 可对 BTC、ETH、SOL 的 USDT 逐仓永续合约运行回测或模拟盘。开多时，BTC 的 30 分钟收盘价须高于 72 小时前。SOL 开多和开空还分别要求最近已完成的小时 K 线收盘价高于和低于 480 小时前。各币种开空均要求小时对数收益率的 72 小时标准差与 480 小时标准差之比至少为 `0.80`。

首仓浮盈达到 `1.5 ATR` 后可提前把止损移至开仓价。价格相对最近一笔入场顺势移动 `4 ATR` 时评估加仓，最多两次。两个距离都以首次入场信号的 ATR 为基准。

回测需要每个合约的 `1h` 永续成交 K 线，并使用既有的 30 分钟信号、5 分钟撮合和资金费数据。以下命令使用归档数据，从 2021-01-01 00:00 UTC 回测至 2026-12-08 08:00 UTC，结束时间不计入回测。

```powershell
.\.venv\Scripts\python.exe scripts/run_short_swing_backtest.py `
    --config user_data/config.short-swing-two-adds-5x.json --preset config `
    --datadir target/gate-short-swing-20261208 `
    --gate-metadata target/gate-candle-turtle-metadata.json `
    --scenarios full_2021_2026 --end 2026-12-08T08:00:00Z
```

## 多币种波动率定仓海龟策略（P5）

`user_data/strategies/RustTurtlePortfolioP5.py` 直接复用 Rust 原生 4 小时海龟突破与 20 周期 Wilder ATR（`rust_quant_turtle_signals`），相比旧版蜡烛图海龟策略做了四项核心升级：

1. **移除负贡献蜡烛过滤**：直接以 4 小时收盘价严格突破前 `330` 根高/低点入场，反向突破前 `60` 根（10 天）通道退出，显著减少原 120 根（20 天）退出通道带来的大幅浮盈回吐；
2. **释放三币种独立并发仓位**：取消旧版“全仓强突破”并发锁，BTC、ETH、SOL 各自独立占用 1 个仓位槽（每币种最多 1 笔，组合上限 3 仓）；
3. **海龟波动率等风险定仓 + 净值复利**：采用 5 倍逐仓杠杆，单笔 `2 × ATR(20)` 止损风险锚定当前已实现净值的 `3%`（可在 `turtle_p5.risk_fraction` 调整，如稳健档 `0.02`），单笔名义上限 `1.2x`、组合总名义上限 `3.0x`，按 Gate 合约手数精度取整；
4. **执行风控加固**：保留固定 `2N` 止损与强平前校验，同时放宽 `custom_exit` 对合法部分成交的数量校验，避免模拟/实盘 IOC 部分成交被误平仓。

```powershell
.\.venv\Scripts\python.exe scripts/run_turtle_p5_backtest.py --gate-metadata target/gate-candle-turtle-metadata.json
.\.venv\Scripts\python.exe -m freqtrade trade -c user_data/config.turtle-p5.json
```

使用 1,000 USDT 起始钱包、Gate 官方历史成交/标记价/结算资金费与 1 小时撮合粒度，原生 Freqtrade 完整审计回测结果（保存在 `target/turtle-p5-backtest/gate-20261203/`）：

| UTC 窗口与费率 | 期末余额 | 净收益 | 净收益率 | 末 1h 收盘估值 | 成交笔数 / 胜率 | 利润因子 | 报告回撤（平仓回撤） | 峰值仓位 |
| --- | ---: | ---: | ---: | ---: | :---: | ---: | :---: | ---: |
| 开发期 2026-01-01 至 08-01（0.075%） | 1,401.31 USDT | +401.31 USDT | **+40.13%** | +40.13% | 14 / 42.9% | 2.34 | 30.14%（19.06%） | 3 |
| 样本外 2026-08-01 至 12-01（0.075%） | 2,421.08 USDT | +1,421.08 USDT | **+142.11%** | +133.24% | 9 / 66.7% | 11.88 | 16.93%（6.08%） | 3 |
| **2026 全段 01-01 至 12-01（0.075%）** | **3,397.91 USDT** | **+2,397.91 USDT** | **+239.79%** | **+227.34%** | **23 / 52.2%** | **5.97** | **30.14%（19.06%）** | **3** |
| 2026 全段压力费率（0.100%） | 3,361.90 USDT | +2,361.90 USDT | **+236.19%** | +223.86% | 23 / 52.2% | 5.84 | 30.42%（19.37%） | 3 |

## 多币种蜡烛图海龟策略（旧版 P0）

策略在 4 小时收盘确认海龟唐奇安通道突破。多单收盘价越过此前通道高点，空单越过低点。蜡烛图确认要求反向吞没，或实体较宽且收盘接近趋势端的近似光头光脚线。反向退出通道和成交价外的 `2 × ATR(20)` 分别负责趋势退出和保护止损。形态和强度阈值使用信号 K 线之前的 Wilder ATR，固定止损使用信号收盘时的 ATR。[原版海龟交易规则](https://therobusttrader.com/wp-content/uploads/OriginalTurtle-Trading-Rules.pdf)

每个市场独立逐仓，单笔实际保证金为初始本金的 10%–15%，每个币种最多一笔。普通突破可占用第一个仓位。第二或第三个仓位只在新信号及现有仓位的入场信号均为强突破时允许，未成交的开单也占用槽位。强突破须越过通道至少 `0.20 ATR`，实体至少 `0.80 ATR` 且占全幅至少 65%，收盘距趋势端不超过全幅的 12%。强度按入场时的信号确定。三个仓位在保证金上限处合计占用初始本金的 45%。

`src/domain/candle_turtle.rs` 实现形态和强度判断，`src/adapters/ffi.rs` 提供兼容原海龟接口的独立 C ABI。`RustCandleTurtlePortfolio.py` 用 Freqtrade 的实际仓位记录做组合准入，并复用单笔保证金校验、逐仓风险档位和 `2N` 止损。配置用于模拟和回测。

```powershell
cargo build --release --locked
if (-not (Test-Path target/gate-candle-turtle-metadata.json)) {
    .\.venv\Scripts\python.exe scripts/gate_portfolio_backtesting.py --download-metadata target/gate-candle-turtle-metadata.json
}
.\.venv\Scripts\python.exe scripts/import_gate_candle_turtle_portfolio.py --download
.\.venv\Scripts\python.exe scripts/run_candle_turtle_portfolio.py --gate-metadata target/gate-candle-turtle-metadata.json
```

开发期为 2026-01-01 至 2026-08-01 UTC，先比较入场/退出周期 55/20、120/60、330/120，两种蜡烛确认强度与两种仓位上限，并保留纯海龟对照组。再为开发期最优结构比较 10%/12.5%/15% 保证金与 1/3/5/8 倍杠杆。冻结后用 2026-08-01 至 2026-12-01 UTC 验证，基准手续费单边 0.075%，压力测试单边 0.10%。窗口左闭右开。回测采用官方成交、标记价格和实际结算资金费，细节粒度为 1 小时。成交和回撤仍受历史 K 线撮合粒度影响。[Gate 历史数据](https://www.gate.com/developer/historical_quotes) · [Freqtrade 回测假设](https://www.freqtrade.io/en/stable/backtesting/#assumptions-made-by-backtesting)

26 组候选中，蜡烛确认策略的开发期净收益最高组合为 330/120 根通道、15% 名义保证金、8 倍杠杆。使用 1,000 USDT 独立钱包，开发期 7 笔净收益 +40.97 USDT，最大回撤 18.79%。同样参数下关闭蜡烛确认的开发期净收益率为 +7.64%，最大回撤 21.40%。冻结后样本外 2 笔净收益 +507.14 USDT，最大回撤 15.94%，其中 1 笔在区间结束时按 Freqtrade 规则强制平仓。高费率复核净收益 +505.98 USDT。开发与样本外冠军均只持有过一个仓位。其他结构候选在原生回测中实际触发了两个和三个币种的同时持仓。完整排名及报告在 `target/candle-turtle-portfolio/gate-20261203/`。

直接运行配置已设置为上述通道、保证金和杠杆，并允许最多三仓。使用相同的开发、样本外和高费率样本复放，逐笔成交和期末余额与冻结组合一致。可以在配置的 `candle_turtle` 内修改杠杆或把 `portfolio_cap` 调至 2。修改 `margin_fraction` 时，同步把 `stake_amount` 设为 `dry_run_wallet × margin_fraction`。

```powershell
.\.venv\Scripts\python.exe -m freqtrade trade -c user_data/config.candle-turtle.json
```

## ETH 海龟趋势策略

策略用已收盘的 4 小时 K 线与前 20 或 55 根的唐奇安通道比较，向上突破做多，向下突破做空。反向突破 10 或 20 根退出通道时平仓。初始止损设在实际成交价外的 `2 × ATR(20)`，ATR 使用 Wilder 递推和信号 K 线收盘时的值。仓位使用逐仓，单笔保证金按初始本金计算，允许范围为 10%–15%，同时最多一笔仓位。采用收盘确认、单仓和固定保证金，适配永续合约和本项目的仓位约束。[原版海龟交易规则](https://therobusttrader.com/wp-content/uploads/OriginalTurtle-Trading-Rules.pdf)

信号领域逻辑在 `src/domain/turtle.rs`，K 线校验和批量用例在 `src/application/evaluate_signals.rs`，C ABI 在 `src/adapters/ffi.rs`。`user_data/strategies/RustTurtlePerpetual.py` 负责 Freqtrade 回调、资金与交易所档位校验、合约数量精度和止损安装。策略入口限定为回测和模拟。

在已安装本项目 Python 依赖的 PowerShell 工作区根目录运行以下命令。

```powershell
cargo build --release --locked
.\.venv\Scripts\python.exe scripts/import_gate_turtle_history.py --download
if (-not (Test-Path target/gate-turtle-metadata.json)) {
    .\.venv\Scripts\python.exe scripts/turtle_gate_backtesting.py --download-metadata target/gate-turtle-metadata.json
}
.\.venv\Scripts\python.exe scripts/run_turtle_search.py --gate-metadata target/gate-turtle-metadata.json
```

导入命令缓存 Gate 官方小时成交、标记价 K 线和已结算资金费，核对覆盖后生成 Feather 文件。交易细节使用 1 小时 K 线，主周期使用由完整小时线聚合的 4 小时线。搜索比较 20/10 与 55/20 两组通道、10%/12.5%/15% 三档保证金、1/2/3/5/8/10 倍六档杠杆。各组使用独立的 1,000 USDT 初始钱包，单边费率 0.075%，窗口均为 UTC 左闭右开。[Gate 官方历史数据](https://www.gate.com/developer/historical_quotes) · [Freqtrade 回测撮合假设](https://www.freqtrade.io/en/stable/backtesting/#assumptions-made-by-backtesting)

开发期为 2025-12-01 至 2026-08-01。脚本按开发期净收益率排名，冻结冠军以后才运行 2026-08-01 至 2026-12-01 的独立样本，并用单边 0.10% 手续费复核同一组合。指定公开元数据快照时，原生 Freqtrade 使用锁定的 ETH 合约精度和风险档位。完整排名、成交报表、输入指纹和样本外结果保存在 `target/turtle-search/`。撮合采用 Freqtrade 的历史 K 线模型，实际点差、排队和滑点未逐笔建模。

## 历史 ETH 200 倍永续策略

默认模拟钱包为 1,000 USDT，每笔保证金 20 USDT，名义仓位约 4,000 USDT。Gate 的公开合约档位查询支持这一名义金额的 200 倍杠杆。策略启动时检查 Freqtrade 实际加载的档位，开仓时再次检查成交将使用的杠杆，发现框架把杠杆截断为低于 200 倍时取消该笔开仓。Gate 档位可能调整，代码按启动时加载的档位校验。[Gate 合约规格](https://api.gateio.ws/api/v4/futures/usdt/contracts/ETH_USDT) · [Gate 公开档位接口](https://api.gateio.ws/api/v4/futures/usdt/risk_limit_tiers?contract=ETH_USDT)

`pullback-2.0` 从已收盘的 5 分钟 K 线识别 24/96 周期均线趋势。它等价格多次回踩再收复快均线，用成交量、波幅和跳空过滤信号。多单限价最多为信号收盘价下浮 0.06%，空单至少上浮 0.06%。提交窗口为信号收盘后 59 秒，挂单超时为 1 分钟。退出后冷却六根 K 线。

初始止损为保证金收益率 −24%，200 倍下对应价格不利变动约 0.12%。收盘后的净浮盈达到保证金 50% 时，尝试使用相距收盘价 0.15% 的跟踪止损。回踩失效或从首笔成交起持仓达到两小时也会发出平仓信号。回测使用 120 根 5 分钟 K 线预热、1 分钟细节和历史资金费，基准单边费率 0.075%。

每日目标按北京时间、计入手续费和资金费后的已实现净收益计算。当天净收益达到 200 USDT 或净亏损达到 40 USDT 后，暂停新开仓直到下一个自然日。这个判断发生在成交之后，单笔平仓可使当日亏损超过暂停阈值。策略入口拒绝实盘模式。

### 运行合约回测

在仓库根目录运行以下 PowerShell 命令。Gate 常规行情 API 只提供最近 10,000 根 1 分钟 K 线。月度归档提供更长的历史，聚合脚本按 UTC 只合成包含五根完整分钟 K 线的数据，遇到内部缺口会报错。标记价格和资金费率由 Freqtrade 下载。[Gate 历史数据说明](https://www.gate.com/developer/historical_quotes)

```powershell
cargo build --release --locked
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m freqtrade download-data -c user_data/config.json --datadir user_data/data/gate-pullback -t 1h --candle-types mark funding_rate --timerange 20260901-20261102
curl.exe -fS https://download.gatedata.org/futures_usdt/candlesticks_1m/202609/ETH_USDT-202609.csv.gz -o target/ETH_USDT-202609.csv.gz
curl.exe -fS https://download.gatedata.org/futures_usdt/candlesticks_1m/202610/ETH_USDT-202610.csv.gz -o target/ETH_USDT-202610.csv.gz
.\.venv\Scripts\python.exe scripts/import_gate_candles.py --aggregate-5m --datadir user_data/data/gate-pullback target/ETH_USDT-202609.csv.gz target/ETH_USDT-202610.csv.gz
.\.venv\Scripts\python.exe scripts/run_futures_validation.py --from 20260902 --to 20261001 --datadir user_data/data/gate-pullback
.\.venv\Scripts\python.exe scripts/run_futures_validation.py --from 20261001 --to 20261101 --datadir user_data/data/gate-pullback
.\.venv\Scripts\python.exe scripts/run_futures_validation.py --from 20261001 --to 20261101 --datadir user_data/data/gate-pullback --fee 0.001
```

`--from` 和 `--to` 用北京时间，起始日包含，结束日排除。脚本检查每条所需的 5 分钟、1 分钟、标记价格和资金费率记录，包含策略预热时段。Rust 检查报表中的有效杠杆、成交方向、费用和净收益，每个自然日单独判断，无成交也计入。退出码 `0` 表示本次样本通过，`1` 表示未达标，`2` 表示数据、参数或运行错误。报表和输入指纹保存到 `user_data/validation/`。

实时模拟使用相同配置，在本机或 Docker 启动。

```powershell
.\.venv\Scripts\python.exe -m freqtrade trade -c user_data/config.json --db-url sqlite:///user_data/eth-perpetual-dryrun.sqlite
docker compose up -d
```

### 200 倍多空回测结果

| 北京时间窗口 | 200 倍成交 | 净收益 | 最大相对回撤 | 达到每日 200 USDT |
| --- | ---: | ---: | ---: | ---: |
| 2026-09-02 至 09-30，开发期 | 6 | −49.14 USDT | 4.91% | 0 / 29 天 |
| 2026-10-01 至 10-31，样本外 | 3 | +38.77 USDT | 1.59% | 0 / 31 天 |
| 2026-11-01 至 11-30，与旧版同期对照 | 9 | −71.06 USDT | 7.11% | 0 / 30 天 |

旧版 11 月回测为 113 笔、净亏 775.12 USDT、最大相对回撤 77.51%。新版降低了交易频率和同期亏损，仍未达到日收益目标。10 月样本只有两笔多单和一笔空单。若固定这三笔的成交时点和价格，把单边费率升至 0.10%，净收益为 +32.77 USDT。用高费率重新撮合时，净浮盈触发跟踪止损的时点也随费率变化。限价仍按分钟线触价模型撮合，成交深度、排队和滑点会影响真实结果。[Freqtrade 回测假设](https://www.freqtrade.io/en/stable/backtesting/#assumptions-made-by-backtesting)

### 合约候选研究

`research_futures` 在开发窗口筛选动量、均值回归和区间扩张信号。每个信号只读取已完成的分钟 K 线，下一分钟才允许下单。参数包括挂价偏移、止损幅度、止盈幅度和持仓时长。每个窗口从 1,000 USDT 重置模拟钱包，使用 20 USDT 固定保证金、200 倍逐仓、单一仓位和 10 分钟冷却。结果计入手续费、滑点、真实结算资金费和零成交日。

`scripts/export_gate_research.py` 接受 Gate 官方 `candlesticks_1m` 与 `funding_applies` 月度压缩归档，检查回测期和 120 分钟预热的完整分钟记录，并检查窗口内的资金费结算点。资金费归档中比计划晚几秒的记录归入对应分钟。遇到数据缺口，可选取覆盖完整的不重叠区间。[Gate 归档格式](https://www.gate.com/help/annlist/others/21688/Gate.io-Makes-all-Historical-Data-Downloads-Available-Transactions-Depth-Contract-Snapshots-for-Quantitative-Backtesting)

下例使用工作区内已导出的四个开发窗口，每个结束日期按北京时间排除。

```powershell
cargo build --release --locked --bin research_futures
.\target\release\research_futures.exe `
  --window user_data/data/gate-research/dev-a.csv 20260202 20260427 `
  --window user_data/data/gate-research/dev-b.csv 20260429 20260519 `
  --window user_data/data/gate-research/dev-c.csv 20260520 20260527 `
  --window user_data/data/gate-research/dev-d.csv 20260529 20260610 `
  --output user_data/validation/new-research-results.csv
```

标准模型分别使用单边 0.075% 和 0.10% 费率，对跨价、止损和限时平仓分别假设 1.5 和 3 个基点的不利滑点。在同一分钟无法判定价格路径时，优先结算不利方向，并用成交价格估算强平。`--diagnostic` 支持零手续费与滑点 `fee-free`、分钟内止损优先 `stop-first`、两项同时采用的 `combined`，以及假设部分挂单按单边 0.02% 收费的 `passive-fees`。这些场景只用于分析成本和成交假设对结果的影响。标准筛选通过后才用锁定的 `--candidate ID` 在预留样本复核，并由 Freqtrade 验证订单和成交规则。

`--extended-horizons` 将止盈范围扩大到标的价格变动 6%，持仓时长扩大到 12 小时。复核候选编号时使用对应的参数网格。

2026 年 12 月 1 日在上述四个窗口筛选了 123 天真实行情。标准短周期网格共 1,296 组，最高单日净收益 67.38 USDT。扩展网格共 4,320 组，最高单日净收益 295.28 USDT，但单一组合最多只有 3 天达到 200 USDT，在压力成本下最多 2 天。所有扩展组合在基准成本下合计净收益均为负。低挂单费和止损优先的扩展网格最多 6 天达标，也没有组合在四个窗口都盈利。6 月 12 日至 7 月 31 日的独立窗口保留作后续验证。

现有回踩策略另用 Freqtrade 在 2 月 2 日至 3 月 31 日复核，58 天内净亏 78.06 USDT，0 天达到目标。研究筛选和 Freqtrade 日报均保存在 `user_data/validation/eth-research-2026/`。

### 10 秒成交和标记价回放

数据导出器支持 `--bar-seconds 10`，可用 `--reconcile-minute` 提供同月份的官方 1 分钟行情。只有缺失分钟内其余 10 秒记录汇总后与官方分钟 OHLCV 一致，才补入沿用前收盘价的零成交量时段。回放不会把这些时段当成可成交行情。`--mark-archive` 加载 Gate 发布的历史标记价。它用于估算强平、账面估值及资金费名义价值，入场、止损和止盈仍使用成交数据。标记价断档的样本窗口需分段。

使用 `research_futures --bar-seconds 10` 评估 10 秒数据。候选一组在整分钟边界复现原有分钟信号，一组根据已经收盘的 10 秒行情生成信号。结果 CSV 记录回放周期及强平价格来源。10 秒 OHLC 并不包含该时段内的全部成交顺序或盘口排队数据，仍需独立样本和实测模拟成交复核。

## DDD 架构

| 层 | 职责 | 位置 |
| --- | --- | --- |
| 领域 | OHLCV 约束、现货和永续信号、仓位损益及日收益验证 | `src/domain/` |
| 应用 | 对蜡烛序列执行信号计算，编排跨窗口和费率场景的评估 | `src/application/` |
| 适配器 | 从 C ABI 接收 OHLCV，从 Freqtrade ZIP 或 JSON 读取成交、费用和统计指标 | `src/adapters/` |
| 合约入口 | Freqtrade 永续策略、Rust 日收益验证和行情预检 | `user_data/strategies/RustEthPerpetual.py`、`src/bin/validate_daily.rs`、`scripts/run_futures_validation.py` |

策略适配器把已收盘的 K 线按时间顺序传给 Rust。Rust 用固定窗口计算信号，并通过 C ABI 返回入场和退出标志。费率、市场撮合、交易所精度、挂单和交易保护由 Freqtrade 管理。

维护合约信号时看 `src/domain/futures_strategy.rs`。仓位和执行保护分别在 `user_data/config.json` 与 `user_data/strategies/RustEthPerpetual.py`，日收益核算及验证在 `src/domain/daily_target.rs`。若修改 C ABI 布局，需要同步检查 Rust 和 Python 的字段顺序、列数及 ABI 验证。

## 历史现货回测

以下记录使用 `user_data/config.spot.json` 重现。现货配置单独保留，默认入口使用前述永续合约配置。

- 入场要求收盘价高于 24 周期均线，24 周期均线高于 120 周期均线。价格需首次收于前 48 根 K 线最高价之上，当前成交量需达到前 20 根均值，且 ATR(14) 占收盘价的 0.25% 至 4%。
- 收盘价低于 24 周期均线时发出退出信号。Freqtrade 使用市价单和 4% 止损，每笔模拟投入 100 USDT，最多同时持有两笔，无杠杆和加仓。
- 退出后同一交易对冷却两根 K 线。72 小时内累计三次符合条件的止损时，暂停新开仓 24 小时。回测启用相同保护。
- 策略启动时加载原生库并检查 ABI 版本。真实交易模式会被策略拒绝。

## 运行回测

在仓库根目录执行。数据以 UTC 储存。2022 年 12 月的数据用于首个窗口预热。

```sh
docker compose build
docker compose run --rm freqtrade download-data -c user_data/config.spot.json -t 1h --timerange 20221201-20260101
docker compose run --rm --entrypoint python freqtrade /opt/rust-quant/run_validation.py
```

Windows 也可以使用本机的 Rust 1.82+、MSVC 构建工具和 Python 3.12+。

```powershell
cargo build --release --locked
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m freqtrade download-data -c user_data/config.spot.json -t 1h --timerange 20221201-20260101
.\.venv\Scripts\python.exe scripts/run_validation.py
```

批量脚本预检每个交易对的小时线和 200 根预热 K 线。默认使用 2023 年至 2025 年的七个不重叠窗口。2023 年上半年在币安现货停机前后拆分，停机 2023-03-24 及之后的预热时段从回测窗口中排除。每个窗口重新初始化模拟钱包，独立测试双边各 0.10% 和 0.25% 的费率。费率压力测试可近似观察交易成本上升，实际点差、市场冲击和成交延迟需要通过前向模拟评估。[币安恢复现货交易公告](https://www.binance.com/en/support/announcement/detail/813a31506e9f478ea8c1058b425df87a)

每次运行在 `user_data/validation/` 下记录输入指纹、日志、Freqtrade 报表和 Rust 汇总。可用重复的 `--window YYYYMMDD-YYYYMMDD` 参数指定至少三个自有窗口，结束日期按 UTC 排除。若根据历史结果修改策略，应使用此前未参与决策的行情重新验证。

可直接读取此前导出的报表。下例中的 `BASE*.zip` 和 `STRESS*.zip` 代表对应日期与成本场景的报表路径。

```sh
cargo run --release --locked --bin validate -- \
  --window 20230101-20230324 BASE1.zip STRESS1.zip \
  --window 20230402-20230701 BASE2.zip STRESS2.zip \
  --window 20230701-20240101 BASE3.zip STRESS3.zip
```

验证器对每个窗口检查两种费率下的交易笔数、净收益、利润因子和最大相对回撤。默认每个场景至少 10 笔成交且净收益为正，基准利润因子不低于 1.15，压力利润因子不低于 1.00，最大相对回撤不超过 10%。退出码 `0` 表示全部通过，`1` 表示未达到策略门槛，`2` 表示参数、数据或运行错误。达到这些历史门槛也无法保证未来盈利。

### 初始策略的历史结果

2026 年 12 月 1 日使用币安的真实小时线完成 14 次 Freqtrade 回测。七个窗口中，基准费率有五个窗口盈利，压力费率有四个窗口盈利，最终有四个窗口达到全部门槛。2024 年下半年和 2025 年上半年在两档费率下均亏损，所以初始策略未通过验证。每个窗口使用独立的 1,000 USDT 起始钱包，窗口收益率不按连续复利计算。

| UTC 窗口 | 基准净收益率 | 压力净收益率 |
| --- | ---: | ---: |
| 2023-01-01 至 2023-03-24 | +4.89% | +4.04% |
| 2023-04-02 至 2023-07-01 | +1.06% | +0.45% |
| 2023-07-01 至 2024-01-01 | +0.56% | −0.97% |
| 2024-01-01 至 2024-07-01 | +2.47% | +0.25% |
| 2024-07-01 至 2025-01-01 | −2.01% | −4.25% |
| 2025-01-01 至 2025-07-01 | −2.31% | −4.34% |
| 2025-07-01 至 2026-01-01 | +3.49% | +1.84% |

## 测试

```powershell
cargo test --locked
.\.venv\Scripts\python.exe -B -m unittest discover -s tests -v
```

本项目也用 Freqtrade 的工具复核了未来数据泄漏和预热一致性。

```powershell
.\.venv\Scripts\python.exe -m freqtrade lookahead-analysis -c user_data/config.spot.json -s RustTrend --timerange 20250701-20251231 --targeted-trade-amount 20
.\.venv\Scripts\python.exe -m freqtrade recursive-analysis -c user_data/config.spot.json -s RustTrend --timerange 20250701-20251231 --startup-candle 120 200 499
```

本机策略默认从 `target/release` 加载动态库。其他布局可通过 `RUST_QUANT_LIB` 指定库路径，通过 `RUST_QUANT_DAILY_VALIDATOR` 和 `RUST_QUANT_VALIDATOR` 指定合约和现货验证程序路径。

参考 [Freqtrade 2026.11](https://github.com/freqtrade/freqtrade/releases/tag/2026.11)、[回测与撮合假设](https://www.freqtrade.io/en/stable/backtesting/)、[模拟交易](https://www.freqtrade.io/en/stable/strategy-101/) 和 [Docker 使用说明](https://www.freqtrade.io/en/stable/docker_quickstart/)。
