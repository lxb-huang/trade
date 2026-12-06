<template>
  <div class="space-y-5">
    <!-- 服务进程控制卡片 -->
    <div class="grid grid-cols-1 lg:grid-cols-2 gap-4">
      <div class="terminal-card p-5">
        <div class="flex items-center justify-between mb-3">
          <div>
            <h3 class="text-base font-semibold text-slate-100">P5 模拟交易引擎 (Freqtrade)</h3>
            <p class="text-xs text-slate-400 mt-0.5 num-mono">
              PID: {{ services?.bot.pids.join(', ') || '未运行' }} · 警告 {{ services?.bot.warning_count || 0 }} · 错误 {{ services?.bot.error_count || 0 }}
            </p>
          </div>
          <el-tag :type="services?.bot.running ? 'success' : 'danger'" effect="dark">
            {{ services?.bot.running ? 'RUNNING' : 'STOPPED' }}
          </el-tag>
        </div>
        <div class="text-xs text-slate-400 num-mono bg-slate-900/70 rounded p-2.5 mb-4 truncate">
          {{ services?.bot.latest_heartbeat || '暂无心跳记录' }}
        </div>
        <div v-if="canControlService" class="flex flex-wrap gap-2">
          <el-button type="success" size="small" :disabled="services?.bot.running" :loading="busy === 'bot-start'" @click="control('bot', 'start')">启动引擎</el-button>
          <el-button type="warning" size="small" :disabled="!services?.bot.running" :loading="busy === 'bot-restart'" @click="control('bot', 'restart')">安全重启</el-button>
          <el-button type="danger" size="small" :disabled="!services?.bot.running" :loading="busy === 'bot-stop'" @click="control('bot', 'stop')">停止引擎</el-button>
        </div>
        <div v-else class="text-[11px] text-slate-500">当前账号仅可查看引擎运行状态，无启停控制权限。</div>
      </div>

      <div class="terminal-card p-5">
        <div class="flex items-center justify-between mb-3">
          <div>
            <h3 class="text-base font-semibold text-slate-100">163 SMTP 邮件监控守护进程</h3>
            <p class="text-xs text-slate-400 mt-0.5 num-mono">
              {{ smtpInfo?.smtp_user || '--' }} → {{ smtpInfo?.mail_to || '--' }} ({{ smtpInfo?.smtp_host }}:{{ smtpInfo?.smtp_port }})
            </p>
          </div>
          <el-tag :type="services?.monitor.running ? 'success' : 'warning'" effect="dark">
            {{ services?.monitor.running ? 'RUNNING' : 'STOPPED' }}
          </el-tag>
        </div>
        <div class="text-xs text-slate-400 num-mono bg-slate-900/70 rounded p-2.5 mb-4 truncate">
          {{ services?.monitor.latest_sent || '暂无发信记录' }}
        </div>
        <div v-if="canControlService || canSendTestEmail" class="flex flex-wrap items-center gap-2">
          <template v-if="canControlService">
            <el-button type="success" size="small" :disabled="services?.monitor.running" :loading="busy === 'monitor-start'" @click="control('monitor', 'start')">启动监控</el-button>
            <el-button type="warning" size="small" :disabled="!services?.monitor.running" :loading="busy === 'monitor-restart'" @click="control('monitor', 'restart')">重启监控</el-button>
            <el-button type="danger" size="small" :disabled="!services?.monitor.running" :loading="busy === 'monitor-stop'" @click="control('monitor', 'stop')">停止监控</el-button>
          </template>
          <el-button v-if="canSendTestEmail" type="primary" plain size="small" :loading="sendingMail" @click="handleTestEmail">立即发测试邮件</el-button>
        </div>
        <div v-else class="text-[11px] text-slate-500">当前账号无邮件监控控制或测试发信权限。</div>
      </div>
    </div>

    <!-- P5 策略参数 + 修改密码 -->
    <div class="grid grid-cols-1 xl:grid-cols-3 gap-4">
      <div class="terminal-card p-5 xl:col-span-2">
        <div class="flex items-center justify-between mb-4">
          <div>
            <h3 class="text-base font-semibold text-slate-100">P5 策略参数配置（config.turtle-p5.json）</h3>
            <p class="text-xs text-slate-400 mt-0.5">
              {{ canEditConfig ? '修改保存后需重启模拟引擎生效；系统底层硬锁 dry_run = true，杜绝误切实盘。' : '当前账号仅具只读查看权限，如需调整策略参数请联系管理员授权。' }}
            </p>
          </div>
          <el-tag type="success" effect="plain">DRY-RUN 安全锁</el-tag>
        </div>

        <el-form :model="form" label-position="top" :disabled="!canEditConfig" class="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-x-4">
          <el-form-item label="入场通道周期 (4h 根数)">
            <el-input-number v-model="form.channel_entry_period" :min="20" :max="359" class="!w-full" />
          </el-form-item>
          <el-form-item label="退出通道周期 (4h 根数)">
            <el-input-number v-model="form.channel_exit_period" :min="5" :max="359" class="!w-full" />
          </el-form-item>
          <el-form-item label="最大并发仓位 (1-3)">
            <el-input-number v-model="form.portfolio_cap" :min="1" :max="3" class="!w-full" />
          </el-form-item>
          <el-form-item label="逐仓杠杆倍数">
            <el-input-number v-model="form.research_leverage" :min="1" :max="10" :step="1" class="!w-full" />
          </el-form-item>

          <el-form-item label="单笔 2N 风险比例 (如 0.03=3%)">
            <el-input-number v-model="form.risk_fraction" :min="0.005" :max="0.10" :step="0.005" :precision="3" class="!w-full" />
          </el-form-item>
          <el-form-item label="单笔名义上限 (倍净值)">
            <el-input-number v-model="form.max_notional_fraction" :min="0.2" :max="2.5" :step="0.1" :precision="2" class="!w-full" />
          </el-form-item>
          <el-form-item label="组合总名义上限 (倍净值)">
            <el-input-number v-model="form.max_total_notional_fraction" :min="0.5" :max="5.0" :step="0.2" :precision="2" class="!w-full" />
          </el-form-item>
          <el-form-item label="开启已实现净值复利">
            <el-switch v-model="form.compound_wallet" active-text="开启" inactive-text="关闭" />
          </el-form-item>
        </el-form>

        <div class="mt-2 flex items-center gap-3">
          <el-button v-if="canEditConfig" type="primary" :loading="savingConfig" @click="saveConfig">保存策略参数</el-button>
          <span class="text-xs text-slate-400">当前推荐默认值：330/60 · 3 仓 · 5x · 风险 0.03 · 复利开启</span>
        </div>
      </div>

      <div class="terminal-card p-5">
        <h3 class="text-base font-semibold text-slate-100 mb-3">修改本人登录密码</h3>
        <el-form label-position="top">
          <el-form-item label="当前密码">
            <el-input v-model="pwdForm.old_password" type="password" show-password placeholder="输入当前密码" />
          </el-form-item>
          <el-form-item label="新密码（至少 8 位）">
            <el-input v-model="pwdForm.new_password" type="password" show-password placeholder="输入新密码" />
          </el-form-item>
          <el-form-item label="确认新密码">
            <el-input v-model="pwdForm.confirm_password" type="password" show-password placeholder="再次输入新密码" />
          </el-form-item>
          <el-button type="primary" class="w-full" :loading="changingPwd" @click="handleChangePassword">更新密码</el-button>
        </el-form>
      </div>
    </div>

    <!-- 操作审计日志（需 audit:view 权限可见） -->
    <div v-if="canViewAudits" class="terminal-card p-5">
      <h3 class="text-base font-semibold text-slate-100 mb-3">近期后台操作审计日志</h3>
      <el-table :data="audits" style="width: 100%" size="small">
        <el-table-column prop="time" label="北京时间" width="175" />
        <el-table-column prop="actor" label="操作人" width="100" />
        <el-table-column prop="action" label="动作" width="160" />
        <el-table-column prop="detail" label="详情" min-width="240" />
        <el-table-column prop="ip" label="来源 IP" width="130" />
      </el-table>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, onMounted, reactive, ref } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { api, type OverviewPayload, type TurtleP5Params } from '../api/client'
import { useDashboardStore } from '../stores/dashboard'

const store = useDashboardStore()
const localServices = ref<OverviewPayload['services'] | null>(null)
const services = computed(() => localServices.value ?? store.overview?.services)

const canControlService = computed(() => store.hasPermission('service:control'))
const canEditConfig = computed(() => store.hasPermission('config:edit'))
const canSendTestEmail = computed(() => store.hasPermission('monitor:test_email'))
const canViewAudits = computed(() => store.hasPermission('audit:view'))

const form = reactive<TurtleP5Params>({
  channel_entry_period: 330,
  channel_exit_period: 60,
  portfolio_cap: 3,
  risk_fraction: 0.03,
  max_notional_fraction: 1.2,
  max_total_notional_fraction: 3.0,
  research_leverage: 5,
  compound_wallet: true,
})

const pwdForm = reactive({ old_password: '', new_password: '', confirm_password: '' })
const smtpInfo = ref<any>(null)
const audits = ref<any[]>([])
const busy = ref('')
const savingConfig = ref(false)
const sendingMail = ref(false)
const changingPwd = ref(false)

async function loadConfig() {
  const data = await api.config()
  Object.assign(form, data.p5.turtle_p5)
  smtpInfo.value = data.smtp
  if (data.services) localServices.value = data.services
  audits.value = data.audits || []
}

async function control(target: 'bot' | 'monitor', action: 'start' | 'stop' | 'restart') {
  const label = target === 'bot' ? 'P5 模拟交易引擎' : '163 邮件监控进程'
  const actText = action === 'start' ? '启动' : action === 'stop' ? '停止' : '重启'
  try {
    await ElMessageBox.confirm(`确认要${actText}【${label}】吗？`, '二次确认', {
      type: action === 'stop' ? 'warning' : 'info',
      confirmButtonText: `确认${actText}`,
      cancelButtonText: '取消',
    })
  } catch {
    return
  }
  busy.value = `${target}-${action}`
  try {
    const res = await api.controlService(target, action)
    if (res.services) localServices.value = res.services
    if (store.hasPermission('overview:view')) {
      await store.fetchOverview()
    }
    await loadConfig()
    ElMessage.success(`已执行：${actText} ${label}`)
  } catch (err: any) {
    ElMessage.error(err?.message || '操作失败')
  } finally {
    busy.value = ''
  }
}

async function saveConfig() {
  savingConfig.value = true
  try {
    const res = await api.updateP5Config({ ...form })
    await loadConfig()
    if (store.hasPermission('overview:view')) {
      await store.fetchOverview()
    }
    ElMessage.success(res.note)
  } catch (err: any) {
    ElMessage.error(err?.message || '参数校验失败')
  } finally {
    savingConfig.value = false
  }
}

async function handleTestEmail() {
  sendingMail.value = true
  try {
    await api.sendTestEmail()
    await loadConfig()
    ElMessage.success('测试巡检邮件已通过 163 SMTP 发送至收件箱')
  } catch (err: any) {
    ElMessage.error(err?.message || '发送失败')
  } finally {
    sendingMail.value = false
  }
}

async function handleChangePassword() {
  if (!pwdForm.old_password || !pwdForm.new_password) {
    ElMessage.warning('请填写当前密码与新密码')
    return
  }
  if (pwdForm.new_password !== pwdForm.confirm_password) {
    ElMessage.warning('两次输入的新密码不一致')
    return
  }
  changingPwd.value = true
  try {
    await api.changePassword(pwdForm.old_password, pwdForm.new_password)
    pwdForm.old_password = ''
    pwdForm.new_password = ''
    pwdForm.confirm_password = ''
    await loadConfig()
    ElMessage.success('登录密码已更新，当前会话已自动刷新')
  } catch (err: any) {
    ElMessage.error(err?.message || '修改密码失败')
  } finally {
    changingPwd.value = false
  }
}

onMounted(loadConfig)
</script>
