<template>
  <div class="workspace">
    <el-form :inline="true" class="toolbar">
      <el-form-item label="应用目录">
        <el-select
          v-model="app"
          filterable
          clearable
          placeholder="选择 logs 子目录"
          style="width: 220px"
          @change="onAppChange"
        >
          <el-option v-for="a in apps" :key="a" :label="a === 'taskhub_server' ? 'Server 后台' : a" :value="a" />
        </el-select>
      </el-form-item>
      <el-form-item>
        <el-button type="primary" @click="loadApps">刷新目录</el-button>
      </el-form-item>
    </el-form>

    <el-row :gutter="12">
      <el-col :span="8">
        <el-table
          :data="files"
          v-loading="loadingFiles"
          border
          stripe
          highlight-current-row
          height="560"
          @current-change="onFileSelect"
        >
          <el-table-column prop="name" label="文件" min-width="160" show-overflow-tooltip />
          <el-table-column prop="size" label="大小" width="80">
            <template #default="{ row }">{{ formatSize(row.size) }}</template>
          </el-table-column>
          <el-table-column prop="mtime" label="mtime" width="160" />
        </el-table>
      </el-col>
      <el-col :span="16">
        <div class="log-toolbar">
          <span>{{ currentFile || '选择左侧日志文件' }}</span>
          <el-button
            size="small"
            :disabled="!currentFile"
            :loading="loadingContent"
            @click="loadContent"
          >
            刷新内容
          </el-button>
        </div>
        <el-alert
          v-if="content.truncated"
          type="warning"
          :closable="false"
          title="内容已截断（仅显示末尾）"
          style="margin-bottom: 8px"
        />
        <pre class="log-box" v-loading="loadingContent">{{ content.content || '' }}</pre>
      </el-col>
    </el-row>
  </div>
</template>

<script setup>
defineOptions({ name: 'LogsView' })

import { onMounted, reactive, ref } from 'vue'
import { ElMessage } from 'element-plus'
import { fetchLogApps, fetchLogContent, fetchLogFiles } from '../api'

const apps = ref([])
const app = ref('')
const files = ref([])
const currentFile = ref('')
const loadingFiles = ref(false)
const loadingContent = ref(false)
const content = reactive({ content: '', truncated: false, line_count: 0 })

function formatSize(n) {
  if (n < 1024) return `${n}B`
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)}K`
  return `${(n / 1024 / 1024).toFixed(1)}M`
}

async function loadApps() {
  try {
    apps.value = await fetchLogApps()
    if (!app.value && apps.value.includes('taskhub_server')) {
      app.value = 'taskhub_server'
    }
    if (app.value) await onAppChange()
  } catch (e) {
    ElMessage.error(e?.response?.data?.detail || e.message || '加载失败')
  }
}

async function onAppChange() {
  currentFile.value = ''
  content.content = ''
  content.truncated = false
  if (!app.value) {
    files.value = []
    return
  }
  loadingFiles.value = true
  try {
    files.value = await fetchLogFiles(app.value)
    if (app.value === 'taskhub_server' && files.value.length) {
      await onFileSelect(files.value[0])
    }
  } catch (e) {
    ElMessage.error(e?.response?.data?.detail || e.message || '加载文件失败')
  } finally {
    loadingFiles.value = false
  }
}

async function onFileSelect(row) {
  if (!row) return
  currentFile.value = row.name
  await loadContent()
}

async function loadContent() {
  if (!app.value || !currentFile.value) return
  loadingContent.value = true
  try {
    const data = await fetchLogContent(app.value, currentFile.value)
    content.content = data.content || ''
    content.truncated = !!data.truncated
    content.line_count = data.line_count || 0
  } catch (e) {
    ElMessage.error(e?.response?.data?.detail || e.message || '读取失败')
  } finally {
    loadingContent.value = false
  }
}

onMounted(loadApps)
</script>

<style scoped>
.toolbar {
  margin-bottom: 8px;
}
.log-toolbar {
  display: flex;
  justify-content: space-between;
  align-items: center;
  margin-bottom: 8px;
}
.log-box {
  margin: 0;
  height: clamp(300px, 58dvh, 900px);
  overflow: auto;
  background: #101828;
  color: #dbe6fc;
  padding: 12px;
  border-radius: 10px;
  font-family: Consolas, monospace;
  font-size: 12px;
  line-height: 1.75;
  white-space: pre-wrap;
  word-break: break-all;
}
</style>
