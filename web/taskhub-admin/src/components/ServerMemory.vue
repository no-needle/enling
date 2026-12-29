<!-- 总览内存卡片。两种来源各自展示读数，选中的来源独占曲线和统计，避免混淆容量口径。 -->
<template>
  <section class="memory">
    <header>
      <h2>服务器内存 <small>近 24 小时</small></h2>
      <span :class="{ live: current }">{{ current ? '实时' : failed ? '更新失败' : data ? '采样不可用' : '加载中' }}</span>
    </header>
    <div class="readings" role="group" aria-label="选择要查看的内存趋势">
      <button type="button" :disabled="!data?.container" :aria-pressed="data?.container ? !inContainer : undefined"
        @click="showContainer = false">
        <span class="label">{{ hostLabel }}</span>
        <strong>{{ hostCurrent ? usage(hostCurrent).toFixed(1) + '%' : '—' }}</strong>
        <span v-if="hostCurrent">{{ gib(hostCurrent[1]) }} / {{ gib(hostCurrent[2]) }} GiB</span>
        <span v-else-if="!failed && hostUnavailable" class="warning">{{ data.samples.length ? '整机上报超时' : '未接入或上报超时' }}</span>
        <span v-else>{{ lastReading(data) }}</span>
      </button>
      <button v-if="data?.container" type="button" :aria-pressed="inContainer" @click="showContainer = true">
        <span class="label">Server 容器</span>
        <strong>{{ containerCurrent ? mib(containerCurrent[1]) + ' MiB' : '—' }}</strong>
        <span v-if="containerCurrent">{{ data.container.limited ? '限额' : 'Docker 共享' }} {{ capacity(containerCurrent[2]) }}</span>
        <span v-else>{{ lastReading(data.container) }}</span>
      </button>
    </div>
    <template v-if="latest">
      <div class="plot" :class="{ bytes: inContainer }" role="img"
        :aria-label="(inContainer ? 'Server 容器' : hostLabel) + '近 24 小时内存占用，峰值 ' + formatMetric(peak)"
        @pointermove="inspect" @pointerleave="hover = null">
        <div v-for="n in [0, 50, 100]" :key="n" class="grid" :style="{ bottom: n + '%' }">
          <span>{{ inContainer ? Number((axisMax * n / 100).toFixed(1)) + ' MiB' : n + '%' }}</span>
        </div>
        <svg viewBox="0 0 100 100" preserveAspectRatio="none" aria-hidden="true">
          <defs>
            <linearGradient id="memory-fill" x1="0" x2="0" y1="0" y2="1">
              <stop stop-color="#13ad98" stop-opacity=".24" />
              <stop offset="1" stop-color="#13ad98" stop-opacity=".02" />
            </linearGradient>
          </defs>
          <g v-for="part in paths" :key="part.start">
            <path :d="part.area" fill="url(#memory-fill)" />
            <path :d="part.line" stroke="#0ca68f" stroke-width="2" stroke-linecap="round"
              stroke-linejoin="round" vector-effect="non-scaling-stroke" fill="none" />
          </g>
        </svg>
        <span v-for="h in [24, 18, 12, 6, 0]" :key="h" class="tick" :style="{right: h / 24 * 100 + '%'}">
          {{ h ? '-' + h + 'h' : failed ? '上次' : '现在' }}
        </span>
        <i class="dot" :style="{ left: x(focus) + '%', bottom: height(focus) + '%' }" />
        <div v-if="hover" class="tip" :class="{ flip: x(hover) > 50 }" :style="{left: x(hover) + '%'}">
          {{ time(hover) }}<br>{{ formatMetric(metric(hover)) }}
          <template v-if="!inContainer"> · {{ gib(hover[1]) }} / {{ gib(hover[2]) }} GiB</template>
        </div>
      </div>
      <footer><span>峰值 <b>{{ formatMetric(peak) }}</b></span><span>平均 <b>{{ formatMetric(average) }}</b></span>
        <span>{{ formatUnixSeconds(latest[0]).slice(-8) }} 采样</span></footer>
    </template>
    <p v-else-if="failed">无法获取内存记录，请稍后刷新</p>
    <p v-else-if="hostUnavailable && !inContainer && data.container">暂无整机记录，可点击「Server 容器」查看容器趋势</p>
    <p v-else>等待服务器采样</p>
  </section>
</template>

<script setup>
// Vue 用 ref 记录选择和悬停点，computed 缓存曲线和统计，watch 在数据更新时清除旧浮层。
import { computed, ref, watch } from 'vue'
// 复用管理端的北京时间格式，悬停时保留秒，区分同一分钟内的两次采样。
import { formatUnixSeconds } from '../utils/datetime'

const props = defineProps({ data: Object, failed: Boolean, preferAvailable: Boolean })
// 初次收到数据时优先显示有采样的一侧，后续刷新尊重用户手动选择。
const showContainer = ref(null)
const inContainer = computed(() => !!props.data?.container &&
  (showContainer.value ?? (props.preferAvailable && !props.data.current && !!props.data.container.current)))
const hover = ref(null)
watch([() => props.data, () => props.failed, inContainer], () => { hover.value = null })

// 来源由 Server 标明。旧版没有 source，无法从浏览器所在的操作系统推断服务端环境。
const hostUnavailable = computed(() => props.data?.source === 'host_unavailable')
const hostLabel = computed(() => {
  if (props.data?.source === 'windows') return 'Windows 整机'
  if (props.data?.source === 'linux' || hostUnavailable.value || !props.data) return '整机内存'
  return '来源未标注'
})
// 刷新失败时父组件仍持有上一次成功的快照，只能用作历史。整机断报不影响容器读数。
const hostCurrent = computed(() => !props.failed && !hostUnavailable.value && props.data?.current)
const containerCurrent = computed(() => !props.failed && props.data?.container?.current)
const current = computed(() => inContainer.value ? containerCurrent.value : hostCurrent.value)
const samples = computed(() => (inContainer.value ? props.data.container : props.data)?.samples || [])
const latest = computed(() => samples.value.at(-1))
const focus = computed(() => hover.value || latest.value)
const time = p => formatUnixSeconds(p[0]).slice(5)
function lastReading(series) {
  const point = series?.samples?.at(-1)
  return point ? '上次采样 ' + time(point) : '暂无实时读数'
}

// 样本依次为 Unix 秒、已用字节、总字节。整机按采样时的容量算百分比，兼容扩容。
// 容器没有单独限额时，上限可能远大于实际用量，统一按 MiB 绘图和统计，避免曲线贴底。
const MIB = 1024 ** 2
const usage = p => p[1] / p[2] * 100
const gib = bytes => (bytes / 1024 ** 3).toFixed(2)
const mib = bytes => (bytes / MIB).toFixed(1)
// 没有独立限额时显示 Docker 环境的共享容量，避免误读成当前容器已占用的内存。
const capacity = bytes => bytes >= 1024 * MIB ? gib(bytes) + ' GiB' : Number(mib(bytes)) + ' MiB'
const metric = p => inContainer.value ? p[1] / MIB : usage(p)
const formatMetric = value => value.toFixed(1) + (inContainer.value ? ' MiB' : '%')
const peak = computed(() => samples.value.reduce((max, p) => Math.max(max, metric(p)), 0))
const average = computed(() => samples.value.reduce((sum, p) => sum + metric(p), 0) / samples.value.length)
// 容器纵轴分上下两格，按峰值的数量级向上取整并留出顶部空间。全为零时也保留 1 MiB 刻度。
const axisMax = computed(() => {
  if (!inContainer.value) return 100
  const top = Math.max(1, peak.value * 1.1)
  const step = 10 ** Math.floor(Math.log10(top)) / 5
  return Math.ceil(top / step) * step
})
const height = p => metric(p) * 100 / axisMax.value
// 固定横轴为服务端最近一天。启动前和采样中断的区间留白，孤立样本用圆头线段显示。
const x = p => 100 - (props.data.now - p[0]) / 864
const paths = computed(() => {
  const parts = []
  let previous
  for (const p of samples.value) {
    const coord = x(p).toFixed(3) + ',' + (100 - height(p)).toFixed(3)
    if (!previous || p[0] - previous[0] > props.data.interval * 1.5) {
      parts.push({ start: x(p), line: 'M' + coord + 'L' + coord })
    } else {
      parts.at(-1).line += 'L' + coord
    }
    previous = p
  }
  return parts.map(part => ({ ...part, area: part.line + 'V100H' + part.start + 'Z' }))
})
function inspect(event) {
  const { left, width } = event.currentTarget.getBoundingClientRect()
  const target = (event.clientX - left) / width * 100
  const distance = p => Math.abs(x(p) - target)
  const nearest = samples.value.reduce((a, b) => distance(a) < distance(b) ? a : b)
  hover.value = distance(nearest) * width / 100 <= 6 ? nearest : null
}
</script>

<style scoped>
.memory { font-size: 12px; color: var(--muted); container-type: inline-size; }
header, footer { display: flex; align-items: center; justify-content: space-between; gap: 6px; flex-wrap: wrap; }
header { min-height: 31px; }
h2, strong, b { margin: 0; font-weight: 600; color: #1b2e47; }
h2 { font-size: 16px; }
small { color: var(--muted); font-size: 12px; font-weight: 400; margin-left: 6px; }
.live { color: #087d70; }
.live::before { content: ''; display: inline-block; width: 7px; height: 7px; margin-right: 6px; background: #10b298; border-radius: 50%; }
.readings { display: grid; grid-auto-flow: column; grid-auto-columns: minmax(0, 1fr); margin-top: 10px; gap: 8px; }
button {
  display: flex; flex-direction: column; align-items: flex-start; gap: 3px; padding: 7px 8px;
  border: 1px solid #e2e8f1; border-radius: 8px; background: white; cursor: pointer;
  color: inherit; font: inherit; text-align: left; line-height: 1.5; overflow-wrap: anywhere;
}
button:hover:enabled, button[aria-pressed=true] { border-color: #8ad2c9; background: #f1fbf9; }
button[aria-pressed=true] .label { color: #087d70; font-weight: 600; }
button:disabled { flex-flow: row wrap; align-items: baseline; gap: 4px 10px; padding: 0; border: 0; cursor: default; }
.label { color: #53657c; }
.warning { color: #9a580b; }
strong { font: 600 clamp(18px, 6cqw, 24px)/1.2 'Segoe UI', sans-serif; }
button:disabled strong { font-size: 28px; }
.plot { margin: 24px 14px 35px 41px; height: 128px; position: relative; cursor: crosshair; }
.plot.bytes { margin-left: 68px; }
svg, .grid { position: absolute; width: 100%; }
svg { height: 100%; overflow: visible; }
.grid { border-top: 1px dashed #e2e8f1; }
.grid span, .tick { position: absolute; white-space: nowrap; font-size: 11px; }
.grid span { right: calc(100% + 7px); transform: translateY(-50%); }
.tick { top: calc(100% + 8px); transform: translateX(50%); }
.dot { position: absolute; border-radius: 50%; width: 7px; height: 7px; transform: translate(-50%,50%); background: #0ca68f; box-shadow: 0 0 0 3px #0ca68f22; }
.tip { position: absolute; pointer-events: none; top: 6px; padding: 6px 9px; background: #20354bed; color: white; border-radius: 6px; line-height: 1.7; white-space: nowrap; }
.flip { transform: translateX(-100%); }
footer { border-top: 1px solid #eef1f6; padding-top: 12px; }
p { text-align: center; margin: 54px 0; }
@container (max-width: 320px) {
  button { padding-inline: 6px; }
  button > span:last-child { font-size: 11px; }
  .tip { left: 50% !important; transform: translateX(-50%); }
}
@container (max-width: 255px) {
  .readings { grid-auto-flow: row; }
  button { flex-flow: row wrap; align-items: baseline; justify-content: space-between; }
  button > span:last-child { width: 100%; }
  .tick:nth-of-type(even) { display: none; }
}
</style>
