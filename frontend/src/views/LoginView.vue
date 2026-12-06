<template>
  <div class="min-h-screen flex items-center justify-center px-4 relative overflow-hidden bg-[#04050c]">
    <!-- LUMEN 微观能量网络交互式背景特效 -->
    <LumenNetworkBg :card-hovered="cardHovered" />

    <!-- LUMEN 玻璃态光晕登录卡（纯原生轻量组件，首屏不阻塞加载 Element Plus） -->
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

      <div
        v-if="store.sessionNotice"
        class="mb-4 px-3.5 py-2.5 rounded-lg bg-amber-950/60 border border-amber-500/45 text-amber-200 text-xs flex items-start gap-2"
      >
        <svg class="w-4 h-4 shrink-0 text-amber-400 mt-0.5" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
          <path d="M10.29 3.86L1.82 18a2 2 0 0 0 1.71 3h16.94a2 2 0 0 0 1.71-3L13.71 3.86a2 2 0 0 0-3.42 0z" />
          <line x1="12" y1="9" x2="12" y2="13" />
          <line x1="12" y1="17" x2="12.01" y2="17" />
        </svg>
        <div class="flex-1 leading-5">
          <div class="font-medium text-amber-100">
            {{ store.sessionNotice.code === 'session_kicked' ? '异地登录下线通知' : '会话失效提示' }}
          </div>
          <div class="mt-0.5 text-amber-200/90">{{ store.sessionNotice.detail }}</div>
        </div>
        <button
          type="button"
          class="text-amber-300/70 hover:text-amber-100 text-xs px-1"
          @click="store.clearSessionNotice()"
        >
          ×
        </button>
      </div>

      <div
        v-if="errorMsg"
        class="mb-4 px-3.5 py-2.5 rounded-lg bg-rose-950/60 border border-rose-500/40 text-rose-300 text-xs flex items-center gap-2"
      >
        <svg class="w-4 h-4 shrink-0 text-rose-400" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
          <circle cx="12" cy="12" r="10" />
          <line x1="12" y1="8" x2="12" y2="12" />
          <line x1="12" y1="16" x2="12.01" y2="16" />
        </svg>
        <span>{{ errorMsg }}</span>
      </div>

      <form @submit.prevent="handleSubmit" class="space-y-4">
        <div>
          <label class="block text-xs tracking-[0.08em] text-[rgba(215,232,255,0.72)] mb-2">后台管理账号</label>
          <div class="lumen-input-box">
            <svg class="w-4 h-4 text-slate-400 shrink-0" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8">
              <path d="M20 21v-2a4 4 0 0 0-4-4H8a4 4 0 0 0-4 4v2" />
              <circle cx="12" cy="7" r="4" />
            </svg>
            <input
              v-model="username"
              type="text"
              placeholder="请输入用户名（如 admin）"
              autocomplete="username"
              class="lumen-native-input"
            />
          </div>
        </div>

        <div>
          <label class="block text-xs tracking-[0.08em] text-[rgba(215,232,255,0.72)] mb-2">登录密码</label>
          <div class="lumen-input-box">
            <svg class="w-4 h-4 text-slate-400 shrink-0" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8">
              <rect x="3" y="11" width="18" height="11" rx="2" ry="2" />
              <path d="M7 11V7a5 5 0 0 1 10 0v4" />
            </svg>
            <input
              v-model="password"
              :type="showPwd ? 'text' : 'password'"
              placeholder="请输入登录密码"
              autocomplete="current-password"
              class="lumen-native-input"
              @keyup.enter="handleSubmit"
            />
            <button
              type="button"
              tabindex="-1"
              class="text-slate-400 hover:text-cyan-300 transition-colors p-1"
              @click="showPwd = !showPwd"
            >
              <svg v-if="!showPwd" class="w-4 h-4" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8">
                <path d="M1 12s4-8 11-8 11 8 11 8-4 8-11 8-11-8-11-8z" />
                <circle cx="12" cy="12" r="3" />
              </svg>
              <svg v-else class="w-4 h-4" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8">
                <path d="M17.94 17.94A10.07 10.07 0 0 1 12 20c-7 0-11-8-11-8a18.45 18.45 0 0 1 5.06-5.94M9.9 4.24A9.12 9.12 0 0 1 12 4c7 0 11 8 11 8a18.5 18.5 0 0 1-2.16 3.19m-6.72-1.07a3 3 0 1 1-4.24-4.24" />
                <line x1="1" y1="1" x2="23" y2="23" />
              </svg>
            </button>
          </div>
        </div>

        <button
          type="submit"
          class="lumen-submit-btn mt-2"
          :disabled="submitting"
        >
          <span v-if="submitting">正在校验身份与权限矩阵...</span>
          <span v-else>接入量子控制台</span>
        </button>
      </form>

      <div class="mt-6 pt-4 border-t border-white/10 flex items-center justify-between text-[11px] text-slate-300/60 tracking-wider">
        <span>PostgreSQL RBAC · scrypt</span>
        <span class="text-cyan-300/90 num-mono">DRY-RUN LOCK</span>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { ref } from 'vue'
import LumenNetworkBg from '../components/LumenNetworkBg.vue'
import { useDashboardStore } from '../stores/dashboard'

const store = useDashboardStore()
const username = ref('admin')
const password = ref('')
const showPwd = ref(false)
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

.lumen-input-box {
  display: flex;
  align-items: center;
  gap: 10px;
  height: 42px;
  padding: 0 12px;
  background: rgba(6, 10, 24, 0.52);
  box-shadow: 0 0 0 1px rgba(180, 210, 255, 0.16) inset;
  border-radius: 12px;
  transition: box-shadow 0.25s ease, background-color 0.25s ease;
}

.lumen-input-box:hover {
  box-shadow: 0 0 0 1px rgba(96, 240, 255, 0.45) inset;
}

.lumen-input-box:focus-within {
  background: rgba(10, 16, 34, 0.82);
  box-shadow:
    0 0 0 1px rgba(96, 240, 255, 0.85) inset,
    0 0 18px -4px rgba(96, 240, 255, 0.45);
}

.lumen-native-input {
  flex: 1;
  min-width: 0;
  background: transparent;
  border: none;
  outline: none;
  color: #eef6ff;
  font-size: 14px;
}

.lumen-native-input::placeholder {
  color: rgba(148, 163, 184, 0.65);
}

.lumen-native-input:-webkit-autofill,
.lumen-native-input:-webkit-autofill:hover,
.lumen-native-input:-webkit-autofill:focus {
  -webkit-text-fill-color: #eef6ff !important;
  -webkit-box-shadow: 0 0 0 1000px rgba(8, 12, 28, 0.92) inset !important;
  transition: background-color 9999s ease-in-out 0s;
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
