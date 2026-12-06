-- P5 海龟量化系统 PostgreSQL (lxb_trade) 全表与全字段中文注释脚本
-- 适用于 DataGrip / RustRover Database / DBeaver / Navicat 等外部 IDE 直接展示中文含义
-- 可幂等重复执行

BEGIN;

-- ============================================================
-- 1. trades：Freqtrade 核心持仓与历史成交主表（51 字段）
-- ============================================================
COMMENT ON TABLE public.trades IS 'Freqtrade 核心持仓与历史成交主表：记录每笔多/空合约的开平仓价格、保证金、杠杆、固定 2N 止损、强平价、资金费与已实现盈亏';

COMMENT ON COLUMN public.trades.id IS '交易主键 ID（自增）';
COMMENT ON COLUMN public.trades.exchange IS '交易所标识（如 gate）';
COMMENT ON COLUMN public.trades.pair IS '永续合约交易对（如 BTC/USDT:USDT）';
COMMENT ON COLUMN public.trades.base_currency IS '基础币种（如 BTC、ETH、SOL）';
COMMENT ON COLUMN public.trades.stake_currency IS '保证金计价币种（USDT）';
COMMENT ON COLUMN public.trades.is_open IS '是否当前持仓中（true=持仓中，false=已平仓）';
COMMENT ON COLUMN public.trades.fee_open IS '开仓手续费率（如 0.00075 表示 0.075%）';
COMMENT ON COLUMN public.trades.fee_open_cost IS '开仓实际扣除手续费金额';
COMMENT ON COLUMN public.trades.fee_open_currency IS '开仓手续费计价币种';
COMMENT ON COLUMN public.trades.fee_close IS '平仓手续费率（模拟盘或已平仓费率）';
COMMENT ON COLUMN public.trades.fee_close_cost IS '平仓实际扣除手续费金额';
COMMENT ON COLUMN public.trades.fee_close_currency IS '平仓手续费计价币种';
COMMENT ON COLUMN public.trades.open_rate IS '实际成交开仓均价';
COMMENT ON COLUMN public.trades.open_rate_requested IS '下单时请求的开仓委托价';
COMMENT ON COLUMN public.trades.open_trade_value IS '开仓名义成本（含开仓手续费）';
COMMENT ON COLUMN public.trades.close_rate IS '实际成交平仓均价（持仓中为 NULL）';
COMMENT ON COLUMN public.trades.close_rate_requested IS '平仓时请求的委托价';
COMMENT ON COLUMN public.trades.realized_profit IS '已实现累计净盈亏（USDT，加减仓分批平仓累计）';
COMMENT ON COLUMN public.trades.close_profit IS '平仓净收益率比例（相对保证金，如 0.25 表示 +25%）';
COMMENT ON COLUMN public.trades.close_profit_abs IS '平仓净盈亏绝对值（USDT，含手续费与资金费）';
COMMENT ON COLUMN public.trades.stake_amount IS '当前占用逐仓保证金金额（USDT）';
COMMENT ON COLUMN public.trades.max_stake_amount IS '持仓期间最大占用保证金金额（USDT）';
COMMENT ON COLUMN public.trades.amount IS '当前持仓标的数量（币本位数量，如 BTC 个数）';
COMMENT ON COLUMN public.trades.amount_requested IS '开仓时最初请求的下单数量';
COMMENT ON COLUMN public.trades.open_date IS '开仓成交时间（UTC）';
COMMENT ON COLUMN public.trades.close_date IS '平仓成交时间（UTC，持仓中为 NULL）';
COMMENT ON COLUMN public.trades.stop_loss IS '当前生效止损触发价（P5 策略锚定固定 2×ATR(20) 硬止损）';
COMMENT ON COLUMN public.trades.stop_loss_pct IS '当前止损相对开仓价的百分比距离（负值）';
COMMENT ON COLUMN public.trades.initial_stop_loss IS '开仓初始设定的止损价格';
COMMENT ON COLUMN public.trades.initial_stop_loss_pct IS '开仓初始止损百分比';
COMMENT ON COLUMN public.trades.is_stop_loss_trailing IS '是否启用了移动追踪止损（P5 纯海龟为 false，使用 60 根反向通道趋势退出）';
COMMENT ON COLUMN public.trades.max_rate IS '持仓期间市场出现过的最高价';
COMMENT ON COLUMN public.trades.min_rate IS '持仓期间市场出现过的最低价';
COMMENT ON COLUMN public.trades.exit_reason IS '平仓退出原因（如 exit_signal、stop_loss、custom_exit 等）';
COMMENT ON COLUMN public.trades.exit_order_status IS '最后一次平仓委托状态';
COMMENT ON COLUMN public.trades.strategy IS '所属策略类名（如 RustTurtlePortfolioP5）';
COMMENT ON COLUMN public.trades.enter_tag IS '入场信号锚点标签（格式：turtle_short:<信号K线UTC秒>:<ATR20>，用于精确锁定 2N 止损）';
COMMENT ON COLUMN public.trades.timeframe IS '策略主 K 线周期（分钟数，240 表示 4h）';
COMMENT ON COLUMN public.trades.trading_mode IS '交易模式枚举（FUTURES=永续合约，SPOT=现货）';
COMMENT ON COLUMN public.trades.amount_precision IS '交易所数量精度步长';
COMMENT ON COLUMN public.trades.price_precision IS '交易所价格精度步长';
COMMENT ON COLUMN public.trades.precision_mode IS 'CCXT 数量精度舍入模式代码';
COMMENT ON COLUMN public.trades.precision_mode_price IS 'CCXT 价格精度舍入模式代码';
COMMENT ON COLUMN public.trades.contract_size IS '单张合约面值（Gate 永续合约乘数）';
COMMENT ON COLUMN public.trades.leverage IS '逐仓杠杆倍数（P5 默认 5.0 倍）';
COMMENT ON COLUMN public.trades.is_short IS '是否为空头方向（true=做空 SHORT，false=做多 LONG）';
COMMENT ON COLUMN public.trades.liquidation_price IS '估算逐仓强平价格';
COMMENT ON COLUMN public.trades.interest_rate IS '借币利率（现货杠杆用，永续合约通常为 0）';
COMMENT ON COLUMN public.trades.funding_fees IS '已结算累计资金费（USDT，正数=收到资金费，负数=支付资金费）';
COMMENT ON COLUMN public.trades.funding_fee_running IS '持仓期间实时累计资金费（USDT）';
COMMENT ON COLUMN public.trades.record_version IS 'Freqtrade 数据库记录结构版本号';

-- ============================================================
-- 2. orders：Freqtrade 委托订单明细表（26 字段）
-- ============================================================
COMMENT ON TABLE public.orders IS 'Freqtrade 委托订单明细表：记录每笔交易关联的开仓、平仓、止损委托下单及成交回报明细';

COMMENT ON COLUMN public.orders.id IS '订单记录主键 ID（自增）';
COMMENT ON COLUMN public.orders.ft_trade_id IS '关联的交易主表 ID（对应 trades.id）';
COMMENT ON COLUMN public.orders.ft_order_side IS 'Freqtrade 内部订单方向（buy / sell / stoploss）';
COMMENT ON COLUMN public.orders.ft_pair IS '交易对名称（如 BTC/USDT:USDT）';
COMMENT ON COLUMN public.orders.ft_is_open IS '该笔委托当前是否仍未完结（true=挂单中，false=已成交或撤单）';
COMMENT ON COLUMN public.orders.ft_amount IS 'Freqtrade 记录的委托标的数量';
COMMENT ON COLUMN public.orders.ft_price IS 'Freqtrade 记录的委托价格';
COMMENT ON COLUMN public.orders.ft_cancel_reason IS '撤单原因（如超时未成交 unfilledtimeout）';
COMMENT ON COLUMN public.orders.order_id IS '交易所订单号（模拟盘为 dry_run_ 开头的唯一编号）';
COMMENT ON COLUMN public.orders.status IS '交易所订单状态（open / closed / canceled / expired）';
COMMENT ON COLUMN public.orders.symbol IS 'CCXT 标准化交易对符号';
COMMENT ON COLUMN public.orders.order_type IS '订单类型（limit / market 等）';
COMMENT ON COLUMN public.orders.side IS '买卖方向（buy / sell）';
COMMENT ON COLUMN public.orders.price IS '委托限价';
COMMENT ON COLUMN public.orders.average IS '实际成交均价';
COMMENT ON COLUMN public.orders.amount IS '委托总数量';
COMMENT ON COLUMN public.orders.filled IS '已成交数量';
COMMENT ON COLUMN public.orders.remaining IS '剩余未成交数量';
COMMENT ON COLUMN public.orders.cost IS '成交名义总额（USDT，未除杠杆）';
COMMENT ON COLUMN public.orders.stop_price IS '条件止损单触发价格';
COMMENT ON COLUMN public.orders.order_date IS '下单创建时间（UTC）';
COMMENT ON COLUMN public.orders.order_filled_date IS '订单完全成交时间（UTC）';
COMMENT ON COLUMN public.orders.order_update_date IS '订单最后状态更新时间（UTC）';
COMMENT ON COLUMN public.orders.funding_fee IS '该订单结算附带的资金费';
COMMENT ON COLUMN public.orders.ft_fee_base IS '以基础币种计价的手续费金额';
COMMENT ON COLUMN public.orders.ft_order_tag IS '订单自定义标签（记录入场/退出触发标识）';

-- ============================================================
-- 3. backtest_runs：P5 量化后台回测归档库（25 字段）
-- ============================================================
COMMENT ON TABLE public.backtest_runs IS 'P5 量化后台回测归档库：持久化存储 7 方案审计基准与云端原生 Freqtrade 历史回测参数、核心绩效指标及 JSONB 明细';

COMMENT ON COLUMN public.backtest_runs.id IS '回测记录主键 ID（自增）';
COMMENT ON COLUMN public.backtest_runs.run_key IS '全局唯一回测标识键（用于幂等导入基准与区分云端任务）';
COMMENT ON COLUMN public.backtest_runs.name IS '回测版本名称（用户自定义或基准方案名）';
COMMENT ON COLUMN public.backtest_runs.strategy IS '回测执行的策略类名（如 RustTurtlePortfolioP5）';
COMMENT ON COLUMN public.backtest_runs.exchange IS '回测数据源交易所（默认 gate）';
COMMENT ON COLUMN public.backtest_runs.timeframe IS '主信号 K 线周期（默认 4h，内部配合 1h 细节撮合）';
COMMENT ON COLUMN public.backtest_runs.timerange IS '回测日期窗口（格式 YYYYMMDD-YYYYMMDD，UTC）';
COMMENT ON COLUMN public.backtest_runs.source IS '记录来源（seed_baseline=审计基准，dashboard_run=后台云端回测，cli_import=命令行导入）';
COMMENT ON COLUMN public.backtest_runs.status IS '执行状态（running=运行中，completed=已完成，failed=失败）';
COMMENT ON COLUMN public.backtest_runs.params_json IS '策略参数快照 JSONB（入场/退出通道周期、2N风险占比、杠杆、复利、费率、初始本金等）';
COMMENT ON COLUMN public.backtest_runs.net_return_pct IS '回测期总净收益率（%，如 239.79 表示 +239.79%）';
COMMENT ON COLUMN public.backtest_runs.net_usdt IS '回测期净盈亏金额（USDT，含手续费与资金费）';
COMMENT ON COLUMN public.backtest_runs.max_dd_pct IS '最大相对回撤百分比（%）';
COMMENT ON COLUMN public.backtest_runs.return_dd_ratio IS '收益回撤比（净收益率 / 最大回撤，越高越稳健）';
COMMENT ON COLUMN public.backtest_runs.profit_factor IS '利润因子 PF（总盈利 / 总亏损绝对值）';
COMMENT ON COLUMN public.backtest_runs.win_rate_pct IS '交易胜率（%）';
COMMENT ON COLUMN public.backtest_runs.trades_count IS '回测总平仓交易笔数';
COMMENT ON COLUMN public.backtest_runs.peak_positions IS '回测期间同时持有的峰值仓位数';
COMMENT ON COLUMN public.backtest_runs.detail_json IS '回测明细 JSONB（月度盈亏 monthly_closed_pnl、分币种收益 per_pair、成交明细 trades_preview、日志尾行等）';
COMMENT ON COLUMN public.backtest_runs.error_message IS '失败时的错误摘要信息（成功为 NULL）';
COMMENT ON COLUMN public.backtest_runs.notes IS '人工备注或参数调优说明';
COMMENT ON COLUMN public.backtest_runs.created_by IS '发起人账号（system 表示系统预置基准，admin 等为后台管理员）';
COMMENT ON COLUMN public.backtest_runs.created_at IS '回测任务创建时间（北京时间 UTC+8）';
COMMENT ON COLUMN public.backtest_runs.finished_at IS '回测任务完成时间（北京时间 UTC+8）';
COMMENT ON COLUMN public.backtest_runs.duration_sec IS '回测执行总耗时（秒）';

-- ============================================================
-- 4. wallet_history：Freqtrade 钱包资产历史快照表（11 字段）
-- ============================================================
COMMENT ON TABLE public.wallet_history IS 'Freqtrade 钱包资产历史快照表：定时记录账户可用余额、保证金与持仓总价值变化';

COMMENT ON COLUMN public.wallet_history.id IS '钱包快照主键 ID（自增）';
COMMENT ON COLUMN public.wallet_history.timestamp IS '资产快照记录时间（UTC）';
COMMENT ON COLUMN public.wallet_history.currency IS '资产币种（如 USDT 或持仓币种）';
COMMENT ON COLUMN public.wallet_history.rate IS '快照时该币种折算计价币种的汇率';
COMMENT ON COLUMN public.wallet_history.quote_currency IS '折算基准计价币种（USDT）';
COMMENT ON COLUMN public.wallet_history.balance IS '该币种可用余额数量';
COMMENT ON COLUMN public.wallet_history.total_quote IS '折算为计价币种后的总资产估值（USDT）';
COMMENT ON COLUMN public.wallet_history.total_position_value IS '当前未平仓合约总名义价值（USDT）';
COMMENT ON COLUMN public.wallet_history.collateral IS '账户总抵押保证金（USDT）';
COMMENT ON COLUMN public.wallet_history.leverage IS '账户等效杠杆倍数';
COMMENT ON COLUMN public.wallet_history.bot_managed IS '是否由 Freqtrade 机器人托管统计的资产';

-- ============================================================
-- 5. pairlocks：Freqtrade 交易对冷却锁定表（7 字段）
-- ============================================================
COMMENT ON TABLE public.pairlocks IS 'Freqtrade 交易对冷却锁定表：风控保护机制触发后在指定时段内禁止对应交易对重新开仓';

COMMENT ON COLUMN public.pairlocks.id IS '锁定记录主键 ID（自增）';
COMMENT ON COLUMN public.pairlocks.pair IS '被锁定的交易对（* 表示全局锁定所有币种）';
COMMENT ON COLUMN public.pairlocks.side IS '锁定方向（long / short / * 表示双向）';
COMMENT ON COLUMN public.pairlocks.reason IS '触发锁定的风控原因说明';
COMMENT ON COLUMN public.pairlocks.lock_time IS '锁定开始时间（UTC）';
COMMENT ON COLUMN public.pairlocks.lock_end_time IS '锁定自动解除时间（UTC）';
COMMENT ON COLUMN public.pairlocks.active IS '当前锁定是否处于生效状态';

-- ============================================================
-- 6. trade_custom_data：Freqtrade 交易自定义扩展数据表（7 字段）
-- ============================================================
COMMENT ON TABLE public.trade_custom_data IS 'Freqtrade 交易自定义扩展数据表：供策略按交易 ID 持久化附加键值状态';

COMMENT ON COLUMN public.trade_custom_data.id IS '主键 ID（自增）';
COMMENT ON COLUMN public.trade_custom_data.ft_trade_id IS '关联的交易主表 ID（对应 trades.id）';
COMMENT ON COLUMN public.trade_custom_data.cd_key IS '自定义数据键名';
COMMENT ON COLUMN public.trade_custom_data.cd_type IS '值类型标识（str / int / float / bool / json）';
COMMENT ON COLUMN public.trade_custom_data.cd_value IS '序列化的自定义数据值';
COMMENT ON COLUMN public.trade_custom_data.created_at IS '记录创建时间（UTC）';
COMMENT ON COLUMN public.trade_custom_data.updated_at IS '记录最后更新时间（UTC）';

-- ============================================================
-- 7. KeyValueStore：Freqtrade 内部键值存储表（7 字段）
-- ============================================================
COMMENT ON TABLE public."KeyValueStore" IS 'Freqtrade 框架内部键值存储表：保存机器人启动时间、运行模式等全局状态元数据';

COMMENT ON COLUMN public."KeyValueStore".id IS '主键 ID（自增）';
COMMENT ON COLUMN public."KeyValueStore".key IS '配置/状态键名（如 bot_start_time）';
COMMENT ON COLUMN public."KeyValueStore".value_type IS '值数据类型标识（str / datetime / float / int）';
COMMENT ON COLUMN public."KeyValueStore".string_value IS '字符串类型值';
COMMENT ON COLUMN public."KeyValueStore".datetime_value IS '时间戳类型值（UTC）';
COMMENT ON COLUMN public."KeyValueStore".float_value IS '浮点数类型值';
COMMENT ON COLUMN public."KeyValueStore".int_value IS '整数类型值';

-- ============================================================
-- 8. dashboard_users：P5 量化后台管理用户与 RBAC 权限表（16 字段）
-- ============================================================
COMMENT ON TABLE public.dashboard_users IS 'P5 量化后台管理用户与权限表：持久化后台多用户账号、scrypt 密码哈希、角色模板、启用状态与 JSONB 细粒度模块/按钮权限清单';

COMMENT ON COLUMN public.dashboard_users.id IS '后台用户主键 ID（自增）';
COMMENT ON COLUMN public.dashboard_users.username IS '登录用户名（全局唯一，3-32 位字母/数字/下划线/点/短横线）';
COMMENT ON COLUMN public.dashboard_users.display_name IS '用户显示姓名或岗位称呼';
COMMENT ON COLUMN public.dashboard_users.role IS '角色模板编码（super_admin=超级管理员，operator=运维交易员，researcher=策略研究员，viewer=只读观察员，custom=自定义权限）';
COMMENT ON COLUMN public.dashboard_users.is_superuser IS '是否为超级管理员（true=自动拥有全部模块与按钮最高权限）';
COMMENT ON COLUMN public.dashboard_users.is_active IS '账号是否启用（false=禁用，拒绝登录并立即失效现有会话）';
COMMENT ON COLUMN public.dashboard_users.permissions_json IS '细粒度权限码数组 JSONB（如 ["overview:view","backtest:view","backtest:run"]，控制模块可见性与按钮操作权限）';
COMMENT ON COLUMN public.dashboard_users.salt IS 'scrypt 密码哈希随机盐（16 字节十六进制）';
COMMENT ON COLUMN public.dashboard_users.password_hash IS 'scrypt(n=16384,r=8,p=1) 密码派生哈希（十六进制）';
COMMENT ON COLUMN public.dashboard_users.token_version IS '会话令牌版本号（修改密码、重置密码或禁用账号时自增，使旧 Cookie 立即作废）';
COMMENT ON COLUMN public.dashboard_users.active_session_id IS '当前唯一生效的登录会话 ID（单点登录/单端互踢核心字段：每次登录刷新，旧会话自动失效并实时被踢下线，登出时清空）';
COMMENT ON COLUMN public.dashboard_users.notes IS '管理员填写的账号备注说明';
COMMENT ON COLUMN public.dashboard_users.last_login_at IS '最近一次成功登录时间（北京时间 UTC+8）';
COMMENT ON COLUMN public.dashboard_users.last_login_ip IS '最近一次成功登录来源 IP';
COMMENT ON COLUMN public.dashboard_users.created_by IS '创建该用户的管理员账号（system/migration 表示系统初始化或自动迁移）';
COMMENT ON COLUMN public.dashboard_users.created_at IS '用户创建时间（北京时间 UTC+8）';
COMMENT ON COLUMN public.dashboard_users.updated_at IS '用户信息或权限最后更新时间（北京时间 UTC+8）';

-- ============================================================
-- 9. dashboard_auth_meta：后台鉴权全局元数据表（3 字段）
-- ============================================================
COMMENT ON TABLE public.dashboard_auth_meta IS '后台鉴权全局元数据表：保存 HMAC-SHA256 会话 Cookie 签名密钥等全局安全配置';

COMMENT ON COLUMN public.dashboard_auth_meta.meta_key IS '元数据键名（主键，如 jwt_secret_key）';
COMMENT ON COLUMN public.dashboard_auth_meta.meta_value IS '元数据值（如 256-bit 会话签名密钥）';
COMMENT ON COLUMN public.dashboard_auth_meta.updated_at IS '最后更新时间（北京时间 UTC+8）';

-- ============================================================
-- 10. dashboard_audit_logs：后台操作安全审计日志表（6 字段）
-- ============================================================
COMMENT ON TABLE public.dashboard_audit_logs IS '后台操作安全审计日志表：记录所有管理员登录、登出、改密、引擎启停、参数变更、回测发起及用户权限变更记录';

COMMENT ON COLUMN public.dashboard_audit_logs.id IS '审计记录主键 ID（自增）';
COMMENT ON COLUMN public.dashboard_audit_logs.event_time IS '事件发生时间（北京时间 UTC+8）';
COMMENT ON COLUMN public.dashboard_audit_logs.actor IS '操作人用户名';
COMMENT ON COLUMN public.dashboard_audit_logs.action IS '操作类型标识（如 login、create_user、update_user、service_restart、update_p5_config）';
COMMENT ON COLUMN public.dashboard_audit_logs.detail IS '操作详细摘要信息';
COMMENT ON COLUMN public.dashboard_audit_logs.ip IS '客户端来源 IP 地址';

COMMIT;
