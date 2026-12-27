<template>
  <router-view v-if="isLoginPage" />
  <el-container v-else class="layout" direction="vertical">
    <header class="masthead">
      <nav class="navigation" aria-label="主导航">
        <div class="brand">
          <span class="brand-mark" aria-hidden="true">N⁰</span>恩零
        </div>
        <!-- 横向菜单由 Element Plus 测量可用宽度，权限变化后多出的入口自动折叠。 -->
        <el-menu mode="horizontal" :default-active="route.path" router>
          <el-menu-item v-if="can('dashboard:read')" index="/">总览</el-menu-item>
          <el-menu-item v-if="can('app:read')" index="/apps">应用管理</el-menu-item>
          <el-menu-item v-if="can('device:read')" index="/devices">设备管理</el-menu-item>
          <el-menu-item v-if="can('shop:read')" index="/shops">账号管理</el-menu-item>
          <el-menu-item v-if="can('dispatch:read')" index="/dispatch">任务管理</el-menu-item>
          <el-menu-item v-if="can('product:read')" index="/product">渠道队列（兼容）</el-menu-item>
          <el-menu-item v-if="can('log:read')" index="/logs">运行日志</el-menu-item>
          <el-menu-item v-if="can('user:admin') && can('role:admin')" index="/server-settings">服务器配置</el-menu-item>
          <el-menu-item v-if="can('user:admin')" index="/users">用户管理</el-menu-item>
          <el-menu-item v-if="can('role:admin')" index="/roles">角色权限</el-menu-item>
        </el-menu>
        <div class="account-menu">
          <span v-if="userName" class="user">{{ userName }}</span>
          <el-button size="small" @click="onLogout">退出</el-button>
        </div>
      </nav>
    </header>
    <el-container direction="vertical">
      <h1 v-if="route.path !== '/'" class="page-title">{{ pageTitle }}</h1>
      <el-main>
        <router-view v-slot="{ Component }">
          <!-- 业务页缓存实例；切回菜单复用已有数据，避免每次 onMounted 重拉。 -->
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
  if (route.path.startsWith('/shops')) return '账号管理'
  if (route.path.startsWith('/dispatch')) return '任务管理'
  if (route.path.startsWith('/product')) return '渠道队列（兼容）'
  if (route.path.startsWith('/logs')) return '运行日志'
  if (route.path === '/server-settings') return '服务器配置'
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
  background: #f4f7fc;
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
/* 对齐迁移助手 web.html 的色板。变量挂在根节点，让传送到 body 的弹窗也沿用主题。 */
:root {
  --el-color-primary: #315bff;
  --el-color-primary-dark-2: #174fe0;
  --el-color-primary-light-3: #5284fa;
  --el-color-primary-light-9: #edf3ff;
  --el-text-color-primary: #101828;
  --el-text-color-regular: #536580;
  --el-text-color-secondary: #728098;
  --el-border-color: #dce3ef;
  --el-border-color-light: #e4eaf3;
  --el-border-radius-base: 8px;
  color: #101828;
  font-variant-numeric: tabular-nums;
  --el-color-primary-light-5: #97adff;
  --el-color-primary-light-7: #c1ceff;
  --el-color-primary-light-8: #d6deff;
  --el-fill-color-lighter: #fafbfe;
}
.masthead { background: #ffffffed; backdrop-filter: blur(18px); border-bottom: 1px solid #e4eaf3; }
.navigation, .layout > .el-container { width: min(1340px, 93%); margin-inline: auto; }
.navigation, .brand, .account-menu { display: flex; align-items: center; gap: 10px; }
.navigation { gap: 24px; }
/* 沿用 sb-to-c 官网的文字标识，导航与登录页共用同一组字体和颜色。 */
.brand, .login-brand {
  display: flex; align-items: center; gap: 9px; color: #101828;
  font: 700 24px/1.2 Arial, "Microsoft YaHei", sans-serif;
  letter-spacing: -.04em; white-space: nowrap;
}
.brand-mark {
  display: grid; place-items: center; background: #315bff; color: white;
  width: 28px; height: 28px; border-radius: 8px;
  font: bold 18px Arial; letter-spacing: -1px;
}
.login-brand .brand-mark { width: 40px; height: 40px; border-radius: 11px; font-size: 25px; }
.navigation .el-menu {
  flex: 1; min-width: 0; border: none;
  --el-menu-horizontal-height: 70px;
  --el-menu-text-color: #586781;
  --el-menu-base-level-padding: 13px;
}
.navigation .el-menu-item.is-active { font-weight: 600; border-bottom-width: 2px; }
.user { max-width: 10em; overflow: hidden; white-space: nowrap; text-overflow: ellipsis; font-size: 13px; color: #536882; }
.layout .el-main { padding: 0 0 20px; }
.layout > .el-container { padding-top: 22px; }
.page-title, .layout .overview .heading {
  margin: 0 0 18px; font-size: 24px; line-height: 1.45;
  color: #101828; letter-spacing: -.03em;
}
.layout .overview .heading h1 { font-size: 26px; }
.management-page, .workspace, body .el-dialog {
  background: white; border: 1px solid #e4eaf3; border-radius: 15px;
  box-shadow: 0 4px 14px #1c407006;
}
.management-page, .workspace { box-sizing: border-box; padding: 20px; }
.layout .el-table {
  --el-table-header-bg-color: #f7f9fd;
  --el-table-header-text-color: #66758e;
  --el-table-border-color: #edf0f6;
  --el-table-row-hover-bg-color: #f8fbff;
  --el-table-text-color: #20304a;
  font-size: 13px;
}
.layout .el-pagination { flex-wrap: wrap; row-gap: 6px; }
@media (max-width: 760px) {
  .navigation { gap: 8px; }
  .brand { font-size: 16px; gap: 6px; }
  .user { display: none; }
  .navigation .el-menu { --el-menu-horizontal-height: 56px; --el-menu-base-level-padding: 8px; }
  .layout > .el-container { padding-top: 12px; }
  .page-title, .layout .overview .heading { margin-bottom: 12px; font-size: 20px; }
  .management-page, .workspace { padding: 12px; }
  .workspace .toolbar, .log-toolbar { flex-wrap: wrap; gap: 8px; }
  .workspace .el-form-item { max-width: 100%; margin-right: 0; }
  .workspace .el-form-item__content { min-width: 0; }
  .layout .catalog-toolbar > .el-input { width: 100%; }
  .layout .catalog-actions { margin-left: 0; }
}
@media (max-width: 760px), (max-height: 600px) {
  /* 小屏让主区也能滚动，筛选项换行后仍给表体留出可用空间。 */
  .management-page { height: auto; min-height: 100%; }
  .management-page > .grid-body { flex: 1 0 48dvh; min-height: 300px; }
}
.management-page > :is(.catalog-toolbar,.toolbar), .workspace > .toolbar {
  padding-bottom: 14px; margin-bottom: 14px; border-bottom: 1px solid #edf0f6;
}
.layout .el-table th.el-table__cell { padding-block: 11px; color: #52617a; }
.layout .el-table .cell { line-height: 1.6; }
.layout .el-table .el-button.is-link { font-weight: 500; }
.layout .el-pagination.is-background .el-pager li { border-radius: 7px; }
body .el-dialog { max-width: 96vw; --el-dialog-padding-primary: 22px; }
body .el-dialog__title { font-weight: 600; }
body .el-dialog__footer { border-top: 1px solid #edf0f6; margin-top: 16px; }
:where(.layout, .login-page, .el-dialog) button:focus-visible {
  outline: 3px solid #91abff; outline-offset: 2px;
}
/* 仅在视图挂载时淡入，实时推送更新表格时不重放，也不改变缓存组件的身份。 */
@keyframes reveal-view {
  from { opacity: 0; transform: translateY(5px); }
  to { opacity: 1; transform: none; }
}
@media (prefers-reduced-motion: no-preference) {
  .access, .layout .el-main > :first-child { animation: reveal-view .24s ease-out; }
  .navigation .el-menu-item { transition: color .16s, background-color .16s, border-color .18s; }
  .el-button--primary:not(.is-link,.is-text), .overview button.metric {
    transition: transform .18s, box-shadow .18s, background-color .18s, border-color .18s;
  }
  @media (hover: hover) {
    .el-button--primary:not(.is-link,.is-text,.is-disabled,.is-loading):hover,
    .layout .overview button.metric:enabled:hover {
      transform: translateY(-2px); box-shadow: 0 7px 20px #153a821a;
    }
  }
  .el-button--primary:enabled:active { transform: translateY(0); }
}
@media (prefers-reduced-motion: reduce) {
  .layout *, .login-page *, .el-dialog *, .el-overlay {
    transition-duration: 0s !important; animation-duration: .01ms !important;
    animation-iteration-count: 1 !important; scroll-behavior: auto !important;
  }
  .layout .device-tile:hover { transform: none; }
}
</style>
