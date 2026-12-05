<template>
  <div>
    <el-alert
      v-if="legacy"
      :title="legacyHint"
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
import { computed, onMounted, reactive, ref } from 'vue'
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

// 旧队列里可以复制的渠道。后端 LEGACY_CHANNEL_JOBS 决定真正能落地的应用，
// 这里只控制勾选框是否可选；表里没有的渠道后端会计入 unsupported。
const LEGACY_CHANNELS = ['抖音', '拼多多']
const legacyHint = computed(
  () => `可复制有飞书记录 ID 的${LEGACY_CHANNELS.join('、')}任务。复制后，旧队列中的任务和状态保持原样。`,
)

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

function canJoin(row) {
  if (legacy.value) {
    // 渠道、飞书记录、店铺三者齐备才能复制；渠道白名单与后端映射保持一致。
    return Boolean(
      row.task_id
      && row.shop?.trim()
      && row.record_id?.trim()
      && LEGACY_CHANNELS.includes(row.channel),
    )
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
    // unsupported 是该渠道还没配上架应用（快手小店、天猫等），要和「重复/不可用」分开说。
    const notes = []
    if (skipped) notes.push(`跳过 ${skipped} 条重复或不可用的任务`)
    if (unsupported) notes.push(`${unsupported} 条渠道尚无上架应用`)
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

onMounted(() => {
  // 总览点状态跳转时带 ?status=，进入后按该状态查询。
  const status = String(route.query.status || '').trim()
  if (status) filter.status = status
  load()
})
</script>

<style scoped>
.toolbar {
  margin-bottom: 8px;
}
</style>
