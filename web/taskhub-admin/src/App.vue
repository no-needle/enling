<template>
  <router-view v-if="isLoginPage" />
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
        <div class="account-menu">
          <span v-if="userName" class="user">{{ userName }}</span>
          <el-button size="small" @click="onLogout">退出</el-button>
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
</template>

<script setup>
// 根组件负责显示登录页或后台布局，菜单和用户名跟随当前账号变化。
import { computed } from 'vue' // 路由切换时重新计算页面标题和登录账号。
import { useRoute, useRouter } from 'vue-router' // 读取当前页面，并在退出时返回登录页。
import { ElMessage } from 'element-plus' // 提示用户已退出登录。
import { logout } from './api'
import { getUser, hasPerm } from './auth'

const route = useRoute()
const router = useRouter()

// 旧版可能把自动填充的密码存进网关令牌。只清理已停用的两项，不影响本站登录。
const oldBase = localStorage.getItem('taskhub_api_base')?.trim()
localStorage.removeItem('taskhub_api_base')
localStorage.removeItem('taskhub_token')
if (oldBase) {
  // 误填的用户名按本站相对路径处理。若曾登录其他站点，不能向本站转发其凭据或显示其任务快照。
  let previousOrigin
  try {
    previousOrigin = new URL(oldBase, location.href).origin
  } catch {
    // 无效地址没有可用的外站会话。
  }
  if (previousOrigin && previousOrigin !== location.origin) {
    logout()
    sessionStorage.removeItem('taskhub_dispatch_list_snapshot')
    // 刷新登录页，同时丢弃应用启动时已读入内存的任务列表。
    window.location.replace('/login')
  }
}

const isLoginPage = computed(() => route.path === '/login')
const userName = computed(() => {
  void route.fullPath
  const u = getUser()
  return u?.display_name || u?.username || ''
})
function can(code) {
  void route.fullPath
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
.account-menu {
  display: flex;
  gap: 8px;
  align-items: center;
  min-width: 0;
}
.header .title { white-space: nowrap; margin-right: 12px; }
@media (max-width: 1050px) {
  .layout > .aside { width: 154px; }
  .layout .el-main { padding: 12px; }
}
@media (max-width: 760px) {
  .layout > .aside { width: 116px; }
  .aside .el-menu-item { padding-inline: 8px; font-size: 12px; }
  .header { padding-inline: 10px; height: auto; min-height: 55px; flex-wrap: wrap; gap: 4px; padding-block: 6px; }
  .header .account-menu { flex-wrap: wrap; }
}
.user {
  font-size: 13px;
  color: #606266;
  margin-right: 4px;
}
</style>
