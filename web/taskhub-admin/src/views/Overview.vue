<template>
  <div class="overview">
    <header class="heading">
      <h1>任务概况 <span v-if="stats">共 {{ number(dispatch.total) }} 条</span></h1>
      <div class="actions">
        <span v-if="updated" class="updated"><i :class="{ stale: error }" />更新于 {{ updated }}</span>
        <el-button :icon="Refresh" :loading="manual" @click="refresh">刷新</el-button>
        <el-button v-if="can('dispatch:read')" type="primary" @click="goDispatch()">任务管理<el-icon><Right /></el-icon></el-button>
      </div>
    </header>
    <el-alert v-if="error" type="warning" :closable="false" :title="error" show-icon />
    <el-skeleton v-if="!stats && !error" :rows="9" animated />
    <template v-if="stats">
      <div class="metrics">
        <button v-for="card in metrics" :key="card.status" class="panel metric" :class="card.tone"
          :disabled="!can('dispatch:read')" @click="goDispatch(card.status)">
          <span class="metric-icon"><el-icon><component :is="card.icon" /></el-icon></span>
          <span class="metric-text">{{ card.status }}<b>{{ number(dispatch[card.status]) }}</b></span>
          <el-icon v-if="can('dispatch:read')" class="arrow"><ArrowRight /></el-icon>
        </button>
      </div>
      <div class="other" v-if="otherStates.length">
        <button v-for="[key, n] in otherStates" :key="key" :disabled="!can('dispatch:read')" @click="goDispatch(key)">
          {{ key }} <b>{{ number(n) }}</b>
        </button>
      </div>

      <div class="panels">
        <ExecutionTrend class="panel" :data="stats.hourly" />
        <section v-if="devices" class="panel devices">
          <header><h2>设备负载</h2><router-link to="/devices">设备管理 <el-icon><ArrowRight /></el-icon></router-link></header>
          <div class="device-chart">
            <div class="ring" :style="ringStyle">
              <div><strong>{{ devices.online }}</strong><small>在线设备</small></div>
            </div>
            <div class="states">
              <div v-for="part in segments" :key="part.label">
                <i :style="{ background: part.color }" />{{ part.label }}<b>{{ part.value }} 台</b>
              </div>
            </div>
          </div>
          <div class="usage">
            <span>在线设备并发占用</span><span><b>{{ devices.used }}</b> / {{ devices.capacity }}</span>
          </div>
          <div class="track"><div :style="bar(devices.used, devices.capacity)" /></div>
          <small>仅统计已启用的 {{ devices.enabled }} 台设备</small>
        </section>

        <section v-if="stats.applications" class="panel applications">
          <header>
            <h2>应用并发 <small>{{ stats.apps }} 个应用</small></h2>
            <router-link to="/apps">应用管理 <el-icon><ArrowRight /></el-icon></router-link>
          </header>
          <div class="app-row legend"><span>应用名称</span><span>全局占用 / 上限</span><span>排队中</span></div>
          <div class="app-list">
            <div v-for="app in applications" :key="app.job" class="app-row">
              <button :title="app.job" :disabled="!can('dispatch:read')" @click="goDispatch('', app.job)">
                {{ app.name }}<small v-if="!app.enabled"> · 已停用</small>
              </button>
              <div class="app-load" :class="{ saturated: app.running >= app.limit }">
                <span class="track"><span :style="bar(app.running, app.limit)" /></span>
                <span>{{ app.running }} / {{ app.limit }}</span>
              </div>
              <button :disabled="!can('dispatch:read')" @click="goDispatch('排队中', app.job)">{{ number(app.queued) }}</button>
            </div>
            <div v-if="!applications.length" class="empty">暂无应用</div>
          </div>
        </section>

        <section v-if="can('product:read')" class="panel channel">
          <header>
            <h2>渠道队列 <small>{{ legacy ? '旧网关' : '本地' }}</small></h2>
            <button @click="goChannel()">查看队列 <el-icon><ArrowRight /></el-icon></button>
          </header>
          <div class="channel-links">
            <button v-for="s in channelStatuses" :key="s" @click="goChannel(s)">
              {{ s }}<b v-if="!legacy">{{ number(stats.product[s]) }}</b>
            </button>
          </div>
          <el-form v-if="canSelect" @submit.prevent="takeTasks" label-width="44px" :disabled="importing">
            <el-form-item label="渠道">
              <el-select v-model="source.channel" filterable clearable placeholder="选择渠道" :loading="shopsLoading" @change="source.shop = ''">
                <el-option v-for="name in channels" :key="name" :label="name" :value="name" />
              </el-select>
            </el-form-item>
            <el-form-item label="店铺">
              <el-select v-model="source.shop" filterable clearable placeholder="选择店铺" :disabled="!source.channel" :loading="shopsLoading">
                <el-option v-for="name in shopNames" :key="name" :label="name" :value="name" />
              </el-select>
            </el-form-item>
            <el-button type="primary" native-type="submit" :loading="importing" :disabled="!source.channel || !source.shop">
              {{ legacy ? '查看并选择待取任务' : '取任务' }}
            </el-button>
          </el-form>
        </section>
      </div>
    </template>
  </div>
</template>

<script setup>
defineOptions({ name: 'Overview' })

// Vue 的激活钩子配合后台页面缓存，离开总览后不再持续查询统计。
import { computed, onActivated, onDeactivated, onUnmounted, reactive, ref } from 'vue'
// 路由负责把状态和应用筛选传给对应的管理页。
import { useRouter } from 'vue-router'
// Element Plus 提供操作反馈，图标组件按需打包，状态同时保留文字描述。
import { ElMessage } from 'element-plus'
import { ArrowRight, CircleCheck, CircleClose, Clock, Refresh, Right, VideoPlay } from '@element-plus/icons-vue'
import { connectTaskSocket, fetchStats, importProductTasks, listShops } from '../api'
import { hasPerm, isLoggedIn } from '../auth'
import { formatDateTime } from '../utils/datetime'
import ExecutionTrend from '../components/ExecutionTrend.vue'

const router = useRouter()
const can = code => !isLoggedIn() || hasPerm(code)
const stats = ref(null)
const updated = ref('')
const manual = ref(false)
const error = ref('')
const number = n => Number(n ?? 0).toLocaleString('zh-CN')
const dispatch = computed(() => stats.value?.dispatch || {})
const metrics = [
  { status: '排队中', icon: Clock, tone: 'amber' },
  { status: '执行中', icon: VideoPlay, tone: 'blue' },
  { status: '成功', icon: CircleCheck, tone: 'green' },
  { status: '失败', icon: CircleClose, tone: 'red' },
]
const otherStates = computed(() => Object.entries(dispatch.value)
  .filter(([key]) => key !== 'total' && !metrics.some(card => card.status === key)))
const applications = computed(() => [...(stats.value?.applications || [])].sort((a, b) =>
  b.queued - a.queued || b.running - a.running || Number(b.enabled) - Number(a.enabled)))
const devices = computed(() => stats.value?.devices)
const segments = computed(() => {
  const { busy, online, enabled } = devices.value
  return [
    { label: '运行中', value: busy, color: '#397cf3' },
    { label: '空闲', value: online - busy, color: '#18b39b' },
    { label: '离线', value: enabled - online, color: '#dfe6f0' },
  ]
})
const ringStyle = computed(() => {
  if (!devices.value.enabled) return {}
  let angle = 0
  const stops = segments.value.map(part => {
    const start = angle
    angle += 360 * part.value / devices.value.enabled
    return part.color + ' ' + start + 'deg ' + angle + 'deg'
  })
  return { background: 'conic-gradient(' + stops.join(',') + ')' }
})
// 调低上限时旧任务仍在执行，实际占用保留原值，进度条最多填满容器。
const bar = (n, max) => ({ width: (max ? Math.min(100, n * 100 / max) : 0) + '%' })
function goDispatch(status, job) {
  router.push({ path: '/dispatch', query: { from: 'overview', status: status || undefined, job } })
}

const shops = ref([])
const shopsLoading = ref(false)
const importing = ref(false)
const source = reactive({ channel: '', shop: '' })
const legacy = computed(() => stats.value?.channel_source === 'legacy')
const canSelect = computed(() => can('product:read') && can('shop:read') &&
  (legacy.value || (can('product:write') && can('dispatch:write'))))
const channelStatuses = computed(() => legacy.value ? ['排队中', '执行中', '处理完成', '异常', '超时']
  : Object.keys(stats.value?.product || {}).filter(s => s !== 'total'))
const channels = computed(() => [...new Set(shops.value.map(s => s.channel?.trim()).filter(Boolean))].sort())
const shopNames = computed(() => [...new Set(shops.value.filter(s => s.channel?.trim() === source.channel)
  .map(s => s.name?.trim() || s.shop_key?.trim()).filter(Boolean))])

function goChannel(status, criteria = {}) {
  router.push({ path: '/product', query: { from: 'overview', status, ...criteria } })
}

async function takeTasks() {
  if (importing.value || !source.channel || !source.shop) return
  // 旧网关只允许复制明确勾选的 ID，先带上筛选进入队列，不能默默批量提交。
  if (legacy.value) return goChannel('排队中', source)
  importing.value = true
  try {
    const { imported, skipped } = await importProductTasks({ ...source })
    if (skipped) ElMessage.warning('已加入 ' + imported + ' 条，跳过 ' + skipped + ' 条不可用任务')
    else if (imported) ElMessage.success('已加入任务队列 ' + imported + ' 条')
    else ElMessage.info('当前渠道和店铺没有待取任务')
    await loadStats()
  } catch (e) {
    ElMessage.error(e?.response?.data?.detail || e.message || '取任务失败')
  } finally {
    importing.value = false
  }
}

async function loadShops() {
  if (!can('shop:read') || !can('product:read') || shopsLoading.value) return
  shopsLoading.value = true
  try {
    shops.value = await listShops({ enabled_only: true })
    if (!channels.value.includes(source.channel)) source.channel = ''
    if (!shopNames.value.includes(source.shop)) source.shop = ''
  } catch {
    ElMessage.warning('店铺目录加载失败，请刷新重试')
  } finally {
    shopsLoading.value = false
  }
}

let socket, poll, timer, request
let active = false
let pending = false
// 一批变更只合并刷新一次。请求期间的新变更安排在返回之后，防止慢响应覆盖新结果。
function scheduleUpdate() {
  if (!active || document.hidden || timer) return
  timer = setTimeout(() => {
    timer = null
    void loadStats()
  }, 1500)
}

function loadStats() {
  if (request) {
    pending = true
    return request
  }
  // 手动刷新和定时刷新共享同一次已处理错误的请求，网络失败时统一由页面提示。
  request = updateStats()
  return request
}

async function updateStats() {
  try {
    const data = await fetchStats()
    if (!data?.dispatch) throw new Error('统计响应格式错误')
    stats.value = data
    updated.value = formatDateTime(new Date()).slice(-8)
    error.value = ''
  } catch {
    error.value = stats.value ? '更新失败，暂时显示上次统计结果' : '统计加载失败，请点击刷新重试'
  } finally {
    request = null
    if (pending) scheduleUpdate()
    pending = false
  }
}

async function refresh() {
  manual.value = true
  try {
    await Promise.all([loadStats(), loadShops()])
  } finally {
    manual.value = false
  }
}

function sync() {
  if (!active || document.hidden) return
  if (!socket || socket.readyState === WebSocket.CLOSED) {
    try {
      socket = connectTaskSocket(msg => {
        if (msg?.type?.startsWith('task_') || msg?.type === 'queue_changed') scheduleUpdate()
      })
    } catch { /* 连接不可用时由 30 秒轮询兜底。 */ }
  }
  void loadStats()
}
function stop() {
  active = false
  clearInterval(poll)
  clearTimeout(timer)
  timer = null
  socket?.close()
  socket = null
  document.removeEventListener('visibilitychange', sync)
}
onActivated(() => {
  active = true
  sync()
  void loadShops()
  poll = setInterval(sync, 30000)
  document.addEventListener('visibilitychange', sync)
})
onDeactivated(stop)
onUnmounted(stop)
</script>

<style scoped>
.overview {
  color: #1b2e47;
  font-size: 14px;
  font-variant-numeric: tabular-nums;
  --accent: #286be6;
  --muted: #718096;
  --el-color-primary: var(--accent);
  max-width: 1650px;
  margin-inline: auto;
  container-type: inline-size;
}
header, .heading, .actions, .metric, .other, .app-load, .usage, .states > div, .device-chart, .updated, a, header button {
  display: flex;
  align-items: center;
}
header, .heading, .usage, .app-load { justify-content: space-between; }
.heading { margin-bottom: 16px; flex-wrap: wrap; gap: 10px; }
h1, h2 { margin: 0; font-size: 16px; font-weight: 600; }
h1 { font-size: 20px; }
h1 span, small { color: var(--muted); font-weight: 400; font-size: 12px; }
h1 span, h2 small { margin-left: 8px; }
.updated { color: var(--muted); font-size: 12px; margin-right: 14px; }
i:not(.el-icon) { display: inline-block; width: 8px; height: 8px; border-radius: 50%; margin-right: 8px; }
.updated i { background: #14b591; box-shadow: 0 0 0 3px #e6f6ef; }
.updated i.stale { background: #ef9a26; box-shadow: none; }
.overview :deep(.el-alert) { margin-bottom: 12px; }
button:not(.el-button), a { font: inherit; color: inherit; background: none; border: none; padding: 0; text-decoration: none; }
button:enabled, a { cursor: pointer; }
header a, header button:not(.el-button) { color: var(--accent); font-size: 13px; gap: 4px; }
.actions .el-icon { margin-left: 6px; }
.metrics, .panels { display: grid; gap: 16px; }
.metrics { grid-template-columns: repeat(4, minmax(0, 1fr)); }
.panels { grid-template-columns: minmax(0, 1.9fr) minmax(310px, 1fr); }
.panel, button.metric {
  background: white;
  border: 1px solid #e2e8f1;
  border-radius: 12px;
  padding: 18px 21px;
  box-shadow: 0 2px 5px rgb(31 55 92 / 3%);
  min-width: 0;
}
.panel > header { min-height: 31px; }
button.metric { text-align: left; gap: 15px; transition: border-color .16s, box-shadow .16s; }
button.metric:enabled:hover { border-color: var(--tone); box-shadow: 0 3px 10px #1e477a12; }
.metric-icon { flex: none; width: 46px; height: 46px; display: grid; place-items: center; background: var(--tint); color: var(--tone); font-size: 25px; border-radius: 13px; }
.amber { --tone: #dd8914; --tint: #fff4df; }
.blue { --tone: #3478ed; --tint: #e9f1ff; }
.green { --tone: #0ca586; --tint: #dff8f0; }
.red { --tone: #ee5a53; --tint: #ffedeb; }
.metric-text { font-size: 13px; color: #586982; }
.metric-text b { display: block; margin-top: 3px; color: #14253f; font: 600 clamp(23px, 2.25cqw, 34px)/1.15 'Segoe UI', sans-serif; }
.arrow { margin-left: auto; color: #a1afc2; }
.metric:hover .arrow { color: var(--tone); }
.other { flex-wrap: wrap; gap: 10px 0; margin: 15px 0 18px; color: #65758c; font-size: 13px; }
.other button:not(.el-button) { padding-inline: 16px; border-right: 1px solid #d6dee9; }
.other button:first-child { padding-left: 2px; }
.other button:last-child { border: 0; }
.other b { color: #253854; margin-left: 4px; }
.other button:enabled:hover, .app-row button:enabled:hover { color: var(--accent); text-decoration: underline; }
.device-chart { gap: 10%; justify-content: center; margin: 24px auto; }
.ring { width: clamp(112px, 11cqw, 145px); aspect-ratio: 1; background: #edf1f7; border-radius: 50%; display: grid; place-items: center; }
.ring > div { width: 77%; height: 77%; border-radius: inherit; background: white; display: grid; place-content: center; text-align: center; }
.ring strong { font-size: 28px; line-height: 1.2; }
.states { color: #5e6d82; font-size: 13px; }
.states > div { line-height: 32px; }
.states b { color: #223854; margin-left: auto; padding-left: 16px; font-weight: 600; }
.usage { font-size: 13px; color: #65758b; }
.usage b { color: #1b2e47; }
.track { display: block; border-radius: 10px; overflow: hidden; height: 7px; background: #ecf1f8; }
.track > * { background: #397cf3; border-radius: inherit; display: block; height: 100%; transition: width .2s; }
.devices .track { margin: 10px 0; }
.saturated .track > * { background: #eb9c26; }
.app-row { display: grid; grid-template-columns: 40% 42% 18%; min-height: 42px; align-items: center; font-size: 13px; border-bottom: 1px solid #eef1f6; }
.app-row:last-child { border: none; }
.app-row button { text-align: left; overflow: hidden; white-space: nowrap; text-overflow: ellipsis; margin-right: 10px; }
.app-row > :last-child { text-align: right; margin-right: 6px; }
.app-load { gap: 12px; white-space: nowrap; }
.app-load .track { flex: 1; }
.app-list { max-height: 215px; overflow: auto; }
.legend { background: #f6f8fb; color: #64748b; margin-top: 12px; min-height: 34px; font-size: 12px; }
.app-row > :first-child { margin-left: 8px; }
.channel-links { display: flex; flex-wrap: wrap; gap: 8px; margin: 16px 0; }
.channel-links button:not(.el-button) { background: #f2f5fa; padding: 5px 8px; border-radius: 5px; color: #556781; font-size: 12px; }
.channel-links b { margin-left: 6px; }
.channel-links button:enabled:hover { background: #e9f1ff; color: var(--accent); }
.channel .el-form-item { margin-bottom: 12px; }
.channel .el-button { width: 100%; }
.empty { padding: 28px 0; text-align: center; color: var(--muted); }
.panels > :only-child, .panels > :first-child:not(:has(+ .devices)) { grid-column: 1 / -1; }
@container (max-width: 890px) {
  .metrics, .panels { gap: 10px; }
  button.metric { gap: 8px; padding: 14px; }
  .metric-icon { width: 34px; height: 34px; font-size: 20px; }
  .arrow { display: none; }
  .panels { grid-template-columns: minmax(0, 1fr); }
}
@container (max-width: 640px) {
  .metrics { grid-template-columns: 1fr 1fr; }
  .panel { padding: 14px; }
  .actions { flex-wrap: wrap; row-gap: 6px; }
  .other button:not(.el-button) { padding-inline: 8px; }
  .metric-icon { display: none; }
}
</style>
