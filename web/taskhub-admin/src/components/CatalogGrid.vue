<!-- 应用、设备、店铺接口返回完整目录。统一在本地筛选再分页，输入关键词无需重新请求服务端。 -->
<template>
  <div class="catalog-toolbar">
    <el-input v-model="keyword" :prefix-icon="Search" clearable :aria-label="'搜索' + title" :placeholder="placeholder" />
    <el-select v-for="field in selectorOptions" :key="field.key" v-model="selected[field.key]"
      multiple filterable clearable collapse-tags collapse-tags-tooltip :reserve-keyword="false"
      :allow-create="field.allowCreate" default-first-option :aria-label="field.label"
      :placeholder="'全部' + field.label" :class="{ compact: field.options || field.allowCreate }">
      <el-option v-for="option in field.choices" :key="option.value" :value="option.value" :label="option.label" />
    </el-select>
    <el-button @click="clearFilters">清空筛选</el-button>
    <div class="catalog-actions"><slot name="actions" /></div>
  </div>

  <!-- 只有表体或卡片区参与滚动。展开账号时表格自行计算高度，不挤走搜索和分页。 -->
  <div class="grid-body">
    <div v-if="$slots.cards" ref="cards" class="catalog-cards">
      <slot name="cards" :rows="filteredRows" />
    </div>
    <el-table v-else ref="table" :data="pageRows" :row-key="rowKey" v-loading="loading" height="100%"
      scrollbar-always-on border stripe :empty-text="'没有符合条件的' + title">
      <el-table-column type="index" :index="offset + 1" label="序号" width="70" align="center" />
      <slot />
    </el-table>
  </div>
  <div v-if="!$slots.cards" class="catalog-pagination">
    <span>共 {{ pageCount }} 页</span>
    <el-pagination v-model:current-page="page" v-model:page-size="pageSize" :total="filteredRows.length"
      :page-sizes="[10, 20, 50, 100]" layout="total, sizes, prev, pager, next, jumper" />
  </div>
</template>

<script setup>
// Element Plus 的搜索图标区分自由输入框和右侧筛选器，不改变已有关键词匹配规则。
import { Search } from '@element-plus/icons-vue'
// Vue 负责将搜索条件、完整目录和当前页联动，KeepAlive 缓存时每个页面各自保留选择。
import { computed, reactive, ref, watch } from 'vue'

const props = defineProps({
  title: { type: String, required: true },
  rows: { type: Array, required: true },
  rowKey: { type: String, required: true },
  searchFields: { type: Array, required: true },
  selectors: { type: Array, required: true },
  placeholder: { type: String, required: true },
  loading: Boolean,
})
const emit = defineEmits(['page-rows'])
const table = ref(null)
const cards = ref(null)
const keyword = ref('')
const page = ref(1)
const pageSize = ref(20)
const fields = [...props.selectors, {
  key: 'enabled', label: '启用状态',
  options: [{ value: true, label: '已启用' }, { value: false, label: '已停用' }],
}]
const selected = reactive(Object.fromEntries(fields.map(field => [field.key, []])))

// 显示名和标识都可搜索；选择时只按唯一标识匹配，以免不同平台的同名店铺串在一起。
const selectorOptions = computed(() => fields.map(field => {
  if (field.options) return { ...field, choices: field.options }
  const choices = new Map()
  for (const row of props.rows) {
    const value = row[field.key]?.trim()
    if (!value || choices.has(value)) continue
    const name = field.name && row[field.name]?.trim()
    choices.set(value, { value, label: name && name !== value ? `${name}（${value}）` : value })
  }
  return { ...field, choices: [...choices.values()] }
}))

const filteredRows = computed(() => {
  const search = keyword.value.trim().toLowerCase()
  // 同一输入框内任意值匹配即可，不同输入框之间同时生效。保留布尔 false 以便筛选离线和停用。
  return props.rows.filter(row => fields.every(({ key, options }) =>
    !selected[key].length || selected[key].includes(options ? row[key] : row[key]?.trim())
  ) && (!search || props.searchFields.some(key => String(row[key] ?? '').toLowerCase().includes(search))))
})
const pageCount = computed(() => Math.max(1, Math.ceil(filteredRows.value.length / pageSize.value)))
const offset = computed(() => (page.value - 1) * pageSize.value)
const pageRows = computed(() => filteredRows.value.slice(offset.value, offset.value + pageSize.value))

function clearFilters() {
  keyword.value = ''
  for (const field of fields) selected[field.key] = []
}

// 仅用户改变筛选或每页数量时回到第一页，设备心跳刷新和关闭弹窗不会重置页码。
watch([keyword, selected, pageSize], () => { page.value = 1 }, { deep: true })
watch(pageCount, count => { page.value = Math.min(page.value, count) })
// 翻页或重新筛选后从首行开始看。心跳更新只改变行数据，保留当前阅读位置。
watch([keyword, selected, pageSize, page], () => {
  table.value?.setScrollTop(0)
  cards.value?.scrollTo({ top: 0 })
}, { deep: true, flush: 'post' })
// 卡片按筛选结果整屏滚动，订阅范围与卡片一致。列表仍按页渲染。
watch(filteredRows, rows => emit('page-rows', rows), { immediate: true })
</script>

<style scoped>
.catalog-toolbar, .catalog-actions, .catalog-pagination {
  flex: none;
  display: flex;
  align-items: center;
  gap: 10px 12px;
}
.catalog-toolbar {
  flex-wrap: wrap;
  margin-bottom: 12px;
}
.catalog-toolbar > .el-input { width: min(100%, 248px); }
.catalog-toolbar > .el-select { width: min(100%, 184px); }
.catalog-toolbar > .el-select.compact { width: min(100%, 144px); }
.catalog-actions { flex-wrap: wrap; margin-left: auto; gap: 8px; }
.catalog-actions :deep(.el-button + .el-button) { margin-left: 0; }
.catalog-cards { height: 100%; overflow-y: auto; }
.catalog-pagination {
  margin-top: 12px;
  justify-content: safe flex-end;
  overflow-x: auto;
  white-space: nowrap;
  color: var(--el-text-color-regular);
  font-size: 14px;
}
.catalog-pagination > * { flex: none; }
@media (max-width: 900px) {
  .catalog-toolbar { gap: 8px; }
  .catalog-toolbar > .el-input { flex: 1 1 220px; min-width: 0; }
  .catalog-toolbar > .el-select { flex: 1 1 140px; min-width: 0; }
  .catalog-actions { margin-left: 0; gap: 8px; }
}
@media (max-height: 560px), (max-width: 620px) {
  .catalog-toolbar { flex-wrap: nowrap; overflow-x: auto; padding: 2px; }
  .catalog-toolbar > .el-input, .catalog-toolbar > .el-select { flex: none; }
  .catalog-actions { flex-wrap: nowrap; }
}
</style>
