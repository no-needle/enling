<template>
  <div class="management-page">
    <CatalogGrid title="设备" :rows="rows" :loading="loading" row-key="device_id"
      :search-fields="['device_id', 'display_name', 'ip_address', 'note']"
      :selectors="deviceFilters" placeholder="搜索设备编号、名称、IP 或备注"
      @page-rows="pageRows = $event">
      <template #actions>
        <el-radio-group v-model="deviceView" @change="refreshSnapshots">
          <el-radio-button value="list">列表</el-radio-button>
          <el-radio-button value="cards">卡片</el-radio-button>
        </el-radio-group>
        <el-button type="primary" @click="openCreate">添加设备</el-button>
        <el-button @click="load">刷新</el-button>
        <ManagedUpdateDialog v-if="hasPerm('user:admin') && hasPerm('role:admin')" :devices="rows" />
      </template>
      <template v-if="deviceView === 'cards'" #cards="{ rows: cards }">
        <div class="device-cards" v-loading="loading">
          <el-empty v-if="!cards.length && !loading" description="没有符合条件的设备" />
          <article v-for="row in cards" :key="row.device_id" class="device-tile">
            <button class="device-snapshot" type="button" :aria-label="'远程连接 ' + (row.display_name || row.device_id)" :disabled="!canPreview(row) || !row.mesh_node_id" @click="openDesktop(row)">
              <img v-if="canPreview(row) && snapshots[row.device_id]" :src="snapshots[row.device_id]" alt="远程桌面快照">
              <span v-else>{{ canPreview(row) ? '等待桌面快照' : '远程桌面不可用' }}</span>
            </button>
            <!-- 遮罩与远控入口并列，避免按钮嵌套或点击编辑时打开远程桌面。 -->
            <div class="device-overlay">
              <small v-if="canPreview(row) && confirmed[row.device_id]">画面确认于 {{ new Date(confirmed[row.device_id]).toLocaleTimeString() }}</small>
              <div class="device-identity">
                <strong :title="row.display_name || row.device_id">{{ row.device_id }}</strong>
                <span class="device-status" :class="{ online: row.device_online }">· {{ row.device_online ? '在线' : '离线' }}</span>
              </div>
              <div class="device-actions">
                <el-button link :disabled="!row.running_tasks" @click="activeDevice = row.device_id">
                  并发占用 {{ row.active_count ?? 0 }}/{{ row.max_concurrency ?? 3 }}
                </el-button>
                <el-button size="small" @click="openEdit(row)">编辑</el-button>
              </div>
            </div>
          </article>
        </div>
      </template>
      <el-table-column prop="device_id" label="device_id" min-width="120" />
      <el-table-column label="并发占用" width="100" align="center">
        <template #default="{ row }">
          <el-button link :type="row.active_count >= row.max_concurrency ? 'warning' : 'primary'"
            :disabled="!row.running_tasks" @click="activeDevice = row.device_id">
            {{ row.active_count ?? 0 }}/{{ row.max_concurrency ?? 3 }}
          </el-button>
        </template>
      </el-table-column>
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
    </CatalogGrid>
    <iframe v-if="snapshotUrl" ref="snapshotFrame" :src="snapshotUrl" class="snapshot-capture"
      title="获取设备快照" tabindex="-1" aria-hidden="true" referrerpolicy="no-referrer" @load="requestSnapshot" />

    <el-dialog v-model="desktopVisible" :title="desktopTitle" :width="desktopLayout.width" top="3vh" destroy-on-close
      @close="closeDesktop">
      <div ref="desktopPanel" v-loading="desktopLoading || (desktopUrl && !desktopSize && !desktopHelp)" class="desktop-frame-wrap">
        <div v-if="desktopSize && !desktopHelp" class="desktop-actions">
          <el-radio-group v-model="quality" size="small" @change="sendQuality">
            <el-radio-button value="fast">流畅</el-radio-button>
            <el-radio-button value="normal">均衡</el-radio-button>
            <el-radio-button value="fine">高清</el-radio-button>
          </el-radio-group>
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

    <el-dialog :model-value="!!activeDevice" @close="activeDevice = ''" :title="activeDevice + ' · 正在执行的任务'" width="520px">
      <el-table :data="runningTasks" empty-text="当前没有运行中的任务">
        <el-table-column prop="task_id" label="任务 ID" />
        <el-table-column prop="job" label="应用" />
      </el-table>
    </el-dialog>
    <el-dialog v-model="show" :title="editing ? '编辑设备' : '添加设备'" width="480px" destroy-on-close>
      <el-form label-width="100px">
        <el-form-item label="最大并发数" required>
          <el-input-number v-model="form.max_concurrency" :min="1" :max="9" :precision="0" />
          <small>所有应用合计，调低后不打断已领取的任务。</small>
        </el-form-item>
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
import { getJwt, hasPerm } from '../auth'
import CatalogGrid from '../components/CatalogGrid.vue'
import ManagedUpdateDialog from './ManagedUpdateDialog.vue'

const loading = ref(false)
const saving = ref(false)
const show = ref(false)
const editing = ref(false)
const rows = ref([])
// 只保留设备编号，静默刷新列表后弹窗也能同步显示最新占用。
const activeDevice = ref('')
const runningTasks = computed(() => rows.value.find(row => row.device_id === activeDevice.value)?.running_tasks || [])
const deviceFilters = [
  { key: 'device_id', name: 'display_name', label: '设备' },
  { key: 'device_online', label: '在线状态', options: [{ value: true, label: '在线' }, { value: false, label: '离线' }] },
]
const pageRows = ref([])
const visibleIds = computed(() => JSON.stringify(pageRows.value.filter(canPreview).map(row => [row.device_id, row.mesh_node_id])))
const deviceView = ref('list')
const snapshots = reactive(Object.create(null))
const snapshotUrl = ref('')
const snapshotFrame = ref(null)
let snapshotActive = false
let snapshotRunning = false
let finishSnapshot

function canPreview(row) {
  return hasPerm('device:write') && row.enabled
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

const confirmed = reactive(Object.create(null))
const streamed = Object.create(null)
let feed, retryTimer, fallbackTimer, expiryTimer
function resetFeed() {
  clearTimeout(retryTimer)
  clearInterval(fallbackTimer)
  clearInterval(expiryTimer)
  finishSnapshot?.()
  if (feed) {
    feed.onclose = null
    feed.close()
    feed = null
  }
}

// 仅订阅当前页。旧设备等一个采集周期后再尝试 MeshCentral，避免每轮重复建连。
function refreshSnapshots() {
  if (!shouldCapture()) return resetFeed()
  if (fallbackTimer) return
  const ids = pageRows.value.filter(canPreview).map(row => row.device_id)
  if (!ids.length) return
  function connect() {
    const ws = new WebSocket((location.protocol === 'https:' ? 'wss://' : 'ws://') + location.host + '/api/ws/previews')
    feed = ws
    ws.onopen = () => ws.send(JSON.stringify({ ids, token: getJwt() }))
    ws.onmessage = ({ data }) => {
      if (ws !== feed || !shouldCapture()) return
      const { device, image, at } = JSON.parse(data)
      if (!ids.includes(device) || !Number.isFinite(at)) return
      if (image?.startsWith('data:image/jpeg;base64,')) snapshots[device] = image
      if (snapshots[device]) {
        confirmed[device] = at * 1000
        streamed[device] = Date.now()
      }
    }
    ws.onclose = () => {
      if (ws === feed && shouldCapture()) retryTimer = setTimeout(connect, 10000)
    }
  }
  connect()
  fallbackTimer = setTimeout(() => {
    void legacySnapshots()
    fallbackTimer = setInterval(legacySnapshots, 30000)
  }, 12000)
  expiryTimer = setInterval(() => {
    for (const id of Object.keys(confirmed)) {
      if (Date.now() - (streamed[id] || confirmed[id]) > 60000) {
        delete snapshots[id]
        delete confirmed[id]
      }
    }
  }, 3000)
}

async function legacySnapshots() {
  if (!shouldCapture()) {
    finishSnapshot?.()
    return
  }
  if (snapshotRunning) return
  snapshotRunning = true
  const requestedIds = visibleIds.value
  try {
    for (const row of pageRows.value.filter(canPreview)) {
      // 只有已绑定远控的设备能使用旧版 iframe 回退。
      if (!row.mesh_node_id) continue
      if (Date.now() - streamed[row.device_id] < 15000) continue
      if (!shouldCapture() || requestedIds !== visibleIds.value) break
      try {
        const url = await openDeviceDesktop(row.device_id, { preview: true })
        if (!shouldCapture() || requestedIds !== visibleIds.value) break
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
        if (image && shouldCapture() && Date.now() - (streamed[row.device_id] || 0) >= 15000) {
          snapshots[row.device_id] = image
          delete streamed[row.device_id]
          confirmed[row.device_id] = Date.now()
        }
      } catch {
        // 单个节点签发失败不影响其他卡片。
      }
    }
  } finally {
    snapshotRunning = false
    if (requestedIds !== visibleIds.value) void refreshSnapshots()
  }
}
// 只在当前页的设备集合变化时换一批快照，心跳刷新不重复签发桌面会话。
watch(visibleIds, () => {
  resetFeed()
  for (const id of Object.keys(snapshots)) {
    delete snapshots[id]
    delete confirmed[id]
    delete streamed[id]
  }
  void refreshSnapshots()
})
const desktopVisible = ref(false)
watch(desktopVisible, refreshSnapshots)
const quality = ref('fast')
function sendQuality() {
  if (desktopUrl.value) desktopFrame.value?.contentWindow?.postMessage(
    { type: 'taskhub:quality', mode: quality.value }, new URL(desktopUrl.value).origin)
}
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
  max_concurrency: 3,
  display_name: '',
  ip_address: '',
  mesh_node_id: '',
  note: '',
  enabled: true,
})

function openCreate() {
  editing.value = false
  form.device_id = ''
  form.max_concurrency = 3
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
  form.max_concurrency = row.max_concurrency ?? 3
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

// 固定可信入口，探测请求不携带分享票据。浏览器拒绝本地网络权限时沿用原 HTTPS 地址。
const lanSite = 'https://10.1.0.43:19443'
async function canReachLan() {
  if (location.origin !== 'https://taskhub.waai.space') return false
  try {
    const response = await fetch(lanSite + '/taskhub-probe', {
      signal: AbortSignal.timeout(2000), credentials: 'omit', redirect: 'error',
      cache: 'no-store', referrerPolicy: 'no-referrer',
    })
    return response.ok && (await response.text()).trim() === 'ok'
  } catch {
    return false
  }
}

async function openDesktop(row, publicOnly = false) {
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
    const [url, reachable] = await Promise.all([openDeviceDesktop(row.device_id), !publicOnly && canReachLan()])
    if (request === desktopRequest) {
      const share = new URL(url)
      const local = reachable && share.origin === 'https://mesh.waai.space' && share.pathname === '/sharing'
      desktopTitle.value += local ? ' · 内网' : ' · 公网'
      desktopUrl.value = local ? lanSite + share.pathname + share.search + share.hash : url
      // 内网首次连接失败时复用刚签发的票据，避免重复申请。
      desktopReadyTimer = setTimeout(() => {
        if (request !== desktopRequest || desktopSize.value) return
        if (!local) return void (desktopHelp.value = true)
        desktopTitle.value = `远程桌面 · ${row.display_name || row.device_id} · 公网`
        desktopUrl.value = url
        desktopReadyTimer = setTimeout(() => {
          if (request === desktopRequest && !desktopSize.value) desktopHelp.value = true
        }, 10000)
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
  sendQuality()
  if (desktopUrl.value) {
    desktopFrame.value?.contentWindow?.postMessage('taskhub:desktop-size-request', new URL(desktopUrl.value).origin)
  }
}

function receiveDesktopSize(event) {
  if (!desktopVisible.value || !desktopUrl.value || event.source !== desktopFrame.value?.contentWindow
    || event.origin !== new URL(desktopUrl.value).origin || event.data?.type !== 'taskhub:desktop-size') return
  const { width, height, chromeHeight } = event.data
  if (desktopSite.value === lanSite && !event.data.connected) return
  if (![width, height, chromeHeight].every(Number.isFinite) || width < 160 || height < 120
    || width > 16384 || height > 16384 || chromeHeight < 0 || chromeHeight > 120) return
  desktopSize.value = { width, height, chromeHeight }
  clearTimeout(desktopReadyTimer)
  // 长会话的原票据可能已过期。丢失多次心跳后重新申请一次公网连接。
  if (desktopSite.value === lanSite) {
    const request = desktopRequest
    desktopReadyTimer = setTimeout(() => {
      if (request === desktopRequest && desktopVisible.value) void openDesktop(desktopDevice.value, true)
    }, 10000)
  }
}

function updateViewport() {
  viewport.value = { width: window.innerWidth, height: window.innerHeight }
}

async function onSave() {
  if (!Number.isInteger(form.max_concurrency)) {
    ElMessage.error('请填写最大并发数')
    return
  }
  if (!form.device_id.trim()) {
    ElMessage.error('请填写 device_id')
    return
  }
  saving.value = true
  try {
    if (editing.value) {
      await updateDevice(form.device_id, {
        display_name: form.display_name,
        max_concurrency: form.max_concurrency,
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
  document.addEventListener('visibilitychange', refreshSnapshots)
  // 与 Worker 心跳间隔对齐，静默刷新在线状态
  pollTimer = setInterval(async () => {
    await load({ silent: true })
    void refreshSnapshots()
  }, 30000)
}

function stopPoll() {
  document.removeEventListener('visibilitychange', refreshSnapshots)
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
  resetFeed()
  closeDesktop()
  stopPoll()
})

onUnmounted(() => {
  desktopRequest += 1
  snapshotActive = false
  resetFeed()
  window.removeEventListener('message', receiveSnapshot)
  document.removeEventListener('fullscreenchange', syncDesktopFullscreen)
  clearTimeout(desktopReadyTimer)
  window.removeEventListener('message', receiveDesktopSize)
  window.removeEventListener('resize', updateViewport)
  stopPoll()
})
</script>

<style scoped>
.device-cards {
  display: grid;
  min-height: 100%;
  align-content: start;
  grid-template-columns: repeat(auto-fill, minmax(min(100%, 260px), 1fr));
  gap: 12px;
  padding: 6px 10px 14px 6px;
  box-sizing: border-box;
}
/* 用快照比例固定卡片高度，遮罩不占用网格行高。 */
.device-tile {
  position: relative;
  aspect-ratio: 16 / 9;
  min-width: 0;
  overflow: hidden;
  border: 0;
  border-radius: 8px;
  background: #111827;
  box-shadow: 0 4px 12px rgb(15 23 42 / 24%);
  transition: transform .18s ease, box-shadow .18s ease;
}
.device-tile:hover {
  transform: translateY(-2px);
  box-shadow: 0 6px 14px rgb(15 23 42 / 32%);
}
.device-overlay {
  position: absolute;
  inset: 0;
  display: flex;
  flex-direction: column;
  justify-content: flex-end;
  gap: 8px;
  padding: 12px 14px;
  color: white;
  background: linear-gradient(transparent, rgb(8 15 30 / 78%) 55%, rgb(8 15 30 / 96%));
  opacity: 0;
  transition: opacity .18s ease;
  /* 文字区域仍能点击快照，只有操作按钮接收独立点击。 */
  pointer-events: none;
}
.device-identity { display: flex; align-items: center; gap: 6px; }
.device-overlay strong { overflow: hidden; white-space: nowrap; text-overflow: ellipsis; }
.device-overlay small { color: #e2e8f0; }
.device-status { flex: none; font-size: 12px; color: #fca5a5; }
.device-status.online { color: #6ee7b7; }
.device-actions { display: flex; align-items: center; }
.device-actions .el-button.is-link { color: #93c5fd; }
.device-actions .el-button.is-disabled { color: #cbd5e1; }
.device-tile:is(:hover, :focus-within) .device-overlay { opacity: 1; }
.device-tile:is(:hover, :focus-within) .device-actions .el-button { pointer-events: auto; }
@media (hover: none) {
  .device-overlay { opacity: 1; }
  .device-actions .el-button { pointer-events: auto; }
  .device-tile:hover { transform: none; }
}
@media (prefers-reduced-motion: reduce) {
  .device-tile, .device-overlay { transition: none; }
  .device-tile:hover { transform: none; }
}
.device-snapshot:disabled { cursor: default; }
.device-snapshot {
  display: grid;
  place-items: center;
  width: 100%;
  height: 100%;
  background: #111827;
  color: #fff;
  border: 0;
  padding: 0;
  cursor: pointer;
}
.device-snapshot img { min-height: 0; min-width: 0; width: 100%; height: 100%; object-fit: contain; }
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
  gap: 12px;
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
.muted {
  font-size: 12px;
  color: #909399;
  line-height: 1.4;
}
</style>
