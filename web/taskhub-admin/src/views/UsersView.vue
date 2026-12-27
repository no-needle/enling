<template>
  <div class="workspace">
    <div class="toolbar">
      <el-button type="primary" size="small" @click="openCreate">添加用户</el-button>
      <span class="hint">账号仅能由管理员添加，不支持自助注册</span>
    </div>
    <el-table :data="users" v-loading="loading" border stripe style="margin-top: 10px">
      <el-table-column prop="username" label="用户名" width="140" />
      <el-table-column prop="display_name" label="显示名" width="140" />
      <el-table-column label="角色" min-width="180">
        <template #default="{ row }">{{ (row.roles || []).join(', ') }}</template>
      </el-table-column>
      <el-table-column label="启用" width="80">
        <template #default="{ row }">
          <el-tag :type="row.enabled ? 'success' : 'info'" size="small">
            {{ row.enabled ? '是' : '否' }}
          </el-tag>
        </template>
      </el-table-column>
      <el-table-column label="创建时间" min-width="160">
        <template #default="{ row }">{{ formatDateTime(row.created_at) }}</template>
      </el-table-column>
      <el-table-column label="操作" width="180" fixed="right">
        <template #default="{ row }">
          <el-button size="small" @click="openEdit(row)">编辑</el-button>
          <el-button size="small" type="danger" @click="onDelete(row)">删除</el-button>
        </template>
      </el-table-column>
    </el-table>

    <el-dialog v-model="show" :title="editing ? '编辑用户' : '添加用户'" width="480px">
      <el-form label-width="90px">
        <el-form-item label="用户名" required>
          <el-input v-model="form.username" :disabled="editing" />
        </el-form-item>
        <el-form-item :label="editing ? '新密码' : '密码'" :required="!editing">
          <el-input v-model="form.password" type="password" show-password />
        </el-form-item>
        <el-form-item label="显示名">
          <el-input v-model="form.display_name" />
        </el-form-item>
        <el-form-item label="角色">
          <el-select v-model="form.role_keys" multiple style="width: 100%">
            <el-option
              v-for="r in roles"
              :key="r.role_key"
              :label="r.display_name || r.role_key"
              :value="r.role_key"
            />
          </el-select>
        </el-form-item>
        <el-form-item label="启用">
          <el-switch v-model="form.enabled" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="show = false">取消</el-button>
        <el-button type="primary" :loading="saving" @click="onSave">保存</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<script setup>
defineOptions({ name: 'UsersView' })

import { onMounted, reactive, ref } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import {
  createIamUser,
  deleteIamUser,
  listIamRoles,
  listIamUsers,
  updateIamUser,
} from '../api'
import { formatDateTime } from '../utils/datetime'

const loading = ref(false)
const users = ref([])
const roles = ref([])
const show = ref(false)
const editing = ref(false)
const saving = ref(false)
const editId = ref(null)
const form = reactive({
  username: '',
  password: '',
  display_name: '',
  role_keys: ['viewer'],
  enabled: true,
})

async function load() {
  loading.value = true
  try {
    const [u, r] = await Promise.all([listIamUsers(), listIamRoles()])
    users.value = u
    roles.value = r
  } catch (e) {
    ElMessage.error(e?.response?.data?.detail || e.message || '加载失败')
  } finally {
    loading.value = false
  }
}

function openCreate() {
  editing.value = false
  editId.value = null
  form.username = ''
  form.password = ''
  form.display_name = ''
  form.role_keys = ['viewer']
  form.enabled = true
  show.value = true
}

function openEdit(row) {
  editing.value = true
  editId.value = row.id
  form.username = row.username
  form.password = ''
  form.display_name = row.display_name || ''
  form.role_keys = [...(row.roles || [])]
  form.enabled = !!row.enabled
  show.value = true
}

async function onSave() {
  saving.value = true
  try {
    if (editing.value) {
      const body = {
        display_name: form.display_name,
        role_keys: form.role_keys,
        enabled: form.enabled,
      }
      if (form.password) body.password = form.password
      await updateIamUser(editId.value, body)
    } else {
      if (!form.username.trim() || !form.password) {
        ElMessage.error('用户名和密码必填')
        return
      }
      await createIamUser({ ...form })
    }
    ElMessage.success('已保存')
    show.value = false
    await load()
  } catch (e) {
    ElMessage.error(e?.response?.data?.detail || e.message || '保存失败')
  } finally {
    saving.value = false
  }
}

async function onDelete(row) {
  try {
    await ElMessageBox.confirm(`删除用户 ${row.username}？`, '确认', { type: 'warning' })
    await deleteIamUser(row.id)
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
.toolbar {
  display: flex;
  align-items: center;
  gap: 12px;
}
.hint {
  color: #909399;
  font-size: 12px;
}
</style>
