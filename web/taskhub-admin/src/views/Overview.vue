<template>
  <div v-loading="loading">
    <el-card shadow="never" class="queue-mode-card">
      <template #header>从渠道队列取任务</template>
      <p class="hint">从店铺目录选择渠道和店铺，将排队中的商品加入任务队列。</p>
      <el-form :inline="true" @submit.prevent="takeTasks">
        <el-form-item label="渠道" required>
          <el-select
            v-model="source.channel"
            filterable
            clearable
            placeholder="选择渠道"
            style="width: 160px"
            :loading="shopsLoading"
            @change="onChannelChange"
          >
            <el-option v-for="c in channels" :key="c" :label="c" :value="c" />
          </el-select>
        </el-form-item>
        <el-form-item label="店铺" required>
          <el-select
            v-model="source.shop"
            filterable
            clearable
            placeholder="选择店铺"
            style="width: 260px"
            :loading="shopsLoading"
            :disabled="!source.channel"
          >
            <el-option
              v-for="s in shopsForChannel"
              :key="s.shop_key"
              :label="s.name || s.shop_key"
              :value="s.name || s.shop_key"
            />
          </el-select>
        </el-form-item>
        <el-form-item>
          <el-button
            type="primary"
            native-type="submit"
            :loading="importing"
            :disabled="!source.channel.trim() || !source.shop.trim()"
          >取任务</el-button>
        </el-form-item>
      </el-form>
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
        <el-card shadow="never">
          <template #header>任务队列 /dispatch</template>
          <el-descriptions :column="2" border>
            <el-descriptions-item
              v-for="(n, k) in dispatchEntries"
              :key="k"
              :label="k"
            >
              <button
                v-if="k !== 'total'"
                type="button"
                class="stat-link"
                @click="goDispatch(k)"
              >{{ n }}</button>
              <span v-else>{{ n }}</span>
            </el-descriptions-item>
          </el-descriptions>
        </el-card>
      </el-col>
      <el-col :span="12">
        <el-card shadow="never">
          <template #header>渠道队列（兼容） /tasks</template>
          <el-descriptions :column="2" border>
            <el-descriptions-item
              v-for="(n, k) in productEntries"
              :key="k"
              :label="k"
            >
              <button
                v-if="k !== 'total'"
                type="button"
                class="stat-link"
                @click="goProduct(k)"
              >{{ n }}</button>
              <span v-else>{{ n }}</span>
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
defineOptions({ name: 'Overview' })

import { computed, onMounted, onUnmounted, reactive, ref } from 'vue'
import { useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'
import { connectTaskSocket, fetchStats, importProductTasks, listShops } from '../api'

const router = useRouter()
const loading = ref(false)
const shopsLoading = ref(false)
const importing = ref(false)
const stats = ref({ dispatch: {}, product: {} })
const shops = ref([])
const source = reactive({ channel: '', shop: '' })
let socket

const dispatchEntries = computed(() => stats.value.dispatch || {})
const productEntries = computed(() => stats.value.product || {})

const channels = computed(() => {
  const set = new Set()
  for (const shop of shops.value) {
    const channel = String(shop.channel || '').trim()
    if (channel) set.add(channel)
  }
  return [...set].sort()
})

const shopsForChannel = computed(() => {
  const channel = source.channel.trim()
  if (!channel) return []
  return shops.value.filter((shop) => String(shop.channel || '').trim() === channel)
})

function onChannelChange() {
  source.shop = ''
}

function goDispatch(status) {
  router.push({ path: '/dispatch', query: { status } })
}

function goProduct(status) {
  router.push({ path: '/product', query: { status } })
}

async function takeTasks() {
  if (importing.value || !source.channel.trim() || !source.shop.trim()) return
  importing.value = true
  try {
    const { imported, skipped } = await importProductTasks({
      channel: source.channel.trim(),
      shop: source.shop.trim(),
    })
    if (skipped) {
      ElMessage.warning(`已加入 ${imported} 条，另有 ${skipped} 条缺少飞书记录 ID，仍在渠道队列`)
    } else if (imported) {
      ElMessage.success(`已加入任务队列 ${imported} 条`)
    } else {
      ElMessage.info('当前渠道和店铺没有待取任务')
    }
    await loadStats()
  } catch (e) {
    ElMessage.error(e?.response?.data?.detail || e.message || '取任务失败')
  } finally {
    importing.value = false
  }
}

async function loadShops() {
  shopsLoading.value = true
  try {
    shops.value = await listShops({ enabled_only: true })
  } catch (e) {
    shops.value = []
    ElMessage.error(e?.response?.data?.detail || e.message || '加载店铺失败')
  } finally {
    shopsLoading.value = false
  }
}

async function loadStats() {
  loading.value = true
  try {
    stats.value = await fetchStats()
  } catch (e) {
    ElMessage.error(e?.response?.data?.detail || e.message || '加载统计失败')
  } finally {
    loading.value = false
  }
}

async function load() {
  await Promise.all([loadShops(), loadStats()])
}

onMounted(() => {
  load()
  // Redis 重新订阅后可能有消息缺口，和普通任务变更一样重新读取统计。
  socket = connectTaskSocket((msg) => {
    if (!msg || !msg.type) return
    if (['task_updated', 'task_created', 'task_deleted', 'task_batch', 'task_resync'].includes(msg.type)) {
      loadStats()
    }
  })
})

onUnmounted(() => {
  try {
    socket?.close()
  } catch {
    /* ignore */
  }
})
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
.stat-link {
  border: 0;
  background: transparent;
  color: #409eff;
  cursor: pointer;
  padding: 0;
  font: inherit;
}
.stat-link:hover {
  text-decoration: underline;
}
</style>
