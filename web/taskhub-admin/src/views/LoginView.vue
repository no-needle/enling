<template>
  <div class="login-page">
    <div class="card">
      <h1>TaskHub 登录</h1>
      <p class="hint">账号由管理员创建，不支持自助注册</p>
      <el-form @submit.prevent="onSubmit" label-width="80px">
        <el-form-item label="用户名">
          <el-input v-model="username" autocomplete="username" />
        </el-form-item>
        <el-form-item label="密码">
          <el-input
            v-model="password"
            type="password"
            show-password
            autocomplete="current-password"
          />
        </el-form-item>
        <el-button type="primary" :loading="loading" native-type="submit" style="width: 100%">
          登录
        </el-button>
      </el-form>
      <p class="sub">首次部署默认管理员见环境变量 TASKHUB_ADMIN_USER / TASKHUB_ADMIN_PASSWORD</p>
      <!-- 地址填写错误导致登录不可用时，也能从这里恢复同源连接。 -->
      <el-button link type="primary" @click="$emit('connection-settings')">高级设置</el-button>
    </div>
  </div>
</template>

<script setup>
import { ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'
import { login } from '../api'

defineEmits(['connection-settings'])
const router = useRouter()
const route = useRoute()
const username = ref('')
const password = ref('')
const loading = ref(false)

async function onSubmit() {
  loading.value = true
  try {
    await login(username.value.trim(), password.value)
    ElMessage.success('登录成功')
    const redirect = typeof route.query.redirect === 'string' ? route.query.redirect : '/'
    router.replace(redirect || '/')
  } catch (e) {
    ElMessage.error(e?.response?.data?.detail || e.message || '登录失败')
  } finally {
    loading.value = false
  }
}
</script>

<style scoped>
.login-page {
  min-height: 100vh;
  display: flex;
  align-items: center;
  justify-content: center;
  background: linear-gradient(160deg, #1f2d3d 0%, #3a4a5c 50%, #f5f7fa 50%);
}
.card {
  width: 380px;
  padding: 28px 28px 32px;
  background: #fff;
  border-radius: 8px;
  box-shadow: 0 12px 40px rgba(0, 0, 0, 0.12);
}
h1 {
  margin: 0 0 8px;
  font-size: 22px;
}
.hint {
  margin: 0 0 20px;
  color: #909399;
  font-size: 12px;
}
.sub {
  margin: 16px 0 0;
  color: #c0c4cc;
  font-size: 11px;
  line-height: 1.4;
}
</style>
