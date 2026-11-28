<template>
  <div v-loading="loading">
    <el-row :gutter="16" style="margin-bottom: 16px">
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
import { computed, onMounted, ref } from 'vue'
import { ElMessage } from 'element-plus'
import { fetchStats } from '../api'

const loading = ref(false)
const stats = ref({ dispatch: {}, product: {} })

const dispatchEntries = computed(() => stats.value.dispatch || {})
const productEntries = computed(() => stats.value.product || {})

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
</style>
