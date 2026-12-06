<template>
  <div class="min-h-screen flex items-center justify-center px-4 relative overflow-hidden bg-[#04050c]">
    <!-- LUMEN 微观能量网络交互式背景特效 -->
    <LumenNetworkBg :card-hovered="cardHovered" />

    <!-- LUMEN 玻璃态光晕登录卡 -->
    <div
      class="lumen-login-card relative z-20 w-full max-w-[420px] p-8"
      @mouseenter="cardHovered = true"
      @mouseleave="cardHovered = false"
    >
      <div class="flex items-center justify-between mb-6">
        <div class="flex items-center gap-3.5">
          <div class="lumen-emblem">
            <span class="lumen-emblem-monogram">P</span>
            <span class="lumen-emblem-sub">PELAGO</span>
          </div>
          <div>
            <div class="lumen-kicker">
              <span class="lumen-dot"></span>
              QUANT NODE · AUTH GATEWAY
            </div>
            <h1 class="text-xl font-light text-white tracking-[0.08em] mt-1 lumen-title-glow">
              海龟量化管理后台
            </h1>
          </div>
        </div>
      </div>

      <div class="lumen-energy-bar mb-6"><b></b></div>

      <el-alert
        v-if="errorMsg"
        :title="errorMsg"
        type="error"
        show-icon
        :closable="false"
        class="mb-4 !bg-rose-950/60 !border-rose-500/40"
      />

      <el-form @submit.prevent="handleSubmit" label-position="top" class="lumen-form">
        <el-form-item label="后台管理账号">
          <el-input
            v-model="username"
            placeholder="请输入用户名（如 admin）"
            size="large"
            autocomplete="username"
            :prefix-icon="User"
          />
        </el-form-item>

        <el-form-item label="登录密码">
          <el-input
            v-model="password"
            type="password"
            placeholder="请输入登录密码"
            size="large"
            show-password
            autocomplete="current-password"
            :prefix-icon="Lock"
            @keyup.enter="handleSubmit"
          />
        </el-form-item>

        <button
          type="submit"
          class="lumen-submit-btn mt-2"
          :disabled="submitting"
        >
          <span v-if="submitting">正在校验身份与权限矩阵...</span>
          <span v-else>接入量子控制台</span>
        </button>
      </el-form>

      <div class="mt-6 pt-4 border-t border-white/10 flex items-center justify-between text-[11px] text-slate-300/60 tracking-wider">
        <span>PostgreSQL RBAC · scrypt</span>
        <span class="text-cyan-300/90 num-mono">DRY-RUN LOCK</span>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { ref } from 'vue'
import { Lock, User } from '@element-plus/icons-vue'
import LumenNetworkBg from '../components/LumenNetworkBg.vue'
import { useDashboardStore } from '../stores/dashboard'

const store = useDashboardStore()
const username = ref('admin')
const password = ref('')
const submitting = ref(false)
const errorMsg = ref('')
const cardHovered = ref(false)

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

<style scoped>
.lumen-login-card {
  --c: 88, 240, 255;
  border-radius: 20px;
  background: linear-gradient(
    140deg,
    rgba(255, 255, 255, 0.09),
    rgba(10, 14, 34, 0.42) 58%,
    rgba(var(--c), 0.06)
  );
  border: 1px solid rgba(255, 255, 255, 0.14);
  -webkit-backdrop-filter: blur(22px) saturate(170%);
  backdrop-filter: blur(22px) saturate(170%);
  box-shadow:
    0 24px 60px -22px rgba(0, 0, 0, 0.8),
    0 0 44px -16px rgba(var(--c), 0.65),
    inset 0 1px 0 rgba(255, 255, 255, 0.22);
  animation: cardFloatIn 0.8s cubic-bezier(0.16, 1, 0.3, 1) forwards;
}

@keyframes cardFloatIn {
  from {
    opacity: 0;
    transform: translateY(14px) scale(0.975);
  }
  to {
    opacity: 1;
    transform: none;
  }
}

.lumen-emblem {
  width: 46px;
  height: 46px;
  border-radius: 13px;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 1px;
  background: linear-gradient(145deg, rgba(255, 255, 255, 0.08), rgba(96, 240, 255, 0.05) 65%, rgba(156, 112, 255, 0.08));
  border: 1px solid rgba(180, 224, 255, 0.2);
  box-shadow:
    0 8px 20px -12px rgba(0, 0, 0, 0.65),
    0 0 18px -8px rgba(96, 240, 255, 0.35),
    inset 0 1px 0 rgba(255, 255, 255, 0.16);
  flex-shrink: 0;
}

.lumen-emblem-monogram {
  font-size: 18px;
  font-weight: 200;
  line-height: 1;
  color: rgba(236, 247, 255, 0.94);
  text-shadow:
    0 0 14px rgba(96, 240, 255, 0.55),
    0 0 26px rgba(156, 112, 255, 0.3);
}

.lumen-emblem-sub {
  font-size: 6.5px;
  font-weight: 300;
  line-height: 1;
  letter-spacing: 0.16em;
  padding-left: 0.16em;
  color: rgba(186, 224, 255, 0.62);
}

.lumen-kicker {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 9px;
  letter-spacing: 0.28em;
  color: rgba(215, 232, 255, 0.62);
  text-transform: uppercase;
}

.lumen-dot {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: rgb(96, 240, 255);
  box-shadow: 0 0 10px 2px rgba(96, 240, 255, 0.9);
  animation: dotPulse 2.4s ease-in-out infinite;
}

@keyframes dotPulse {
  50% {
    transform: scale(1.65);
    opacity: 0.5;
  }
}

.lumen-title-glow {
  text-shadow: 0 0 24px rgba(96, 240, 255, 0.55), 0 0 48px rgba(156, 112, 255, 0.35);
}

.lumen-energy-bar {
  height: 2px;
  border-radius: 2px;
  background: rgba(255, 255, 255, 0.1);
  overflow: hidden;
}

.lumen-energy-bar b {
  display: block;
  width: 68%;
  height: 100%;
  background: linear-gradient(90deg, rgba(156, 112, 255, 0.25), rgb(96, 240, 255), #ffffff);
  box-shadow: 0 0 12px rgb(96, 240, 255);
  animation: barGlide 3.4s ease-in-out infinite alternate;
}

@keyframes barGlide {
  from {
    width: 38%;
    opacity: 0.7;
  }
  to {
    width: 86%;
    opacity: 1;
  }
}

.lumen-form :deep(.el-form-item__label) {
  color: rgba(215, 232, 255, 0.72);
  font-size: 12px;
  letter-spacing: 0.08em;
}

.lumen-form :deep(.el-input__wrapper) {
  background: rgba(6, 10, 24, 0.52);
  box-shadow: 0 0 0 1px rgba(180, 210, 255, 0.16) inset;
  border-radius: 12px;
  transition: box-shadow 0.25s ease, background-color 0.25s ease;
}

.lumen-form :deep(input:-webkit-autofill),
.lumen-form :deep(input:-webkit-autofill:hover),
.lumen-form :deep(input:-webkit-autofill:focus) {
  -webkit-text-fill-color: #eef6ff !important;
  -webkit-box-shadow: 0 0 0 1000px rgba(8, 12, 28, 0.92) inset !important;
  transition: background-color 9999s ease-in-out 0s;
}

.lumen-form :deep(.el-input__wrapper:hover) {
  box-shadow: 0 0 0 1px rgba(96, 240, 255, 0.45) inset;
}

.lumen-form :deep(.el-input__wrapper.is-focus) {
  background: rgba(10, 16, 34, 0.82);
  box-shadow:
    0 0 0 1px rgba(96, 240, 255, 0.85) inset,
    0 0 18px -4px rgba(96, 240, 255, 0.45);
}

.lumen-submit-btn {
  width: 100%;
  height: 44px;
  border-radius: 12px;
  border: 1px solid rgba(96, 240, 255, 0.45);
  background: linear-gradient(120deg, rgba(56, 189, 248, 0.34), rgba(156, 112, 255, 0.38));
  color: #f4faff;
  font-size: 14px;
  font-weight: 500;
  letter-spacing: 0.16em;
  cursor: pointer;
  box-shadow:
    0 10px 30px -10px rgba(96, 240, 255, 0.5),
    inset 0 1px 0 rgba(255, 255, 255, 0.25);
  transition: transform 0.2s ease, box-shadow 0.25s ease, background 0.25s ease;
}

.lumen-submit-btn:hover:not(:disabled) {
  transform: translateY(-1px);
  background: linear-gradient(120deg, rgba(56, 189, 248, 0.48), rgba(156, 112, 255, 0.52));
  box-shadow:
    0 14px 36px -8px rgba(96, 240, 255, 0.68),
    0 0 24px -6px rgba(156, 112, 255, 0.6),
    inset 0 1px 0 rgba(255, 255, 255, 0.35);
}

.lumen-submit-btn:disabled {
  opacity: 0.65;
  cursor: not-allowed;
}
</style>
