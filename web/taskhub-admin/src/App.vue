<template>
  <router-view v-if="isLoginPage" @connection-settings="openSettings" />
  <el-container v-else class="layout">
    <el-aside width="200px" class="aside">
      <div class="brand">TaskHub</div>
      <el-menu
        :default-active="route.path"
        router
        background-color="#1f2d3d"
        text-color="#ffffff"
        active-text-color="#ffffff"
      >
        <el-menu-item v-if="can('dashboard:read')" index="/">总览</el-menu-item>
        <el-menu-item v-if="can('app:read')" index="/apps">应用管理</el-menu-item>
        <el-menu-item v-if="can('device:read')" index="/devices">设备管理</el-menu-item>
        <el-menu-item v-if="can('shop:read')" index="/shops">店铺管理</el-menu-item>
        <el-menu-item v-if="can('dispatch:read')" index="/dispatch">任务管理</el-menu-item>
        <el-menu-item v-if="can('product:read')" index="/product">渠道队列（兼容）</el-menu-item>
        <el-menu-item v-if="can('log:read')" index="/logs">运行日志</el-menu-item>
        <el-menu-item v-if="can('user:admin')" index="/users">用户管理</el-menu-item>
        <el-menu-item v-if="can('role:admin')" index="/roles">角色权限</el-menu-item>
      </el-menu>
    </el-aside>
    <el-container>
      <el-header class="header">
        <span class="title">{{ pageTitle }}</span>
        <div class="cfg">
          <span v-if="userName" class="user">{{ userName }}</span>
          <el-button size="small" @click="openSettings">高级设置</el-button>
          <el-button v-if="loggedIn" size="small" @click="onLogout">退出</el-button>
          <el-button v-else size="small" type="success" @click="$router.push('/login')">
            登录
          </el-button>
        </div>
      </el-header>
      <el-main>
        <router-view v-slot="{ Component }">
          <!-- 侧栏业务页缓存实例；切回菜单复用已有数据，避免每次 onMounted 重拉。 -->
          <KeepAlive
            :include="[
              'Overview',
              'AppsView',
              'DevicesView',
              'ShopsView',
              'DispatchView',
              'ProductView',
              'LogsView',
              'UsersView',
              'RolesView',
            ]"
          >
            <component :is="Component" />
          </KeepAlive>
        </router-view>
      </el-main>
    </el-container>
  </el-container>
  <!-- 默认不渲染任何连接输入框，避免密码管理器把网关配置识别为第二个登录表单。 -->
  <el-dialog v-model="settingsOpen" title="高级设置" width="min(460px, 92vw)"
             destroy-on-close @closed="token = ''">
    <p class="connection-hint">默认连接当前网站。只有需要连接其他 TaskHub 服务时才填写地址。</p>
    <el-form label-position="top" autocomplete="off" @submit.prevent>
      <el-form-item label="服务地址" :error="addressError">
        <el-input v-model="baseURL" type="url" name="taskhub-endpoint" autocomplete="off"
                  placeholder="留空使用当前网站，或填写 https://主机名:端口"
                  clearable @input="addressError = ''" />
      </el-form-item>
      <p v-if="switchingSite" class="connection-hint">切换网站后需要重新登录。请只使用可信的服务地址。</p>
      <el-checkbox v-model="useToken" @change="token = ''">使用网关令牌（可选）</el-checkbox>
      <el-form-item v-if="useToken" label="网关令牌">
        <el-input v-model="token" type="password" name="taskhub-gateway-key"
                  autocomplete="new-password" data-1p-ignore data-lpignore="true"
                  :placeholder="canKeepToken ? '已配置，留空保留原令牌' : '填写网关令牌，请勿输入登录密码'" />
      </el-form-item>
    </el-form>
    <template #footer>
      <div class="connection-actions">
        <el-button link type="primary" @click="restoreDefaults">恢复默认设置</el-button>
        <el-button @click="settingsOpen = false">取消</el-button>
        <el-button type="primary" @click="save">保存设置</el-button>
      </div>
    </template>
  </el-dialog>
</template>

<script setup>
// 根组件负责连接设置和历史配置恢复，登录、业务请求和实时推送共用已有的配置读写方法。
import { computed, ref } from 'vue' // 草稿只在确认保存后生效，取消不会影响当前连接。
import { useRoute, useRouter } from 'vue-router' // 根据当前路由切换登录页和后台布局。
import { ElMessage } from 'element-plus' // 显示配置恢复和输入错误，不回显凭据。
import { getConfig, logout, saveConfig } from './api'
import { getUser, hasPerm, isLoggedIn } from './auth'

const route = useRoute()
const router = useRouter()

// 接口和 WebSocket 都从 /api 开始。只接受完整站点地址，防止浏览器将用户名
// 当作相对目录，或者在 /api 前重复拼入路径。空值表示使用当前站点的反向代理。
function normalizeBase(value) {
  const raw = value.trim()
  if (!raw) return ''
  if (!/^https?:\/\/[^\s\\/?#@]+\/?$/i.test(raw)) return null
  try {
    const url = new URL(raw)
    if (location.protocol === 'https:' && url.protocol === 'http:') return null
    return url.origin === location.origin ? '' : url.origin
  } catch {
    return null
  }
}

// 根组件先于登录页、概览和任务页创建。旧版误填时，第二个框很可能存的是密码，
// 必须一起清空，不能再把它当作网关令牌发送。独立的登录会话仍可继续使用。
function repairSavedConnection() {
  const saved = getConfig()
  const normalized = normalizeBase(saved.baseURL)
  if (normalized === null) {
    saveConfig({ baseURL: '', token: '' })
    ElMessage.warning('已清除无效的连接设置，重新使用当前网站')
  } else if (normalized !== saved.baseURL) {
    saveConfig({ baseURL: normalized, token: saved.token })
  }
}
repairSavedConnection()

const settingsOpen = ref(false)
const baseURL = ref('')
const addressError = ref('')
const token = ref('')
const useToken = ref(false)
const originalBase = ref('')
const hadToken = ref(false)
const switchingSite = computed(() => {
  const next = normalizeBase(baseURL.value)
  return next !== null && next !== originalBase.value
})
const canKeepToken = computed(() => hadToken.value && !switchingSite.value)

function openSettings() {
  const current = getConfig()
  baseURL.value = originalBase.value = current.baseURL
  useToken.value = hadToken.value = Boolean(current.token)
  token.value = ''
  addressError.value = ''
  settingsOpen.value = true
}

function restoreDefaults() {
  baseURL.value = ''
  token.value = ''
  useToken.value = false
  addressError.value = ''
}

const isLoginPage = computed(() => route.path === '/login')
// 依赖路由变化刷新 localStorage 会话（登录/退出后菜单与用户名即时更新）
const loggedIn = computed(() => {
  void route.fullPath
  return isLoggedIn()
})
const userName = computed(() => {
  void route.fullPath
  const u = getUser()
  return u?.display_name || u?.username || ''
})
function can(code) {
  void route.fullPath
  // 未登录（无 JWT）时菜单全开，兼容网关 token / 本地开发
  if (!isLoggedIn()) return true
  return hasPerm(code)
}

const pageTitle = computed(() => {
  if (route.path.startsWith('/apps')) return '应用管理'
  if (route.path.startsWith('/devices')) return '设备管理'
  if (route.path.startsWith('/shops')) return '店铺管理'
  if (route.path.startsWith('/dispatch')) return '任务管理'
  if (route.path.startsWith('/product')) return '渠道队列（兼容）'
  if (route.path.startsWith('/logs')) return '运行日志'
  if (route.path.startsWith('/users')) return '用户管理'
  if (route.path.startsWith('/roles')) return '角色权限'
  return '总览'
})

function save() {
  const next = normalizeBase(baseURL.value)
  if (next === null) {
    addressError.value = location.protocol === 'https:'
      ? '请留空或填写 HTTPS 站点地址，不能包含路径或账号'
      : '请留空或填写 HTTP 或 HTTPS 站点地址，不能包含路径或账号'
    return
  }
  const current = getConfig()
  const keep = next === current.baseURL && canKeepToken.value
  const key = useToken.value ? token.value.trim() || (keep ? current.token : '') : ''
  if (useToken.value && !key) {
    ElMessage.error('请填写当前网站的网关令牌，或取消勾选')
    return
  }
  settingsOpen.value = false
  if (next === current.baseURL && key === current.token) return
  // 切换站点时禁止把旧 JWT 发往新地址。整页重新初始化可同时关闭旧推送、
  // 清掉内存中的任务列表，并让路由按新凭据决定是否需要登录。
  if (next !== current.baseURL) logout()
  saveConfig({ baseURL: next, token: key })
  sessionStorage.removeItem('taskhub_dispatch_list_snapshot')
  // 登录页没有依赖网关令牌的自动跳转。启用令牌后直接进入总览，让路由重新校验。
  if (isLoginPage.value && key) window.location.replace('/')
  else window.location.reload()
}

function onLogout() {
  logout()
  ElMessage.success('已退出')
  router.push('/login')
}
</script>

<style>
html,
body,
#app {
  margin: 0;
  height: 100%;
  font-family: "Segoe UI", "PingFang SC", "Microsoft YaHei", sans-serif;
  background: #f5f7fa;
}
.layout {
  /* 固定外框后由主区滚动。四个管理页只让表体滚动，工具栏和分页不依赖固定像素偏移。 */
  height: 100vh;
  height: 100dvh;
}
.layout > .el-container {
  min-width: 0;
  min-height: 0;
}
.layout .el-main {
  min-width: 0;
  min-height: 0;
}
.management-page {
  height: 100%;
  min-height: 0;
  display: flex;
  flex-direction: column;
}
.management-page > .grid-body {
  flex: 1;
  min-height: 0;
  overflow: hidden;
}
.management-page > .grid-body > .el-table {
  --el-scrollbar-opacity: .55;
}
.management-page > .grid-body > .el-table > .el-table__inner-wrapper > .el-table__body-wrapper > .el-scrollbar > .el-scrollbar__bar.is-horizontal {
  height: 9px;
  z-index: 5;
}
.aside {
  background: #1f2d3d;
  color: #fff;
  overflow: auto;
}
.brand {
  padding: 20px 16px;
  font-size: 18px;
  font-weight: 600;
  letter-spacing: 0.04em;
}
.aside .el-menu {
  border-right: none;
  background: transparent;
}
.aside .el-menu-item {
  color: #ffffff !important;
}
.aside .el-menu-item:hover,
.aside .el-menu-item.is-active {
  background-color: rgba(255, 255, 255, 0.12) !important;
  color: #ffffff !important;
}
.header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  background: #fff;
  border-bottom: 1px solid #ebeef5;
}
.title {
  font-size: 16px;
  font-weight: 600;
}
.cfg {
  display: flex;
  gap: 8px;
  align-items: center;
  min-width: 0;
}
.connection-hint { margin: 0 0 16px; color: var(--el-text-color-regular); line-height: 1.6; }
.connection-actions { display: flex; align-items: center; flex-wrap: wrap; row-gap: 8px; }
.connection-actions > :first-child { margin-right: auto; }
.header .title { white-space: nowrap; margin-right: 12px; }
@media (max-width: 1050px) {
  .layout > .aside { width: 154px; }
  .layout .el-main { padding: 12px; }
  .header .cfg { gap: 5px; }
  .header .cfg .user { display: none; }
}
@media (max-width: 760px) {
  .layout > .aside { width: 116px; }
  .aside .el-menu-item { padding-inline: 8px; font-size: 12px; }
  .header { padding-inline: 10px; height: auto; min-height: 55px; flex-wrap: wrap; gap: 4px; padding-block: 6px; }
  .header .cfg { flex-wrap: wrap; }
}
.user {
  font-size: 13px;
  color: #606266;
  margin-right: 4px;
}
</style>
