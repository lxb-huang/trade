<template>
  <div class="space-y-5">
    <!-- 顶部 PostgreSQL 用户库状态栏 + 新增用户按钮 -->
    <div class="terminal-card p-4 flex flex-wrap items-center justify-between gap-3">
      <div class="flex flex-wrap items-center gap-3">
        <span
          class="px-2.5 py-1 rounded-md text-xs font-semibold num-mono"
          :class="
            storageBackend === 'postgresql'
              ? 'bg-sky-500/15 text-sky-300 border border-sky-500/30'
              : 'bg-slate-800 text-slate-300 border border-slate-700'
          "
        >
          {{ storageBackend === 'postgresql' ? 'PostgreSQL 16 · dashboard_users' : 'SQLite · dashboard_users' }}
        </span>
        <span class="text-xs text-slate-400">
          共 <b class="text-slate-100 num-mono">{{ summary.total }}</b> 名用户 ·
          启用 <b class="text-emerald-400 num-mono">{{ summary.active_count }}</b> ·
          超管 <b class="text-amber-300 num-mono">{{ summary.superuser_count }}</b>
        </span>
      </div>

      <div class="flex items-center gap-2">
        <el-radio-group v-model="subView" size="small">
          <el-radio-button value="users">用户管理列表</el-radio-button>
          <el-radio-button value="matrix">角色与权限矩阵</el-radio-button>
        </el-radio-group>
        <el-button size="small" :loading="loading" @click="loadUsers">刷新</el-button>
        <el-button
          v-if="canCreate"
          type="primary"
          size="small"
          @click="openCreateDialog"
        >
          + 新增后台用户
        </el-button>
      </div>
    </div>

    <!-- 子视图 1：用户管理列表 -->
    <div v-if="subView === 'users'" class="terminal-card p-5">
      <div class="flex flex-wrap items-center justify-between gap-3 mb-4">
        <div>
          <h2 class="text-base font-semibold text-slate-100">后台管理用户列表</h2>
          <p class="text-xs text-slate-400 mt-0.5">
            所有账号与细粒度权限均持久化存储在 PostgreSQL `dashboard_users` 表中，修改权限或禁用账号即时生效。
          </p>
        </div>

        <div class="flex flex-wrap items-center gap-2">
          <el-input
            v-model="filterKeyword"
            size="small"
            clearable
            placeholder="搜索用户名 / 显示名 / 备注..."
            style="width: 210px"
            @keyup.enter="loadUsers"
            @clear="loadUsers"
          />
          <el-select v-model="filterRole" size="small" clearable placeholder="全部角色" style="width: 130px" @change="loadUsers">
            <el-option v-for="r in rolePresets" :key="r.code" :label="r.label" :value="r.code" />
          </el-select>
          <el-select v-model="filterStatus" size="small" clearable placeholder="全部状态" style="width: 110px" @change="loadUsers">
            <el-option label="已启用" value="active" />
            <el-option label="已禁用" value="disabled" />
          </el-select>
          <el-button size="small" @click="loadUsers">筛选</el-button>
        </div>
      </div>

      <el-table :data="users" v-loading="loading" style="width: 100%" size="small">
        <el-table-column prop="id" label="#ID" width="58" align="center" />

        <el-table-column label="用户名 / 显示名称" min-width="175">
          <template #default="{ row }">
            <div class="flex items-center gap-1.5">
              <span class="font-semibold text-slate-100 num-mono">{{ row.username }}</span>
              <span
                v-if="row.id === store.currentUser?.id"
                class="px-1.5 py-0.5 rounded text-[10px] bg-emerald-500/20 text-emerald-300 border border-emerald-500/30"
              >当前登录</span>
            </div>
            <div class="text-[11px] text-slate-400">{{ row.display_name || '--' }}</div>
          </template>
        </el-table-column>

        <el-table-column label="角色模板" width="120" align="center">
          <template #default="{ row }">
            <el-tag :type="roleTagType(row.role)" size="small" effect="dark">
              {{ row.role_label }}
            </el-tag>
          </template>
        </el-table-column>

        <el-table-column label="模块与按钮权限" min-width="250">
          <template #default="{ row }">
            <div v-if="row.is_superuser" class="flex items-center gap-1.5 text-xs text-amber-300">
              <span class="px-2 py-0.5 rounded bg-amber-500/15 border border-amber-500/30">全部模块与操作最高权限</span>
            </div>
            <div v-else-if="row.permissions.length === 0" class="text-xs text-rose-400">
              未分配任何权限
            </div>
            <div v-else class="flex flex-wrap items-center gap-1">
              <span
                v-for="mod in summarizeModules(row.permissions)"
                :key="mod.module"
                class="px-1.5 py-0.5 rounded text-[10px] border"
                :class="
                  mod.hasAction
                    ? 'bg-emerald-500/12 text-emerald-300 border-emerald-500/30'
                    : 'bg-slate-800/90 text-slate-300 border-slate-700'
                "
              >
                {{ mod.shortLabel }}
              </span>
              <span class="text-[10px] text-slate-500 num-mono ml-1">
                ({{ row.permissions.length }}/{{ totalPermissionCount }})
              </span>
            </div>
          </template>
        </el-table-column>

        <el-table-column label="状态" width="84" align="center">
          <template #default="{ row }">
            <el-tag :type="row.is_active ? 'success' : 'danger'" size="small" effect="plain">
              {{ row.is_active ? '启用' : '禁用' }}
            </el-tag>
          </template>
        </el-table-column>

        <el-table-column label="最近登录" width="155">
          <template #default="{ row }">
            <div class="text-[11px] text-slate-300 num-mono">{{ row.last_login_at || '从未登录' }}</div>
            <div v-if="row.last_login_ip" class="text-[10px] text-slate-500 num-mono">{{ row.last_login_ip }}</div>
          </template>
        </el-table-column>

        <el-table-column label="备注 / 创建" min-width="150">
          <template #default="{ row }">
            <div class="text-[11px] text-slate-300 truncate" :title="row.notes">{{ row.notes || '--' }}</div>
            <div class="text-[10px] text-slate-500 num-mono">{{ row.created_by }} · {{ (row.created_at || '').slice(0, 10) }}</div>
          </template>
        </el-table-column>

        <el-table-column v-if="canEdit || canDelete" label="操作" width="235" align="center" fixed="right">
          <template #default="{ row }">
            <div class="flex items-center justify-center gap-1 flex-wrap">
              <el-button
                v-if="canEdit && canOperateTarget(row)"
                link
                type="primary"
                size="small"
                @click="openPermDrawer(row)"
              >权限</el-button>
              <el-button
                v-if="canEdit && canOperateTarget(row)"
                link
                type="info"
                size="small"
                @click="openEditDialog(row)"
              >编辑</el-button>
              <el-button
                v-if="canEdit && canOperateTarget(row)"
                link
                type="warning"
                size="small"
                @click="openResetPwdDialog(row)"
              >重置密码</el-button>
              <el-button
                v-if="canEdit && canOperateTarget(row) && row.id !== store.currentUser?.id"
                link
                :type="row.is_active ? 'warning' : 'success'"
                size="small"
                @click="handleToggleActive(row)"
              >{{ row.is_active ? '禁用' : '启用' }}</el-button>
              <el-button
                v-if="canDelete && canOperateTarget(row) && row.id !== store.currentUser?.id"
                link
                type="danger"
                size="small"
                @click="handleDeleteUser(row)"
              >删除</el-button>
              <span
                v-if="!canOperateTarget(row)"
                class="text-[11px] text-slate-500"
              >仅超管可维护</span>
            </div>
          </template>
        </el-table-column>
      </el-table>
    </div>

    <!-- 子视图 2：权限矩阵总览 -->
    <div v-else class="terminal-card p-5 space-y-4">
      <div>
        <h2 class="text-base font-semibold text-slate-100">模块与操作按钮权限矩阵</h2>
        <p class="text-xs text-slate-400 mt-0.5">
          无模块查看权限时对应导航菜单会自动隐藏且后端接口返回 403；无操作按钮权限时前端隐藏对应按钮并拒绝写请求。
        </p>
      </div>

      <el-table :data="flatPermissionRows" style="width: 100%" size="small">
        <el-table-column prop="module_label" label="所属模块" width="150" />
        <el-table-column label="权限名称 / 标识" min-width="210">
          <template #default="{ row }">
            <div class="flex items-center gap-2">
              <span class="font-medium text-slate-100">{{ row.label }}</span>
              <span
                class="px-1.5 py-0.5 rounded text-[10px]"
                :class="row.type === 'module' ? 'bg-sky-500/15 text-sky-300' : 'bg-amber-500/15 text-amber-300'"
              >{{ row.type === 'module' ? '模块可见' : '操作按钮' }}</span>
            </div>
            <div class="text-[11px] text-slate-500 num-mono">{{ row.code }}</div>
          </template>
        </el-table-column>
        <el-table-column prop="description" label="权限说明" min-width="230" />
        <el-table-column
          v-for="role in matrixRoles"
          :key="role.code"
          :label="role.label"
          width="105"
          align="center"
        >
          <template #default="{ row }">
            <span
              v-if="role.is_superuser || role.permissions.includes(row.code)"
              class="text-emerald-400 font-bold"
            >✓</span>
            <span v-else class="text-slate-600">—</span>
          </template>
        </el-table-column>
      </el-table>
    </div>

    <!-- 弹窗 1：新增后台管理用户（支持直接分配角色与细粒度权限） -->
    <el-dialog v-model="createDialogOpen" title="新增后台管理用户" width="760px" destroy-on-close>
      <el-form :model="createForm" label-position="top" size="small">
        <div class="grid grid-cols-1 sm:grid-cols-2 gap-3">
          <el-form-item label="登录用户名（3-32 位字母/数字/下划线）" required>
            <el-input v-model="createForm.username" placeholder="例如：trader_li" autocomplete="off" />
          </el-form-item>
          <el-form-item label="显示姓名 / 岗位">
            <el-input v-model="createForm.display_name" placeholder="例如：量化运维-李明" />
          </el-form-item>
          <el-form-item label="初始登录密码（至少 8 位）" required>
            <el-input v-model="createForm.password" type="password" show-password placeholder="至少 8 位强密码" autocomplete="new-password" />
          </el-form-item>
          <el-form-item label="确认登录密码" required>
            <el-input v-model="createForm.confirm_password" type="password" show-password placeholder="再次输入初始密码" autocomplete="new-password" />
          </el-form-item>
          <el-form-item label="角色权限模板">
            <el-select v-model="createForm.role" class="w-full" @change="applyRoleTemplate(createForm)">
              <el-option
                v-for="r in selectableRoles"
                :key="r.code"
                :label="`${r.label} — ${r.description}`"
                :value="r.code"
              />
            </el-select>
          </el-form-item>
          <el-form-item label="账号状态">
            <el-switch v-model="createForm.is_active" active-text="立即启用" inactive-text="暂不启用" />
          </el-form-item>
        </div>

        <el-form-item label="备注说明">
          <el-input v-model="createForm.notes" placeholder="记录岗位职责或授权范围..." />
        </el-form-item>

        <!-- 细粒度权限勾选区 -->
        <div class="mt-2 rounded-xl border border-slate-800 bg-slate-950/60 p-4 space-y-3">
          <div class="flex items-center justify-between">
            <div class="text-xs font-semibold text-slate-200">
              模块与操作按钮细粒度授权
              <span class="text-emerald-400 num-mono ml-1">
                ({{ createForm.is_superuser ? totalPermissionCount : createForm.permissions.length }}/{{ totalPermissionCount }})
              </span>
            </div>
            <div v-if="!createForm.is_superuser" class="flex items-center gap-2">
              <el-button link type="primary" size="small" @click="selectAllAllowed(createForm)">全选可授权限</el-button>
              <el-button link type="info" size="small" @click="clearAllPerms(createForm)">清空</el-button>
            </div>
          </div>

          <div v-if="createForm.is_superuser" class="text-xs text-amber-300 bg-amber-500/10 border border-amber-500/30 rounded-lg p-3">
            当前已选择【超级管理员】角色，将自动获得系统全部模块访问与按钮操作最高权限。
          </div>

          <div v-else class="grid grid-cols-1 md:grid-cols-2 gap-3">
            <div
              v-for="mod in permissionModules"
              :key="mod.module"
              class="rounded-lg border border-slate-800/90 bg-slate-900/60 p-3 space-y-2"
            >
              <div class="flex items-center justify-between border-b border-slate-800 pb-1.5">
                <span class="text-xs font-semibold text-slate-200">{{ mod.label }}</span>
                <el-button link type="primary" size="small" @click="toggleModuleAll(createForm, mod)">
                  {{ isModuleFullyChecked(createForm.permissions, mod) ? '取消本模块' : '全选本模块' }}
                </el-button>
              </div>
              <div class="space-y-1.5">
                <label
                  v-for="perm in mod.permissions"
                  :key="perm.code"
                  class="flex items-start gap-2 text-xs cursor-pointer select-none"
                  :class="isPermissionGrantable(perm.code) ? 'text-slate-300' : 'text-slate-600 cursor-not-allowed'"
                >
                  <input
                    type="checkbox"
                    class="mt-0.5 accent-emerald-500"
                    :checked="createForm.permissions.includes(perm.code)"
                    :disabled="!isPermissionGrantable(perm.code)"
                    @change="togglePermission(createForm, perm, ($event.target as HTMLInputElement).checked)"
                  />
                  <div>
                    <div class="flex items-center gap-1.5">
                      <span :class="perm.type === 'module' ? 'font-medium text-slate-100' : 'text-slate-300'">{{ perm.label }}</span>
                      <span
                        class="px-1 py-0.2 rounded text-[9px]"
                        :class="perm.type === 'module' ? 'bg-sky-500/15 text-sky-300' : 'bg-amber-500/15 text-amber-300'"
                      >{{ perm.type === 'module' ? '模块' : '按钮' }}</span>
                    </div>
                    <div class="text-[10px] text-slate-500">{{ perm.description }}</div>
                  </div>
                </label>
              </div>
            </div>
          </div>
        </div>
      </el-form>

      <template #footer>
        <el-button @click="createDialogOpen = false">取消</el-button>
        <el-button type="primary" :loading="submitting" @click="submitCreateUser">确认创建用户</el-button>
      </template>
    </el-dialog>

    <!-- 弹窗 2：编辑用户基础信息 -->
    <el-dialog v-model="editDialogOpen" :title="editingUser ? `编辑用户 · ${editingUser.username}` : '编辑用户'" width="480px">
      <el-form :model="editForm" label-position="top" size="small">
        <el-form-item label="显示名称">
          <el-input v-model="editForm.display_name" placeholder="输入显示名称" />
        </el-form-item>
        <el-form-item label="账号状态">
          <el-switch
            v-model="editForm.is_active"
            :disabled="editingUser?.id === store.currentUser?.id"
            active-text="启用"
            inactive-text="禁用"
          />
        </el-form-item>
        <el-form-item label="备注说明">
          <el-input v-model="editForm.notes" type="textarea" :rows="3" placeholder="输入备注信息..." />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="editDialogOpen = false">取消</el-button>
        <el-button type="primary" :loading="submitting" @click="submitEditUser">保存资料</el-button>
      </template>
    </el-dialog>

    <!-- 抽屉 3：独立权限配置抽屉 -->
    <el-drawer
      v-model="permDrawerOpen"
      :title="permTarget ? `权限配置 · ${permTarget.username} (${permTarget.display_name})` : '权限配置'"
      size="540px"
    >
      <div v-if="permTarget" class="space-y-4">
        <div class="rounded-lg border border-slate-800 bg-slate-900/70 p-3.5 space-y-2.5">
          <div class="flex items-center justify-between text-xs">
            <span class="text-slate-400">快捷角色模板</span>
            <span class="num-mono text-emerald-400">
              已授权 {{ permForm.is_superuser ? totalPermissionCount : permForm.permissions.length }} / {{ totalPermissionCount }} 项
            </span>
          </div>
          <div class="flex flex-wrap gap-1.5">
            <el-button
              v-for="r in selectableRoles"
              :key="r.code"
              size="small"
              :type="permForm.role === r.code ? 'primary' : 'default'"
              :disabled="r.code !== 'super_admin' && permTarget.id === store.currentUser?.id && permTarget.is_superuser"
              @click="permForm.role = r.code; applyRoleTemplate(permForm)"
            >
              {{ r.label }}
            </el-button>
          </div>
          <p class="text-[11px] text-slate-400">
            {{ rolePresets.find((r) => r.code === permForm.role)?.description || '自由组合模块可见与按钮操作权限。' }}
          </p>
        </div>

        <div v-if="permForm.is_superuser" class="rounded-lg border border-amber-500/35 bg-amber-500/10 p-4 text-xs text-amber-200 leading-6">
          该用户当前为<b>超级管理员</b>，自动享有全部模块查看、按钮操作及用户管理最高权限。若需收紧权限，请在上方切换为其他角色或「自定义权限」。
        </div>

        <div v-else class="space-y-3">
          <div
            v-for="mod in permissionModules"
            :key="mod.module"
            class="rounded-xl border border-slate-800 bg-slate-900/60 p-3.5 space-y-2"
          >
            <div class="flex items-center justify-between border-b border-slate-800/80 pb-2">
              <div>
                <div class="text-xs font-semibold text-slate-100">{{ mod.label }}</div>
                <div class="text-[11px] text-slate-500">{{ mod.description }}</div>
              </div>
              <el-button link type="primary" size="small" @click="toggleModuleAll(permForm, mod)">
                {{ isModuleFullyChecked(permForm.permissions, mod) ? '取消全选' : '全选模块' }}
              </el-button>
            </div>

            <div class="space-y-2 pt-0.5">
              <label
                v-for="perm in mod.permissions"
                :key="perm.code"
                class="flex items-start gap-2.5 text-xs cursor-pointer select-none"
                :class="isPermissionGrantable(perm.code) ? 'text-slate-200' : 'text-slate-600 cursor-not-allowed'"
              >
                <input
                  type="checkbox"
                  class="mt-0.5 accent-emerald-500"
                  :checked="permForm.permissions.includes(perm.code)"
                  :disabled="!isPermissionGrantable(perm.code)"
                  @change="togglePermission(permForm, perm, ($event.target as HTMLInputElement).checked)"
                />
                <div class="flex-1">
                  <div class="flex items-center gap-1.5">
                    <span :class="perm.type === 'module' ? 'font-semibold text-slate-100' : 'text-slate-300'">{{ perm.label }}</span>
                    <span
                      class="px-1.5 py-0.2 rounded text-[10px]"
                      :class="perm.type === 'module' ? 'bg-sky-500/15 text-sky-300' : 'bg-amber-500/15 text-amber-300'"
                    >{{ perm.type === 'module' ? '模块可见' : '操作按钮' }}</span>
                    <span class="text-[10px] text-slate-500 num-mono">{{ perm.code }}</span>
                  </div>
                  <div class="text-[11px] text-slate-400 mt-0.5">{{ perm.description }}</div>
                </div>
              </label>
            </div>
          </div>
        </div>
      </div>

      <template #footer>
        <div class="flex items-center justify-end gap-2">
          <el-button @click="permDrawerOpen = false">取消</el-button>
          <el-button type="primary" :loading="submitting" @click="submitPermissions">保存权限配置</el-button>
        </div>
      </template>
    </el-drawer>

    <!-- 弹窗 4：重置用户密码 -->
    <el-dialog v-model="resetPwdDialogOpen" :title="resetTarget ? `重置密码 · ${resetTarget.username}` : '重置密码'" width="420px">
      <el-form :model="resetPwdForm" label-position="top" size="small">
        <el-alert
          title="重置密码后，该用户所有已登录会话 Cookie 将立即失效，需使用新密码重新登录。"
          type="warning"
          show-icon
          :closable="false"
          class="mb-4"
        />
        <el-form-item label="新密码（至少 8 位）" required>
          <el-input v-model="resetPwdForm.new_password" type="password" show-password placeholder="输入新密码" autocomplete="new-password" />
        </el-form-item>
        <el-form-item label="确认新密码" required>
          <el-input v-model="resetPwdForm.confirm_password" type="password" show-password placeholder="再次输入新密码" autocomplete="new-password" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="resetPwdDialogOpen = false">取消</el-button>
        <el-button type="primary" :loading="submitting" @click="submitResetPwd">确认重置</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<script setup lang="ts">
import { computed, onMounted, reactive, ref } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import {
  api,
  type AuthUserInfo,
  type PermissionItem,
  type PermissionModule,
  type RolePreset,
} from '../api/client'
import { useDashboardStore } from '../stores/dashboard'

interface PermHolder {
  role: string
  is_superuser: boolean
  permissions: string[]
}

const store = useDashboardStore()

const canCreate = computed(() => store.hasPermission('users:create'))
const canEdit = computed(() => store.hasPermission('users:edit'))
const canDelete = computed(() => store.hasPermission('users:delete'))

const subView = ref<'users' | 'matrix'>('users')
const loading = ref(false)
const submitting = ref(false)
const storageBackend = ref('postgresql')
const users = ref<AuthUserInfo[]>([])
const summary = reactive({ total: 0, active_count: 0, superuser_count: 0 })

const filterKeyword = ref('')
const filterRole = ref('')
const filterStatus = ref('')

const permissionModules = ref<PermissionModule[]>([])
const rolePresets = ref<RolePreset[]>([])
const allPermissions = ref<string[]>([])

const totalPermissionCount = computed(() => allPermissions.value.length || 20)
const selectableRoles = computed(() =>
  rolePresets.value.filter((r) => store.isSuperuser || !r.is_superuser),
)
const matrixRoles = computed(() => rolePresets.value.filter((r) => r.code !== 'custom'))

const flatPermissionRows = computed(() =>
  permissionModules.value.flatMap((mod) =>
    mod.permissions.map((p) => ({
      ...p,
      module: mod.module,
      module_label: mod.label,
    })),
  ),
)

const MODULE_SHORT_LABELS: Record<string, string> = {
  overview: '总览',
  charts: 'K线',
  backtest: '回测',
  settings: '配置',
  logs: '日志',
  users: '用户',
  short_swing: '短线V3',
}

function summarizeModules(perms: string[]) {
  const set = new Set(perms)
  return permissionModules.value
    .map((mod) => {
      const matched = mod.permissions.filter((p) => set.has(p.code))
      if (matched.length === 0) return null
      return {
        module: mod.module,
        shortLabel: MODULE_SHORT_LABELS[mod.module] || mod.label,
        hasAction: matched.some((p) => p.type === 'action'),
      }
    })
    .filter(Boolean) as Array<{ module: string; shortLabel: string; hasAction: boolean }>
}

function roleTagType(role: string): 'danger' | 'primary' | 'success' | 'info' | 'warning' {
  if (role === 'super_admin') return 'danger'
  if (role === 'operator') return 'primary'
  if (role === 'researcher') return 'success'
  if (role === 'custom') return 'warning'
  return 'info'
}

function canOperateTarget(row: AuthUserInfo): boolean {
  if (row.is_superuser && !store.isSuperuser) return false
  return true
}

function isPermissionGrantable(code: string): boolean {
  if (store.isSuperuser) return true
  return store.hasPermission(code)
}

function applyRoleTemplate(target: PermHolder) {
  const preset = rolePresets.value.find((r) => r.code === target.role)
  if (!preset) return
  if (preset.is_superuser) {
    target.is_superuser = true
    target.permissions = [...allPermissions.value]
    return
  }
  target.is_superuser = false
  if (preset.code !== 'custom') {
    target.permissions = preset.permissions.filter((p) => isPermissionGrantable(p))
  }
}

function selectAllAllowed(target: PermHolder) {
  target.is_superuser = false
  target.role = 'custom'
  target.permissions = allPermissions.value.filter((p) => isPermissionGrantable(p))
}

function clearAllPerms(target: PermHolder) {
  target.is_superuser = false
  target.role = 'custom'
  target.permissions = []
}

function isModuleFullyChecked(perms: string[], mod: PermissionModule): boolean {
  const grantable = mod.permissions.filter((p) => isPermissionGrantable(p.code))
  return grantable.length > 0 && grantable.every((p) => perms.includes(p.code))
}

function toggleModuleAll(target: PermHolder, mod: PermissionModule) {
  target.is_superuser = false
  target.role = 'custom'
  const set = new Set(target.permissions)
  const grantable = mod.permissions.filter((p) => isPermissionGrantable(p.code))
  if (isModuleFullyChecked(target.permissions, mod)) {
    for (const p of grantable) set.delete(p.code)
  } else {
    for (const p of grantable) set.add(p.code)
  }
  target.permissions = allPermissions.value.filter((code) => set.has(code))
}

function togglePermission(target: PermHolder, perm: PermissionItem, checked: boolean) {
  target.is_superuser = false
  target.role = 'custom'
  const set = new Set(target.permissions)
  if (checked) {
    set.add(perm.code)
    if (perm.depends_on && isPermissionGrantable(perm.depends_on)) {
      set.add(perm.depends_on)
    }
  } else {
    set.delete(perm.code)
    // 取消模块查看权限时，同步取消依赖该模块的所有子按钮权限
    for (const mod of permissionModules.value) {
      for (const child of mod.permissions) {
        if (child.depends_on === perm.code) {
          set.delete(child.code)
        }
      }
    }
  }
  target.permissions = allPermissions.value.filter((code) => set.has(code))
}

// -------- 新增用户 --------
const createDialogOpen = ref(false)
const createForm = reactive({
  username: '',
  display_name: '',
  password: '',
  confirm_password: '',
  role: 'viewer',
  is_superuser: false,
  permissions: [] as string[],
  is_active: true,
  notes: '',
})

function openCreateDialog() {
  createForm.username = ''
  createForm.display_name = ''
  createForm.password = ''
  createForm.confirm_password = ''
  createForm.role = 'viewer'
  createForm.is_superuser = false
  createForm.is_active = true
  createForm.notes = ''
  applyRoleTemplate(createForm)
  createDialogOpen.value = true
}

async function submitCreateUser() {
  if (!createForm.username.trim()) {
    ElMessage.warning('请输入登录用户名')
    return
  }
  if (createForm.password.length < 8) {
    ElMessage.warning('初始密码长度至少为 8 位')
    return
  }
  if (createForm.password !== createForm.confirm_password) {
    ElMessage.warning('两次输入的密码不一致')
    return
  }
  submitting.value = true
  try {
    await api.createUser({
      username: createForm.username.trim(),
      password: createForm.password,
      display_name: createForm.display_name.trim(),
      role: createForm.role,
      is_superuser: createForm.is_superuser,
      permissions: createForm.permissions,
      is_active: createForm.is_active,
      notes: createForm.notes.trim(),
    })
    createDialogOpen.value = false
    ElMessage.success(`已创建后台管理用户 ${createForm.username.trim()}`)
    await loadUsers()
  } catch (err: any) {
    ElMessage.error(err?.message || '创建用户失败')
  } finally {
    submitting.value = false
  }
}

// -------- 编辑基础信息 --------
const editDialogOpen = ref(false)
const editingUser = ref<AuthUserInfo | null>(null)
const editForm = reactive({
  display_name: '',
  is_active: true,
  notes: '',
})

function openEditDialog(row: AuthUserInfo) {
  editingUser.value = row
  editForm.display_name = row.display_name
  editForm.is_active = row.is_active
  editForm.notes = row.notes || ''
  editDialogOpen.value = true
}

async function submitEditUser() {
  if (!editingUser.value) return
  submitting.value = true
  try {
    await api.updateUser(editingUser.value.id, {
      display_name: editForm.display_name.trim(),
      is_active: editForm.is_active,
      notes: editForm.notes.trim(),
    })
    editDialogOpen.value = false
    ElMessage.success(`已更新用户 ${editingUser.value.username}`)
    await loadUsers()
    if (editingUser.value.id === store.currentUser?.id) {
      await store.checkSession()
    }
  } catch (err: any) {
    ElMessage.error(err?.message || '更新失败')
  } finally {
    submitting.value = false
  }
}

// -------- 独立权限配置抽屉 --------
const permDrawerOpen = ref(false)
const permTarget = ref<AuthUserInfo | null>(null)
const permForm = reactive<PermHolder>({
  role: 'viewer',
  is_superuser: false,
  permissions: [],
})

function openPermDrawer(row: AuthUserInfo) {
  permTarget.value = row
  permForm.role = row.role
  permForm.is_superuser = row.is_superuser
  permForm.permissions = [...row.permissions]
  permDrawerOpen.value = true
}

async function submitPermissions() {
  if (!permTarget.value) return
  submitting.value = true
  try {
    await api.updateUserPermissions(permTarget.value.id, {
      role: permForm.role,
      is_superuser: permForm.is_superuser,
      permissions: permForm.permissions,
    })
    permDrawerOpen.value = false
    ElMessage.success(`已更新 ${permTarget.value.username} 的模块与按钮权限`)
    await loadUsers()
    if (permTarget.value.id === store.currentUser?.id) {
      await store.checkSession()
    }
  } catch (err: any) {
    ElMessage.error(err?.message || '保存权限失败')
  } finally {
    submitting.value = false
  }
}

// -------- 重置密码 --------
const resetPwdDialogOpen = ref(false)
const resetTarget = ref<AuthUserInfo | null>(null)
const resetPwdForm = reactive({ new_password: '', confirm_password: '' })

function openResetPwdDialog(row: AuthUserInfo) {
  resetTarget.value = row
  resetPwdForm.new_password = ''
  resetPwdForm.confirm_password = ''
  resetPwdDialogOpen.value = true
}

async function submitResetPwd() {
  if (!resetTarget.value) return
  if (resetPwdForm.new_password.length < 8) {
    ElMessage.warning('新密码长度至少为 8 位')
    return
  }
  if (resetPwdForm.new_password !== resetPwdForm.confirm_password) {
    ElMessage.warning('两次输入的新密码不一致')
    return
  }
  submitting.value = true
  try {
    const res = await api.resetUserPassword(resetTarget.value.id, resetPwdForm.new_password)
    resetPwdDialogOpen.value = false
    ElMessage.success(res.message || '密码已重置')
  } catch (err: any) {
    ElMessage.error(err?.message || '重置密码失败')
  } finally {
    submitting.value = false
  }
}

// -------- 启用/禁用 & 删除 --------
async function handleToggleActive(row: AuthUserInfo) {
  const nextState = !row.is_active
  const verb = nextState ? '启用' : '禁用'
  try {
    await ElMessageBox.confirm(
      `确认${verb}账号「${row.username}」？${!nextState ? '禁用后该用户现有会话将立即失效。' : ''}`,
      `${verb}确认`,
      { type: nextState ? 'info' : 'warning', confirmButtonText: `确认${verb}`, cancelButtonText: '取消' },
    )
    await api.updateUser(row.id, { is_active: nextState })
    ElMessage.success(`已${verb}账号 ${row.username}`)
    await loadUsers()
  } catch (err: any) {
    if (err !== 'cancel' && err?.message) ElMessage.error(err.message)
  }
}

async function handleDeleteUser(row: AuthUserInfo) {
  try {
    await ElMessageBox.confirm(
      `确认永久删除后台管理用户「${row.username}（${row.display_name}）」？此操作不可恢复。`,
      '删除用户确认',
      { type: 'warning', confirmButtonText: '确认删除', cancelButtonText: '取消' },
    )
    await api.deleteUser(row.id)
    ElMessage.success(`已删除用户 ${row.username}`)
    await loadUsers()
  } catch (err: any) {
    if (err !== 'cancel' && err?.message) ElMessage.error(err.message)
  }
}

async function loadCatalog() {
  const cat = await api.permissions()
  permissionModules.value = cat.modules
  rolePresets.value = cat.roles
  allPermissions.value = cat.all_permissions
}

async function loadUsers() {
  loading.value = true
  try {
    const res = await api.users({
      keyword: filterKeyword.value.trim() || undefined,
      role: filterRole.value || undefined,
      status: filterStatus.value || undefined,
    })
    storageBackend.value = res.storage_backend
    users.value = res.items
    summary.total = res.total
    summary.active_count = res.active_count
    summary.superuser_count = res.superuser_count
  } catch (err: any) {
    ElMessage.error(err?.message || '读取用户列表失败')
  } finally {
    loading.value = false
  }
}

onMounted(async () => {
  await Promise.all([loadCatalog(), loadUsers()])
})
</script>
