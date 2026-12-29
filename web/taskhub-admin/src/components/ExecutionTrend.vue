<template>
  <section class="trend" aria-label="执行结果">
    <header>
      <h2>执行结果
        <el-tooltip content="按北京时间的完成时段统计，含当前小时。重跑单独计次，只计成功和失败。">
          <el-icon tabindex="0" aria-label="按执行批次的完成时间统计"><InfoFilled /></el-icon>
        </el-tooltip>
      </h2>
      <div class="ranges" aria-label="趋势时间范围">
        <button v-for="n in [6, 12, 24]" :key="n" :aria-pressed="hours === n" @click="hours = n">
          {{ n }} 小时
        </button>
      </div>
    </header>
    <div class="summary">
      <span>完成 <b>{{ count.toLocaleString() }}</b> 次</span>
      <span v-for="s in series" :key="s.key"><i :style="{ background: s.color }" />{{ s.label }} <b>{{ sums[s.key] }}</b></span>
      <span>成功率 <b>{{ count ? (sums.succeeded / count * 100).toFixed(1) + '%' : '—' }}</b></span>
    </div>
    <div class="plot" v-if="points.length && count" @pointerleave="hover = null">
      <div v-for="n in 5" :key="n" class="grid-line" :style="{ bottom: (n - 1) * 25 + '%' }">
        <span>{{ (n - 1) * step }}</span>
      </div>
      <!-- 每一列对应真实完成时段，堆叠后总高度为执行次数，不在空闲小时之间插值。 -->
      <div v-for="(item, index) in points" :key="item.start" class="tick"
        :style="{ left: index * 100 / points.length + '%', width: 100 / points.length + '%' }"
        @pointerenter="hover = index" @focus="hover = index" @blur="hover = null"
        tabindex="0" :aria-label="item.time + '，成功 ' + item.succeeded + '，失败 ' + item.failed">
        <div class="stack" aria-hidden="true">
          <i v-for="s in series" :key="s.key" :style="{ height: item[s.key] * 25 / step + '%', background: s.color }" />
        </div>
        <span class="axis" v-if="index === points.length - 1 || index % (hours / 6) === 0 && index < points.length - 2"
          :class="{ minor: index !== points.length - 1 && index % (hours / 3) !== 0 }">{{ item.time.slice(-5) }}</span>
        <template v-if="index === hover">
          <div class="tip" :class="{ flip: index >= points.length / 2 }">
            {{ item.time }}
            <div v-for="s in series" :key="s.key"><i :style="{ background: s.color }" />{{ s.label }}<b>{{ item[s.key] }}</b></div>
          </div>
        </template>
      </div>
    </div>
    <div class="empty-plot" v-else>{{ points.length ? '所选时段暂无成功或失败记录' : '暂无执行结果数据' }}</div>
  </section>
</template>

<script setup>
// Vue 根据已缓存的小时统计切换时间范围，无需重新查询每一条日志。
import { computed, ref, watch } from 'vue'
// Element Plus 的说明图标提示用户区分任务行数与执行次数。
import { InfoFilled } from '@element-plus/icons-vue'
import { formatUnixSeconds } from '../utils/datetime'

const props = defineProps({ data: { type: Array, default: () => [] } })
const hours = ref(24)
const hover = ref(null)
watch(hours, () => { hover.value = null })
const series = [
  { key: 'succeeded', label: '成功', color: '#139983' },
  { key: 'failed', label: '失败', color: '#e26761' },
]
const points = computed(() => props.data.slice(-hours.value).map(item => ({
  ...item, time: formatUnixSeconds(item.start).slice(5, 16),
})))
const sums = computed(() => Object.fromEntries(series.map(({ key }) =>
  [key, points.value.reduce((n, p) => n + p[key], 0)])))
const count = computed(() => sums.value.succeeded + sums.value.failed)
// 四等分纵轴，按 1、2、5 的倍数取整，少量任务也不会出现半次执行的刻度。
const step = computed(() => {
  const min = Math.max(1, ...points.value.map(p => p.succeeded + p.failed)) / 4
  const base = Math.pow(10, Math.max(0, Math.floor(Math.log10(min))))
  return base * [1, 2, 5, 10].find(n => n * base >= min)
})
</script>

<style scoped>
.trend { min-width: 0; container-type: inline-size; }
header, h2, .summary, .summary span, .tip div { display: flex; align-items: center; }
header { justify-content: space-between; gap: 8px; flex-wrap: wrap; }
h2 { font-size: 16px; gap: 7px; margin: 0; font-weight: 600; }
h2 .el-icon { font-size: 14px; color: #a5b1c3; }
.ranges { padding: 3px; background: #f1f4f9; border-radius: 7px; }
.ranges button { border: 0; border-radius: 5px; color: #65738b; padding: 5px 10px; background: none; cursor: pointer; font-size: 12px; }
.ranges button[aria-pressed=true] { background: white; color: #2566d5; box-shadow: 0 1px 4px #2134551c; font-weight: 600; }
.summary { margin: 16px 0 0; gap: 18px; font-size: 13px; color: #66758d; flex-wrap: wrap; }
.summary span { gap: 6px; }
.summary b { color: #182940; font-weight: 600; }
.summary span:last-child { margin-left: auto; }
.summary i, .tip i { width: 8px; height: 8px; border-radius: 50%; }
.plot, .empty-plot { position: relative; height: 142px; margin: 23px 14px 24px 34px; }
.empty-plot { margin-inline: 0; display: grid; place-items: center; color: #72829a; font-size: 13px; }

.grid-line { position: absolute; width: 100%; border-top: 1px dashed #e5eaf3; }
.grid-line span, .axis { position: absolute; font-size: 11px; color: #78889e; }
.grid-line span { right: calc(100% + 10px); transform: translateY(-50%); }
.tick { position: absolute; height: 100%; cursor: crosshair; }
.tick:has(.tip) { z-index: 2; }
.axis { top: calc(100% + 10px); left: 50%; transform: translateX(-50%); }
.stack { height: 100%; width: min(60%, 30px); margin: auto; display: flex; flex-direction: column-reverse; }
.stack i:last-child { border-radius: 3px 3px 0 0; }
.tick:has(.tip) { background: #315bff0a; }
@media (prefers-reduced-motion: no-preference) { .stack i { transition: height .2s ease-out; } }
.tip { position: absolute; top: 12px; left: calc(50% + 12px); pointer-events: none; border-radius: 8px; padding: 10px 14px; min-width: 90px; background: #172940f2; color: white; font-size: 12px; }
.tip.flip { left: auto; right: calc(50% + 12px); }
.tip div { margin-top: 6px; gap: 6px; }
.tip b { margin-left: auto; }
@container (max-width: 460px) {
  .plot { margin-right: 24px; }
  .axis.minor { display: none; }
  .summary { gap: 8px; }
}
</style>
