<!-- 上架应用的店铺级渠道配置。单独保存变更，避免覆盖整份应用参数。 -->
<template>
  <el-dialog :model-value="true" :title="channel + '上架 · 店铺降级'" width="min(940px, 95vw)"
    :close-on-click-modal="false" :before-close="closeDialog">
    <p class="summary">共 {{ rows.length }} 家{{ channel }}店铺，已配置降级 {{ count }} 家。
      <span v-if="live">对连接此网关的设备生效，已选定渠道的任务不变。</span>
    </p>
    <el-alert v-if="!live" class="summary" type="info" show-icon :closable="false"
      title="当前仅保存店铺降级配置，暂不改变实际提交方式。" />
    <div class="tools">
      <el-input v-model="query" clearable placeholder="搜索店铺名称" style="width: 210px" />
      <el-select v-model="filter" style="width: 135px">
        <el-option label="全部模式" value="" />
        <el-option v-if="live && job === 'doudian_publish'" label="暂停发布" value="hold" />
        <el-option :label="normalLabel" value="api" />
        <el-option :label="modeLabel" value="browser" />
      </el-select>
      <el-button :loading="loading" @click="load">刷新</el-button>
      <template v-if="writable">
        <el-button type="warning" :disabled="!toBrowser.length || busy" @click="change(toBrowser, true)">手动降级（{{ toBrowser.length }}）</el-button>
        <el-button :disabled="!toApi.length || busy" @click="change(toApi, false)">解除降级（{{ toApi.length }}）</el-button>
      </template>
    </div>
    <el-alert v-if="error" type="error" :title="error" :closable="false" />
    <el-table v-loading="loading || saving" :data="visible" row-key="id" max-height="52vh"
      empty-text="没有匹配的店铺" @selection-change="selected = $event">
      <el-table-column v-if="writable" type="selection" width="44" />
      <el-table-column prop="name" label="店铺名称" min-width="180" />
      <el-table-column :label="live ? '上架模式' : '降级配置'" width="110">
        <template #default="{ row }"><el-tag v-if="held(row)" type="danger">暂停发布</el-tag><el-tag v-else :type="row.browser ? 'warning' : 'success'">{{ row.browser ? modeLabel : normalLabel }}</el-tag></template>
      </el-table-column>
      <el-table-column label="降级原因" width="160">
        <template #default="{ row }">{{ held(row) ? '平台禁止模拟发品' : !row.browser ? '—' : row.source === 'automatic' ? (job === 'tmall_publish' ? '自动 · 接口触发风控' : '自动 · 接口拒绝发品') : '手动降级' }}</template>
      </el-table-column>
      <el-table-column label="降级时间（本地）" width="188">
        <template #default="{ row }">{{ (held(row) || row.browser) && row.changed_at ? new Date(row.changed_at).toLocaleString('zh-CN', { hour12: false }) : '—' }}</template>
      </el-table-column>
      <el-table-column v-if="writable" label="操作" width="100" fixed="right">
        <template #default="{ row }">
          <el-button link type="primary" :disabled="busy" @click="change([row], !held(row) && !row.browser)">{{ held(row) ? '解除暂停' : row.browser ? '解除降级' : '手动降级' }}</el-button>
        </template>
      </el-table-column>
    </el-table>
  </el-dialog>
</template>

<script setup>
// Vue 负责对话框状态、筛选和轮询清理，Element Plus 提供批量修改前的确认。
import { computed, onMounted, onUnmounted, ref } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { hasPerm } from '../auth'
import { publishModes } from '../api'

const props = defineProps({ live: Boolean, job: { type: String, required: true }, channel: { type: String, required: true } })
const live = props.live
const modeLabel = live ? '网页提交' : '已配置'
const normalLabel = live ? 'API 优先' : '未配置'
const emit = defineEmits(['close'])
const writable = hasPerm('app:write')
const rows = ref([])
const selected = ref([])
const query = ref('')
const filter = ref('')
const error = ref('')
const loading = ref(false)
const saving = ref(false)
const busy = computed(() => loading.value || saving.value || !!error.value)
// 暂停需要单店核实，避免批量切换时意外恢复发布。
const held = row => row.source === 'platform_hold'
const count = computed(() => rows.value.filter(row => row.browser).length)
const visible = computed(() => rows.value.filter(row =>
  row.name.includes(query.value.trim()) && (!filter.value || (held(row) ? 'hold' : row.browser ? 'browser' : 'api') === filter.value)))
// 筛选后不操作隐藏的店铺，混选时也只更新模式需要变化的记录。
const checked = computed(() => visible.value.filter(row => selected.value.some(item => item.id === row.id)))
const toBrowser = computed(() => checked.value.filter(row => !held(row) && !row.browser))
const toApi = computed(() => checked.value.filter(row => row.browser))

function closeDialog() {
  if (!saving.value) emit('close')
}

async function load() {
  if (loading.value || saving.value) return
  loading.value = true
  try {
    rows.value = await publishModes(props.job)
    error.value = ''
  } catch (e) {
    error.value = e.response?.data?.detail || e.message || '读取失败，请刷新后重试'
  } finally {
    loading.value = false
  }
}

async function change(items, browser) {
  if (busy.value || !items.length) return
  if (items.length > 500) return ElMessage.warning('每次最多选择 500 家店铺')
  const names = items.slice(0, 3).map(row => row.name).join('、')
  const target = items.length > 3 ? names + ' 等 ' + items.length + ' 家店铺' : names
  saving.value = true
  try {
    const action = held(items[0]) ? '解除暂停（请确认平台限制已解除）' : browser ? '设置降级' : '解除降级'
    const impact = live ? '所有设备的后续任务都会生效。' : '仅保存配置，暂不改变实际提交方式。'
    await ElMessageBox.confirm('确认给「' + target + '」' + action + '？' + impact, '确认修改降级配置')
    await publishModes(props.job, { shop_ids: items.map(row => row.id), browser })
    ElMessage.success('已保存降级配置')
  } catch (e) {
    if (e === 'cancel' || e === 'close') return
    ElMessage.error(e.response?.data?.detail || '未确认保存结果，请核对最新状态')
  } finally {
    saving.value = false
  }
  await load()
}

// 自动降级由设备上报。操作员正在勾选时不刷新，避免打断批量选择。
let timer
onMounted(() => {
  load()
  timer = setInterval(() => {
    if (!document.hidden && !selected.value.length) load()
  }, 15000)
})
onUnmounted(() => clearInterval(timer))
</script>

<style scoped>
.summary { margin: 0 0 16px; color: var(--el-text-color-secondary); }
.tools { display: flex; gap: 10px; align-items: center; flex-wrap: wrap; margin-bottom: 12px; }
.tools .el-button { margin-left: 0; }
</style>
