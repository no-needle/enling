<template>
  <div class="management-page">
    <CatalogGrid title="应用" :rows="rows" :loading="loading" row-key="job_name"
      :search-fields="['job_name', 'display_name', 'description', 'env_packages']"
      :selectors="[{ key: 'job_name', name: 'display_name', label: '应用' }]"
      placeholder="搜索脚本、显示名、说明或环境包">
      <template #actions>
        <PluginMarket v-if="hasPerm('user:admin') && hasPerm('role:admin')" @refresh="load" />
        <el-button type="primary" @click="openCreate">添加应用</el-button>
        <el-button @click="load">刷新</el-button>
      </template>
      <el-table-column prop="job_name" label="job_name（脚本）" min-width="140" />
      <el-table-column prop="display_name" label="显示名" width="140" />
      <el-table-column prop="description" label="说明" min-width="180" show-overflow-tooltip />
      <el-table-column label="env_packages" width="140">
        <template #default="{ row }">
          {{ (row.env_packages || []).join(', ') }}
        </template>
      </el-table-column>
      <el-table-column prop="max_concurrency" label="全局并发上限" width="145" align="center" />
      <el-table-column label="启用" width="80">
        <template #default="{ row }">
          <el-tag :type="row.enabled ? 'success' : 'info'" size="small">
            {{ row.enabled ? '是' : '否' }}
          </el-tag>
        </template>
      </el-table-column>
      <el-table-column label="应用降级" width="105" align="center">
        <template #default="{ row }">
          <el-tag v-if="channels[row.job_name]" :type="row.downgrade_enabled ? 'success' : 'info'" size="small">
            {{ row.downgrade_enabled ? '已开启' : '已关闭' }}
          </el-tag>
          <span v-else>—</span>
        </template>
      </el-table-column>
      <el-table-column label="操作" width="270" fixed="right">
        <template #default="{ row }">
          <el-button v-if="channels[row.job_name] && row.downgrade_enabled && hasPerm('shop:read')"
            size="small" type="primary" plain @click="modeJob = row.job_name">店铺降级</el-button>
          <el-button size="small" @click="openEdit(row)">编辑</el-button>
          <el-button size="small" type="danger" @click="onDelete(row)">删除</el-button>
        </template>
      </el-table-column>
    </CatalogGrid>

    <PublishModes v-if="modeJob" :job="modeJob" :channel="channels[modeJob]" :live="formCatalog.live_downgrade.includes(modeJob)" @close="modeJob = ''" />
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
        <TaskFields v-model="form.payload_text" :job="form.job_name.trim()" />
        <el-form-item label="默认参数 JSON">
          <el-input v-model="form.payload_text" type="textarea" :rows="8" />
        </el-form-item>
        <el-form-item label="全局并发上限" required>
          <!-- 此处填写所有设备共享的名额，单机并发数由设备管理独立控制。 -->
          <el-input-number v-model="form.max_concurrency" :min="1" :precision="0" />
          <div class="limit-help">{{ browserJob
            ? '所有设备共享该应用的名额。同一设备上三个平台合计最多执行一个上架任务。'
            : '填写正整数。例如填 30，所有设备合计最多同时执行 30 个该应用的任务。调低上限不会中断已领取的任务。' }}</div>
        </el-form-item>
        <el-form-item v-if="browserJob" label="应用降级">
          <el-switch v-model="form.downgrade_enabled" active-text="开启" inactive-text="关闭" />
          <div class="limit-help">开启并保存后，可在应用列表的“店铺降级”中选择{{ channels[form.job_name.trim()] }}店铺。
            关闭后保留已选店铺，重新开启会恢复原配置。
            <strong v-if="!formCatalog.live_downgrade.includes(form.job_name.trim())">目前仅保存配置，暂不改变实际提交方式。</strong>
          </div>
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
import PluginMarket from './PluginMarket.vue'
import TaskFields from '../components/TaskFields.vue'
import { formCatalog } from '../formCatalog'

defineOptions({ name: 'AppsView' })

import { computed, onMounted, reactive, ref } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { createApp, deleteApp, listApps, updateApp } from '../api'
import CatalogGrid from '../components/CatalogGrid.vue'

import { hasPerm } from '../auth'
import PublishModes from './PublishModes.vue'

// 只有已接入上架流程的三个脚本允许按店铺切换，审核、采集和准备任务不显示开关。
const channels = computed(() => Object.assign(Object.create(null), formCatalog.value.downgrade_channels))
const modeJob = ref('')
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
  downgrade_enabled: false,
})

const browserJob = computed(() =>
  Object.hasOwn(channels.value, form.job_name.trim()))


function resetForm() {
  form.job_name = ''
  form.display_name = ''
  form.description = ''
  form.env_packages_text = ''
  form.payload_text = '{\n  "mode": "once"\n}'
  form.max_concurrency = 1
  form.enabled = true
  form.downgrade_enabled = false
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
  form.downgrade_enabled = !!row.downgrade_enabled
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
  // 清空输入框时明确提示，避免保存其他字段时意外将原有并发数重置为 1。
  if (!Number.isSafeInteger(form.max_concurrency) || form.max_concurrency < 1) {
    ElMessage.error('全局并发上限请填写正整数')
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
    max_concurrency: form.max_concurrency,
    enabled: !!form.enabled,
    ...(browserJob.value ? { downgrade_enabled: form.downgrade_enabled } : {}),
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
