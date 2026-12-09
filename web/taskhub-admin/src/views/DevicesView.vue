<template>
  <div>
    <!-- 工具栏用 div，避免「更新并重启」弹层挂在 el-form 里被当成表单项布局 -->
    <div class="toolbar">
      <el-button type="success" @click="openCreate">添加设备</el-button>
      <el-button @click="load">刷新</el-button>
      <ManagedUpdateDialog v-if="hasPerm('user:admin') && hasPerm('role:admin')" :devices="rows" />
    </div>

    <el-table :data="rows" v-loading="loading" border stripe>
      <el-table-column prop="device_id" label="device_id" min-width="120" />
      <el-table-column prop="display_name" label="显示名" width="140" />
      <el-table-column label="设备 IP" min-width="150" show-overflow-tooltip>
        <template #default="{ row }">{{ row.ip_address || '—' }}</template>
      </el-table-column>
      <el-table-column label="设备在线" width="100">
        <template #default="{ row }">
          <el-tag :type="row.device_online ? 'success' : 'danger'" size="small">
            {{ row.device_online ? '在线' : '离线' }}
          </el-tag>
        </template>
      </el-table-column>
      <el-table-column label="RPA 服务" width="110">
        <template #default="{ row }">
          <el-tag :type="row.rpa_online ? 'success' : 'danger'" size="small">
            {{ row.rpa_online ? '正常' : '异常/离线' }}
          </el-tag>
        </template>
      </el-table-column>
      <el-table-column label="最近心跳" min-width="200">
        <template #default="{ row }">
          <div class="muted">设备: {{ formatDateTime(row.device_heartbeat_at, '-') }}</div>
          <div class="muted">
            RPA: {{ formatDateTime(row.rpa_heartbeat_at, '-') }}
            <span v-if="row.rpa_service">({{ row.rpa_service }})</span>
          </div>
        </template>
      </el-table-column>
      <el-table-column prop="note" label="备注" min-width="120" show-overflow-tooltip />
      <el-table-column label="启用" width="70">
        <template #default="{ row }">
          <el-tag :type="row.enabled ? 'success' : 'info'" size="small">
            {{ row.enabled ? '是' : '否' }}
          </el-tag>
        </template>
      </el-table-column>
      <el-table-column label="操作" width="160" fixed="right">
        <template #default="{ row }">
          <el-button size="small" @click="openEdit(row)">编辑</el-button>
          <el-button size="small" type="danger" @click="onDelete(row)">删除</el-button>
        </template>
      </el-table-column>
    </el-table>

    <el-dialog v-model="show" :title="editing ? '编辑设备' : '添加设备'" width="480px" destroy-on-close>
      <el-form label-width="100px">
        <el-form-item label="device_id" required>
          <el-input v-model="form.device_id" :disabled="editing" placeholder="waai004" />
        </el-form-item>
        <el-form-item label="显示名">
          <el-input v-model="form.display_name" />
        </el-form-item>
        <el-form-item label="设备 IP">
          <el-input v-model.trim="form.ip_address" placeholder="例如 192.168.1.20" clearable />
          <div class="muted">填写 Worker 的 IP，支持 IPv4 和 IPv6，可留空。</div>
        </el-form-item>
        <el-form-item label="备注">
          <el-input v-model="form.note" type="textarea" :rows="2" />
        </el-form-item>
        <el-form-item label="启用">
          <el-switch v-model="form.enabled" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="show = false">取消</el-button>
        <el-button type="primary" :loading="saving" @click="onSave">保存</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<script setup>
defineOptions({ name: 'DevicesView' })

import { onActivated, onDeactivated, onMounted, onUnmounted, reactive, ref } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { createDevice, deleteDevice, listDevices, updateDevice } from '../api'
import { formatDateTime } from '../utils/datetime'
import { hasPerm } from '../auth'
import ManagedUpdateDialog from './ManagedUpdateDialog.vue'

const loading = ref(false)
const saving = ref(false)
const show = ref(false)
const editing = ref(false)
const rows = ref([])
/** 心跳状态定时刷新句柄 */
let pollTimer = null
const form = reactive({
  device_id: '',
  display_name: '',
  ip_address: '',
  note: '',
  enabled: true,
})

function openCreate() {
  editing.value = false
  form.device_id = ''
  form.display_name = ''
  form.ip_address = ''
  form.note = ''
  form.enabled = true
  show.value = true
}

function openEdit(row) {
  editing.value = true
  form.device_id = row.device_id
  form.display_name = row.display_name || ''
  form.ip_address = row.ip_address || ''
  form.note = row.note || ''
  form.enabled = !!row.enabled
  show.value = true
}

async function load({ silent = false } = {}) {
  if (!silent) loading.value = true
  try {
    rows.value = await listDevices()
  } catch (e) {
    if (!silent) {
      ElMessage.error(e?.response?.data?.detail || e.message || '加载失败')
    }
  } finally {
    if (!silent) loading.value = false
  }
}

async function onSave() {
  if (!form.device_id.trim()) {
    ElMessage.error('请填写 device_id')
    return
  }
  saving.value = true
  try {
    if (editing.value) {
      await updateDevice(form.device_id, {
        display_name: form.display_name,
        ip_address: form.ip_address,
        note: form.note,
        enabled: form.enabled,
      })
    } else {
      await createDevice({ ...form, device_id: form.device_id.trim() })
    }
    ElMessage.success('已保存')
    show.value = false
    await load()
  } catch (e) {
    const detail = e?.response?.data?.detail
    const validationError = Array.isArray(detail) && detail.some(
      (error) => error.loc?.includes('ip_address'),
    )
    ElMessage.error(validationError ? '请输入有效的 IPv4 或 IPv6 地址' : detail || e.message || '保存失败')
  } finally {
    saving.value = false
  }
}

async function onDelete(row) {
  try {
    await ElMessageBox.confirm(`删除设备 ${row.device_id}？`, '确认', { type: 'warning' })
    await deleteDevice(row.device_id)
    ElMessage.success('已删除')
    await load()
  } catch (e) {
    if (e === 'cancel' || e === 'close') return
    ElMessage.error(e?.response?.data?.detail || e.message || '删除失败')
  }
}

function startPoll() {
  stopPoll()
  // 与 Worker 心跳间隔对齐，静默刷新在线状态
  pollTimer = setInterval(() => load({ silent: true }), 30000)
}

function stopPoll() {
  if (pollTimer) {
    clearInterval(pollTimer)
    pollTimer = null
  }
}

onMounted(() => {
  // 首次进入才拉全量；KeepAlive 回页走 onActivated，有数据则不重拉。
  void load()
  startPoll()
})

onActivated(() => {
  startPoll()
})

onDeactivated(() => {
  stopPoll()
})

onUnmounted(() => {
  stopPoll()
})
</script>

<style scoped>
.toolbar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
  margin-bottom: 8px;
}
.muted {
  font-size: 12px;
  color: #909399;
  line-height: 1.4;
}
</style>
