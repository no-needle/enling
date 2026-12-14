<template>
  <div>
    <!-- 工具栏用 div，避免「更新并重启」弹层挂在 el-form 里被当成表单项布局 -->
    <div class="toolbar">
      <el-button type="success" @click="openCreate">添加设备</el-button>
      <el-button @click="load">刷新</el-button>
      <el-input v-model="search" clearable class="list-search"
        aria-label="搜索设备" placeholder="搜索设备编号、名称、IP 或备注" />
      <ManagedUpdateDialog v-if="hasPerm('user:admin') && hasPerm('role:admin')" :devices="rows" />
    </div>

    <el-radio-group v-model="deviceView" @change="refreshSnapshots">
      <el-radio-button value="list">列表</el-radio-button>
      <el-radio-button value="cards">卡片</el-radio-button>
    </el-radio-group>
    <div v-if="deviceView === 'cards'" class="device-cards">
      <el-empty v-if="!pageRows.length && !loading" description="没有符合条件的设备" />
      <el-card v-for="row in pageRows" :key="row.device_id">
        <button class="device-snapshot" type="button" :disabled="!canPreview(row)" @click="openDesktop(row)">
          <img v-if="snapshots[row.device_id]" :src="snapshots[row.device_id]" alt="远程桌面快照">
          <span v-else>{{ canPreview(row) ? '等待桌面快照' : '远程桌面不可用' }}</span>
        </button>
        <p>{{ row.display_name || row.device_id }} · {{ row.device_online ? '在线' : '离线' }}</p>
        <el-button size="small" @click="openEdit(row)">编辑</el-button>
      </el-card>
    </div>
    <iframe v-if="snapshotUrl" ref="snapshotFrame" :src="snapshotUrl" class="snapshot-capture"
      title="获取设备快照" tabindex="-1" aria-hidden="true" referrerpolicy="no-referrer" @load="requestSnapshot" />
    <el-table v-if="deviceView === 'list'" :data="pageRows" v-loading="loading" border stripe>
      <el-table-column type="index" :index="offset + 1" label="序号" width="70" align="center" />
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
      <el-table-column label="操作" width="245" fixed="right">
        <template #default="{ row }">
          <el-button v-if="hasPerm('device:write')" size="small"
            :disabled="!row.enabled || !row.mesh_node_id" @click="openDesktop(row)">远程连接</el-button>
          <el-button size="small" @click="openEdit(row)">编辑</el-button>
          <el-button size="small" type="danger" @click="onDelete(row)">删除</el-button>
        </template>
      </el-table-column>
    </el-table>
    <el-pagination class="list-pagination" v-model:current-page="page" v-model:page-size="pageSize"
      :total="filteredRows.length" :page-sizes="[10, 20, 50, 100]" layout="total, sizes, prev, pager, next" />

    <el-dialog v-model="desktopVisible" :title="desktopTitle" :width="desktopLayout.width" top="3vh" destroy-on-close
      @close="closeDesktop">
      <div ref="desktopPanel" v-loading="desktopLoading || (desktopUrl && !desktopSize && !desktopHelp)" class="desktop-frame-wrap">
        <div v-if="desktopSize && !desktopHelp" class="desktop-actions">
          <el-button size="small" @click="toggleDesktopFullscreen">
            {{ desktopFullscreen ? '退出全屏' : '全屏' }}
          </el-button>
        </div>
        <el-alert v-if="desktopError" :title="desktopError" type="error" :closable="false" />
        <div v-if="desktopHelp" class="desktop-help">
          <p>远程桌面未加载。首次连接测试站点时，Edge 可能要求确认站点证书。</p>
          <p>点击「打开连接」，核对测试站点地址。如果出现证书警告，在「高级」中选择继续访问，再回来点「重新连接」。</p>
          <el-button tag="a" :href="desktopSite" target="_blank" rel="noopener noreferrer">打开连接</el-button>
          <el-button type="primary" @click="openDesktop(desktopDevice)">重新连接</el-button>
        </div>
        <iframe v-if="desktopVisible && desktopUrl && !desktopHelp" ref="desktopFrame" :src="desktopUrl" :title="desktopTitle"
          class="desktop-frame" :style="{ height: desktopLayout.height }" @load="requestDesktopSize"
          :class="{ 'desktop-frame-pending': !desktopSize }"
          allow="fullscreen" referrerpolicy="no-referrer" />
      </div>
    </el-dialog>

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
        <el-form-item label="远程节点">
          <el-input v-model.trim="form.mesh_node_id" placeholder="MeshCentral 节点 ID" />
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

import { computed, onActivated, onDeactivated, onMounted, onUnmounted, reactive, ref, watch } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { createDevice, deleteDevice, listDevices, openDeviceDesktop, updateDevice } from '../api'
import { formatDateTime } from '../utils/datetime'
import { hasPerm } from '../auth'
import ManagedUpdateDialog from './ManagedUpdateDialog.vue'

const loading = ref(false)
const saving = ref(false)
const show = ref(false)
const editing = ref(false)
const rows = ref([])
const search = ref('')
const page = ref(1)
const pageSize = ref(20)
const filteredRows = computed(() => {
  const keyword = search.value.trim().toLowerCase()
  return rows.value.filter((row) =>
    [row.device_id, row.display_name, row.ip_address, row.note]
      .some((value) => String(value ?? '').toLowerCase().includes(keyword)))
})
const offset = computed(() => (page.value - 1) * pageSize.value)
const pageRows = computed(() => filteredRows.value.slice(offset.value, offset.value + pageSize.value))
// 搜索和切换每页条数时回到第一页，删除末页数据后回到有效页。
watch([search, pageSize], () => { page.value = 1 })
watch(() => filteredRows.value.length, (total) => {
  page.value = Math.min(page.value, Math.max(1, Math.ceil(total / pageSize.value)))
})
const deviceView = ref('list')
const snapshots = reactive(Object.create(null))
const snapshotUrl = ref('')
const snapshotFrame = ref(null)
let snapshotActive = false
let snapshotRunning = false
let finishSnapshot

function canPreview(row) {
  return hasPerm('device:write') && row.enabled && Boolean(row.mesh_node_id)
}

function requestSnapshot() {
  snapshotFrame.value?.contentWindow?.postMessage('taskhub:snapshot-request', new URL(snapshotUrl.value).origin)
}

function receiveSnapshot(event) {
  if (!snapshotUrl.value || event.source !== snapshotFrame.value?.contentWindow
    || event.origin !== new URL(snapshotUrl.value).origin || event.data?.type !== 'taskhub:snapshot') return
  const image = event.data.image
  if (typeof image === 'string' && image.startsWith('data:image/jpeg;base64,') && image.length < 500000) {
    finishSnapshot?.(image)
  }
}

function shouldCapture() {
  return snapshotActive && deviceView.value === 'cards' && !desktopVisible.value && !document.hidden
}

async function refreshSnapshots() {
  if (!shouldCapture()) {
    finishSnapshot?.()
    return
  }
  if (snapshotRunning) return
  snapshotRunning = true
  try {
    for (const row of pageRows.value.filter(canPreview)) {
      if (!shouldCapture()) break
      try {
        const url = await openDeviceDesktop(row.device_id, { preview: true })
        if (!shouldCapture()) break
        const image = await new Promise((resolve) => {
          const timer = setTimeout(() => finishSnapshot?.(), 10000)
          finishSnapshot = (value) => {
            clearTimeout(timer)
            finishSnapshot = undefined
            snapshotUrl.value = ''
            resolve(value)
          }
          snapshotUrl.value = url
        })
        if (image) snapshots[row.device_id] = image
      } catch {
        // 单个节点签发失败不影响其他卡片。
      }
    }
  } finally {
    snapshotRunning = false
  }
}
const desktopVisible = ref(false)
const desktopLoading = ref(false)
const desktopTitle = ref('')
const desktopUrl = ref('')
const desktopError = ref('')
const desktopFrame = ref(null)
const desktopPanel = ref(null)
const desktopFullscreen = ref(false)
const desktopSize = ref(null)
const desktopHelp = ref(false)
const desktopDevice = ref(null)
const desktopSite = computed(() => desktopUrl.value ? new URL(desktopUrl.value).origin : '')
let desktopReadyTimer
const viewport = ref({ width: window.innerWidth, height: window.innerHeight })
const desktopLayout = computed(() => {
  if (!desktopSize.value) return { width: 'min(900px, 96vw)', height: 'min(74vh, 900px)' }
  const { width, height, chromeHeight } = desktopSize.value
  const scale = Math.min(1, (viewport.value.width * 0.96 - 32) / width,
    (viewport.value.height * 0.88 - 80 - chromeHeight) / height)
  return {
    width: `${Math.floor(width * scale) + 32}px`,
    height: `${Math.ceil(height * scale) + chromeHeight}px`,
  }
})
let desktopRequest = 0
/** 心跳状态定时刷新句柄 */
let pollTimer = null
const form = reactive({
  device_id: '',
  display_name: '',
  ip_address: '',
  mesh_node_id: '',
  note: '',
  enabled: true,
})

function openCreate() {
  editing.value = false
  form.device_id = ''
  form.display_name = ''
  form.ip_address = ''
  form.mesh_node_id = ''
  form.note = ''
  form.enabled = true
  show.value = true
}

function openEdit(row) {
  editing.value = true
  form.device_id = row.device_id
  form.display_name = row.display_name || ''
  form.ip_address = row.ip_address || ''
  form.mesh_node_id = row.mesh_node_id || ''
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

async function openDesktop(row) {
  finishSnapshot?.()
  const request = ++desktopRequest
  clearTimeout(desktopReadyTimer)
  desktopDevice.value = row
  desktopHelp.value = false
  desktopTitle.value = `远程桌面 · ${row.display_name || row.device_id}`
  desktopUrl.value = ''
  desktopSize.value = null
  desktopError.value = ''
  desktopLoading.value = true
  desktopVisible.value = true
  try {
    const url = await openDeviceDesktop(row.device_id)
    if (request === desktopRequest) {
      desktopUrl.value = url
      // 浏览器内部的证书错误页无法跨域读取，以桌面尺寸回报确认嵌入成功。
      desktopReadyTimer = setTimeout(() => {
        if (request === desktopRequest && !desktopSize.value) desktopHelp.value = true
      }, 8000)
    }
  } catch (e) {
    if (request === desktopRequest) desktopError.value = e?.response?.data?.detail || '无法打开远程桌面'
  } finally {
    if (request === desktopRequest) desktopLoading.value = false
  }
}

function closeDesktop() {
  if (desktopFullscreen.value) void document.exitFullscreen().catch(() => {})
  clearTimeout(desktopReadyTimer)
  // 摘除 iframe，避免离开设备页后缓存的组件继续占用远程会话。
  desktopRequest += 1
  desktopUrl.value = ''
  desktopVisible.value = false
}

async function toggleDesktopFullscreen() {
  try {
    if (desktopFullscreen.value) await document.exitFullscreen()
    else await desktopPanel.value.requestFullscreen()
  } catch {
    ElMessage.warning('当前浏览器未能切换全屏')
  }
}

function syncDesktopFullscreen() {
  desktopFullscreen.value = document.fullscreenElement === desktopPanel.value && Boolean(desktopPanel.value)
}

function requestDesktopSize() {
  if (desktopUrl.value) {
    desktopFrame.value?.contentWindow?.postMessage('taskhub:desktop-size-request', new URL(desktopUrl.value).origin)
  }
}

function receiveDesktopSize(event) {
  if (!desktopVisible.value || !desktopUrl.value || event.source !== desktopFrame.value?.contentWindow
    || event.origin !== new URL(desktopUrl.value).origin || event.data?.type !== 'taskhub:desktop-size') return
  const { width, height, chromeHeight } = event.data
  if (![width, height, chromeHeight].every(Number.isFinite) || width < 160 || height < 120
    || width > 16384 || height > 16384 || chromeHeight < 0 || chromeHeight > 120) return
  desktopSize.value = { width, height, chromeHeight }
  clearTimeout(desktopReadyTimer)
}

function updateViewport() {
  viewport.value = { width: window.innerWidth, height: window.innerHeight }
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
        mesh_node_id: form.mesh_node_id,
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
  pollTimer = setInterval(async () => {
    await load({ silent: true })
    void refreshSnapshots()
  }, 30000)
}

function stopPoll() {
  if (pollTimer) {
    clearInterval(pollTimer)
    pollTimer = null
  }
}

onMounted(() => {
  snapshotActive = true
  window.addEventListener('message', receiveSnapshot)
  document.addEventListener('fullscreenchange', syncDesktopFullscreen)
  window.addEventListener('message', receiveDesktopSize)
  window.addEventListener('resize', updateViewport)
  // 首次进入才拉全量；KeepAlive 回页走 onActivated，有数据则不重拉。
  void load()
  startPoll()
})

onActivated(() => {
  snapshotActive = true
  void refreshSnapshots()
  startPoll()
})

onDeactivated(() => {
  snapshotActive = false
  finishSnapshot?.()
  closeDesktop()
  stopPoll()
})

onUnmounted(() => {
  snapshotActive = false
  finishSnapshot?.()
  window.removeEventListener('message', receiveSnapshot)
  document.removeEventListener('fullscreenchange', syncDesktopFullscreen)
  clearTimeout(desktopReadyTimer)
  window.removeEventListener('message', receiveDesktopSize)
  window.removeEventListener('resize', updateViewport)
  stopPoll()
})
</script>

<style scoped>
.list-search { width: min(100%, 280px); }
.list-pagination { justify-content: flex-end; margin-top: 12px; flex-wrap: wrap; }
.device-cards {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(min(100%, 260px), 1fr));
  gap: 12px;
  margin-top: 12px;
}
.device-snapshot {
  display: grid;
  place-items: center;
  width: 100%;
  aspect-ratio: 16 / 9;
  background: #111827;
  color: #fff;
  border: 0;
  padding: 0;
  cursor: pointer;
}
.device-snapshot img { width: 100%; height: 100%; object-fit: contain; }
.snapshot-capture {
  position: fixed;
  left: -10000px;
  width: 480px;
  height: 320px;
  border: 0;
}
.desktop-frame-wrap {
  min-height: 48px;
}
.desktop-actions {
  display: flex;
  justify-content: flex-end;
  padding: 4px 8px;
  background: #f3f4f6;
}
.desktop-frame-wrap:fullscreen {
  display: flex;
  flex-direction: column;
  background: #111827;
}
.desktop-frame-wrap:fullscreen .desktop-frame {
  flex: 1;
  min-height: 0;
  height: auto !important;
}
.desktop-frame-pending {
  visibility: hidden;
}
.desktop-help {
  padding: 8px 0 16px;
}
.desktop-frame {
  display: block;
  width: 100%;
  border: 0;
}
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
