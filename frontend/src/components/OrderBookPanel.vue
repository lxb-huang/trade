<template>
  <div class="rounded-lg border border-slate-800 bg-[#0b101b] flex flex-col h-[500px] overflow-hidden select-none">
    <!-- 顶部标题与档位切换 -->
    <div class="px-3 py-2 border-b border-slate-800/90 flex items-center justify-between gap-2 bg-slate-900/50">
      <div class="flex items-center gap-2 min-w-0">
        <span
          class="w-2 h-2 rounded-full shrink-0"
          :class="
            book?.healthy
              ? 'bg-emerald-400 animate-pulse'
              : book?.ws_connected
                ? 'bg-amber-400'
                : 'bg-rose-500'
          "
        ></span>
        <span class="text-xs font-semibold text-slate-100 truncate">Rust L2 订单簿</span>
        <span class="text-[10px] px-1.5 py-0.5 rounded bg-slate-800 text-sky-300 num-mono">
          {{ book?.contract || `${symbol}_USDT` }}
        </span>
      </div>

      <div class="flex items-center gap-1 text-[10px] num-mono shrink-0">
        <button
          v-for="d in [10, 20, 50]"
          :key="d"
          type="button"
          class="px-1.5 py-0.5 rounded transition-colors cursor-pointer"
          :class="
            depth === d
              ? 'bg-sky-500/25 text-sky-300 border border-sky-500/40'
              : 'text-slate-400 hover:text-slate-200 hover:bg-slate-800/80 border border-transparent'
          "
          @click="setDepth(d)"
        >
          {{ d }}档
        </button>
      </div>
    </div>

    <!-- 东京节点实测延迟监控条（Gate→东京 <10ms 核心指标） -->
    <div class="px-3 py-1.5 border-b border-slate-800/80 bg-slate-950/60 text-[10px] num-mono flex flex-wrap items-center justify-between gap-x-2 gap-y-1">
      <div class="flex items-center gap-2">
        <span class="text-slate-400">东京节点→Gate:</span>
        <span
          class="font-semibold"
          :class="
            (book?.latency.p50_oneway_ms ?? 99) < 10
              ? 'text-emerald-400'
              : 'text-amber-400'
          "
        >
          p50 {{ fmtMs(book?.latency.p50_oneway_ms) }}
        </span>
        <span class="text-slate-500">p99 {{ fmtMs(book?.latency.p99_oneway_ms) }}</span>
      </div>
      <div class="flex items-center gap-2 text-slate-400">
        <span>合并 <b class="text-sky-300">{{ book?.latency.last_apply_us ?? 0 }}µs</b></span>
        <span>{{ (book?.latency.updates_per_sec ?? 0).toFixed(0) }}帧/s</span>
      </div>
    </div>

    <!-- 盘口状态错误/等待提示 -->
    <div v-if="errorMsg && !book" class="flex-1 flex flex-col items-center justify-center p-4 text-center text-xs text-slate-400 gap-2">
      <div class="text-amber-400 font-medium">Rust 订单簿引擎暂未连接</div>
      <div class="text-[11px] text-slate-500 break-all">{{ errorMsg }}</div>
    </div>

    <template v-else-if="book">
      <!-- OBI 买卖失衡进度条 -->
      <div class="px-3 py-1.5 border-b border-slate-800/70">
        <div class="flex items-center justify-between text-[10px] num-mono mb-1">
          <span class="text-emerald-400">买20档 {{ fmtCompactUsd(book.bid_depth_usdt_20) }}</span>
          <span class="text-slate-400">
            OBI <b :class="book.obi_20 >= 0 ? 'text-emerald-400' : 'text-rose-400'">{{ (book.obi_20 * 100).toFixed(1) }}%</b>
          </span>
          <span class="text-rose-400">卖20档 {{ fmtCompactUsd(book.ask_depth_usdt_20) }}</span>
        </div>
        <div class="h-1.5 rounded-full overflow-hidden bg-rose-500/35 flex">
          <div
            class="h-full bg-emerald-500/80 transition-all duration-150"
            :style="{ width: `${bidSharePct}%` }"
          ></div>
        </div>
      </div>

      <!-- 列头 -->
      <div class="grid grid-cols-3 px-3 py-1 text-[10px] text-slate-500 border-b border-slate-800/60">
        <span>价格 (USDT)</span>
        <span class="text-right">挂单 (张)</span>
        <span class="text-right">累计 (USDT)</span>
      </div>

      <!-- 卖盘区（倒序：卖1紧贴中间价） -->
      <div ref="asksEl" class="flex-1 overflow-y-auto px-1.5 py-0.5 space-y-[1px]">
        <div
          v-for="lv in reversedAsks"
          :key="`a-${lv.price}`"
          class="relative grid grid-cols-3 items-center px-1.5 py-[2px] text-[11px] num-mono rounded-[2px] hover:bg-slate-800/50"
        >
          <div
            class="absolute inset-y-0 right-0 bg-rose-500/15 pointer-events-none transition-[width] duration-75"
            :style="{ width: `${Math.min(100, lv.depth_pct)}%` }"
          ></div>
          <span class="relative text-rose-400 font-medium">{{ fmtPrice(lv.price) }}</span>
          <span class="relative text-right text-slate-200">{{ fmtSize(lv.size) }}</span>
          <span class="relative text-right text-slate-400">{{ fmtCompactUsd(lv.cum_usdt) }}</span>
        </div>
      </div>

      <!-- 中间最新价与点差条 -->
      <div class="px-3 py-1.5 border-y border-slate-800 bg-slate-900/75 flex items-center justify-between text-xs num-mono">
        <div class="flex items-center gap-2">
          <span class="font-bold text-slate-100">{{ fmtPrice(book.mid_price) }}</span>
          <span class="text-[10px] text-slate-400">
            点差 {{ book.spread_bps.toFixed(2) }} bps
          </span>
        </div>
        <span
          class="text-[10px] px-1.5 py-0.5 rounded"
          :class="book.healthy ? 'bg-emerald-500/15 text-emerald-300' : 'bg-rose-500/20 text-rose-300'"
        >
          {{ book.healthy ? `新鲜 ${book.latency.age_ms}ms` : book.stale_reason || '熔断' }}
        </span>
      </div>

      <!-- 买盘区（买1紧贴中间价） -->
      <div class="flex-1 overflow-y-auto px-1.5 py-0.5 space-y-[1px]">
        <div
          v-for="lv in book.bids"
          :key="`b-${lv.price}`"
          class="relative grid grid-cols-3 items-center px-1.5 py-[2px] text-[11px] num-mono rounded-[2px] hover:bg-slate-800/50"
        >
          <div
            class="absolute inset-y-0 right-0 bg-emerald-500/15 pointer-events-none transition-[width] duration-75"
            :style="{ width: `${Math.min(100, lv.depth_pct)}%` }"
          ></div>
          <span class="relative text-emerald-400 font-medium">{{ fmtPrice(lv.price) }}</span>
          <span class="relative text-right text-slate-200">{{ fmtSize(lv.size) }}</span>
          <span class="relative text-right text-slate-400">{{ fmtCompactUsd(lv.cum_usdt) }}</span>
        </div>
      </div>

      <!-- 实盘吃单滑点快估条 -->
      <div class="px-3 py-1.5 border-t border-slate-800/90 bg-slate-950/70 text-[10px] num-mono">
        <div class="flex items-center justify-between gap-1 mb-1">
          <span class="text-slate-400">实盘扫单滑点估算</span>
          <div class="flex items-center gap-1">
            <button
              v-for="amt in [5000, 25000]"
              :key="amt"
              type="button"
              class="px-1.5 py-0.5 rounded cursor-pointer"
              :class="
                slipNotional === amt
                  ? 'bg-amber-500/25 text-amber-300'
                  : 'text-slate-400 hover:text-slate-200'
              "
              @click="slipNotional = amt"
            >
              {{ amt / 1000 }}k U
            </button>
          </div>
        </div>
        <div class="grid grid-cols-2 gap-2">
          <div class="flex items-center justify-between text-emerald-300/90">
            <span>买均价</span>
            <span>
              {{ buySlip ? fmtPrice(buySlip.vwap) : '--' }}
              <em class="not-italic text-slate-400 ml-1">({{ buySlip ? buySlip.slippage_vs_mid_bps.toFixed(2) : '--' }}bp)</em>
            </span>
          </div>
          <div class="flex items-center justify-between text-rose-300/90">
            <span>卖均价</span>
            <span>
              {{ sellSlip ? fmtPrice(sellSlip.vwap) : '--' }}
              <em class="not-italic text-slate-400 ml-1">({{ sellSlip ? sellSlip.slippage_vs_mid_bps.toFixed(2) : '--' }}bp)</em>
            </span>
          </div>
        </div>
      </div>
    </template>

    <div v-else class="flex-1 flex items-center justify-center text-xs text-slate-500">
      正在订阅东京 Rust 50 档订单簿...
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { api, type OrderBookSnapshot } from '../api/client'
import { useDashboardStore } from '../stores/dashboard'

const props = defineProps<{ symbol: string }>()
const store = useDashboardStore()

const depth = ref<number>(20)
const slipNotional = ref<number>(5000)
const book = ref<OrderBookSnapshot | null>(null)
const errorMsg = ref<string>('')
const asksEl = ref<HTMLElement | null>(null)

let ws: WebSocket | null = null
let reconnectTimer: number | null = null
let pollTimer: number | null = null
let rafId: number | null = null
let pendingBook: OrderBookSnapshot | null = null
let scrolledAsksOnce = false

const reversedAsks = computed(() => {
  if (!book.value) return []
  return [...book.value.asks].reverse()
})

const bidSharePct = computed(() => {
  if (!book.value) return 50
  const total = book.value.bid_depth_usdt_20 + book.value.ask_depth_usdt_20
  if (total <= 0) return 50
  return Math.max(5, Math.min(95, (book.value.bid_depth_usdt_20 / total) * 100))
})

const buySlip = computed(() =>
  book.value?.slippage_presets.find(
    (s) => s.side === 'buy' && Math.abs(s.target_notional_usdt - slipNotional.value) < 1,
  ),
)
const sellSlip = computed(() =>
  book.value?.slippage_presets.find(
    (s) => s.side === 'sell' && Math.abs(s.target_notional_usdt - slipNotional.value) < 1,
  ),
)

const priceDigits = computed(() => {
  const c = (book.value?.contract || `${props.symbol}_USDT`).toUpperCase()
  if (c.startsWith('BTC') || c.startsWith('ETH') || c.startsWith('SOL')) return 2
  const refPx = book.value?.mid_price || 0
  if (refPx >= 10) return 2
  if (refPx >= 1) return 3
  return 4
})

function fmtPrice(v: number): string {
  if (!v || Number.isNaN(v)) return '--'
  const digits = priceDigits.value
  return v.toLocaleString('en-US', { minimumFractionDigits: digits, maximumFractionDigits: digits })
}

function fmtSize(v: number): string {
  if (v >= 10000) return `${(v / 1000).toFixed(1)}k`
  return v.toLocaleString('en-US', { maximumFractionDigits: 0 })
}

function fmtCompactUsd(v: number): string {
  if (!v || Number.isNaN(v)) return '$0'
  if (v >= 1_000_000) return `$${(v / 1_000_000).toFixed(2)}M`
  if (v >= 1_000) return `$${(v / 1_000).toFixed(1)}k`
  return `$${v.toFixed(0)}`
}

function fmtMs(v: number | null | undefined): string {
  if (v === null || v === undefined || Number.isNaN(v)) return '--'
  return `${v.toFixed(1)}ms`
}

function cleanup() {
  if (reconnectTimer !== null) {
    window.clearTimeout(reconnectTimer)
    reconnectTimer = null
  }
  if (pollTimer !== null) {
    window.clearInterval(pollTimer)
    pollTimer = null
  }
  if (rafId !== null) {
    window.cancelAnimationFrame(rafId)
    rafId = null
  }
  pendingBook = null
  if (ws) {
    ws.onopen = null
    ws.onmessage = null
    ws.onclose = null
    ws.onerror = null
    ws.close()
    ws = null
  }
}

function scheduleBookFlush() {
  if (rafId !== null) return
  rafId = window.requestAnimationFrame(async () => {
    rafId = null
    if (!pendingBook) return
    book.value = pendingBook
    pendingBook = null
    errorMsg.value = ''
    if (!scrolledAsksOnce) {
      scrolledAsksOnce = true
      await nextTick()
      if (asksEl.value) asksEl.value.scrollTop = asksEl.value.scrollHeight
    }
  })
}

async function fetchOnce() {
  try {
    const snap = await api.orderbook(props.symbol, depth.value)
    book.value = snap
    errorMsg.value = ''
    if (!scrolledAsksOnce) {
      scrolledAsksOnce = true
      await nextTick()
      if (asksEl.value) asksEl.value.scrollTop = asksEl.value.scrollHeight
    }
  } catch (err: any) {
    errorMsg.value = err?.message || '拉取订单簿失败'
  }
}

function connect() {
  cleanup()
  scrolledAsksOnce = false
  errorMsg.value = ''

  // 先并行拉一帧 REST 快照，让盘口毫秒内出画面
  fetchOnce()

  const proto = window.location.protocol === 'https:' ? 'wss:' : 'ws:'
  const url = `${proto}//${window.location.host}/ws/orderbook/${encodeURIComponent(props.symbol)}?depth=${depth.value}&interval_ms=5`
  const sock = new WebSocket(url)
  ws = sock

  sock.onmessage = (ev) => {
    try {
      const data = JSON.parse(ev.data)
      if (data.type === 'session_kicked') {
        cleanup()
        store.handleSessionInvalidated(data)
        return
      }
      if (data.error) {
        errorMsg.value = data.detail || '订单簿流异常'
        return
      }
      pendingBook = data as OrderBookSnapshot
      scheduleBookFlush()
    } catch {
      // ignore malformed frame
    }
  }

  sock.onclose = async (ev) => {
    if (ws !== sock) return
    ws = null
    if (ev.code === 4409 || ev.code === 4401) {
      cleanup()
      const res = ev.code === 4409 ? await api.me().catch(() => null) : null
      store.handleSessionInvalidated({
        code: res?.code || (ev.code === 4409 ? 'session_kicked' : 'session_revoked'),
        detail: res?.detail,
        kicked_at: res?.kicked_at ?? null,
        kicked_ip: res?.kicked_ip ?? null,
      })
      return
    }
    reconnectTimer = window.setTimeout(() => connect(), 2500)
  }

  sock.onerror = () => {
    if (ws !== sock) return
    if (pollTimer === null) {
      pollTimer = window.setInterval(() => fetchOnce(), 1500)
    }
  }
}

function setDepth(d: number) {
  if (depth.value === d) return
  depth.value = d
  connect()
}

watch(
  () => props.symbol,
  () => {
    book.value = null
    connect()
  },
)

onMounted(() => {
  connect()
})

onBeforeUnmount(() => {
  cleanup()
})
</script>
