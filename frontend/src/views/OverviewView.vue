<template>
  <div class="space-y-5">
    <!-- 顶部 KPI 卡片 -->
    <div class="grid grid-cols-1 sm:grid-cols-2 xl:grid-cols-4 gap-4">
      <div class="terminal-card p-5">
        <div class="flex items-center justify-between text-xs text-slate-400">
          <span>估算总净值（含浮盈）</span>
          <span
            class="px-2 py-0.5 rounded-full text-[11px] font-medium num-mono"
            :class="portfolio.total_return_pct >= 0 ? 'bg-emerald-500/15 text-emerald-400' : 'bg-rose-500/15 text-rose-400'"
          >
            {{ formatSigned(portfolio.total_return_pct, 2, '%') }}
          </span>
        </div>
        <div class="mt-2 text-2xl font-bold tracking-tight num-mono text-slate-50">
          {{ formatNumber(portfolio.estimated_equity) }} <span class="text-sm font-normal text-slate-400">USDT</span>
        </div>
        <div class="mt-2 text-xs text-slate-400 flex justify-between">
          <span>初始本金 {{ formatNumber(portfolio.initial_wallet, 0) }}</span>
          <span class="num-mono">已实现 {{ formatSigned(portfolio.realized_pnl) }}</span>
        </div>
      </div>

      <div class="terminal-card p-5">
        <div class="flex items-center justify-between text-xs text-slate-400">
          <span>当前合计净浮盈</span>
          <span class="text-slate-500">持仓 {{ portfolio.open_count }} / {{ configSummary.turtle_p5.portfolio_cap }} 仓</span>
        </div>
        <div
          class="mt-2 text-2xl font-bold tracking-tight num-mono"
          :class="portfolio.unrealized_net >= 0 ? 'text-emerald-400' : 'text-rose-400'"
        >
          {{ formatSigned(portfolio.unrealized_net) }} <span class="text-sm font-normal opacity-75">USDT</span>
        </div>
        <div class="mt-2 text-xs text-slate-400 flex justify-between num-mono">
          <span>毛浮盈 {{ formatSigned(portfolio.unrealized_gross) }}</span>
          <span>估费 -{{ formatNumber(portfolio.est_fees) }}</span>
        </div>
      </div>

      <div class="terminal-card p-5">
        <div class="flex items-center justify-between text-xs text-slate-400">
          <span>保证金与名义敞口</span>
          <span class="text-amber-400 num-mono">{{ configSummary.turtle_p5.research_leverage }}x 逐仓</span>
        </div>
        <div class="mt-2 text-2xl font-bold tracking-tight num-mono text-slate-100">
          {{ formatNumber(portfolio.used_margin) }} <span class="text-sm font-normal text-slate-400">USDT</span>
        </div>
        <div class="mt-2 text-xs text-slate-400 flex justify-between num-mono">
          <span>名义 {{ formatNumber(portfolio.total_notional, 0) }}</span>
          <span>可用 {{ formatNumber(portfolio.free_margin, 0) }}</span>
        </div>
      </div>

      <div class="terminal-card p-5">
        <div class="flex items-center justify-between text-xs text-slate-400">
          <span>系统引擎状态</span>
          <span class="text-[11px] text-emerald-400/90 num-mono">{{ store.directStream.updatedAt || market.updated_at?.slice(11) || '--:--:--' }}</span>
        </div>
        <div class="mt-3 space-y-2 text-xs">
          <div class="flex items-center justify-between">
            <span class="text-slate-300">P5 模拟引擎</span>
            <span class="flex items-center gap-1.5 font-medium" :class="services.bot.running ? 'text-emerald-400' : 'text-rose-400'">
              <span class="w-2 h-2 rounded-full" :class="services.bot.running ? 'bg-emerald-400 animate-pulse' : 'bg-rose-500'"></span>
              {{ services.bot.running ? `RUNNING (${services.bot.pids[0]})` : '已停止' }}
            </span>
          </div>
          <div class="flex items-center justify-between">
            <span class="text-slate-300">163 邮件监控</span>
            <span class="flex items-center gap-1.5 font-medium" :class="services.monitor.running ? 'text-emerald-400' : 'text-amber-400'">
              <span class="w-2 h-2 rounded-full" :class="services.monitor.running ? 'bg-emerald-400' : 'bg-amber-400'"></span>
              {{ services.monitor.running ? `RUNNING (${services.monitor.pids[0]})` : '未启动' }}
            </span>
          </div>
          <div
            class="flex items-center justify-between"
            :class="canViewCharts ? 'cursor-pointer hover:opacity-90' : ''"
            @click="canViewCharts && $emit('inspect-chart', 'BTC')"
          >
            <span class="text-slate-300">Rust 订单簿</span>
            <span
              class="flex items-center gap-1.5 font-medium num-mono"
              :class="
                obHealth?.all_healthy
                  ? 'text-emerald-400'
                  : obHealth?.available
                    ? 'text-amber-400'
                    : 'text-slate-500'
              "
            >
              <span
                class="w-2 h-2 rounded-full"
                :class="
                  obHealth?.all_healthy
                    ? 'bg-emerald-400 animate-pulse'
                    : obHealth?.available
                      ? 'bg-amber-400'
                      : 'bg-slate-600'
                "
              ></span>
              {{ obStatusText }}
            </span>
          </div>
        </div>
      </div>
    </div>

    <!-- 当前实时持仓表 -->
    <div class="terminal-card p-5">
      <div class="flex flex-wrap items-center justify-between gap-2 mb-4">
        <div>
          <h2 class="text-base font-semibold text-slate-100">当前模拟持仓（实时盯市与动态 60 根趋势止盈线）</h2>
          <p class="text-xs text-slate-400 mt-0.5">
            P5 采用纯海龟规则：无固定静态止盈，由 60 根（10 天）反向唐奇安通道动态锁盈，2×ATR(20) 固定硬止损兜底。
          </p>
        </div>
        <el-button v-if="canRefreshMarket" size="small" :loading="refreshing" @click="handleRefresh">刷新实时行情</el-button>
      </div>

      <div v-if="portfolio.open_positions.length === 0" class="py-10 text-center text-slate-400 text-sm">
        当前空仓观望中，等待下一次 4h K 线收盘触发 330 根通道突破信号。
      </div>

      <el-table v-else :data="portfolio.open_positions" style="width: 100%" size="small">
        <el-table-column label="标的 / 方向" min-width="120">
          <template #default="{ row }">
            <div class="flex items-center gap-1.5">
              <span class="font-semibold text-slate-100">{{ row.symbol }}</span>
              <span
                class="px-1.5 py-0.5 rounded text-[10px] font-semibold"
                :class="row.is_short ? 'bg-rose-500/20 text-rose-300' : 'bg-emerald-500/20 text-emerald-300'"
              >
                {{ row.is_short ? '空 SHORT' : '多 LONG' }}
              </span>
            </div>
            <div class="text-[11px] text-slate-500 num-mono mt-0.5">{{ row.open_date_utc.slice(5, 16) }} UTC</div>
          </template>
        </el-table-column>

        <el-table-column label="开仓价 → 现价" min-width="135" align="right">
          <template #default="{ row }">
            <div class="num-mono text-slate-200 whitespace-nowrap">
              {{ formatNumber(row.open_rate) }} →
              <b
                class="transition-colors duration-200"
                :class="
                  store.priceFlash[row.pair] === 'up'
                    ? 'text-emerald-300'
                    : store.priceFlash[row.pair] === 'down'
                      ? 'text-rose-300'
                      : 'text-white'
                "
              >{{ formatNumber(row.current_rate) }}</b>
            </div>
            <div class="text-[11px] num-mono" :class="row.price_move_pct >= 0 ? 'text-emerald-400' : 'text-rose-400'">
              方向 {{ formatSigned(row.price_move_pct, 2, '%') }}
            </div>
          </template>
        </el-table-column>

        <el-table-column label="保证金 / 名义" min-width="115" align="right">
          <template #default="{ row }">
            <div class="num-mono text-slate-200">{{ formatNumber(row.stake_amount) }} U</div>
            <div class="text-[11px] text-slate-400 num-mono">{{ row.leverage }}x · {{ formatNumber(row.notional_usdt, 0) }}</div>
          </template>
        </el-table-column>

        <el-table-column label="实时净浮盈" min-width="125" align="right">
          <template #default="{ row }">
            <div class="num-mono font-bold text-sm" :class="row.net_unreal_usdt >= 0 ? 'text-emerald-400' : 'text-rose-400'">
              {{ formatSigned(row.net_unreal_usdt) }} U
            </div>
            <div class="text-[11px] num-mono" :class="row.roi_margin_pct >= 0 ? 'text-emerald-400/80' : 'text-rose-400/80'">
              {{ formatSigned(row.roi_margin_pct, 2, '%') }} 保证金
            </div>
          </template>
        </el-table-column>

        <el-table-column label="2N 止损 / 强平" min-width="125" align="right">
          <template #default="{ row }">
            <div class="num-mono text-rose-300 font-medium">{{ formatNumber(row.stop_loss) }}</div>
            <div class="text-[11px] text-slate-500 num-mono">强平 {{ formatNumber(row.liquidation_price) }}</div>
          </template>
        </el-table-column>

        <el-table-column label="60根趋势止盈线" min-width="135" align="right">
          <template #default="{ row }">
            <div class="num-mono text-amber-300 font-semibold">{{ formatNumber(row.trend_exit_price) }}</div>
            <div class="text-[11px] text-slate-400">{{ row.trend_exit_rule }}</div>
          </template>
        </el-table-column>

        <el-table-column v-if="canViewCharts" label="图表" width="72" align="center" fixed="right">
          <template #default="{ row }">
            <el-button link type="primary" size="small" @click="$emit('inspect-chart', row.symbol)">看 K 线</el-button>
          </template>
        </el-table-column>
      </el-table>
    </div>

    <!-- 三币种 330/60 唐奇安通道可视化卡片 -->
    <div class="grid grid-cols-1 lg:grid-cols-3 gap-4">
      <div
        v-for="item in market.pairs"
        :key="item.pair"
        class="terminal-card p-5 transition-colors"
        :class="canViewCharts ? 'cursor-pointer hover:border-emerald-500/50' : ''"
        @click="canViewCharts && $emit('inspect-chart', item.symbol)"
      >
        <div class="flex items-center justify-between mb-3">
          <div class="flex items-center gap-2">
            <span class="text-base font-bold text-slate-100">{{ item.symbol }}/USDT</span>
            <span class="text-[11px] px-1.5 py-0.5 rounded bg-slate-800 text-slate-300 num-mono">ATR {{ item.atr_pct.toFixed(2) }}%</span>
          </div>
          <span
            class="text-lg font-bold num-mono transition-colors duration-200"
            :class="
              store.priceFlash[item.pair] === 'up'
                ? 'text-emerald-300'
                : store.priceFlash[item.pair] === 'down'
                  ? 'text-rose-300'
                  : 'text-white'
            "
          >{{ formatNumber(item.live) }}</span>
        </div>

        <div class="space-y-2 text-xs">
          <div class="flex justify-between text-slate-400 num-mono">
            <span>330 下沿 {{ formatNumber(item.ch_low_entry) }}</span>
            <span>330 上沿 {{ formatNumber(item.ch_high_entry) }}</span>
          </div>
          <div class="h-2 rounded-full bg-slate-800 overflow-hidden relative">
            <div
              class="h-full bg-gradient-to-r from-rose-500 via-amber-400 to-emerald-400 rounded-full transition-all"
              :style="{ width: `${Math.max(3, item.pos_in_entry_pct)}%` }"
            ></div>
          </div>
          <div class="flex justify-between text-[11px] pt-1 text-slate-400 num-mono">
            <span>60 退出通道：[{{ formatNumber(item.ch_low_exit) }}, {{ formatNumber(item.ch_high_exit) }}]</span>
          </div>

          <!-- 实时买一 / 卖一盘口极速条（60fps book_ticker） -->
          <div
            v-if="item.bid && item.ask"
            class="mt-2 pt-2 border-t border-slate-800/80 flex items-center justify-between text-[11px] num-mono"
          >
            <span class="text-emerald-400">
              买一 {{ formatNumber(item.bid) }} <span class="text-slate-500">×{{ item.bid_size ?? 0 }}</span>
            </span>
            <span class="text-slate-500 text-[10px]">{{ (item.spread_bps ?? 0).toFixed(1) }}bps</span>
            <span class="text-rose-400">
              卖一 {{ formatNumber(item.ask) }} <span class="text-slate-500">×{{ item.ask_size ?? 0 }}</span>
            </span>
          </div>
        </div>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { ElMessage } from 'element-plus'
import { api, formatNumber, formatSigned, type OrderBookHealthResponse } from '../api/client'
import { useDashboardStore } from '../stores/dashboard'

defineEmits<{ (e: 'inspect-chart', symbol: string): void }>()

const store = useDashboardStore()
const refreshing = ref(false)
const obHealth = ref<OrderBookHealthResponse | null>(null)
let obTimer: number | null = null
const canRefreshMarket = computed(() => store.hasPermission('market:refresh'))
const canViewCharts = computed(() => store.hasPermission('charts:view'))

const portfolio = computed(() => store.overview!.portfolio)
const market = computed(() => store.overview!.market)
const services = computed(() => store.overview!.services)
const configSummary = computed(() => store.overview!.config_summary)

const obStatusText = computed(() => {
  if (!obHealth.value || !obHealth.value.available) return '未就绪'
  const btc = obHealth.value.contracts.find((c) => c.symbol === 'BTC') || obHealth.value.contracts[0]
  if (btc?.p50_oneway_ms !== null && btc?.p50_oneway_ms !== undefined) {
    return `${btc.p50_oneway_ms.toFixed(1)}ms · ${obHealth.value.levels_configured || 50}档`
  }
  return obHealth.value.ws_connected ? '同步中' : '重连中'
})

async function loadOrderbookHealth() {
  try {
    obHealth.value = await api.orderbookHealth()
  } catch {
    // ignore transient poll failure
  }
}

onMounted(() => {
  loadOrderbookHealth()
  obTimer = window.setInterval(loadOrderbookHealth, 10000)
})

onBeforeUnmount(() => {
  if (obTimer !== null) {
    window.clearInterval(obTimer)
    obTimer = null
  }
})

async function handleRefresh() {
  refreshing.value = true
  try {
    await api.refreshMarket()
    await store.fetchOverview()
    ElMessage.success('已同步 Gate 最新实时行情')
  } catch (err: any) {
    ElMessage.error(err?.message || '刷新失败')
  } finally {
    refreshing.value = false
  }
}
</script>
