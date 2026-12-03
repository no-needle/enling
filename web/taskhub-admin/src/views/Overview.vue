<template>
  <div v-loading="loading">
    <el-card shadow="never" class="queue-mode-card">
      <template #header>从渠道队列取任务</template>
      <p class="hint">将指定渠道和店铺的待处理商品加入任务队列。</p>
      <el-form :inline="true" @submit.prevent="takeTasks">
        <el-form-item label="渠道" required>
          <el-input v-model="source.channel" placeholder="如 抖音" clearable />
        </el-form-item>
        <el-form-item label="店铺" required>
          <el-input v-model="source.shop" placeholder="店铺名" clearable />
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
              {{ n }}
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
import { fetchStats, importProductTasks } from '../api'

const loading = ref(false)
const importing = ref(false)
const stats = ref({ dispatch: {}, product: {} })
const source = reactive({ channel: '', shop: '' })

const dispatchEntries = computed(() => stats.value.dispatch || {})
const productEntries = computed(() => stats.value.product || {})

async function takeTasks() {
  if (importing.value || !source.channel.trim() || !source.shop.trim()) return
  importing.value = true
  try {
    const { imported, skipped } = await importProductTasks(source)
    if (skipped) {
      ElMessage.warning(`已加入 ${imported} 条，另有 ${skipped} 条缺少飞书记录 ID，仍在渠道队列`)
    } else if (imported) {
      ElMessage.success(`已加入任务队列 ${imported} 条`)
    } else {
      ElMessage.info('当前渠道和店铺没有待取任务')
    }
    await load()
  } catch (e) {
    ElMessage.error(e?.response?.data?.detail || e.message || '取任务失败')
  } finally {
    importing.value = false
  }
}

async function load() {
  loading.value = true
  try {
    stats.value = await fetchStats()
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
</style>
