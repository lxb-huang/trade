<template>
  <div class="space-y-5">
    <!-- 2026 P5 原生 Freqtrade 回测核心指标 + ECharts 月度盈亏 -->
    <div class="grid grid-cols-1 xl:grid-cols-3 gap-4">
      <div class="terminal-card p-5 xl:col-span-2">
        <div class="flex items-center justify-between mb-3">
          <div>
            <h2 class="text-base font-semibold text-slate-100">P5 策略 2026 原生回测月度盈亏（USDT）</h2>
            <p class="text-xs text-slate-400">Gate BTC/ETH/SOL 永续逐仓 · 1,000 USDT 起点 · 含真实资金费与单边 0.075% 费率</p>
          </div>
          <span v-if="p5Full" class="text-sm font-bold text-emerald-400 num-mono">
            全段 {{ formatSigned(p5Full.net_return_pct, 2, '%') }}
          </span>
        </div>
        <div ref="monthlyChartEl" class="w-full h-[270px]"></div>
      </div>

      <div class="terminal-card p-5">
        <h2 class="text-base font-semibold text-slate-100 mb-3">2026 分币种净收益贡献</h2>
        <div ref="pairChartEl" class="w-full h-[270px]"></div>
      </div>
    </div>

    <!-- 7 方案完整对照表 -->
    <div class="terminal-card p-5">
      <h2 class="text-base font-semibold text-slate-100 mb-3">原生 Freqtrade 7 方案收益率与回撤对照（2026 Gate 三币）</h2>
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
  </div>
</template>

<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref } from 'vue'
import * as echarts from 'echarts'
import { api, formatNumber, formatSigned } from '../api/client'
import { useDashboardStore } from '../stores/dashboard'

const store = useDashboardStore()
const closedTrades = computed(() => store.overview?.portfolio.closed_trades || [])
const comparison = ref<any[]>([])
const p5Full = ref<any>(null)
const monthlyChartEl = ref<HTMLElement | null>(null)
const pairChartEl = ref<HTMLElement | null>(null)

let monthlyChart: echarts.ECharts | null = null
let pairChart: echarts.ECharts | null = null

function renderCharts() {
  if (!p5Full.value) return
  if (monthlyChartEl.value) {
    monthlyChart?.dispose()
    monthlyChart = echarts.init(monthlyChartEl.value)
    const months = p5Full.value.monthly_closed_pnl || []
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
            value: Number(m.net_usdt.toFixed(2)),
            itemStyle: { color: m.net_usdt >= 0 ? '#10b981' : '#f43f5e', borderRadius: [4, 4, 0, 0] },
          })),
        },
      ],
    })
  }
  if (pairChartEl.value) {
    pairChart?.dispose()
    pairChart = echarts.init(pairChartEl.value)
    const pairs = p5Full.value.per_pair || []
    pairChart.setOption({
      backgroundColor: 'transparent',
      tooltip: { trigger: 'axis' },
      grid: { left: 52, right: 20, top: 24, bottom: 28 },
      xAxis: {
        type: 'category',
        data: pairs.map((p: any) => p.pair.split('/')[0]),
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
            value: Number(p.net_usdt.toFixed(2)),
            itemStyle: { color: '#38bdf8', borderRadius: [6, 6, 0, 0] },
          })),
          label: { show: true, position: 'top', color: '#e2e8f0', formatter: '+{c}' },
        },
      ],
    })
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
  await nextTick()
  renderCharts()
  window.addEventListener('resize', onResize)
})

onBeforeUnmount(() => {
  window.removeEventListener('resize', onResize)
  monthlyChart?.dispose()
  pairChart?.dispose()
})
</script>
