<template>
  <div class="space-y-4">
    <div class="terminal-card p-5">
      <div class="flex flex-wrap items-center justify-between gap-3 mb-4">
        <div class="flex items-center gap-2">
          <el-radio-group v-model="activeSymbol" size="default" @change="loadChart">
            <el-radio-button value="BTC">BTC/USDT</el-radio-button>
            <el-radio-button value="ETH">ETH/USDT</el-radio-button>
            <el-radio-button value="SOL">SOL/USDT</el-radio-button>
          </el-radio-group>
          <el-button size="default" :loading="loading" @click="loadChart">刷新图表</el-button>
        </div>

        <div class="flex flex-wrap items-center gap-4 text-xs text-slate-300">
          <span class="flex items-center gap-1.5"><i class="w-3 h-0.5 bg-sky-400 inline-block"></i>330 入场通道</span>
          <span class="flex items-center gap-1.5"><i class="w-3 h-0.5 bg-amber-400 inline-block"></i>60 动态趋势止盈轨</span>
          <span v-if="chartData?.position" class="flex items-center gap-1.5"><i class="w-3 h-0.5 bg-emerald-400 inline-block"></i>持仓开仓价</span>
          <span v-if="chartData?.position" class="flex items-center gap-1.5"><i class="w-3 h-0.5 bg-rose-500 inline-block"></i>固定 2N 止损</span>
        </div>
      </div>

      <!-- 实时行情与持仓摘要条 -->
      <div v-if="liveSnapshot && chartData" class="grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-6 gap-3 mb-4 text-xs">
        <div class="rounded-lg bg-slate-900/70 border border-slate-800 p-2.5">
          <div class="text-slate-400">当前实时价</div>
          <div
            class="num-mono font-bold text-sm mt-0.5 transition-colors duration-150"
            :class="
              store.priceFlash[chartData.pair] === 'up'
                ? 'text-emerald-300'
                : store.priceFlash[chartData.pair] === 'down'
                  ? 'text-rose-300'
                  : 'text-white'
            "
          >{{ formatNumber(liveSnapshot.live) }}</div>
          <div v-if="liveSnapshot.bid && liveSnapshot.ask" class="text-[10px] num-mono mt-0.5 text-slate-400">
            <span class="text-emerald-400">{{ formatNumber(liveSnapshot.bid) }}</span>
            /
            <span class="text-rose-400">{{ formatNumber(liveSnapshot.ask) }}</span>
          </div>
        </div>
        <div class="rounded-lg bg-slate-900/70 border border-slate-800 p-2.5">
          <div class="text-slate-400">Wilder ATR(20)</div>
          <div class="num-mono font-semibold text-sm text-slate-200 mt-0.5">
            {{ formatNumber(liveSnapshot.atr) }} ({{ liveSnapshot.atr_pct.toFixed(2) }}%)
          </div>
        </div>
        <div class="rounded-lg bg-slate-900/70 border border-slate-800 p-2.5">
          <div class="text-slate-400">{{ chartData.entry_period }} 根入场下沿</div>
          <div class="num-mono font-semibold text-sm text-sky-300 mt-0.5">{{ formatNumber(liveSnapshot.ch_low_entry) }}</div>
        </div>
        <div class="rounded-lg bg-slate-900/70 border border-slate-800 p-2.5">
          <div class="text-slate-400">{{ chartData.exit_period }} 根退出上沿</div>
          <div class="num-mono font-semibold text-sm text-amber-300 mt-0.5">{{ formatNumber(liveSnapshot.ch_high_exit) }}</div>
        </div>
        <div class="rounded-lg bg-slate-900/70 border border-slate-800 p-2.5">
          <div class="text-slate-400">当前持仓</div>
          <div class="num-mono font-semibold text-sm mt-0.5" :class="livePosition ? (livePosition.is_short ? 'text-rose-300' : 'text-emerald-300') : 'text-slate-500'">
            {{ livePosition ? `${livePosition.side} @ ${formatNumber(livePosition.open_rate)}` : '空仓' }}
          </div>
        </div>
        <div class="rounded-lg bg-slate-900/70 border border-slate-800 p-2.5">
          <div class="text-slate-400">实时净浮盈</div>
          <div
            class="num-mono font-bold text-sm mt-0.5"
            :class="livePosition ? (livePosition.net_unreal_usdt >= 0 ? 'text-emerald-400' : 'text-rose-400') : 'text-slate-500'"
          >
            {{ livePosition ? `${formatSigned(livePosition.net_unreal_usdt)} USDT` : '--' }}
          </div>
        </div>
      </div>

      <!-- TradingView K 线图 + 东京 Rust 极速 L2 订单簿并排终端布局 -->
      <div class="grid grid-cols-1 xl:grid-cols-12 gap-4">
        <div
          ref="chartEl"
          class="xl:col-span-8 w-full h-[500px] rounded-lg overflow-hidden border border-slate-800 bg-[#0b101b]"
        ></div>
        <div class="xl:col-span-4">
          <OrderBookPanel :symbol="activeSymbol" />
        </div>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { ColorType, createChart, LineStyle, type IChartApi, type ISeriesApi } from 'lightweight-charts'
import { ElMessage } from 'element-plus'
import { api, formatNumber, formatSigned, type ChartPayload } from '../api/client'
import { useDashboardStore } from '../stores/dashboard'
import OrderBookPanel from '../components/OrderBookPanel.vue'

const props = defineProps<{ initialSymbol?: string }>()
const store = useDashboardStore()
const activeSymbol = ref(props.initialSymbol || 'BTC')
const loading = ref(false)
const chartData = ref<ChartPayload | null>(null)
const chartEl = ref<HTMLElement | null>(null)

const liveSnapshot = computed(() => {
  const pair = chartData.value?.pair
  if (pair && store.overview) {
    const found = store.overview.market.pairs.find((p) => p.pair === pair)
    if (found) return found
  }
  return chartData.value?.snapshot ?? null
})

const livePosition = computed(() => {
  const pair = chartData.value?.pair
  if (pair && store.overview) {
    return store.overview.portfolio.open_positions.find((p) => p.pair === pair) ?? null
  }
  return chartData.value?.position ?? null
})

let chartInstance: IChartApi | null = null
let candleSeriesRef: ISeriesApi<'Candlestick'> | null = null
let resizeObserver: ResizeObserver | null = null

watch(
  () => props.initialSymbol,
  (val) => {
    if (val && val !== activeSymbol.value) {
      activeSymbol.value = val
      loadChart()
    }
  },
)

// 实时消费 Gate 直连 60fps 毫秒行情，直接驱动 K 线图最后一根柱子跳动
watch(
  () => store.latestCandles,
  (candles) => {
    const pair = chartData.value?.pair
    if (!pair || !candleSeriesRef) return
    const bar = candles[pair]
    if (bar) {
      candleSeriesRef.update(bar as any)
    }
  },
)

function renderChart(data: ChartPayload) {
  if (!chartEl.value) return
  if (chartInstance) {
    chartInstance.remove()
    chartInstance = null
  }
  const chart = createChart(chartEl.value, {
    width: chartEl.value.clientWidth,
    height: 500,
    layout: {
      background: { type: ColorType.Solid, color: '#0b101b' },
      textColor: '#94a3b8',
    },
    grid: {
      vertLines: { color: 'rgba(30, 41, 59, 0.45)' },
      horzLines: { color: 'rgba(30, 41, 59, 0.45)' },
    },
    rightPriceScale: { borderColor: '#1e293b' },
    timeScale: {
      borderColor: '#1e293b',
      timeVisible: true,
      secondsVisible: false,
    },
  })

  const candleSeries = chart.addCandlestickSeries({
    upColor: '#10b981',
    downColor: '#f43f5e',
    borderUpColor: '#10b981',
    borderDownColor: '#f43f5e',
    wickUpColor: '#10b981',
    wickDownColor: '#f43f5e',
  })
  candleSeries.setData(data.candles as any)
  candleSeriesRef = candleSeries

  const entryUpper = chart.addLineSeries({ color: '#38bdf8', lineWidth: 1, lineStyle: LineStyle.Dashed, title: `${data.entry_period}H` })
  entryUpper.setData(data.entry_upper as any)

  const entryLower = chart.addLineSeries({ color: '#38bdf8', lineWidth: 1, lineStyle: LineStyle.Dashed, title: `${data.entry_period}L` })
  entryLower.setData(data.entry_lower as any)

  const exitUpper = chart.addLineSeries({ color: '#f59e0b', lineWidth: 2, title: `${data.exit_period}退出上沿` })
  exitUpper.setData(data.exit_upper as any)

  const exitLower = chart.addLineSeries({ color: '#fbbf24', lineWidth: 1, lineStyle: LineStyle.Dotted, title: `${data.exit_period}退出下沿` })
  exitLower.setData(data.exit_lower as any)

  if (data.position) {
    candleSeries.createPriceLine({
      price: data.position.open_rate,
      color: '#10b981',
      lineWidth: 2,
      lineStyle: LineStyle.Solid,
      axisLabelVisible: true,
      title: `开仓 ${data.position.side}`,
    })
    if (data.position.stop_loss) {
      candleSeries.createPriceLine({
        price: data.position.stop_loss,
        color: '#f43f5e',
        lineWidth: 2,
        lineStyle: LineStyle.Dashed,
        axisLabelVisible: true,
        title: '固定 2N 止损',
      })
    }
  }

  chart.timeScale().fitContent()
  chartInstance = chart
}

async function loadChart() {
  loading.value = true
  try {
    const data = await api.chart(activeSymbol.value)
    chartData.value = data
    if (data.candles.length > 0) {
      store.seedLatestCandle(data.pair, data.candles[data.candles.length - 1])
    }
    renderChart(data)
  } catch (err: any) {
    ElMessage.error(err?.message || '加载图表失败')
  } finally {
    loading.value = false
  }
}

onMounted(() => {
  loadChart()
  if (chartEl.value) {
    resizeObserver = new ResizeObserver(() => {
      if (chartInstance && chartEl.value) {
        chartInstance.applyOptions({ width: chartEl.value.clientWidth })
      }
    })
    resizeObserver.observe(chartEl.value)
  }
})

onBeforeUnmount(() => {
  resizeObserver?.disconnect()
  chartInstance?.remove()
})
</script>
