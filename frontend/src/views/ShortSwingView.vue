<template>
  <div class="space-y-5">
    <div class="terminal-card p-4 space-y-3">
      <div class="flex flex-wrap items-center justify-between gap-3">
        <div class="flex flex-wrap items-center gap-2.5">
          <span class="px-2.5 py-1 rounded-md text-xs font-semibold bg-emerald-500/15 text-emerald-300 border border-emerald-500/30 num-mono">
            RustShortSwing · {{ overview?.config.version || 'V3 / V4' }}
          </span>
          <h2 class="text-base font-semibold text-slate-100">短线波段多策略控制台（5m / 15m / 30m）</h2>
          <span class="text-xs text-slate-400">独立隔离运行，不影响原有 P5 4h 海龟策略</span>
        </div>
        <div class="flex items-center gap-2">
          <span
            class="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-full text-xs num-mono"
            :class="
              overview?.service.running
                ? 'bg-emerald-500/15 text-emerald-300 border border-emerald-500/30'
                : 'bg-slate-800/80 text-slate-400 border border-slate-700'
            "
          >
            <span
              class="w-2 h-2 rounded-full"
              :class="overview?.service.running ? 'bg-emerald-400 animate-pulse' : 'bg-slate-500'"
            ></span>
            {{ overview?.service.running ? `模拟引擎运行中 (${overview.service.mode === 'k8s' ? 'K8s Pod ' : 'PID '}${overview.service.pids.join(',')})` : '模拟引擎未启动' }}
          </span>
          <el-button size="small" :loading="loadingOverview" @click="refreshActiveTab">刷新数据</el-button>
        </div>
      </div>

      <!-- 5 档预设快捷卡片 -->
      <div class="grid grid-cols-1 sm:grid-cols-2 xl:grid-cols-5 gap-2.5">
        <button
          v-for="p in presetList"
          :key="p.id"
          class="text-left rounded-xl p-3 border transition-all"
          :class="
            activePreset === p.id
              ? 'bg-emerald-500/12 border-emerald-500/45 shadow-[0_0_20px_rgba(16,185,129,0.12)]'
              : 'bg-slate-900/60 border-slate-800/90 hover:border-slate-700 hover:bg-slate-900/90'
          "
          @click="selectPreset(p.id)"
        >
          <div class="flex items-center justify-between gap-1.5">
            <span class="text-xs font-semibold truncate" :class="activePreset === p.id ? 'text-emerald-200' : 'text-slate-200'">
              {{ p.short_name }}
            </span>
            <span
              class="px-1.5 py-0.5 rounded text-[10px] font-semibold num-mono shrink-0"
              :class="
                p.version === 'V3'
                  ? 'bg-emerald-500/20 text-emerald-300 border border-emerald-500/30'
                  : 'bg-sky-500/15 text-sky-300 border border-sky-500/30'
              "
            >
              {{ p.version }} · {{ p.timeframe }}
            </span>
          </div>
          <div class="mt-2 flex items-baseline justify-between gap-2">
            <span class="text-sm font-bold num-mono" :class="p.version === 'V3' ? 'text-emerald-400' : 'text-sky-300'">
              {{ p.audited_full_final_usdt ? `${(p.audited_full_final_usdt / 1000).toFixed(1)}x` : '--' }}
            </span>
            <span v-if="p.audited_ex21_multiple != null" class="text-[11px] text-slate-400 num-mono">
              2022 起 {{ p.audited_ex21_multiple.toFixed(2) }}x
            </span>
            <span v-else-if="p.audited_oos_return_pct != null" class="text-[11px] text-slate-400 num-mono">
              OOS {{ formatSigned(p.audited_oos_return_pct, 1, '%') }}
            </span>
          </div>
          <div class="mt-1.5 flex items-center justify-between text-[10px] text-slate-400 num-mono">
            <span>{{ p.leverage }}x · {{ p.pyramid_enabled ? '浮盈加仓+保本锁' : '无加仓' }}</span>
            <span class="inline-flex items-center gap-1" :class="p.running ? 'text-emerald-400' : 'text-slate-500'">
              <i class="w-1.5 h-1.5 rounded-full inline-block" :class="p.running ? 'bg-emerald-400' : 'bg-slate-600'"></i>
              {{ p.running ? `运行(${p.open_count}仓)` : '待机' }}
            </span>
          </div>
        </button>
      </div>

      <!-- 子模块导航 Tab -->
      <div class="flex flex-wrap items-center justify-between gap-3 pt-2 border-t border-slate-800/80">
        <div class="flex flex-wrap items-center gap-1.5">
          <button
            v-for="tab in subTabs"
            :key="tab.key"
            class="px-3.5 py-1.5 rounded-lg text-xs font-medium transition-colors"
            :class="
              activeSubTab === tab.key
                ? 'bg-emerald-500/20 text-emerald-200 border border-emerald-500/35'
                : 'text-slate-400 hover:text-slate-200 hover:bg-slate-800/60 border border-transparent'
            "
            @click="switchSubTab(tab.key)"
          >
            {{ tab.label }}
          </button>
        </div>
        <div v-if="overview?.config" class="text-[11px] text-slate-400 num-mono truncate">
          配置: <span class="text-slate-200">{{ overview.config.config_file }}</span>
          · 周期 <span class="text-emerald-300">{{ overview.config.timeframe }}</span>
          · 杠杆 <span class="text-amber-300">{{ overview.config.short_swing.research_leverage }}x</span>
          · <span class="text-emerald-400">DRY-RUN 锁定</span>
        </div>
      </div>
    </div>

    <!-- ==================== TAB 1: 实时模拟盘总览与持仓 ==================== -->
    <template v-if="activeSubTab === 'overview'">
      <!-- 顶部 4 张 KPI 卡片 -->
      <div v-if="overview" class="grid grid-cols-1 sm:grid-cols-2 xl:grid-cols-4 gap-4">
        <div class="terminal-card p-4">
          <div class="text-xs text-slate-400">模拟盘实时总净值（USDT）</div>
          <div class="mt-1.5 text-2xl font-bold num-mono text-white">
            {{ formatNumber(overview.portfolio.total_equity_usdt) }}
          </div>
          <div class="mt-1.5 flex items-center justify-between text-xs num-mono">
            <span :class="overview.portfolio.total_return_pct >= 0 ? 'text-emerald-400' : 'text-rose-400'">
              累计 {{ formatSigned(overview.portfolio.total_return_pct, 2, '%') }}
            </span>
            <span class="text-slate-400">初始 {{ formatNumber(overview.portfolio.initial_wallet_usdt, 0) }}</span>
          </div>
        </div>

        <div class="terminal-card p-4">
          <div class="text-xs text-slate-400">实时净浮盈 / 已实现盈亏</div>
          <div
            class="mt-1.5 text-2xl font-bold num-mono"
            :class="overview.portfolio.unrealized_pnl_usdt >= 0 ? 'text-emerald-400' : 'text-rose-400'"
          >
            {{ formatSigned(overview.portfolio.unrealized_pnl_usdt) }}
          </div>
          <div class="mt-1.5 flex items-center justify-between text-xs num-mono">
            <span :class="overview.portfolio.realized_pnl_usdt >= 0 ? 'text-emerald-300' : 'text-rose-300'">
              已平仓 {{ formatSigned(overview.portfolio.realized_pnl_usdt) }}
            </span>
            <span class="text-slate-400">{{ overview.portfolio.closed_count }} 笔 / 胜率 {{ overview.portfolio.win_rate_pct }}%</span>
          </div>
        </div>

        <div class="terminal-card p-4">
          <div class="text-xs text-slate-400">活跃持仓与实际敞口</div>
          <div class="mt-1.5 text-2xl font-bold num-mono text-sky-300">
            {{ overview.portfolio.open_count }} / {{ overview.config.short_swing.portfolio_cap }} 仓
          </div>
          <div class="mt-1.5 flex items-center justify-between text-xs num-mono">
            <span class="text-slate-300">名义 {{ formatNumber(overview.portfolio.total_notional_usdt, 0) }} U</span>
            <span class="text-amber-300">有效 {{ overview.portfolio.effective_leverage.toFixed(2) }}x</span>
          </div>
        </div>

        <div class="terminal-card p-4">
          <div class="text-xs text-slate-400">2021–2026 原生 Freqtrade 审计表现</div>
          <div class="mt-1.5 text-2xl font-bold num-mono text-emerald-400">
            {{ auditedFull ? `${(auditedFull.final_balance_usdt / 1000).toFixed(1)}x` : '--' }}
          </div>
          <div class="mt-1.5 flex items-center justify-between text-xs num-mono">
            <span class="text-emerald-300">
              CAGR {{ auditedFull ? formatSigned(auditedFull.cagr_pct, 1, '%') : '--' }}
            </span>
            <span class="text-slate-400">
              Cal {{ auditedFull ? auditedFull.calmar_ratio.toFixed(2) : '--' }} · OOS
              {{ auditedOos ? formatSigned(auditedOos.net_return_pct, 1, '%') : '--' }}
            </span>
          </div>
        </div>
      </div>

      <div v-if="overview" class="terminal-card p-4">
        <div class="flex flex-wrap items-center justify-between gap-2 mb-3">
          <div>
            <div class="text-sm font-semibold text-slate-100">{{ overview.config.name }} · 核心规则快照</div>
            <div class="text-xs text-slate-400 mt-0.5">{{ overview.config.description }}</div>
          </div>
          <div class="flex items-center gap-2">
            <el-button size="small" @click="switchSubTab('charts')">查看多周期 K 线</el-button>
            <el-button size="small" type="primary" plain @click="switchSubTab('backtest')">查看 6 年审计对比</el-button>
          </div>
        </div>
        <div class="grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-6 gap-2.5 text-xs">
          <div class="rounded-lg bg-slate-900/70 border border-slate-800 p-2.5">
            <div class="text-slate-400">{{ overview.config.short_swing.consensus_mode === 1 ? '三速慢线共识' : '双层超级趋势' }}</div>
            <div class="num-mono font-semibold text-slate-100 mt-0.5">
              <template v-if="overview.config.short_swing.consensus_mode === 1">
                {{ v4SlowMultipliers }} × ATR
              </template>
              <template v-else>
                ATR({{ overview.config.short_swing.atr_period }}) · {{ overview.config.short_swing.fast_mult }} / {{ overview.config.short_swing.slow_mult }}
              </template>
            </div>
          </div>
          <div class="rounded-lg bg-slate-900/70 border border-slate-800 p-2.5">
            <div class="text-slate-400">EMA 趋势过滤</div>
            <div class="num-mono font-semibold text-slate-100 mt-0.5">
              {{
                overview.config.short_swing.ema_fast_period > 0
                  ? `EMA ${overview.config.short_swing.ema_fast_period} / ${overview.config.short_swing.ema_slow_period}`
                  : '关闭（纯双层）'
              }}
            </div>
          </div>
          <div class="rounded-lg bg-slate-900/70 border border-slate-800 p-2.5">
            <div class="text-slate-400">ATR 波动扩张门控</div>
            <div class="num-mono font-semibold text-sky-300 mt-0.5">
              {{
                overview.config.short_swing.atr_long_period > 0
                  ? `ATR/${overview.config.short_swing.atr_long_period} ≥ ${overview.config.short_swing.min_vol_ratio}`
                  : '关闭'
              }}
            </div>
          </div>
          <div class="rounded-lg bg-slate-900/70 border border-slate-800 p-2.5">
            <div class="text-slate-400">浮盈金字塔加仓</div>
            <div
              class="num-mono font-semibold mt-0.5"
              :class="overview.config.short_swing.pyramid_max_adds > 0 ? 'text-emerald-300' : 'text-slate-400'"
            >
              {{
                overview.config.short_swing.pyramid_max_adds > 0
                  ? `+${overview.config.short_swing.pyramid_arm_atr} ATR 加 ${overview.config.short_swing.pyramid_max_adds} 次`
                  : '关闭'
              }}
            </div>
          </div>
          <div class="rounded-lg bg-slate-900/70 border border-slate-800 p-2.5">
            <div class="text-slate-400">加仓保本止损锁</div>
            <div class="num-mono font-semibold text-amber-300 mt-0.5">
              {{
                overview.config.short_swing.pyramid_max_adds > 0
                  ? `均价 +${(overview.config.short_swing.pyramid_lock_be_offset * 100).toFixed(2)}%`
                  : '不适用'
              }}
            </div>
          </div>
          <div class="rounded-lg bg-slate-900/70 border border-slate-800 p-2.5">
            <div class="text-slate-400">风险与杠杆上限</div>
            <div class="num-mono font-semibold text-slate-100 mt-0.5">
              {{ (overview.config.short_swing.risk_fraction * 100).toFixed(1) }}% · {{ overview.config.short_swing.research_leverage }}x · {{ overview.config.short_swing.max_notional_fraction }}/{{ overview.config.short_swing.max_total_notional_fraction }}x
            </div>
          </div>
        </div>
      </div>

      <!-- 活跃持仓表 -->
      <div v-if="overview" class="terminal-card p-5">
        <div class="flex flex-wrap items-center justify-between gap-2 mb-3">
          <div>
            <h3 class="text-sm font-semibold text-slate-100">当前活跃模拟持仓（{{ overview.portfolio.open_count }} 笔）</h3>
            <p class="text-xs text-slate-400 mt-0.5">
              只读读取 {{ overview.portfolio.db_path || '独立 SQLite 模拟库' }}，实时显示浮盈加仓触发线与保本止损锁状态
            </p>
          </div>
          <el-button
            v-if="!overview.service.running && canControlService"
            type="primary"
            size="small"
            :loading="controllingService"
            @click="handleControlService('start')"
          >
            启动该档模拟盘
          </el-button>
        </div>

        <el-table
          v-if="overview.portfolio.open_positions.length > 0"
          :data="overview.portfolio.open_positions"
          size="small"
          style="width: 100%"
        >
          <el-table-column label="合约 / 方向" width="145">
            <template #default="{ row }">
              <div class="flex items-center gap-1.5">
                <span class="font-semibold text-slate-100">{{ row.symbol }}</span>
                <el-tag :type="row.is_short ? 'danger' : 'success'" size="small" effect="dark">
                  {{ row.side }} {{ row.leverage }}x
                </el-tag>
              </div>
            </template>
          </el-table-column>
          <el-table-column label="加仓 / 保本状态" width="175">
            <template #default="{ row }">
              <div class="flex flex-wrap gap-1">
                <el-tag v-if="row.is_pyramided" type="success" size="small" effect="plain">
                  已加仓 ({{ row.entry_count }}笔)
                </el-tag>
                <el-tag v-if="row.be_locked" type="warning" size="small" effect="plain">保本锁激活</el-tag>
                <span v-if="!row.is_pyramided && row.pyr_trigger_price" class="text-[11px] text-slate-400 num-mono">
                  加仓线 {{ formatNumber(row.pyr_trigger_price) }}
                </span>
                <span v-else-if="!row.is_pyramided" class="text-[11px] text-slate-500">单仓持有</span>
              </div>
            </template>
          </el-table-column>
          <el-table-column label="均价 / 现价" min-width="150">
            <template #default="{ row }">
              <div class="num-mono text-xs text-slate-200">{{ formatNumber(row.open_rate) }}</div>
              <div class="num-mono text-xs text-slate-400">现 {{ formatNumber(row.current_rate) }} ({{ formatSigned(row.price_move_pct, 2, '%') }})</div>
            </template>
          </el-table-column>
          <el-table-column label="保证金 / 名义" min-width="140">
            <template #default="{ row }">
              <div class="num-mono text-xs text-slate-200">{{ formatNumber(row.stake_amount) }} U</div>
              <div class="num-mono text-[11px] text-slate-400">名义 {{ formatNumber(row.notional_usdt, 0) }} U</div>
            </template>
          </el-table-column>
          <el-table-column label="实时净浮盈" min-width="130">
            <template #default="{ row }">
              <div class="num-mono font-bold text-xs" :class="row.net_unreal_usdt >= 0 ? 'text-emerald-400' : 'text-rose-400'">
                {{ formatSigned(row.net_unreal_usdt) }} U
              </div>
              <div class="num-mono text-[11px]" :class="row.roi_margin_pct >= 0 ? 'text-emerald-300' : 'text-rose-300'">
                ROI {{ formatSigned(row.roi_margin_pct, 2, '%') }}
              </div>
            </template>
          </el-table-column>
          <el-table-column label="硬止损 / 强平价" min-width="155">
            <template #default="{ row }">
              <div class="num-mono text-xs text-amber-300">
                SL {{ row.stop_loss ? formatNumber(row.stop_loss) : '--' }}
                <span v-if="row.dist_to_stop_pct !== null" class="text-[10px] text-slate-400">({{ row.dist_to_stop_pct.toFixed(1) }}%)</span>
              </div>
              <div class="num-mono text-[11px] text-rose-400/90">
                Liq {{ row.liquidation_price ? formatNumber(row.liquidation_price) : '--' }}
              </div>
            </template>
          </el-table-column>
          <el-table-column label="操作" width="90" align="right">
            <template #default="{ row }">
              <el-button link type="primary" size="small" @click="inspectSymbolChart(row.symbol)">看 K 线</el-button>
            </template>
          </el-table-column>
        </el-table>
        <div v-else class="py-8 text-center text-xs text-slate-500">
          {{
            overview.portfolio.db_exists
              ? '当前该档位暂无活跃持仓，等待下一根收盘 K 线触发双层超级趋势信号。'
              : '该档位模拟盘尚未产生交易数据库；点击上方「启动该档模拟盘」或到「引擎启停与配置」启动即可开始模拟撮合。'
          }}
        </div>
      </div>

      <!-- 近期已平仓模拟记录 -->
      <div v-if="overview && overview.portfolio.closed_trades.length > 0" class="terminal-card p-5">
        <h3 class="text-sm font-semibold text-slate-100 mb-3">近期模拟盘已平仓记录（最近 {{ overview.portfolio.closed_trades.length }} 笔）</h3>
        <el-table :data="overview.portfolio.closed_trades.slice(0, 20)" size="small" style="width: 100%">
          <el-table-column prop="id" label="#ID" width="60" align="center" />
          <el-table-column label="交易对 / 方向" width="135">
            <template #default="{ row }">
              <span class="font-medium text-slate-200">{{ row.symbol }}</span>
              <el-tag :type="row.side === 'SHORT' ? 'danger' : 'success'" size="small" class="ml-1.5">{{ row.side }}</el-tag>
            </template>
          </el-table-column>
          <el-table-column label="加仓" width="75" align="center">
            <template #default="{ row }">
              <el-tag v-if="row.is_pyramided" type="success" size="small" effect="plain">已加仓</el-tag>
              <span v-else class="text-xs text-slate-500">-</span>
            </template>
          </el-table-column>
          <el-table-column label="开/平仓价" min-width="150">
            <template #default="{ row }">
              <span class="num-mono text-xs text-slate-300">{{ formatNumber(row.open_rate) }} → {{ formatNumber(row.close_rate) }}</span>
            </template>
          </el-table-column>
          <el-table-column label="净盈亏" min-width="130">
            <template #default="{ row }">
              <span class="num-mono font-semibold text-xs" :class="row.profit_abs >= 0 ? 'text-emerald-400' : 'text-rose-400'">
                {{ formatSigned(row.profit_abs) }} U ({{ formatSigned(row.profit_pct, 2, '%') }})
              </span>
            </template>
          </el-table-column>
          <el-table-column prop="exit_reason" label="退出原因" min-width="165" />
          <el-table-column prop="close_date_utc" label="平仓时间 (UTC)" min-width="155" />
        </el-table>
      </div>

      <div v-if="overview?.storage" class="space-y-4">
        <div class="terminal-card p-5">
          <div class="flex flex-wrap items-center justify-between gap-2 mb-3">
            <div>
              <div class="flex flex-wrap items-center gap-2">
                <h3 class="text-sm font-semibold text-slate-100">短线波段模拟盘账本</h3>
                <el-tag
                  :type="overview.storage.storage_backend === 'postgresql' ? 'success' : 'info'"
                  size="small"
                  effect="dark"
                >
                  {{
                    overview.storage.storage_backend === 'postgresql'
                      ? `PostgreSQL · ${overview.storage.database_name || 'lxb_trade'} (多 Schema 隔离)`
                      : '本地 SQLite 账本（部署 K3s 后自动切 PostgreSQL）'
                  }}
                </el-tag>
              </div>
              <p class="text-xs text-slate-400 mt-0.5">
                查看各预设的账本位置、运行状态与日志，也可启停模拟盘。
              </p>
            </div>
            <el-button size="small" @click="featherDialogOpen = true">
              查看 2021–2026 行情文件明细 ({{ overview.storage.market_data.file_count }})
            </el-button>
          </div>
          <el-table :data="overview.storage.dryrun_ledgers" size="small" style="width: 100%">
            <el-table-column label="策略档位" min-width="175">
              <template #default="{ row }">
                <div class="flex items-center gap-1.5">
                  <el-tag :type="row.version === 'V3' ? 'success' : 'primary'" size="small" effect="dark">
                    {{ row.version }}
                  </el-tag>
                  <span class="font-medium text-xs" :class="activePreset === row.preset_id ? 'text-emerald-300' : 'text-slate-100'">
                    {{ row.name }}
                  </span>
                </div>
                <div class="text-[10px] text-slate-500 num-mono mt-0.5">{{ row.config_rel_path }} · {{ row.timeframe }} · {{ row.leverage }}x</div>
              </template>
            </el-table-column>
            <el-table-column label="模拟盘账本位置（PG Schema / SQLite）" min-width="235">
              <template #default="{ row }">
                <div class="num-mono text-[11px] text-slate-200 break-all">{{ row.db_rel_path }}</div>
                <div class="mt-0.5 flex flex-wrap items-center gap-1.5 text-[10px] num-mono">
                  <el-tag :type="row.db_exists ? 'success' : 'info'" size="small" effect="plain">
                    {{
                      row.storage_mode === 'postgresql'
                        ? row.db_exists
                          ? `PG 表已就绪 (${row.pg_schema})`
                          : `待初始化 (${row.pg_schema})`
                        : row.db_exists
                          ? `已生成 · ${row.db_size_kb} KB`
                          : '未生成（启动模拟盘后创建）'
                    }}
                  </el-tag>
                  <span v-if="row.storage_mode !== 'postgresql' && row.pg_schema" class="text-slate-500">
                    PG: {{ row.pg_schema }}
                  </span>
                </div>
              </template>
            </el-table-column>
            <el-table-column label="账本净值 / 持仓" min-width="140" align="right">
              <template #default="{ row }">
                <div class="num-mono text-xs text-slate-100">{{ formatNumber(row.realized_wallet_usdt) }} U</div>
                <div class="num-mono text-[10px] text-slate-400">
                  在持 {{ row.open_count }} 仓 · 已平 {{ row.closed_count }} 笔
                </div>
              </template>
            </el-table-column>
            <el-table-column label="独立运行日志" min-width="200">
              <template #default="{ row }">
                <div class="num-mono text-[11px] text-slate-300 break-all">{{ row.log_rel_path }}</div>
                <div class="num-mono text-[10px] text-slate-500">
                  {{ row.log_exists ? `${row.log_size_kb} KB` : '暂无日志' }}
                </div>
              </template>
            </el-table-column>
            <el-table-column label="状态" width="90" align="center">
              <template #default="{ row }">
                <el-tag :type="row.running ? 'success' : 'info'" size="small" effect="dark">
                  {{ row.running ? '运行中' : '待机' }}
                </el-tag>
              </template>
            </el-table-column>
            <el-table-column label="快捷操作" width="150" align="right">
              <template #default="{ row }">
                <div class="flex items-center justify-end gap-1">
                  <el-button link type="primary" size="small" @click="selectPreset(row.preset_id)">切换</el-button>
                  <el-button
                    v-if="canControlService && !row.running"
                    link
                    type="success"
                    size="small"
                    :loading="controllingPresetId === row.preset_id"
                    @click="handleControlPreset(row.preset_id, 'start')"
                  >
                    启动
                  </el-button>
                  <el-button
                    v-else-if="canControlService && row.running"
                    link
                    type="danger"
                    size="small"
                    :loading="controllingPresetId === row.preset_id"
                    @click="handleControlPreset(row.preset_id, 'stop')"
                  >
                    停止
                  </el-button>
                </div>
              </template>
            </el-table-column>
          </el-table>
        </div>

        <!-- 审计报表文件 & 本地 2021-2026 行情数据状态 -->
        <div class="grid grid-cols-1 xl:grid-cols-2 gap-4">
          <div class="terminal-card p-5">
            <div class="flex items-center justify-between mb-3">
              <h3 class="text-sm font-semibold text-slate-100">2021–2026 回测审计数据文件</h3>
              <el-button link type="primary" size="small" @click="switchSubTab('backtest')">进入审计与重测 →</el-button>
            </div>
            <div class="space-y-2">
              <div
                v-for="rep in overview.storage.audit_reports"
                :key="rep.id"
                class="rounded-lg bg-slate-900/70 border border-slate-800 px-3 py-2 flex items-center justify-between gap-3"
              >
                <div class="min-w-0">
                  <div class="flex items-center gap-1.5">
                    <el-tag :type="rep.version === 'V3' ? 'success' : rep.version === 'V2' ? 'primary' : 'info'" size="small">
                      {{ rep.version }}
                    </el-tag>
                    <span class="text-xs font-medium text-slate-100 truncate">{{ rep.label }}</span>
                  </div>
                  <div class="text-[11px] text-slate-400 num-mono mt-0.5 truncate">{{ rep.rel_path }}</div>
                </div>
                <div class="text-right shrink-0 num-mono">
                  <div class="text-xs" :class="rep.exists ? 'text-emerald-400' : 'text-slate-500'">
                    {{ rep.exists ? `${rep.size_kb} KB (${rep.entry_count}项)` : '尚未生成' }}
                  </div>
                  <div v-if="rep.updated_at" class="text-[10px] text-slate-500">{{ rep.updated_at.slice(0, 16).replace('T', ' ') }}</div>
                </div>
              </div>
            </div>
          </div>

          <div class="terminal-card p-5">
            <div class="flex items-center justify-between mb-3">
              <h3 class="text-sm font-semibold text-slate-100">Gate 2021–2026 本地历史行情与资金费库</h3>
              <el-tag :type="overview.storage.market_data.core_ready ? 'success' : 'warning'" size="small" effect="dark">
                {{ overview.storage.market_data.core_ready ? '三币全周期已就绪' : '数据不完整' }}
              </el-tag>
            </div>
            <div class="grid grid-cols-2 sm:grid-cols-3 gap-2.5 text-xs mb-3">
              <div class="rounded-lg bg-slate-900/70 border border-slate-800 p-2.5">
                <div class="text-slate-400">存储目录</div>
                <div class="num-mono text-[11px] text-slate-200 mt-0.5 break-all">{{ overview.storage.market_data.rel_dir }}</div>
              </div>
              <div class="rounded-lg bg-slate-900/70 border border-slate-800 p-2.5">
                <div class="text-slate-400">Feather 文件 / 容量</div>
                <div class="num-mono font-semibold text-emerald-300 mt-0.5">
                  {{ overview.storage.market_data.file_count }} 个 · {{ overview.storage.market_data.total_size_mb }} MB
                </div>
              </div>
              <div class="rounded-lg bg-slate-900/70 border border-slate-800 p-2.5">
                <div class="text-slate-400">已缓存周期</div>
                <div class="num-mono font-semibold text-sky-300 mt-0.5">
                  {{ overview.storage.market_data.timeframes.join(' / ') || '--' }}
                </div>
              </div>
            </div>
            <div class="text-xs text-slate-400 mb-2">
              已缓存币种：<span class="num-mono text-slate-200">{{ overview.storage.market_data.symbols.join(' · ') }}</span>
            </div>
            <div class="flex items-center justify-between pt-2 border-t border-slate-800/80 text-[11px] text-slate-400">
              <span>含成交 K 线、标记价与 2021–2026 真实结算资金费，可直接在线重测任意窗口</span>
              <el-button link type="primary" size="small" @click="featherDialogOpen = true">明细</el-button>
            </div>
          </div>
        </div>
      </div>
    </template>

    <!-- ==================== TAB 2: 多周期 K 线与双层超级趋势 ==================== -->
    <template v-else-if="activeSubTab === 'charts'">
      <div class="terminal-card p-5 space-y-4">
        <div class="flex flex-wrap items-center justify-between gap-3">
          <div class="flex flex-wrap items-center gap-2.5">
            <div class="inline-flex items-center rounded-lg bg-slate-900/90 border border-slate-800 p-0.5 text-xs num-mono">
              <button
                v-for="sym in ['BTC', 'ETH', 'SOL']"
                :key="sym"
                type="button"
                class="px-2.5 py-1 rounded-md transition-colors cursor-pointer"
                :class="
                  chartSymbol === sym
                    ? 'bg-emerald-500/20 text-emerald-300 border border-emerald-500/40 font-semibold'
                    : 'text-slate-400 hover:text-slate-200 border border-transparent'
                "
                @click="selectChartSymbol(sym)"
              >
                {{ sym }}/USDT
              </button>
            </div>
            <div class="inline-flex items-center rounded-lg bg-slate-900/90 border border-slate-800 p-0.5 text-xs num-mono">
              <button
                v-for="tf in ['30m', '15m', '5m']"
                :key="tf"
                type="button"
                class="px-2.5 py-1 rounded-md transition-colors cursor-pointer"
                :class="
                  chartTimeframe === tf
                    ? 'bg-sky-500/20 text-sky-300 border border-sky-500/40 font-semibold'
                    : 'text-slate-400 hover:text-slate-200 border border-transparent'
                "
                @click="selectChartTimeframe(tf)"
              >
                {{ tf }}
              </button>
            </div>
            <el-button size="small" :loading="loadingChart" @click="loadChart">刷新 K 线</el-button>
          </div>
          <div class="flex flex-wrap items-center gap-3 text-xs text-slate-300">
            <span class="flex items-center gap-1.5"><i class="w-3 h-0.5 bg-emerald-400 inline-block"></i>快速超级趋势</span>
            <span class="flex items-center gap-1.5"><i class="w-3 h-0.5 bg-amber-400 inline-block"></i>慢速主潮退出轨</span>
            <span v-if="(chartData?.ema_fast.length ?? 0) > 0" class="flex items-center gap-1.5">
              <i class="w-3 h-0.5 bg-sky-400 inline-block"></i>EMA{{ chartData?.params.ema_fast_period }} / EMA{{ chartData?.params.ema_slow_period }}
            </span>
            <span v-if="chartData" class="text-[11px] text-slate-500 num-mono">
              源: {{ chartData.source === 'gate_live_rest' ? 'Gate 实时' : '本地 Feather' }}
            </span>
          </div>
        </div>

        <!-- 实时指标条 -->
        <div v-if="chartData" class="grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-6 gap-2.5 text-xs">
          <div class="rounded-lg bg-slate-900/70 border border-slate-800 p-2.5">
            <div class="text-slate-400">当前实时价</div>
            <div
              class="num-mono font-bold text-sm mt-0.5 transition-colors duration-150"
              :class="
                chartData && store.priceFlash[chartData.pair] === 'up'
                  ? 'text-emerald-300'
                  : chartData && store.priceFlash[chartData.pair] === 'down'
                    ? 'text-rose-300'
                    : 'text-white'
              "
            >
              {{ formatNumber(chartLivePrice) }}
            </div>
          </div>
          <div class="rounded-lg bg-slate-900/70 border border-slate-800 p-2.5">
            <div class="text-slate-400">Wilder ATR({{ chartData.params.atr_period }})</div>
            <div class="num-mono font-semibold text-sm text-slate-200 mt-0.5">
              {{ formatNumber(chartData.latest.atr) }} ({{ chartData.latest.atr_pct.toFixed(2) }}%)
            </div>
          </div>
          <div class="rounded-lg bg-slate-900/70 border border-slate-800 p-2.5">
            <div class="text-slate-400">ATR 波动比 / 门控</div>
            <div
              class="num-mono font-semibold text-sm mt-0.5"
              :class="chartData.latest.vol_gate_open ? 'text-emerald-400' : 'text-amber-400'"
            >
              {{ chartData.latest.vol_ratio.toFixed(2) }} · {{ chartData.latest.vol_gate_open ? '放行' : '低波静默' }}
            </div>
          </div>
          <div class="rounded-lg bg-slate-900/70 border border-slate-800 p-2.5">
            <div class="text-slate-400">快 / 慢超级趋势</div>
            <div class="num-mono font-semibold text-sm mt-0.5">
              <span :class="chartData.latest.fast_dir >= 0 ? 'text-emerald-400' : 'text-rose-400'">
                快{{ chartData.latest.fast_dir >= 0 ? '多' : '空' }}
              </span>
              /
              <span :class="chartData.latest.slow_dir >= 0 ? 'text-emerald-300' : 'text-rose-300'">
                慢{{ chartData.latest.slow_dir >= 0 ? '多' : '空' }}
              </span>
            </div>
          </div>
          <div class="rounded-lg bg-slate-900/70 border border-slate-800 p-2.5">
            <div class="text-slate-400">慢速退出参考轨</div>
            <div class="num-mono font-semibold text-sm text-amber-300 mt-0.5">{{ formatNumber(chartData.latest.slow_band) }}</div>
          </div>
          <div class="rounded-lg bg-slate-900/70 border border-slate-800 p-2.5">
            <div class="text-slate-400">EMA 趋势 / 持仓</div>
            <div class="num-mono font-semibold text-sm mt-0.5">
              <span v-if="chartData.latest.ema_bull !== null" :class="chartData.latest.ema_bull ? 'text-emerald-400' : 'text-rose-400'">
                {{ chartData.latest.ema_bull ? '多头排列' : '空头排列' }}
              </span>
              <span v-else class="text-slate-400">无 EMA</span>
              <span v-if="chartData.position" class="ml-1 text-sky-300">· {{ chartData.position.side }}</span>
            </div>
          </div>
        </div>

        <!-- K 线 + 复用 L2 订单簿 -->
        <div class="grid grid-cols-1 xl:grid-cols-12 gap-4">
          <div
            ref="klineEl"
            class="xl:col-span-8 w-full h-[500px] rounded-lg overflow-hidden border border-slate-800 bg-[#0b101b]"
          ></div>
          <div class="xl:col-span-4">
            <OrderBookPanel :symbol="chartSymbol" />
          </div>
        </div>
      </div>
    </template>

    <!-- ==================== TAB 3: 2021–2026 审计回测对比 & 云端回测 ==================== -->
    <template v-else-if="activeSubTab === 'backtest'">
      <div class="terminal-card p-4 flex flex-wrap items-center justify-between gap-3">
        <div class="flex flex-wrap items-center gap-2.5">
          <span class="px-2.5 py-1 rounded-md text-xs font-semibold bg-emerald-500/15 text-emerald-300 border border-emerald-500/30 num-mono">
            Gate · {{ activeBacktestWindow || '原生 Freqtrade 2026.11' }}
          </span>
          <span class="text-xs text-slate-400">
            基准单边 0.075% · 压力 0.100% · 真实资金费 · 锁定 Gate 风险档位
          </span>
          <span
            v-if="backtests?.active_run_id"
            class="inline-flex items-center gap-1.5 px-2.5 py-0.5 rounded-full text-xs bg-amber-500/15 text-amber-300 border border-amber-500/30"
          >
            <span class="w-2 h-2 rounded-full bg-amber-400 animate-ping"></span>
            云端回测 #{{ backtests.active_run_id }} 运行中...
          </span>
        </div>
        <div class="flex items-center gap-2">
          <el-button size="small" :loading="loadingBacktests" @click="loadBacktests">刷新回测</el-button>
          <el-button
            v-if="canRunBacktest"
            type="primary"
            size="small"
            :disabled="Boolean(backtests?.active_run_id)"
            @click="openRunDialog"
          >
            + 发起短线在线回测
          </el-button>
        </div>
      </div>

      <div v-if="ex21Reports.length" class="terminal-card flex flex-wrap items-baseline gap-x-5 gap-y-2 p-4 text-xs text-slate-300">
        <span class="font-semibold">{{ overview?.config.name }} · 2022 年起</span>
        <span v-for="report in ex21Reports" :key="report.fee_each_side" class="num-mono">
          单边 {{ (report.fee_each_side * 100).toFixed(3) }}% ·
          {{ formatNumber(report.final_balance_usdt, 2) }} USDT
          ({{ (report.final_balance_usdt / report.starting_balance_usdt).toFixed(2) }}x)
        </span>
      </div>

      <!-- 双图表区：逐年复利对比 & 选中方案分币种/多空贡献 -->
      <div class="grid grid-cols-1 xl:grid-cols-3 gap-4">
        <div class="terminal-card p-5 xl:col-span-2">
          <div class="flex flex-wrap items-center justify-between gap-2 mb-3">
            <div>
              <h3 class="text-sm font-semibold text-slate-100">
                <template v-if="selectedCustomRun">
                  自定义重测 #{{ selectedCustomRun.id }}（{{ selectedCustomRun.name }}）· 逐年收益率对比
                </template>
                <template v-else>
                  逐年复利收益率对比（{{ selectedAudit?.name || overview?.config.name || '所选预设' }}）
                </template>
              </h3>
              <p class="text-xs text-slate-400 mt-0.5">
                {{ selectedCustomRun ? `区间 ${selectedCustomRun.timerange} · 单边费率 ${(selectedCustomRun.fee * 100).toFixed(3)}%` : '点击下方审计表任意一行可切换高亮方案，或点击右侧「重新回测」验证' }}
              </p>
            </div>
            <div class="flex items-center gap-2">
              <span v-if="activeChartReport" class="text-sm font-bold num-mono text-emerald-400">
                {{ (activeChartReport.final_balance_usdt / activeChartReport.starting_balance_usdt).toFixed(1) }}x
                ({{ formatSigned(activeChartReport.net_return_pct, 1, '%') }})
              </span>
              <el-button v-if="selectedCustomRun" link type="info" size="small" @click="clearCustomChart">切回官方审计对比</el-button>
            </div>
          </div>
          <div ref="yearlyChartEl" class="w-full h-[290px]"></div>
        </div>

        <div class="terminal-card p-5">
          <h3 class="text-sm font-semibold text-slate-100 mb-1">
            {{ selectedCustomRun ? selectedCustomRun.name : selectedAudit?.name || overview?.config.name || '所选预设' }} · 分币种净盈利（USDT）
          </h3>
          <p v-if="activeChartReport" class="text-xs text-slate-400 num-mono mb-3">
            多头 {{ formatSigned(activeChartReport.long_net_usdt, 0) }} · 空头 {{ formatSigned(activeChartReport.short_net_usdt, 0) }}
          </p>
          <div ref="pairChartEl" class="w-full h-[270px]"></div>
        </div>
      </div>

      <!-- V1 -> V2 -> V3 官方审计对比表 -->
      <div class="terminal-card p-5">
        <div class="flex flex-wrap items-center justify-between gap-2 mb-3">
          <div>
            <h3 class="text-sm font-semibold text-slate-100">原生 Freqtrade 全区间回测归档</h3>
            <p class="text-xs text-slate-400 mt-0.5">
              点击行可切换上方图表；点击右侧「详情」查看 6 年逐年复利与出场分布，点击「重新回测」用原生 Freqtrade 引擎实时重跑
            </p>
          </div>
          <span v-if="backtests?.storage?.market_data" class="text-[11px] text-slate-400 num-mono">
            行情库: {{ backtests.storage.market_data.file_count }} Feather ({{ backtests.storage.market_data.total_size_mb }} MB)
          </span>
        </div>
        <el-table
          :data="backtests?.audited || []"
          size="small"
          style="width: 100%"
          highlight-current-row
          @row-click="onSelectAuditRow"
        >
          <el-table-column label="版本与方案" min-width="205">
            <template #default="{ row }">
              <div class="flex items-center gap-1.5">
                <el-tag :type="row.version === 'V3' ? 'success' : row.version === 'V2' ? 'primary' : 'info'" size="small" effect="dark">
                  {{ row.version }}
                </el-tag>
                <span class="font-medium" :class="!selectedCustomRun && selectedAuditId === row.id ? 'text-emerald-300' : 'text-slate-100'">
                  {{ row.name }}
                </span>
              </div>
              <div class="text-[11px] text-slate-500 num-mono mt-0.5">
                {{ row.timeframe }} · {{ row.leverage }}x · {{ row.pyramid_enabled ? '浮盈加仓+保本锁' : '无加仓' }}
              </div>
            </template>
          </el-table-column>
          <el-table-column label="2021–2024 开发期" min-width="115" align="right">
            <template #default="{ row }">
              <span class="num-mono text-xs text-slate-200">
                {{ row.development_2021_2024 ? formatSigned(row.development_2021_2024.net_return_pct, 1, '%') : '--' }}
              </span>
            </template>
          </el-table-column>
          <el-table-column label="2025–2026 样本外" min-width="115" align="right">
            <template #default="{ row }">
              <span class="num-mono text-xs font-semibold text-sky-300">
                {{ row.holdout_2025_2026 ? formatSigned(row.holdout_2025_2026.net_return_pct, 2, '%') : '--' }}
              </span>
            </template>
          </el-table-column>
          <el-table-column label="2021–2026 全段 (0.075%)" min-width="170" align="right">
            <template #default="{ row }">
              <div v-if="row.full_2021_2026" class="num-mono">
                <div class="font-bold text-emerald-400">
                  {{ (row.full_2021_2026.final_balance_usdt / 1000).toFixed(1) }}x ({{ formatNumber(row.full_2021_2026.final_balance_usdt, 0) }} U)
                </div>
                <div class="text-[10px] text-slate-400">CAGR +{{ row.full_2021_2026.cagr_pct.toFixed(1) }}%</div>
              </div>
            </template>
          </el-table-column>
          <el-table-column label="压力费率 (0.100%)" min-width="140" align="right">
            <template #default="{ row }">
              <span v-if="row.full_2021_2026_stress" class="num-mono text-xs text-amber-300">
                {{ (row.full_2021_2026_stress.final_balance_usdt / 1000).toFixed(1) }}x ({{ formatNumber(row.full_2021_2026_stress.final_balance_usdt, 0) }} U)
              </span>
            </template>
          </el-table-column>
          <el-table-column label="笔数 / 中位持仓" width="115" align="center">
            <template #default="{ row }">
              <span v-if="row.full_2021_2026" class="num-mono text-xs text-slate-300">
                {{ row.full_2021_2026.trades }} / {{ row.full_2021_2026.median_hold_hours.toFixed(1) }}h
              </span>
            </template>
          </el-table-column>
          <el-table-column label="回撤(平仓) / 卡玛 / PF" min-width="160" align="right">
            <template #default="{ row }">
              <div v-if="row.full_2021_2026" class="num-mono text-xs">
                <span class="text-rose-300">{{ row.full_2021_2026.relative_drawdown_pct.toFixed(1) }}%</span>
                <span class="text-slate-400">({{ row.full_2021_2026.closed_drawdown_pct.toFixed(1) }}%)</span>
                · <span class="text-emerald-300">{{ row.full_2021_2026.calmar_ratio.toFixed(2) }}</span>
                · <span class="text-sky-300">{{ (row.full_2021_2026.profit_factor ?? 0).toFixed(2) }}</span>
              </div>
            </template>
          </el-table-column>
          <el-table-column label="操作" width="138" align="right" fixed="right">
            <template #default="{ row }">
              <div class="flex items-center justify-end gap-1">
                <el-button link type="info" size="small" @click.stop="openAuditDetail(row)">详情</el-button>
                <el-button
                  v-if="canRunBacktest"
                  link
                  type="primary"
                  size="small"
                  :disabled="Boolean(backtests?.active_run_id)"
                  @click.stop="openRetestForAudit(row)"
                >
                  重新回测
                </el-button>
              </div>
            </template>
          </el-table-column>
        </el-table>
      </div>

      <!-- 自定义在线回测记录 -->
      <div class="terminal-card p-5">
        <div class="flex items-center justify-between mb-3">
          <h3 class="text-sm font-semibold text-slate-100">自定义云端在线回测记录（{{ backtests?.custom_runs.length || 0 }} 条）</h3>
          <span class="text-xs text-slate-500">点击「切图」可在上方查看该次回测图表，点击「重测」可一键用相同参数再次执行</span>
        </div>
        <el-table v-if="(backtests?.custom_runs.length || 0) > 0" :data="backtests?.custom_runs || []" size="small" style="width: 100%">
          <el-table-column prop="id" label="ID" width="85" />
          <el-table-column label="任务名称 / 参数" min-width="230">
            <template #default="{ row }">
              <div class="font-medium text-slate-100">{{ row.name }}</div>
              <div class="text-[11px] text-slate-500 num-mono">
                {{ row.timeframe }} · {{ row.timerange }} · {{ row.params.research_leverage }}x · rf={{ (row.params.risk_fraction * 100).toFixed(1) }}% · pyr={{ row.params.pyramid_max_adds }}
              </div>
            </template>
          </el-table-column>
          <el-table-column label="状态" width="90" align="center">
            <template #default="{ row }">
              <el-tag :type="row.status === 'completed' ? 'success' : row.status === 'running' ? 'warning' : 'danger'" size="small">
                {{ row.status === 'completed' ? '已完成' : row.status === 'running' ? '运行中' : '失败' }}
              </el-tag>
            </template>
          </el-table-column>
          <el-table-column label="净收益率 / 期末" min-width="165" align="right">
            <template #default="{ row }">
              <span v-if="row.summary" class="num-mono text-xs font-bold" :class="row.summary.net_return_pct >= 0 ? 'text-emerald-400' : 'text-rose-400'">
                {{ formatSigned(row.summary.net_return_pct, 2, '%') }} ({{ formatNumber(row.summary.final_balance_usdt, 1) }} U)
              </span>
              <span v-else-if="row.error" class="text-xs text-rose-400">{{ row.error.slice(0, 80) }}</span>
              <span v-else class="text-xs text-slate-500">计算中...</span>
            </template>
          </el-table-column>
          <el-table-column label="回撤 / PF / 笔数" min-width="150" align="right">
            <template #default="{ row }">
              <span v-if="row.summary" class="num-mono text-xs text-slate-300">
                DD {{ row.summary.relative_drawdown_pct.toFixed(1) }}% · PF {{ (row.summary.profit_factor ?? 0).toFixed(2) }} · {{ row.summary.trades }}笔
              </span>
            </template>
          </el-table-column>
          <el-table-column label="耗时" width="70" align="right">
            <template #default="{ row }">
              <span class="num-mono text-xs text-slate-400">{{ row.elapsed_sec ? `${row.elapsed_sec}s` : '--' }}</span>
            </template>
          </el-table-column>
          <el-table-column label="操作" width="150" align="right" fixed="right">
            <template #default="{ row }">
              <div class="flex items-center justify-end gap-1">
                <el-button
                  v-if="row.status === 'completed' && row.summary"
                  link
                  type="success"
                  size="small"
                  @click="selectCustomRunChart(row)"
                >
                  切图
                </el-button>
                <el-button
                  v-if="canRunBacktest && row.status !== 'running'"
                  link
                  type="primary"
                  size="small"
                  :disabled="Boolean(backtests?.active_run_id)"
                  @click="rerunCustomRun(row)"
                >
                  重测
                </el-button>
                <el-button
                  v-if="canDeleteBacktest && row.status !== 'running'"
                  link
                  type="danger"
                  size="small"
                  @click="handleDeleteCustomRun(row.id)"
                >
                  删除
                </el-button>
              </div>
            </template>
          </el-table-column>
        </el-table>
        <div v-else class="py-6 text-center text-xs text-slate-500">
          暂无自定义在线回测任务；点击上方审计表任意一行的「重新回测」或右上角「+ 发起短线在线回测」即可实时用原生 Freqtrade 验证。
        </div>
      </div>
    </template>

    <!-- ==================== TAB 4: 引擎启停、参数配置与实时日志 ==================== -->
    <template v-else-if="activeSubTab === 'control'">
      <div class="grid grid-cols-1 xl:grid-cols-12 gap-4">
        <!-- 左侧：进程启停 + 参数表单 -->
        <div class="xl:col-span-7 space-y-4">
          <div v-if="overview" class="terminal-card p-5 space-y-4">
            <div class="flex flex-wrap items-center justify-between gap-3">
              <div>
                <h3 class="text-sm font-semibold text-slate-100">{{ overview.config.name }} · 独立模拟盘进程控制</h3>
                <p class="text-xs text-slate-400 mt-0.5 num-mono">
                  配置 {{ overview.config.config_file }} · 强制 dry_run=true（绝不影响 P5 海龟进程）
                </p>
              </div>
              <div class="flex items-center gap-2">
                <el-button
                  v-if="canControlService"
                  type="success"
                  size="small"
                  :disabled="overview.service.running"
                  :loading="controllingService"
                  @click="handleControlService('start')"
                >
                  启动模拟盘
                </el-button>
                <el-button
                  v-if="canControlService"
                  type="warning"
                  size="small"
                  :loading="controllingService"
                  @click="handleControlService('restart')"
                >
                  安全重启
                </el-button>
                <el-button
                  v-if="canControlService"
                  type="danger"
                  plain
                  size="small"
                  :disabled="!overview.service.running"
                  :loading="controllingService"
                  @click="handleControlService('stop')"
                >
                  停止
                </el-button>
              </div>
            </div>

            <div class="grid grid-cols-2 sm:grid-cols-4 gap-2.5 text-xs">
              <div class="rounded-lg bg-slate-900/70 border border-slate-800 p-2.5">
                <div class="text-slate-400">运行状态</div>
                <div class="num-mono font-semibold mt-0.5" :class="overview.service.running ? 'text-emerald-400' : 'text-slate-400'">
                  {{ overview.service.running ? 'RUNNING' : 'STOPPED' }}
                </div>
              </div>
              <div class="rounded-lg bg-slate-900/70 border border-slate-800 p-2.5">
                <div class="text-slate-400">{{ overview.service.mode === 'k8s' ? '独立 K8s Pod' : '进程 PID' }}</div>
                <div class="num-mono font-semibold text-slate-200 mt-0.5 truncate" :title="overview.service.pids.join(', ')">
                  {{ overview.service.pids.length > 0 ? overview.service.pids.join(', ') : '--' }}
                </div>
              </div>
              <div class="rounded-lg bg-slate-900/70 border border-slate-800 p-2.5">
                <div class="text-slate-400">错误 / 警告计数</div>
                <div class="num-mono font-semibold mt-0.5">
                  <span :class="overview.service.error_count > 0 ? 'text-rose-400' : 'text-emerald-400'">{{ overview.service.error_count }}</span>
                  /
                  <span class="text-amber-300">{{ overview.service.warning_count }}</span>
                </div>
              </div>
              <div class="rounded-lg bg-slate-900/70 border border-slate-800 p-2.5">
                <div class="text-slate-400">日志总行数</div>
                <div class="num-mono font-semibold text-slate-200 mt-0.5">{{ overview.service.line_count }}</div>
              </div>
            </div>
          </div>

          <!-- 参数编辑器 -->
          <div class="terminal-card p-5">
            <div class="flex flex-wrap items-center justify-between gap-2 mb-4">
              <div>
                <h3 class="text-sm font-semibold text-slate-100">当前预设参数</h3>
                <p class="text-xs text-slate-400 mt-0.5">后台强制保持 dry_run=true，保存后点击「安全重启」生效</p>
              </div>
              <div class="flex items-center gap-2">
                <el-button size="small" @click="syncParamForm">重置表单</el-button>
                <el-button v-if="canEditConfig" type="primary" size="small" :loading="savingParams" @click="handleSaveParams">
                  保存配置
                </el-button>
              </div>
            </div>

            <el-form :model="paramForm" label-position="top" size="small" class="grid grid-cols-2 sm:grid-cols-3 gap-x-3 gap-y-1">
              <el-form-item label="主周期">
                <el-select v-model="paramForm.timeframe" style="width: 100%" :disabled="!canEditConfig">
                  <el-option label="30m" value="30m" />
                  <el-option label="15m" value="15m" />
                  <el-option label="5m" value="5m" />
                </el-select>
              </el-form-item>
              <el-form-item label="ATR 周期">
                <el-input-number v-model="paramForm.atr_period" :min="5" :max="120" style="width: 100%" :disabled="!canEditConfig" />
              </el-form-item>
              <el-form-item label="快/慢超级趋势倍数 (快)">
                <el-input-number v-model="paramForm.fast_mult" :min="1" :max="30" :step="0.5" style="width: 100%" :disabled="!canEditConfig" />
              </el-form-item>
              <el-form-item label="快/慢超级趋势倍数 (慢)">
                <el-input-number v-model="paramForm.slow_mult" :min="2" :max="60" :step="0.5" style="width: 100%" :disabled="!canEditConfig" />
              </el-form-item>
              <el-form-item label="EMA 快线 (0=关)">
                <el-input-number v-model="paramForm.ema_fast_period" :min="0" :max="200" style="width: 100%" :disabled="!canEditConfig" />
              </el-form-item>
              <el-form-item label="EMA 慢线 (0=关)">
                <el-input-number v-model="paramForm.ema_slow_period" :min="0" :max="500" style="width: 100%" :disabled="!canEditConfig" />
              </el-form-item>
              <el-form-item label="长期 ATR 周期 (0=关)">
                <el-input-number v-model="paramForm.atr_long_period" :min="0" :max="500" style="width: 100%" :disabled="!canEditConfig" />
              </el-form-item>
              <el-form-item label="波动扩张门控阈值">
                <el-input-number v-model="paramForm.min_vol_ratio" :min="0" :max="2" :step="0.05" style="width: 100%" :disabled="!canEditConfig" />
              </el-form-item>
              <el-form-item label="单笔风险比例">
                <el-input-number v-model="paramForm.risk_fraction" :min="0.005" :max="0.05" :step="0.005" style="width: 100%" :disabled="!canEditConfig" />
              </el-form-item>
              <el-form-item label="逐仓杠杆倍数">
                <el-input-number v-model="paramForm.research_leverage" :min="1" :max="10" :step="1" style="width: 100%" :disabled="!canEditConfig" />
              </el-form-item>
              <el-form-item label="单笔名义上限 (x)">
                <el-input-number v-model="paramForm.max_notional_fraction" :min="0.5" :max="4" :step="0.25" style="width: 100%" :disabled="!canEditConfig" />
              </el-form-item>
              <el-form-item label="组合总名义上限 (x)">
                <el-input-number v-model="paramForm.max_total_notional_fraction" :min="1" :max="8" :step="0.25" style="width: 100%" :disabled="!canEditConfig" />
              </el-form-item>
              <el-form-item label="浮盈加仓次数 (0=关)">
                <el-input-number v-model="paramForm.pyramid_max_adds" :min="0" :max="2" style="width: 100%" :disabled="!canEditConfig" />
              </el-form-item>
              <el-form-item label="加仓触发 (ATR)">
                <el-input-number v-model="paramForm.pyramid_arm_atr" :min="0" :max="30" :step="0.5" style="width: 100%" :disabled="!canEditConfig" />
              </el-form-item>
              <el-form-item label="保本锁偏移">
                <el-input-number v-model="paramForm.pyramid_lock_be_offset" :min="0" :max="0.04" :step="0.001" style="width: 100%" :disabled="!canEditConfig" />
              </el-form-item>
              <el-form-item label="加仓单笔扩容倍数">
                <el-input-number v-model="paramForm.pyramid_max_pair_notional_mult" :min="1" :max="3" :step="0.25" style="width: 100%" :disabled="!canEditConfig" />
              </el-form-item>
              <el-form-item label="止损/强平安全比">
                <el-input-number v-model="paramForm.max_stop_liq_ratio" :min="0" :max="0.85" :step="0.05" style="width: 100%" :disabled="!canEditConfig" />
              </el-form-item>
              <el-form-item label="启用净值复利">
                <el-switch v-model="paramForm.compound_wallet" :disabled="!canEditConfig" />
              </el-form-item>
            </el-form>
          </div>
        </div>

        <!-- 右侧：该档模拟盘独立实时日志 -->
        <div class="xl:col-span-5 terminal-card p-5 flex flex-col">
          <div class="flex flex-wrap items-center justify-between gap-2 mb-3">
            <h3 class="text-sm font-semibold text-slate-100">实时运行日志（{{ activePreset }}）</h3>
            <div class="flex flex-wrap items-center gap-1.5">
              <el-select v-model="logLevel" size="small" style="width: 90px" @change="loadLogs">
                <el-option label="全部" value="ALL" />
                <el-option label="交易" value="TRADE" />
                <el-option label="警告" value="WARNING" />
                <el-option label="错误" value="ERROR" />
              </el-select>
              <el-checkbox v-model="hideHeartbeat" size="small" @change="loadLogs">隐藏心跳</el-checkbox>
              <el-button size="small" :loading="loadingLogs" @click="loadLogs">刷新</el-button>
            </div>
          </div>
          <el-input
            v-model="logKeyword"
            size="small"
            clearable
            placeholder="过滤日志关键词..."
            class="mb-3"
            @keyup.enter="loadLogs"
            @clear="loadLogs"
          />
          <div class="flex-1 min-h-[420px] max-h-[600px] overflow-auto rounded-lg bg-[#070b13] border border-slate-800 p-3 font-mono text-[11px] leading-5 space-y-0.5">
            <div v-if="logLines.length === 0" class="text-slate-500 text-center py-12">
              暂无日志记录（启动该档模拟盘后将实时写入独立日志文件）。
            </div>
            <div
              v-for="(line, idx) in logLines"
              :key="idx"
              class="break-all"
              :class="
                line.includes(' - ERROR - ') || line.includes('Traceback')
                  ? 'text-rose-400'
                  : line.includes(' - WARNING - ')
                    ? 'text-amber-300'
                    : line.includes('pyramid') || line.includes('Order') || line.includes('Exit')
                      ? 'text-emerald-300'
                      : 'text-slate-300'
              "
            >
              {{ line }}
            </div>
          </div>
        </div>
      </div>
    </template>

    <!-- 发起短线在线回测 / 重新回测弹窗 -->
    <el-dialog v-model="runDialogOpen" title="短线波段（RustShortSwing）原生 Freqtrade 在线回测 / 重新测试" width="580px">
      <div class="mb-3 rounded-lg bg-slate-900/70 border border-slate-800 p-2.5 space-y-2">
        <div class="text-[11px] text-slate-400">快捷窗口与费率预设（点击一键填充）</div>
        <div class="flex flex-wrap gap-1.5">
          <el-button size="small" @click="applyWindowPreset('20250101', '20261207', 0.00075, '样本外复核')">
            2025–2026 样本外 (0.075%)
          </el-button>
          <el-button size="small" @click="applyWindowPreset('20210101', '20261207', 0.00075, '6年全段重测')">
            2021–2026 全段 (0.075%)
          </el-button>
          <el-button size="small" @click="applyWindowPreset('20210101', '20261207', 0.001, '压力费率重测')">
            2021–2026 压力 (0.100%)
          </el-button>
          <el-button size="small" @click="applyWindowPreset('20210101', '20250101', 0.00075, '开发期复核')">
            2021–2024 开发期
          </el-button>
          <el-button size="small" @click="applyWindowPreset('20260101', '20261207', 0.00075, '2026快速验证')">
            2026 年初至今 (最快)
          </el-button>
        </div>
      </div>

      <el-form :model="runForm" label-position="top" size="small" class="grid grid-cols-2 gap-x-3">
        <el-form-item label="任务名称" class="col-span-2">
          <el-input v-model="runForm.name" placeholder="例如：V3 5x 2025-2026 样本外复核" />
        </el-form-item>
        <el-form-item label="基准模板">
          <el-select v-model="runForm.base_preset" style="width: 100%" :loading="loadingRunPreset" @change="applyRunPresetTemplate">
            <el-option v-if="!presetList.some((p) => p.id === runForm.base_preset)" :label="`历史模板 · ${runForm.base_preset}`" :value="runForm.base_preset" />
            <el-option v-for="p in presetList" :key="p.id" :label="p.name" :value="p.id" />
          </el-select>
        </el-form-item>
        <el-form-item label="主周期">
          <el-select v-model="runForm.timeframe" style="width: 100%">
            <el-option label="30m" value="30m" />
            <el-option label="15m" value="15m" />
            <el-option label="5m" value="5m" />
          </el-select>
        </el-form-item>
        <el-form-item label="开始日期 (YYYYMMDD)">
          <el-input v-model="runForm.start_date" placeholder="20250101" />
        </el-form-item>
        <el-form-item label="结束日期 (YYYYMMDD)">
          <el-input v-model="runForm.end_date" placeholder="20261207" />
        </el-form-item>
        <el-form-item label="逐仓杠杆 (x)">
          <el-input-number v-model="runForm.research_leverage" :min="1" :max="10" style="width: 100%" />
        </el-form-item>
        <el-form-item label="单笔风险比例">
          <el-input-number v-model="runForm.risk_fraction" :min="0.005" :max="0.05" :step="0.005" style="width: 100%" />
        </el-form-item>
        <el-form-item label="ATR 波动扩张阈值 (0=关)">
          <el-input-number v-model="runForm.min_vol_ratio" :min="0" :max="2" :step="0.05" style="width: 100%" />
        </el-form-item>
        <el-form-item label="单边手续费率">
          <el-input-number v-model="runForm.fee" :min="0.0001" :max="0.005" :step="0.00025" :precision="5" style="width: 100%" />
        </el-form-item>
        <el-form-item label="浮盈加仓次数 (0=关)">
          <el-input-number v-model="runForm.pyramid_max_adds" :min="0" :max="2" style="width: 100%" @change="syncRunPyramidArm" />
        </el-form-item>
        <el-form-item label="加仓触发 (ATR)">
          <el-input-number v-model="runForm.pyramid_arm_atr" :min="0" :max="30" :step="0.5" :disabled="runForm.pyramid_max_adds === 0" style="width: 100%" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="runDialogOpen = false">取消</el-button>
        <el-button type="primary" :loading="submittingRun" :disabled="loadingRunPreset || runPresetLoadFailed" @click="submitCustomRun">立即执行回测</el-button>
      </template>
    </el-dialog>

    <!-- 官方审计方案 6 年完整明细抽屉 -->
    <el-drawer v-model="auditDetailOpen" :title="`${auditDetailRow?.name || ''} · 完整原生审计明细`" size="600px">
      <div v-if="auditDetailRow" class="space-y-4 text-xs">
        <div class="flex flex-wrap items-center justify-between gap-2 rounded-lg bg-slate-900/80 border border-slate-800 p-3">
          <div>
            <div class="text-slate-300 font-medium">数据文件来源</div>
            <div class="num-mono text-[11px] text-slate-400 mt-0.5">{{ auditDetailRow.report_file || 'user_data/backtest_reports/short-swing-backtest/' }}</div>
          </div>
          <el-button
            v-if="canRunBacktest"
            type="primary"
            size="small"
            :disabled="Boolean(backtests?.active_run_id)"
            @click="openRetestForAudit(auditDetailRow)"
          >
            重新回测该方案
          </el-button>
        </div>

        <!-- 4 个审计窗口对比卡片 -->
        <div class="grid grid-cols-2 gap-2.5">
          <div
            v-for="win in auditDetailWindows"
            :key="win.label"
            class="rounded-lg bg-slate-900/70 border border-slate-800 p-3 space-y-1"
          >
            <div class="text-slate-400">{{ win.label }}</div>
            <div class="num-mono text-base font-bold text-emerald-400">
              {{ formatSigned(win.data.net_return_pct, 2, '%') }}
            </div>
            <div class="num-mono text-[11px] text-slate-300">
              期末 {{ formatNumber(win.data.final_balance_usdt, 2) }} U · {{ win.data.trades }} 笔
            </div>
            <div class="num-mono text-[10px] text-slate-400">
              DD {{ win.data.relative_drawdown_pct.toFixed(1) }}%({{ win.data.closed_drawdown_pct.toFixed(1) }}%) · Cal {{ win.data.calmar_ratio.toFixed(2) }} · PF {{ (win.data.profit_factor ?? 0).toFixed(2) }}
            </div>
          </div>
        </div>

        <!-- 6 年逐年复利净值表 -->
        <div v-if="auditDetailRow.full_2021_2026?.yearly_closed_pnl?.length">
          <div class="text-slate-200 font-semibold mb-2">2021–2026 逐年复利净值明细（0.075% 基准）</div>
          <el-table :data="auditDetailRow.full_2021_2026.yearly_closed_pnl" size="small" style="width: 100%">
            <el-table-column prop="year" label="年份" width="65" />
            <el-table-column prop="trades" label="笔数" width="60" align="center" />
            <el-table-column label="年初净值" align="right">
              <template #default="{ row }"><span class="num-mono">{{ formatNumber(row.start_equity_usdt, 0) }}</span></template>
            </el-table-column>
            <el-table-column label="当年收益" align="right">
              <template #default="{ row }">
                <span class="num-mono font-semibold" :class="row.return_pct >= 0 ? 'text-emerald-400' : 'text-rose-400'">
                  {{ formatSigned(row.return_pct, 1, '%') }}
                </span>
              </template>
            </el-table-column>
            <el-table-column label="年末净值 (U)" align="right">
              <template #default="{ row }"><span class="num-mono text-slate-100">{{ formatNumber(row.end_equity_usdt, 0) }}</span></template>
            </el-table-column>
          </el-table>
        </div>

        <!-- 全段分币种、手续费与出场原因 -->
        <div v-if="auditDetailRow.full_2021_2026" class="space-y-3">
          <div class="grid grid-cols-3 gap-2">
            <div
              v-for="pp in auditDetailRow.full_2021_2026.per_pair"
              :key="pp.pair"
              class="rounded-lg bg-slate-900/70 border border-slate-800 p-2.5"
            >
              <div class="text-slate-400">{{ pp.pair.split('/')[0] }}</div>
              <div class="num-mono font-bold mt-0.5" :class="pp.net_usdt >= 0 ? 'text-emerald-400' : 'text-rose-400'">
                {{ formatSigned(pp.net_usdt, 0) }} U
              </div>
              <div class="num-mono text-[10px] text-slate-400">{{ pp.trades }} 笔 · 胜率 {{ pp.win_rate_pct.toFixed(1) }}%</div>
            </div>
          </div>

          <div class="rounded-lg bg-slate-900/70 border border-slate-800 p-3 grid grid-cols-2 gap-2 num-mono">
            <div>V3 金字塔加仓笔数：<span class="text-emerald-300">{{ auditDetailRow.full_2021_2026.pyramid_trades ?? 0 }}</span></div>
            <div>胜 / 负笔数：<span class="text-slate-200">{{ auditDetailRow.full_2021_2026.wins }} / {{ auditDetailRow.full_2021_2026.losses }} ({{ auditDetailRow.full_2021_2026.win_rate_pct.toFixed(1) }}%)</span></div>
            <div>累计手续费：<span class="text-amber-300">{{ formatNumber(auditDetailRow.full_2021_2026.trading_fees_usdt, 0) }} U</span></div>
            <div>累计资金费：<span class="text-sky-300">{{ formatSigned(auditDetailRow.full_2021_2026.funding_fees_usdt, 0) }} U</span></div>
          </div>

          <div v-if="auditDetailRow.full_2021_2026.exit_reasons">
            <div class="text-slate-200 font-semibold mb-1.5">平仓出场原因分布</div>
            <div class="flex flex-wrap gap-1.5">
              <el-tag
                v-for="(cnt, reason) in auditDetailRow.full_2021_2026.exit_reasons"
                :key="reason"
                size="small"
                type="info"
                effect="plain"
              >
                {{ reason }}: {{ cnt }}
              </el-tag>
            </div>
          </div>
        </div>
      </div>
    </el-drawer>

    <!-- Gate 2021-2026 Feather 历史行情文件明细弹窗 -->
    <el-dialog v-model="featherDialogOpen" title="Gate 2021–2026 本地历史行情与资金费文件明细" width="680px">
      <div v-if="overview?.storage?.market_data" class="space-y-3">
        <div class="text-xs text-slate-400 num-mono">
          目录：{{ overview.storage.market_data.rel_dir }} · 共 {{ overview.storage.market_data.file_count }} 个文件 · 合计 {{ overview.storage.market_data.total_size_mb }} MB
        </div>
        <el-table :data="overview.storage.market_data.files" size="small" max-height="420" style="width: 100%">
          <el-table-column prop="symbol" label="币种" width="75" />
          <el-table-column prop="timeframe" label="周期" width="65" />
          <el-table-column prop="kind" label="数据类型" width="110" />
          <el-table-column prop="name" label="文件名" min-width="220" />
          <el-table-column label="大小" width="85" align="right">
            <template #default="{ row }"><span class="num-mono">{{ row.size_mb }} MB</span></template>
          </el-table-column>
        </el-table>
      </div>
    </el-dialog>
  </div>
</template>

<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import * as echarts from 'echarts/core'
import { BarChart } from 'echarts/charts'
import { GridComponent, LegendComponent, TooltipComponent } from 'echarts/components'
import { CanvasRenderer } from 'echarts/renderers'
import { ColorType, createChart, LineStyle, type IChartApi, type ISeriesApi } from 'lightweight-charts'
import { ElMessage } from 'element-plus'
import {
  api,
  formatNumber,
  formatSigned,
  type ShortSwingAuditedEntry,
  type ShortSwingBacktestRunPayload,
  type ShortSwingBacktestsPayload,
  type ShortSwingChartPayload,
  type ShortSwingCustomRun,
  type ShortSwingOverviewPayload,
  type ShortSwingParamsPayload,
} from '../api/client'
import { useDashboardStore } from '../stores/dashboard'
import OrderBookPanel from '../components/OrderBookPanel.vue'

echarts.use([BarChart, GridComponent, LegendComponent, TooltipComponent, CanvasRenderer])

const store = useDashboardStore()

const activePreset = ref('v3_5x')
const activeSubTab = ref<'overview' | 'charts' | 'backtest' | 'control'>('overview')

const subTabs: { key: 'overview' | 'charts' | 'backtest' | 'control'; label: string }[] = [
  { key: 'overview', label: '实时总览与持仓' },
  { key: 'charts', label: '多周期 K 线与双层超级趋势' },
  { key: 'backtest', label: '2021–2026 审计与在线回测' },
  { key: 'control', label: '引擎启停、配置与日志' },
]

const canControlService = computed(() => store.hasPermission('short_swing:control'))
const canEditConfig = computed(() => store.hasPermission('short_swing:config'))
const canRunBacktest = computed(() => store.hasPermission('short_swing:backtest'))
const canDeleteBacktest = computed(() => store.hasPermission('short_swing:backtest'))

const overview = ref<ShortSwingOverviewPayload | null>(null)
const loadingOverview = ref(false)
const presetList = computed(() => overview.value?.presets || [])
const v4SlowMultipliers = computed(() => {
  const slow = overview.value?.config.short_swing.slow_mult ?? 0
  return [slow * 0.75, slow, slow * 1.25].map((value) => Number(value.toFixed(2))).join(' / ')
})
const auditedFull = computed(() => overview.value?.audited?.full_2021_2026 ?? null)
const auditedOos = computed(() => overview.value?.audited?.holdout_2025_2026 ?? null)
const featherDialogOpen = ref(false)
const controllingPresetId = ref<string | null>(null)

// Chart state
const chartSymbol = ref('BTC')
const chartTimeframe = ref('30m')
const chartData = ref<ShortSwingChartPayload | null>(null)
const loadingChart = ref(false)
const klineEl = ref<HTMLElement | null>(null)
let klineChart: IChartApi | null = null
let klineCandleSeries: ISeriesApi<'Candlestick'> | null = null
let liveCandleBar: { time: number; open: number; high: number; low: number; close: number } | null = null
let barRefreshTimer: number | null = null
let klineResize: ResizeObserver | null = null

const chartLivePrice = computed(() => {
  if (activeSubTab.value !== 'charts') return 0
  const pair = chartData.value?.pair
  if (pair && store.overview) {
    const snap = store.overview.market.pairs.find((p) => p.pair === pair)
    if (snap) return snap.live
  }
  return chartData.value?.latest.live ?? 0
})

// Backtest state
const backtests = ref<ShortSwingBacktestsPayload | null>(null)
const loadingBacktests = ref(false)
const selectedAuditId = ref('v3_5x')
const selectedCustomRun = ref<ShortSwingCustomRun | null>(null)
const auditDetailOpen = ref(false)
const auditDetailRow = ref<ShortSwingAuditedEntry | null>(null)
const yearlyChartEl = ref<HTMLElement | null>(null)
const pairChartEl = ref<HTMLElement | null>(null)
let yearlyChart: echarts.ECharts | null = null
let pairChart: echarts.ECharts | null = null
let btChartResize: ResizeObserver | null = null
let btPollTimer: number | null = null

const selectedAudit = computed<ShortSwingAuditedEntry | null>(() => {
  const list = backtests.value?.audited || []
  return list.find((a) => a.id === selectedAuditId.value) ?? null
})

const activeChartReport = computed(() => {
  if (selectedCustomRun.value?.summary) return selectedCustomRun.value.summary
  return selectedAudit.value?.full_2021_2026 ?? null
})

const activeBacktestWindow = computed(() => {
  const report = activeChartReport.value
  const window = report?.window_utc_exact ?? report?.window_utc
  return window ? `${window.map((date) => date.replace('T', ' ').slice(0, 16)).join(' 至 ')} UTC` : ''
})

const ex21Reports = computed(() => {
  const reports = overview.value?.audited
  return reports ? [reports.ex21_2022_2026, reports.ex21_2022_2026_stress].filter(Boolean) : []
})

const auditDetailWindows = computed(() => {
  const row = auditDetailRow.value
  if (!row) return []
  const items: { label: string; data: NonNullable<ShortSwingAuditedEntry['full_2021_2026']> }[] = []
  if (row.development_2021_2024) items.push({ label: '2021–2024 开发期 (0.075%)', data: row.development_2021_2024 })
  if (row.holdout_2025_2026) items.push({ label: '2025–2026 样本外 (0.075%)', data: row.holdout_2025_2026 })
  if (row.full_2021_2026) items.push({ label: '2021–2026 全段 (0.075%)', data: row.full_2021_2026 })
  if (row.full_2021_2026_stress) items.push({ label: '2021–2026 压力费率 (0.100%)', data: row.full_2021_2026_stress })
  return items
})

// Control / config / logs state
const controllingService = ref(false)
const savingParams = ref(false)
const logLevel = ref('ALL')
const hideHeartbeat = ref(true)
const logKeyword = ref('')
const logLines = ref<string[]>([])
const loadingLogs = ref(false)

const paramForm = reactive<ShortSwingParamsPayload>({
  timeframe: '30m',
  atr_period: 20,
  fast_mult: 4.0,
  slow_mult: 8.0,
  ema_fast_period: 48,
  ema_slow_period: 192,
  atr_long_period: 80,
  min_vol_ratio: 0.8,
  stop_atr_multiplier: 4.6,
  min_stop_atr_multiplier: 0.8,
  use_band_stop: true,
  cooldown_candles: 2,
  portfolio_cap: 3,
  risk_fraction: 0.025,
  max_notional_fraction: 2.0,
  max_total_notional_fraction: 4.8,
  research_leverage: 5.0,
  compound_wallet: true,
  pyramid_arm_atr: 4.0,
  pyramid_max_adds: 1,
  pyramid_size_mult: 1.0,
  pyramid_max_pair_notional_mult: 1.5,
  pyramid_lock_be_offset: 0.002,
  max_stop_liq_ratio: 0.6,
})

const runDialogOpen = ref(false)
const submittingRun = ref(false)
const loadingRunPreset = ref(false)
const runPresetLoadFailed = ref(false)
const runForm = reactive<ShortSwingBacktestRunPayload>({
  name: 'V3 5x 样本外复核',
  base_preset: 'v3_5x',
  timeframe: '30m',
  start_date: '20250101',
  end_date: '20261207',
  fee: 0.00075,
  starting_balance: 1000,
  risk_fraction: 0.025,
  research_leverage: 5.0,
  min_vol_ratio: 0.8,
  pyramid_arm_atr: 4.0,
  pyramid_max_adds: 1,
  pyramid_size_mult: 1.0,
  pyramid_lock_be_offset: 0.002,
  notes: '',
})

function syncParamForm() {
  const cfg = overview.value?.config
  if (!cfg) return
  paramForm.timeframe = cfg.timeframe
  Object.assign(paramForm, cfg.short_swing)
}

async function loadOverview() {
  loadingOverview.value = true
  try {
    overview.value = await api.shortSwingOverview(activePreset.value)
    chartTimeframe.value = overview.value.config.timeframe
    syncParamForm()
  } catch (err: any) {
    ElMessage.error(err?.message || '加载短线波段总览失败')
  } finally {
    loadingOverview.value = false
  }
}

async function selectPreset(presetId: string) {
  if (activePreset.value === presetId) return
  activePreset.value = presetId
  selectedCustomRun.value = null
  if (presetList.value.some((preset) => preset.id === presetId)) {
    selectedAuditId.value = presetId
  }
  await loadOverview()
  if (activeSubTab.value === 'charts') await loadChart()
  if (activeSubTab.value === 'control') await loadLogs()
  if (activeSubTab.value === 'backtest') {
    await nextTick()
    renderBacktestCharts()
  }
}

async function switchSubTab(tab: 'overview' | 'charts' | 'backtest' | 'control') {
  activeSubTab.value = tab
  await nextTick()
  if (tab === 'charts') {
    await loadChart()
  } else if (tab === 'backtest') {
    await loadBacktests()
  } else if (tab === 'control') {
    syncParamForm()
    await loadLogs()
  }
}

async function refreshActiveTab() {
  await loadOverview()
  if (activeSubTab.value === 'charts') await loadChart()
  if (activeSubTab.value === 'backtest') await loadBacktests()
  if (activeSubTab.value === 'control') await loadLogs()
}

function inspectSymbolChart(sym: string) {
  chartSymbol.value = sym
  switchSubTab('charts')
}

function selectChartSymbol(sym: string) {
  if (chartSymbol.value === sym) return
  chartSymbol.value = sym
  loadChart()
}

function selectChartTimeframe(tf: string) {
  if (chartTimeframe.value === tf) return
  chartTimeframe.value = tf
  loadChart()
}

// --- K线渲染与毫秒级实时跳动 ---
function getTimeframeSeconds(tf: string): number {
  if (tf === '5m') return 300
  if (tf === '15m') return 900
  return 1800
}

function applyLiveTickToKline(price: number) {
  if (activeSubTab.value !== 'charts' || !klineCandleSeries || !liveCandleBar || !price || Number.isNaN(price)) return
  const tfSec = getTimeframeSeconds(chartData.value?.timeframe || chartTimeframe.value)
  const nowBucket = Math.floor(Date.now() / 1000 / tfSec) * tfSec
  if (nowBucket > liveCandleBar.time) {
    liveCandleBar = {
      time: nowBucket,
      open: price,
      high: price,
      low: price,
      close: price,
    }
    klineCandleSeries.update(liveCandleBar as any)
    // 跨过新 K 线收盘边界后静默拉取最新双层超级趋势/EMA/ATR 指标
    if (barRefreshTimer) window.clearTimeout(barRefreshTimer)
    barRefreshTimer = window.setTimeout(() => {
      if (activeSubTab.value === 'charts') loadChart()
    }, 2500)
    return
  }
  liveCandleBar = {
    ...liveCandleBar,
    close: price,
    high: Math.max(liveCandleBar.high, price),
    low: Math.min(liveCandleBar.low, price),
  }
  klineCandleSeries.update(liveCandleBar as any)
}

watch(chartLivePrice, (price) => {
  applyLiveTickToKline(price)
})

async function loadChart() {
  loadingChart.value = true
  try {
    chartData.value = await api.shortSwingChart(chartSymbol.value, activePreset.value, chartTimeframe.value, 260)
    await nextTick()
    renderKline(chartData.value)
  } catch (err: any) {
    ElMessage.error(err?.message || '加载 K 线失败')
  } finally {
    loadingChart.value = false
  }
}

function renderKline(data: ShortSwingChartPayload) {
  if (!klineEl.value) return
  if (klineResize) {
    klineResize.disconnect()
    klineResize = null
  }
  if (klineChart) {
    klineChart.remove()
    klineChart = null
  }
  klineCandleSeries = null
  liveCandleBar = null
  const chart = createChart(klineEl.value, {
    width: klineEl.value.clientWidth,
    height: 500,
    layout: {
      background: { type: ColorType.Solid, color: '#0b101b' },
      textColor: '#94a3b8',
    },
    grid: {
      vertLines: { color: 'rgba(30, 41, 59, 0.45)' },
      horzLines: { color: 'rgba(30, 41, 59, 0.45)' },
    },
    timeScale: { timeVisible: true, secondsVisible: false, rightOffset: 6, borderColor: '#1e293b' },
    rightPriceScale: { borderColor: '#1e293b' },
  })
  const candleSeries = chart.addCandlestickSeries({
    upColor: '#10b981',
    downColor: '#f43f5e',
    borderUpColor: '#10b981',
    borderDownColor: '#f43f5e',
    wickUpColor: '#10b981',
    wickDownColor: '#f43f5e',
    priceFormat: { type: 'price', precision: 2, minMove: 0.01 },
  })
  candleSeries.setData(data.candles as any)
  klineCandleSeries = candleSeries
  if (data.candles.length > 0) {
    const last = data.candles[data.candles.length - 1]
    liveCandleBar = {
      time: last.time,
      open: last.open,
      high: last.high,
      low: last.low,
      close: last.close,
    }
    if (chartLivePrice.value > 0) {
      applyLiveTickToKline(chartLivePrice.value)
    }
  }
  if (data.markers.length > 0) {
    candleSeries.setMarkers(data.markers as any)
  }

  // 快速超级趋势轨（按方向动态着色）
  if (data.fast_st.length > 0) {
    const fastSeries = chart.addLineSeries({ lineWidth: 2, priceLineVisible: false, lastValueVisible: false })
    fastSeries.setData(
      data.fast_st.map((pt) => ({
        time: pt.time as any,
        value: pt.value,
        color: pt.dir >= 0 ? '#10b981' : '#f43f5e',
      })),
    )
  }
  // 慢速主潮退出轨
  if (data.slow_st.length > 0) {
    const slowSeries = chart.addLineSeries({
      color: '#f59e0b',
      lineWidth: 2,
      lineStyle: LineStyle.Dashed,
      priceLineVisible: false,
      lastValueVisible: false,
    })
    slowSeries.setData(data.slow_st.map((pt) => ({ time: pt.time as any, value: pt.value })))
  }
  // EMA 过滤轨
  if (data.ema_fast.length > 0) {
    const ef = chart.addLineSeries({ color: '#38bdf8', lineWidth: 1, priceLineVisible: false, lastValueVisible: false })
    ef.setData(data.ema_fast as any)
  }
  if (data.ema_slow.length > 0) {
    const es = chart.addLineSeries({ color: '#818cf8', lineWidth: 1, priceLineVisible: false, lastValueVisible: false })
    es.setData(data.ema_slow as any)
  }

  // 持仓参考线（均价 / 止损 / V3 加仓触发线）
  if (data.position) {
    candleSeries.createPriceLine({
      price: data.position.open_rate,
      color: '#10b981',
      lineWidth: 2,
      lineStyle: LineStyle.Solid,
      axisLabelVisible: true,
      title: `${data.position.side} 均价`,
    })
    if (data.position.stop_loss) {
      candleSeries.createPriceLine({
        price: data.position.stop_loss,
        color: data.position.be_locked ? '#f59e0b' : '#f43f5e',
        lineWidth: 2,
        lineStyle: LineStyle.Dashed,
        axisLabelVisible: true,
        title: data.position.be_locked ? 'V3 保本锁' : '硬止损',
      })
    }
    if (data.position.pyr_trigger_price) {
      candleSeries.createPriceLine({
        price: data.position.pyr_trigger_price,
        color: '#38bdf8',
        lineWidth: 1,
        lineStyle: LineStyle.Dotted,
        axisLabelVisible: true,
        title: 'V3 加仓线',
      })
    }
  }

  chart.timeScale().fitContent()
  klineChart = chart
  klineResize = new ResizeObserver(() => {
    if (klineEl.value && klineChart) {
      klineChart.applyOptions({ width: klineEl.value.clientWidth })
    }
  })
  klineResize.observe(klineEl.value)
}

// --- 回测图表与在线执行 ---
async function loadBacktests() {
  loadingBacktests.value = true
  try {
    backtests.value = await api.shortSwingBacktests()
    await nextTick()
    renderBacktestCharts()
    setupBtPolling()
  } catch (err: any) {
    ElMessage.error(err?.message || '加载回测审计数据失败')
  } finally {
    loadingBacktests.value = false
  }
}

function setupBtPolling() {
  if (btPollTimer) {
    window.clearInterval(btPollTimer)
    btPollTimer = null
  }
  if (backtests.value?.active_run_id) {
    btPollTimer = window.setInterval(async () => {
      try {
        backtests.value = await api.shortSwingBacktests()
        if (!backtests.value.active_run_id && btPollTimer) {
          window.clearInterval(btPollTimer)
          btPollTimer = null
          ElMessage.success('短线波段在线回测已执行完成')
        }
      } catch {
        // ignore transient errors
      }
    }, 3000)
  }
}

function disposeBacktestCharts() {
  if (btChartResize) {
    btChartResize.disconnect()
    btChartResize = null
  }
  if (yearlyChart) {
    yearlyChart.dispose()
    yearlyChart = null
  }
  if (pairChart) {
    pairChart.dispose()
    pairChart = null
  }
}

function onSelectAuditRow(row: ShortSwingAuditedEntry) {
  selectedCustomRun.value = null
  selectedAuditId.value = row.id
  nextTick(renderBacktestCharts)
}

function openAuditDetail(row: ShortSwingAuditedEntry) {
  auditDetailRow.value = row
  auditDetailOpen.value = true
}

function selectCustomRunChart(row: ShortSwingCustomRun) {
  selectedCustomRun.value = row
  nextTick(renderBacktestCharts)
}

function clearCustomChart() {
  selectedCustomRun.value = null
  nextTick(renderBacktestCharts)
}

function renderBacktestCharts(retryCount = 0) {
  if (activeSubTab.value !== 'backtest') return
  const yEl = yearlyChartEl.value
  const pEl = pairChartEl.value
  if (!yEl || !pEl) return
  if ((yEl.clientWidth === 0 || pEl.clientWidth === 0) && retryCount < 6) {
    window.requestAnimationFrame(() => renderBacktestCharts(retryCount + 1))
    return
  }

  disposeBacktestCharts()

  const list = backtests.value?.audited || []
  const customReport = selectedCustomRun.value?.summary ?? null
  const primary = selectedAudit.value
  const benchmarks = primary ? list.filter((row) => ['v3_5x', 'v3_6x'].includes(row.id) && row.id !== primary.id) : []

  const years = customReport
    ? (customReport.yearly_closed_pnl || []).map((y) => y.year)
    : [2021, 2022, 2023, 2024, 2025, 2026]

  const getYr = (report: { yearly_closed_pnl?: { year: number; return_pct: number }[] } | null | undefined) => {
    const map = new Map((report?.yearly_closed_pnl || []).map((y) => [y.year, y.return_pct]))
    return years.map((y) => Number((map.get(y) ?? 0).toFixed(1)))
  }

  yearlyChart = echarts.init(yEl)
  const series: any[] = []
  if (customReport && selectedCustomRun.value) {
    series.push({
      name: `${selectedCustomRun.value.name} (重测)`,
      type: 'bar',
      barMaxWidth: 36,
      data: getYr(customReport),
      itemStyle: { color: '#10b981', borderRadius: [4, 4, 0, 0] },
      label: { show: true, position: 'top', color: '#a7f3d0', fontSize: 10, formatter: (p: any) => `${Number(p.value) >= 0 ? '+' : ''}${p.value}%` },
    })
  } else {
    if (primary) {
      series.push({
        name: primary.name,
        type: 'bar',
        barMaxWidth: 26,
        data: getYr(primary.full_2021_2026),
        itemStyle: { color: '#10b981', borderRadius: [4, 4, 0, 0] },
        label: { show: true, position: 'top', color: '#a7f3d0', fontSize: 10, formatter: (p: any) => `${Math.round(Number(p.value))}%` },
      })
    }
    for (const benchmark of benchmarks) {
      series.push({
        name: benchmark.name,
        type: 'bar',
        barMaxWidth: 26,
        data: getYr(benchmark.full_2021_2026),
        itemStyle: { color: benchmark.id === 'v3_5x' ? '#38bdf8' : '#f59e0b', borderRadius: [4, 4, 0, 0] },
      })
    }
  }
  yearlyChart.setOption(
    {
      backgroundColor: 'transparent',
      tooltip: { trigger: 'axis', valueFormatter: (v: any) => `${Number(v).toFixed(1)}%` },
      legend: { top: 0, textStyle: { color: '#94a3b8', fontSize: 11 } },
      grid: { left: 54, right: 16, top: 40, bottom: 26 },
      xAxis: {
        type: 'category',
        data: years.map(String),
        axisLabel: { color: '#94a3b8' },
        axisLine: { lineStyle: { color: '#334155' } },
      },
      yAxis: {
        type: 'value',
        axisLabel: { color: '#94a3b8', formatter: '{value}%' },
        splitLine: { lineStyle: { color: 'rgba(51,65,85,0.4)' } },
      },
      series,
    },
    true,
  )

  const pairSource = customReport ?? primary?.full_2021_2026 ?? null
  if (pairSource) {
    pairChart = echarts.init(pEl)
    const pairs = pairSource.per_pair || []
    pairChart.setOption(
      {
        backgroundColor: 'transparent',
        tooltip: { trigger: 'axis', valueFormatter: (v: any) => `${formatNumber(Number(v), 0)} USDT` },
        grid: { left: 66, right: 16, top: 26, bottom: 26 },
        xAxis: {
          type: 'category',
          data: pairs.map((p) => p.pair.split('/')[0]),
          axisLabel: { color: '#cbd5e1' },
          axisLine: { lineStyle: { color: '#334155' } },
        },
        yAxis: {
          type: 'value',
          axisLabel: {
            color: '#94a3b8',
            formatter: (val: number) => (Math.abs(val) >= 1000 ? `${(val / 1000).toFixed(0)}k` : String(val)),
          },
          splitLine: { lineStyle: { color: 'rgba(51,65,85,0.4)' } },
        },
        series: [
          {
            type: 'bar',
            barMaxWidth: 38,
            label: {
              show: true,
              position: 'top',
              color: '#cbd5e1',
              fontSize: 10,
              formatter: (p: any) => {
                const v = Number(p.value)
                const s = v >= 0 ? '+' : ''
                return Math.abs(v) >= 1000 ? `${s}${(v / 1000).toFixed(0)}k` : `${s}${v}`
              },
            },
            data: pairs.map((p) => ({
              value: Math.round(p.net_usdt),
              itemStyle: { color: p.net_usdt >= 0 ? '#10b981' : '#f43f5e', borderRadius: [4, 4, 0, 0] },
            })),
          },
        ],
      },
      true,
    )
  }

  btChartResize = new ResizeObserver(() => {
    yearlyChart?.resize()
    pairChart?.resize()
  })
  btChartResize.observe(yEl)
  btChartResize.observe(pEl)
}

function syncRunPyramidArm(val: number | undefined) {
  if (!val || val === 0) {
    runForm.pyramid_arm_atr = 0
  } else if (runForm.pyramid_arm_atr === 0) {
    runForm.pyramid_arm_atr = 4.0
  }
}

function applyWindowPreset(startDate: string, endDate: string, fee: number, suffix: string) {
  runForm.start_date = startDate
  runForm.end_date = endDate
  runForm.fee = fee
  const baseTitle = runForm.name.split(' · ')[0] || runForm.base_preset
  runForm.name = `${baseTitle} · ${suffix}`
}

function openRunDialog() {
  runForm.base_preset = activePreset.value
  void applyRunPresetTemplate()
  runDialogOpen.value = true
}

async function openRetestForAudit(row: ShortSwingAuditedEntry) {
  auditDetailOpen.value = false
  const tpl = row.retest_template
  if (tpl) {
    loadingRunPreset.value = false
    runPresetLoadFailed.value = false
    runForm.base_preset = tpl.base_preset
    runForm.timeframe = tpl.timeframe
    runForm.risk_fraction = tpl.risk_fraction
    runForm.research_leverage = tpl.research_leverage
    runForm.min_vol_ratio = tpl.min_vol_ratio
    runForm.pyramid_max_adds = tpl.pyramid_max_adds
    runForm.pyramid_arm_atr = tpl.pyramid_max_adds > 0 ? tpl.pyramid_arm_atr : 0
    runForm.pyramid_size_mult = tpl.pyramid_size_mult
    runForm.pyramid_lock_be_offset = tpl.pyramid_lock_be_offset
  } else {
    runForm.base_preset = activePreset.value
    await applyRunPresetTemplate()
  }
  runForm.start_date = '20250101'
  runForm.end_date = '20261207'
  runForm.fee = 0.00075
  runForm.starting_balance = 1000
  runForm.name = `${row.name} · 样本外复核`
  runDialogOpen.value = true
}

async function applyRunPresetTemplate() {
  const presetId = runForm.base_preset
  loadingRunPreset.value = true
  runPresetLoadFailed.value = false
  try {
    const current = overview.value?.config
    const cfg = current?.preset_id === presetId ? current : await api.shortSwingConfig(presetId)
    if (runForm.base_preset !== presetId) return
    runForm.timeframe = cfg.timeframe
    runForm.research_leverage = cfg.short_swing.research_leverage
    runForm.risk_fraction = cfg.short_swing.risk_fraction
    runForm.min_vol_ratio = cfg.short_swing.min_vol_ratio
    runForm.pyramid_max_adds = cfg.short_swing.pyramid_max_adds
    runForm.pyramid_arm_atr = cfg.short_swing.pyramid_max_adds > 0 ? cfg.short_swing.pyramid_arm_atr : 0
    runForm.pyramid_size_mult = cfg.short_swing.pyramid_size_mult
    runForm.pyramid_lock_be_offset = cfg.short_swing.pyramid_lock_be_offset
    runForm.name = `${cfg.name} · 在线复核`
  } catch (err: any) {
    if (runForm.base_preset === presetId) {
      runPresetLoadFailed.value = true
      ElMessage.error(err?.message || '加载回测预设失败')
    }
  } finally {
    if (runForm.base_preset === presetId) loadingRunPreset.value = false
  }
}

async function rerunCustomRun(row: ShortSwingCustomRun) {
  submittingRun.value = true
  try {
    const payload: ShortSwingBacktestRunPayload = {
      ...row.params,
      name: `${row.name.replace(/\s*\(重测\)$/, '')} (重测)`,
      pyramid_arm_atr: row.params.pyramid_max_adds > 0 ? row.params.pyramid_arm_atr : 0,
    }
    const created = await api.createShortSwingBacktest(payload)
    ElMessage.success(`已提交重新回测任务 #${created.id}，后台原生 Freqtrade 执行中`)
    await loadBacktests()
  } catch (err: any) {
    ElMessage.error(err?.message || '重新回测提交失败')
  } finally {
    submittingRun.value = false
  }
}

async function submitCustomRun() {
  submittingRun.value = true
  try {
    const payload: ShortSwingBacktestRunPayload = {
      ...runForm,
      pyramid_arm_atr: runForm.pyramid_max_adds > 0 ? runForm.pyramid_arm_atr : 0,
    }
    await api.createShortSwingBacktest(payload)
    ElMessage.success('已提交短线波段原生 Freqtrade 回测任务')
    runDialogOpen.value = false
    await loadBacktests()
  } catch (err: any) {
    ElMessage.error(err?.message || '提交在线回测失败')
  } finally {
    submittingRun.value = false
  }
}

async function handleDeleteCustomRun(runId: string) {
  try {
    await api.deleteShortSwingBacktest(runId)
    if (selectedCustomRun.value?.id === runId) {
      selectedCustomRun.value = null
    }
    ElMessage.success('已删除自定义回测记录')
    await loadBacktests()
  } catch (err: any) {
    ElMessage.error(err?.message || '删除失败')
  }
}

// --- 启停 / 参数保存 / 日志 ---
async function handleControlPreset(presetId: string, action: 'start' | 'stop' | 'restart') {
  controllingPresetId.value = presetId
  try {
    await api.controlShortSwingService(presetId, action)
    ElMessage.success(action === 'start' ? `${presetId} 模拟盘已启动` : action === 'stop' ? `${presetId} 模拟盘已停止` : `${presetId} 模拟盘已安全重启`)
    await loadOverview()
    if (activeSubTab.value === 'control' && activePreset.value === presetId) await loadLogs()
  } catch (err: any) {
    ElMessage.error(err?.message || '进程控制失败')
  } finally {
    controllingPresetId.value = null
  }
}

async function handleControlService(action: 'start' | 'stop' | 'restart') {
  controllingService.value = true
  try {
    await api.controlShortSwingService(activePreset.value, action)
    ElMessage.success(action === 'start' ? '模拟盘已启动' : action === 'stop' ? '模拟盘已停止' : '模拟盘已安全重启')
    await loadOverview()
    if (activeSubTab.value === 'control') await loadLogs()
  } catch (err: any) {
    ElMessage.error(err?.message || '进程控制失败')
  } finally {
    controllingService.value = false
  }
}

async function handleSaveParams() {
  savingParams.value = true
  try {
    const res = await api.updateShortSwingConfig(activePreset.value, { ...paramForm })
    ElMessage.success(res.note)
    await loadOverview()
  } catch (err: any) {
    ElMessage.error(err?.message || '保存配置失败')
  } finally {
    savingParams.value = false
  }
}

async function loadLogs() {
  loadingLogs.value = true
  try {
    const res = await api.shortSwingLogs(activePreset.value, {
      limit: 200,
      hide_heartbeat: hideHeartbeat.value,
      level: logLevel.value,
      keyword: logKeyword.value,
    })
    logLines.value = res.lines
  } catch (err: any) {
    ElMessage.error(err?.message || '加载日志失败')
  } finally {
    loadingLogs.value = false
  }
}

watch(
  () => activeSubTab.value,
  (tab) => {
    if (tab !== 'charts') {
      if (barRefreshTimer) {
        window.clearTimeout(barRefreshTimer)
        barRefreshTimer = null
      }
      klineCandleSeries = null
      liveCandleBar = null
    }
    if (tab !== 'backtest') {
      disposeBacktestCharts()
    } else if (backtests.value) {
      nextTick(() => renderBacktestCharts())
    }
  },
)

onMounted(async () => {
  await loadOverview()
})

onBeforeUnmount(() => {
  if (btPollTimer) window.clearInterval(btPollTimer)
  if (barRefreshTimer) window.clearTimeout(barRefreshTimer)
  if (klineResize) klineResize.disconnect()
  if (klineChart) klineChart.remove()
  klineCandleSeries = null
  liveCandleBar = null
  disposeBacktestCharts()
})
</script>
