<template>
  <div class="terminal-card p-5 space-y-4">
    <div class="flex flex-wrap items-center justify-between gap-3">
      <div class="flex flex-wrap items-center gap-2">
        <el-radio-group v-model="source" size="small" @change="loadLogs">
          <el-radio-button value="bot">P5 模拟引擎日志</el-radio-button>
          <el-radio-button value="monitor">163 邮件监控日志</el-radio-button>
        </el-radio-group>

        <el-select v-model="level" size="small" style="width: 120px" @change="loadLogs">
          <el-option label="全部级别" value="ALL" />
          <el-option label="仅交易/发信" value="TRADE" />
          <el-option label="警告与错误" value="WARNING" />
          <el-option label="仅错误 ERROR" value="ERROR" />
        </el-select>

        <el-checkbox v-model="hideHeartbeat" size="small" @change="loadLogs">隐藏心跳</el-checkbox>
      </div>

      <div class="flex items-center gap-2">
        <el-input
          v-model="keyword"
          size="small"
          placeholder="搜索关键词..."
          clearable
          style="width: 190px"
          @keyup.enter="loadLogs"
          @clear="loadLogs"
        />
        <el-button size="small" type="primary" :loading="loading" @click="loadLogs">刷新</el-button>
      </div>
    </div>

    <div class="text-xs text-slate-400 flex justify-between num-mono">
      <span>文件：{{ fileName || '--' }}</span>
      <span>显示 {{ lines.length }} / 匹配 {{ matchedLines }} / 总计 {{ totalLines }} 行</span>
    </div>

    <div
      ref="logBox"
      class="bg-[#060911] border border-slate-800 rounded-lg p-4 h-[540px] overflow-auto num-mono text-xs leading-6"
    >
      <div v-if="lines.length === 0" class="text-slate-500 text-center py-12">暂无符合条件的日志记录</div>
      <div
        v-for="(line, idx) in lines"
        :key="idx"
        class="whitespace-pre-wrap break-all border-b border-slate-900/60 py-0.5"
        :class="lineClass(line)"
      >
        {{ line }}
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { nextTick, onMounted, ref } from 'vue'
import { api } from '../api/client'

const source = ref<'bot' | 'monitor'>('bot')
const level = ref('ALL')
const hideHeartbeat = ref(true)
const keyword = ref('')
const loading = ref(false)
const fileName = ref('')
const totalLines = ref(0)
const matchedLines = ref(0)
const lines = ref<string[]>([])
const logBox = ref<HTMLElement | null>(null)

function lineClass(line: string): string {
  if (line.includes(' - ERROR - ') || line.includes('Traceback')) return 'text-rose-400'
  if (line.includes(' - WARNING - ')) return 'text-amber-300'
  if (line.includes('signal found') || line.includes('fulfilled') || line.includes('SMTP_SENT')) return 'text-emerald-400'
  return 'text-slate-300'
}

async function loadLogs() {
  loading.value = true
  try {
    const res = await api.logs({
      source: source.value,
      limit: 250,
      hide_heartbeat: hideHeartbeat.value,
      level: level.value,
      keyword: keyword.value,
    })
    fileName.value = res.file
    totalLines.value = res.total_lines
    matchedLines.value = res.matched_lines
    lines.value = res.lines
    await nextTick()
    if (logBox.value) {
      logBox.value.scrollTop = logBox.value.scrollHeight
    }
  } finally {
    loading.value = false
  }
}

onMounted(loadLogs)
</script>
