<template>
  <div>
    <el-alert
      v-if="legacy"
      title="抖音 / 拼多多 / 天猫复制后先建「飞书准备」，成功后再自动生成下游上架任务。缺少应用或飞书记录 ID 的任务会暂停。"
      type="info"
      :closable="false"
      class="toolbar"
    />
    <el-form :inline="true" class="toolbar">
      <el-form-item label="渠道">
        <el-input v-model="filter.channel" clearable placeholder="抖音" />
      </el-form-item>
      <el-form-item label="店铺">
        <el-input v-model="filter.shop" clearable />
      </el-form-item>
      <el-form-item label="状态">
        <el-select v-model="filter.status" clearable placeholder="全部状态" style="width: 150px">
          <el-option label="全部状态" value="" />
          <el-option v-for="s in statuses" :key="s" :label="s" :value="s" />
        </el-select>
      </el-form-item>
      <el-form-item>
        <el-button type="primary" @click="load">查询</el-button>
        <el-button v-if="!legacy" type="success" @click="showCreate = true">入队</el-button>
        <el-button
          type="primary"
          :loading="importing"
          :disabled="loading || selected.length === 0"
          @click="joinTasks(selected)"
        >{{ legacy ? '复制到任务队列' : '加入任务队列' }}（{{ selected.length }}）</el-button>
      </el-form-item>
    </el-form>

    <el-table
      ref="taskTable"
      :data="rows"
      row-key="task_id"
      v-loading="loading"
      border
      stripe
      @selection-change="selected = $event"
    >
      <el-table-column type="selection" width="48" :selectable="canJoin" />
      <el-table-column prop="task_id" label="task_id" min-width="150" />
      <el-table-column prop="channel" label="渠道" width="90" />
      <el-table-column prop="shop" label="店铺" min-width="140" />
      <el-table-column prop="link_no" label="链接编号" width="130" />
      <el-table-column prop="record_id" label="record_id" width="120" />
      <el-table-column prop="status" label="状态" width="130" />
      <el-table-column prop="consumer" label="consumer" width="100" />
      <el-table-column label="错误" min-width="120" show-overflow-tooltip>
        <template #default="{ row }">{{ row.last_error || row.error }}</template>
      </el-table-column>
      <el-table-column label="操作" :width="legacy ? 150 : 255" fixed="right">
        <template #default="{ row }">
          <el-button
            size="small"
            type="primary"
            :disabled="loading || importing || !canJoin(row)"
            @click="joinTasks([row])"
          >{{ legacy ? '复制到任务队列' : '加入任务队列' }}</el-button>
          <el-button
            v-if="!legacy"
            size="small"
            :disabled="['成功', '失败', '已转入任务队列'].includes(row.status)"
            @click="onCancel(row)"
          >
            取消
          </el-button>
          <el-button v-if="!legacy" size="small" type="warning" :disabled="row.status === '已转入任务队列'" @click="onRequeue(row)">重入队</el-button>
        </template>
      </el-table-column>
    </el-table>

    <el-dialog v-model="showCreate" title="渠道任务入队（兼容）" width="480px">
      <el-form label-width="100px">
        <el-form-item label="渠道" required>
          <el-input v-model="form.channel" />
        </el-form-item>
        <el-form-item label="店铺" required>
          <el-input v-model="form.shop" />
        </el-form-item>
        <el-form-item label="链接编号">
          <el-input v-model="form.link_no" />
        </el-form-item>
        <el-form-item label="record_id">
          <el-input v-model="form.record_id" />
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
defineOptions({ name: 'ProductView' })

import { computed, onActivated, onMounted, reactive, ref, watch } from 'vue'
import { useRoute } from 'vue-router'
import { ElMessage } from 'element-plus'
import {
  cancelProduct,
  copyLegacyProductTasks,
  createProduct,
  importProductTasks,
  listProduct,
  requeueProduct,
} from '../api'

const route = useRoute()
const legacy = ref(false)
const statuses = computed(() => legacy.value
  ? ['排队中', '执行中', '处理完成', '异常', '超时']
  : ['排队中', '执行中', '成功', '失败', '已转入任务队列'])
const loading = ref(false)
const creating = ref(false)
const importing = ref(false)
const showCreate = ref(false)
const rows = ref([])
const taskTable = ref(null)
const selected = ref([])
const lastQuery = ref({})
const filter = reactive({ channel: '', shop: '', status: '' })

// 旧队列可复制全渠道；后端 LEGACY_CHANNEL_JOBS 决定真正能落地的上架应用。
const form = reactive({
  channel: '抖音',
  shop: '示例店铺',
  link_no: '',
  record_id: '',
})

async function load() {
  loading.value = true
  // 新查询清空勾选，避免带入上一批查询的任务 ID。
  taskTable.value?.clearSelection()
  try {
    const query = {
      channel: filter.channel.trim() || undefined,
      shop: filter.shop.trim() || undefined,
      status: filter.status || undefined,
    }
    const data = await listProduct(query)
    lastQuery.value = query
    legacy.value = data.source === 'legacy'
    rows.value = data.items || []
  } catch (e) {
    ElMessage.error(e?.response?.data?.detail || e.message || '加载失败')
  } finally {
    loading.value = false
  }
}

/** 旧队列：有 task_id + 店铺 + 渠道即可复制；新队列：排队中/失败且有 record_id。 */
function canJoin(row) {
  if (legacy.value) {
    return Boolean(row.task_id && row.shop?.trim() && row.channel?.trim())
  }
  return ['排队中', '失败'].includes(row.status) && Boolean(row.record_id?.trim())
}

async function joinTasks(tasks) {
  if (importing.value || loading.value || tasks.length === 0) return
  importing.value = true
  try {
    const task_ids = tasks.map((row) => row.task_id)
    // 使用展示列表时提交的条件，避免把用户尚未查询的新筛选带到复制请求。
    const { imported, skipped, unsupported } = legacy.value
      ? await copyLegacyProductTasks({ ...lastQuery.value, task_ids })
      : await importProductTasks({ task_ids })
    // unsupported：渠道不在抖音/拼多多/天猫映射里；skipped：重复或不可用。
    const notes = []
    if (skipped) notes.push(`跳过 ${skipped} 条重复或不可用的任务`)
    if (unsupported) notes.push(`${unsupported} 条渠道未支持（已暂停）`)
    if (notes.length) {
      ElMessage.warning(`已加入 ${imported} 条，${notes.join('，')}`)
    } else {
      ElMessage.success(`已加入任务队列 ${imported} 条`)
    }
    await load()
  } catch (e) {
    ElMessage.error(e?.response?.data?.detail || e.message || '加入任务队列失败')
  } finally {
    importing.value = false
  }
}

async function onCreate() {
  creating.value = true
  try {
    await createProduct({ ...form })
    ElMessage.success('已入队')
    showCreate.value = false
    await load()
  } catch (e) {
    ElMessage.error(e?.response?.data?.detail || e.message || '创建失败')
  } finally {
    creating.value = false
  }
}

async function onCancel(row) {
  try {
    await cancelProduct(row.task_id)
    ElMessage.success('已取消')
    await load()
  } catch (e) {
    ElMessage.error(e?.response?.data?.detail || e.message || '取消失败')
  }
}

async function onRequeue(row) {
  try {
    await requeueProduct(row.task_id)
    ElMessage.success('已重入队')
    await load()
  } catch (e) {
    ElMessage.error(e?.response?.data?.detail || e.message || '重入队失败')
  }
}

function applyRouteStatus(status) {
  const next = String(status || '').trim()
  // 仅在有 ?status= 时对齐筛选；无 query 不强制清空用户自己的筛选。
  if (!next || next === filter.status) return false
  filter.status = next
  return true
}

onMounted(() => {
  applyRouteStatus(route.query.status)
  void load()
})

onActivated(() => {
  if (applyRouteStatus(route.query.status)) void load()
})

watch(
  () => (route.name === 'product' ? String(route.query.status || '').trim() : null),
  (status, previous) => {
    // 首次回调交给 onMounted/onActivated；这里只处理同页 query.status 变化。
    if (status === null || previous === undefined || status === previous) return
    if (applyRouteStatus(status)) void load()
  },
)
</script>

<style scoped>
.toolbar {
  margin-bottom: 8px;
}
</style>
