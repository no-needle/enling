<template>
  <div v-loading="loading">
    <el-card shadow="never" class="queue-mode-card">
      <template #header>
        <span>Worker 取数队列</span>
        <el-tag type="warning" size="small" style="margin-left: 8px">临时</el-tag>
      </template>
      <p class="hint">
        控制本机 <code>python -m scheduler</code> 拉取新任务队列还是渠道队列。渠道队列后期会取消。
      </p>
      <el-radio-group v-model="queueMode.mode" @change="onModeChange">
        <el-radio-button value="dispatch">新任务队列 /dispatch</el-radio-button>
        <el-radio-button value="product">渠道队列（兼容）/tasks</el-radio-button>
      </el-radio-group>
      <div v-if="queueMode.mode === 'product'" class="product-fields">
        <el-form :inline="true" @submit.prevent>
          <el-form-item label="channel" required>
            <el-input
              v-model="queueMode.product_channel"
              placeholder="如 抖音"
              style="width: 140px"
              clearable
            />
          </el-form-item>
          <el-form-item label="shop" required>
            <el-input
              v-model="queueMode.product_shop"
              placeholder="店铺名"
              style="width: 180px"
              clearable
            />
          </el-form-item>
        </el-form>
      </div>
      <el-button type="primary" size="small" :loading="savingMode" @click="saveMode">
        保存取数模式
      </el-button>
      <span v-if="modeSavedHint" class="saved">{{ modeSavedHint }}</span>
    </el-card>

    <el-row :gutter="16" style="margin-bottom: 16px; margin-top: 16px">
      <el-col :span="8">
        <el-card shadow="never">
          <template #header>应用</template>
          <div class="big">{{ stats.apps ?? 0 }}</div>
          <el-button text type="primary" @click="$router.push('/apps')">管理应用</el-button>
        </el-card>
      </el-col>
    </el-row>
    <el-row :gutter="16">
      <el-col :span="12">
        <el-card shadow="never" :class="{ active: queueMode.mode === 'dispatch' }">
          <template #header>任务队列 /dispatch</template>
          <el-descriptions :column="2" border>
            <el-descriptions-item
              v-for="(n, k) in dispatchEntries"
              :key="k"
              :label="k"
            >
              {{ n }}
            </el-descriptions-item>
          </el-descriptions>
        </el-card>
      </el-col>
      <el-col :span="12">
        <el-card shadow="never" :class="{ active: queueMode.mode === 'product' }">
          <template #header>渠道队列（兼容） /tasks</template>
          <el-descriptions :column="2" border>
            <el-descriptions-item
              v-for="(n, k) in productEntries"
              :key="k"
              :label="k"
            >
              {{ n }}
            </el-descriptions-item>
          </el-descriptions>
        </el-card>
      </el-col>
    </el-row>
    <div style="margin-top: 16px">
      <el-button type="primary" @click="load">刷新</el-button>
    </div>
  </div>
</template>

<script setup>
import { computed, onMounted, reactive, ref } from 'vue'
import { ElMessage } from 'element-plus'
import { fetchQueueMode, fetchStats, saveQueueMode } from '../api'

const loading = ref(false)
const savingMode = ref(false)
const modeSavedHint = ref('')
const stats = ref({ dispatch: {}, product: {} })
const queueMode = reactive({
  mode: 'dispatch',
  product_channel: '',
  product_shop: '',
})

const dispatchEntries = computed(() => stats.value.dispatch || {})
const productEntries = computed(() => stats.value.product || {})

function onModeChange() {
  modeSavedHint.value = '未保存'
}

async function saveMode() {
  savingMode.value = true
  modeSavedHint.value = ''
  try {
    const data = await saveQueueMode({
      mode: queueMode.mode,
      product_channel: queueMode.product_channel,
      product_shop: queueMode.product_shop,
    })
    queueMode.mode = data.mode
    queueMode.product_channel = data.product_channel || ''
    queueMode.product_shop = data.product_shop || ''
    modeSavedHint.value = '已保存'
    ElMessage.success(
      data.mode === 'product'
        ? `Worker 将拉渠道队列 ${data.product_channel}/${data.product_shop}`
        : 'Worker 将拉新任务队列 /dispatch',
    )
  } catch (e) {
    ElMessage.error(e?.response?.data?.detail || e.message || '保存失败')
  } finally {
    savingMode.value = false
  }
}

async function load() {
  loading.value = true
  try {
    const [s, q] = await Promise.all([fetchStats(), fetchQueueMode()])
    stats.value = s
    queueMode.mode = q.mode || 'dispatch'
    queueMode.product_channel = q.product_channel || ''
    queueMode.product_shop = q.product_shop || ''
    modeSavedHint.value = ''
  } catch (e) {
    ElMessage.error(e?.response?.data?.detail || e.message || '加载失败')
  } finally {
    loading.value = false
  }
}

onMounted(load)
</script>

<style scoped>
.big {
  font-size: 28px;
  font-weight: 600;
  margin-bottom: 4px;
}
.queue-mode-card {
  margin-bottom: 8px;
}
.hint {
  margin: 0 0 12px;
  color: #606266;
  font-size: 13px;
}
.product-fields {
  margin: 12px 0;
}
.saved {
  margin-left: 10px;
  color: #909399;
  font-size: 12px;
}
.active {
  outline: 2px solid #409eff;
  outline-offset: 2px;
}
</style>
