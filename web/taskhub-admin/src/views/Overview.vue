<template>
  <div class="overview">
    <header class="overview-head">
      <h1>调度总览</h1>
      <div class="actions">
        <span v-if="updated" class="updated"><i :class="{ stale: error }" />{{ error ? "上次更新" : "更新于" }} {{ updated }}</span>
        <el-button :icon="Refresh" :loading="manual" @click="refresh">刷新</el-button>
        <el-button v-if="can('dispatch:read')" type="primary" @click="goDispatch()">任务管理<el-icon><Right /></el-icon></el-button>
      </div>
    </header>
    <el-alert v-if="error" type="warning" :closable="false" :title="error" show-icon />
    <el-skeleton v-if="!stats && !error" :rows="9" animated />
    <template v-if="stats">
      <section class="summary-panel" aria-label="任务当前状态">
        <header class="summary-head">
          <h2>任务状态 <small>共 {{ number(dispatch.total) }} 条</small></h2>
          <button v-if="dispatch['失败'] && can('dispatch:read')" class="failure-link"
            @click="goDispatch('失败')">查看 {{ number(dispatch['失败']) }} 条失败任务 <el-icon><Right /></el-icon></button>
        </header>
        <div class="metrics">
          <button v-for="card in metrics" :key="card.status" class="metric" :class="card.tone"
            :disabled="!can('dispatch:read')" @click="goDispatch(card.status)">
            <span class="metric-icon"><el-icon><component :is="card.icon" /></el-icon></span>
            <span class="metric-text">{{ card.status }}</span>
            <b>{{ number(dispatch[card.status]) }}</b>
            <el-icon v-if="can('dispatch:read')" class="arrow"><ArrowRight /></el-icon>
          </button>
        </div>
        <div class="other" v-if="otherStates.length">
          <span>其他状态</span>
          <button v-for="[key, n] in otherStates" :key="key" :disabled="!can('dispatch:read')" @click="goDispatch(key)">
            {{ key }} <b>{{ number(n) }}</b>
          </button>
        </div>
      </section>

      <div class="panels">
        <ExecutionTrend class="panel" :data="stats.hourly" />
        <section v-if="devices" class="panel devices">
          <header><h2>设备与容量</h2><router-link to="/devices">设备管理 <el-icon><ArrowRight /></el-icon></router-link></header>
          <div class="device-chart">
            <div class="ring" :style="ringStyle">
              <div><strong>{{ devices.online }}<em> / {{ devices.enabled }}</em></strong><small>设备在线</small></div>
            </div>
            <div class="states">
              <div v-for="part in segments" :key="part.label">
                <i :style="{ background: part.color }" />{{ part.label }}<b>{{ part.value }} 台</b>
              </div>
            </div>
          </div>
          <div class="usage">
            <span>并发占用</span><span><b>{{ devices.used }}</b> / {{ devices.capacity }}</span>
          </div>
          <div class="track"><div :style="bar(devices.used, devices.capacity)" /></div>
          <div class="capacity-note">
            <span v-if="!devices.enabled">暂无启用的设备</span>
            <span v-else-if="!devices.online">暂无在线设备，任务将等待接单</span>
            <span v-else-if="devices.used >= devices.capacity">在线设备暂无空闲并发</span>
            <span v-else>在线设备还有 <b>{{ number(devices.capacity - devices.used) }}</b> 个可用名额</span>
          </div>
        </section>

        <section v-if="stats.applications" class="panel applications">
          <header>
            <h2>应用并发 <small>{{ applications.length }} 个应用</small></h2>
            <router-link to="/apps">应用管理 <el-icon><ArrowRight /></el-icon></router-link>
          </header>
          <div class="app-controls">
            <input v-model.trim="keyword" type="search" placeholder="搜索应用名称或标识" aria-label="搜索应用名称或标识">
            <label><input v-model="busyOnly" type="checkbox">仅看执行或排队 <b>{{ activeApps }}</b></label>
          </div>
          <div class="app-row legend"><span>应用名称</span><span>全局占用 / 上限</span><span>排队中</span></div>
          <div class="app-list">
            <div v-for="app in visibleApps" :key="app.job" class="app-row">
              <button :title="app.job" :disabled="!can('dispatch:read')" @click="goDispatch('', app.job)">
                {{ app.name }}<small v-if="!app.enabled"> · 已停用</small>
              </button>
              <div class="app-load" :class="{ saturated: app.running >= app.limit }">
                <span class="track"><span :style="bar(app.running, app.limit)" /></span>
                <span>{{ app.running }} / {{ app.limit }}</span>
              </div>
              <button :disabled="!can('dispatch:read')" @click="goDispatch('排队中', app.job)">{{ number(app.queued) }}</button>
            </div>
            <div v-if="!visibleApps.length" class="empty">
              {{ !applications.length ? '暂无应用' : keyword ? '未找到匹配的应用' : '暂无执行或排队的应用' }}
              <button v-if="applications.length" @click="keyword = ''; busyOnly = false">清除筛选</button>
            </div>
          </div>
        </section>

        <ServerMemory class="panel" prefer-available :data="memory" :failed="memoryFailed" />
      </div>
    </template>
  </div>
</template>

<script setup>
defineOptions({ name: 'Overview' })

// Vue 的激活钩子配合后台页面缓存，离开总览后不再持续查询统计。
import { computed, onActivated, onDeactivated, onUnmounted, ref, shallowRef } from 'vue'
// 路由负责把状态和应用筛选传给对应的管理页。
import { useRouter } from 'vue-router'
// Element Plus 的图标组件按需打包，状态同时保留文字描述。
import { ArrowRight, CircleCheck, CircleClose, Clock, Refresh, Right, VideoPlay } from '@element-plus/icons-vue'
import { connectTaskSocket, fetchStats, fetchServerMemory } from '../api'
import { hasPerm as can } from '../auth'
import { formatDateTime } from '../utils/datetime'
import ExecutionTrend from '../components/ExecutionTrend.vue'
import ServerMemory from '../components/ServerMemory.vue'

const router = useRouter()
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
// 直接筛选已有并发快照，推送刷新后仍保留用户的检索条件。
const keyword = ref('')
const busyOnly = ref(false)
const activeApp = app => app.running > 0 || app.queued > 0
const activeApps = computed(() => applications.value.filter(activeApp).length)
const visibleApps = computed(() => applications.value.filter(app =>
  (!busyOnly.value || activeApp(app)) &&
  (app.name + ' ' + app.job).toLowerCase().includes(keyword.value.toLowerCase())))
const devices = computed(() => stats.value?.devices)
const segments = computed(() => {
  const { busy, online, enabled } = devices.value
  return [
    { label: '运行中', value: busy, color: '#315bff' },
    { label: '空闲', value: online - busy, color: '#18b39b' },
    { label: '离线', value: enabled - online, color: '#c2cde0' },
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

// 复用总览的可见性检查与 30 秒定时器。任务推送只刷新任务统计，避免重复下载历史。
const memory = shallowRef(null)
const memoryFailed = ref(false)
let memoryRequest
function loadMemory() {
  if (!memoryRequest) {
    memoryRequest = fetchServerMemory().then(data => {
      if (!Array.isArray(data?.samples)) throw new Error('内存响应格式错误')
      memory.value = data
      memoryFailed.value = false
    }).catch(() => {
      // 兼容先升级管理页的部署顺序。旧 Server 缺少接口时其他面板照常工作。
      memoryFailed.value = true
    }).finally(() => { memoryRequest = null })
  }
  return memoryRequest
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
    await Promise.all([loadStats(), loadMemory()])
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
  void loadMemory()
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
  --accent: #315bff;
  --muted: #607089;
  --el-color-primary: var(--accent);
  max-width: 1650px;
  margin-inline: auto;
  container-type: inline-size;
}
header, .overview-head, .actions, .metric, .other, .app-load, .usage, .states > div, .device-chart, .updated, a {
  display: flex;
  align-items: center;
}
header, .overview-head, .usage, .app-load { justify-content: space-between; }
.overview-head { margin-bottom: 16px; flex-wrap: wrap; gap: 10px; }
h1, h2 { margin: 0; color: #13233d; font-size: 16px; font-weight: 600; }
h1 { font-size: 24px; line-height: 36px; letter-spacing: -.035em; }
small { color: var(--muted); font-weight: 400; font-size: 12px; }
h2 small { margin-left: 8px; }
.updated { color: var(--muted); font-size: 12px; margin-right: 14px; }
i:not(.el-icon) { display: inline-block; width: 8px; height: 8px; border-radius: 50%; margin-right: 8px; }
.updated i { background: #14b591; box-shadow: 0 0 0 3px #e6f6ef; }
.updated i.stale { background: #ef9a26; box-shadow: none; }
.overview :deep(.el-alert) { margin-bottom: 12px; }
button:not(.el-button), a { font: inherit; color: inherit; background: none; border: none; padding: 0; text-decoration: none; }
button:enabled, a { cursor: pointer; }
header a { color: var(--accent); font-size: 13px; gap: 4px; }
.actions .el-icon { margin-left: 6px; }
.summary-panel, .panel {
  background: white; border: 1px solid #dfe6f1; border-radius: 15px; min-width: 0;
  box-shadow: 0 4px 14px #21396306, 0 1px 2px #21396304;
}
.summary-panel { overflow: hidden; margin-bottom: 16px; }
.summary-head { padding: 16px 22px 0; flex-wrap: wrap; gap: 8px; }
.summary-head button.failure-link { color: #b93840; font-size: 13px; display: inline-flex; align-items: center; gap: 4px; }
.failure-link:hover { text-decoration: underline; }
.metrics, .panels { display: grid; }
.metrics { grid-template-columns: repeat(4,minmax(0,1fr)); padding: 12px 0 16px; }
.overview button.metric {
  display: grid; grid-template-columns: auto 1fr auto; align-items: center;
  gap: 1px 14px; padding: 4px 22px; text-align: left; min-width: 0;
  border-left: 1px solid #e4eaf3; font-size: 13px; color: #536580;
}
.overview button.metric:first-child { border-left: 0; }
.overview button.metric:enabled:hover { background: var(--tint); }
.metric:focus-visible { outline-offset: -3px; }
.metric b { grid-column: 2; font: 600 clamp(23px,2.4cqw,32px)/1.18 'Segoe UI',sans-serif; color: #102039; overflow-wrap: anywhere; }
.metric-icon { grid-row: 1 / 3; width: 42px; height: 42px; display: grid; place-items: center; background: var(--tint); color: var(--tone); font-size: 21px; border-radius: 12px; }
.amber { --tone: #b8730e; --tint: #fff5e4; }
.blue { --tone: #315bff; --tint: #edf2ff; }
.green { --tone: #078771; --tint: #e2f7f2; }
.red { --tone: #cf4650; --tint: #fff0f0; }
.arrow { grid-area: 1 / 3 / 3 / 4; color: #8292ae; }
.metric:hover .arrow { color: var(--tone); }
.other { flex-wrap: wrap; gap: 8px 22px; padding: 11px 22px; border-top: 1px solid #eaf0f7; background: #f9fbfe; color: #536580; font-size: 13px; }
.other > span { font-size: 12px; color: var(--muted); }
.other b { color: #253854; margin-left: 5px; }
.other button:enabled:hover, .app-row button:enabled:hover { color: var(--accent); text-decoration: underline; }
.panels { grid-template-columns: minmax(0,1.75fr) minmax(330px,1fr); gap: 16px; }
.panel { padding: 16px 21px; }
.panel > header { min-height: 30px; }
.device-chart { gap: 10%; justify-content: center; margin: 15px auto; }
.ring { width: clamp(106px, 9.7cqw, 130px); aspect-ratio: 1; background: #edf1f7; border-radius: 50%; display: grid; place-items: center; }
.ring > div { width: 83%; height: 83%; border-radius: inherit; background: white; display: grid; place-content: center; text-align: center; }
.ring strong { font-size: 28px; line-height: 1.2; }
.ring em { font: 500 15px 'Segoe UI', sans-serif; color: var(--muted); }
.capacity-note { font-size: 12px; color: var(--muted); }
.capacity-note b { color: #234cd1; }
.app-controls, .app-controls label { display: flex; align-items: center; gap: 6px; }
.app-controls { margin-top: 10px; justify-content: space-between; flex-wrap: wrap; gap: 10px; }
.app-controls label { cursor: pointer; font-size: 13px; color: #536580; }
.app-controls input[type=checkbox] { accent-color: var(--accent); }
.app-controls input[type=search] { max-width: 100%; border: 1px solid #dce4ef; border-radius: 7px; padding: 7px 10px; font: inherit; font-size: 13px; color: inherit; }
.app-controls input:focus-visible { outline: 2px solid #86abff; outline-offset: 1px; }
.empty button:not(.el-button) { color: var(--accent); margin-left: 8px; }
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
.empty { padding: 28px 0; text-align: center; color: var(--muted); }
.panels > :first-child:not(:has(+ .devices)), .panels > .memory:not(.applications + .memory) { grid-column: 1 / -1; }
@container (max-width: 880px) {
  .panels { gap: 12px; grid-template-columns: minmax(0, 1fr); }
  .overview button.metric { padding: 4px 14px; gap: 2px 10px; }
  .arrow { display: none; }
  .summary-head { padding: 14px 16px 0; }
  .other { padding-inline: 16px; gap: 8px 16px; }
}
@container (max-width: 660px) {
  .metrics { grid-template-columns: repeat(2,minmax(0,1fr)); row-gap: 12px; }
  .overview button.metric:nth-child(3) { border-left: 0; }
  .metric-icon { width: 32px; height: 32px; font-size: 18px; }
  .panel { padding: 13px; }
  .overview-head { margin-bottom: 12px; }
  .actions { flex-wrap: wrap; row-gap: 8px; }
  .updated { margin-right: 8px; }
  .other > span { display: none; }
  .app-row { grid-template-columns: 45% 35% 20%; }
}
@container (max-width: 390px) {
  .updated { flex-basis: 100%; }
  .overview-head { align-items: start; }
  .actions { justify-content: flex-end; }
  .app-load .track { display: none; }
  .app-load { justify-content: center; }
}
@media (prefers-reduced-motion: reduce) { .track > * { transition: none; } }
</style>
