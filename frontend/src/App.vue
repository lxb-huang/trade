<template>
  <div v-if="!store.checkedAuth" class="min-h-screen flex items-center justify-center bg-[#090d16] text-slate-400">
    正在验证会话...
  </div>

  <LoginView v-else-if="!store.authenticated" />

  <div v-else class="min-h-screen flex bg-[#090d16] text-slate-100">
    <!-- 左侧导航栏 -->
    <aside class="w-60 shrink-0 border-r border-slate-800/80 bg-[#0c1220] flex flex-col">
      <div class="px-5 py-5 border-b border-slate-800/80 flex items-center gap-3">
        <div class="w-9 h-9 rounded-lg bg-emerald-500/15 border border-emerald-500/40 flex items-center justify-center text-emerald-400 font-bold num-mono">
          P5
        </div>
        <div>
          <div class="font-semibold text-sm text-slate-100">海龟量化控制台</div>
          <div class="text-[11px] text-emerald-400/90 num-mono">Gate 4h · DRY-RUN</div>
        </div>
      </div>

      <nav class="flex-1 p-3 space-y-1">
        <button
          v-for="item in navItems"
          :key="item.key"
          class="w-full flex items-center gap-3 px-3.5 py-2.5 rounded-lg text-sm transition-colors text-left"
          :class="
            activeTab === item.key
              ? 'bg-emerald-500/15 text-emerald-300 border border-emerald-500/30 font-medium'
              : 'text-slate-400 hover:bg-slate-800/60 hover:text-slate-200 border border-transparent'
          "
          @click="activeTab = item.key"
        >
          <el-icon :size="16"><component :is="item.icon" /></el-icon>
          <span>{{ item.label }}</span>
        </button>
      </nav>

      <div class="p-4 border-t border-slate-800/80 space-y-2 text-xs">
        <div class="flex items-center justify-between text-slate-400">
          <span>{{ store.directStream.connected ? 'Gate 直连流' : 'Gate 行情流' }}</span>
          <span
            class="flex items-center gap-1.5 num-mono"
            :class="
              store.directStream.connected || (store.wsConnected && store.overview?.market.stream?.gate_ws_connected)
                ? 'text-emerald-400'
                : 'text-amber-400'
            "
          >
            <span
              class="w-2 h-2 rounded-full"
              :class="
                store.directStream.connected || (store.wsConnected && store.overview?.market.stream?.gate_ws_connected)
                  ? 'bg-emerald-400 animate-pulse'
                  : 'bg-amber-400'
              "
            ></span>
            <template v-if="store.directStream.connected">
              {{
                store.directStream.avgGapMs != null
                  ? `${store.directStream.avgGapMs}ms/帧`
                  : '60fps LIVE'
              }}
            </template>
            <template v-else-if="store.wsConnected && store.overview?.market.stream?.gate_ws_connected">
              {{ store.overview?.market.stream?.latency_ms != null ? `LIVE ${store.overview.market.stream.latency_ms}ms` : 'WS LIVE' }}
            </template>
            <template v-else>重连中</template>
          </span>
        </div>
        <div v-if="store.directStream.connected" class="flex items-center justify-between text-[11px] text-slate-500 num-mono">
          <span>{{ store.directStream.ticksPerSec }} tick/s · 链路 {{ store.directStream.oneWayMs ?? '--' }}ms</span>
          <span>{{ store.directStream.updatedAt || '--:--:--.---' }}</span>
        </div>
        <div v-else-if="store.overview?.market.updated_at" class="flex items-center justify-between text-[11px] text-slate-500 num-mono">
          <span>Tick #{{ store.overview.market.stream?.tick_count ?? 0 }}</span>
          <span>{{ store.overview.market.updated_at.slice(11) }}</span>
        </div>
        <div class="flex items-center justify-between pt-1">
          <span class="text-slate-300 truncate">管理员：{{ store.username }}</span>
          <el-button link type="danger" size="small" @click="store.logout()">退出</el-button>
        </div>
      </div>
    </aside>

    <!-- 主内容区 -->
    <main class="flex-1 min-w-0 flex flex-col">
      <header class="h-14 px-6 border-b border-slate-800/80 bg-[#0b101d]/90 backdrop-blur flex items-center justify-between">
        <div class="flex items-center gap-3">
          <h1 class="text-base font-semibold text-slate-100">{{ currentTitle }}</h1>
          <span v-if="store.overview" class="text-xs px-2 py-0.5 rounded bg-slate-800 text-slate-300 num-mono">
            {{ store.overview.config_summary.strategy }}
          </span>
        </div>
        <div class="flex items-center gap-4 text-xs text-slate-400 num-mono">
          <span v-if="store.overview">
            总净值：<b class="text-slate-100">{{ formatNumber(store.overview.portfolio.estimated_equity) }} USDT</b>
          </span>
          <span v-if="store.overview" :class="store.overview.portfolio.unrealized_net >= 0 ? 'text-emerald-400' : 'text-rose-400'">
            浮盈 {{ formatSigned(store.overview.portfolio.unrealized_net) }}
          </span>
        </div>
      </header>

      <div class="flex-1 p-6 overflow-auto">
        <div v-if="!store.overview" class="py-20 text-center text-slate-400 text-sm">正在加载实时账户与行情数据...</div>
        <template v-else>
          <OverviewView v-if="activeTab === 'overview'" @inspect-chart="openChart" />
          <ChartsView v-else-if="activeTab === 'charts'" :initial-symbol="chartSymbol" />
          <BacktestView v-else-if="activeTab === 'backtest'" />
          <SettingsView v-else-if="activeTab === 'settings'" />
          <LogsView v-else-if="activeTab === 'logs'" />
        </template>
      </div>
    </main>
  </div>
</template>

<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { DataAnalysis, Document, Monitor, Setting, TrendCharts } from '@element-plus/icons-vue'
import { formatNumber, formatSigned } from './api/client'
import { useDashboardStore } from './stores/dashboard'
import LoginView from './views/LoginView.vue'
import OverviewView from './views/OverviewView.vue'
import ChartsView from './views/ChartsView.vue'
import BacktestView from './views/BacktestView.vue'
import SettingsView from './views/SettingsView.vue'
import LogsView from './views/LogsView.vue'

const store = useDashboardStore()
const activeTab = ref('overview')
const chartSymbol = ref('BTC')

const navItems = [
  { key: 'overview', label: '实时总览大盘', icon: Monitor },
  { key: 'charts', label: 'K 线与 330/60 通道', icon: TrendCharts },
  { key: 'backtest', label: '成交与回测对比', icon: DataAnalysis },
  { key: 'settings', label: '引擎控制与配置', icon: Setting },
  { key: 'logs', label: '实时运行日志', icon: Document },
]

const currentTitle = computed(() => navItems.find((i) => i.key === activeTab.value)?.label || '控制台')

function openChart(symbol: string) {
  chartSymbol.value = symbol
  activeTab.value = 'charts'
}

onMounted(async () => {
  await store.checkSession()
  if (store.authenticated) {
    await store.fetchOverview()
    store.connectWs()
  }
})

onBeforeUnmount(() => {
  store.disconnectWs()
})
</script>
