<template>
  <section class="memory">
    <header>
      <h2>服务器内存 <small>近 24 小时</small></h2>
      <span :class="{ live: current }">{{ current ? '实时' : failed ? '更新失败' : data ? '采样不可用' : '加载中' }}</span>
    </header>
    <div class="reading">
      <strong>{{ current ? percent(current) : '—' }}</strong>
      <span v-if="current">{{ gib(current[1]) }} / {{ gib(current[2]) }} GiB</span>
      <span v-else>{{ latest ? '上次采样 ' + time(latest) : '暂无实时读数' }}</span>
    </div>
    <template v-if="latest">
      <div class="plot" role="img" :aria-label="'近 24 小时内存占用，峰值 ' + percent(peak)"
        @pointermove="inspect" @pointerleave="hover = null">
        <div v-for="n in [0, 50, 100]" :key="n" class="grid" :style="{ bottom: n + '%' }">
          <span>{{ n }}%</span>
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
        <i class="dot" :style="{ left: x(focus) + '%', bottom: usage(focus) + '%' }" />
        <div v-if="hover" class="tip" :class="{ flip: x(hover) > 50 }" :style="{left: x(hover) + '%'}">
          {{ time(hover) }} · {{ percent(hover) }}<br>{{ gib(hover[1]) }} / {{ gib(hover[2]) }} GiB
        </div>
      </div>
      <footer><span>峰值 <b>{{ percent(peak) }}</b></span><span>平均 <b>{{ average }}%</b></span>
        <span>{{ formatUnixSeconds(latest[0]).slice(-8) }} 采样</span></footer>
    </template>
    <p v-else>{{ failed ? '无法获取内存记录，请稍后刷新' : '等待服务器采样' }}</p>
  </section>
</template>

<script setup>
// Vue 缓存曲线和统计值，移动鼠标只更新浮层。所有时间复用管理端北京时间格式。
import { computed, ref, watch } from 'vue'
import { formatUnixSeconds } from '../utils/datetime'

const props = defineProps({ data: Object, failed: Boolean })
const hover = ref(null)
watch(() => props.data, () => { hover.value = null })
// 接口每条记录依次为 Unix 秒、已用字节、总字节，按当时容量计算比例，兼容扩容。
const samples = computed(() => props.data?.samples || [])
const current = computed(() => !props.failed && props.data?.current)
const latest = computed(() => samples.value.at(-1))
const focus = computed(() => hover.value || latest.value)
const usage = p => p[1] / p[2] * 100
const percent = p => usage(p).toFixed(1) + '%'
const gib = bytes => (bytes / 1024 ** 3).toFixed(2)
const time = p => formatUnixSeconds(p[0]).slice(5, 16)
const peak = computed(() => samples.value.reduce((a, b) => usage(a) >= usage(b) ? a : b))
const average = computed(() => (samples.value.reduce((sum, p) => sum + usage(p), 0) / samples.value.length).toFixed(1))
// 固定横轴为服务端最近一天。启动前和采样中断的区间留白，孤立样本用圆头线段显示。
const x = p => 100 - (props.data.now - p[0]) / 864
const paths = computed(() => {
  const parts = []
  let previous
  for (const p of samples.value) {
    const coord = x(p).toFixed(3) + ',' + (100 - usage(p)).toFixed(3)
    if (!previous || p[0] - previous[0] > props.data.interval * 1.5) {
      parts.push({ start: x(p), line: 'M' + coord + 'L' + coord })
    } else {
      parts.at(-1).line += 'L' + coord
    }
    parts.at(-1).end = x(p)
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
.memory { font-size: 12px; color: var(--muted); }
header, footer, .reading { display: flex; align-items: center; justify-content: space-between; gap: 6px; flex-wrap: wrap; }
header { min-height: 31px; }
h2, strong, b { margin: 0; font-weight: 600; color: #1b2e47; }
h2 { font-size: 16px; }
small { color: var(--muted); font-size: 12px; font-weight: 400; margin-left: 6px; }
.live { color: #087d70; }
.live::before { content: ''; display: inline-block; width: 7px; height: 7px; margin-right: 6px; background: #10b298; border-radius: 50%; }
.reading { margin-top: 10px; justify-content: flex-start; gap: 12px; align-items: baseline; }
strong { font: 600 30px/1.2 'Segoe UI', sans-serif; }
.plot { margin: 24px 14px 35px 41px; height: 128px; position: relative; cursor: crosshair; }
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
</style>
