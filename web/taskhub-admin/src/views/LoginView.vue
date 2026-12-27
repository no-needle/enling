<template>
  <div class="login-page">
    <main class="access">
      <section class="intro">
      <h1 class="login-brand"><span class="brand-mark" aria-hidden="true">N⁰</span>恩零</h1>
        <h2>自动化调度中心</h2>
        <p>集中管理应用与设备，跟踪每一次任务执行。</p>
        <!-- 流程图只解释调度顺序，不显示模拟的在线数量或执行状态。 -->
        <div class="flow" aria-hidden="true">
          <div><el-icon><Grid /></el-icon>应用</div>
          <i></i><div><el-icon><Operation /></el-icon>调度</div>
          <i></i><div><el-icon><Monitor /></el-icon>设备</div>
        </div>
      </section>
      <section class="card">
      <h2>登录控制台</h2>
      <p class="hint">请使用管理员分配的账号登录</p>
      <el-form @submit.prevent="onSubmit" label-position="top" size="large">
        <el-form-item label="用户名">
          <el-input v-model="username" placeholder="请输入用户名" autocomplete="username" />
        </el-form-item>
        <el-form-item label="密码">
          <el-input
            v-model="password"
            type="password" placeholder="请输入密码"
            show-password
            autocomplete="current-password"
          />
        </el-form-item>
        <el-button type="primary" :loading="loading" native-type="submit" style="width: 100%">
          登录
        </el-button>
      </el-form>
      <details>
        <summary>首次部署说明</summary>
        管理员账号和密码由环境变量 TASKHUB_ADMIN_USER 和 TASKHUB_ADMIN_PASSWORD 设置。
      </details>
      </section>
    </main>
  </div>
</template>

<script setup>
// 登录页只收集本站账号和密码，登录成功后回到原来请求的页面。
import { ref } from 'vue' // 管理账号输入和提交状态，防止重复点击。
import { useRoute, useRouter } from 'vue-router' // 读取登录前的页面路径并在登录后跳转。
import { ElMessage } from 'element-plus' // 显示登录结果，避免在提示里回显密码。
// Element Plus 的矢量图标用于说明应用、调度和设备的关系，缩放时保持清晰。
import { Grid, Operation, Monitor } from '@element-plus/icons-vue'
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
  min-height: 100vh; min-height: 100dvh; display: grid; place-items: center;
  background: radial-gradient(ellipse at 25% 65%, #e5edff, transparent 60%), #f7f9fd;
}
.access {
  width: min(960px, 92vw); margin: 32px auto; display: grid; grid-template-columns: 1.12fr 1fr;
  border: 1px solid #dce5f3; border-radius: 24px; background: white; overflow: hidden;
  box-shadow: 0 24px 70px #18377110, 0 4px 12px #18377106;
}
.intro, .card { padding: clamp(32px, 4vw, 60px); }
.intro {
  background: radial-gradient(#315bff15 1px, transparent 1px) 0 0 / 20px 20px,
    linear-gradient(145deg, #f5f8ff, #e6eeff);
}
h1, h2, p { margin: 0; }
.intro h2 { margin-top: 72px; font-size: clamp(28px, 3vw, 38px); letter-spacing: -.04em; }
p { margin-top: 10px; font-size: 14px; line-height: 1.7; color: #53627a; }
.flow { display: flex; align-items: flex-start; margin-top: 48px; }
.flow div { display: grid; justify-items: center; gap: 10px; color: #394e71; font-size: 13px; }
.flow .el-icon {
  width: 56px; height: 56px; border-radius: 16px; font-size: 26px; color: #315bff;
  background: white; box-shadow: 0 5px 16px #18377110;
}
.flow div:nth-child(3) .el-icon { color: white; background: #315bff; }
.flow i { flex: 1; margin-top: 28px; height: 2px; background: #cddaff; }
.flow i::before { content: ''; display: block; height: 100%; background: #7794ff; transform-origin: left; }
.card { align-self: center; }
.hint { margin-bottom: 28px; }
.card :deep(.el-form-item__label) { color: #243550; font-weight: 500; }
.card .el-button { margin-top: 6px; height: 44px; }
details { margin-top: 20px; color: #62728b; font-size: 12px; line-height: 1.8; overflow-wrap: anywhere; }
summary { width: fit-content; cursor: pointer; }
@media (prefers-reduced-motion: no-preference) {
  .flow i::before { animation: connect .48s ease-out .18s backwards; }
  .flow i:last-of-type::before { animation-delay: .66s; }
}
@keyframes connect { from { transform: scaleX(0); } }
@media (max-width: 780px) {
  .access { grid-template-columns: 1fr; width: min(440px, 92vw); }
  .intro, .card { padding: 26px; }
  .intro h2 { font-size: 18px; margin-top: 16px; }
  .intro p, .flow { display: none; }
}
</style>
