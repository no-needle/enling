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
    </div>
  </div>
</template>

<script setup>
// 登录页只收集本站账号和密码，登录成功后回到原来请求的页面。
import { ref } from 'vue' // 管理账号输入和提交状态，防止重复点击。
import { useRoute, useRouter } from 'vue-router' // 读取登录前的页面路径并在登录后跳转。
import { ElMessage } from 'element-plus' // 显示登录结果，避免在提示里回显密码。
import { login } from '../api'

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
