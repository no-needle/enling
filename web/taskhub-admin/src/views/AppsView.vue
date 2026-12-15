<template>
  <div>
    <el-form :inline="true" class="toolbar">
      <el-form-item>
        <el-button type="success" @click="openCreate">添加应用</el-button>
        <el-button @click="load">刷新</el-button>
      </el-form-item>
    </el-form>

    <el-table :data="rows" v-loading="loading" border stripe>
      <el-table-column type="index" label="序号" width="70" align="center" />
      <el-table-column prop="job_name" label="job_name（脚本）" min-width="140" />
      <el-table-column prop="display_name" label="显示名" width="140" />
      <el-table-column prop="description" label="说明" min-width="180" show-overflow-tooltip />
      <el-table-column label="env_packages" width="140">
        <template #default="{ row }">
          {{ (row.env_packages || []).join(', ') }}
        </template>
      </el-table-column>
      <el-table-column prop="max_concurrency" label="单设备并发上限" width="145" align="center" />
      <el-table-column label="启用" width="80">
        <template #default="{ row }">
          <el-tag :type="row.enabled ? 'success' : 'info'" size="small">
            {{ row.enabled ? '是' : '否' }}
          </el-tag>
        </template>
      </el-table-column>
      <el-table-column label="操作" width="200" fixed="right">
        <template #default="{ row }">
          <el-button size="small" @click="openEdit(row)">编辑</el-button>
          <el-button size="small" type="danger" @click="onDelete(row)">删除</el-button>
        </template>
      </el-table-column>
    </el-table>

    <el-dialog
      v-model="showDialog"
      :title="editing ? '编辑应用' : '添加应用'"
      width="640px"
      destroy-on-close
    >
      <el-form label-width="120px">
        <el-form-item label="job_name" required>
          <el-input
            v-model="form.job_name"
            :disabled="editing"
            placeholder="与 apps 注册名一致，如 doudian_publish"
          />
        </el-form-item>
        <el-form-item label="显示名">
          <el-input v-model="form.display_name" placeholder="抖店上架" />
        </el-form-item>
        <el-form-item label="说明">
          <el-input v-model="form.description" type="textarea" :rows="2" />
        </el-form-item>
        <el-form-item label="env_packages">
          <el-input
            v-model="form.env_packages_text"
            placeholder="逗号分隔，如 doudian"
          />
        </el-form-item>
        <el-form-item label="默认参数 JSON">
          <el-input v-model="form.payload_text" type="textarea" :rows="8" />
        </el-form-item>
        <el-form-item label="单设备并发上限">
          <el-input-number v-model="form.max_concurrency" :min="1" :max="8" :precision="0"
            :disabled="browserJob" />
          <div class="limit-help">{{ browserJob
            ? '抖店、天猫、拼多多共用浏览器，同一设备最多运行一个上架任务。'
            : '每台设备独立计数，范围 1–8。飞书准备可与上架同时运行，调低上限不会中断已领取的任务。' }}</div>
        </el-form-item>
        <el-form-item label="启用">
          <el-switch v-model="form.enabled" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="showDialog = false">取消</el-button>
        <el-button type="primary" :loading="saving" @click="onSave">保存</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<script setup>
defineOptions({ name: 'AppsView' })

import { computed, onMounted, reactive, ref, watch } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { createApp, deleteApp, listApps, updateApp } from '../api'

const loading = ref(false)
const saving = ref(false)
const showDialog = ref(false)
const editing = ref(false)
const rows = ref([])
const form = reactive({
  job_name: '',
  display_name: '',
  description: '',
  env_packages_text: '',
  payload_text: '{\n  "mode": "once"\n}',
  max_concurrency: 1,
  enabled: true,
})

const browserJob = computed(() =>
  ['doudian_publish', 'tmall_publish', 'pdd_publish'].includes(form.job_name.trim()))
watch(browserJob, (locked) => { if (locked) form.max_concurrency = 1 })

function resetForm() {
  form.job_name = ''
  form.display_name = ''
  form.description = ''
  form.env_packages_text = ''
  form.payload_text = '{\n  "mode": "once"\n}'
  form.max_concurrency = 1
  form.enabled = true
}

function openCreate() {
  editing.value = false
  resetForm()
  showDialog.value = true
}

function openEdit(row) {
  editing.value = true
  form.job_name = row.job_name
  form.display_name = row.display_name || ''
  form.description = row.description || ''
  form.env_packages_text = (row.env_packages || []).join(', ')
  form.payload_text = JSON.stringify(row.default_payload || {}, null, 2)
  form.max_concurrency = row.max_concurrency || 1
  form.enabled = !!row.enabled
  showDialog.value = true
}

async function load() {
  loading.value = true
  try {
    rows.value = await listApps()
  } catch (e) {
    ElMessage.error(e?.response?.data?.detail || e.message || '加载失败')
  } finally {
    loading.value = false
  }
}

async function onSave() {
  let payload = {}
  try {
    payload = JSON.parse(form.payload_text || '{}')
  } catch {
    ElMessage.error('默认参数不是合法 JSON')
    return
  }
  if (!form.job_name?.trim()) {
    ElMessage.error('请填写 job_name')
    return
  }
  const body = {
    display_name: form.display_name,
    description: form.description,
    env_packages: form.env_packages_text
      .split(/[,，\s]+/)
      .map((x) => x.trim())
      .filter(Boolean),
    default_payload: payload,
    max_concurrency: browserJob.value ? 1 : (form.max_concurrency || 1),
    enabled: !!form.enabled,
  }
  saving.value = true
  try {
    if (editing.value) {
      await updateApp(form.job_name.trim(), body)
    } else {
      await createApp({ job_name: form.job_name.trim(), ...body })
    }
    ElMessage.success('已保存')
    showDialog.value = false
    await load()
  } catch (e) {
    ElMessage.error(e?.response?.data?.detail || e.message || '保存失败')
  } finally {
    saving.value = false
  }
}

async function onDelete(row) {
  try {
    await ElMessageBox.confirm(`删除应用 ${row.job_name}？`, '确认', {
      type: 'warning',
    })
    await deleteApp(row.job_name)
    ElMessage.success('已删除')
    await load()
  } catch (e) {
    if (e === 'cancel' || e === 'close') return
    ElMessage.error(e?.response?.data?.detail || e.message || '删除失败')
  }
}

onMounted(load)
</script>

<style scoped>
.limit-help { color: var(--el-text-color-secondary); font-size: 12px; line-height: 1.6; margin-top: 6px; width: 100%; }
</style>

<style scoped>
.toolbar {
  margin-bottom: 8px;
}
</style>
