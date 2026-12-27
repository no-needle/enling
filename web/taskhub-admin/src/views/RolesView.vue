<template>
  <div v-loading="loading">
    <p class="hint">勾选权限码后保存。运维/只读角色默认不含用户管理，账号仅管理员可开。</p>
    <div v-for="r in roles" :key="r.role_key" class="role-block">
      <div class="role-title">
        <strong>{{ r.display_name || r.role_key }}</strong>
        <span class="muted">{{ r.role_key }} — {{ r.description }}</span>
      </div>
      <el-checkbox-group v-model="rolePerms[r.role_key]">
        <el-checkbox
          v-for="p in permCatalog"
          :key="p.code"
          :label="p.code"
          class="permission"
        >
          {{ p.label }} ({{ p.code }})
        </el-checkbox>
      </el-checkbox-group>
      <el-button
        type="primary"
        size="small"
        style="margin-top: 8px"
        :loading="savingRole === r.role_key"
        @click="saveRole(r.role_key)"
      >
        保存权限
      </el-button>
    </div>
  </div>
</template>

<script setup>
defineOptions({ name: 'RolesView' })

import { onMounted, reactive, ref } from 'vue'
import { ElMessage } from 'element-plus'
import { listIamPermissions, listIamRoles, updateIamRole } from '../api'

const loading = ref(false)
const roles = ref([])
const permCatalog = ref([])
const rolePerms = reactive({})
const savingRole = ref('')

async function load() {
  loading.value = true
  try {
    const [r, p] = await Promise.all([listIamRoles(), listIamPermissions()])
    roles.value = r
    permCatalog.value = p
    for (const role of r) {
      rolePerms[role.role_key] = [...(role.permissions || [])]
    }
  } catch (e) {
    ElMessage.error(e?.response?.data?.detail || e.message || '加载失败')
  } finally {
    loading.value = false
  }
}

async function saveRole(roleKey) {
  savingRole.value = roleKey
  try {
    await updateIamRole(roleKey, rolePerms[roleKey] || [])
    ElMessage.success('角色权限已保存')
    await load()
  } catch (e) {
    ElMessage.error(e?.response?.data?.detail || e.message || '保存失败')
  } finally {
    savingRole.value = ''
  }
}

onMounted(load)
</script>

<style scoped>
.hint {
  margin: 0 0 16px;
  color: #606266;
  font-size: 13px;
}
.role-block {
  margin-bottom: 16px;
  padding: 20px;
  border-radius: 14px;
  background: white;
  border: 1px solid #e1e7f0;
}
.el-checkbox-group {
  display: grid; gap: 6px 12px;
  grid-template-columns: repeat(auto-fit, minmax(min(100%, 290px), 1fr));
}
.permission {
  height: auto; margin: 0; padding: 9px; border-radius: 7px;
  white-space: normal; overflow-wrap: anywhere;
}
.permission.is-checked { background: #f1f5ff; }
.permission:hover { background: #eaf0ff;
}
.role-title {
  margin-bottom: 8px;
}
.muted {
  margin-left: 8px;
  color: #63738b;
  font-size: 12px;
}
</style>
