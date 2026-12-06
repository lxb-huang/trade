<template>
  <div v-if="!store.checkedAuth" class="min-h-screen flex items-center justify-center bg-[#04050c] text-slate-400 text-sm">
    正在验证会话...
  </div>

  <LoginView v-else-if="!store.authenticated" />

  <DashboardShell v-else />
</template>

<script setup lang="ts">
import { defineAsyncComponent, onMounted } from 'vue'
import { useDashboardStore } from './stores/dashboard'
import { ensureElementPlus } from './plugins/elementPlus'
import LoginView from './views/LoginView.vue'

// 仅在登录进入控制台后按需加载 Element Plus 与管理壳，首屏登录页仅需 ~55 KB 瞬开
const DashboardShell = defineAsyncComponent(async () => {
  const [, mod] = await Promise.all([ensureElementPlus(), import('./views/DashboardShell.vue')])
  return mod
})

const store = useDashboardStore()

onMounted(async () => {
  await store.checkSession()
  if (store.authenticated && store.hasPermission('overview:view')) {
    // 与 DashboardShell / Element Plus 懒加载完全并行拉取总览数据与建立 WS，彻底消除串行等待
    store.fetchOverview().catch(() => {})
    store.connectWs()
  } else if (store.authenticated) {
    store.connectSessionWs()
  } else if (!store.authenticated) {
    // 登录页渲染完成后，静默预热控制台与 Element Plus，输入密码点击登录即可秒进
    window.setTimeout(() => {
      ensureElementPlus().catch(() => {})
      import('./views/DashboardShell.vue').catch(() => {})
    }, 600)
  }
})
</script>
