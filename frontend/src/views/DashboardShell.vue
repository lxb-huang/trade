<template>
  <div class="min-h-screen flex bg-[#090d16] text-slate-100">
    <!-- 左侧导航栏 -->
    <aside class="w-60 shrink-0 border-r border-slate-800/80 bg-[#0c1220] flex flex-col">
      <div class="px-5 py-5 border-b border-slate-800/80 flex items-center gap-3">
        <div
          class="w-9 h-9 rounded-lg bg-slate-800/60 border border-emerald-400/25 flex flex-col items-center justify-center shrink-0"
          style="box-shadow: inset 0 1px 0 rgba(255, 255, 255, 0.08)"
        >
          <span class="text-sm font-light leading-none text-emerald-200" style="text-shadow: 0 0 10px rgba(52, 211, 153, 0.45)">P</span>
          <span class="text-[5.5px] font-light tracking-[0.12em] pl-[0.12em] leading-none text-slate-400 mt-0.5">PELAGO</span>
        </div>
        <div class="min-w-0">
          <div class="font-semibold text-sm text-slate-100 truncate">海龟量化控制台</div>
          <div class="text-[11px] text-emerald-400/90 num-mono">Gate 4h · DRY-RUN</div>
        </div>
      </div>

      <nav class="flex-1 p-3 space-y-1">
        <button
          v-for="item in visibleNavItems"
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
          <span class="flex-1 truncate">{{ item.label }}</span>
          <span
            v-if="item.badge"
            class="px-1.5 py-0.5 rounded text-[10px] font-semibold num-mono bg-emerald-500/20 text-emerald-300 border border-emerald-500/30"
          >
            {{ item.badge }}
          </span>
        </button>

        <div v-if="visibleNavItems.length === 0" class="px-3 py-4 text-xs text-slate-500 text-center">
          暂无可访问模块
        </div>
      </nav>

      <div class="p-4 border-t border-slate-800/80 space-y-2 text-xs">
        <template v-if="canViewOverview">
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
        </template>

        <div class="pt-1.5 border-t border-slate-800/60 space-y-1.5">
          <div class="flex items-center justify-between gap-2">
            <div class="min-w-0">
              <div class="text-slate-200 font-medium truncate">
                {{ store.currentUser?.display_name || store.username }}
              </div>
              <div class="text-[10px] text-slate-500 truncate">
                {{ store.currentUser?.role_label || '后台用户' }} · {{ store.username }}
              </div>
            </div>
            <div class="flex items-center gap-1 shrink-0">
              <el-button link type="info" size="small" @click="openSelfPwdDialog">改密</el-button>
              <el-button link type="danger" size="small" @click="store.logout()">退出</el-button>
            </div>
          </div>
        </div>
      </div>
    </aside>

    <!-- 主内容区 -->
    <main class="flex-1 min-w-0 flex flex-col">
      <header class="h-14 px-6 border-b border-slate-800/80 bg-[#0b101d]/90 backdrop-blur flex items-center justify-between">
        <div class="flex items-center gap-3">
          <h1 class="text-base font-semibold text-slate-100">{{ currentTitle }}</h1>
          <span v-if="canViewOverview && store.overview" class="text-xs px-2 py-0.5 rounded bg-slate-800 text-slate-300 num-mono">
            {{ store.overview.config_summary.strategy }}
          </span>
        </div>
        <div class="flex items-center gap-4 text-xs text-slate-400 num-mono">
          <template v-if="canViewOverview && store.overview">
            <span>
              总净值：<b class="text-slate-100">{{ formatNumber(store.overview.portfolio.estimated_equity) }} USDT</b>
            </span>
            <span :class="store.overview.portfolio.unrealized_net >= 0 ? 'text-emerald-400' : 'text-rose-400'">
              浮盈 {{ formatSigned(store.overview.portfolio.unrealized_net) }}
            </span>
          </template>
          <span v-else class="px-2 py-0.5 rounded bg-slate-800/80 text-slate-300">
            {{ store.currentUser?.role_label || '已登录' }}
          </span>
        </div>
      </header>

      <div class="flex-1 p-6 overflow-auto">
        <div
          v-if="visibleNavItems.length === 0"
          class="terminal-card max-w-lg mx-auto mt-16 p-8 text-center space-y-3"
        >
          <div class="text-base font-semibold text-slate-100">当前账号暂未分配任何模块权限</div>
          <p class="text-xs text-slate-400 leading-6">
            您已成功登录（账号：<span class="text-slate-200 num-mono">{{ store.username }}</span>），但尚未被授予任何功能模块的查看权限。
            请联系超级管理员在【用户与权限管理】中为您分配对应模块及按钮权限。
          </p>
          <div class="pt-2">
            <el-button size="small" @click="store.checkSession()">重新刷新权限</el-button>
            <el-button size="small" type="danger" plain @click="store.logout()">退出登录</el-button>
          </div>
        </div>

        <template v-else-if="activeTab === 'overview'">
          <div v-if="!store.overview" class="py-20 text-center text-slate-400 text-sm">正在加载实时账户与行情数据...</div>
          <OverviewView v-else @inspect-chart="openChart" />
        </template>
        <ChartsView v-else-if="activeTab === 'charts'" :initial-symbol="chartSymbol" />
        <BacktestView v-else-if="activeTab === 'backtest'" />
        <SettingsView v-else-if="activeTab === 'settings'" />
        <LogsView v-else-if="activeTab === 'logs'" />
        <UsersView v-else-if="activeTab === 'users'" />
        <ShortSwingView v-else-if="activeTab === 'short_swing' && store.hasPermission('short_swing:view')" />
      </div>
    </main>

    <!-- 快捷修改本人密码弹窗（任何已登录用户均可用） -->
    <el-dialog v-model="selfPwdOpen" title="修改当前账号登录密码" width="420px">
      <el-form :model="selfPwdForm" label-position="top" size="small">
        <el-form-item label="当前密码">
          <el-input v-model="selfPwdForm.old_password" type="password" show-password placeholder="输入当前密码" />
        </el-form-item>
        <el-form-item label="新密码（至少 8 位）">
          <el-input v-model="selfPwdForm.new_password" type="password" show-password placeholder="输入新密码" />
        </el-form-item>
        <el-form-item label="确认新密码">
          <el-input v-model="selfPwdForm.confirm_password" type="password" show-password placeholder="再次输入新密码" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="selfPwdOpen = false">取消</el-button>
        <el-button type="primary" :loading="savingSelfPwd" @click="submitSelfPwd">确认更新</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<script setup lang="ts">
import { computed, defineAsyncComponent, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import { DataAnalysis, Document, Lightning, Monitor, Setting, TrendCharts, UserFilled } from '@element-plus/icons-vue'
import { ElMessage } from 'element-plus'
import { api, formatNumber, formatSigned } from '../api/client'
import { useDashboardStore } from '../stores/dashboard'

const OverviewView = defineAsyncComponent(() => import('./OverviewView.vue'))
const ChartsView = defineAsyncComponent(() => import('./ChartsView.vue'))
const BacktestView = defineAsyncComponent(() => import('./BacktestView.vue'))
const SettingsView = defineAsyncComponent(() => import('./SettingsView.vue'))
const LogsView = defineAsyncComponent(() => import('./LogsView.vue'))
const UsersView = defineAsyncComponent(() => import('./UsersView.vue'))
const ShortSwingView = defineAsyncComponent(() => import('./ShortSwingView.vue'))

const store = useDashboardStore()
const activeTab = ref('overview')
const chartSymbol = ref('BTC')

const allNavItems: { key: string; label: string; icon: any; permission: string; badge?: string }[] = [
  { key: 'overview', label: '实时总览大盘', icon: Monitor, permission: 'overview:view' },
  { key: 'charts', label: 'K 线与 330/60 通道', icon: TrendCharts, permission: 'charts:view' },
  { key: 'backtest', label: '成交与回测对比', icon: DataAnalysis, permission: 'backtest:view' },
  { key: 'settings', label: '引擎控制与配置', icon: Setting, permission: 'settings:view' },
  { key: 'logs', label: '实时运行日志', icon: Document, permission: 'logs:view' },
  { key: 'users', label: '用户与权限管理', icon: UserFilled, permission: 'users:view' },
  { key: 'short_swing', label: '短线波段控制台', icon: Lightning, permission: 'short_swing:view', badge: 'V3 / V4' },
]

const visibleNavItems = computed(() =>
  allNavItems.filter((item) => store.hasPermission(item.permission)),
)

const canViewOverview = computed(() => store.hasPermission('overview:view'))

const currentTitle = computed(
  () => visibleNavItems.value.find((i) => i.key === activeTab.value)?.label || '控制台',
)

watch(
  visibleNavItems,
  (items) => {
    if (items.length === 0) {
      activeTab.value = ''
      return
    }
    if (!items.some((i) => i.key === activeTab.value)) {
      activeTab.value = items[0].key
    }
  },
  { immediate: true },
)

function openChart(symbol: string) {
  if (!store.hasPermission('charts:view')) return
  chartSymbol.value = symbol
  activeTab.value = 'charts'
}

const selfPwdOpen = ref(false)
const savingSelfPwd = ref(false)
const selfPwdForm = reactive({ old_password: '', new_password: '', confirm_password: '' })

function openSelfPwdDialog() {
  selfPwdForm.old_password = ''
  selfPwdForm.new_password = ''
  selfPwdForm.confirm_password = ''
  selfPwdOpen.value = true
}

async function submitSelfPwd() {
  if (!selfPwdForm.old_password || !selfPwdForm.new_password) {
    ElMessage.warning('请填写当前密码与新密码')
    return
  }
  if (selfPwdForm.new_password !== selfPwdForm.confirm_password) {
    ElMessage.warning('两次输入的新密码不一致')
    return
  }
  savingSelfPwd.value = true
  try {
    await api.changePassword(selfPwdForm.old_password, selfPwdForm.new_password)
    selfPwdOpen.value = false
    ElMessage.success('密码已更新，当前会话已自动刷新')
  } catch (err: any) {
    ElMessage.error(err?.message || '修改密码失败')
  } finally {
    savingSelfPwd.value = false
  }
}

onMounted(() => {
  if (store.authenticated && store.hasPermission('overview:view')) {
    if (!store.overview) {
      store.fetchOverview().catch(() => {})
    }
    store.connectWs()
  }
})

onBeforeUnmount(() => {
  store.disconnectWs()
})
</script>
