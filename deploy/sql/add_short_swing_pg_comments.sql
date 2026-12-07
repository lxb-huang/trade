-- 短线波段 V3 / V2 策略（RustShortSwing）PostgreSQL (lxb_trade) 独立 Schema 与表字段中文注释
-- 零侵入原有 P5 public.trades / public.orders / public.backtest_runs
-- 适用于 DataGrip / DBeaver / Navicat，可幂等重复执行

BEGIN;

-- ============================================================
-- 1. 5 套短线波段模拟盘独立 Schema（彻底隔离于 P5 public.trades）
-- ============================================================
COMMENT ON SCHEMA ss_v3_5x IS '短线波段 V3 30m 5x 主力千倍档（config.short-swing.json）独立 Freqtrade 模拟盘账本 Schema';
COMMENT ON SCHEMA ss_v3_6x IS '短线波段 V3 30m 6x 极限千倍档（config.short-swing-v3-6x.json）独立 Freqtrade 模拟盘账本 Schema';
COMMENT ON SCHEMA ss_v2_balanced IS '短线波段 V2 30m 低回撤均衡档（config.short-swing-balanced.json）独立 Freqtrade 模拟盘账本 Schema';
COMMENT ON SCHEMA ss_v2_5m IS '短线波段 V2 5m 全天候档（config.short-swing-5m.json）独立 Freqtrade 模拟盘账本 Schema';
COMMENT ON SCHEMA ss_v2_15m IS '短线波段 V2 15m 纯双层档（config.short-swing-15m.json）独立 Freqtrade 模拟盘账本 Schema';

-- ============================================================
-- 2. public.short_swing_backtest_runs：V1/V2/V3 审计基线与在线重测归档表
-- ============================================================
COMMENT ON TABLE public.short_swing_backtest_runs IS '短线波段策略（RustShortSwing）2021-2026 V1/V2/V3 原生 Freqtrade 审计基线与后台在线重测归档表';
COMMENT ON COLUMN public.short_swing_backtest_runs.id IS '任务唯一标识（审计基线以 audit_ 开头，在线重测为 8 位十六进制 ID）';
COMMENT ON COLUMN public.short_swing_backtest_runs.run_type IS '记录类型（seed_audit=官方原生审计基线，custom_run=后台在线重测任务）';
COMMENT ON COLUMN public.short_swing_backtest_runs.name IS '方案或在线回测任务名称';
COMMENT ON COLUMN public.short_swing_backtest_runs.version IS '策略迭代版本（V3 / V2 / V1 / CUSTOM）';
COMMENT ON COLUMN public.short_swing_backtest_runs.base_preset IS '基准预设档位（v3_5x / v3_6x / v2_balanced / v2_5m / v2_15m）';
COMMENT ON COLUMN public.short_swing_backtest_runs.timeframe IS '主 K 线周期（5m / 15m / 30m）';
COMMENT ON COLUMN public.short_swing_backtest_runs.leverage IS '逐仓杠杆倍数';
COMMENT ON COLUMN public.short_swing_backtest_runs.pyramid_enabled IS '是否启用 V3 浮盈金字塔加仓与保本止损锁';
COMMENT ON COLUMN public.short_swing_backtest_runs.timerange IS '回测 UTC 起止日期（YYYYMMDD-YYYYMMDD）';
COMMENT ON COLUMN public.short_swing_backtest_runs.fee IS '单边手续费率（如 0.00075 表示 0.075%）';
COMMENT ON COLUMN public.short_swing_backtest_runs.starting_balance IS '起始模拟钱包本金（USDT）';
COMMENT ON COLUMN public.short_swing_backtest_runs.status IS '执行状态（running / completed / failed）';
COMMENT ON COLUMN public.short_swing_backtest_runs.net_return_pct IS '净收益率（百分比）';
COMMENT ON COLUMN public.short_swing_backtest_runs.final_balance_usdt IS '期末账户净值（USDT）';
COMMENT ON COLUMN public.short_swing_backtest_runs.max_dd_pct IS '报告最大相对回撤（百分比）';
COMMENT ON COLUMN public.short_swing_backtest_runs.calmar_ratio IS '卡玛比率（CAGR / 报告回撤）';
COMMENT ON COLUMN public.short_swing_backtest_runs.profit_factor IS '利润因子（总盈利 / 总亏损）';
COMMENT ON COLUMN public.short_swing_backtest_runs.trades_count IS '总成交笔数';
COMMENT ON COLUMN public.short_swing_backtest_runs.report_file IS '归档源 JSON 报告相对路径';
COMMENT ON COLUMN public.short_swing_backtest_runs.retest_template_json IS '一键重新回测使用的精确参数模板 JSONB';
COMMENT ON COLUMN public.short_swing_backtest_runs.params_json IS '该次回测使用的完整参数 JSONB';
COMMENT ON COLUMN public.short_swing_backtest_runs.development_json IS '2021-2024 开发期审计汇总 JSONB';
COMMENT ON COLUMN public.short_swing_backtest_runs.holdout_json IS '2025-2026 样本外审计汇总 JSONB';
COMMENT ON COLUMN public.short_swing_backtest_runs.full_json IS '2021-2026 全段基准费率审计汇总 JSONB（含逐年与分币种明细）';
COMMENT ON COLUMN public.short_swing_backtest_runs.stress_json IS '2021-2026 压力费率 (0.100%) 审计汇总 JSONB';
COMMENT ON COLUMN public.short_swing_backtest_runs.summary_json IS '在线自定义回测完整结果明细 JSONB';
COMMENT ON COLUMN public.short_swing_backtest_runs.error IS '失败错误信息（成功为 NULL）';
COMMENT ON COLUMN public.short_swing_backtest_runs.elapsed_sec IS '在线回测执行耗时（秒）';
COMMENT ON COLUMN public.short_swing_backtest_runs.created_by IS '发起人用户名或 system_audit';
COMMENT ON COLUMN public.short_swing_backtest_runs.created_at IS '创建时间（ISO UTC）';
COMMENT ON COLUMN public.short_swing_backtest_runs.finished_at IS '完成时间（ISO UTC）';
COMMENT ON COLUMN public.short_swing_backtest_runs.sort_order IS '展示排序权重';

-- ============================================================
-- 3. public.short_swing_configs：5 套短线预设配置快照表
-- ============================================================
COMMENT ON TABLE public.short_swing_configs IS '短线波段策略 5 套预设参数配置持久化快照表（强制 dry_run=true）';
COMMENT ON COLUMN public.short_swing_configs.preset_id IS '预设主键 ID（v3_5x / v3_6x / v2_balanced / v2_5m / v2_15m）';
COMMENT ON COLUMN public.short_swing_configs.name IS '预设中文名称';
COMMENT ON COLUMN public.short_swing_configs.version IS '版本标识（V3 / V2）';
COMMENT ON COLUMN public.short_swing_configs.config_file IS '对应本地 JSON 配置文件名';
COMMENT ON COLUMN public.short_swing_configs.pg_schema IS '对应的 PostgreSQL 独立模拟盘 Schema 名';
COMMENT ON COLUMN public.short_swing_configs.timeframe IS '主 K 线周期（5m / 15m / 30m）';
COMMENT ON COLUMN public.short_swing_configs.leverage IS '逐仓杠杆倍数';
COMMENT ON COLUMN public.short_swing_configs.dry_run IS '安全锁：强制 TRUE（仅模拟盘）';
COMMENT ON COLUMN public.short_swing_configs.desired_running IS '期望运行状态（TRUE=用户已手动启动，服务重建或部署后自动保持/恢复运行）';
COMMENT ON COLUMN public.short_swing_configs.config_json IS '完整 Freqtrade 短线配置 JSONB';
COMMENT ON COLUMN public.short_swing_configs.updated_by IS '最近修改人';
COMMENT ON COLUMN public.short_swing_configs.updated_at IS '最近修改时间（ISO UTC）';

COMMIT;
