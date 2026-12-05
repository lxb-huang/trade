<template>
  <div class="min-h-screen flex items-center justify-center bg-[#090d16] px-4 relative overflow-hidden">
    <div class="pointer-events-none absolute inset-0 bg-[radial-gradient(circle_at_25%_20%,rgba(16,185,129,0.12),transparent_42%),radial-gradient(circle_at_80%_75%,rgba(59,130,246,0.10),transparent_45%)]"></div>

    <div class="terminal-card relative z-10 w-full max-w-md p-8">
      <div class="flex items-center gap-3 mb-6">
        <div class="w-11 h-11 rounded-xl bg-emerald-500/15 border border-emerald-500/40 flex items-center justify-center text-emerald-400 font-bold text-lg num-mono">
          P5
        </div>
        <div>
          <h1 class="text-xl font-semibold text-slate-100 tracking-tight">海龟量化管理后台</h1>
          <p class="text-xs text-slate-400">Rust + Freqtrade 永续逐仓监控终端</p>
        </div>
      </div>

      <el-alert
        v-if="errorMsg"
        :title="errorMsg"
        type="error"
        show-icon
        :closable="false"
        class="mb-4"
      />

      <el-form @submit.prevent="handleSubmit" label-position="top">
        <el-form-item label="管理员账号">
          <el-input
            v-model="username"
            placeholder="请输入账号（默认 admin）"
            size="large"
            autocomplete="username"
            :prefix-icon="User"
          />
        </el-form-item>

        <el-form-item label="登录密码">
          <el-input
            v-model="password"
            type="password"
            placeholder="请输入密码"
            size="large"
            show-password
            autocomplete="current-password"
            :prefix-icon="Lock"
            @keyup.enter="handleSubmit"
          />
        </el-form-item>

        <el-button
          type="primary"
          size="large"
          class="w-full mt-2 !font-semibold"
          :loading="submitting"
          @click="handleSubmit"
        >
          安全登录控制台
        </el-button>
      </el-form>

      <div class="mt-6 pt-4 border-t border-slate-800/80 flex items-center justify-between text-xs text-slate-500">
        <span>scrypt 哈希 · HttpOnly 签名会话</span>
        <span class="text-emerald-400/90">DRY-RUN 安全锁</span>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { ref } from 'vue'
import { Lock, User } from '@element-plus/icons-vue'
import { useDashboardStore } from '../stores/dashboard'

const store = useDashboardStore()
const username = ref('admin')
const password = ref('')
const submitting = ref(false)
const errorMsg = ref('')

async function handleSubmit() {
  if (!username.value.trim() || !password.value) {
    errorMsg.value = '请输入账号和密码'
    return
  }
  submitting.value = true
  errorMsg.value = ''
  try {
    await store.login(username.value.trim(), password.value)
  } catch (err: any) {
    errorMsg.value = err?.message || '登录失败'
  } finally {
    submitting.value = false
  }
}
</script>
