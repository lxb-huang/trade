<template>
  <div class="space-y-5">
    <!-- 顶部回测归档库状态栏 + 发起新回测按钮 -->
    <div class="terminal-card p-4 flex flex-wrap items-center justify-between gap-3">
      <div class="flex flex-wrap items-center gap-3">
        <span
          class="px-2.5 py-1 rounded-md text-xs font-semibold num-mono"
          :class="storageBackend === 'postgresql' ? 'bg-sky-500/15 text-sky-300 border border-sky-500/30' : 'bg-slate-800 text-slate-300 border border-slate-700'"
        >
          {{ storageBackend === 'postgresql' ? 'PostgreSQL 16 · backtest_runs' : 'SQLite · backtest_runs' }}
        </span>
        <span class="text-xs text-slate-400">
          已归档 <b class="text-slate-100 num-mono">{{ runsTotal }}</b> 条回测记录
        </span>
        <span
          v-if="runningId"
          class="inline-flex items-center gap-1.5 px-2.5 py-0.5 rounded-full text-xs bg-amber-500/15 text-amber-300 border border-amber-500/30"
        >
          <span class="w-2 h-2 rounded-full bg-amber-400 animate-ping"></span>
          云端回测 #{{ runningId }} 执行中（自动每 3 秒同步）
        </span>
      </div>
      <div class="flex items-center gap-2">
        <el-button size="small" :loading="loadingRuns" @click="loadRuns">刷新记录</el-button>
        <el-button v-if="canRunBacktest" type="primary" size="small" :disabled="Boolean(runningId)" @click="openCreateDialog()">
          + 发起云端新回测
        </el-button>
      </div>
    </div>

    <!-- 当前选中的回测图表（默认展示 P5 2026 基准，可在下方历史库点击切换任意版本） -->
    <div class="grid grid-cols-1 xl:grid-cols-3 gap-4">
      <div class="terminal-card p-5 xl:col-span-2">
        <div class="flex flex-wrap items-center justify-between gap-2 mb-3">
          <div>
            <h2 class="text-base font-semibold text-slate-100">{{ activeChartTitle }}</h2>
            <p class="text-xs text-slate-400">{{ activeChartSubtitle }}</p>
          </div>
          <div class="flex items-center gap-3">
            <span v-if="activeChartReturnPct !== null" class="text-sm font-bold num-mono" :class="activeChartReturnPct >= 0 ? 'text-emerald-400' : 'text-rose-400'">
              净收益 {{ formatSigned(activeChartReturnPct, 2, '%') }}
            </span>
            <el-button v-if="selectedChartRun" link type="info" size="small" @click="resetToBaselineChart">切回默认 P5 基准</el-button>
          </div>
        </div>
        <div ref="monthlyChartEl" class="w-full h-[270px]"></div>
      </div>

      <div class="terminal-card p-5">
        <h2 class="text-base font-semibold text-slate-100 mb-3">分币种净收益贡献（USDT）</h2>
        <div ref="pairChartEl" class="w-full h-[270px]"></div>
      </div>
    </div>

    <!-- PostgreSQL 历史回测归档检索与对比库 -->
    <div class="terminal-card p-5">
      <div class="flex flex-wrap items-center justify-between gap-3 mb-4">
        <div>
          <h2 class="text-base font-semibold text-slate-100">数据库历史回测归档库（按策略 / 参数 / 时间检索与对比）</h2>
          <p class="text-xs text-slate-400 mt-0.5">
            每次云端回测的参数 JSON、核心指标、月度盈亏与交易明细均持久化写入 PostgreSQL `backtest_runs` 表。
          </p>
        </div>
        <div class="flex flex-wrap items-center gap-2">
          <el-input
            v-model="filterKeyword"
            size="small"
            clearable
            placeholder="搜索名称 / 区间 / 备注..."
            style="width: 190px"
            @keyup.enter="loadRuns"
            @clear="loadRuns"
          />
          <el-select v-model="filterStrategy" size="small" clearable placeholder="全部策略" style="width: 180px" @change="loadRuns">
            <el-option label="RustTurtlePortfolioP5" value="RustTurtlePortfolioP5" />
            <el-option label="RustCandleTurtlePortfolio" value="RustCandleTurtlePortfolio" />
          </el-select>
          <el-select v-model="filterStatus" size="small" clearable placeholder="全部状态" style="width: 110px" @change="loadRuns">
            <el-option label="已完成" value="completed" />
            <el-option label="运行中" value="running" />
            <el-option label="失败" value="failed" />
          </el-select>
          <el-button size="small" @click="loadRuns">查询</el-button>
        </div>
      </div>

      <el-table :data="runs" v-loading="loadingRuns" style="width: 100%" size="small">
        <el-table-column prop="id" label="#ID" width="58" align="center" />
        <el-table-column label="回测名称 / 策略" min-width="220">
          <template #default="{ row }">
            <div class="flex items-center gap-1.5">
              <span class="font-medium" :class="selectedChartRun?.id === row.id ? 'text-emerald-400' : 'text-slate-100'">
                {{ row.name }}
              </span>
              <span
                v-if="row.source === 'seed_baseline'"
                class="px-1.5 py-0.5 rounded text-[10px] bg-slate-800 text-slate-400"
              >基准</span>
            </div>
            <div class="text-[11px] text-slate-500 num-mono">{{ row.strategy }} · {{ row.timerange }}</div>
          </template>
        </el-table-column>

        <el-table-column label="核心参数" min-width="175">
          <template #default="{ row }">
            <div class="text-[11px] text-slate-300 num-mono">
              E{{ row.params.channel_entry_period ?? '--' }}/X{{ row.params.channel_exit_period ?? '--' }}
              · {{ row.params.research_leverage ?? 5 }}x
              · 风险{{ row.params.risk_fraction ? `${(row.params.risk_fraction * 100).toFixed(1)}%` : '固定' }}
            </div>
            <div class="text-[11px] text-slate-500 num-mono">
              {{ row.params.compound_wallet ? '复利' : '不复利' }}
              · 费率{{ row.params.fee ? `${(row.params.fee * 100).toFixed(3)}%` : '0.075%' }}
            </div>
          </template>
        </el-table-column>

        <el-table-column label="状态" width="84" align="center">
          <template #default="{ row }">
            <el-tag v-if="row.status === 'completed'" type="success" size="small" effect="dark">完成</el-tag>
            <el-tag v-else-if="row.status === 'running'" type="warning" size="small" effect="dark">运行中</el-tag>
            <el-tag v-else type="danger" size="small" effect="dark">失败</el-tag>
          </template>
        </el-table-column>

        <el-table-column label="净收益率" width="100" align="right">
          <template #default="{ row }">
            <span
              class="num-mono font-bold"
              :class="(row.net_return_pct ?? 0) >= 0 ? 'text-emerald-400' : 'text-rose-400'"
            >{{ formatSigned(row.net_return_pct, 2, '%') }}</span>
          </template>
        </el-table-column>

        <el-table-column label="最大回撤" width="88" align="right">
          <template #default="{ row }">
            <span class="num-mono text-rose-300">{{ row.max_dd_pct != null ? `${formatNumber(row.max_dd_pct)}%` : '--' }}</span>
          </template>
        </el-table-column>

        <el-table-column label="收益/回撤" width="84" align="right">
          <template #default="{ row }">
            <span class="num-mono text-amber-300">{{ formatNumber(row.return_dd_ratio) }}</span>
          </template>
        </el-table-column>

        <el-table-column label="利润因子" width="80" align="right">
          <template #default="{ row }"><span class="num-mono">{{ formatNumber(row.profit_factor) }}</span></template>
        </el-table-column>

        <el-table-column prop="trades_count" label="笔数" width="60" align="center" />

        <el-table-column label="创建时间" width="138">
          <template #default="{ row }">
            <div class="text-[11px] text-slate-300 num-mono">{{ (row.created_at || '').slice(5, 16) }}</div>
            <div class="text-[10px] text-slate-500 num-mono">
              {{ row.duration_sec ? `${row.duration_sec}s` : row.created_by }}
            </div>
          </template>
        </el-table-column>

        <el-table-column label="操作" width="165" align="center" fixed="right">
          <template #default="{ row }">
            <div class="flex items-center justify-center gap-1">
              <el-button link type="primary" size="small" @click="inspectRun(row, false)">详情</el-button>
              <el-button v-if="row.has_charts" link type="success" size="small" @click="inspectRun(row, true)">切图</el-button>
              <el-button v-if="canRunBacktest" link type="warning" size="small" :disabled="Boolean(runningId)" @click="cloneRunParams(row)">复用</el-button>
              <el-button
                v-if="canDeleteBacktest && row.source !== 'seed_baseline' && row.status !== 'running'"
                link
                type="danger"
                size="small"
                @click="handleDeleteRun(row)"
              >删除</el-button>
            </div>
          </template>
        </el-table-column>
      </el-table>
    </div>

    <!-- 7 方案完整对照表 -->
    <div class="terminal-card p-5">
      <h2 class="text-base font-semibold text-slate-100 mb-3">原生 Freqtrade 7 方案收益率与回撤对照（2026 Gate 三币基准）</h2>
      <el-table :data="comparison" style="width: 100%" size="small">
        <el-table-column prop="label" label="策略方案" min-width="250">
          <template #default="{ row }">
            <span :class="row.is_active ? 'text-emerald-400 font-semibold' : 'text-slate-200'">{{ row.label }}</span>
          </template>
        </el-table-column>
        <el-table-column label="开发期(7m)" width="105" align="right">
          <template #default="{ row }"><span class="num-mono">{{ formatSigned(row.dev_ret_pct, 2, '%') }}</span></template>
        </el-table-column>
        <el-table-column label="样本外(4m)" width="105" align="right">
          <template #default="{ row }"><span class="num-mono">{{ formatSigned(row.holdout_ret_pct, 2, '%') }}</span></template>
        </el-table-column>
        <el-table-column label="2026全段" width="110" align="right">
          <template #default="{ row }">
            <span class="num-mono font-bold" :class="row.is_active ? 'text-emerald-400' : 'text-slate-100'">
              {{ formatSigned(row.full_ret_pct, 2, '%') }}
            </span>
          </template>
        </el-table-column>
        <el-table-column label="压力费率" width="105" align="right">
          <template #default="{ row }"><span class="num-mono text-slate-300">{{ formatSigned(row.stress_ret_pct, 2, '%') }}</span></template>
        </el-table-column>
        <el-table-column label="最大回撤" width="95" align="right">
          <template #default="{ row }"><span class="num-mono text-rose-300">{{ formatNumber(row.max_dd_pct) }}%</span></template>
        </el-table-column>
        <el-table-column label="收益/回撤" width="90" align="right">
          <template #default="{ row }"><span class="num-mono text-amber-300">{{ formatNumber(row.return_dd_ratio) }}</span></template>
        </el-table-column>
        <el-table-column label="利润因子" width="85" align="right">
          <template #default="{ row }"><span class="num-mono">{{ formatNumber(row.profit_factor) }}</span></template>
        </el-table-column>
        <el-table-column prop="trades" label="笔数" width="65" align="center" />
        <el-table-column prop="peak_positions" label="峰值仓" width="70" align="center" />
      </el-table>
    </div>

    <!-- 模拟盘历史已平仓成交 -->
    <div class="terminal-card p-5">
      <h2 class="text-base font-semibold text-slate-100 mb-3">模拟盘已平仓历史成交（{{ closedTrades.length }} 笔）</h2>
      <div v-if="closedTrades.length === 0" class="py-8 text-center text-slate-400 text-sm">
        暂无已平仓历史成交（当前 3 笔仓位仍在持仓中）。
      </div>
      <el-table v-else :data="closedTrades" style="width: 100%" size="small">
        <el-table-column prop="pair" label="交易对" width="140" />
        <el-table-column prop="side" label="方向" width="80" />
        <el-table-column prop="open_date_utc" label="开仓时间 UTC" width="165" />
        <el-table-column prop="close_date_utc" label="平仓时间 UTC" width="165" />
        <el-table-column label="开/平仓价" min-width="150" align="right">
          <template #default="{ row }"><span class="num-mono">{{ formatNumber(row.open_rate) }} → {{ formatNumber(row.close_rate) }}</span></template>
        </el-table-column>
        <el-table-column label="净盈亏" width="120" align="right">
          <template #default="{ row }">
            <span class="num-mono font-bold" :class="row.profit_abs >= 0 ? 'text-emerald-400' : 'text-rose-400'">
              {{ formatSigned(row.profit_abs) }} USDT
            </span>
          </template>
        </el-table-column>
        <el-table-column prop="exit_reason" label="退出原因" min-width="150" />
      </el-table>
    </div>

    <!-- 发起云端新回测弹窗 -->
    <el-dialog v-model="createDialogOpen" title="发起云端原生 Freqtrade 新回测（自动入库 PostgreSQL）" width="660px">
      <el-form :model="form" label-position="top" size="small">
        <div class="grid grid-cols-1 sm:grid-cols-2 gap-3">
          <el-form-item label="回测版本名称">
            <el-input v-model="form.name" placeholder="例如：P5 280/60 降风险回测" />
          </el-form-item>
          <el-form-item label="快捷时间窗口">
            <div class="flex flex-wrap gap-1.5">
              <el-button size="small" @click="applyPresetDays(90)">近 90 天</el-button>
              <el-button size="small" @click="applyPresetDays(180)">近 180 天</el-button>
              <el-button size="small" @click="form.start_date = '20260101'; form.end_date = '20261201'">2026 全段</el-button>
            </div>
          </el-form-item>
          <el-form-item label="开始日期 (YYYYMMDD)">
            <el-input v-model="form.start_date" placeholder="20260101" />
          </el-form-item>
          <el-form-item label="结束日期 (YYYYMMDD)">
            <el-input v-model="form.end_date" placeholder="20261201" />
          </el-form-item>
          <el-form-item label="入场通道周期 (channel_entry_period)">
            <el-input-number v-model="form.channel_entry_period" :min="20" :max="359" class="w-full" />
          </el-form-item>
          <el-form-item label="退出通道周期 (channel_exit_period)">
            <el-input-number v-model="form.channel_exit_period" :min="5" :max="359" class="w-full" />
          </el-form-item>
          <el-form-item label="2N 单笔风险占比 (risk_fraction)">
            <el-input-number v-model="form.risk_fraction" :min="0.005" :max="0.1" :step="0.005" :precision="3" class="w-full" />
          </el-form-item>
          <el-form-item label="杠杆倍数 (research_leverage)">
            <el-input-number v-model="form.research_leverage" :min="1" :max="10" :step="1" class="w-full" />
          </el-form-item>
          <el-form-item label="最大并发仓位 (portfolio_cap)">
            <el-input-number v-model="form.portfolio_cap" :min="1" :max="3" class="w-full" />
          </el-form-item>
          <el-form-item label="单边手续费率 (fee)">
            <el-input-number v-model="form.fee" :min="0.0001" :max="0.005" :step="0.00025" :precision="5" class="w-full" />
          </el-form-item>
          <el-form-item label="单笔名义上限 / 总名义上限">
            <div class="flex items-center gap-2 w-full">
              <el-input-number v-model="form.max_notional_fraction" :min="0.2" :max="2.5" :step="0.1" :precision="1" />
              <span class="text-slate-400">/</span>
              <el-input-number v-model="form.max_total_notional_fraction" :min="0.2" :max="5.0" :step="0.2" :precision="1" />
            </div>
          </el-form-item>
          <el-form-item label="初始模拟本金 (USDT)">
            <el-input-number v-model="form.starting_balance" :min="100" :max="1000000" :step="500" class="w-full" />
          </el-form-item>
        </div>
        <div class="flex flex-wrap items-center gap-6 my-2">
          <el-checkbox v-model="form.compound_wallet">按已实现净值复利滚仓</el-checkbox>
          <el-checkbox v-model="form.auto_download_data">自动从 Gate 下载/补全缺失的 4h+1h 历史数据（缓存至共享 PVC）</el-checkbox>
        </div>
        <el-form-item label="备注说明">
          <el-input v-model="form.notes" type="textarea" :rows="2" placeholder="记录本次参数调优目的或市场假设..." />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="createDialogOpen = false">取消</el-button>
        <el-button type="primary" :loading="submittingRun" @click="submitNewBacktest">启动云端回测</el-button>
      </template>
    </el-dialog>

    <!-- 历史回测详情抽屉 -->
    <el-drawer v-model="detailDrawerOpen" :title="detailRun ? `回测详情 #${detailRun.id} · ${detailRun.name}` : '回测详情'" size="60%">
      <div v-if="detailRun" class="space-y-4 text-xs">
        <div v-if="detailRun.error_message" class="p-3 rounded-lg bg-rose-500/15 border border-rose-500/40 text-rose-300">
          <b>失败原因：</b>{{ detailRun.error_message }}
        </div>

        <div class="grid grid-cols-2 sm:grid-cols-4 gap-3">
          <div class="p-3 rounded-lg bg-slate-900 border border-slate-800">
            <div class="text-slate-400">净收益率 / 净盈亏</div>
            <div class="num-mono font-bold text-sm mt-1" :class="(detailRun.net_return_pct ?? 0) >= 0 ? 'text-emerald-400' : 'text-rose-400'">
              {{ formatSigned(detailRun.net_return_pct, 2, '%') }} ({{ formatSigned(detailRun.net_usdt) }} U)
            </div>
          </div>
          <div class="p-3 rounded-lg bg-slate-900 border border-slate-800">
            <div class="text-slate-400">最大回撤 / 收益回撤比</div>
            <div class="num-mono font-semibold text-sm text-rose-300 mt-1">
              {{ formatNumber(detailRun.max_dd_pct) }}% / {{ formatNumber(detailRun.return_dd_ratio) }}
            </div>
          </div>
          <div class="p-3 rounded-lg bg-slate-900 border border-slate-800">
            <div class="text-slate-400">利润因子 / 胜率</div>
            <div class="num-mono font-semibold text-sm text-slate-100 mt-1">
              PF {{ formatNumber(detailRun.profit_factor) }} · {{ formatNumber(detailRun.win_rate_pct, 1) }}%
            </div>
          </div>
          <div class="p-3 rounded-lg bg-slate-900 border border-slate-800">
            <div class="text-slate-400">总笔数 / 耗时</div>
            <div class="num-mono font-semibold text-sm text-slate-100 mt-1">
              {{ detailRun.trades_count ?? 0 }} 笔 · {{ detailRun.duration_sec ?? 0 }}s
            </div>
          </div>
        </div>

        <div class="p-3 rounded-lg bg-slate-900 border border-slate-800">
          <div class="text-slate-400 mb-1.5 font-medium">策略参数快照（PostgreSQL JSONB）</div>
          <pre class="num-mono text-[11px] text-sky-300 overflow-x-auto">{{ JSON.stringify(detailRun.params, null, 2) }}</pre>
        </div>

        <div v-if="detailRun.detail?.trades_preview?.length" class="space-y-2">
          <div class="text-slate-300 font-medium">回测成交明细（最近 {{ detailRun.detail.trades_preview.length }} 笔）</div>
          <el-table :data="detailRun.detail.trades_preview" size="small" max-height="320">
            <el-table-column prop="pair" label="交易对" width="130" />
            <el-table-column prop="side" label="方向" width="68" />
            <el-table-column prop="open_date" label="开仓时间" width="145" />
            <el-table-column prop="close_date" label="平仓时间" width="145" />
            <el-table-column label="净盈亏" width="95" align="right">
              <template #default="{ row }">
                <span class="num-mono font-bold" :class="row.profit_abs >= 0 ? 'text-emerald-400' : 'text-rose-400'">
                  {{ formatSigned(row.profit_abs) }}
                </span>
              </template>
            </el-table-column>
            <el-table-column prop="exit_reason" label="退出原因" min-width="110" />
          </el-table>
        </div>

        <div v-if="detailRun.detail?.log_tail?.length" class="space-y-1">
          <div class="text-slate-400 font-medium">执行日志摘要</div>
          <pre class="p-3 rounded-lg bg-slate-950 border border-slate-800 num-mono text-[11px] text-slate-300 max-h-56 overflow-auto">{{ detailRun.detail.log_tail.join('\n') }}</pre>
        </div>
      </div>
    </el-drawer>
  </div>
</template>

<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, reactive, ref } from 'vue'
import * as echarts from 'echarts/core'
import { BarChart } from 'echarts/charts'
import { GridComponent, TooltipComponent } from 'echarts/components'
import { CanvasRenderer } from 'echarts/renderers'
import { ElMessage, ElMessageBox } from 'element-plus'

echarts.use([BarChart, GridComponent, TooltipComponent, CanvasRenderer])
import {
  api,
  formatNumber,
  formatSigned,
  type BacktestRunCreatePayload,
  type BacktestRunDetail,
  type BacktestRunItem,
} from '../api/client'
import { useDashboardStore } from '../stores/dashboard'

const store = useDashboardStore()
const canRunBacktest = computed(() => store.hasPermission('backtest:run'))
const canDeleteBacktest = computed(() => store.hasPermission('backtest:delete'))
const fallbackClosedTrades = ref<any[]>([])
const closedTrades = computed(() => store.overview?.portfolio.closed_trades ?? fallbackClosedTrades.value)
const comparison = ref<any[]>([])
const p5Full = ref<any>(null)
const storageBackend = ref('postgresql')
const runs = ref<BacktestRunItem[]>([])
const runsTotal = ref(0)
const runningId = ref<number | null>(null)
const loadingRuns = ref(false)

const filterKeyword = ref('')
const filterStrategy = ref('')
const filterStatus = ref('')

const selectedChartRun = ref<BacktestRunDetail | null>(null)
const detailRun = ref<BacktestRunDetail | null>(null)
const detailDrawerOpen = ref(false)

const createDialogOpen = ref(false)
const submittingRun = ref(false)
const form = reactive<BacktestRunCreatePayload>({
  name: '',
  strategy: 'RustTurtlePortfolioP5',
  start_date: '20260101',
  end_date: '20261201',
  channel_entry_period: 330,
  channel_exit_period: 60,
  portfolio_cap: 3,
  risk_fraction: 0.03,
  max_notional_fraction: 1.2,
  max_total_notional_fraction: 3.0,
  research_leverage: 5,
  compound_wallet: true,
  fee: 0.00075,
  starting_balance: 1000,
  auto_download_data: true,
  notes: '',
})

const monthlyChartEl = ref<HTMLElement | null>(null)
const pairChartEl = ref<HTMLElement | null>(null)
let monthlyChart: echarts.ECharts | null = null
let pairChart: echarts.ECharts | null = null
let pollTimer: number | null = null

const activeChartTitle = computed(() =>
  selectedChartRun.value
    ? `#${selectedChartRun.value.id} ${selectedChartRun.value.name} · 月度盈亏（USDT）`
    : 'P5 策略 2026 原生回测月度盈亏（USDT）',
)

const activeChartSubtitle = computed(() => {
  if (selectedChartRun.value) {
    const p = selectedChartRun.value.params || {}
    return `区间 ${selectedChartRun.value.timerange} · E${p.channel_entry_period ?? '--'}/X${p.channel_exit_period ?? '--'} · ${p.research_leverage ?? 5}x · 风险 ${p.risk_fraction ? `${(p.risk_fraction * 100).toFixed(1)}%` : '--'}`
  }
  return 'Gate BTC/ETH/SOL 永续逐仓 · 1,000 USDT 起点 · 含真实资金费与单边 0.075% 费率'
})

const activeChartReturnPct = computed<number | null>(() => {
  if (selectedChartRun.value) return selectedChartRun.value.net_return_pct
  return p5Full.value ? p5Full.value.net_return_pct : null
})

function renderCharts() {
  const months = selectedChartRun.value
    ? selectedChartRun.value.detail?.monthly_closed_pnl || []
    : p5Full.value?.monthly_closed_pnl || []
  const pairs = selectedChartRun.value
    ? selectedChartRun.value.detail?.per_pair || []
    : p5Full.value?.per_pair || []

  if (monthlyChartEl.value) {
    monthlyChart?.dispose()
    monthlyChart = echarts.init(monthlyChartEl.value)
    monthlyChart.setOption({
      backgroundColor: 'transparent',
      tooltip: { trigger: 'axis' },
      grid: { left: 48, right: 20, top: 24, bottom: 28 },
      xAxis: {
        type: 'category',
        data: months.map((m: any) => m.month),
        axisLabel: { color: '#94a3b8' },
        axisLine: { lineStyle: { color: '#334155' } },
      },
      yAxis: {
        type: 'value',
        axisLabel: { color: '#94a3b8' },
        splitLine: { lineStyle: { color: 'rgba(51,65,85,0.35)' } },
      },
      series: [
        {
          type: 'bar',
          barMaxWidth: 32,
          data: months.map((m: any) => ({
            value: Number(Number(m.net_usdt || 0).toFixed(2)),
            itemStyle: { color: Number(m.net_usdt || 0) >= 0 ? '#10b981' : '#f43f5e', borderRadius: [4, 4, 0, 0] },
          })),
        },
      ],
    })
  }
  if (pairChartEl.value) {
    pairChart?.dispose()
    pairChart = echarts.init(pairChartEl.value)
    pairChart.setOption({
      backgroundColor: 'transparent',
      tooltip: { trigger: 'axis' },
      grid: { left: 52, right: 20, top: 24, bottom: 28 },
      xAxis: {
        type: 'category',
        data: pairs.map((p: any) => String(p.pair || '').split('/')[0]),
        axisLabel: { color: '#94a3b8' },
        axisLine: { lineStyle: { color: '#334155' } },
      },
      yAxis: {
        type: 'value',
        axisLabel: { color: '#94a3b8' },
        splitLine: { lineStyle: { color: 'rgba(51,65,85,0.35)' } },
      },
      series: [
        {
          type: 'bar',
          barMaxWidth: 44,
          data: pairs.map((p: any) => ({
            value: Number(Number(p.net_usdt || 0).toFixed(2)),
            itemStyle: {
              color: Number(p.net_usdt || 0) >= 0 ? '#38bdf8' : '#f43f5e',
              borderRadius: [6, 6, 0, 0],
            },
          })),
          label: { show: true, position: 'top', color: '#e2e8f0' },
        },
      ],
    })
  }
}

function resetToBaselineChart() {
  selectedChartRun.value = null
  renderCharts()
}

function stopPolling() {
  if (pollTimer !== null) {
    window.clearInterval(pollTimer)
    pollTimer = null
  }
}

function ensurePolling() {
  if (runningId.value && pollTimer === null) {
    pollTimer = window.setInterval(async () => {
      const prevRunning = runningId.value
      await loadRuns(true)
      if (prevRunning && !runningId.value) {
        stopPolling()
        const finished = runs.value.find((r) => r.id === prevRunning)
        if (finished?.status === 'completed') {
          ElMessage.success(`云端回测 #${prevRunning} 已完成并存入数据库！`)
          await inspectRun(finished, true)
        } else if (finished?.status === 'failed') {
          ElMessage.error(`云端回测 #${prevRunning} 执行失败，请点「详情」查看日志`)
        }
      }
    }, 3000)
  } else if (!runningId.value) {
    stopPolling()
  }
}

async function loadRuns(silent = false) {
  if (!silent) loadingRuns.value = true
  try {
    const res = await api.backtestRuns({
      strategy: filterStrategy.value || undefined,
      status: filterStatus.value || undefined,
      keyword: filterKeyword.value.trim() || undefined,
      limit: 100,
    })
    storageBackend.value = res.storage_backend
    runs.value = res.items
    runsTotal.value = res.total
    runningId.value = res.running_id
    ensurePolling()
  } catch (err: any) {
    if (!silent) ElMessage.error(err?.message || '读取回测记录失败')
  } finally {
    if (!silent) loadingRuns.value = false
  }
}

async function inspectRun(row: BacktestRunItem, switchChart: boolean) {
  try {
    const d = await api.backtestRunDetail(row.id)
    if (switchChart) {
      selectedChartRun.value = d
      await nextTick()
      renderCharts()
      ElMessage.success(`图表已切换至 #${d.id} ${d.name}`)
    } else {
      detailRun.value = d
      detailDrawerOpen.value = true
    }
  } catch (err: any) {
    ElMessage.error(err?.message || '读取回测详情失败')
  }
}

function applyPresetDays(days: number) {
  const end = new Date()
  const start = new Date(end.getTime() - days * 86400 * 1000)
  const fmt = (d: Date) =>
    `${d.getUTCFullYear()}${String(d.getUTCMonth() + 1).padStart(2, '0')}${String(d.getUTCDate()).padStart(2, '0')}`
  form.start_date = fmt(start)
  form.end_date = fmt(end)
}

function openCreateDialog(seed?: Partial<BacktestRunCreatePayload>) {
  const cfg = store.overview?.config_summary?.turtle_p5
  const ts = new Date().toISOString().slice(5, 16).replace(/[-T:]/g, '')
  form.name = seed?.name || `P5 云端回测 ${ts}`
  form.strategy = 'RustTurtlePortfolioP5'
  form.start_date = seed?.start_date || '20260101'
  form.end_date = seed?.end_date || '20261201'
  form.channel_entry_period = seed?.channel_entry_period ?? cfg?.channel_entry_period ?? 330
  form.channel_exit_period = seed?.channel_exit_period ?? cfg?.channel_exit_period ?? 60
  form.portfolio_cap = seed?.portfolio_cap ?? cfg?.portfolio_cap ?? 3
  form.risk_fraction = seed?.risk_fraction ?? cfg?.risk_fraction ?? 0.03
  form.max_notional_fraction = seed?.max_notional_fraction ?? cfg?.max_notional_fraction ?? 1.2
  form.max_total_notional_fraction = seed?.max_total_notional_fraction ?? cfg?.max_total_notional_fraction ?? 3.0
  form.research_leverage = seed?.research_leverage ?? cfg?.research_leverage ?? 5
  form.compound_wallet = seed?.compound_wallet ?? cfg?.compound_wallet ?? true
  form.fee = seed?.fee ?? 0.00075
  form.starting_balance = seed?.starting_balance ?? 1000
  form.auto_download_data = true
  form.notes = seed?.notes || ''
  createDialogOpen.value = true
}

function cloneRunParams(row: BacktestRunItem) {
  const [start_date, end_date] = (row.timerange || '20260101-20261201').split('-')
  const p = row.params || {}
  openCreateDialog({
    name: `${row.name} (复测)`,
    start_date: start_date || '20260101',
    end_date: end_date || '20261201',
    channel_entry_period: p.channel_entry_period ?? 330,
    channel_exit_period: p.channel_exit_period ?? 60,
    portfolio_cap: p.portfolio_cap ?? 3,
    risk_fraction: p.risk_fraction > 0 ? p.risk_fraction : 0.03,
    max_notional_fraction: p.max_notional_fraction ?? 1.2,
    max_total_notional_fraction: p.max_total_notional_fraction ?? 3.0,
    research_leverage: p.research_leverage ?? 5,
    compound_wallet: p.compound_wallet ?? true,
    fee: p.fee ?? 0.00075,
    starting_balance: p.starting_balance ?? 1000,
    notes: `基于 #${row.id} 参数复测`,
  })
}

async function submitNewBacktest() {
  submittingRun.value = true
  try {
    const created = await api.createBacktestRun({ ...form })
    createDialogOpen.value = false
    runningId.value = created.id
    ElMessage.success(`云端回测 #${created.id} 已启动，完成后将自动写入 PostgreSQL`)
    await loadRuns()
  } catch (err: any) {
    ElMessage.error(err?.message || '发起回测失败')
  } finally {
    submittingRun.value = false
  }
}

async function handleDeleteRun(row: BacktestRunItem) {
  try {
    await ElMessageBox.confirm(`确认删除回测记录 #${row.id}（${row.name}）？`, '删除确认', {
      type: 'warning',
      confirmButtonText: '删除',
      cancelButtonText: '取消',
    })
    await api.deleteBacktestRun(row.id)
    ElMessage.success(`已删除回测记录 #${row.id}`)
    if (selectedChartRun.value?.id === row.id) resetToBaselineChart()
    await loadRuns()
  } catch (err: any) {
    if (err !== 'cancel' && err?.message) ElMessage.error(err.message)
  }
}

const onResize = () => {
  monthlyChart?.resize()
  pairChart?.resize()
}

onMounted(async () => {
  const data = await api.backtests()
  comparison.value = data.proposal_comparison || []
  p5Full.value = data.p5_windows?.full_2026 || null
  fallbackClosedTrades.value = data.closed_trades || []
  storageBackend.value = data.storage_backend || 'postgresql'
  runs.value = data.runs || []
  runsTotal.value = data.runs_total || runs.value.length
  runningId.value = data.running_id || null
  ensurePolling()
  await nextTick()
  renderCharts()
  window.addEventListener('resize', onResize)
})

onBeforeUnmount(() => {
  stopPolling()
  window.removeEventListener('resize', onResize)
  monthlyChart?.dispose()
  pairChart?.dispose()
})
</script>
