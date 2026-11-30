<template>
  <div>
    <el-form :inline="true" class="toolbar">
      <el-form-item label="关键词">
        <el-input
          v-model="filter.q"
          clearable
          placeholder="task_id / job / 设备 / error"
          style="width: 200px"
          @keyup.enter="load"
        />
      </el-form-item>
      <el-form-item label="应用">
        <el-select v-model="filter.job" clearable filterable placeholder="全部" style="width: 160px">
          <el-option
            v-for="a in allApps"
            :key="a.job_name"
            :label="a.display_name || a.job_name"
            :value="a.job_name"
          />
        </el-select>
      </el-form-item>
      <el-form-item label="device_id">
        <el-input v-model="filter.device_id" clearable placeholder="全部" style="width: 120px" />
      </el-form-item>
      <el-form-item label="状态">
        <el-select v-model="filter.status" clearable placeholder="全部" style="width: 120px">
          <el-option v-for="s in statuses" :key="s" :label="s" :value="s" />
        </el-select>
      </el-form-item>
      <el-form-item>
        <el-button type="primary" @click="load">查询</el-button>
        <el-button type="success" @click="openCreate">创建任务</el-button>
      </el-form-item>
    </el-form>

    <div class="batch-bar">
      <span class="ws-status" :class="wsOk ? 'on' : 'off'">
        {{ wsOk ? '实时连接' : '实时断开' }}
      </span>
      <span>已选 {{ selected.length }} 条</span>
      <el-button
        size="small"
        type="primary"
        :disabled="!selected.length"
        @click="batch('run_now')"
      >
        批量立即执行
      </el-button>
      <el-button size="small" :disabled="!selected.length" @click="batch('pause')">批量暂停</el-button>
      <el-button size="small" type="warning" :disabled="!selected.length" @click="batch('resume')">
        批量重启
      </el-button>
      <el-button size="small" :disabled="!selected.length" @click="batch('cancel')">批量取消</el-button>
      <el-button size="small" type="danger" :disabled="!selected.length" @click="batch('delete')">
        批量删除
      </el-button>
    </div>

    <el-table
      :data="rows"
      v-loading="loading"
      border
      stripe
      @selection-change="onSel"
    >
      <el-table-column type="selection" width="42" />
      <el-table-column prop="task_id" label="task_id" min-width="150" />
      <el-table-column label="应用" width="140">
        <template #default="{ row }">
          <div>{{ appDisplayName(row.job) }}</div>
          <div v-if="appDisplayName(row.job) !== row.job" class="muted">{{ row.job }}</div>
        </template>
      </el-table-column>
      <el-table-column prop="priority" label="优先级" width="70" />
      <el-table-column label="设备" width="110">
        <template #default="{ row }">
          {{ row.device_id || '任意' }}
        </template>
      </el-table-column>
      <el-table-column label="计划" width="150">
        <template #default="{ row }">
          <div>{{ scheduleLabel(row) }}</div>
          <div v-if="row.next_run_at" class="muted">{{ row.next_run_at }}</div>
        </template>
      </el-table-column>
      <el-table-column prop="status" label="状态" width="90" />
      <el-table-column label="参数" min-width="160">
        <template #default="{ row }">
          <code class="json">{{ shortJson(row.payload) }}</code>
        </template>
      </el-table-column>
      <el-table-column prop="error" label="error" min-width="100" show-overflow-tooltip />
      <el-table-column label="操作" width="360" fixed="right">
        <template #default="{ row }">
          <el-button
            size="small"
            type="primary"
            :disabled="row.status === '执行中'"
            @click="onRunNow(row)"
          >
            立即执行
          </el-button>
          <el-button
            size="small"
            :disabled="row.status !== '计划中' && row.status !== '排队中'"
            @click="onPause(row)"
          >
            暂停
          </el-button>
          <el-button size="small" type="warning" @click="onRequeue(row)">重启</el-button>
          <el-button
            size="small"
            :disabled="row.status === '成功' || row.status === '失败'"
            @click="onCancel(row)"
          >
            取消
          </el-button>
          <el-button size="small" type="danger" @click="onDelete(row)">删除</el-button>
        </template>
      </el-table-column>
    </el-table>

    <el-dialog v-model="showCreate" title="创建任务" width="640px" destroy-on-close>
      <el-form label-width="120px">
        <el-form-item label="应用" required>
          <el-select
            v-model="form.job"
            filterable
            placeholder="请先在「应用」中添加，再在此选择"
            style="width: 100%"
            @change="onAppChange"
          >
            <el-option
              v-for="a in apps"
              :key="a.job_name"
              :label="`${a.display_name || a.job_name} (${a.job_name})`"
              :value="a.job_name"
            />
          </el-select>
        </el-form-item>
        <el-form-item label="env_packages">
          <el-input v-model="form.env_packages_text" placeholder="选应用后自动填充，可改" />
        </el-form-item>
        <el-form-item label="店铺">
          <el-select
            v-model="form.shop_key"
            clearable
            filterable
            placeholder="可选；写入销售店铺等到参数"
            style="width: 100%"
            @change="onShopChange"
          >
            <el-option
              v-for="s in shops"
              :key="s.shop_key"
              :label="`${s.name} (${s.channel || s.shop_key})`"
              :value="s.shop_key"
            />
          </el-select>
        </el-form-item>
        <el-form-item v-if="form.shop_key" label="子账号">
          <el-select
            v-model="form.account_name"
            clearable
            filterable
            placeholder="可选"
            style="width: 100%"
          >
            <el-option
              v-for="a in shopAccounts"
              :key="a.account_name"
              :label="a.account_name"
              :value="a.account_name"
            />
          </el-select>
        </el-form-item>
        <el-form-item label="优先级">
          <el-input-number v-model="form.priority" :min="0" :max="9999" />
          <span class="hint">数字越大越先执行</span>
        </el-form-item>
        <el-form-item label="指定设备">
          <el-switch v-model="form.assign_device" />
        </el-form-item>
        <el-form-item v-if="form.assign_device" label="设备" required>
          <el-select
            v-model="form.device_id"
            filterable
            allow-create
            default-first-option
            placeholder="从设备列表选择或手输"
            style="width: 100%"
          >
            <el-option
              v-for="d in devices"
              :key="d.device_id"
              :label="`${d.display_name || d.device_id} (${d.device_id})`"
              :value="d.device_id"
            />
          </el-select>
        </el-form-item>
        <el-form-item label="定时计划" required>
          <el-radio-group v-model="form.schedule_type">
            <el-radio-button value="immediate">立即</el-radio-button>
            <el-radio-button value="once_at">定点一次</el-radio-button>
            <el-radio-button value="cron">Cron</el-radio-button>
          </el-radio-group>
        </el-form-item>
        <el-form-item v-if="form.schedule_type === 'once_at'" label="执行时间" required>
          <el-date-picker
            v-model="form.once_at"
            type="datetime"
            value-format="YYYY-MM-DDTHH:mm:ss"
            placeholder="选择时间"
            style="width: 100%"
          />
        </el-form-item>
        <el-form-item v-if="form.schedule_type === 'cron'" label="Cron 表达式" required>
          <el-input v-model="form.cron_expr" placeholder="*/5 * * * *" />
        </el-form-item>
        <el-form-item label="任务参数 JSON" required>
          <el-input v-model="form.payload_text" type="textarea" :rows="10" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="showCreate = false">取消</el-button>
        <el-button type="primary" :loading="creating" @click="onCreate">创建</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<script setup>
import { computed, onMounted, onUnmounted, reactive, ref } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import {
  batchDispatch,
  cancelDispatch,
  connectTaskSocket,
  createDispatch,
  deleteDispatch,
  listApps,
  listDevices,
  listDispatch,
  listShops,
  pauseDispatch,
  requeueDispatch,
  runNowDispatch,
} from '../api'

const statuses = ['计划中', '排队中', '已暂停', '执行中', '成功', '失败']
const loading = ref(false)
const creating = ref(false)
const showCreate = ref(false)
const rows = ref([])
const selected = ref([])
const apps = ref([])
const allApps = ref([])
const shops = ref([])
const devices = ref([])
const wsOk = ref(false)
let ws = null
let wsRetryTimer = null
const filter = reactive({ q: '', job: '', device_id: '', status: '' })
const form = reactive({
  job: '',
  env_packages_text: '',
  priority: 0,
  assign_device: false,
  device_id: '',
  shop_key: '',
  account_name: '',
  schedule_type: 'immediate',
  once_at: '',
  cron_expr: '*/5 * * * *',
  payload_text: '{\n  "mode": "once"\n}',
})

const shopAccounts = computed(() => {
  const s = shops.value.find((x) => x.shop_key === form.shop_key)
  return (s?.accounts || []).filter((a) => a.enabled)
})

function shortJson(obj) {
  try {
    const s = JSON.stringify(obj ?? {})
    return s.length > 80 ? s.slice(0, 80) + '…' : s
  } catch {
    return ''
  }
}

function scheduleLabel(row) {
  const t = row.schedule_type || 'immediate'
  if (t === 'immediate') return '立即'
  if (t === 'once_at') return '定点一次'
  if (t === 'cron') return `cron ${row.schedule_expr || ''}`.trim()
  return t
}

/** 应用列：优先显示中文名，找不到则回退 job_name */
function appDisplayName(job) {
  const name = (job || '').trim()
  if (!name) return '-'
  const a = allApps.value.find((x) => x.job_name === name)
  return (a && a.display_name) || name
}

function onSel(rowsSel) {
  selected.value = rowsSel
}

function onAppChange(jobName) {
  const a = apps.value.find((x) => x.job_name === jobName)
  if (!a) return
  form.env_packages_text = (a.env_packages || []).join(', ')
  form.payload_text = JSON.stringify(a.default_payload || {}, null, 2)
}

function onShopChange() {
  form.account_name = ''
}

async function openCreate() {
  showCreate.value = true
  try {
    const [appItems, shopItems, deviceItems] = await Promise.all([
      listApps({ enabled_only: true }),
      listShops({ enabled_only: true }),
      listDevices({ enabled_only: true }),
    ])
    apps.value = appItems
    shops.value = shopItems
    devices.value = deviceItems
    if (!apps.value.length) {
      ElMessage.warning('暂无启用应用，请先到「应用」页添加')
      form.job = ''
      return
    }
    if (!form.job || !apps.value.some((a) => a.job_name === form.job)) {
      form.job = apps.value[0].job_name
      onAppChange(form.job)
    }
    if (!form.device_id && devices.value.length) {
      form.device_id = devices.value[0].device_id
    }
  } catch (e) {
    ElMessage.error(e?.response?.data?.detail || e.message || '加载失败')
  }
}

async function load() {
  loading.value = true
  try {
    rows.value = await listDispatch({
      q: filter.q || undefined,
      job: filter.job || undefined,
      device_id: filter.device_id || undefined,
      status: filter.status || undefined,
    })
  } catch (e) {
    ElMessage.error(e?.response?.data?.detail || e.message || '加载失败')
  } finally {
    loading.value = false
  }
}

async function onCreate() {
  let payload = {}
  try {
    payload = JSON.parse(form.payload_text || '{}')
  } catch {
    ElMessage.error('任务参数不是合法 JSON')
    return
  }
  if (!form.job?.trim()) {
    ElMessage.error('请选择应用')
    return
  }
  if (form.assign_device && !form.device_id?.trim()) {
    ElMessage.error('请填写 device_id')
    return
  }
  let schedule_expr = ''
  if (form.schedule_type === 'once_at') {
    if (!form.once_at) {
      ElMessage.error('请选择执行时间')
      return
    }
    schedule_expr = form.once_at.endsWith('Z') ? form.once_at : `${form.once_at}Z`
  } else if (form.schedule_type === 'cron') {
    schedule_expr = form.cron_expr?.trim() || ''
    if (!schedule_expr) {
      ElMessage.error('请填写 Cron')
      return
    }
  }

  creating.value = true
  try {
    await createDispatch({
      job: form.job.trim(),
      payload,
      env_packages: form.env_packages_text
        .split(/[,，\s]+/)
        .map((x) => x.trim())
        .filter(Boolean),
      assign_device: !!form.assign_device,
      device_id: form.assign_device ? form.device_id.trim() : '',
      shop_key: form.shop_key || '',
      account_name: form.account_name || '',
      priority: Number(form.priority) || 0,
      schedule_type: form.schedule_type,
      schedule_expr,
    })
    ElMessage.success('已创建')
    showCreate.value = false
    await load()
  } catch (e) {
    const detail = e?.response?.data?.detail
    ElMessage.error(
      typeof detail === 'string'
        ? detail
        : Array.isArray(detail)
          ? detail.map((x) => x.msg || x).join('; ')
          : e.message || '创建失败',
    )
  } finally {
    creating.value = false
  }
}

async function onPause(row) {
  try {
    await pauseDispatch(row.task_id)
    ElMessage.success('已暂停')
    await load()
  } catch (e) {
    ElMessage.error(e?.response?.data?.detail || e.message || '暂停失败')
  }
}

async function onCancel(row) {
  try {
    await cancelDispatch(row.task_id)
    ElMessage.success('已取消')
    await load()
  } catch (e) {
    ElMessage.error(e?.response?.data?.detail || e.message || '取消失败')
  }
}

async function onRunNow(row) {
  try {
    await runNowDispatch(row.task_id)
    ElMessage.success('已立即入队，等待设备领取')
    await load()
  } catch (e) {
    ElMessage.error(e?.response?.data?.detail || e.message || '立即执行失败')
  }
}

async function onRequeue(row) {
  try {
    await requeueDispatch(row.task_id)
    ElMessage.success('已重启入队')
    await load()
  } catch (e) {
    ElMessage.error(e?.response?.data?.detail || e.message || '重启失败')
  }
}

async function onDelete(row) {
  try {
    await ElMessageBox.confirm(`删除任务 ${row.task_id}？`, '确认', { type: 'warning' })
    await deleteDispatch(row.task_id)
    ElMessage.success('已删除')
    await load()
  } catch (e) {
    if (e === 'cancel' || e === 'close') return
    ElMessage.error(e?.response?.data?.detail || e.message || '删除失败')
  }
}

async function batch(action) {
  const ids = selected.value.map((r) => r.task_id)
  const labels = {
    run_now: '立即执行',
    pause: '暂停',
    resume: '重启',
    cancel: '取消',
    delete: '删除',
  }
  try {
    await ElMessageBox.confirm(
      `对 ${ids.length} 条任务执行「${labels[action] || action}」？`,
      '批量操作',
      { type: action === 'delete' ? 'warning' : 'info' },
    )
    const res = await batchDispatch({ action, task_ids: ids })
    ElMessage.success(`完成：成功 ${res.ok_count}，失败 ${res.fail_count}`)
    await load()
  } catch (e) {
    if (e === 'cancel' || e === 'close') return
    ElMessage.error(e?.response?.data?.detail || e.message || '批量失败')
  }
}

function rowMatchesFilter(row) {
  if (filter.job && row.job !== filter.job) return false
  if (filter.device_id && row.device_id !== filter.device_id) return false
  if (filter.status && row.status !== filter.status) return false
  if (filter.q) {
    const q = filter.q.toLowerCase()
    const blob = `${row.task_id} ${row.job} ${row.device_id || ''} ${row.error || ''}`.toLowerCase()
    if (!blob.includes(q)) return false
  }
  return true
}

function applyWsEvent(msg) {
  if (!msg || !msg.type) return
  if (msg.type === 'hello') {
    wsOk.value = true
    return
  }
  if (msg.type === 'task_deleted') {
    const tid = msg.task_id || msg.task?.task_id
    if (!tid) return
    rows.value = rows.value.filter((r) => r.task_id !== tid)
    return
  }
  if (msg.type === 'task_updated' || msg.type === 'task_created') {
    const task = msg.task
    if (!task?.task_id) return
    const idx = rows.value.findIndex((r) => r.task_id === task.task_id)
    if (!rowMatchesFilter(task)) {
      if (idx >= 0) rows.value.splice(idx, 1)
      return
    }
    if (idx >= 0) {
      rows.value[idx] = { ...rows.value[idx], ...task }
    } else {
      rows.value.unshift(task)
    }
  }
}

function startWs() {
  stopWs()
  try {
    ws = connectTaskSocket((msg) => applyWsEvent(msg))
    ws.onopen = () => {
      wsOk.value = true
    }
    ws.onclose = () => {
      wsOk.value = false
      wsRetryTimer = setTimeout(startWs, 3000)
    }
    ws.onerror = () => {
      wsOk.value = false
    }
  } catch {
    wsOk.value = false
    wsRetryTimer = setTimeout(startWs, 5000)
  }
}

function stopWs() {
  if (wsRetryTimer) {
    clearTimeout(wsRetryTimer)
    wsRetryTimer = null
  }
  if (ws) {
    try {
      ws.onclose = null
      ws.close()
    } catch {
      /* ignore */
    }
    ws = null
  }
  wsOk.value = false
}

onMounted(async () => {
  try {
    allApps.value = await listApps()
  } catch {
    allApps.value = []
  }
  await load()
  startWs()
})

onUnmounted(() => {
  stopWs()
})
</script>

<style scoped>
.toolbar {
  margin-bottom: 8px;
}
.batch-bar {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-bottom: 10px;
}
.ws-status {
  font-size: 12px;
  padding: 2px 8px;
  border-radius: 4px;
}
.ws-status.on {
  background: #e1f3d8;
  color: #67c23a;
}
.ws-status.off {
  background: #f4f4f5;
  color: #909399;
}
.json {
  font-size: 12px;
  color: #606266;
}
.muted {
  font-size: 11px;
  color: #909399;
}
.hint {
  margin-left: 8px;
  font-size: 12px;
  color: #909399;
}
</style>
